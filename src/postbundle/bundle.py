"""The core over a bundle: `validate` and `plan`. Neither uploads anything."""

import re
from pathlib import Path
from typing import Any, cast

from pydantic import AwareDatetime, BaseModel

from postbundle import rules
from postbundle.config import ConfigError, read_accounts
from postbundle.manifest import (
    Layer,
    Manifest,
    ManifestError,
    Metadata,
    Mode,
    Network,
    Post,
    Problem,
    RuleBroken,
    bundle_file,
    load_manifest,
)
from postbundle.ports import MediaInfo, MediaProbe, ProbeError


class PlannedPost(Metadata):
    """A post with its metadata resolved. `asset_path` is relative to the bundle, normalized."""

    asset: str
    asset_path: str
    public_url: str | None
    account: str
    network: Network
    mode: Mode
    publish_at: AwareDatetime | None


class Validation(BaseModel):
    valid: bool
    errors: list[Problem]


class Plan(Validation):
    """Every post the bundle would create. Create none of them unless `valid`."""

    bundle_id: str | None
    posts: list[PlannedPost]


def validate(bundle: Path, probe: MediaProbe, config: Path) -> Validation:
    result = plan(bundle, probe, config)
    return Validation(valid=result.valid, errors=result.errors)


def plan(bundle: Path, probe: MediaProbe, config: Path) -> Plan:
    try:
        manifest = load_manifest(bundle)
    except ManifestError as error:
        return Plan(valid=False, errors=error.problems, bundle_id=None, posts=[])

    errors: list[Problem] = []
    accounts: dict[str, dict[str, Any]] | None = None
    try:
        accounts = read_accounts(config)
    except ConfigError as error:
        errors.append(Problem(rule="invalid_config", message=str(error)))

    def check_account(account: str, asset: str | None = None) -> None:
        if accounts is not None and account not in accounts:
            message = f"{account} is not an account in {config}"
            errors.append(_problem("unknown_account", message, account, asset))

    for account in manifest.accounts:
        check_account(account)

    media: dict[str, MediaInfo | RuleBroken] = {}  # each asset is probed once
    posts: list[PlannedPost] = []
    for post in manifest.posts:
        check_account(post.account, post.asset)
        broken: list[tuple[str, str]] = []
        metadata = _resolve(manifest, post, broken)
        broken += _check_mode(post, metadata)
        broken += rules.check_text(_network(post.account), metadata)
        try:
            planned = _planned(bundle, manifest, post, metadata)
            if any(
                (p.asset_path, p.account) == (planned.asset_path, planned.account) for p in posts
            ):
                raise RuleBroken("duplicate_post", f"{planned.asset_path} already goes there")
            posts.append(planned)
            if planned.asset_path.lower().endswith((".txt", ".md")):  # nothing to probe
                raise RuleBroken(*rules.unsupported(planned.network, "text"))
            if planned.asset_path not in media:
                media[planned.asset_path] = _probe(bundle / planned.asset_path, probe)
            info = media[planned.asset_path]
            if isinstance(info, RuleBroken):
                raise info
            broken += rules.check_media(planned.network, info)
            if (planned.network, info.kind, planned.public_url) == ("instagram", "image", None):
                message = (
                    f"Instagram takes an image only from a public address: put the same JPEG "
                    f"online and give its https address as public_url of the asset {post.asset!r}"
                )
                raise RuleBroken("public_url_missing", message)
        except RuleBroken as error:
            broken.append((error.rule, error.message))
        errors += [_problem(rule, text, post.account, post.asset) for rule, text in broken]
    return Plan(valid=not errors, errors=errors, bundle_id=manifest.id, posts=posts)


def _network(account: str) -> Network:
    return cast(Network, account.partition(":")[0])  # the schema's pattern allows only networks


def _problem(rule: str, message: str, account: str, asset: str | None) -> Problem:
    return Problem(
        rule=rule, message=message, asset=asset, account=account, network=_network(account)
    )


def _resolve(manifest: Manifest, post: Post, broken: list[tuple[str, str]]) -> Metadata:
    """The post's metadata: defaults, then network, account and post, with variables filled in."""
    fields: dict[str, Any] = {}
    variables: dict[str, str | int | float] = {}
    for layer in (
        manifest.defaults,
        manifest.networks.get(_network(post.account), Layer()),
        manifest.accounts.get(post.account, Layer()),
        post,
    ):
        fields |= layer.model_dump(include=set(Metadata.model_fields), exclude_unset=True)
        variables |= layer.variables

    def fill(text: str) -> str:
        def value(match: re.Match[str]) -> str:
            name = match[1].strip()
            if name not in variables:
                broken.append(("undefined_variable", f"no variable is named {name!r}"))
                return match[0]
            return str(variables[name])

        return re.sub(r"\{\{([^{}]*)\}\}", value, text)

    metadata = Metadata.model_validate(fields)
    if metadata.title is not None:
        metadata.title = fill(metadata.title)
    if metadata.description is not None:
        metadata.description = fill(metadata.description)
    if metadata.tags is not None:
        metadata.tags = [fill(tag) for tag in metadata.tags]
    return metadata


def _check_mode(post: Post, metadata: Metadata) -> list[tuple[str, str]]:
    """Also settles `metadata.privacy`: what the mode implies when the manifest does not say."""
    network = _network(post.account)
    broken = []
    if post.mode == "scheduled" and post.publish_at is None:
        broken.append(("scheduled_without_date", "mode scheduled needs publish_at"))
    if post.mode != "scheduled" and post.publish_at is not None:
        broken.append(("date_without_scheduled", "publish_at needs mode: scheduled"))
    if network == "tiktok" and post.mode != "draft":
        broken.append(("mode_unsupported", "TikTok takes only drafts, sent to the app's inbox"))
    if network != "youtube":
        metadata.privacy = None
        return broken
    allowed = {"draft": ["private"], "scheduled": ["public"], "public": ["public", "unlisted"]}
    metadata.privacy = metadata.privacy or cast(Any, allowed[post.mode][0])
    if metadata.privacy not in allowed[post.mode]:
        message = f"mode {post.mode} makes the video {' or '.join(allowed[post.mode])}, not "
        broken.append(("privacy_conflicts_with_mode", message + str(metadata.privacy)))
    return broken


def _planned(bundle: Path, manifest: Manifest, post: Post, metadata: Metadata) -> PlannedPost:
    asset = manifest.assets.get(post.asset)
    if asset is None:
        raise RuleBroken("unknown_asset", f"no asset is named {post.asset!r} under assets")
    path = bundle_file(bundle, asset.path)
    return PlannedPost(
        **metadata.model_dump(),
        asset=post.asset,
        asset_path=path.relative_to(bundle.resolve()).as_posix(),
        public_url=asset.public_url,
        account=post.account,
        network=_network(post.account),
        mode=post.mode,
        publish_at=post.publish_at,
    )


def _probe(path: Path, probe: MediaProbe) -> MediaInfo | RuleBroken:
    try:
        return probe.probe(path)
    except ProbeError as error:
        return RuleBroken("asset_unreadable", str(error))

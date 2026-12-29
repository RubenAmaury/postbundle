"""The core's run loop: `post` creates a bundle's posts, or holds the ones their network has no
drafts for; `publish` sends a held one; `status` tells what became of them."""

import hashlib
import re
import shlex
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing
from pathlib import Path

from postbundle.bundle import Plan, PlannedPost, Validation, plan
from postbundle.journal import AlreadyRunning, Held, Journal, PostStatus
from postbundle.manifest import Network, Problem, RuleBroken, bundle_file
from postbundle.ports import (
    Checkpoint,
    MediaInfo,
    MediaProbe,
    OutcomeUnknown,
    ProbeError,
    Publisher,
    PublishError,
)
from postbundle.rules import NAMES

TO_DO = ("not_posted", "held", "uploading", "failed", "unknown")
MAYBE_OUT = ("uploading", "unknown")

Key = tuple[str, str, str]  # bundle ID, asset path, account


class Report(Validation):
    """What became of each post. When not `valid`, `errors` say why and nothing was posted."""

    bundle_id: str | None
    posts: list[PostStatus]


def post(
    bundle: Path,
    probe: MediaProbe,
    config: Path,
    state: Path,
    publishers: Mapping[Network, Publisher],
    retry_unknown: bool = False,
) -> Report:
    """Creates every post that is not there yet, or none when any of them could not be created."""
    planned = plan(bundle, probe, config)
    if not planned.valid or planned.bundle_id is None:
        return _refused(planned.bundle_id, planned.errors)
    bundle_id = planned.bundle_id

    def run(journal: Journal) -> Report:
        rows = _by_key(journal, bundle_id)
        to_do = [p for p in planned.posts if _status(rows, p).status in TO_DO]
        if errors := _cannot_post(to_do, publishers):
            return _refused(bundle_id, errors)
        for item in to_do:
            if publishers[item.network].holds(item):
                _hold(bundle, bundle_id, item, journal, _status(rows, item))
            else:
                _create(bundle, bundle_id, item, journal, publishers, retry_unknown)
        return _report(planned, journal)

    return _locked(state, bundle_id, run)


def publish(
    name: str,
    config: Path,
    state: Path,
    publishers: Mapping[Network, Publisher],
    retry_unknown: bool = False,
) -> Report:
    """Sends one held post, named `<bundle ID>/<asset path>@<account>`, as it was held: when the
    bundle no longer says or holds the same, nothing goes out. One that is public stays as it is."""
    match = re.fullmatch(r"([^/]+)/(.+)@([^@]+)", name, re.DOTALL)
    if not match:
        message = f"{name!r} is not a post: write <bundle ID>/<asset path>@<account>"
        return _refused(None, [Problem(rule="unknown_post", message=message)])
    key: Key = (match[1], match[2], match[3])
    bundle_id, asset_path, account = key

    def run(journal: Journal) -> Report:
        def refused(rule: str, message: str) -> Report:
            network = account.partition(":")[0]
            problem = Problem(rule=rule, message=message, account=account, network=network)
            return _refused(bundle_id, [problem])

        row = _by_key(journal, bundle_id).get((asset_path, account))
        if row is None:
            return refused("unknown_post", f"the journal has no post {name!r}")
        if row.status != "public":
            held = journal.held(*key)
            if held is None:
                return refused("not_held", f"{name!r} is not held here: run post on its bundle")
            if errors := _cannot_post([held.post], publishers, publishing=True):
                return _refused(bundle_id, errors)
            if _changed(held, bundle_id, config):
                return refused(
                    "changed_since_held",
                    f"the bundle in {held.bundle} changed or is gone since this post was held: "
                    "check it, run post on it to hold the post as it is now, and publish again",
                )
            _create(held.bundle, bundle_id, held.post, journal, publishers, retry_unknown)
            row = _by_key(journal, bundle_id)[asset_path, account]
        return Report(valid=True, errors=[], bundle_id=bundle_id, posts=[row])

    return _locked(state, bundle_id, run)


def status(bundle: Path, config: Path, state: Path) -> Report:
    """What the journal has on each post of the bundle. Asks no network, needs no asset."""
    planned = plan(bundle, _NoProbe(), config)
    if planned.bundle_id is None:
        return _refused(None, planned.errors)
    try:
        journal = Journal(state)
    except (OSError, sqlite3.Error) as error:
        return _refused(planned.bundle_id, [_journal_problem(state, error)])
    with closing(journal):
        return _report(planned, journal)


def _locked(state: Path, bundle_id: str, run: Callable[[Journal], Report]) -> Report:
    try:
        journal = Journal(state)
    except (OSError, sqlite3.Error) as error:
        return _refused(bundle_id, [_journal_problem(state, error)])
    try:
        with closing(journal), journal.posting():
            return run(journal)
    except AlreadyRunning:
        message = "another postbundle is posting: wait for it, or stop it"
        return _refused(bundle_id, [Problem(rule="already_running", message=message)])


class _NoProbe:
    def probe(self, path: Path) -> MediaInfo:
        raise ProbeError("only the manifest was asked for")


def _hold(
    bundle: Path, bundle_id: str, item: PlannedPost, journal: Journal, row: PostStatus
) -> None:
    """Keeps the post as the bundle has it now. One that may be out keeps saying so."""
    key: Key = (bundle_id, item.asset_path, item.account)
    try:
        path = bundle_file(bundle, item.asset_path)
        held = Held(bundle=bundle.resolve(), asset_sha256=_sha256(path), post=item)
    except (OSError, RuleBroken) as error:
        if row.status not in MAYBE_OUT:
            row = row.model_copy(update={"status": "failed", "error": str(error), "notes": []})
            journal.record(bundle_id, row)
        journal.save_held(*key, None)
        return
    if row.status not in MAYBE_OUT:
        name = shlex.quote(f"{bundle_id}/{item.asset_path}@{item.account}")
        notes = [f"Nothing is on {NAMES[item.network]} yet. To send it: postbundle publish {name}"]
        if item.publish_at:
            notes.append("Its date does not send it yet: publish it yourself")
        if item.ai_generated is None:
            notes.append("ai_generated is not declared: set it if realistic parts are AI-made")
        row = PostStatus(
            asset_path=item.asset_path, account=item.account, status="held", notes=notes
        )
        journal.record(bundle_id, row)
    journal.save_held(*key, held)


def _changed(held: Held, bundle_id: str, config: Path) -> bool:
    """Whether the creator would now find something else in the bundle than what is held."""
    now = plan(held.bundle, _NoProbe(), config)
    try:
        return (
            now.bundle_id != bundle_id
            or held.post not in now.posts
            or _sha256(bundle_file(held.bundle, held.post.asset_path)) != held.asset_sha256
        )
    except (OSError, RuleBroken):
        return True


def _sha256(path: Path) -> str:
    with path.open("rb") as asset:
        return hashlib.file_digest(asset, "sha256").hexdigest()


def _create(
    bundle: Path,
    bundle_id: str,
    item: PlannedPost,
    journal: Journal,
    publishers: Mapping[Network, Publisher],
    retry_unknown: bool,
) -> None:
    result = PostStatus(asset_path=item.asset_path, account=item.account, status="uploading")
    key: Key = (bundle_id, item.asset_path, item.account)
    journal.record(bundle_id, result)

    def save(checkpoint: Checkpoint) -> None:
        journal.save_checkpoint(*key, checkpoint)

    created = None
    try:
        created = publishers[item.network].create(
            item,
            bundle_file(bundle, item.asset_path),
            journal.checkpoint(*key),
            save,
            retry_unknown,
        )
        result.status = created.status
    except (PublishError, RuleBroken) as error:
        result.status = "unknown" if isinstance(error, OutcomeUnknown) else "failed"
        result.error = str(error)
        created = error.created if isinstance(error, PublishError) else None
    if created:
        result.network_id, result.url, result.notes = created.network_id, created.url, created.notes
    journal.record(bundle_id, result)
    if result.status in ("draft", "public"):
        journal.save_checkpoint(*key, None)
        journal.save_held(*key, None)


def _cannot_post(
    to_do: list[PlannedPost], publishers: Mapping[Network, Publisher], publishing: bool = False
) -> list[Problem]:
    """What only the adapters know, asked before the first upload. A post that is only going to be
    held needs no login yet."""
    errors = []
    accounts: dict[str, str | None] = {}
    for item in to_do:
        publisher = publishers.get(item.network)
        broken = (
            publisher.refusal(item)
            if publisher
            else ("network_unsupported", f"postbundle cannot post to {NAMES[item.network]} yet")
        )
        if publisher and not broken and (publishing or not publisher.holds(item)):
            if item.account not in accounts:
                accounts[item.account] = publisher.account_problem(item.account)
            if problem := accounts[item.account]:
                broken = ("account_not_ready", problem)
        if broken:
            errors.append(
                Problem(
                    rule=broken[0],
                    message=broken[1],
                    asset=item.asset,
                    account=item.account,
                    network=item.network,
                )
            )
    return errors


def _by_key(journal: Journal, bundle_id: str) -> dict[tuple[str, str], PostStatus]:
    return {(row.asset_path, row.account): row for row in journal.posts(bundle_id)}


def _status(rows: dict[tuple[str, str], PostStatus], item: PlannedPost) -> PostStatus:
    return rows.get(
        (item.asset_path, item.account),
        PostStatus(asset_path=item.asset_path, account=item.account),
    )


def _report(planned: Plan, journal: Journal) -> Report:
    """The manifest's posts in its order, then any the journal has that it no longer lists."""
    assert planned.bundle_id is not None
    rows = _by_key(journal, planned.bundle_id)
    listed = [_status(rows, item) for item in planned.posts]
    keys = {(row.asset_path, row.account) for row in listed}
    others = [row for key, row in rows.items() if key not in keys]
    return Report(valid=True, errors=[], bundle_id=planned.bundle_id, posts=listed + others)


def _refused(bundle_id: str | None, errors: list[Problem]) -> Report:
    return Report(valid=False, errors=errors, bundle_id=bundle_id, posts=[])


def _journal_problem(state: Path, error: Exception) -> Problem:
    return Problem(rule="journal_unusable", message=f"cannot use the journal in {state}: {error}")

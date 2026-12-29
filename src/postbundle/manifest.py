"""The manifest, `post.yaml`: its models, its published JSON Schema and how it is read.

After changing a model, publish the schema again:
`uv run python -m postbundle.manifest > docs/post.schema.json`
"""

import json
import os
import unicodedata
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

MANIFEST_NAME = "post.yaml"

Network = Literal["youtube", "instagram", "tiktok"]
Mode = Literal["draft", "scheduled", "public"]
Privacy = Literal["private", "unlisted", "public"]
AccountRef = Annotated[
    str,
    Field(
        pattern=r"^(youtube|instagram|tiktok):[A-Za-z0-9_-]+$",
        description="An account from the user's config, as network:name.",
    ),
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Metadata(_Model):
    """What a post says and how it is labelled. A label left out is not declared to the network."""

    title: str | None = Field(default=None, description="The video's title on YouTube.")
    description: str | None = Field(
        default=None, description="YouTube's description; the caption on Instagram and TikTok."
    )
    tags: list[str] | None = Field(
        default=None, description="YouTube's keyword tags; on TikTok, hashtags to paste."
    )
    ai_generated: bool | None = Field(default=None, description="The network's AI-generated label.")
    made_for_kids: bool | None = Field(
        default=None, description="Directed at children. YouTube needs true or false."
    )
    paid_placement: bool | None = Field(
        default=None,
        description="Contains paid product placement. YouTube needs true or false; on "
        "Instagram, true sets the paid partnership label.",
    )
    category: Annotated[int, Field(ge=1)] | None = Field(
        default=None, description="YouTube's category ID, for example 28 for Science & Technology."
    )
    playlist: str | None = Field(
        default=None, description="YouTube: ID of the playlist to add it to."
    )
    thumbnail: str | None = Field(
        default=None,
        description="YouTube: name, under `assets`, of the JPEG or PNG to set as the thumbnail.",
    )
    privacy: Privacy | None = Field(
        default=None,
        description="YouTube: who sees the video once it is live. A draft is always private and "
        "a scheduled post goes public; only `mode: public` can be `unlisted`.",
    )


class Layer(Metadata):
    """Metadata at one level. The post wins over its account, then its network, then defaults."""

    variables: dict[str, str | int | float] = Field(
        default={},
        description="Values for {{name}} in title, description and tags; names are yours.",
    )


class Asset(_Model):
    path: str = Field(description="The file, relative to the bundle folder and inside it.")
    public_url: Annotated[str, Field(pattern=r"^https://\S+$")] | None = Field(
        default=None,
        description="Where the same file is already public. Instagram takes an image only by URL.",
    )


class Post(Layer):
    """One asset going to one account."""

    asset: str = Field(description="The asset's name under `assets`.")
    account: AccountRef
    mode: Mode = "draft"
    publish_at: AwareDatetime | None = Field(
        default=None, description="ISO 8601 with its timezone; only with `mode: scheduled`."
    )


class Manifest(_Model):
    """A postbundle bundle: its assets and the posts to create from them."""

    id: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")] = Field(
        description="Names the bundle in the journal. Changing it makes every post a new one."
    )
    assets: dict[str, Asset]
    defaults: Layer = Layer()
    networks: dict[Network, Layer] = {}
    accounts: dict[AccountRef, Layer] = {}
    posts: list[Post] = Field(min_length=1)


class Problem(BaseModel):
    """One broken rule, and which asset, account and network broke it."""

    rule: str
    message: str
    asset: str | None = None
    account: str | None = None
    network: str | None = None


class ManifestError(Exception):
    def __init__(self, problems: list[Problem]) -> None:
        self.problems = problems


class RuleBroken(Exception):
    """A post cannot go out as written: the rule, and why."""

    def __init__(self, rule: str, message: str) -> None:
        super().__init__(message)
        self.rule, self.message = rule, message


def same_name(path: str, other: str) -> bool:
    """Whether macOS takes both for one path: it ignores case and Unicode form."""
    first, second = (unicodedata.normalize("NFC", text).casefold() for text in (path, other))
    return first == second


def bundle_file(bundle: Path, relative: str) -> Path:
    """The real path of a file in the bundle, spelled as on disk however it was typed. Symlinks are
    followed, so none can lead outside."""
    try:
        root = bundle.resolve()
        path = (root / relative).resolve()
        inside, found = path.is_relative_to(root), path.is_file()
        if inside and found:
            parts, path = path.relative_to(root).parts, root
            for part in parts:
                names = os.listdir(path)
                if part not in names:
                    part = next((name for name in names if same_name(name, part)), part)
                path /= part
    except (OSError, ValueError, RuntimeError):
        inside, found = True, False
    if not inside:
        raise RuleBroken("asset_outside_bundle", f"{relative} is outside the bundle folder")
    if not found:
        raise RuleBroken("asset_not_found", f"{relative} is not a file in {bundle}")
    return path


class _Loader(yaml.SafeLoader):
    """Safe YAML limited to what JSON can say, so the file means what the JSON Schema checks.

    Dates stay text, a key given twice is refused instead of dropped, and so are aliases, which
    a small file can use to expand into gigabytes.
    """

    yaml_implicit_resolvers = {
        first: [pair for pair in pairs if pair[0] != "tag:yaml.org,2002:timestamp"]
        for first, pairs in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.AliasEvent):
            mark = self.peek_event().start_mark  # type: ignore[no-untyped-call]
            raise yaml.MarkedYAMLError(problem="aliases are not supported", problem_mark=mark)
        return super().compose_node(parent, index)

    def construct_mapping(self, node: Any, deep: bool = False) -> dict[Any, Any]:
        seen = set()
        for key in (key for key, _ in node.value if isinstance(key, yaml.ScalarNode)):
            if key.value in seen:
                raise yaml.MarkedYAMLError(
                    problem=f"duplicate key {key.value!r}", problem_mark=key.start_mark
                )
            seen.add(key.value)
        return super().construct_mapping(node, deep)


def load_manifest(bundle: Path) -> Manifest:
    try:
        loader = _Loader(bundle_file(bundle, MANIFEST_NAME).read_text(encoding="utf-8"))
        data = loader.get_single_data()
        text = json.dumps(data)
    except (
        RuleBroken,
        OSError,
        ValueError,
        TypeError,
        RecursionError,
        yaml.YAMLError,
    ) as error:
        message = f"cannot read {MANIFEST_NAME}: {error}"
        raise ManifestError([Problem(rule="invalid_manifest", message=message)]) from error
    try:
        return Manifest.model_validate_json(text)
    except ValidationError as error:
        problems = [_schema_problem(data, e["loc"], e["msg"]) for e in error.errors()]
        raise ManifestError(problems) from error


def _schema_problem(data: Any, loc: tuple[int | str, ...], message: str) -> Problem:
    problem = Problem(
        rule="invalid_manifest", message=": ".join(filter(None, [".".join(map(str, loc)), message]))
    )
    match loc:
        case ("posts", int(index), *_) if isinstance(post := data["posts"][index], dict):
            asset, account = post.get("asset"), post.get("account")
            problem.asset = asset if isinstance(asset, str) else None
            if isinstance(account, str):
                problem.account, problem.network = account, account.partition(":")[0]
    return problem


if __name__ == "__main__":
    print(json.dumps(Manifest.model_json_schema(), indent=2))

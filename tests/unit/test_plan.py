"""The core's `plan` and `validate`, called with a bundle on disk and a fake MediaProbe."""

import dataclasses
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fake_server import FakeClock

from postbundle.bundle import Plan, plan
from postbundle.ports import MediaInfo, ProbeError
from postbundle.posting import validate

LONG = MediaInfo(
    kind="video",
    container="MP4/MOV",
    video_codec="h264",
    audio_codec="aac",
    width_px=1920,
    height_px=1080,
    duration_seconds=600,
    frames_per_second=30,
    size_bytes=50_000_000,
)
SHORT = dataclasses.replace(LONG, width_px=1080, height_px=1920, duration_seconds=30)
COVER = MediaInfo(
    kind="image",
    container="JPEG",
    video_codec="mjpeg",
    width_px=1080,
    height_px=1350,
    size_bytes=500_000,
)


class FakeProbe:
    def __init__(self, **media: MediaInfo) -> None:
        self.media = {"long.mp4": LONG, "short.mp4": SHORT, "cover.jpg": COVER} | {
            name.replace("_", "."): info for name, info in media.items()
        }

    def probe(self, path: Path) -> MediaInfo:
        if path.name not in self.media:
            raise ProbeError("not a video or an image")
        return self.media[path.name]


class Workspace:
    def __init__(self, root: Path) -> None:
        self.bundle = root / "bundle"
        self.bundle.mkdir()
        for name in ("long.mp4", "short.mp4", "cover.jpg", "notes.txt"):
            (self.bundle / name).touch()
        self.config = root / "config.toml"
        self.config.write_text(
            "[accounts.youtube.es]\n[accounts.youtube.en]\n"
            "[accounts.instagram.brand]\n[accounts.tiktok.brand]\n"
        )

    def plan(self, manifest: str, probe: FakeProbe | None = None) -> Plan:
        (self.bundle / "post.yaml").write_text(manifest)
        return plan(self.bundle, probe or FakeProbe(), self.config)

    def problems(
        self, manifest: str, probe: FakeProbe | None = None
    ) -> list[tuple[str | None, ...]]:
        return [(e.rule, e.asset, e.account, e.network) for e in self.plan(manifest, probe).errors]


@pytest.fixture
def workspace(tmp_path: Path) -> Workspace:
    return Workspace(tmp_path)


ASSETS = """
id: launch
assets:
  long: {path: long.mp4}
  short: {path: short.mp4}
  cover: {path: cover.jpg, public_url: "https://example.com/cover.jpg"}
  notes: {path: notes.txt}
"""
# YouTube needs both of these declared, one way or the other.
DECLARED = "networks: {youtube: {made_for_kids: false, paid_placement: false}}\n"
MANIFEST = ASSETS + DECLARED


def test_plan_lists_every_post_with_its_resolved_metadata_mode_and_date(
    workspace: Workspace,
) -> None:
    result = workspace.plan(
        ASSETS
        + """
defaults:
  title: "Launch: {{ product }}"
  description: From the defaults
  tags: [launch, "{{product}}"]
  ai_generated: true
  variables: {product: Widget, episode: 1}
networks:
  youtube: {category: 28, made_for_kids: false, paid_placement: false,
            description: "Episode {{episode}}"}
accounts:
  "youtube:es": {title: "Lanzamiento: {{product}}", variables: {product: Aparato}}
posts:
  - {asset: long, account: "youtube:es", variables: {episode: 7}}
  - {asset: long, account: "youtube:en", mode: scheduled, publish_at: 2027-03-01T09:00:00-05:00}
  - {asset: short, account: "youtube:en", mode: public, privacy: unlisted, title: Short,
     paid_placement: true, playlist: PL1}
  - {asset: cover, account: "instagram:brand", description: null}
"""
    )

    assert result.errors == []
    assert result.valid
    assert result.bundle_id == "launch"
    es, en, short, cover = result.posts

    assert (es.asset, es.asset_path, es.account, es.network) == (
        "long",
        "long.mp4",
        "youtube:es",
        "youtube",
    )
    assert (es.mode, es.publish_at, es.privacy) == ("draft", None, "private")
    assert es.title == "Lanzamiento: Aparato"
    assert es.description == "Episode 7"
    assert es.tags == ["launch", "Aparato"]
    assert (es.ai_generated, es.made_for_kids, es.category) == (True, False, 28)
    assert es.paid_placement is False

    assert en.title == "Launch: Widget"
    assert en.description == "Episode 1"
    assert (en.mode, en.privacy) == ("scheduled", "public")
    assert en.publish_at == datetime(2027, 3, 1, 14, tzinfo=UTC)

    assert (short.mode, short.privacy, short.title) == ("public", "unlisted", "Short")
    assert (short.paid_placement, short.playlist) == (True, "PL1")

    assert (cover.network, cover.public_url) == ("instagram", "https://example.com/cover.jpg")
    assert (cover.description, cover.category, cover.privacy) == (None, None, None)


def test_validate_returns_the_errors_without_the_posts(workspace: Workspace) -> None:
    workspace.plan(MANIFEST + 'posts: [{asset: long, account: "youtube:es"}]')
    result = validate(
        workspace.bundle, FakeProbe(), workspace.config, workspace.bundle / "state", FakeClock()
    )
    assert not result.valid
    assert [(e.rule, e.asset, e.account, e.network) for e in result.errors] == [
        ("title_missing", "long", "youtube:es", "youtube")
    ]


@pytest.mark.parametrize(
    ("post", "rule"),
    [
        ("mode: scheduled", "scheduled_without_date"),
        ("publish_at: 2027-03-01T09:00:00Z", "date_without_scheduled"),
        ("mode: public, publish_at: 2027-03-01T09:00:00Z", "date_without_scheduled"),
        ("privacy: public", "privacy_conflicts_with_mode"),
        ("privacy: unlisted", "privacy_conflicts_with_mode"),
        ("mode: public, privacy: private", "privacy_conflicts_with_mode"),
        (
            "mode: scheduled, publish_at: 2027-03-01T09:00:00Z, privacy: unlisted",
            "privacy_conflicts_with_mode",
        ),
        ('description: "{{ nope }}"', "undefined_variable"),
        ("tags: ['{{nope-2}}']", "undefined_variable"),
    ],
)
def test_a_wrong_post_is_an_error_that_names_it(workspace: Workspace, post: str, rule: str) -> None:
    manifest = MANIFEST + f'posts: [{{asset: long, account: "youtube:es", title: T, {post}}}]'
    assert workspace.problems(manifest) == [(rule, "long", "youtube:es", "youtube")]


def test_variable_values_are_text_and_are_never_expanded_again(workspace: Workspace) -> None:
    result = workspace.plan(
        MANIFEST
        + 'posts: [{asset: long, account: "youtube:es", title: "{{a}}", '
        + 'variables: {a: "{{b}}", b: no}}]'.replace("b: no", 'b: "no"')
    )
    assert result.errors == []
    assert result.posts[0].title == "{{b}}"


def test_an_unknown_account_is_an_error_in_posts_and_in_overrides(workspace: Workspace) -> None:
    manifest = (
        MANIFEST
        + 'accounts: {"tiktok:typo": {title: T}}\n'
        + 'posts: [{asset: long, account: "youtube:fr", title: T}]'
    )
    assert workspace.problems(manifest) == [
        ("unknown_account", None, "tiktok:typo", "tiktok"),
        ("unknown_account", "long", "youtube:fr", "youtube"),
    ]


def test_without_a_config_file_every_account_is_unknown(workspace: Workspace) -> None:
    workspace.config.unlink()
    manifest = MANIFEST + 'posts: [{asset: long, account: "youtube:es", title: T}]'
    [error] = workspace.plan(manifest).errors
    assert error.rule == "unknown_account"
    assert str(workspace.config) in error.message


@pytest.mark.parametrize("field", ["made_for_kids", "paid_placement"])
def test_a_youtube_post_must_declare_what_youtube_needs_to_know(
    workspace: Workspace, field: str
) -> None:
    declared = {"made_for_kids": True, "paid_placement": True} | {field: None}
    post = json.dumps({"asset": "long", "account": "youtube:es", "title": "T"} | declared)
    [error] = workspace.plan(ASSETS + f"posts: [{post}]").errors
    assert (error.rule, error.asset, error.account) == (f"{field}_undeclared", "long", "youtube:es")
    assert field in error.message


@pytest.mark.parametrize(
    "text", ["[accounts.youtube]\nes = 1", "not toml", "accounts = 3", "[accounts]\nyoutube = 1"]
)
def test_a_broken_config_is_one_error(workspace: Workspace, text: str) -> None:
    workspace.config.write_text(text)
    manifest = MANIFEST + 'posts: [{asset: long, account: "youtube:es", title: T}]'
    assert workspace.problems(manifest) == [("invalid_config", None, None, None)]


@pytest.mark.parametrize(
    ("width_px", "height_px", "duration_seconds", "short"),
    [
        (1080, 1920, 180, True),
        (1080, 1080, 60, True),
        (1080, 1920, 180.5, False),
        (1920, 1080, 30, False),
    ],
)
def test_a_square_or_vertical_video_of_up_to_three_minutes_is_a_short(
    workspace: Workspace, width_px: int, height_px: int, duration_seconds: float, short: bool
) -> None:
    video = dataclasses.replace(
        LONG, width_px=width_px, height_px=height_px, duration_seconds=duration_seconds
    )
    manifest = MANIFEST + (
        'posts: [{asset: long, account: "youtube:es", title: T}, '
        '{asset: cover, account: "instagram:brand"}]'
    )
    result = workspace.plan(manifest, FakeProbe(long_mp4=video))
    assert result.valid
    assert [post.short for post in result.posts] == [short, None]


def test_a_thumbnail_is_an_asset_and_only_youtube_takes_it(workspace: Workspace) -> None:
    manifest = MANIFEST + (
        'accounts: {"youtube:es": {title: T, thumbnail: cover}}\n'
        'posts: [{asset: long, account: "youtube:es"}, '
        '{asset: short, account: "tiktok:brand", thumbnail: cover}]'
    )
    result = workspace.plan(manifest)
    assert result.valid
    assert [post.thumbnail_path for post in result.posts] == ["cover.jpg", None]


@pytest.mark.parametrize(
    ("asset", "change", "rule"),
    [
        ("long", {"container": "WebP"}, "thumbnail_format"),
        ("long", {"kind": "video", "container": "MP4/MOV"}, "thumbnail_format"),
        ("long", {"size_bytes": 50_000_001}, "thumbnail_size"),
        ("long", {"width_px": 639}, "thumbnail_dimensions"),
        ("long", {"width_px": 640, "height_px": 360}, None),
        ("short", {"width_px": 360, "height_px": 640}, None),
        ("short", {"width_px": 640, "height_px": 639}, "thumbnail_dimensions"),
    ],
)
def test_thumbnail_limits(
    workspace: Workspace, asset: str, change: dict[str, Any], rule: str | None
) -> None:
    cover = dataclasses.replace(COVER, **change)
    post = f'{{asset: {asset}, account: "youtube:es", title: T, thumbnail: cover}}'
    problems = workspace.problems(MANIFEST + f"posts: [{post}]", FakeProbe(cover_jpg=cover))
    assert problems == ([(rule, "cover", "youtube:es", "youtube")] if rule else [])


@pytest.mark.parametrize(
    ("path", "rule"),
    [
        ("../secret.png", "asset_outside_bundle"),
        ("link.png", "asset_outside_bundle"),
        ("missing.png", "asset_not_found"),
        ("notes.txt", "asset_unreadable"),
    ],
)
def test_a_thumbnail_must_be_an_image_inside_the_bundle(
    workspace: Workspace, path: str, rule: str
) -> None:
    secret = workspace.bundle.parent / "secret.png"
    secret.touch()
    (workspace.bundle / "link.png").symlink_to(secret)
    manifest = MANIFEST.replace("path: cover.jpg", f"path: {path}") + (
        'posts: [{asset: long, account: "youtube:es", title: T, thumbnail: cover}]'
    )
    probe = FakeProbe(**{"secret_png": COVER, "link_png": COVER})
    assert workspace.problems(manifest, probe) == [(rule, "cover", "youtube:es", "youtube")]


def test_an_undeclared_thumbnail_is_an_error(workspace: Workspace) -> None:
    post = '{asset: long, account: "youtube:es", title: T, thumbnail: nope}'
    assert workspace.problems(MANIFEST + f"posts: [{post}]") == [
        ("unknown_asset", "nope", "youtube:es", "youtube")
    ]


def test_tiktok_takes_only_drafts(workspace: Workspace) -> None:
    manifest = MANIFEST + 'posts: [{asset: short, account: "tiktok:brand", mode: public}]'
    assert workspace.problems(manifest) == [("mode_unsupported", "short", "tiktok:brand", "tiktok")]


def test_the_same_file_twice_for_one_account_is_a_duplicate(workspace: Workspace) -> None:
    manifest = """
id: launch
assets: {a: {path: long.mp4}, b: {path: ./long.mp4}}
defaults: {title: T, made_for_kids: false, paid_placement: false}
posts: [{asset: a, account: "youtube:es"}, {asset: b, account: "youtube:es"},
        {asset: b, account: "youtube:en"}]
"""
    assert workspace.problems(manifest) == [("duplicate_post", "b", "youtube:es", "youtube")]


def test_an_undeclared_asset_is_an_error(workspace: Workspace) -> None:
    manifest = MANIFEST + 'posts: [{asset: nope, account: "youtube:es", title: T}]'
    assert workspace.problems(manifest) == [("unknown_asset", "nope", "youtube:es", "youtube")]


@pytest.mark.parametrize(
    ("path", "rule"),
    [
        ("../secret.mp4", "asset_outside_bundle"),
        ("{root}/secret.mp4", "asset_outside_bundle"),
        ("link.mp4", "asset_outside_bundle"),
        ("missing.mp4", "asset_not_found"),
        (".", "asset_not_found"),
        ("bad\\0.mp4", "asset_not_found"),
        ("broken.mp4", "asset_unreadable"),
    ],
)
def test_an_asset_must_be_a_readable_file_inside_the_bundle(
    workspace: Workspace, path: str, rule: str
) -> None:
    root = workspace.bundle.parent
    (root / "secret.mp4").touch()
    (workspace.bundle / "link.mp4").symlink_to(root / "secret.mp4")
    (workspace.bundle / "broken.mp4").touch()
    probe = FakeProbe(secret_mp4=LONG)
    manifest = f"""
id: launch
assets: {{a: {{path: "{path.replace("{root}", str(root))}"}}}}
posts: [{{asset: a, account: "youtube:es", title: T, made_for_kids: false, paid_placement: false}}]
"""
    assert workspace.problems(manifest, probe) == [(rule, "a", "youtube:es", "youtube")]


@pytest.mark.parametrize(
    ("manifest", "expected"),
    [
        ("id: [", "post.yaml"),
        ("- a list", "object"),
        ("id: launch\nassets: {}\nposts: []", "posts"),
        (MANIFEST + "posts: [{asset: long, account: es}]", "posts.0.account"),
        (MANIFEST + 'posts: [{asset: long, account: "youtube:es", titel: T}]', "posts.0.titel"),
        (MANIFEST + 'posts: [{asset: long, account: "youtube:es", title: 3}]', "posts.0.title"),
        (
            MANIFEST
            + 'posts: [{asset: long, account: "youtube:es", publish_at: 2027-03-01T09:00:00}]',
            "timezone",
        ),
        (
            MANIFEST + 'posts: [{asset: long, account: "youtube:es", publish_at: 1800000000}]',
            "posts.0.publish_at",
        ),
        # mode is set post by post, so nothing goes public by inheritance
        (MANIFEST + 'defaults: {mode: public}\nposts: [{asset: a, account: "youtube:es"}]', "mode"),
        ("id: a\nid: b", "duplicate key"),
        ("a: &x [1]\nb: *x", "alias"),
        ("id: !!binary aGk=", "post.yaml"),
        ("id: !!python/object/apply:os.system ['true']", "post.yaml"),
        ("[" * 5000, "post.yaml"),
    ],
)
def test_a_manifest_that_breaks_the_schema_is_an_error_that_says_where(
    workspace: Workspace, manifest: str, expected: str
) -> None:
    result = workspace.plan(manifest)
    assert not result.valid
    assert result.posts == []
    assert {e.rule for e in result.errors} == {"invalid_manifest"}
    assert expected in " ".join(e.message for e in result.errors)


def test_a_schema_error_in_a_post_names_its_asset_and_account(workspace: Workspace) -> None:
    manifest = MANIFEST + 'posts: [{asset: long, account: "youtube:es", mode: later}]'
    assert workspace.problems(manifest) == [("invalid_manifest", "long", "youtube:es", "youtube")]


def test_a_folder_without_a_manifest_is_an_error(tmp_path: Path) -> None:
    result = plan(tmp_path / "nope", FakeProbe(), tmp_path / "config.toml")
    assert [e.rule for e in result.errors] == ["invalid_manifest"]


HOUR = 3600


def rules_broken(workspace: Workspace, account: str, media: MediaInfo) -> list[str]:
    manifest = MANIFEST + f'posts: [{{asset: long, account: "{account}", title: T}}]'
    manifest = manifest.replace("long.mp4", 'long.mp4, public_url: "https://example.com/a"')
    errors = workspace.plan(manifest, FakeProbe(long_mp4=media)).errors
    assert all((e.asset, e.account) == ("long", account) for e in errors)
    return [e.rule for e in errors]


@pytest.mark.parametrize(
    ("account", "media", "changes"),
    [
        ("youtube:es", LONG, {}),
        ("youtube:es", SHORT, {}),
        ("youtube:es", LONG, {"video_codec": "prores", "audio_codec": "pcm_s16le"}),
        ("youtube:es", LONG, {"duration_seconds": 12 * HOUR}),
        ("instagram:brand", SHORT, {}),
        ("instagram:brand", SHORT, {"audio_codec": None, "video_codec": "hevc"}),
        ("instagram:brand", SHORT, {"duration_seconds": 3}),
        ("instagram:brand", SHORT, {"duration_seconds": 900}),
        ("instagram:brand", COVER, {}),
        ("instagram:brand", COVER, {"width_px": 1200, "height_px": 628}),
        ("tiktok:brand", SHORT, {"container": "WebM/MKV", "video_codec": "vp9"}),
        ("tiktok:brand", SHORT, {"duration_seconds": 600}),
    ],
)
def test_media_within_the_limits_passes(
    workspace: Workspace, account: str, media: MediaInfo, changes: dict[str, object]
) -> None:
    assert rules_broken(workspace, account, dataclasses.replace(media, **changes)) == []  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("account", "media", "changes", "rule"),
    [
        ("youtube:es", LONG, {"duration_seconds": 12 * HOUR + 1}, "duration"),
        ("youtube:es", LONG, {"size_bytes": 257_000_000_000}, "file_size"),
        ("youtube:es", COVER, {}, "kind_unsupported"),
        ("instagram:brand", SHORT, {"duration_seconds": 2.9}, "duration"),
        ("instagram:brand", SHORT, {"duration_seconds": 901}, "duration"),
        ("instagram:brand", SHORT, {"size_bytes": 301_000_000}, "file_size"),
        ("instagram:brand", SHORT, {"container": "WebM/MKV"}, "container"),
        ("instagram:brand", SHORT, {"video_codec": "vp9"}, "video_codec"),
        ("instagram:brand", SHORT, {"audio_codec": "opus"}, "audio_codec"),
        ("instagram:brand", SHORT, {"frames_per_second": 15}, "frame_rate"),
        ("instagram:brand", SHORT, {"width_px": 2160, "height_px": 3840}, "dimensions"),
        ("instagram:brand", SHORT, {"width_px": 1920, "height_px": 100}, "aspect_ratio"),
        ("instagram:brand", COVER, {"container": "PNG"}, "container"),
        ("instagram:brand", COVER, {"size_bytes": 8_100_000}, "file_size"),
        ("instagram:brand", COVER, {"height_px": 1920}, "aspect_ratio"),
        ("instagram:brand", COVER, {"width_px": 3000}, "aspect_ratio"),
        ("tiktok:brand", SHORT, {"duration_seconds": 601}, "duration"),
        ("tiktok:brand", SHORT, {"size_bytes": 4_100_000_000}, "file_size"),
        ("tiktok:brand", SHORT, {"container": "AVI"}, "container"),
        ("tiktok:brand", SHORT, {"video_codec": "av1"}, "video_codec"),
        ("tiktok:brand", SHORT, {"frames_per_second": 120}, "frame_rate"),
        ("tiktok:brand", SHORT, {"width_px": 240}, "dimensions"),
        ("tiktok:brand", SHORT, {"height_px": 4320}, "dimensions"),
        ("tiktok:brand", COVER, {}, "kind_unsupported"),
    ],
)
def test_media_over_a_limit_breaks_that_rule(
    workspace: Workspace, account: str, media: MediaInfo, changes: dict[str, object], rule: str
) -> None:
    changed = dataclasses.replace(media, **changes)  # type: ignore[arg-type]
    assert rules_broken(workspace, account, changed) == [rule]


@pytest.mark.parametrize("account", ["youtube:es", "instagram:brand", "tiktok:brand"])
def test_no_network_takes_a_text_asset(workspace: Workspace, account: str) -> None:
    manifest = MANIFEST + f'posts: [{{asset: notes, account: "{account}", title: T}}]'
    assert [e.rule for e in workspace.plan(manifest).errors] == ["kind_unsupported"]


@pytest.mark.parametrize(
    ("account", "fields", "rules"),
    [
        ("youtube:es", {"title": "x" * 100, "description": "ñ" * 5000}, []),
        ("youtube:es", {"title": "x" * 101}, ["title_length"]),
        ("youtube:es", {"title": "a <b>"}, ["title_characters"]),
        ("youtube:es", {"title": "T", "description": "ñ" * 5001}, ["description_length"]),
        ("youtube:es", {"title": "T", "description": "1 < 2"}, ["description_characters"]),
        # 249 + 1 separator + 250 = 500; a space in a tag costs two more for its quotes
        ("youtube:es", {"title": "T", "tags": ["x" * 249, "y" * 250]}, []),
        ("youtube:es", {"title": "T", "tags": ["x" * 249, "y" * 248 + " y"]}, ["tags_length"]),
        ("instagram:brand", {"description": "x" * 2200}, []),
        ("instagram:brand", {"description": "x" * 2201}, ["description_length"]),
        ("instagram:brand", {"description": "#a " * 30 + "@b " * 20 + "me@example.com"}, []),
        ("instagram:brand", {"description": "#a " * 31}, ["hashtags"]),
        ("instagram:brand", {"description": "@a " * 21}, ["mentions"]),
        ("tiktok:brand", {"description": "x" * 2201}, ["description_length"]),
    ],
)
def test_text_limits(
    workspace: Workspace, account: str, fields: dict[str, object], rules: list[str]
) -> None:
    post = json.dumps({"asset": "short", "account": account} | fields, ensure_ascii=False)
    assert [e.rule for e in workspace.plan(MANIFEST + f"posts: [{post}]").errors] == rules


def test_a_manifest_linked_from_outside_the_bundle_is_refused_unread(workspace: Workspace) -> None:
    secret = workspace.bundle.parent / "secret"
    secret.write_text("key: [hunter2")
    (workspace.bundle / "post.yaml").symlink_to(secret)
    [error] = plan(workspace.bundle, FakeProbe(), workspace.config).errors
    assert error.rule == "invalid_manifest"
    assert "outside the bundle" in error.message
    assert "hunter2" not in error.message

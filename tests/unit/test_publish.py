"""Posts Instagram has no drafts for: `post` holds them, `publish` sends them, `status` tells."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from fake_instagram import (
    CONFIG,
    PAGE_TOKEN,
    FakeInstagram,
    graph_error,
    instagram_at,
    without_secret,
)
from fake_server import FakeClock, MemoryTokens

from postbundle.manifest import Network
from postbundle.ports import MediaInfo, Publisher
from postbundle.posting import Report, post, publish, status

NAME = "launch/a.mp4@instagram:brand"
MANIFEST = """
id: launch
assets: {a: {path: a.mp4}, i: {path: i.jpg}}
defaults: {description: Hello, ai_generated: false}
posts: [{asset: a, account: "instagram:brand"}]
"""
PUBLIC = MANIFEST.replace('brand"}', 'brand", mode: public}')
UNKNOWN = [("POST /media_publish", "drop")]


class Probe:
    def probe(self, path: Path) -> MediaInfo:
        if path.suffix == ".jpg":
            return MediaInfo("image", "JPEG", "mjpeg", 1080, 1080, 5)
        return MediaInfo("video", "MP4/MOV", "h264", 1080, 1920, 5, "aac", 60, 30)


class Creator:
    def __init__(self, root: Path, fake: FakeInstagram) -> None:
        self.fake = fake
        self.bundle, self.config, self.state = root / "bundle", root / "config.toml", root / "s"
        self.bundle.mkdir()
        (self.bundle / "a.mp4").write_bytes(b"video a")
        (self.bundle / "i.jpg").write_bytes(b"\xff\xd8 image")
        self.config.write_text(CONFIG)
        self.tokens = MemoryTokens()
        self.tokens.set("instagram:brand", PAGE_TOKEN)

    def publishers(self) -> dict[Network, Publisher]:
        return {"instagram": instagram_at(self.fake.url, self.config, self.tokens, FakeClock())}

    def post(self, manifest: str = MANIFEST) -> Report:
        (self.bundle / "post.yaml").write_text(manifest)
        return post(self.bundle, Probe(), self.config, self.state, self.publishers())

    def publish(self, name: str = NAME, retry_unknown: bool = False) -> Report:
        return publish(name, self.config, self.state, self.publishers(), retry_unknown)

    def status(self) -> str:
        [row] = status(self.bundle, self.config, self.state).posts
        return row.status


@pytest.fixture
def creator(tmp_path: Path) -> Iterator[Creator]:
    with FakeInstagram() as fake:
        yield Creator(tmp_path, fake)


def rules(report: Report) -> list[str]:
    assert report.valid is not bool(report.errors)
    return [error.rule for error in report.errors]


def test_a_draft_is_held_without_calling_instagram_and_publish_sends_it(creator: Creator) -> None:
    [held] = creator.post().posts
    assert (held.status, held.network_id, held.url) == ("held", None, None)
    assert f"postbundle publish {NAME}" in held.notes[0]
    assert creator.fake.requests == []

    [out] = creator.publish().posts
    assert (out.status, out.url) == ("public", "https://www.instagram.com/reel/900/")
    assert out.notes == []
    assert creator.fake.containers[0].fields["caption"] == "Hello"
    assert creator.status() == "public"

    requests = len(creator.fake.requests)  # neither command sends it a second time
    assert creator.publish().posts == creator.post().posts == [out]
    assert len(creator.fake.requests) == requests


def test_a_draft_can_be_held_before_the_account_is_connected(creator: Creator) -> None:
    creator.tokens.tokens.clear()
    assert creator.post().posts[0].status == "held"
    assert rules(creator.publish()) == ["account_not_ready"]
    assert creator.status() == "held"


def test_a_scheduled_post_is_held_with_its_date(creator: Creator) -> None:
    date = "2035-01-15T09:00:00-05:00"
    result = creator.post(
        MANIFEST.replace('brand"}', f'brand", mode: scheduled, publish_at: {date}}}')
    )
    [held] = result.posts
    assert held.status == "held" and held.publish_at and held.publish_at.isoformat() == date
    assert status(creator.bundle, creator.config, creator.state) == result
    assert creator.fake.requests == []


def test_public_goes_out_at_once_and_only_when_said(creator: Creator) -> None:
    [out] = creator.post(PUBLIC).posts
    assert (out.status, out.url) == ("public", "https://www.instagram.com/reel/900/")
    assert creator.fake.published == [0]


@pytest.mark.parametrize("change", ["caption", "asset", "dropped", "no_manifest", "no_bundle"])
def test_a_bundle_that_changed_since_the_hold_is_not_published(
    creator: Creator, change: str
) -> None:
    creator.post()
    manifest = creator.bundle / "post.yaml"
    match change:
        case "caption":
            manifest.write_text(MANIFEST.replace("Hello", "Edited"))
        case "asset":
            (creator.bundle / "a.mp4").write_bytes(b"video b")
        case "dropped":
            manifest.write_text(MANIFEST.replace("[{asset: a", "[{asset: i"))
        case "no_manifest":
            manifest.unlink()
        case "no_bundle":
            creator.bundle.rename(creator.bundle.with_name("moved"))
    assert rules(creator.publish()) == ["changed_since_held"]
    assert creator.fake.containers == []


def test_posting_again_holds_the_edited_post(creator: Creator) -> None:
    creator.post()
    (creator.bundle / "a.mp4").write_bytes(b"video b")
    assert creator.post(MANIFEST.replace("Hello", "Edited")).posts[0].status == "held"
    assert creator.publish().posts[0].status == "public"
    [reel] = creator.fake.containers
    assert (reel.fields["caption"], reel.data) == ("Edited", b"video b")


def test_a_failed_publish_says_why_and_can_be_repeated(creator: Creator) -> None:
    creator.post()
    creator.fake.faults = [("POST /media_publish", graph_error(9, "Daily limit reached")[:2])]
    [failed] = creator.publish().posts
    assert failed.status == "failed" and "Daily limit" in str(failed.error)
    assert creator.publish().posts[0].status == "public"
    assert len(creator.fake.containers) == 1


@pytest.mark.parametrize("manifest", [MANIFEST, PUBLIC])
def test_an_unknown_post_is_never_repeated_without_the_creators_word(
    creator: Creator, manifest: str
) -> None:
    creator.fake.faults = list(UNKNOWN)
    creator.post(manifest)
    if manifest == MANIFEST:
        creator.publish()
    assert creator.status() == "unknown"
    assert creator.post(manifest).posts[0].status == "unknown"
    if manifest == MANIFEST:
        assert creator.publish().posts[0].status == "unknown"
        assert len(creator.fake.sent("POST /media_publish")) == 1
        assert creator.publish(retry_unknown=True).posts[0].status == "public"
    assert len(creator.fake.containers) == 1


def test_publish_takes_only_a_held_post(creator: Creator) -> None:
    creator.post()
    for name in ("launch", "launch/b.mp4@instagram:brand", "other/a.mp4@instagram:brand"):
        assert rules(creator.publish(name)) == ["unknown_post"]
    assert creator.fake.requests == []


def test_an_image_without_its_public_url_is_an_error_naming_the_asset(creator: Creator) -> None:
    image = MANIFEST.replace("[{asset: a", "[{asset: i")
    result = creator.post(image)
    assert [(e.rule, e.asset, e.account) for e in result.errors] == [
        ("public_url_missing", "i", "instagram:brand")
    ]
    assert "'i'" in result.errors[0].message
    url = 'public_url: "https://example.com/i.jpg"'
    assert creator.post(image.replace("i.jpg", f"i.jpg, {url}")).posts[0].status == "held"
    assert creator.publish("launch/i.jpg@instagram:brand").posts[0].status == "public"


def test_the_journal_holds_no_token(creator: Creator) -> None:
    creator.post()
    creator.fake.faults = list(UNKNOWN)
    result = creator.publish()
    for file in creator.state.iterdir():
        assert without_secret(file.read_bytes().decode(errors="replace"))
    assert without_secret(result.model_dump_json())


def test_a_journal_from_the_first_version_keeps_its_rows(creator: Creator) -> None:
    creator.state.mkdir()
    with closing(sqlite3.connect(creator.state / "journal.db")) as db:
        db.execute(
            "CREATE TABLE posts (bundle_id TEXT NOT NULL, asset_path TEXT NOT NULL, account TEXT "
            "NOT NULL, status TEXT NOT NULL, network_id TEXT, url TEXT, error TEXT, notes TEXT NOT "
            "NULL, checkpoint TEXT, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, "
            "PRIMARY KEY (bundle_id, asset_path, account)) STRICT"
        )
        db.execute(
            "INSERT INTO posts (bundle_id, asset_path, account, status, network_id, url, notes) "
            "VALUES ('launch', 'long.mp4', 'youtube:es', 'draft', 'video-0', 'https://u', "
            "'[\"n\"]')"
        )
        db.commit()
    held, old = creator.post().posts
    assert held.status == "held"
    assert (old.asset_path, old.status, old.network_id, old.url, old.notes) == (
        "long.mp4",
        "draft",
        "video-0",
        "https://u",
        ["n"],
    )
    assert rules(creator.publish("launch/long.mp4@youtube:es")) == ["not_held"]

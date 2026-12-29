"""Posts Instagram has no drafts for: `post` holds them, `publish` sends them, `status` tells."""

import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import timedelta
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

from postbundle.journal import Journal, PostStatus
from postbundle.manifest import Network
from postbundle.ports import MediaInfo, Publisher
from postbundle.posting import DueReport, Report, post, publish, run_due, status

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
        self.clock = FakeClock()
        self.tokens = MemoryTokens()
        self.tokens.set("instagram:brand", PAGE_TOKEN)

    def publishers(self) -> dict[Network, Publisher]:
        return {"instagram": instagram_at(self.fake.url, self.config, self.tokens, self.clock)}

    def post(self, manifest: str = MANIFEST, bundle: Path | None = None) -> Report:
        bundle = bundle or self.bundle
        (bundle / "post.yaml").write_text(manifest)
        return post(bundle, Probe(), self.config, self.state, self.publishers(), self.clock)

    def publish(self, name: str = NAME, retry_unknown: bool = False) -> Report:
        return publish(name, self.config, self.state, self.publishers(), self.clock, retry_unknown)

    def run_due(self) -> DueReport:
        return run_due(self.config, self.state, self.publishers(), self.clock)

    def row(self) -> PostStatus:
        [row] = status(self.bundle, self.config, self.state, self.clock).posts
        return row

    def status(self) -> str:
        return self.row().status


@pytest.fixture
def creator(tmp_path: Path) -> Iterator[Creator]:
    with FakeInstagram() as fake:
        yield Creator(tmp_path, fake)


def rules(report: Report | DueReport) -> list[str]:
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
    assert status(creator.bundle, creator.config, creator.state, creator.clock) == result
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


@pytest.mark.parametrize("manifest", [MANIFEST, PUBLIC])
def test_another_folder_with_the_same_id_does_not_replace_what_is_held(
    creator: Creator, tmp_path: Path, manifest: str
) -> None:
    creator.post()
    copy = tmp_path / "copy"
    shutil.copytree(creator.bundle, copy)
    result = creator.post(manifest.replace("Hello", "Other"), copy)
    assert rules(result) == ["held_from_another_folder"]
    assert str(creator.bundle) in result.errors[0].message
    assert str(copy) in result.errors[0].message
    assert creator.fake.requests == []

    (creator.bundle / "post.yaml").write_text("half an edit: [")
    assert rules(creator.post(bundle=copy)) == ["held_from_another_folder"]
    creator.post()
    assert creator.publish().posts[0].status == "public"
    assert creator.fake.containers[0].fields["caption"] == "Hello"


@pytest.mark.parametrize("left_behind", ["nothing", "another id"])
def test_a_moved_folder_is_held_again(creator: Creator, tmp_path: Path, left_behind: str) -> None:
    creator.post()
    old, creator.bundle = creator.bundle, creator.bundle.rename(tmp_path / "moved")
    if left_behind == "another id":
        old.mkdir()
        (old / "post.yaml").write_text(MANIFEST.replace("launch", "next"))
    assert creator.post().posts[0].status == "held"
    assert creator.publish().posts[0].status == "public"


def test_a_post_held_and_named_as_typed_is_the_file_on_disk(creator: Creator) -> None:
    creator.post(MANIFEST.replace("a.mp4", "A.mp4"))
    assert creator.row().asset_path == "a.mp4"
    with closing(sqlite3.connect(creator.state / "journal.db")) as db:  # as an older version did
        db.execute(
            "UPDATE posts SET asset_path = 'A.mp4', held = json_set(held, '$.post.asset_path', "
            "'A.mp4')"
        )
        db.commit()
    assert creator.publish(NAME).posts[0].status == "public"
    assert creator.post().posts[0].status == "public"
    assert len(creator.fake.containers) == 1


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
    again = f"publish {NAME} --retry-unknown" if manifest == MANIFEST else f"--retry-unknown {NAME}"
    assert again in str(creator.row().error)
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


HOUR = timedelta(hours=1)


def dated(date: str = "2026-12-29T13:00:00Z", manifest: str = MANIFEST) -> str:
    """The clock starts at 12:00Z."""
    return manifest.replace('brand"}', f'brand", mode: scheduled, publish_at: {date}}}')


def test_run_due_sends_a_post_once_its_date_has_passed_and_never_twice(creator: Creator) -> None:
    [held] = creator.post(dated("2026-12-29T08:00:00-05:00")).posts
    assert any("postbundle schedule install" in note for note in held.notes)
    assert creator.run_due().posts == []
    assert creator.fake.requests == []

    creator.clock.time += HOUR
    result = creator.run_due()
    [out] = result.posts
    assert (result.valid, out.bundle_id, out.asset_path, out.status) == (
        True,
        "launch",
        "a.mp4",
        "public",
    )
    assert creator.run_due().posts == []
    assert creator.status() == "public" and creator.fake.published == [0]


def test_run_due_never_sends_a_draft(creator: Creator) -> None:
    creator.post()
    creator.clock.time += 1000 * HOUR
    assert creator.run_due().posts == []
    assert creator.fake.requests == [] and not creator.row().missed


def test_a_slot_over_an_hour_past_is_missed_until_the_creator_sends_it(creator: Creator) -> None:
    creator.post(dated())
    creator.clock.time += 2 * HOUR
    assert not creator.row().missed  # exactly at the tolerance

    creator.clock.time += timedelta(seconds=1)
    assert creator.run_due().posts == [] and creator.fake.requests == []
    row = creator.row()
    assert (row.status, row.missed) == ("held", True)
    assert f"postbundle publish {NAME}" in row.notes[0]

    [out] = creator.publish().posts
    assert (out.status, out.missed) == ("public", False)


def test_a_missed_post_with_a_new_date_waits_for_it(creator: Creator) -> None:
    creator.post(dated())
    creator.clock.time += 5 * HOUR
    [held] = creator.post(dated("2026-12-29T18:00:00Z")).posts
    assert (held.status, held.missed) == ("held", False)
    assert creator.run_due().posts == []
    creator.clock.time += HOUR
    assert [p.status for p in creator.run_due().posts] == ["public"]


def test_a_changed_post_is_reported_and_the_others_still_go_out(creator: Creator) -> None:
    both = dated().replace("}]", '}, {asset: i, account: "instagram:brand", ')
    both += "mode: scheduled, publish_at: 2026-12-29T13:00:01Z}]"
    both = both.replace("i.jpg", 'i.jpg, public_url: "https://example.com/i.jpg"')
    creator.post(both)
    (creator.bundle / "a.mp4").write_bytes(b"video b")
    creator.clock.time += 1.5 * HOUR
    changed, out = creator.run_due().posts
    assert (changed.status, out.status) == ("failed", "public")
    assert "changed_since_held" in str(changed.error)
    rows = status(creator.bundle, creator.config, creator.state, creator.clock).posts
    assert "changed_since_held" in str(rows[0].error)

    assert creator.post(both).posts[0].status == "held"
    assert [p.status for p in creator.run_due().posts] == ["public"]


def test_a_crash_in_one_post_does_not_stop_the_others(
    creator: Creator, monkeypatch: pytest.MonkeyPatch
) -> None:
    creator.post(dated())
    creator.clock.time += HOUR

    def crash(*_: object) -> None:
        raise ValueError(PAGE_TOKEN)

    with monkeypatch.context() as patch:
        patch.setattr("postbundle.instagram.Instagram.create", crash)
        [broken] = creator.run_due().posts
    assert broken.error == "postbundle stopped at an error of its own (ValueError)"
    assert [p.status for p in creator.run_due().posts] == ["public"]


def test_run_due_asks_about_an_unknown_post_but_does_not_repeat_it(creator: Creator) -> None:
    creator.post(dated())
    creator.clock.time += HOUR
    creator.fake.faults = list(UNKNOWN)
    for _ in range(2):
        assert [p.status for p in creator.run_due().posts] == ["unknown"]
    assert len(creator.fake.sent("POST /media_publish")) == 1


def test_a_slot_that_passes_while_the_run_waits_is_not_sent(creator: Creator) -> None:
    """The Mac can sleep, or the keychain can wait for an answer, in the middle of a run."""
    creator.post(dated())
    creator.clock.time += HOUR
    publisher = creator.publishers()["instagram"]
    ready = publisher.account_problem

    def slow(account: str) -> str | None:
        creator.clock.time += 5 * HOUR
        return ready(account)

    publisher.account_problem = slow  # type: ignore[method-assign]
    [late] = run_due(creator.config, creator.state, {"instagram": publisher}, creator.clock).posts
    assert late.missed and "missed_slot" in str(late.error)
    assert creator.fake.containers == []


def test_a_mac_asleep_while_instagram_processes_the_video_does_not_publish_on_waking(
    creator: Creator,
) -> None:
    creator.post(dated())
    creator.clock.time += HOUR
    publishers = creator.publishers()
    sleep = creator.clock.sleep

    def lid_closed(seconds: float) -> None:
        sleep(seconds + 5 * 3600)

    creator.clock.sleep = lid_closed  # type: ignore[method-assign]
    [late] = run_due(creator.config, creator.state, publishers, creator.clock).posts
    assert late.missed and "too long ago" in str(late.error)
    assert creator.fake.published == []
    assert creator.publish().posts[0].status == "public"  # the creator has no such limit
    assert creator.fake.published == [0]


def test_a_post_cut_short_while_going_out_may_be_out(
    creator: Creator, monkeypatch: pytest.MonkeyPatch
) -> None:
    creator.post(dated())
    creator.clock.time += HOUR

    def killed(*_: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr("postbundle.instagram.Instagram.create", killed)
        creator.run_due()
    creator.clock.time += 5 * HOUR
    row = creator.row()
    assert (row.status, row.missed) == ("uploading", False)
    assert "may be out" in row.notes[0] and "asks Instagram first" in row.notes[0]
    assert f"postbundle publish {NAME}" in row.notes[0]


def test_run_due_carries_on_past_a_bundle_another_run_is_posting(
    creator: Creator, tmp_path: Path
) -> None:
    other = tmp_path / "other"
    shutil.copytree(creator.bundle, other)
    creator.post(dated())
    creator.post(dated().replace("launch", "other"), other)
    creator.clock.time += HOUR
    with closing(Journal(creator.state)) as journal, journal.posting("launch"):
        busy, out = creator.run_due().posts
    assert (busy.bundle_id, busy.status, out.bundle_id, out.status) == (
        "launch",
        "held",
        "other",
        "public",
    )
    assert "another postbundle is posting" in str(busy.error)
    assert creator.row().error is None
    assert [p.status for p in creator.run_due().posts] == ["public"]


def test_run_due_looks_again_at_a_post_once_it_has_its_bundle(
    creator: Creator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Between the list and the lock, another run can give the post a new date."""
    creator.post(dated())
    creator.clock.time += HOUR
    posting = Journal.posting

    def late_lock(journal: Journal, bundle_id: str) -> object:
        monkeypatch.setattr(Journal, "posting", posting)
        creator.post(dated("2026-12-29T18:00:00Z"))
        return posting(journal, bundle_id)

    monkeypatch.setattr(Journal, "posting", late_lock)
    assert creator.run_due().posts == []
    assert creator.row().status == "held" and creator.fake.requests == []

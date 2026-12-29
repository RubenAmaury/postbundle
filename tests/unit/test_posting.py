"""The core's `post` and `status`, with a bundle on disk, against the fake YouTube."""

import fcntl
import stat
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fake_instagram import PAGE_TOKEN, FakeInstagram, instagram_at
from fake_server import FakeClock, MemoryTokens
from fake_youtube import (
    REFRESH_TOKEN,
    FakeYouTube,
    error,
    manual_steps,
    without_token,
    youtube_at,
)

from postbundle.journal import PostStatus
from postbundle.manifest import Network
from postbundle.ports import MediaInfo, Publisher
from postbundle.posting import Report, plan, post, status, validate

HEAD = """
id: launch
assets: {a: {path: a.mp4}, b: {path: b.mp4}}
defaults: {title: T, ai_generated: false, made_for_kids: false, paid_placement: false}
"""
TWO_DRAFTS = HEAD + 'posts: [{asset: a, account: "youtube:es"}, {asset: b, account: "youtube:es"}]'


class Probe:
    def probe(self, path: Path) -> MediaInfo:
        if path.suffix == ".png":
            return MediaInfo("image", "PNG", "png", 1280, 720, 5)
        return MediaInfo("video", "MP4/MOV", "h264", 1920, 1080, 5, "aac", 60, 30)


class Studio:
    """A creator's machine: a bundle, a config, a journal, and accounts connected to `fake`."""

    def __init__(self, root: Path, fake: FakeYouTube) -> None:
        self.fake = fake
        self.bundle, self.config, self.state = root / "bundle", root / "config.toml", root / "s"
        self.bundle.mkdir()
        (self.bundle / "a.mp4").write_bytes(b"video a")
        (self.bundle / "b.mp4").write_bytes(b"video b")
        self.config.write_text(
            '[accounts.youtube.es]\nclient_id = "client-id"\nclient_secret = "client-secret"\n'
            "[accounts.instagram.brand]\n"
        )
        self.tokens = MemoryTokens(es=REFRESH_TOKEN)
        self.clock = FakeClock()

    def post(self, manifest: str = TWO_DRAFTS, retry_unknown: bool = False) -> Report:
        (self.bundle / "post.yaml").write_text(manifest)
        publishers: dict[Network, Publisher] = {
            "youtube": youtube_at(self.fake.url, self.config, self.tokens, self.clock)
        }
        return post(
            self.bundle, Probe(), self.config, self.state, publishers, self.clock, retry_unknown
        )

    def rules(self, manifest: str) -> list[tuple[str, str | None, str | None]]:
        """What `validate` and `plan` find, before posting."""
        (self.bundle / "post.yaml").write_text(manifest)
        asked = (self.bundle, Probe(), self.config, self.state, self.clock)
        found = validate(*asked)
        assert found.errors == plan(*asked).errors
        return [(e.rule, e.asset, e.account) for e in found.errors]

    def status(self) -> Report:
        return status(self.bundle, self.config, self.state, self.clock)


@pytest.fixture
def studio(tmp_path: Path) -> Iterator[Studio]:
    with FakeYouTube() as fake:
        yield Studio(tmp_path, fake)


def video(index: int, path: str) -> PostStatus:
    return PostStatus(
        asset_path=path,
        account="youtube:es",
        status="draft",
        network_id=f"video-{index}",
        url=f"https://studio.youtube.com/video/video-{index}/edit",
        notes=manual_steps(index),
    )


def test_post_uploads_the_drafts_and_status_remembers_them(studio: Studio) -> None:
    result = studio.post()
    assert (result.valid, result.errors, result.bundle_id) == (True, [], "launch")
    assert result.posts == [video(0, "a.mp4"), video(1, "b.mp4")]
    assert [upload.data for upload in studio.fake.uploads] == [b"video a", b"video b"]
    assert studio.status() == result


def test_a_failed_post_is_recorded_with_its_reason_and_the_next_run_retries_it(
    studio: Studio,
) -> None:
    studio.fake.faults = [("POST /upload", error(400, "uploadLimitExceeded", "Too many today."))]
    first, second = studio.post().posts
    assert (first.status, first.url) == ("failed", None)
    assert first.error and "Too many today." in first.error
    assert second == video(0, "b.mp4")
    assert studio.status().posts == [first, second]

    assert studio.post().posts == [video(1, "a.mp4"), video(0, "b.mp4")]
    assert len(studio.fake.uploads) == 2


def test_an_unknown_post_is_not_sent_again_without_the_creators_word(studio: Studio) -> None:
    studio.fake.faults = [("PUT /session", "lose"), *[("PUT /session", "drop")] * 4]
    manifest = HEAD + 'posts: [{asset: a, account: "youtube:es"}]'
    [post] = studio.post(manifest).posts
    assert (post.status, post.network_id) == ("unknown", None)
    studio.fake.expired.add(0)
    assert studio.post(manifest).posts[0].status == "unknown"
    assert len(studio.fake.uploads) == 1
    assert studio.post(manifest, retry_unknown=True).posts == [video(1, "a.mp4")]


def test_a_video_whose_playlist_failed_keeps_its_link(studio: Studio) -> None:
    studio.fake.faults = [("GET /youtube/v3/playlistItems", error(404, "playlistNotFound", "No."))]
    manifest = HEAD + 'posts: [{asset: a, account: "youtube:es", playlist: PL1}]'
    [failed] = studio.post(manifest).posts
    assert (failed.status, failed.url) == ("failed", video(0, "a.mp4").url)
    assert studio.post(manifest).posts == [video(0, "a.mp4")]
    assert len(studio.fake.uploads) == 1


@pytest.mark.parametrize(
    ("bad_post", "rule"),
    [
        ('{asset: b, account: "youtube:es", title: null}', "title_missing"),
        (
            '{asset: b, account: "youtube:es", mode: scheduled, publish_at: 2026-12-29T12:00:00Z}',
            "date_in_the_past",
        ),
        ('{asset: b, account: "instagram:brand"}', "network_unsupported"),
    ],
)
def test_nothing_is_uploaded_when_any_post_cannot_go(
    studio: Studio, bad_post: str, rule: str
) -> None:
    result = studio.post(HEAD + f'posts: [{{asset: a, account: "youtube:es"}}, {bad_post}]')
    assert not result.valid and result.posts == []
    assert [(e.rule, e.asset) for e in result.errors] == [(rule, "b")]
    assert studio.fake.uploads == []
    assert {p.status for p in studio.status().posts} == {"not_posted"}


def test_running_again_sends_no_second_upload_request(studio: Studio) -> None:
    first = studio.post()
    requests = len(studio.fake.requests)
    assert len(studio.fake.sent("POST /upload")) == 2
    assert studio.post() == first
    assert len(studio.fake.requests) == requests  # not one more, of any kind


# The fake clock starts on 2026-12-29 at 12:00 UTC.
SCHEDULED = HEAD + (
    "posts:\n"
    '  - {asset: a, account: "youtube:es", mode: scheduled, '
    "publish_at: 2026-12-29T08:00:00-05:00}\n"
    '  - {asset: b, account: "youtube:es"}\n'
)
LATE = [("date_in_the_past", "a", "youtube:es")]


def test_a_scheduled_post_keeps_its_date_and_is_skipped_after_it(studio: Studio) -> None:
    assert studio.rules(SCHEDULED) == []
    result = studio.post(SCHEDULED)
    scheduled, _ = result.posts
    assert scheduled.status == "scheduled"
    assert scheduled.publish_at == datetime(2026, 12, 29, 13, tzinfo=UTC)
    assert studio.status() == result

    studio.clock.time += timedelta(days=1)
    requests = len(studio.fake.requests)
    assert studio.rules(SCHEDULED) == []
    assert studio.post(SCHEDULED) == result
    assert len(studio.fake.requests) == requests


def test_a_date_that_passed_before_the_post_went_out_is_an_error(studio: Studio) -> None:
    studio.fake.faults = [("POST /upload", error(400, "uploadLimitExceeded", "Too many today."))]
    assert studio.post(SCHEDULED).posts[0].status == "failed"
    studio.clock.time += timedelta(hours=1)
    assert studio.rules(SCHEDULED) == LATE
    result = studio.post(SCHEDULED)
    assert [e.rule for e in result.errors] == ["date_in_the_past"]
    assert "2026-12-29T08:00:00-05:00" in result.errors[0].message
    assert len(studio.fake.uploads) == 1


def test_asking_about_dates_creates_no_journal(studio: Studio) -> None:
    studio.clock.time += timedelta(days=1)
    assert studio.rules(SCHEDULED) == LATE
    assert not studio.state.exists()


def test_a_scheduled_video_that_may_be_there_is_asked_about_after_its_date(studio: Studio) -> None:
    studio.fake.faults = [("PUT /session", "lose"), *[("PUT /session", "drop")] * 4]
    assert studio.post(SCHEDULED).posts[0].status == "unknown"
    studio.clock.time += timedelta(days=1)
    assert studio.rules(SCHEDULED) == []
    assert studio.post(SCHEDULED).posts[0].status == "scheduled"
    assert len(studio.fake.uploads) == 2


def test_a_scheduled_video_without_its_playlist_is_finished_after_its_date(studio: Studio) -> None:
    manifest = SCHEDULED.replace("mode:", "playlist: PL1, mode:")
    studio.fake.faults = [("GET /youtube/v3/playlistItems", error(404, "playlistNotFound", "No."))]
    assert studio.post(manifest).posts[0].status == "failed"
    studio.clock.time += timedelta(days=1)
    [failed, _] = studio.status().posts
    assert not failed.missed and failed.notes == manual_steps(0)  # YouTube has it, with its date
    assert studio.post(manifest).posts[0].status == "scheduled"
    assert studio.fake.playlist == [("PL1", "video-0")]


def test_a_held_post_keeps_its_place_after_its_date_but_takes_no_new_past_one(
    studio: Studio, tmp_path: Path
) -> None:
    manifest = SCHEDULED.replace("youtube:es", "instagram:brand", 1)
    studio.tokens.set("instagram:brand", PAGE_TOKEN)

    def run() -> Report:
        (studio.bundle / "post.yaml").write_text(manifest)
        publishers: dict[Network, Publisher] = {
            "instagram": instagram_at(graph.url, studio.config, studio.tokens, studio.clock),
            "youtube": youtube_at(studio.fake.url, studio.config, studio.tokens, studio.clock),
        }
        return post(studio.bundle, Probe(), studio.config, studio.state, publishers, studio.clock)

    with FakeInstagram() as graph:
        assert run().posts[0].status == "held"
        studio.clock.time += timedelta(days=1)
        assert run().posts[0].status == "held"
        manifest = manifest.replace("08:00:00", "09:00:00")
        assert [e.rule for e in run().errors] == ["date_in_the_past"]
        assert graph.requests == []


def test_public_goes_out_only_when_the_post_says_so(studio: Studio) -> None:
    out, kept = studio.post(TWO_DRAFTS.replace('es"}', 'es", mode: public}', 1)).posts
    assert (out.status, kept.status) == ("public", "draft")
    sent = [upload.resource["status"]["privacyStatus"] for upload in studio.fake.uploads]
    assert sent == ["public", "private"]


COVER = (
    HEAD.replace("b.mp4}", "b.mp4}, c: {path: c.png}")
    + 'posts: [{asset: a, account: "youtube:es", mode: scheduled, thumbnail: c, '
    + "publish_at: 2026-12-29T13:00:00Z}]"
)


def test_a_thumbnail_that_failed_is_all_the_next_run_retries(studio: Studio) -> None:
    (studio.bundle / "c.png").write_bytes(b"a cover")
    studio.fake.faults = [("POST /thumbnails/set", error(403, "forbidden", "Verify first."))]
    [post] = studio.post(COVER).posts
    assert (post.status, post.error) == ("scheduled", None)
    assert "Verify first." in post.notes[0]
    assert studio.status().posts == [post]

    studio.clock.time += timedelta(days=1)  # its date does not matter any more
    [post] = studio.post(COVER).posts
    assert (post.status, post.notes) == ("scheduled", manual_steps(0))
    assert studio.fake.thumbnails == {"video-0": b"a cover"}
    assert len(studio.fake.uploads) == 1

    requests = len(studio.fake.requests)
    studio.post(COVER)
    assert len(studio.fake.requests) == requests


def test_an_expired_login_is_found_before_uploading(studio: Studio) -> None:
    studio.fake.refresh_token_works = False
    result = studio.post()
    assert {(e.rule, e.account) for e in result.errors} == {("account_not_ready", "youtube:es")}
    assert len(studio.fake.requests) == 1  # one question per account
    assert studio.fake.uploads == []


def test_two_runs_never_post_at_once(studio: Studio) -> None:
    studio.state.mkdir()
    with (studio.state / "post.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert [e.rule for e in studio.post().errors] == ["already_running"]
    assert studio.fake.uploads == []
    assert studio.post().valid


def test_status_works_without_the_assets_and_keeps_posts_the_manifest_dropped(
    studio: Studio,
) -> None:
    studio.post()
    (studio.bundle / "a.mp4").unlink()
    (studio.bundle / "post.yaml").write_text(HEAD + 'posts: [{asset: b, account: "youtube:es"}]')
    assert studio.status().posts == [video(1, "b.mp4"), video(0, "a.mp4")]


def test_the_journal_is_private_and_holds_no_token(studio: Studio) -> None:
    studio.fake.faults = [("PUT /session", "lose"), *[("PUT /session", "drop")] * 4]
    result = studio.post()
    assert stat.S_IMODE(studio.state.stat().st_mode) == 0o700
    for file in studio.state.iterdir():
        assert stat.S_IMODE(file.stat().st_mode) == 0o600, file
        assert without_token(file.read_bytes().decode(errors="replace"))
    assert without_token(result.model_dump_json())


def test_a_journal_that_cannot_be_opened_is_an_error(studio: Studio) -> None:
    studio.state.write_text("a file where the folder goes")
    assert [e.rule for e in studio.post().errors] == ["journal_unusable"]
    assert [e.rule for e in studio.status().errors] == ["journal_unusable"]
    assert studio.fake.requests == []

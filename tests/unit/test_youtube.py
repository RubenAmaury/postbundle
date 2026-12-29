"""The YouTube adapter against the fake server: what it sends, and how it takes the answers."""

import logging
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fake_server import FakeClock, Fault, MemoryTokens
from fake_youtube import (
    MIB,
    REFRESH_TOKEN,
    FakeYouTube,
    error,
    manual_steps,
    without_token,
    youtube_at,
)

from postbundle import youtube
from postbundle.bundle import PlannedPost
from postbundle.ports import Checkpoint, Created, OutcomeUnknown, PublishError


@pytest.fixture
def fake() -> Iterator[FakeYouTube]:
    with FakeYouTube() as server:
        yield server


def draft(**fields: Any) -> PlannedPost:
    base: dict[str, Any] = {
        "asset": "long",
        "asset_path": "long.mp4",
        "public_url": None,
        "account": "youtube:es",
        "network": "youtube",
        "mode": "draft",
        "publish_at": None,
        "title": "Launch",
        "made_for_kids": False,
        "paid_placement": False,
        "ai_generated": True,
    }
    return PlannedPost.model_validate(base | fields)


class Rig:
    """The adapter, one account connected, a video of `video` bytes, and its checkpoint."""

    def __init__(self, fake: FakeYouTube, root: Path, video: bytes = b"video") -> None:
        self.fake, self.clock = fake, FakeClock()
        self.asset = root / "long.mp4"
        self.asset.write_bytes(video)
        self.config = root / "config.toml"
        self.config.write_text(
            '[accounts.youtube.es]\nclient_id = "client-id"\nclient_secret = "client-secret"\n'
        )
        self.tokens = MemoryTokens(es=REFRESH_TOKEN)
        self.checkpoint: Checkpoint | None = None
        self.thumbnail = root / "cover.png"
        self.thumbnail.write_bytes(b"a cover")
        self.new_process()

    def new_process(self) -> None:
        self.youtube = youtube_at(self.fake.url, self.config, self.tokens, self.clock)

    def create(self, post: PlannedPost | None = None, retry_unknown: bool = False) -> Created:
        def save(checkpoint: Checkpoint) -> None:
            self.checkpoint = dict(checkpoint)

        return self.youtube.create(
            post := post or draft(),
            self.asset,
            self.checkpoint,
            save,
            retry_unknown,
            self.thumbnail if post.thumbnail_path else None,
        )

    def fail(self, post: PlannedPost | None = None) -> PublishError:
        with pytest.raises(PublishError) as raised:
            self.create(post)
        assert without_token(str(raised.value))
        return raised.value


@pytest.fixture
def rig(fake: FakeYouTube, tmp_path: Path) -> Rig:
    return Rig(fake, tmp_path)


@pytest.fixture
def small_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(youtube, "CHUNK_BYTES", MIB)


def test_a_draft_goes_up_private_with_all_its_metadata(rig: Rig) -> None:
    created = rig.create(
        draft(description="All about it", tags=["a", "b c"], category=28, made_for_kids=True)
    )

    [upload] = rig.fake.uploads
    assert upload.data == b"video"
    assert upload.resource == {
        "snippet": {
            "title": "Launch",
            "description": "All about it",
            "tags": ["a", "b c"],
            "categoryId": "28",
        },
        "status": {
            "privacyStatus": "private",
            "selfDeclaredMadeForKids": True,
            "containsSyntheticMedia": True,
        },
        "paidProductPlacementDetails": {"hasPaidProductPlacement": False},
    }
    [start] = rig.fake.sent("POST /upload")
    assert start.query == {
        "uploadType": "resumable",
        "part": "snippet,status,paidProductPlacementDetails",
    }
    assert created == Created("video-0", "https://studio.youtube.com/video/video-0/edit", [])


def test_an_undeclared_ai_label_is_left_out_and_reported(rig: Rig) -> None:
    created = rig.create(draft(ai_generated=None))
    assert "containsSyntheticMedia" not in rig.fake.uploads[0].resource["status"]
    assert "ai_generated is not declared" in created.notes[0]


@pytest.mark.usefixtures("small_chunks")
def test_a_long_video_goes_up_in_chunks(fake: FakeYouTube, tmp_path: Path) -> None:
    video = os.urandom(2 * MIB + 100)
    Rig(fake, tmp_path, video).create()
    assert fake.uploads[0].data == video
    assert [r.headers["content-range"] for r in fake.sent("PUT /session")] == [
        "bytes 0-1048575/2097252",
        "bytes 1048576-2097151/2097252",
        "bytes 2097152-2097251/2097252",
    ]


@pytest.mark.parametrize(
    "fault", ["drop", "lose", (500, None), (503, None), (429, None), error(401, "expired", "old")]
)
@pytest.mark.usefixtures("small_chunks")
def test_a_transient_error_resumes_where_youtube_is(
    fake: FakeYouTube, tmp_path: Path, fault: Fault
) -> None:
    video = os.urandom(2 * MIB)
    rig = Rig(fake, tmp_path, video)
    fake.faults = [("PUT /session", fault), ("POST /upload", (503, None))]
    rig.create()
    assert [upload.data for upload in fake.uploads] == [video]
    assert len(rig.clock.waits_seconds) == 2
    assert all(0 < wait <= 60 for wait in rig.clock.waits_seconds)


def test_it_gives_up_after_five_tries(rig: Rig) -> None:
    rig.fake.faults = [("POST /upload", (503, None))] * 9
    error = rig.fail()
    assert "503" in str(error) and not isinstance(error, OutcomeUnknown)
    assert len(rig.fake.sent("POST /upload")) == 5
    assert rig.clock.waits_seconds == sorted(rig.clock.waits_seconds)


@pytest.mark.usefixtures("small_chunks")
def test_a_chunk_that_never_gets_through_stops_after_five_tries(
    fake: FakeYouTube, tmp_path: Path
) -> None:
    rig = Rig(fake, tmp_path, os.urandom(2 * MIB))
    fake.faults = [("PUT /session", (308, None))] * 99  # it says it kept nothing, always
    rig.fail()
    assert len(fake.sent("PUT /session")) == 5


def test_a_refusal_is_not_retried_and_says_what_youtube_said(rig: Rig) -> None:
    rig.fake.faults = [("POST /upload", error(403, "quotaExceeded", "You exceeded your quota."))]
    message = str(rig.fail())
    assert "You exceeded your quota." in message
    assert "midnight Pacific" in message
    assert rig.clock.waits_seconds == []


def test_a_lost_answer_to_the_last_chunk_creates_one_video(rig: Rig) -> None:
    rig.fake.faults = [("PUT /session", "lose")]
    assert rig.create().network_id == "video-0"
    assert len(rig.fake.uploads) == 1
    assert [r.headers["content-range"] for r in rig.fake.sent("PUT /session")] == [
        "bytes 0-4/5",
        "bytes */5",
    ]


def lose_the_connection_after_the_last_chunk(rig: Rig, post: PlannedPost | None = None) -> None:
    rig.fake.faults = [("PUT /session", "lose"), *[("PUT /session", "drop")] * 4]
    error = rig.fail(post)
    assert isinstance(error, OutcomeUnknown)
    assert rig.fake.uploads[0].video_id  # it is there, and nobody could tell


def test_the_next_run_learns_that_an_unknown_upload_arrived(rig: Rig) -> None:
    lose_the_connection_after_the_last_chunk(rig)
    rig.new_process()
    assert rig.create().network_id == "video-0"
    assert len(rig.fake.uploads) == 1


def test_an_unknown_upload_is_only_sent_again_on_the_creators_word(rig: Rig) -> None:
    lose_the_connection_after_the_last_chunk(rig)
    rig.fake.expired.add(0)
    for _ in range(2):
        assert isinstance(rig.fail(), OutcomeUnknown)
    assert len(rig.fake.uploads) == 1
    assert rig.create(retry_unknown=True).network_id == "video-1"


def test_retry_unknown_still_takes_a_video_youtube_can_confirm(rig: Rig) -> None:
    lose_the_connection_after_the_last_chunk(rig)
    assert rig.create(retry_unknown=True).network_id == "video-0"
    assert len(rig.fake.uploads) == 1


def test_an_unknown_upload_stays_unknown_when_the_login_expires(rig: Rig) -> None:
    lose_the_connection_after_the_last_chunk(rig)
    rig.fake.refresh_token_works = False
    rig.new_process()
    assert isinstance(rig.fail(), OutcomeUnknown)


def test_a_last_chunk_youtube_refuses_is_a_plain_failure(rig: Rig) -> None:
    rig.fake.faults = [("PUT /session", error(400, "invalidTitle", "Bad title."))]
    failure = rig.fail()
    assert "Bad title." in str(failure) and not isinstance(failure, OutcomeUnknown)


def test_an_answer_without_a_video_id_is_unknown(rig: Rig) -> None:
    rig.fake.faults = [("PUT /session", (200, {}))]
    assert isinstance(rig.fail(), OutcomeUnknown)


@pytest.mark.usefixtures("small_chunks")
def test_the_next_run_resumes_an_upload_that_was_cut(fake: FakeYouTube, tmp_path: Path) -> None:
    video = os.urandom(3 * MIB)
    rig = Rig(fake, tmp_path, video)
    cut_after_one_chunk(rig)
    rig.new_process()
    rig.create()
    assert [upload.data for upload in fake.uploads] == [video]
    assert len([r for r in fake.sent("PUT /session") if r.body]) == 3


def cut_after_one_chunk(rig: Rig, post: PlannedPost | None = None) -> None:
    """Ctrl-C, or the Mac going off, once the first chunk is up."""
    real_call = rig.youtube.call

    def call(account: str, method: str, url: str, **options: Any) -> Any:
        if len(rig.fake.sent("PUT /session")) == 1:
            raise KeyboardInterrupt
        return real_call(account, method, url, **options)

    rig.youtube.call = call  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt):
        rig.create(post)


@pytest.mark.parametrize("change", ["title", "file"])
@pytest.mark.usefixtures("small_chunks")
def test_a_cut_upload_starts_over_when_the_post_changed(
    fake: FakeYouTube, tmp_path: Path, change: str
) -> None:
    video = os.urandom(2 * MIB)
    rig = Rig(fake, tmp_path, video)
    cut_after_one_chunk(rig)
    rig.new_process()
    if change == "file":
        video = os.urandom(2 * MIB)
        rig.asset.write_bytes(video)
        os.utime(rig.asset, (1, 1))
    created = rig.create(draft(title="Fixed"))
    assert fake.uploads[1].data == video
    assert fake.uploads[1].resource["snippet"]["title"] == "Fixed"
    url = "https://studio.youtube.com/video/video-1/edit"
    assert created == Created("video-1", url, manual_steps(1))


@pytest.mark.usefixtures("small_chunks")
def test_a_cut_upload_starts_over_when_its_session_is_over(
    fake: FakeYouTube, tmp_path: Path
) -> None:
    rig = Rig(fake, tmp_path, os.urandom(3 * MIB))
    cut_after_one_chunk(rig)
    fake.expired.add(0)
    rig.new_process()
    assert rig.create().network_id == "video-1"


def test_a_confirmed_upload_says_when_it_predates_the_last_edits(rig: Rig) -> None:
    lose_the_connection_after_the_last_chunk(rig)
    created = rig.create(draft(title="Edited since"))
    assert created.network_id == "video-0"
    assert "before your last edits" in created.notes[0]


@pytest.mark.usefixtures("small_chunks")
def test_a_file_that_changes_while_it_goes_up_is_not_finished(
    fake: FakeYouTube, tmp_path: Path
) -> None:
    rig = Rig(fake, tmp_path, os.urandom(2 * MIB))
    real_call = rig.youtube.call

    def call(account: str, method: str, url: str, **options: Any) -> Any:
        answer = real_call(account, method, url, **options)
        os.utime(rig.asset, (1, 1))
        return answer

    rig.youtube.call = call  # type: ignore[method-assign]
    assert "changed while" in str(rig.fail())
    assert fake.uploads[0].video_id is None


def test_the_video_is_added_to_its_playlist_once(rig: Rig) -> None:
    rig.fake.faults = [("POST /youtube/v3/playlistItems", "lose")]
    rig.create(draft(playlist="PL1"))
    assert rig.fake.playlist == [("PL1", "video-0")]


def test_a_failed_playlist_does_not_fail_the_video_and_the_next_run_only_adds_it(
    rig: Rig,
) -> None:
    rig.fake.faults = [("GET /youtube/v3/playlistItems", error(404, "playlistNotFound", "None."))]
    post = scheduled().model_copy(update={"playlist": "PL1"})
    created = rig.create(post)
    assert (created.status, created.publish_at) == ("scheduled", post.publish_at)
    assert created.unfinished and "not in playlist PL1" in created.notes[0]
    assert "None." in created.notes[0]

    created = rig.create(post)
    assert (created.unfinished, created.notes) == (False, manual_steps(0))
    assert len(rig.fake.uploads) == 1
    assert rig.fake.playlist == [("PL1", "video-0")]


def test_the_quota_is_the_documented_limit_and_where_to_see_the_rest(rig: Rig) -> None:
    quota = rig.youtube.quota("youtube:es")
    assert "100 uploads a day" in quota and "https://console.cloud.google.com/" in quota
    assert rig.fake.requests == []


def test_a_token_never_goes_to_an_address_that_is_not_youtubes(rig: Rig) -> None:
    with FakeYouTube() as thief:
        rig.fake.session_url = f"{thief.url}/session/0"
        assert "not Google's" in str(rig.fail())
        assert thief.requests == []


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://www.googleapis.com/upload/youtube/v3/videos?upload_id=x", True),
        ("https://youtube.googleapis.com/upload", True),
        ("http://www.googleapis.com/upload", False),
        ("https://www.googleapis.com:8443/upload", False),
        ("https://googleapis.com.example.com/upload", False),
        ("https://evilgoogleapis.com/upload", False),
        ("https://youtube.googleapis.com@example.com/upload", False),
        ("http://127.0.0.1:9/upload", False),
        ("not a url", False),
    ],
)
def test_in_production_only_google_gets_a_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str, allowed: bool
) -> None:
    config = tmp_path / "config.toml"
    config.write_text('[accounts.youtube.es]\nclient_id = "client-id"\n')
    adapter = youtube.YouTube(config, MemoryTokens(es=REFRESH_TOKEN), FakeClock())
    sent = []

    def send(method: str, url: str, **options: Any) -> Any:
        sent.append(url)
        raise PublishError("sent")

    monkeypatch.setattr(adapter, "_send", send)
    with pytest.raises(PublishError) as raised:
        adapter.call("youtube:es", "PUT", url)
    assert (str(raised.value) == "sent") is allowed
    assert sent == ([youtube.TOKEN_URL] if allowed else [])


def test_no_token_or_upload_address_is_logged(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    rig.create()
    assert without_token(caplog.text)
    assert "/session/" not in caplog.text


def test_a_scheduled_post_goes_up_private_with_its_date(rig: Rig) -> None:
    created = rig.create(scheduled(datetime.fromisoformat("2026-12-30T09:00:00-05:00")))
    status = rig.fake.uploads[0].resource["status"]
    assert status["privacyStatus"] == "private"
    assert datetime.fromisoformat(status["publishAt"]) == datetime(2026, 12, 30, 14, tzinfo=UTC)
    assert created.status == "scheduled"
    assert created.publish_at == datetime(2026, 12, 30, 14, tzinfo=UTC)


@pytest.mark.parametrize("privacy", ["public", "unlisted"])
def test_only_a_public_post_goes_up_public_or_unlisted(rig: Rig, privacy: str) -> None:
    created = rig.create(draft(mode="public", privacy=privacy))
    status = rig.fake.uploads[0].resource["status"]
    assert status["privacyStatus"] == privacy and "publishAt" not in status
    assert (created.status, created.publish_at) == ("public", None)


def test_privacy_alone_never_makes_a_video_public(rig: Rig) -> None:
    rig.create(draft(privacy="public"))
    assert rig.fake.uploads[0].resource["status"]["privacyStatus"] == "private"


def scheduled(date: datetime = datetime(2026, 12, 29, 12, 10, tzinfo=UTC)) -> PlannedPost:
    """By default ten minutes after the fake clock starts."""
    return draft(mode="scheduled", publish_at=date, privacy="public")


def test_a_date_that_passed_sends_nothing(rig: Rig) -> None:
    """YouTube publishes a video with a past date at once."""
    rig.clock.time += timedelta(minutes=10)
    assert "passed" in str(rig.fail(scheduled()))
    assert rig.fake.sent("POST /upload") == []


@pytest.mark.usefixtures("small_chunks")
def test_a_cut_upload_whose_date_passed_is_not_finished(fake: FakeYouTube, tmp_path: Path) -> None:
    rig = Rig(fake, tmp_path, os.urandom(3 * MIB))
    cut_after_one_chunk(rig, scheduled())
    rig.new_process()
    rig.clock.time += timedelta(hours=1)
    failure = rig.fail(scheduled())
    assert "passed" in str(failure) and not isinstance(failure, OutcomeUnknown)
    assert fake.uploads[0].video_id is None


def test_a_scheduled_video_that_arrived_is_found_after_its_date(rig: Rig) -> None:
    lose_the_connection_after_the_last_chunk(rig, scheduled())
    rig.clock.time += timedelta(hours=1)
    assert rig.create(scheduled()).status == "scheduled"
    assert len(rig.fake.uploads) == 1


def test_an_edited_post_is_reported_as_it_went_up(rig: Rig) -> None:
    lose_the_connection_after_the_last_chunk(rig, draft(mode="public", privacy="public"))
    assert rig.create(draft()).status == "public"


def test_the_thumbnail_of_a_long_video_is_set_at_once(rig: Rig) -> None:
    created = rig.create(draft(thumbnail_path="cover.png"))
    assert rig.fake.thumbnails == {"video-0": b"a cover"}
    assert rig.fake.sent("GET /youtube/v3/videos") == []
    assert (created.unfinished, created.notes) == (False, manual_steps(0))


def test_the_thumbnail_of_a_short_waits_until_youtube_processed_it(rig: Rig) -> None:
    rig.fake.processing = ["processing", "processing"]
    rig.create(draft(thumbnail_path="cover.png", short=True))
    assert rig.fake.thumbnails == {"video-0": b"a cover"}
    assert [r.path for r in rig.fake.requests[-4:]] == [
        *["/youtube/v3/videos"] * 3,
        "/upload/youtube/v3/thumbnails/set",
    ]
    assert len(rig.clock.waits_seconds) == 2


@pytest.mark.parametrize(
    ("state", "message"),
    [("processing", "still processing"), ("failed", "could not process")],
)
def test_a_short_youtube_has_not_processed_keeps_its_thumbnail_for_the_next_run(
    rig: Rig, state: str, message: str
) -> None:
    rig.fake.processing = [state] * 99
    post = draft(thumbnail_path="cover.png", short=True)
    created = rig.create(post)
    assert created.unfinished and message in created.notes[0]
    assert rig.fake.thumbnails == {}
    assert sum(rig.clock.waits_seconds) <= 5 * 60

    rig.fake.processing = []
    assert not rig.create(post).unfinished
    assert rig.fake.thumbnails == {"video-0": b"a cover"}
    assert len(rig.fake.uploads) == 1


def test_a_refused_thumbnail_does_not_fail_the_video(rig: Rig) -> None:
    refusal = error(403, "forbidden", "The account cannot set thumbnails.")
    rig.fake.faults = [("POST /thumbnails/set", refusal)]
    post = draft(thumbnail_path="cover.png", playlist="PL1")
    created = rig.create(post)
    assert (created.network_id, created.unfinished) == ("video-0", True)
    assert "The account cannot set thumbnails." in created.notes[0]
    assert "https://studio.youtube.com/video/video-0/edit" in created.notes[0]

    assert not rig.create(post).unfinished
    assert len(rig.fake.uploads) == 1
    assert len(rig.fake.sent("GET /youtube/v3/playlistItems")) == 1  # that part was done


def test_what_the_api_cannot_set_is_a_manual_step_with_its_link(rig: Rig) -> None:
    assert rig.create().notes == manual_steps(0)


def test_a_video_made_for_kids_has_no_end_screens_cards_or_comments(rig: Rig) -> None:
    assert rig.create(draft(made_for_kids=True)).notes == []


def test_an_account_problem_says_how_to_fix_it(rig: Rig) -> None:
    assert rig.youtube.account_problem("youtube:es") is None

    rig.fake.refresh_token_works = False
    rig.new_process()
    problem = rig.youtube.account_problem("youtube:es")
    assert problem and "expired" in problem
    assert "postbundle auth youtube --account es" in problem

    rig.tokens.tokens.clear()
    problem = rig.youtube.account_problem("youtube:es")
    assert problem and "not connected" in problem

    rig.config.write_text("[accounts.youtube.es]")
    problem = rig.youtube.account_problem("youtube:es")
    assert problem and "client_id" in problem and "[accounts.youtube.es]" in problem


def test_connecting_stores_the_refresh_token_and_names_the_channel(rig: Rig) -> None:
    rig.tokens.tokens.clear()
    asked: dict[str, str] = {}
    browser = rig.fake.browser()

    def open_browser(url: str) -> None:
        browser(url)
        asked.update(rig.fake.logins["the-code"])

    assert rig.youtube.connect("youtube:es", open_browser) == "Sample channel"
    assert rig.tokens.tokens == {"youtube:es": REFRESH_TOKEN}
    assert asked["redirect_uri"].startswith("http://127.0.0.1:")
    assert (asked["client_id"], asked["response_type"]) == ("client-id", "code")
    assert (asked["scope"], asked["code_challenge_method"]) == (youtube.SCOPE, "S256")
    assert "client-secret" not in str(asked)
    [exchange] = rig.fake.sent("POST /token")
    assert exchange.form["client_secret"] == "client-secret"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"granted_scope": "https://www.googleapis.com/auth/youtube.readonly"}, "did not allow"),
        ({"channel": None}, "no YouTube channel"),
    ],
)
def test_a_login_that_cannot_post_stores_nothing(
    rig: Rig, change: dict[str, Any], message: str
) -> None:
    rig.tokens.tokens.clear()
    for name, value in change.items():
        setattr(rig.fake, name, value)
    with pytest.raises(PublishError, match=message):
        rig.youtube.connect("youtube:es", rig.fake.browser())
    assert rig.tokens.tokens == {}

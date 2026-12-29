"""The TikTok adapter against the fake server: what it sends, and how it takes the answers."""

import logging
import os
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fake_server import FakeClock, Fault, MemoryTokens
from fake_tiktok import (
    INBOX_PATH,
    STATUS_PATH,
    FakeTikTok,
    error,
    publish_id,
    tiktok_at,
    without_secrets,
)

from postbundle import tiktok
from postbundle.bundle import PlannedPost
from postbundle.ports import Checkpoint, Created, OutcomeUnknown, PublishError

ACCOUNT = "tiktok:brand"


@pytest.fixture
def fake() -> Iterator[FakeTikTok]:
    with FakeTikTok() as server:
        yield server


def draft(**fields: Any) -> PlannedPost:
    base: dict[str, Any] = {
        "asset": "short",
        "asset_path": "short.mp4",
        "public_url": None,
        "account": ACCOUNT,
        "network": "tiktok",
        "mode": "draft",
        "publish_at": None,
        "ai_generated": False,
    }
    return PlannedPost.model_validate(base | fields)


class Rig:
    """The adapter, one account connected, a video of `video` bytes, and its checkpoint."""

    def __init__(self, fake: FakeTikTok, root: Path, video: bytes = b"video") -> None:
        self.fake, self.clock = fake, FakeClock()
        self.asset = root / "short.mp4"
        self.asset.write_bytes(video)
        self.config = root / "config.toml"
        self.config.write_text(
            '[accounts.tiktok.brand]\nclient_key = "client-key"\nclient_secret = "client-secret"\n'
        )
        self.tokens = MemoryTokens()
        self.tokens.set(ACCOUNT, "refresh-0")
        self.checkpoint: Checkpoint | None = None
        self.new_process()

    def new_process(self) -> None:
        self.tiktok = tiktok_at(self.fake.url, self.config, self.tokens, self.clock)

    def create(self, post: PlannedPost | None = None, retry_unknown: bool = False) -> Created:
        def save(checkpoint: Checkpoint) -> None:
            self.checkpoint = dict(checkpoint)

        return self.tiktok.create(post or draft(), self.asset, self.checkpoint, save, retry_unknown)

    def fail(self, retry_unknown: bool = False) -> PublishError:
        with pytest.raises(PublishError) as raised:
            self.create(retry_unknown=retry_unknown)
        assert without_secrets(str(raised.value))
        return raised.value


@pytest.fixture
def rig(fake: FakeTikTok, tmp_path: Path) -> Rig:
    return Rig(fake, tmp_path)


def test_a_video_goes_to_the_inbox(rig: Rig) -> None:
    created = rig.create()
    [upload] = rig.fake.uploads
    assert (upload.data, upload.content_type) == (b"video", "video/mp4")
    assert upload.status == "SEND_TO_USER_INBOX"
    assert created == Created(publish_id(0), None, created.notes)
    assert "inbox" in created.notes[0]


def test_connecting_stores_the_refresh_token_and_names_the_account(rig: Rig) -> None:
    rig.tokens.tokens.clear()
    asked: dict[str, str] = {}
    browser = rig.fake.browser()

    def open_browser(url: str) -> None:
        browser(url)
        asked.update(rig.fake.logins["the-code"])

    assert rig.tiktok.connect(ACCOUNT, open_browser) == "Sample creator"
    assert rig.tokens.tokens == {ACCOUNT: "refresh-1"}
    assert (asked["client_key"], asked["response_type"]) == ("client-key", "code")
    assert (asked["scope"], asked["code_challenge_method"]) == (
        "user.info.basic,video.upload",
        "S256",
    )
    assert "client-secret" not in str(asked)


def test_the_notes_hold_what_the_api_cannot_set(rig: Rig) -> None:
    post = draft(
        description="Look at this #launch",
        tags=["Launch", "Sample product"],
        ai_generated=True,
        paid_placement=True,
    )
    inbox, *rest = rig.create(post).notes
    assert "TikTok app" in inbox
    assert rest == [
        "Caption to paste:\nLook at this #launch",
        "Hashtags to paste: #Sampleproduct",
        'Turn on "AI-generated content" in the post\'s settings',
        "Turn on the disclosure of paid content in the post's settings",
    ]


def test_an_undeclared_ai_label_is_reported_and_an_unneeded_one_is_not(rig: Rig) -> None:
    assert len(rig.create(draft(ai_generated=False)).notes) == 1
    rig.checkpoint = None
    assert "ai_generated is not declared" in rig.create(draft(ai_generated=None)).notes[-1]


@pytest.fixture
def small_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tiktok, "CHUNK_BYTES", CHUNK)


CHUNK = 5_000_000


@pytest.mark.usefixtures("small_chunks")
def test_a_big_video_goes_up_in_chunks_and_the_last_takes_the_rest(
    fake: FakeTikTok, tmp_path: Path
) -> None:
    video = os.urandom(2 * CHUNK + 123)
    rig = Rig(fake, tmp_path, video)
    rig.asset = rig.asset.rename(tmp_path / "short.MOV")
    rig.create()
    assert (fake.uploads[0].data, fake.uploads[0].content_type) == (video, "video/quicktime")
    assert [r.headers["content-range"] for r in fake.sent("PUT /video/")] == [
        "bytes 0-4999999/10000123",
        "bytes 5000000-10000122/10000123",
    ]


@pytest.mark.parametrize("fault", ["drop", "lose", (500, None), (503, None), (416, None)])
@pytest.mark.usefixtures("small_chunks")
def test_a_transient_error_goes_on_where_tiktok_is(
    fake: FakeTikTok, tmp_path: Path, fault: Fault
) -> None:
    video = os.urandom(2 * CHUNK)
    rig = Rig(fake, tmp_path, video)
    fake.faults = [
        (f"POST {INBOX_PATH}", (503, None)),
        ("PUT /video/", fault),
        (f"POST {STATUS_PATH}", error(401, "access_token_invalid", "Expired.")),
        (f"POST {STATUS_PATH}", error(429, "rate_limit_exceeded", "Slow down.")),
    ]
    rig.create()
    assert [upload.data for upload in fake.uploads] == [video]


def test_a_refusal_is_not_retried_and_says_what_tiktok_said(rig: Rig) -> None:
    code = "spam_risk_too_many_pending_share"
    rig.fake.faults = [(f"POST {INBOX_PATH}", error(403, code, "Too many pending."))]
    failure = rig.fail()
    assert "Too many pending." in str(failure) and "at most 5 drafts" in str(failure)
    assert not isinstance(failure, OutcomeUnknown)
    assert rig.clock.waits_seconds == []


def test_an_error_code_counts_even_with_status_200(rig: Rig) -> None:
    rig.fake.faults = [(f"POST {INBOX_PATH}", error(200, "invalid_param", "Bad size."))]
    assert "Bad size." in str(rig.fail())


def test_it_waits_while_tiktok_processes_the_video(rig: Rig) -> None:
    rig.fake.polls_until_inbox = 3
    rig.create()
    assert rig.clock.waits_seconds == [5, 5, 5, 5]
    assert len(rig.fake.sent("PUT /video/")) == 1


def test_a_video_tiktok_turns_down_fails_with_its_reason_and_can_go_again(rig: Rig) -> None:
    rig.fake.fail_reason = "duration_check_failed"
    failure = rig.fail()
    assert "duration_check_failed" in str(failure) and not isinstance(failure, OutcomeUnknown)
    rig.fake.fail_reason = ""
    assert rig.create().network_id == publish_id(1)


def test_a_lost_answer_to_the_last_chunk_makes_one_draft(rig: Rig) -> None:
    rig.fake.faults = [("PUT /video/", "lose")]
    assert rig.create().network_id == publish_id(0)
    assert len(rig.fake.uploads) == len(rig.fake.sent("PUT /video/")) == 1


def lose_the_connection_after_the_last_chunk(rig: Rig) -> None:
    rig.fake.faults = [("PUT /video/", "lose"), *[(f"POST {STATUS_PATH}", "drop")] * 4]
    assert isinstance(rig.fail(), OutcomeUnknown)
    rig.new_process()


def test_an_unknown_draft_still_says_what_to_paste(rig: Rig) -> None:
    rig.fake.polls_until_inbox = 10_000
    with pytest.raises(OutcomeUnknown) as raised:
        rig.create(draft(description="Look #launch", ai_generated=True))
    assert raised.value.created
    first, *rest = raised.value.created.notes
    assert "If it is in your TikTok inbox" in first
    assert rest == [
        "Caption to paste:\nLook #launch",
        'Turn on "AI-generated content" in the post\'s settings',
    ]


def test_the_next_run_learns_that_an_unknown_draft_arrived(rig: Rig) -> None:
    lose_the_connection_after_the_last_chunk(rig)
    assert rig.create(retry_unknown=True).network_id == publish_id(0)
    assert len(rig.fake.uploads) == 1


def test_an_unknown_draft_is_only_sent_again_on_the_creators_word(rig: Rig) -> None:
    lose_the_connection_after_the_last_chunk(rig)
    rig.fake.forgotten.add(0)
    for _ in range(2):
        assert isinstance(rig.fail(), OutcomeUnknown)
    assert len(rig.fake.uploads) == 1
    assert rig.create(retry_unknown=True).network_id == publish_id(1)


def test_a_lost_last_chunk_goes_again_to_the_same_address_only(rig: Rig) -> None:
    """TikTok says it has less than the file, but it may be behind: no second draft on that."""
    rig.fake.faults = [("PUT /video/", "drop")] * 5
    assert isinstance(rig.fail(), OutcomeUnknown)
    rig.fake.expired.add(0)
    assert isinstance(rig.fail(), OutcomeUnknown)
    assert len(rig.fake.uploads) == 1
    rig.fake.expired.clear()
    assert rig.create().network_id == publish_id(0)


def test_a_draft_still_processing_is_unknown_and_not_sent_again(rig: Rig) -> None:
    rig.fake.polls_until_inbox = 10_000
    assert "still processing" in str(rig.fail())
    assert sum(rig.clock.waits_seconds) == 300
    assert isinstance(rig.fail(), OutcomeUnknown)
    assert len(rig.fake.uploads) == 1
    rig.fail(retry_unknown=True)  # the creator looked, and it is stuck
    assert len(rig.fake.uploads) == 2


def test_the_creators_word_does_not_cover_what_this_run_sent(rig: Rig) -> None:
    rig.fake.faults = [("PUT /video/", "drop")] * 5
    rig.fail()
    rig.fake.polls_until_inbox = 10_000
    assert isinstance(rig.fail(retry_unknown=True), OutcomeUnknown)
    assert len(rig.fake.uploads) == 1


def cut_after_one_chunk(rig: Rig) -> None:
    """Ctrl-C, or the Mac going off, once the first chunk is up."""
    real_put = rig.tiktok.put

    def put(url: str, chunk: bytes, headers: dict[str, str]) -> None:
        if rig.fake.sent("PUT /video/"):
            raise KeyboardInterrupt
        real_put(url, chunk, headers)

    rig.tiktok.put = put  # type: ignore[method-assign,assignment]
    with pytest.raises(KeyboardInterrupt):
        rig.create()
    rig.new_process()


@pytest.mark.parametrize("change", ["nothing", "file", "address over", "publish ID gone"])
@pytest.mark.usefixtures("small_chunks")
def test_the_next_run_goes_on_with_a_cut_upload_or_starts_over(
    fake: FakeTikTok, tmp_path: Path, change: str
) -> None:
    video = os.urandom(3 * CHUNK)
    rig = Rig(fake, tmp_path, video)
    cut_after_one_chunk(rig)
    if change == "file":
        video = os.urandom(3 * CHUNK)
        rig.asset.write_bytes(video)
        os.utime(rig.asset, (1, 1))
    elif change == "address over":
        fake.expired.add(0)
    elif change == "publish ID gone":
        fake.forgotten.add(0)
    created = rig.create()
    assert created.network_id == publish_id(0 if change == "nothing" else 1)
    assert fake.uploads[-1].data == video
    assert len(created.notes) == 1


def test_an_upload_whose_hour_ends_fails_plainly(rig: Rig) -> None:
    rig.fake.expired.add(0)
    failure = rig.fail()
    assert "within an hour" in str(failure) and not isinstance(failure, OutcomeUnknown)
    assert rig.create().network_id == publish_id(1)


def test_a_draft_says_when_it_predates_the_last_edits_to_the_file(rig: Rig) -> None:
    lose_the_connection_after_the_last_chunk(rig)
    os.utime(rig.asset, (1, 1))
    created = rig.create()
    assert created.network_id == publish_id(0)
    assert "before your last edits" in created.notes[-1]


def test_the_new_refresh_token_is_stored_before_the_access_token_is_used(rig: Rig) -> None:
    rig.fake.faults = [(f"POST {INBOX_PATH}", error(403, "forbidden", "No."))]
    rig.fail()
    assert rig.tokens.tokens == {ACCOUNT: "refresh-1"}
    rig.new_process()
    rig.create()
    assert rig.tokens.tokens == {ACCOUNT: "refresh-2"}


def test_a_store_that_refuses_the_new_token_stops_before_using_the_login(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(account: str, token: str) -> None:
        raise PublishError("cannot store the token")

    monkeypatch.setattr(rig.tokens, "set", locked)
    assert "cannot store" in str(rig.fail())
    assert {r.path for r in rig.fake.requests} == {"/v2/oauth/token/"}


def test_a_login_another_run_renewed_meanwhile_still_works(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = ["refresh-0", "refresh-7"]  # the other run stores its token after we read ours
    monkeypatch.setattr(rig.tokens, "get", lambda _: stored.pop(0) if stored[1:] else stored[0])
    rig.fake.refresh_token = "refresh-7"
    assert rig.tiktok.account_problem(ACCOUNT) is None


def test_two_runs_renew_a_login_one_after_the_other(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TikTok ends a refresh token once it is used, before the next one is stored."""
    other = tiktok_at(rig.fake.url, rig.config, rig.tokens, rig.clock)
    problems: list[str | None] = []
    second = threading.Thread(target=lambda: problems.append(other.account_problem(ACCOUNT)))
    store = rig.tokens.set

    def slow(account: str, token: str) -> None:
        if not second.ident:
            second.start()
            second.join(0.3)  # time enough to use the old token, were it not made to wait
        store(account, token)

    monkeypatch.setattr(rig.tokens, "set", slow)
    assert rig.tiktok.account_problem(ACCOUNT) is None
    second.join(10)
    assert problems == [None]
    assert rig.tokens.tokens == {ACCOUNT: "refresh-2"}


def test_the_quota_is_the_documented_limit(rig: Rig) -> None:
    assert "5 drafts" in rig.tiktok.quota(ACCOUNT)
    assert rig.fake.requests == []


def test_an_account_problem_says_how_to_fix_it(rig: Rig) -> None:
    assert rig.tiktok.account_problem(ACCOUNT) is None

    rig.fake.refresh_token = "another"
    rig.new_process()
    problem = rig.tiktok.account_problem(ACCOUNT)
    assert problem and "expired" in problem
    assert "postbundle auth tiktok --account brand" in problem

    rig.tokens.tokens.clear()
    problem = rig.tiktok.account_problem(ACCOUNT)
    assert problem and "not connected" in problem

    rig.config.write_text('[accounts.tiktok.brand]\nclient_key = "client-key"')
    problem = rig.tiktok.account_problem(ACCOUNT)
    assert problem and "client_secret" in problem and "[accounts.tiktok.brand]" in problem


def test_a_login_that_does_not_allow_uploading_is_not_kept(rig: Rig) -> None:
    rig.fake.granted_scope = "user.info.basic"
    with pytest.raises(PublishError, match="did not allow"):
        rig.tiktok.connect(ACCOUNT, rig.fake.browser())
    assert rig.tokens.tokens == {ACCOUNT: "refresh-0"}


def test_the_video_never_goes_to_an_address_that_is_not_tiktoks(rig: Rig) -> None:
    with FakeTikTok() as thief:
        rig.fake.upload_host = thief.url
        assert "not TikTok's" in str(rig.fail())
        assert thief.requests == []


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://open-upload.tiktokapis.com/video/?upload_id=1&upload_token=x", True),
        ("http://open-upload.tiktokapis.com/video/", False),
        ("https://open-upload.tiktokapis.com:8443/video/", False),
        ("https://tiktokapis.com.example.com/video/", False),
        ("https://eviltiktokapis.com/video/", False),
        ("https://open-upload.tiktokapis.com@example.com/video/", False),
        ("http://127.0.0.1:9/video/", False),
        ("not a url", False),
    ],
)
def test_in_production_only_tiktok_gets_the_video(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str, allowed: bool
) -> None:
    sent = []

    def send(http: Any, method: str, url: str, **options: Any) -> Any:
        sent.append(url)
        raise PublishError("sent")

    monkeypatch.setattr(tiktok, "send", send)
    adapter = tiktok.TikTok(tmp_path / "config.toml", MemoryTokens(), FakeClock())
    with pytest.raises(PublishError) as raised:
        adapter.put(url, b"", {})
    assert (str(raised.value) == "sent") is allowed
    assert sent == ([url] if allowed else [])


def test_no_token_or_upload_address_is_logged(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    rig.create()
    assert without_secrets(caplog.text)
    assert "/video/" not in caplog.text

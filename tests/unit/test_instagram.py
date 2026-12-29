"""The Instagram adapter against the fake Graph server: what it sends, how it takes the answers."""

from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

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

from postbundle.bundle import PlannedPost
from postbundle.ports import Checkpoint, Created, OutcomeUnknown, PublishError

ACCOUNT = "instagram:brand"
PUBLISH, STATUS = "POST /media_publish", "GET /v27.0/0"
REEL = Created("900", "https://www.instagram.com/reel/900/", [], status="public")


def planned(**fields: Any) -> PlannedPost:
    base: dict[str, Any] = {
        "asset": "a",
        "asset_path": "a.mp4",
        "public_url": None,
        "account": ACCOUNT,
        "network": "instagram",
        "mode": "draft",
        "publish_at": None,
        "description": "A caption",
        "ai_generated": True,
    }
    return PlannedPost.model_validate(base | fields)


class Rig:
    """The adapter, one account connected, an asset, and its checkpoint."""

    def __init__(self, fake: FakeInstagram, root: Path) -> None:
        self.fake, self.clock = fake, FakeClock()
        self.asset = root / "a.mp4"
        self.asset.write_bytes(b"0123456789")
        self.config = root / "config.toml"
        self.config.write_text(CONFIG)
        self.tokens = MemoryTokens()
        self.tokens.set(ACCOUNT, PAGE_TOKEN)
        self.checkpoint: Checkpoint | None = None
        self.new_process()

    def new_process(self) -> None:
        self.instagram = instagram_at(self.fake.url, self.config, self.tokens, self.clock)

    def create(
        self,
        post: PlannedPost | None = None,
        retry_unknown: bool = False,
        publish_by: datetime | None = None,
    ) -> Created:
        def save(checkpoint: Checkpoint) -> None:
            self.checkpoint = dict(checkpoint)

        self.new_process()
        return self.instagram.create(
            post or planned(), self.asset, self.checkpoint, save, retry_unknown, None, publish_by
        )

    def fail(self, kind: type[PublishError] = PublishError) -> str:
        with pytest.raises(PublishError) as raised:
            self.create()
        assert type(raised.value) is kind or kind is PublishError
        assert isinstance(raised.value, OutcomeUnknown) == (kind is OutcomeUnknown)
        assert without_secret(str(raised.value))
        return str(raised.value)


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    with FakeInstagram() as fake:
        yield Rig(fake, tmp_path)


def test_a_reel_goes_up_from_the_local_file_and_is_published_when_ready(rig: Rig) -> None:
    assert rig.create() == REEL
    [reel] = rig.fake.containers
    assert reel.fields == {
        "media_type": "REELS",
        "upload_type": "resumable",
        "caption": "A caption",
        "is_ai_generated": "true",
    }
    assert reel.data == b"0123456789"
    assert rig.fake.published == [0]
    assert rig.clock.waits_seconds == [5]  # it was IN_PROGRESS once
    for request in rig.fake.requests:  # the token goes in a header only
        assert request.headers["authorization"] == f"OAuth {PAGE_TOKEN}"
        assert without_secret(str(request.query) + request.body.decode())


def test_an_image_goes_by_its_public_url(rig: Rig) -> None:
    rig.asset.write_bytes(b"\xff\xd8 a jpeg")
    rig.create(planned(public_url="https://example.com/a.jpg", ai_generated=False))
    [image] = rig.fake.containers
    assert image.fields == {
        "image_url": "https://example.com/a.jpg",
        "caption": "A caption",
        "is_ai_generated": "false",
    }
    assert rig.fake.sent("POST /ig-api-upload") == []
    assert rig.fake.published == [0]


def test_an_undeclared_ai_label_is_left_out_and_reported(rig: Rig) -> None:
    created = rig.create(planned(ai_generated=None))
    assert "is_ai_generated" not in rig.fake.containers[0].fields
    assert "ai_generated was not declared" in created.notes[0]


def test_a_paid_placement_gets_metas_paid_partnership_label(rig: Rig) -> None:
    rig.create(planned(paid_placement=True))
    assert rig.fake.containers[0].fields["is_paid_partnership"] == "true"


def test_a_post_ready_after_its_latest_time_is_not_published_until_asked(rig: Rig) -> None:
    """The Mac can sleep while Instagram processes the video."""
    with pytest.raises(PublishError, match="too long ago") as raised:
        rig.create(publish_by=rig.clock.now() + timedelta(seconds=4))  # it is ready after 5
    assert not isinstance(raised.value, OutcomeUnknown)
    assert rig.fake.sent(PUBLISH) == []
    assert rig.create() == REEL
    assert len(rig.fake.containers) == 1


def test_the_quota_is_what_instagram_says_and_nothing_else(rig: Rig) -> None:
    assert "2 of 50 posts used in the last 24 hours" in rig.instagram.quota(ACCOUNT)
    limit = "GET /v27.0/33/content_publishing_limit"
    rig.fake.faults = [(limit, (200, {"data": []})), (limit, graph_error(10, "Denied")[:2])]
    assert "did not say" in rig.instagram.quota(ACCOUNT)
    assert "Denied" in rig.instagram.quota(ACCOUNT)


def test_an_upload_cut_short_goes_on_from_what_arrived(rig: Rig) -> None:
    rig.fake.keep_bytes = 4
    assert rig.create() == REEL
    offsets = [r.headers["offset"] for r in rig.fake.sent("POST /ig-api-upload")]
    assert offsets == ["0", "4"]
    assert rig.fake.containers[0].data == b"0123456789"


def test_a_failed_run_is_continued_with_the_same_container(rig: Rig) -> None:
    rig.fake.faults = [(PUBLISH, graph_error(9, "Daily limit reached")[:2])]
    assert "Daily limit reached" in rig.fail()
    assert rig.create() == REEL
    assert len(rig.fake.containers) == len(rig.fake.sent("POST /ig-api-upload")) == 1


def test_a_container_is_not_used_again_after_a_day_or_an_edit(rig: Rig) -> None:
    refused = (PUBLISH, graph_error(9, "Daily limit reached")[:2])
    rig.fake.faults = [refused]
    rig.fail()
    rig.clock.time += timedelta(hours=24)
    rig.fake.faults = [refused]
    rig.fail()
    assert len(rig.fake.containers) == 2
    rig.create(planned(description="Edited"))
    assert rig.fake.published == [2]
    assert rig.fake.containers[2].fields["caption"] == "Edited"


def test_a_container_meta_ended_is_made_again(rig: Rig) -> None:
    rig.fake.faults = [(PUBLISH, graph_error(9, "Daily limit reached")[:2])]
    rig.fail()
    rig.fake.containers[0].status = "EXPIRED"
    rig.create()
    assert rig.fake.published == [1]


def test_a_video_instagram_cannot_process_fails_and_starts_over_next_time(rig: Rig) -> None:
    rig.fake.faults = [(STATUS, (200, {})), (STATUS, (200, {"status_code": "ERROR"}))]
    assert "could not process a.mp4" in rig.fail()
    assert rig.fake.published == []
    rig.create()
    assert rig.fake.published == [1]


def test_a_lost_answer_is_settled_by_asking_never_by_publishing_again(rig: Rig) -> None:
    rig.fake.faults = [(PUBLISH, "lose")]
    created = rig.create()
    assert (created.network_id, created.status) == (None, "public")
    assert created.url == "https://www.instagram.com/brand.official/"
    assert "look on the profile" in created.notes[0]
    assert len(rig.fake.sent(PUBLISH)) == 1


@pytest.mark.parametrize(
    "fault", ["drop", (500, None), (520, None), graph_error(1, "Unknown error")[:2]]
)
def test_a_publish_nobody_can_settle_is_unknown_until_the_creator_says(
    rig: Rig, fault: Any
) -> None:
    rig.fake.faults = [(PUBLISH, fault)]
    assert "may have published" in rig.fail(OutcomeUnknown)
    rig.fail(OutcomeUnknown)  # a second run only asks
    assert len(rig.fake.sent(PUBLISH)) == 1
    assert rig.create(retry_unknown=True) == REEL
    assert len(rig.fake.containers) == 1


def test_an_unknown_post_is_settled_later(rig: Rig) -> None:
    rig.fake.faults = [(PUBLISH, "drop")]
    rig.fail(OutcomeUnknown)
    rig.fake.token_works = False
    rig.fail(OutcomeUnknown)
    rig.fake.token_works = True
    rig.fake.containers[0].status = "PUBLISHED"
    rig.asset.write_bytes(b"edited")
    created = rig.create()
    assert created.status == "public" and any("before your last edits" in n for n in created.notes)
    assert len(rig.fake.containers) == 1 and len(rig.fake.sent(PUBLISH)) == 1


def test_an_unknown_post_whose_container_expired_never_went_out_so_it_is_made_again(
    rig: Rig,
) -> None:
    rig.fake.faults = [(PUBLISH, "drop")]
    rig.fail(OutcomeUnknown)
    rig.fake.containers[0].status = "EXPIRED"
    rig.create()
    assert rig.fake.published == [1]


def test_a_retry_of_a_post_that_was_out_after_all_does_not_send_a_second_one(rig: Rig) -> None:
    rig.fake.faults = [(PUBLISH, "drop")]
    rig.fail(OutcomeUnknown)
    rig.fake.faults = [(PUBLISH, graph_error(9007, "Not ready")[:2])]
    # It turns PUBLISHED between the check and the retry.
    real_answer = rig.fake.answer

    def answer(request: Any) -> Any:
        result = real_answer(request)
        if request.query.get("fields") == "status_code,status" and rig.fake.faults:
            rig.fake.containers[0].status = "PUBLISHED"
        return result

    rig.fake.answer = answer  # type: ignore[method-assign]
    assert rig.create(retry_unknown=True).status == "public"
    assert rig.fake.published == []


def test_a_video_still_processing_after_minutes_is_left_for_the_next_run(rig: Rig) -> None:
    rig.fake.faults = [(STATUS, (200, {"status_code": "IN_PROGRESS"}))] * 12
    assert "still processing" in rig.fail()
    rig.fake.faults = []
    assert rig.create() == REEL


def test_a_published_post_whose_link_cannot_be_read_is_still_public(rig: Rig) -> None:
    rig.fake.faults = [("GET /900", graph_error(100, "No.")[:2])]
    created = rig.create()
    assert (created.network_id, created.status) == ("900", "public")
    assert created.url == "https://www.instagram.com/brand.official/"


def test_a_revoked_login_says_how_to_log_in_and_never_repeats_the_token(rig: Rig) -> None:
    assert rig.instagram.account_problem(ACCOUNT) is None
    rig.fake.token_works = False
    rig.new_process()
    problem = str(rig.instagram.account_problem(ACCOUNT))
    assert "run postbundle auth instagram --account brand" in problem
    assert without_secret(problem)
    rig.fake.token_works = True
    rig.fake.faults = [("GET /me", graph_error(100, f"Malformed access token {PAGE_TOKEN}")[:2])]
    rig.new_process()
    assert "Malformed access token ***" in str(rig.instagram.account_problem(ACCOUNT))


def test_connect_keeps_the_pages_token(rig: Rig) -> None:
    rig.tokens.tokens.clear()
    assert rig.instagram.connect(ACCOUNT, rig.fake.log_in()) == "brand.official"
    assert rig.tokens.tokens == {ACCOUNT: PAGE_TOKEN}
    asked = {key: value for key, value in rig.fake.login.items() if key != "state"}
    assert asked == {
        "client_id": "11",
        "config_id": "22",
        "redirect_uri": "https://localhost/",
        "response_type": "code",
    }
    assert len(rig.fake.login["state"]) >= 32
    assert all(without_secret(str(r.query)) for r in rig.fake.requests)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"state": "someone-else"}, "not the address this login ended at"),
        ({"code": "another"}, r"Invalid verification code \*\*\*"),
    ],
)
def test_connect_takes_only_this_logins_answer(
    rig: Rig, changes: dict[str, str], message: str
) -> None:
    rig.tokens.tokens.clear()
    with pytest.raises(PublishError, match=message):
        rig.instagram.connect(ACCOUNT, rig.fake.log_in(**changes))
    assert rig.tokens.tokens == {}


@pytest.mark.parametrize("address", ["", "http://[", "https://localhost/?code=x"])
def test_connect_refuses_any_other_address(rig: Rig, address: str) -> None:
    with pytest.raises(PublishError, match="not the address"):
        rig.instagram.connect(ACCOUNT, lambda url: address)
    assert rig.fake.requests == []


def test_connect_asks_which_account_when_the_login_gave_several(rig: Rig) -> None:
    rig.fake.pages.append(("second-token", "Second"))
    with pytest.raises(PublishError, match="set username .* brand.official, Second"):
        rig.instagram.connect(ACCOUNT, rig.fake.log_in())
    rig.config.write_text(CONFIG + 'username = "@second"\n')
    assert rig.instagram.connect(ACCOUNT, rig.fake.log_in()) == "Second"
    assert rig.tokens.tokens == {ACCOUNT: "second-token"}


def test_connect_says_what_is_missing(rig: Rig) -> None:
    rig.fake.pages = [("other-page-token", None)]
    with pytest.raises(PublishError, match="no Page with an Instagram professional account"):
        rig.instagram.connect(ACCOUNT, rig.fake.log_in())
    rig.config.write_text('[accounts.instagram.brand]\napp_id = "11"\n')
    with pytest.raises(PublishError, match="app_secret, config_id"):
        rig.instagram.connect(ACCOUNT, rig.fake.log_in())

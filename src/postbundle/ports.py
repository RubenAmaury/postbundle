"""The core's ports. Adapters implement them; the core depends only on these."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

if TYPE_CHECKING:
    from postbundle.bundle import PlannedPost


@dataclass(frozen=True)
class MediaInfo:
    """What the rules need to know about a video or an image, as the viewer sees it (rotated)."""

    kind: Literal["video", "image"]
    container: str
    video_codec: str
    width_px: int
    height_px: int
    size_bytes: int
    audio_codec: str | None = None
    duration_seconds: float = 0
    frames_per_second: float | None = None


class ProbeError(Exception):
    """The asset is not a video or an image the probe can read; the message says why."""


@dataclass(frozen=True)
class Created:
    """A post as it is on the network. `notes` are what the creator still has to know or do.
    `network_id` is None when the network has the post but did not say its ID. `publish_at` is when
    the network itself makes a `scheduled` one public. `unfinished`: something small is missing,
    and the next `post` must call `create` again with the same checkpoint."""

    network_id: str | None
    url: str | None
    notes: list[str]
    status: Literal["draft", "scheduled", "public"] = "draft"
    publish_at: datetime | None = None
    unfinished: bool = False


class PublishError(Exception):
    """The post did not go out as asked; the message says why, and never holds a token.

    `created` is set when the network may have the post, for what the creator then has to do.
    """

    def __init__(self, message: str, created: Created | None = None) -> None:
        super().__init__(message)
        self.created = created


class TransientError(PublishError):
    """Worth another try (see `retrying`)."""

    def __init__(self, message: str, retry_after_seconds: float = 0) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class OutcomeUnknown(PublishError):
    """The network may have the post: sending it again could create a second one."""


Checkpoint = dict[str, Any]


class Publisher(Protocol):
    """Creates posts on one network (one adapter per network)."""

    def holds(self, post: "PlannedPost") -> bool:
        """Whether the network has no such mode, so the post waits in the journal for `publish`."""

    def account_problem(self, account: str) -> str | None:
        """Why the account cannot be posted to right now (no token, an expired one), and the fix."""

    def quota(self, account: str) -> str:
        """The network's daily limit: what its API says is used, or else where to see it."""

    def create(
        self,
        post: "PlannedPost",
        path: Path,
        checkpoint: Checkpoint | None,
        save: Callable[[Checkpoint], None],
        retry_unknown: bool = False,
        thumbnail: Path | None = None,
        publish_by: datetime | None = None,
    ) -> Created:
        """Creates the post, or finishes one an earlier run left at `checkpoint`. `path` is its
        asset, and `thumbnail` the image at its `thumbnail_path`.

        `save` puts a new checkpoint in the journal before a step that must not be repeated blindly.
        Raises PublishError, or OutcomeUnknown while the network may have the post and cannot say;
        `retry_unknown` is the creator's word that it does not have it. When `publish_by` passes
        before a post that `holds` is out, it raises PublishError and publishes nothing.
        """


class TokenStore(Protocol):
    """Keeps each account's token (the OS keychain in production). Raises PublishError."""

    def get(self, account: str) -> str | None: ...

    def set(self, account: str, token: str) -> None: ...


class MediaProbe(Protocol):
    """Reads an asset's duration, size, aspect and codecs (ffprobe in production)."""

    def probe(self, path: Path) -> MediaInfo: ...


class Launchctl(Protocol):
    """Runs macOS's `launchctl` for the current user."""

    def __call__(self, *arguments: str) -> tuple[int, str]:
        """Its exit code, and what it printed."""


class Clock(Protocol):
    """Time, so waiting is testable. `now` has its timezone."""

    def now(self) -> datetime: ...

    def sleep(self, seconds: float) -> None: ...

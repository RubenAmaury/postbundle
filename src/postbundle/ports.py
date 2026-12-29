"""The core's ports. Adapters implement them; the core depends only on these.

`Publisher`, `TokenStore` and `Clock` are empty until the tickets that use them give them methods.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol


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


class Publisher(Protocol):
    """Creates posts on one network (one adapter per network)."""


class TokenStore(Protocol):
    """Keeps each account's tokens (the OS keychain in production)."""


class MediaProbe(Protocol):
    """Reads an asset's duration, size, aspect and codecs (ffprobe in production)."""

    def probe(self, path: Path) -> MediaInfo: ...


class Clock(Protocol):
    """Tells the time, so scheduling is testable."""

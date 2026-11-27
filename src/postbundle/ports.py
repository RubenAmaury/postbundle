"""The core's ports. Adapters implement them; the core depends only on these.

Empty until the tickets that use them give them methods.
"""

from typing import Protocol


class Publisher(Protocol):
    """Creates posts on one network (one adapter per network)."""


class TokenStore(Protocol):
    """Keeps each account's tokens (the OS keychain in production)."""


class MediaProbe(Protocol):
    """Reads an asset's duration, size, aspect and codecs (ffprobe in production)."""


class Clock(Protocol):
    """Tells the time, so scheduling is testable."""

"""Python runs this at startup when it is on PYTHONPATH: the installed command under test then uses
the fake networks and tokens in memory. postbundle itself has no switch that could do it.
"""

import os

from fake_instagram import PAGE_TOKEN, instagram_at
from fake_server import FakeClock, MemoryTokens
from fake_tiktok import tiktok_at
from fake_youtube import REFRESH_TOKEN, youtube_at

from postbundle import wiring
from postbundle.config import config_file
from postbundle.instagram import Instagram
from postbundle.tiktok import TikTok
from postbundle.youtube import YouTube


def _youtube() -> YouTube:
    tokens = MemoryTokens(es=REFRESH_TOKEN)
    return youtube_at(os.environ["FAKE_YOUTUBE_URL"], config_file(), tokens, FakeClock())


def _tiktok() -> TikTok:
    tokens = MemoryTokens()
    tokens.set("tiktok:brand", "refresh-0")
    return tiktok_at(os.environ["FAKE_TIKTOK_URL"], config_file(), tokens, FakeClock())


def _instagram() -> Instagram:
    tokens = MemoryTokens()
    tokens.set("instagram:brand", PAGE_TOKEN)
    return instagram_at(os.environ["FAKE_INSTAGRAM_URL"], config_file(), tokens, FakeClock())


def _no_launchctl(*_: str) -> tuple[int, str]:
    raise AssertionError("a test reached the real launchd")


wiring.launchctl = _no_launchctl
wiring.youtube = _youtube
wiring.instagram = _instagram
wiring.tiktok = _tiktok

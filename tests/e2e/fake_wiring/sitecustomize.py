"""Python runs this at startup when it is on PYTHONPATH: the installed command under test then uses
the fake YouTube and a token in memory. postbundle itself has no switch that could do it.
"""

import os

from fake_youtube import REFRESH_TOKEN, FakeClock, MemoryTokens, youtube_at

from postbundle import wiring
from postbundle.config import config_file
from postbundle.youtube import YouTube


def _youtube() -> YouTube:
    tokens = MemoryTokens(es=REFRESH_TOKEN)
    return youtube_at(os.environ["FAKE_YOUTUBE_URL"], config_file(), tokens, FakeClock())


wiring.youtube = _youtube

"""Setup checks for `postbundle doctor`."""

import os
import shutil
from dataclasses import dataclass

from postbundle.config import config_dir


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    hint: str = ""


def run_checks() -> list[Check]:
    directory = config_dir()
    readable = directory.is_dir() and os.access(directory, os.R_OK | os.X_OK)
    return [
        Check("ffprobe", shutil.which("ffprobe") is not None, "install it: brew install ffmpeg"),
        Check(
            "config directory",
            readable,
            f"create it: mkdir -p {directory}"
            if not directory.exists()
            else f"make it readable: chmod u+rx {directory}",
        ),
    ]

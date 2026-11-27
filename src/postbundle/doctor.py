"""Setup checks for `postbundle doctor`."""

import os
import shutil
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    hint: str = ""


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "postbundle"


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

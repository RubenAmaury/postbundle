"""Makes `uv run release` work: uv runs a directory that has a __main__.py."""

import runpy
from pathlib import Path

script = Path(__file__).resolve().parents[1] / "scripts" / "release.py"
runpy.run_path(str(script), run_name="__main__")

"""The package, docs and examples carry no accounts, client IDs, keys or data of the maintainers."""

import os
import re
import subprocess
import tarfile
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]

FORBIDDEN = {
    "Google client ID": r"\d+-\w{20,}\.apps\.googleusercontent\.com",
    "Google client secret": r"GOCSPX-[\w-]+",
    "Google API key": r"AIza[\w-]{35}",
    "Google token": r"\bya29\.[\w-]+|\b1//0[\w-]{20,}",
    "YouTube channel": r"\bUC[\w-]{22}\b",
    "Meta token": r"\b(EAA|IGAA|IGQ)\w{20,}",
    "Meta app or account ID": r"\b\d{15,17}\b",
    "TikTok client key": r"\b(aw|sbaw)[a-z0-9]{14,16}\b",
    "TikTok token": r"\b(act|rft)\.[\w!.-]{20,}",
    "GitHub or PyPI token": r"\bgh[pousr]_\w{20,}|\bgithub_pat_\w{20,}|\bpypi-[\w-]{20,}",
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY",
    "email address": r"[\w.+-]+@(?!example\.)[\w-]+\.[a-z]{2,}",
    "home folder": r"/(Users|home)/\w+",
}


def findings(text: str) -> list[str]:
    return [name for name, pattern in FORBIDDEN.items() if re.search(pattern, text)]


# Joined here, so that no secret scanner takes this file's samples for real ones.
@pytest.mark.parametrize(
    ("name", "sample"),
    [
        ("Google client ID", "123456789012-" + "a1b2" * 8 + ".apps.googleusercontent.com"),
        ("Google client secret", "GOCSPX" + "-a1b2c3d4"),
        ("Google API key", "AI" + "za" + "a1B2c" * 7),
        ("Google token", "ya29" + ".a0AbCdEf"),
        ("YouTube channel", "UC" + "a1B2" * 5 + "c3"),
        ("Meta token", "EA" + "AB" + "a1B2" * 10),
        ("Meta app or account ID", "17841400" + "000000001"),
        ("TikTok client key", "aw" + "a1b2" * 4),
        ("TikTok token", "act" + "." + "a1B2" * 8),
        ("GitHub or PyPI token", "gh" + "p_" + "a1B2" * 9),
        ("private key", "-----BEGIN RSA " + "PRIVATE KEY-----"),
        ("email address", "someone" + "@gmail.com"),
        ("home folder", "/Users" + "/someone/bundle"),
    ],
)
def test_the_scan_finds(name: str, sample: str) -> None:
    assert name in findings(f'value = "{sample}"')


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    """The built wheel and sdist: $POSTBUNDLE_DIST (ci-local's build), else a fresh build."""
    if built := os.environ.get("POSTBUNDLE_DIST"):
        return Path(built)
    subprocess.run(["uv", "build", "--quiet", "--out-dir", str(tmp_path)], cwd=ROOT, check=True)
    return tmp_path


def packaged(dist: Path) -> Iterator[tuple[str, bytes]]:
    [wheel], [sdist] = dist.glob("*.whl"), dist.glob("*.tar.gz")
    with zipfile.ZipFile(wheel) as archive:
        for name in archive.namelist():
            yield f"{wheel.name}/{name}", archive.read(name)
    with tarfile.open(sdist) as archive:
        for member in archive:
            if file := archive.extractfile(member):
                yield f"{sdist.name}/{member.name}", file.read()


def test_the_built_package_docs_and_examples_hold_no_maintainer_data(dist: Path) -> None:
    files = dict(packaged(dist))
    assert any(name.endswith("postbundle/cli.py") for name in files)
    for pattern in ("*.md", "docs/**/*.*", "examples/**/*.*"):
        files |= {str(path.relative_to(ROOT)): path.read_bytes() for path in ROOT.glob(pattern)}
    found = {
        name: hits
        for name, content in files.items()
        # RECORD holds only file hashes, whose random text can look like a token.
        if not name.endswith(".dist-info/RECORD")
        and (hits := findings(name + "\n" + content.decode(errors="replace")))
    }
    assert found == {}

"""The MediaProbe adapter, against a fake `ffprobe` that prints canned output."""

import json
from pathlib import Path
from typing import Any

import pytest

from postbundle.ffprobe import Ffprobe
from postbundle.ports import MediaInfo, ProbeError

VIDEO: dict[str, Any] = {
    "codec_type": "video",
    "codec_name": "h264",
    "width": 1920,
    "height": 1080,
    "avg_frame_rate": "60/2",
    "disposition": {"attached_pic": 0},
}
AUDIO: dict[str, Any] = {"codec_type": "audio", "codec_name": "aac"}
MP4 = {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "12.5"}


@pytest.fixture
def asset(tmp_path: Path) -> Path:
    path = tmp_path / "-i clip%03d.mp4"
    path.write_bytes(b"12345")
    return path


def _ffprobe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> None:
    command = tmp_path / "bin" / "ffprobe"
    command.parent.mkdir()
    command.write_text(f"#!/bin/sh\n{script}\n")
    command.chmod(0o755)
    monkeypatch.setenv("PATH", str(command.parent), prepend=":")


def _prints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, streams: list[Any], format: Any
) -> None:
    (tmp_path / "out.json").write_text(json.dumps({"streams": streams, "format": format}))
    _ffprobe(tmp_path, monkeypatch, f"cat '{tmp_path}/out.json'")


def test_a_video(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asset: Path) -> None:
    cover_art = VIDEO | {"codec_name": "mjpeg", "disposition": {"attached_pic": 1}}
    _prints(tmp_path, monkeypatch, [cover_art, AUDIO, VIDEO], MP4)
    assert Ffprobe().probe(asset) == MediaInfo(
        kind="video",
        container="MP4/MOV",
        video_codec="h264",
        audio_codec="aac",
        width_px=1920,
        height_px=1080,
        duration_seconds=12.5,
        frames_per_second=30,
        size_bytes=5,
    )


@pytest.mark.parametrize("rotation", [90, -90, 270])
def test_a_phone_video_is_measured_as_it_is_seen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asset: Path, rotation: int
) -> None:
    rotated = VIDEO | {"side_data_list": [{}, {"rotation": rotation}]}
    _prints(tmp_path, monkeypatch, [rotated], MP4)
    media = Ffprobe().probe(asset)
    assert (media.width_px, media.height_px, media.audio_codec) == (1080, 1920, None)


def test_an_image(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asset: Path) -> None:
    _prints(tmp_path, monkeypatch, [VIDEO | {"codec_name": "mjpeg"}], {"format_name": "jpeg_pipe"})
    media = Ffprobe().probe(asset)
    assert (media.kind, media.container, media.duration_seconds) == ("image", "JPEG", 0)


@pytest.mark.parametrize(
    ("streams", "format", "message"),
    [
        ([AUDIO], MP4, "no video"),
        ([VIDEO], {"format_name": "mov,mp4"}, "duration"),
        ([VIDEO], {"format_name": "mov,mp4", "duration": "N/A"}, "duration"),
        ([{"codec_type": "video"}], MP4, "no video"),
    ],
)
def test_media_without_what_the_rules_need_is_an_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    asset: Path,
    streams: list[Any],
    format: Any,
    message: str,
) -> None:
    _prints(tmp_path, monkeypatch, streams, format)
    with pytest.raises(ProbeError, match=message):
        Ffprobe().probe(asset)


def test_a_file_ffprobe_rejects_is_an_error_with_its_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asset: Path
) -> None:
    _ffprobe(tmp_path, monkeypatch, "echo 'moov atom not found' >&2; exit 1")
    with pytest.raises(ProbeError, match="moov atom not found"):
        Ffprobe().probe(asset)


def test_the_file_name_never_reaches_ffprobe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asset: Path
) -> None:
    _ffprobe(tmp_path, monkeypatch, 'echo "args:$* stdin:$(cat)" >&2; exit 1')
    with pytest.raises(ProbeError) as error:
        Ffprobe().probe(asset)
    assert "clip" not in str(error.value)
    assert "stdin:12345" in str(error.value)


def test_without_ffprobe_the_error_says_how_to_install_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asset: Path
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    with pytest.raises(ProbeError, match="brew install ffmpeg"):
        Ffprobe().probe(asset)

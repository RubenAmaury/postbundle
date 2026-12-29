"""The production MediaProbe: `ffprobe`."""

import json
import subprocess
from pathlib import Path
from typing import Any

from postbundle.ports import MediaInfo, ProbeError

TIMEOUT_SECONDS = 60

# ffprobe's demuxers postbundle lets it use: containers only, none of the playlist formats
# (HLS, concat) that make it open other files or URLs named inside the asset.
CONTAINERS = {
    "mov": "MP4/MOV",
    "matroska": "WebM/MKV",
    "avi": "AVI",
    "flv": "FLV",
    "mpeg": "MPEG-PS",
    "mpegts": "MPEG-TS",
    "asf": "WMV",
    "jpeg_pipe": "JPEG",
    "png_pipe": "PNG",
    "webp_pipe": "WebP",
}

# The file goes in on stdin (`fd:`), so its name is never parsed as an option, a protocol or a
# numbered-image pattern, and ffprobe may open nothing else.
COMMAND = [
    *("ffprobe", "-v", "error", "-of", "json"),
    *("-protocol_whitelist", "fd", "-format_whitelist", ",".join(CONTAINERS)),
    "-show_entries",
    "format=format_name,duration:stream=codec_type,codec_name,width,height,avg_frame_rate"
    ":stream_disposition=attached_pic:stream_side_data=rotation",
    "fd:",
]


class Ffprobe:
    def probe(self, path: Path) -> MediaInfo:
        try:
            with path.open("rb") as asset:
                result = subprocess.run(
                    COMMAND, stdin=asset, capture_output=True, timeout=TIMEOUT_SECONDS
                )
            size_bytes = path.stat().st_size
        except FileNotFoundError as error:
            if error.filename != COMMAND[0]:
                raise ProbeError(f"cannot read it: {error.strerror}") from error
            raise ProbeError("ffprobe is not installed: brew install ffmpeg") from error
        except subprocess.TimeoutExpired as error:
            raise ProbeError(f"ffprobe took over {TIMEOUT_SECONDS} seconds") from error
        except OSError as error:
            raise ProbeError(f"cannot read it: {error.strerror}") from error
        if result.returncode != 0:
            reason = result.stderr.decode(errors="replace").strip()
            raise ProbeError(f"not a video or an image ffprobe can read: {reason}")
        return _media(json.loads(result.stdout), size_bytes)


def _media(output: dict[str, Any], size_bytes: int) -> MediaInfo:
    streams, format = output["streams"], output["format"]
    video = next(
        (
            s
            for s in streams
            if s.get("codec_type") == "video"
            and s.get("width")
            and s.get("height")
            and not s.get("disposition", {}).get("attached_pic")  # cover art
        ),
        None,
    )
    if video is None:
        raise ProbeError("it has no video or image in it")
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    container = format["format_name"].split(",")[0]
    is_image = container.endswith("_pipe")
    try:
        duration_seconds = 0 if is_image else float(format.get("duration"))
    except (TypeError, ValueError) as error:
        raise ProbeError("it does not say its duration") from error
    width_px, height_px = video["width"], video["height"]
    rotation_degrees = next(
        (d["rotation"] for d in video.get("side_data_list", []) if "rotation" in d), 0
    )
    if round(rotation_degrees) % 180 == 90:
        width_px, height_px = height_px, width_px
    frames, _, seconds = video.get("avg_frame_rate", "0/0").partition("/")
    return MediaInfo(
        kind="image" if is_image else "video",
        container=CONTAINERS.get(container, container),
        video_codec=video.get("codec_name", "unknown"),
        audio_codec=audio.get("codec_name") if audio else None,
        width_px=width_px,
        height_px=height_px,
        duration_seconds=duration_seconds,
        frames_per_second=int(frames) / int(seconds) if int(seconds or 0) else None,
        size_bytes=size_bytes,
    )

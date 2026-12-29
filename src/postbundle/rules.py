"""What each network accepts. Limits read in the networks' own docs on 2026-12-29:

- YouTube: https://support.google.com/youtube/answer/71673 and
  https://developers.google.com/youtube/v3/docs/videos
- Shorts: https://support.google.com/youtube/answer/15424877
- Thumbnails: https://support.google.com/youtube/answer/72431 and
  https://developers.google.com/youtube/v3/docs/thumbnails/set
- Instagram: https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-user/media
- TikTok: https://developers.tiktok.com/doc/content-posting-api-media-requirements
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass

from postbundle.manifest import Metadata, Network
from postbundle.ports import MediaInfo

Broken = tuple[str, str]  # rule, message

NAMES: dict[Network, str] = {"youtube": "YouTube", "instagram": "Instagram", "tiktok": "TikTok"}


@dataclass(frozen=True)
class Limits:
    """A limit left out is one the network does not set."""

    max_size_bytes: int
    containers: tuple[str, ...] = ()
    video_codecs: tuple[str, ...] = ()
    audio_codecs: tuple[str, ...] = ()
    duration_seconds: tuple[float, float] | None = None
    aspect_ratio: tuple[float, float] | None = None  # width / height
    width_px: tuple[int, int] | None = None
    height_px: tuple[int, int] | None = None
    frames_per_second: tuple[float, float] | None = None


# A kind of asset that is missing here is one the network, or postbundle, cannot post there.
# "GB" and "MB" are read as decimal, the stricter reading.
LIMITS: dict[tuple[Network, str], Limits] = {
    # shortcut: YouTube's 15-minute cap on unverified accounts is not checked, the file cannot
    # tell; when the adapter can ask the channel, check it there.
    ("youtube", "video"): Limits(max_size_bytes=256_000_000_000, duration_seconds=(0, 12 * 3600)),
    ("instagram", "video"): Limits(
        max_size_bytes=300_000_000,
        containers=("MP4/MOV",),
        video_codecs=("h264", "hevc"),
        audio_codecs=("aac",),
        duration_seconds=(3, 15 * 60),
        aspect_ratio=(0.01, 10),
        width_px=(1, 1920),
        frames_per_second=(23, 60),
    ),
    # Instagram scales an image's width itself, so only its shape is a limit.
    ("instagram", "image"): Limits(
        max_size_bytes=8_000_000, containers=("JPEG",), aspect_ratio=(4 / 5, 1.91)
    ),
    ("tiktok", "video"): Limits(
        max_size_bytes=4_000_000_000,
        containers=("MP4/MOV", "WebM/MKV"),
        video_codecs=("h264", "hevc", "vp8", "vp9"),
        duration_seconds=(0, 10 * 60),
        width_px=(360, 4096),
        height_px=(360, 4096),
        frames_per_second=(23, 60),
    ),
}

ASPECT_TOLERANCE = 0.01  # 1200x628, the usual 1.91:1 image, is really 1.9108:1


def unsupported(network: Network, kind: str) -> Broken:
    return "kind_unsupported", f"postbundle cannot post {kind} assets to {NAMES[network]}"


def check_media(network: Network, media: MediaInfo) -> Iterator[Broken]:
    limits = LIMITS.get((network, media.kind))
    if limits is None:
        yield unsupported(network, media.kind)
        return
    name = NAMES[network]

    def one_of(rule: str, value: str | None, allowed: tuple[str, ...]) -> Iterator[Broken]:
        if allowed and value is not None and value not in allowed:
            yield rule, f"{value}: {name} takes {', '.join(allowed)}"

    def between(
        rule: str, value: float | None, bounds: tuple[float, float] | None, unit: str
    ) -> Iterator[Broken]:
        if bounds and value is not None and not bounds[0] <= value <= bounds[1]:
            yield rule, f"{value:.6g}{unit}: {name} takes {bounds[0]:.6g} to {bounds[1]:.6g}{unit}"

    if media.size_bytes > limits.max_size_bytes:
        size_mb, max_mb = media.size_bytes / 1e6, limits.max_size_bytes / 1e6
        yield "file_size", f"{size_mb:.1f} MB: {name} takes up to {max_mb:.0f} MB"
    yield from one_of("container", media.container, limits.containers)
    yield from one_of("video_codec", media.video_codec, limits.video_codecs)
    yield from one_of("audio_codec", media.audio_codec, limits.audio_codecs)
    yield from between("duration", media.duration_seconds, limits.duration_seconds, " s")
    yield from between("dimensions", media.width_px, limits.width_px, " px wide")
    yield from between("dimensions", media.height_px, limits.height_px, " px high")
    yield from between("frame_rate", media.frames_per_second, limits.frames_per_second, " fps")
    if limits.aspect_ratio:
        low, high = limits.aspect_ratio
        ratio = media.width_px / media.height_px
        if not low * (1 - ASPECT_TOLERANCE) <= ratio <= high * (1 + ASPECT_TOLERANCE):
            yield "aspect_ratio", f"{ratio:.3f}:1: {name} takes {low:.6g}:1 to {high:.6g}:1"


def is_short(media: MediaInfo) -> bool:
    """Whether YouTube shows the video as a Short. Its API has no setting for it."""
    return media.width_px <= media.height_px and media.duration_seconds <= 3 * 60


def check_thumbnail(media: MediaInfo, short: bool | None) -> Iterator[Broken]:
    """`short` is None when the video could not be read."""
    if media.container not in ("JPEG", "PNG"):
        yield "thumbnail_format", f"{media.container}: YouTube takes a JPEG or PNG thumbnail"
    if media.size_bytes > 50_000_000:
        size_mb = media.size_bytes / 1e6
        yield "thumbnail_size", f"{size_mb:.1f} MB: YouTube takes a thumbnail of up to 50 MB"
    if short and media.height_px < 640:
        yield "thumbnail_dimensions", f"{media.height_px} px high: a Short's needs at least 640"
    if short is False and media.width_px < 640:
        yield "thumbnail_dimensions", f"{media.width_px} px wide: YouTube needs at least 640"


def check_text(network: Network, metadata: Metadata) -> Iterator[Broken]:
    title, description = metadata.title or "", metadata.description or ""
    if network == "youtube":
        if not title.strip():
            yield "title_missing", "YouTube needs a title"
        yield from _length("title", title, 100)
        yield from _length("description", description, 5000)
        for field, text in (("title", title), ("description", description)):
            if "<" in text or ">" in text:
                yield f"{field}_characters", f"YouTube takes no < or > in the {field}"
        # YouTube counts the separators, and quotes around a tag that has a space.
        tags = " ".join(f'"{tag}"' if " " in tag else tag for tag in metadata.tags or [])
        yield from _length("tags", tags, 500)
        for field in ("made_for_kids", "paid_placement"):
            if getattr(metadata, field) is None:
                yield (
                    f"{field}_undeclared",
                    f"YouTube needs the creator's own answer: set {field} to true or false "
                    "(once, under defaults, covers every post)",
                )
        return
    yield from _length("description", description, 2200)
    if network == "instagram":
        for rule, mark, most in (("hashtags", "#", 30), ("mentions", "@", 20)):
            count = len(re.findall(rf"(?<!\w){mark}\w", description))
            if count > most:
                yield rule, f"{count} {rule}: Instagram takes up to {most}"


def _length(field: str, text: str, most: int) -> Iterator[Broken]:
    if len(text) > most:
        yield f"{field}_length", f"the {field} has {len(text)} characters, over the {most} allowed"

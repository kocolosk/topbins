"""Validate an exported MP4, remux it for fast start, and extract a poster.

The published clip is never transcoded: streams are copied, metadata dropped
and the index moved to the front. Only the single poster frame is encoded.
"""

import datetime
import json
import math
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from topbins.errors import PublishError
from topbins.tools import run_text

VIDEO_LIMIT = 100_000_000
_ALLOWED_TAGS = frozenset(
    {
        "major_brand",
        "minor_version",
        "compatible_brands",
        "encoder",
        "language",
        "handler_name",
        "vendor_id",
    }
)
_IDENTIFYING = re.compile(
    r"GPS|:(?:Location[^:]*|Keywords|Subject|HierarchicalSubject|Comment|Artist"
    r"|Author|OwnerName|Description|Title)$",
    re.IGNORECASE,
)
_ZONED = re.compile(r".*(?:Z|[+-]\d{2}:\d{2})")


@dataclass(frozen=True)
class PreparedVideo:
    width: int
    height: int
    duration: float
    capture_time: str | None
    poster_bytes: bytes


def number(value: object) -> float:
    """Like JavaScript Number(): NaN for anything that is not numeric."""
    if isinstance(value, bool) or value is None:
        return math.nan
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return math.nan
    return math.nan


def format_number(value: float) -> str:
    """Format like JavaScript String(number): 1 rather than 1.0."""
    return str(int(value)) if float(value).is_integer() else repr(float(value))


def _command(tool: str, args: list[str]) -> str:
    return run_text(
        tool,
        args,
        timeout=120,
        error=(
            f"{tool} failed preparing video. Run `topbins doctor`; check the file "
            "and web export profile."
        ),
    )


def _inspect(path: Path) -> dict[str, Any]:
    output = _command(
        "ffprobe",
        ["-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
    )
    return json.loads(output)


def _rotation(stream: dict[str, Any]) -> float:
    for item in stream.get("side_data_list") or []:
        if "rotation" in item:
            return number(item["rotation"])
    return 0


def _capture_time(created: object) -> str | None:
    if not isinstance(created, str) or not _ZONED.fullmatch(created):
        return None
    try:
        moment = datetime.datetime.fromisoformat(created)
    except ValueError:
        return None
    moment = moment.astimezone(datetime.UTC)
    return f"{moment:%Y-%m-%dT%H:%M:%S}.{moment.microsecond // 1000:03d}Z"


def prepare_video(
    source: Path,
    output: Path,
    poster: Path,
    *,
    poster_time: float | None = None,
    poster_path: Path | None = None,
) -> PreparedVideo:
    before = _inspect(source)
    streams = before.get("streams", [])
    videos = [s for s in streams if s.get("codec_type") == "video"]
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    if (
        len(videos) != 1
        or videos[0].get("codec_name") != "h264"
        or videos[0].get("pix_fmt") not in ("yuv420p", "yuvj420p")
        or videos[0].get("color_transfer") in ("smpte2084", "arib-std-b67")
        or len(audio) > 1
        or any(s.get("codec_name") != "aac" for s in audio)
    ):
        raise PublishError(
            "Video needs an MP4 web export: H.264 8-bit SDR, AAC audio if "
            "present, one video/audio track. No automatic transcoding is performed."
        )
    video = videos[0]
    fmt = before.get("format", {})
    if "mp4" not in str(fmt.get("format_name", "")).split(","):
        raise PublishError("Video must be an MP4 export.")
    duration = number(fmt.get("duration"))
    raw_width, raw_height = video.get("width"), video.get("height")
    if (
        not math.isfinite(duration)
        or duration <= 0
        or not isinstance(raw_width, int)
        or not isinstance(raw_height, int)
        or not raw_width
        or not raw_height
    ):
        raise PublishError("Video has invalid dimensions or duration.")
    angle = _rotation(video)
    if not math.isfinite(angle) or angle % 90 != 0:
        raise PublishError(
            "Video rotation must be a multiple of 90 degrees; export a normalized MP4."
        )
    swap = abs(angle % 180) == 90
    width, height = (raw_height, raw_width) if swap else (raw_width, raw_height)
    if (
        width < 1
        or height < 1
        or width > 12000
        or height > 12000
        or width * height > 100_000_000
    ):
        raise PublishError("Video dimensions exceed supported media limits.")
    frames, _, seconds = str(video.get("avg_frame_rate") or "0/1").partition("/")
    denominator = number(seconds)
    fps = number(frames) / denominator if denominator else math.nan
    if (
        width > 1920
        or height > 1920
        or duration > 30
        or fps > 60
        or number(fmt.get("size")) > 30_000_000
        or number(fmt.get("bit_rate")) > 15_000_000
    ):
        print(
            "Video exceeds the recommended web profile (1080p, 30-60 fps, "
            "10-30 seconds); consider a smaller export.",
            file=sys.stderr,
        )
    if poster_time is None:
        poster_time = min(1, duration / 2)
    if not math.isfinite(poster_time) or poster_time < 0 or poster_time >= duration:
        raise PublishError("poster_time must fall within the video duration.")
    _command(
        "ffmpeg",
        [
            "-v", "error", "-nostdin", "-y",
            "-i", str(source),
            "-map", "0:v:0", "-map", "0:a:0?",
            "-c", "copy",
            "-map_metadata", "-1", "-map_metadata:s", "-1", "-map_chapters", "-1",
            "-movflags", "+faststart",
            str(output),
        ],
    )  # fmt: skip
    after = _inspect(output)
    after_streams = after.get("streams", [])
    after_video = next(
        (s for s in after_streams if s.get("codec_type") == "video"), None
    )
    after_audio = [s for s in after_streams if s.get("codec_type") == "audio"]
    if (
        after_video is None
        or after_video.get("codec_name") != video.get("codec_name")
        or after_video.get("width") != raw_width
        or after_video.get("height") != raw_height
        or _rotation(after_video) != angle
        or len(after_audio) != len(audio)
        or not abs(number(after.get("format", {}).get("duration")) - duration) <= 0.1
    ):
        raise PublishError("Video remux changed required playback properties.")
    all_tags = [after.get("format", {}).get("tags")]
    all_tags += [s.get("tags") for s in after_streams]
    for tags in all_tags:
        if tags and any(key not in _ALLOWED_TAGS for key in tags):
            raise PublishError("Video retains unapproved metadata after remux.")
    metadata = json.loads(_command("exiftool", ["-j", "-G1", "-n", str(output)]))
    if any(_IDENTIFYING.search(key) for key in (metadata[0] if metadata else {})):
        raise PublishError(
            "Video retains identifying metadata after remux; export a clean web copy."
        )
    if output.stat().st_size >= VIDEO_LIMIT:
        raise PublishError(
            "Published MP4 must be under 100 MB; export a smaller 1080p clip."
        )
    # FFmpeg normalizes rotation when decoding the poster. It never transcodes
    # the published MP4; only this single still frame is encoded.
    seek = [] if poster_path else ["-ss", format_number(poster_time)]
    _command(
        "ffmpeg",
        [
            "-v", "error", "-nostdin", "-y",
            *seek,
            "-i", str(poster_path or output),
            "-frames:v", "1",
            "-vf",
            "scale=w='min(2560,iw)':h='min(2560,ih)':force_original_aspect_ratio=decrease",
            "-map_metadata", "-1",
            "-threads", "1",
            str(poster),
        ],
    )  # fmt: skip
    _command("exiftool", ["-overwrite_original", "-all=", str(poster)])
    created = (fmt.get("tags") or {}).get("creation_time") or (
        video.get("tags") or {}
    ).get("creation_time")
    return PreparedVideo(
        width=width,
        height=height,
        duration=number(after.get("format", {}).get("duration")),
        capture_time=_capture_time(created),
        poster_bytes=poster.read_bytes(),
    )

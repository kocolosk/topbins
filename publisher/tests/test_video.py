import json
from pathlib import Path

import pytest
from conftest import tool

from topbins.errors import PublishError
from topbins.video import prepare_video


def probe(path: Path) -> dict:
    return json.loads(
        tool(
            "ffprobe", "-v", "error", "-show_format", "-show_streams",
            "-of", "json", str(path),
        )
    )  # fmt: skip


def packets(path: Path) -> list[dict]:
    return json.loads(
        tool(
            "ffprobe", "-v", "error", "-show_packets", "-show_data_hash", "sha256",
            "-show_entries",
            "packet=stream_index,data_hash,pts_time,dts_time,duration_time",
            "-of", "json", str(path),
        )
    )["packets"]  # fmt: skip


def test_remuxes_without_changing_packets_strips_metadata_and_makes_a_poster(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.mp4"
    output = tmp_path / "published.mp4"
    poster = tmp_path / "poster.jpg"
    tool(
        "ffmpeg", "-v", "error",
        "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
        "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
        "-metadata", "location=+10.0000+010.0000/",
        "-metadata", "comment=synthetic-private-keyword",
        "-metadata", "creation_time=2026-10-10T12:00:00Z",
        str(source),
    )  # fmt: skip
    original = source.read_bytes()
    result = prepare_video(source, output, poster, poster_time=0.2)
    assert (result.width, result.height) == (320, 180)
    assert result.capture_time == "2026-10-10T12:00:00.000Z"
    assert result.duration >= 1
    assert result.poster_bytes[0] == 0xFF
    assert source.read_bytes() == original
    published = output.read_bytes()
    assert original.index(b"moov") > original.index(b"mdat")
    assert published.index(b"moov") < published.index(b"mdat")
    after = probe(output)
    assert [s["codec_name"] for s in after["streams"]] == ["h264", "aac"]
    assert "synthetic-private-keyword" not in json.dumps(after)
    assert "location" not in after["format"]["tags"]
    assert "location-eng" not in after["format"]["tags"]
    before_packets, after_packets = packets(source), packets(output)
    for track in (0, 1):
        assert [p for p in after_packets if p["stream_index"] == track] == [
            p for p in before_packets if p["stream_index"] == track
        ]

    with pytest.raises(PublishError, match="duration"):
        prepare_video(source, output, poster, poster_time=100)

    rotated = tmp_path / "rotated.mp4"
    tool(
        "ffmpeg", "-v", "error", "-display_rotation", "90", "-i", str(source),
        "-c", "copy", str(rotated),
    )  # fmt: skip
    rotation = prepare_video(rotated, output, poster)
    assert (rotation.width, rotation.height) == (180, 320)

    unsupported = tmp_path / "unsupported.mp4"
    tool(
        "ffmpeg", "-v", "error", "-i", str(source), "-an", "-c:v", "mpeg4",
        str(unsupported),
    )  # fmt: skip
    with pytest.raises(PublishError, match=r"H\.264"):
        prepare_video(unsupported, output, poster)

    invalid = tmp_path / "invalid.mp4"
    invalid.write_text("not a video")
    with pytest.raises(PublishError, match="ffprobe"):
        prepare_video(invalid, output, poster)

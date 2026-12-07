import json
import re
from pathlib import Path

import pytest
from conftest import (
    BASIC_MANIFEST,
    SRGB_PROFILE,
    TOKEN,
    Recorded,
    StubServer,
    exiftool_json,
    make_jpeg,
    tool,
)

from topbins.cli import main


def run(*argv: str) -> int:
    return main(list(argv))


def pixels(path: Path) -> bytes:
    return tool(
        "ffmpeg", "-v", "error", "-noautorotate", "-i", str(path), "-f", "md5", "-"
    )


def test_reports_a_missing_export_folder(
    tmp_path: Path, token: str, capsys: pytest.CaptureFixture[str]
) -> None:
    status = run(
        "import", str(tmp_path / "missing"), "--endpoint", "http://127.0.0.1:1"
    )
    assert status == 1
    err = capsys.readouterr().err
    assert "Import folder does not exist" in err
    assert "lock" not in err


def test_refuses_to_run_while_another_import_holds_the_lock(
    tmp_path: Path, token: str, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / ".topbins-state.json.lock").write_text("")
    assert run("import", str(tmp_path), "--endpoint", "http://127.0.0.1:1") == 1
    assert "import lock already exists" in capsys.readouterr().err
    assert (tmp_path / ".topbins-state.json.lock").exists()


def test_rejects_unsupported_files_found_in_the_folder(
    tmp_path: Path, token: str, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "match.toml").write_text(BASIC_MANIFEST)
    (tmp_path / "notes.txt").write_text("")
    assert run("import", str(tmp_path), "--endpoint", "http://127.0.0.1:1") == 1
    assert "notes.txt: unsupported file" in capsys.readouterr().err
    assert not (tmp_path / ".topbins-state.json.lock").exists()


def test_imports_a_synthetic_jpeg_without_changing_pixels_or_exposing_keywords(
    tmp_path: Path,
    server: StubServer,
    token: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assets: set[str] = set()
    published_state: list[str] = []
    transient_failure = [True]
    state_before_request: list[bool] = []
    state_file = tmp_path / ".topbins-state.json"
    server.on_request = lambda: state_before_request.append(state_file.exists())

    def respond(request: Recorded) -> tuple[int, bytes]:
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            return 401, b""
        if request.method == "GET" and "/albums/" in request.path:
            if not published_state:
                return 404, b""
            return 200, json.dumps({"state": published_state[-1]}).encode()
        if request.method == "HEAD":
            if transient_failure[0]:
                transient_failure[0] = False
                return 503, b""
            return (200 if request.path in assets else 404), b""
        if "/assets/" in request.path:
            assets.add(request.path)
        if "/albums/" in request.path:
            published_state.append(request.json()["state"])
        return 200, json.dumps({"previewUrl": "/preview/test"}).encode()

    server.respond = respond
    source = tmp_path / "photo.jpg"
    make_jpeg(source)
    profile = tmp_path / "profile.icc"
    profile.write_bytes(SRGB_PROFILE)
    tool(
        "exiftool", "-overwrite_original", f"-ICC_Profile<={profile}",
        "-IPTC:Keywords=synthetic-private",
        "-XMP-lr:HierarchicalSubject=synthetic|private",
        "-XMP-dc:Creator=Photographer", "-IFD0:Orientation#=6",
        "-DateTimeOriginal=2024:01:01 15:04:19", "-OffsetTimeOriginal=-04:00",
        "-SubSecTimeOriginal=123", "-GPSLatitude=10", "-GPSLatitudeRef=N",
        str(source),
    )  # fmt: skip
    profile.unlink()
    # Lightroom exports carry a fixed-size Adobe APP14 marker (DCT version,
    # flags, YCbCr transform); exiftool cannot write it, so splice the bytes.
    adobe = bytes.fromhex("ffee000e41646f626500640000000001")
    data = source.read_bytes()
    source.write_bytes(data[:2] + adobe + data[2:])
    original = source.read_bytes()
    # No [[files]]: the folder is listed, skipping the manifest and state files.
    (tmp_path / "match.toml").write_text(BASIC_MANIFEST)
    args = ["import", str(tmp_path), "--endpoint", server.url]

    assert run(*args, "--publish") == 0
    out = capsys.readouterr().out
    assert "previewUrl: /preview/test" in out
    assert "Preparing 1 of 1: photo.jpg\n" in out
    assert re.search(
        r"^Uploading 1 of 1: photo\.jpg \.\.\. \d+ kB uploaded$", out, re.M
    )
    assert "Uploaded 1 of 1 assets" in out
    assert state_before_request[0] is True
    assert len(server.find("HEAD", "/assets/")) == 2
    assert source.read_bytes() == original
    [asset] = server.find("PUT", "/assets/")
    [album] = server.find("PUT", "/albums/")
    assert asset.headers["Content-Type"] == "image/jpeg"
    uploaded = tmp_path.parent / f"{tmp_path.name}-uploaded.jpg"
    uploaded.write_bytes(asset.body)
    metadata = exiftool_json(uploaded, "-n")
    assert "synthetic-private" not in metadata
    assert "GPSLatitude" not in metadata
    assert "Photographer" in metadata
    assert '"IFD0:Orientation": 6' in metadata
    assert '"ExifIFD:DateTimeOriginal": "2024:01:01 15:04:19"' in metadata
    assert '"ExifIFD:OffsetTimeOriginal": "-04:00"' in metadata
    assert '"ExifIFD:SubSecTimeOriginal"' in metadata
    assert tool("exiftool", "-b", "-ICC_Profile", str(uploaded)) == SRGB_PROFILE
    payload = album.json()
    assert payload["state"] == "published"
    assert payload["date"] == "2024-01-01"
    item = payload["media"][0]
    assert "synthetic-private" in item["privateMetadata"]["keywords"]["IPTC:Keywords"]
    assert (item["width"], item["height"], item["credit"]) == (24, 32, "Photographer")
    assert item["captureTime"] == "2024-01-01T15:04:19-04:00"
    assert "replace" not in item
    assert pixels(uploaded) == pixels(source)
    media_id = item["id"]

    # An unchanged repeat import uploads nothing and keeps identity and state.
    server.requests.clear()
    assert run(*args) == 0
    out = capsys.readouterr().out
    assert "Uploading 1 of 1: photo.jpg ... already on the server\n" in out
    assert "Uploaded 0 of 1 assets (0 kB); 1 already on the server." in out
    assert server.find("PUT", "/assets/") == []
    [repeat] = server.find("PUT", "/albums/")
    assert repeat.json()["media"][0]["id"] == media_id
    assert repeat.json()["state"] == "published"

    # A changed source needs --replace, and nothing is sent without it.
    tool("exiftool", "-overwrite_original", "-XMP-dc:Creator=Changed", str(source))
    server.requests.clear()
    capsys.readouterr()
    assert run(*args) == 1
    assert "--replace" in capsys.readouterr().err
    assert server.requests == []
    assert run(*args, "--replace") == 0
    [replacement] = server.find("PUT", "/albums/")
    item = replacement.json()["media"][0]
    assert (item["id"], item["replace"], item["credit"]) == (media_id, True, "Changed")

    # Remote plain HTTP is refused before any request.
    server.requests.clear()
    capsys.readouterr()
    assert run(*args[:-1], "http://example.org") == 1
    assert "loopback" in capsys.readouterr().err
    assert server.requests == []

    # An unreviewed ICC profile stops the import before any upload.
    modified = bytearray(SRGB_PROFILE)
    modified[252:256] = b"NAME"
    profile.write_bytes(modified)
    tool("exiftool", "-overwrite_original", f"-ICC_Profile<={profile}", str(source))
    profile.unlink()
    assert run(*args, "--replace") == 1
    assert "privacy/color review" in capsys.readouterr().err
    assert server.requests == []

    # A corrupt state file fails closed, and the lock is released each time.
    state_file.write_text('{"version":1,"albums":[]}')
    for _ in range(2):
        assert run(*args, "--replace") == 1
        assert "valid .topbins-state.json" in capsys.readouterr().err
    assert server.requests == []


def test_imports_a_video_with_its_poster_and_playback_headers(
    tmp_path: Path,
    server: StubServer,
    token: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tool(
        "ffmpeg", "-v", "error",
        "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
        "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
        "-metadata", "creation_time=2026-10-10T12:00:00Z",
        str(tmp_path / "clip.mp4"),
    )  # fmt: skip
    manifest = tmp_path / "elsewhere.toml"
    manifest.write_text(
        BASIC_MANIFEST
        + '\n[defaults]\ncredit = "Default credit"\n'
        + '\n[[files]]\nfile = "clip.mp4"\nposter_time = 0.5\n'
    )
    status = main(
        ["import", str(tmp_path), "--manifest", str(manifest), "--endpoint", server.url]
    )
    assert status == 0
    out = capsys.readouterr().out
    assert re.search(
        r"^Uploading 1 of 1: clip\.mp4 \(poster\) \.\.\. \d+ kB uploaded$", out, re.M
    )
    assert re.search(r"^Uploading 1 of 1: clip\.mp4 \.\.\. \d+ kB uploaded$", out, re.M)
    poster, clip = server.find("PUT", "/assets/")
    assert poster.headers["Content-Type"] == "image/jpeg"
    assert clip.path.endswith("?type=video%2Fmp4")
    assert clip.headers["Content-Type"] == "video/mp4"
    assert clip.headers["X-Video-Width"] == "320"
    assert clip.headers["X-Video-Height"] == "180"
    item = server.find("PUT", "/albums/")[0].json()["media"][0]
    assert item["kind"] == "video"
    assert item["credit"] == "Default credit"
    assert item["captureTime"] == "2026-10-10T12:00:00.000Z"
    assert item["posterSha256"] in poster.path
    assert item["sha256"] in clip.path
    assert clip.headers["X-Video-Duration"] == str(item["duration"]).removesuffix(".0")

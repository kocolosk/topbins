"""Import an export folder: sanitize media, stage assets, and update the album.

Source exports are never modified. Each file is copied to a private temporary
directory, sanitized there with ExifTool (photos) or remuxed with FFmpeg
(videos), verified, and uploaded by content hash. A per-folder state file keeps
stable media identities so repeat imports are no-ops and interrupted imports
resume without duplicates.
"""

import errno
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import uuid
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from topbins.client import Credentials, endpoint_credentials, request
from topbins.color_profiles import validate_color_profile
from topbins.errors import PublishError
from topbins.manifest import Manifest, Rights, load_manifest, validate_rights_url
from topbins.provenance import (
    CAMERA_TAGS,
    DIGITAL_SOURCE_TYPE,
    classify,
    has_jumbf_segment,
)
from topbins.tools import run
from topbins.video import VIDEO_LIMIT, format_number, number, prepare_video

type Metadata = dict[str, Any]

STATE_NAME = ".topbins-state.json"
LOCK_NAME = f"{STATE_NAME}.lock"
DEFAULT_MANIFEST = "match.toml"
PHOTO_LIMIT = 20_000_000
_STATE_TEMP = re.compile(r"\.topbins-state\.json\.[0-9a-f-]{36}\.tmp")
_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_STATE_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MEDIA = re.compile(r".*\.(jpe?g|mp4)", re.IGNORECASE)
_MP4 = re.compile(r".*\.mp4", re.IGNORECASE)
_KEYWORDS = frozenset({"IPTC:Keywords", "XMP-dc:Subject", "XMP-lr:HierarchicalSubject"})
_RIGHTS_TAGS = {
    "credit": ("XMP-dc:Creator", "IPTC:By-line", "IFD0:Artist"),
    "copyright": ("XMP-dc:Rights", "IPTC:CopyrightNotice", "IFD0:Copyright"),
    "usage_terms": ("XMP-xmpRights:UsageTerms",),
    "rights_url": ("XMP-xmpRights:WebStatement",),
}
# The publisher API names these in camelCase.
_RIGHTS_API_KEYS = {
    "credit": "credit",
    "copyright": "copyright",
    "usage_terms": "usageTerms",
    "rights_url": "rightsUrl",
}
_RIGHTS_ORIGINAL = frozenset(t for tags in _RIGHTS_TAGS.values() for t in tags)
_SANITIZED_ALLOWED = re.compile(
    r"^(SourceFile|ExifTool:|System:|File:|JPEG:|JFIF:|Composite:|ICC_Profile:"
    r"|ICC-header:|ICC-view:|ICC-meas:"
    r"|Adobe:(DCTEncodeVersion|APP14Flags0|APP14Flags1|ColorTransform)$"
    r"|IFD0:Orientation$|IFD0:YCbCrPositioning$"
    r"|ExifIFD:(ColorSpace|ExifVersion|ComponentsConfiguration|DateTimeOriginal"
    r"|OffsetTimeOriginal|SubSecTimeOriginal)$"
    r"|XMP-x:XMPToolkit$|XMP-iptcExt:DigitalSourceType$|XMP-dc:Creator$"
    r"|XMP-dc:Rights$|XMP-xmpRights:UsageTerms$|XMP-xmpRights:WebStatement$)"
)
_CAPTURE = re.compile(r"\d{4}:\d\d:\d\d \d\d:\d\d:\d\d")
_OFFSET = re.compile(r"[+-]\d\d:\d\d")


def _warn(message: str) -> None:
    print(message, file=sys.stderr)


def _exiftool(args: list[str]) -> bytes:
    return run(
        "exiftool",
        args,
        timeout=30,
        error="ExifTool failed; run `topbins doctor`",
    )


def _probe(path: Path) -> Metadata:
    result = json.loads(_exiftool(["-j", "-G1", "-a", "-n", "-struct", str(path)]))
    if not result:
        raise PublishError("ExifTool returned no metadata")
    metadata: Metadata = result[0]
    if any(re.fullmatch(r"(ExifTool:)?(Warning|Error)", key) for key in metadata):
        raise PublishError("ExifTool reported invalid or unsupported metadata")
    return metadata


def _c2pa_source_types(path: Path) -> list[Any]:
    """DigitalSourceType declarations inside a C2PA manifest.

    Needs the deep JUMBF parse that the default probe does not request.
    """
    args = ["-j", "-G1", "-a", "-api", "RequestAll=3", "-CBOR:all", str(path)]
    result = json.loads(_exiftool(args))
    first = result[0] if result else {}
    return [v for k, v in first.items() if k.endswith("DigitalSourceType")]


def _color_profile(path: Path) -> bytes:
    return run(
        "exiftool",
        ["-b", "-ICC_Profile", str(path)],
        timeout=30,
        error="Cannot inspect color profile; run `topbins doctor`",
    )


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _limit(name: str) -> int:
    return VIDEO_LIMIT if _MP4.fullmatch(name) else PHOTO_LIMIT


def _read_source(path: Path) -> bytes:
    """Read a regular file without following a symlink, within the size limit."""
    limit = _limit(path.name)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as error:
        raise PublishError(
            f"{path.name}: cannot open source ({error.strerror})"
        ) from None
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size >= limit:
            raise PublishError(
                f"Source must be a regular file under {limit // 1_000_000} MB"
            )
        return file.read()


def _write_private(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as file:
        file.write(data)


def _value(metadata: Metadata, key: str) -> str | None:
    raw = metadata.get(key)
    first = raw[0] if isinstance(raw, list) and raw else raw
    return first.strip() if isinstance(first, str) and first.strip() else None


def _rights(metadata: Metadata, defaults: Rights, name: str) -> dict[str, str | None]:
    """Embedded rights win over manifest defaults: XMP, then IPTC, then EXIF."""
    result: dict[str, str | None] = {}
    for key, tags in _RIGHTS_TAGS.items():
        found = [v for tag in tags if (v := _value(metadata, tag))]
        if len(set(found)) > 1:
            _warn(f"{name}: conflicting {key}; using XMP, then IPTC, then EXIF")
        selected = found[0] if found else getattr(defaults, key)
        if selected and key == "rights_url":
            validate_rights_url(selected)
        result[_RIGHTS_API_KEYS[key]] = selected
    return result


def _has_credentials(data: bytes, metadata: Metadata) -> bool:
    return (
        b"c2pa" in data
        or b"jumb" in data
        or any(re.search("c2pa|jumbf", key, re.IGNORECASE) for key in metadata)
    )


def _keywords(metadata: Metadata) -> Metadata:
    return {k: v for k, v in metadata.items() if k in _KEYWORDS}


def _integer(value: object) -> int | None:
    result = number(value)
    return int(result) if result.is_integer() else None


@dataclass
class _Asset:
    sha256: str
    path: Path
    name: str  # source filename, for progress output only
    part: str | None = None  # "poster" for a video's poster frame
    type: str | None = None
    headers: dict[str, str] = field(default_factory=dict)


# --- State file -------------------------------------------------------------


def _load_state(path: Path) -> dict[str, Any]:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "albums": {}}
    except OSError, ValueError:
        raise PublishError(f"Cannot read valid {STATE_NAME}") from None
    if not _valid_state(state):
        raise PublishError(f"Cannot read valid {STATE_NAME}")
    return state


def _valid_state(state: object) -> bool:
    if not isinstance(state, dict):
        return False
    version = state.get("version")
    albums = state.get("albums")
    if type(version) is not int or version != 1 or not isinstance(albums, dict):
        return False
    seen: set[str] = set()
    for album_id, files in albums.items():
        if not _SLUG.fullmatch(album_id) or not isinstance(files, dict):
            return False
        for entry in files.values():
            if not isinstance(entry, dict):
                return False
            media_id, digest = entry.get("id"), entry.get("hash")
            if (
                not isinstance(media_id, str)
                or not _STATE_ID.fullmatch(media_id)
                or not isinstance(digest, str)
                or not _SHA256.fullmatch(digest)
                or media_id in seen
            ):
                return False
            seen.add(media_id)
    return True


def _save_state(path: Path, state: dict[str, Any]) -> None:
    temporary = path.with_name(f"{path.name}.{uuid.uuid4()}.tmp")
    try:
        text = json.dumps(state, indent=2, ensure_ascii=False) + "\n"
        _write_private(temporary, text.encode("utf-8"))
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


# --- Entry point ------------------------------------------------------------


@contextmanager
def _import_lock(folder: Path) -> Generator[None]:
    lock = folder / LOCK_NAME
    try:
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise PublishError(
            f"An import lock already exists. Remove {LOCK_NAME} only after "
            "confirming no import is active."
        ) from None
    except OSError as error:
        code = errno.errorcode.get(error.errno or 0, "filesystem error")
        raise PublishError(
            f"Cannot create import lock ({code}). Check export-folder permissions."
        ) from None
    try:
        yield
    finally:
        os.close(fd)
        lock.unlink(missing_ok=True)


def import_folder(
    folder: Path,
    manifest_path: Path | None,
    endpoint: str,
    *,
    publish: bool = False,
    replace: bool = False,
    environment: Mapping[str, str] = os.environ,
) -> None:
    # abspath, not resolve(): normalize without following symlinks, so the
    # folder itself is checked with lstat below.
    folder = Path(os.path.abspath(folder))  # noqa: PTH100
    try:
        info = folder.lstat()
    except FileNotFoundError:
        raise PublishError(
            f"Import folder does not exist: {folder}. Create an export folder and "
            "a match manifest first; see docs/publishing-cli.md or run npm run demo."
        ) from None
    if not stat.S_ISDIR(info.st_mode):
        raise PublishError(f"Import path is not a directory: {folder}")
    manifest_path = Path(
        os.path.abspath(manifest_path or folder / DEFAULT_MANIFEST)  # noqa: PTH100
    )
    with _import_lock(folder):
        _perform_import(folder, manifest_path, endpoint, publish, replace, environment)


def _select(folder: Path, manifest: Manifest, manifest_path: Path) -> list[str]:
    if manifest.files is not None:
        names = [entry.file for entry in manifest.files]
    else:
        names = [
            name
            for name in (child.name for child in folder.iterdir())
            if name not in (STATE_NAME, LOCK_NAME)
            and not _STATE_TEMP.fullmatch(name)
            and folder / name != manifest_path
        ]
    names.sort()
    if not names:
        raise PublishError("No media selected")
    for name in names:
        if not _MEDIA.fullmatch(name):
            raise PublishError(
                f"{name}: unsupported file; select JPEG photos or MP4 videos"
            )
        try:
            info = (folder / name).lstat()
        except FileNotFoundError:
            raise PublishError(f"{name}: selected file not found") from None
        if not stat.S_ISREG(info.st_mode):
            raise PublishError(f"{name}: expected a regular file, not a symlink")
        limit = _limit(name)
        if info.st_size >= limit:
            raise PublishError(
                f"{name}: source must be under {limit // 1_000_000} MB; export a "
                "smaller web version"
            )
    if manifest.cover and manifest.cover not in names:
        raise PublishError("Cover is not among the selected files")
    return names


def _perform_import(
    folder: Path,
    manifest_path: Path,
    endpoint: str,
    publish: bool,
    replace: bool,
    environment: Mapping[str, str],
) -> None:
    origin, credentials = endpoint_credentials(endpoint, environment)
    manifest = load_manifest(manifest_path)
    names = _select(folder, manifest, manifest_path)
    state_path = folder / STATE_NAME
    state = _load_state(state_path)
    entries: dict[str, dict[str, str]] = state["albums"].setdefault(manifest.id, {})
    ids = {e["id"] for files in state["albums"].values() for e in files.values()}
    source_hashes: dict[str, str] = {}
    for name in names:
        source_hash = _sha256(_read_source(folder / name))
        source_hashes[name] = source_hash
        selection = manifest.entry(name)
        specified = selection.id if selection else None
        existing = entries.get(name)
        if existing and specified and existing["id"] != specified:
            raise PublishError(f"{name}: manifest ID conflicts with saved identity")
        if existing and existing["hash"] != source_hash and not replace:
            raise PublishError(f"{name}: source changed; use --replace explicitly")
        if not existing:
            media_id = specified or str(uuid.uuid4())
            if media_id in ids:
                raise PublishError(f"{name}: ID already belongs to another file")
            ids.add(media_id)
            entries[name] = {"id": media_id, "hash": source_hash}
    # Record identities before any upload so an interrupted import resumes
    # with the same media IDs.
    _save_state(state_path, state)
    temporary = Path(tempfile.mkdtemp(prefix="topbins-"))
    try:
        media: list[dict[str, Any]] = []
        assets: list[_Asset] = []
        for index, name in enumerate(names):
            print(f"Preparing {index + 1} of {len(names)}: {name}", flush=True)
            data = _read_source(folder / name)
            if _sha256(data) != source_hashes[name]:
                raise PublishError(f"{name}: source changed during import")
            item: dict[str, Any] = {"id": entries[name]["id"]}
            if _MP4.fullmatch(name):
                item |= _prepare_video(
                    folder, temporary, index, name, data, manifest, assets
                )
            else:
                item |= _prepare_photo(temporary, index, name, data, manifest, assets)
            if replace:
                item["replace"] = True
            media.append(item)
        body = _publish(
            origin, credentials, manifest, entries, media, assets, publish=publish
        )
        # The album now references these sources: record them as published.
        for name in names:
            entries[name]["hash"] = source_hashes[name]
        _save_state(state_path, state)
        _report(body, credentials)
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


def _prepare_video(
    folder: Path,
    temporary: Path,
    index: int,
    name: str,
    data: bytes,
    manifest: Manifest,
    assets: list[_Asset],
) -> dict[str, Any]:
    source = temporary / f"{index}-input.mp4"
    _write_private(source, data)
    metadata = _probe(source)
    if _has_credentials(data, metadata):
        raise PublishError(
            f"{name}: Content Credentials/JUMBF detected; evaluate provenance "
            "before importing"
        )
    output = temporary / f"{index}.mp4"
    poster = temporary / f"{index}-poster.jpg"
    selection = manifest.entry(name)
    poster_path = None
    if selection and selection.poster:
        original = folder / selection.poster
        try:
            info = original.lstat()
        except FileNotFoundError:
            raise PublishError(f"Poster not found: {selection.poster}") from None
        if not stat.S_ISREG(info.st_mode):
            raise PublishError("Poster must be a regular JPEG, not a symlink.")
        poster_path = temporary / f"{index}-supplied-poster.jpg"
        poster_bytes = _read_source(original)
        _write_private(poster_path, poster_bytes)
        validate_color_profile(_color_profile(poster_path))
        if b"c2pa" in poster_bytes or b"jumb" in poster_bytes:
            raise PublishError(
                "Poster contains Content Credentials/JUMBF; evaluate provenance "
                "before importing."
            )
    prepared = prepare_video(
        source,
        output,
        poster,
        poster_time=selection.poster_time if selection else None,
        poster_path=poster_path,
    )
    poster_sha256 = _sha256(prepared.poster_bytes)
    sha256 = _sha256(output.read_bytes())
    assets.append(_Asset(poster_sha256, poster, name, "poster"))
    assets.append(
        _Asset(
            sha256,
            output,
            name,
            type="video/mp4",
            headers={
                "X-Video-Width": str(prepared.width),
                "X-Video-Height": str(prepared.height),
                "X-Video-Duration": format_number(prepared.duration),
            },
        )
    )
    return {
        "sha256": sha256,
        "width": prepared.width,
        "height": prepared.height,
        "kind": "video",
        "duration": prepared.duration,
        "posterSha256": poster_sha256,
        "captureTime": prepared.capture_time,
        **_rights(metadata, manifest.defaults, name),
        "privateMetadata": {
            "originalFilename": name,
            "keywords": _keywords(metadata),
        },
    }


def _capture_time(capture: str | None, offset: str | None) -> str | None:
    if not (
        capture and offset and _CAPTURE.fullmatch(capture) and _OFFSET.fullmatch(offset)
    ):
        return None
    iso = f"{capture[:10].replace(':', '-')}T{capture[11:]}{offset}"
    try:
        datetime.fromisoformat(iso)
    except ValueError:
        return None
    return iso


def _prepare_photo(
    temporary: Path,
    index: int,
    name: str,
    data: bytes,
    manifest: Manifest,
    assets: list[_Asset],
) -> dict[str, Any]:
    source = temporary / f"{index}-input.jpg"
    _write_private(source, data)
    metadata = _probe(source)
    if metadata.get("File:FileType") != "JPEG":
        raise PublishError(f"{name}: not a JPEG")
    original_profile = _color_profile(source)
    validate_color_profile(original_profile)
    # C2PA manifests (JPEG APP11 JUMBF) cannot survive sanitization, so they
    # are stripped with the rest of the metadata; keep only the declared AI
    # disclosure (see provenance.py).
    has_credentials = _has_credentials(data, metadata)
    ai_disclosure = classify(
        metadata.get("XMP-iptcExt:DigitalSourceType"),
        _c2pa_source_types(source) if has_credentials else [],
    )
    if has_credentials:
        recorded = f"; recording {ai_disclosure} disclosure" if ai_disclosure else ""
        _warn(
            f"{name}: Content Credentials removed (they cannot survive "
            f"sanitization){recorded}"
        )
    width = _integer(metadata.get("File:ImageWidth"))
    height = _integer(metadata.get("File:ImageHeight"))
    if (
        width is None
        or height is None
        or not 0 < width <= 12000
        or not 0 < height <= 12000
        or width * height > 100_000_000
    ):
        raise PublishError(f"{name}: unsupported image dimensions")
    orientation = _integer(metadata.get("IFD0:Orientation", 1))
    if orientation is None or not 1 <= orientation <= 8:
        raise PublishError(f"{name}: invalid orientation")
    approved = _rights(metadata, manifest.defaults, name)
    capture = _value(metadata, "ExifIFD:DateTimeOriginal")
    offset = _value(metadata, "ExifIFD:OffsetTimeOriginal")
    capture_time = _capture_time(capture, offset)
    if not capture_time:
        _warn(
            f"{name}: capture time or timezone missing/invalid; no timezone will "
            "be inferred"
        )
    private_metadata = {
        "originalFilename": name,
        "keywords": _keywords(metadata),
        # Shown (whitelisted and formatted) by src/camera.ts in the viewer.
        "camera": {
            tag.split(":")[1]: metadata[tag] for tag in CAMERA_TAGS if tag in metadata
        },
        "captureTimeOriginal": capture,
        "captureOffsetOriginal": offset,
        "rightsOriginal": {k: v for k, v in metadata.items() if k in _RIGHTS_ORIGINAL},
    }
    output = temporary / f"{index}.jpg"
    _write_private(output, data)
    args = [
        "-overwrite_original",
        "-all=",
        "-tagsFromFile",
        str(source),
        "-ICC_Profile",
        "-ColorSpace",
        "-Orientation",
        "-ExifIFD:DateTimeOriginal",
        "-ExifIFD:OffsetTimeOriginal",
        "-ExifIFD:SubSecTimeOriginal",
        *(f"-{tag}" for tag in CAMERA_TAGS),
    ]
    for key, tag in (
        ("credit", "XMP-dc:Creator"),
        ("copyright", "XMP-dc:Rights"),
        ("usageTerms", "XMP-xmpRights:UsageTerms"),
        ("rightsUrl", "XMP-xmpRights:WebStatement"),
    ):
        if approved[key]:
            args.append(f"-{tag}={approved[key]}")
    if ai_disclosure:
        args.append(
            f"-XMP-iptcExt:DigitalSourceType={DIGITAL_SOURCE_TYPE[ai_disclosure]}"
        )
    _exiftool([*args, str(output)])
    sanitized = output.read_bytes()
    if has_jumbf_segment(sanitized):
        raise PublishError(f"{name}: Content Credentials were not removed")
    if len(sanitized) >= PHOTO_LIMIT:
        raise PublishError(f"{name}: sanitized file must be under 20 MB")
    _verify_sanitized(name, metadata, _probe(output), orientation)
    if _color_profile(output) != original_profile:
        raise PublishError(f"{name}: ICC profile bytes were not preserved")
    sha256 = _sha256(sanitized)
    assets.append(_Asset(sha256, output, name))
    rotated = orientation >= 5
    return {
        "sha256": sha256,
        "width": height if rotated else width,
        "height": width if rotated else height,
        "captureTime": capture_time,
        **approved,
        "aiDisclosure": ai_disclosure,
        "privateMetadata": private_metadata,
    }


def _verify_sanitized(
    name: str, metadata: Metadata, verified: Metadata, orientation: int
) -> None:
    unexpected = [
        key
        for key in verified
        if not _SANITIZED_ALLOWED.match(key) and key not in CAMERA_TAGS
    ]
    if unexpected:
        raise PublishError(
            f"{name}: sanitization verification failed: {', '.join(unexpected)}"
        )
    if _integer(verified.get("IFD0:Orientation", 1)) != orientation:
        raise PublishError(f"{name}: orientation was not preserved")
    if "ExifIFD:ColorSpace" in metadata and metadata[
        "ExifIFD:ColorSpace"
    ] != verified.get("ExifIFD:ColorSpace"):
        raise PublishError(f"{name}: color space was not preserved")
    if any(k.startswith("ICC_Profile:") for k in metadata) and not any(
        k.startswith("ICC_Profile:") for k in verified
    ):
        raise PublishError(f"{name}: ICC profile was not preserved")
    for tag in ("DateTimeOriginal", "OffsetTimeOriginal", "SubSecTimeOriginal"):
        if metadata.get(f"ExifIFD:{tag}") != verified.get(f"ExifIFD:{tag}"):
            raise PublishError(f"{name}: capture metadata was not preserved")


def _publish(
    origin: str,
    credentials: Credentials,
    manifest: Manifest,
    entries: dict[str, dict[str, str]],
    media: list[dict[str, Any]],
    assets: list[_Asset],
    *,
    publish: bool,
) -> bytes:
    """Stage assets, then update the album. Returns the album response body."""
    # Names were sorted lexicographically before import. Capture times are
    # display metadata, not a reliable burst-ordering key.
    # Importing more photos must not implicitly unpublish an existing album.
    album_url = f"{origin}/api/publisher/albums/{quote(manifest.id)}"
    existing = request(album_url, credentials, "GET")
    publication_state = "published" if publish else "draft"
    if existing.ok:
        try:
            saved = json.loads(existing.body).get("state")
        except ValueError, AttributeError:
            saved = None
        if saved not in ("draft", "published"):
            raise PublishError("Invalid publisher album response")
        if not publish:
            publication_state = saved
    elif existing.status != 404:
        raise PublishError(f"Album check failed (HTTP {existing.status})")
    names = list(dict.fromkeys(asset.name for asset in assets))
    uploaded = skipped = uploaded_bytes = 0
    for asset in assets:
        label = asset.name + (f" ({asset.part})" if asset.part else "")
        position = f"{names.index(asset.name) + 1} of {len(names)}"
        # Finish the line once the request completes, so a slow upload shows
        # which file it is working on.
        print(f"Uploading {position}: {label} ... ", end="", flush=True)
        try:
            size = _stage(origin, credentials, asset)
        except BaseException:
            print(flush=True)
            raise
        if size is None:
            skipped += 1
            print("already on the server", flush=True)
        else:
            uploaded += 1
            uploaded_bytes += size
            print(f"{_size(size)} uploaded", flush=True)
    print(
        f"Uploaded {uploaded} of {len(assets)} assets ({_size(uploaded_bytes)}); "
        f"{skipped} already on the server. Updating album {manifest.id}.",
        flush=True,
    )
    album: dict[str, Any] = {
        "team": {"id": manifest.team.id, "title": manifest.team.title},
        "season": {"id": manifest.season.id, "title": manifest.season.title},
        "title": manifest.title,
        "date": manifest.date,
        "visibility": manifest.visibility,
        "state": publication_state,
        "media": media,
    }
    if manifest.cover:
        album["coverMediaId"] = entries[manifest.cover]["id"]
    response = request(
        album_url,
        credentials,
        "PUT",
        json.dumps(album, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
        "application/json",
    )
    if not response.ok:
        raise PublishError(f"Album update failed (HTTP {response.status})")
    return response.body


def _stage(origin: str, credentials: Credentials, asset: _Asset) -> int | None:
    """Upload an asset unless the server has it. Returns bytes sent, or None."""
    url = f"{origin}/api/publisher/assets/{asset.sha256}"
    if asset.type:
        url += "?" + urlencode({"type": asset.type})
    head = request(url, credentials, "HEAD")
    if head.ok:
        return None
    if head.status != 404:
        raise PublishError(f"Asset check failed (HTTP {head.status})")
    data = asset.path.read_bytes()
    upload = request(
        url, credentials, "PUT", data, asset.type or "image/jpeg", asset.headers
    )
    if not upload.ok:
        raise PublishError(f"Asset upload failed (HTTP {upload.status})")
    return len(data)


def _size(count: int) -> str:
    """Decimal units, matching the documented upload limits."""
    if count < 1_000_000:
        return f"{count / 1000:.0f} kB"
    return f"{count / 1_000_000:.1f} MB"


def _report(body: bytes, credentials: Credentials) -> None:
    try:
        result = json.loads(body)
    except ValueError:
        raise PublishError("Invalid publisher album response") from None
    if not isinstance(result, dict):
        raise PublishError("Invalid publisher album response")
    for key in ("albumUrl", "previewUrl"):
        value = result.get(key)
        if isinstance(value, str) and not any(
            secret in value for secret in credentials.secrets
        ):
            print(f"{key}: {value}")

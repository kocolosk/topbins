"""Parse and validate a match manifest (TOML).

Every field is checked strictly and unknown keys are rejected, so a typo such
as `visiblity` fails instead of silently falling back to a default.
"""

import datetime
import math
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal
from urllib.parse import urlsplit

from topbins.errors import PublishError

type Visibility = Literal["public", "unlisted"]

_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_UUID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
)
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_MEDIA = re.compile(r".*\.(jpe?g|mp4)", re.IGNORECASE)
_JPEG = re.compile(r".*\.jpe?g", re.IGNORECASE)
_MP4 = re.compile(r".*\.mp4", re.IGNORECASE)


@dataclass(frozen=True)
class Named:
    id: str
    title: str


@dataclass(frozen=True)
class Rights:
    credit: str | None = None
    copyright: str | None = None
    usage_terms: str | None = None
    rights_url: str | None = None


@dataclass(frozen=True)
class FileEntry:
    file: str
    id: str | None = None
    poster: str | None = None
    poster_time: float | None = None


@dataclass(frozen=True)
class Manifest:
    id: str
    team: Named
    season: Named
    title: str
    date: str
    visibility: Visibility
    defaults: Rights
    cover: str | None = None
    files: tuple[FileEntry, ...] | None = None

    def entry(self, name: str) -> FileEntry | None:
        return next((e for e in self.files or () if e.file == name), None)


def _table(value: object, name: str, keys: tuple[str, ...]) -> dict[str, object]:
    if not isinstance(value, dict):
        raise PublishError(f"{name} must be a table")
    for key in value:
        if key not in keys:
            raise PublishError(f"Unknown {name} field: {key}")
    return value


def _text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise PublishError(f"{name} must be a nonempty trimmed string")
    return value


def _identifier(value: object, name: str) -> str:
    result = _text(value, name)
    if not _SLUG.fullmatch(result):
        raise PublishError(f"{name} must be a lowercase slug")
    return result


def _filename(value: object, name: str) -> str:
    result = _text(value, name)
    if (
        PurePosixPath(result).is_absolute()
        or PureWindowsPath(result).is_absolute()
        or result in (".", "..")
        or any(c in result for c in "/\\\0")
    ):
        raise PublishError(f"{name} must be a filename directly inside the folder")
    if not _MEDIA.fullmatch(result):
        raise PublishError(f"{name}: only JPEG photos and MP4 videos are supported")
    return result


def _date(value: object) -> str:
    # A bare TOML date (date = 2024-04-01) arrives as datetime.date; a quoted
    # one as a string. A datetime (a date with a time) is a mistake: reject it.
    if isinstance(value, datetime.datetime):
        raise PublishError("date must be a date without a time, like 2024-04-01")
    if isinstance(value, datetime.date):
        return value.isoformat()
    text = _text(value, "date")
    try:
        if not _ISO_DATE.fullmatch(text):
            raise ValueError(text)
        datetime.date.fromisoformat(text)
    except ValueError:
        raise PublishError("date must be a valid YYYY-MM-DD date") from None
    return text


def validate_rights_url(value: str) -> str:
    message = "rights_url must be an absolute HTTP(S) URL without credentials"
    try:
        url = urlsplit(value)
        _ = url.port
    except ValueError:
        raise PublishError(message) from None
    if url.scheme not in ("http", "https") or not url.hostname:
        raise PublishError(message)
    if url.username is not None or url.password is not None:
        raise PublishError(message)
    return value


def _poster_time(value: object) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or not math.isfinite(value)
        or value < 0
    ):
        raise PublishError("poster_time must be a nonnegative number of seconds.")
    return value


def _file_entry(value: object, files: set[str], ids: set[str]) -> FileEntry:
    item = _table(value, "files entry", ("file", "id", "poster", "poster_time"))
    file = _filename(item.get("file"), "file")
    if file in files:
        raise PublishError(f"Duplicate file: {file}")
    files.add(file)
    media_id = None
    if "id" in item:
        media_id = _text(item["id"], "file id").lower()
        if not _UUID.fullmatch(media_id):
            raise PublishError("file id must be a UUID")
        if media_id in ids:
            raise PublishError(f"Duplicate file id: {media_id}")
        ids.add(media_id)
    poster = poster_time = None
    if "poster" in item or "poster_time" in item:
        if not _MP4.fullmatch(file):
            raise PublishError("Poster options require an MP4 file.")
        if "poster" in item and "poster_time" in item:
            raise PublishError("Choose poster or poster_time, not both.")
        if "poster" in item:
            poster = _filename(item["poster"], "poster")
            if not _JPEG.fullmatch(poster):
                raise PublishError("Poster must be a JPEG.")
        else:
            poster_time = _poster_time(item["poster_time"])
    return FileEntry(file, media_id, poster, poster_time)


def parse_manifest(value: object) -> Manifest:
    data = _table(
        value,
        "manifest",
        (
            "id",
            "team",
            "season",
            "title",
            "date",
            "visibility",
            "defaults",
            "cover",
            "files",
        ),
    )
    team = _table(data.get("team"), "team", ("id", "title"))
    season = _table(data.get("season"), "season", ("id", "title"))
    visibility = data.get("visibility")
    if visibility not in ("public", "unlisted"):
        raise PublishError("visibility must be public or unlisted")
    defaults = Rights()
    if "defaults" in data:
        keys = ("credit", "copyright", "usage_terms", "rights_url")
        table = _table(data["defaults"], "defaults", keys)
        values = {k: _text(table[k], f"defaults.{k}") for k in keys if k in table}
        if "rights_url" in values:
            validate_rights_url(values["rights_url"])
        defaults = Rights(**values)
    cover = _filename(data["cover"], "cover") if "cover" in data else None
    files = None
    if "files" in data:
        entries = data["files"]
        if not isinstance(entries, list) or not entries:
            raise PublishError("files must be a nonempty array of [[files]] tables")
        names: set[str] = set()
        ids: set[str] = set()
        files = tuple(_file_entry(entry, names, ids) for entry in entries)
        if cover and cover not in names:
            raise PublishError("cover must be selected in files")
    return Manifest(
        id=_identifier(data.get("id"), "id"),
        team=Named(
            _identifier(team.get("id"), "team.id"),
            _text(team.get("title"), "team.title"),
        ),
        season=Named(
            _identifier(season.get("id"), "season.id"),
            _text(season.get("title"), "season.title"),
        ),
        title=_text(data.get("title"), "title"),
        date=_date(data.get("date")),
        visibility="public" if visibility == "public" else "unlisted",
        defaults=defaults,
        cover=cover,
        files=files,
    )


def load_manifest(path: Path) -> Manifest:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise PublishError(
            f"Manifest not found: {path}. Write a match.toml; see "
            "docs/publishing-cli.md."
        ) from None
    except (OSError, UnicodeDecodeError) as error:
        raise PublishError(f"Cannot read manifest {path}: {error}") from None
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise PublishError(f"{path}: invalid TOML: {error}") from None
    return parse_manifest(data)

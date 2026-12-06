import tomllib
from pathlib import Path

import pytest

from topbins.errors import PublishError
from topbins.manifest import load_manifest, parse_manifest, validate_rights_url

VALID = {
    "id": "match-one",
    "team": {"id": "team", "title": "Team"},
    "season": {"id": "season", "title": "Season"},
    "title": "Match",
    "date": "2024-02-29",
    "visibility": "unlisted",
}


def test_loads_a_hand_written_toml_manifest(tmp_path: Path) -> None:
    path = tmp_path / "match.toml"
    path.write_text(
        """\
# Comments are why this is TOML.
id = "match-2024-04-01"
title = "Example match"
date = 2024-04-01
visibility = "public"
cover = "photo.jpg"

[team]
id = "example-team"
title = "Example team"

[season]
id = "spring-2024"
title = "Spring 2024"

[defaults]
credit = "Example photographer"
rights_url = "https://example.org/rights"

[[files]]
file = "photo.jpg"

[[files]]
file = "clip.mp4"
poster_time = 2
"""
    )
    manifest = load_manifest(path)
    assert manifest.date == "2024-04-01"
    assert manifest.visibility == "public"
    assert manifest.cover == "photo.jpg"
    assert manifest.defaults.credit == "Example photographer"
    assert manifest.defaults.rights_url == "https://example.org/rights"
    assert [f.file for f in manifest.files or ()] == ["photo.jpg", "clip.mp4"]
    clip = manifest.entry("clip.mp4")
    assert clip is not None
    assert clip.poster_time == 2


def test_accepts_bare_and_quoted_dates_but_not_datetimes() -> None:
    bare = tomllib.loads("date = 2024-02-29")["date"]
    assert parse_manifest({**VALID, "date": bare}).date == "2024-02-29"
    assert parse_manifest(VALID).date == "2024-02-29"
    for value in ("2023-02-29", "20240229", "2024-2-9"):
        with pytest.raises(PublishError, match="YYYY-MM-DD"):
            parse_manifest({**VALID, "date": value})
    timestamp = tomllib.loads("date = 2024-02-29T10:00:00")["date"]
    with pytest.raises(PublishError, match="without a time"):
        parse_manifest({**VALID, "date": timestamp})


def test_reports_toml_syntax_errors_with_a_location(tmp_path: Path) -> None:
    path = tmp_path / "match.toml"
    path.write_text('id = "match"\ntitle = "unterminated\n')
    with pytest.raises(PublishError, match=r"invalid TOML.*line 2"):
        load_manifest(path)


def test_reports_a_missing_manifest(tmp_path: Path) -> None:
    with pytest.raises(PublishError, match="Manifest not found"):
        load_manifest(tmp_path / "match.toml")


def test_accepts_a_valid_explicit_photo_selection() -> None:
    manifest = parse_manifest(
        {**VALID, "files": [{"file": "photo.JPG"}], "cover": "photo.JPG"}
    )
    assert manifest.cover == "photo.JPG"
    assert manifest.title == "Match"


def test_accepts_mp4_poster_selection_but_rejects_ambiguous_or_unsafe() -> None:
    manifest = parse_manifest(
        {**VALID, "files": [{"file": "clip.mp4", "poster_time": 1.5}]}
    )
    clip = manifest.entry("clip.mp4")
    assert clip is not None
    assert clip.poster_time == 1.5
    for item in (
        {"file": "clip.mp4", "poster_time": -1},
        {"file": "clip.mp4", "poster_time": float("inf")},
        {"file": "clip.mp4", "poster_time": True},
        {"file": "clip.mp4", "poster": "../private.jpg"},
        {"file": "clip.mp4", "poster": "poster.jpg", "poster_time": 0},
        {"file": "photo.jpg", "poster_time": 0},
    ):
        with pytest.raises(PublishError):
            parse_manifest({**VALID, "files": [item]})


@pytest.mark.parametrize(
    "file", ["../photo.jpg", "sub/photo.jpg", "sub\\photo.jpg", "/a.jpg", "video.mov"]
)
def test_rejects_unsafe_paths_and_unsupported_files(file: str) -> None:
    with pytest.raises(PublishError):
        parse_manifest({**VALID, "files": [{"file": file}]})


def test_rejects_unknown_fields_including_old_json_names() -> None:
    with pytest.raises(PublishError, match="Unknown manifest field: visiblity"):
        parse_manifest({**VALID, "visiblity": "public"})
    with pytest.raises(PublishError, match="Unknown defaults field: usageTerms"):
        parse_manifest({**VALID, "defaults": {"usageTerms": "x"}})
    with pytest.raises(PublishError, match="Unknown files entry field: posterTime"):
        parse_manifest({**VALID, "files": [{"file": "a.mp4", "posterTime": 1}]})


def test_rejects_untrimmed_text_bad_slugs_and_visibility() -> None:
    for change in (
        {"title": " Match"},
        {"title": ""},
        {"id": "Match"},
        {"team": {"id": "team", "title": "Team", "extra": 1}},
        {"visibility": "private"},
        {"files": []},
    ):
        with pytest.raises(PublishError):
            parse_manifest({**VALID, **change})


def test_rejects_duplicates_and_a_cover_outside_the_selection() -> None:
    media_id = "1b8eb643-459a-4a43-b011-712775c66408"
    with pytest.raises(PublishError, match="Duplicate file id"):
        parse_manifest(
            {
                **VALID,
                "files": [
                    {"file": "a.jpg", "id": media_id},
                    {"file": "b.jpg", "id": media_id.upper()},
                ],
            }
        )
    with pytest.raises(PublishError, match="Duplicate file"):
        parse_manifest({**VALID, "files": [{"file": "a.jpg"}, {"file": "a.jpg"}]})
    with pytest.raises(PublishError, match="cover"):
        parse_manifest({**VALID, "files": [{"file": "a.jpg"}], "cover": "b.jpg"})


def test_validates_rights_links() -> None:
    for url in ("javascript:alert(1)", "https://user:pass@example.org/", "/rights"):
        with pytest.raises(PublishError):
            validate_rights_url(url)
    assert validate_rights_url("https://example.org/rights") == (
        "https://example.org/rights"
    )
    with pytest.raises(PublishError):
        parse_manifest({**VALID, "defaults": {"rights_url": "ftp://example.org"}})

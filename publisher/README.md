# topbins publisher

The `topbins` command imports a folder of exported match photos (JPEG) and short
videos (MP4) into a topbins gallery. It removes private metadata (GPS, keywords,
serial numbers), prepares videos for fast start without re-encoding them, and
uploads through the publisher API. It replaced an earlier Node CLI and keeps its
`.topbins-state.json` format, so folders that were already imported keep their
media identities. Manifests are now TOML (`match.toml`); convert an old
`match.json` by hand, renaming `usageTerms`, `rightsUrl` and `posterTime` to
`usage_terms`, `rights_url` and `poster_time`.

It uses only the Python standard library. ExifTool, FFmpeg and FFprobe must be
on `PATH`; the repository's `mise` configuration pins them.

## Usage

From the repository root, with tools installed by `mise run setup`:

```sh
mise exec -- uv run --directory publisher topbins doctor
TOPBINS_PUBLISH_TOKEN=... mise exec -- uv run --directory publisher \
  topbins import ./exports --endpoint http://127.0.0.1:8787
```

To use it as a standalone command: `uv tool install ./publisher`, then run
`topbins` anywhere that ExifTool and FFmpeg are available (for example inside
`mise exec`).

The manifest defaults to `match.toml` inside the export folder; pass
`--manifest <path>` to use another file. Add `--publish` to publish the album and
`--replace` to replace media whose source changed. Credentials come only from
the environment: `TOPBINS_PUBLISH_TOKEN` for loopback HTTP, or
`TOPBINS_ACCESS_CLIENT_ID` and `TOPBINS_ACCESS_CLIENT_SECRET` (a Cloudflare
Access service token) for HTTPS. Keep those in the ignored `mise.local.toml` at
the repository root; see [Access](../docs/access.md#cli). Real match manifests
can live in the ignored `publisher/manifests/` folder.

## Manifest

```toml
id = "match-2024-04-01"         # album slug
title = "Example match"
date = 2024-04-01               # bare TOML date, or "2024-04-01"
visibility = "unlisted"         # or "public"
cover = "photo.jpg"             # optional; must be selected

[team]
id = "example-team"
title = "Example team"

[season]
id = "spring-2024"
title = "Spring 2024"

[defaults]                      # optional; embedded metadata wins
credit = "Example photographer"
# copyright, usage_terms and rights_url are also accepted

# Optional explicit selection. Without [[files]], every file in the folder
# except the manifest is imported, and anything not JPEG/MP4 is an error.
[[files]]
file = "photo.jpg"

[[files]]
file = "clip.mp4"
poster_time = 1.5               # or poster = "still.jpg"; not both
# id = "<uuid>"                 # optional fixed media identity
```

Unknown keys are rejected, so a typo fails instead of being ignored.

## Development

`mise run check:publisher` (also part of `mise run check`) runs:

```sh
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run ty check
uv run pytest -q
```

Tests generate synthetic media with the pinned FFmpeg and ExifTool and talk to
a loopback stub server; they never use real exports or a deployed site.

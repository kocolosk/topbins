# topbins

Cloudflare-native sports photo/video gallery. [SPEC.md](SPEC.md) is the product
and architecture baseline. Local photo/video publishing is implemented: folder
import, JPEG sanitization, MP4 preflight/remux/posters, a D1 catalog,
authenticated draft preview, public/unlisted galleries, managed display sizes,
source downloads, and range-aware video playback. Production launch work remains.
No private sample media are included or required.

## Quick start

Prerequisites: Git, a supported macOS/Linux host, and
[mise](https://mise.jdx.dev/getting-started.html) **2026.9.12** (the CI version).
Install mise separately using its official instructions; the tool manager cannot
bootstrap itself from this project's tool configuration. Do not repair or depend
on Homebrew FFmpeg/FFprobe.

From the repository root:

```sh
mise trust
mise install --locked node conda:ffmpeg conda:exiftool python uv
mise run setup
mise exec -- npm run doctor
mise run check
mise exec -- npm run demo
```

Open **http://127.0.0.1:8790/albums/demo-match**. The demo generates two photos
and a short video, creates its own manifest, applies local migrations, imports
the album, and leaves the server running. Try the photo viewer, video playback,
seeking, timestamps, and downloads. Stop with Ctrl+C.

No exports folder, credentials, Cloudflare login, or real media are needed.
The demo uses an intentionally public test token and isolated state under
`.wrangler/demo/`; do not use it for private media. It binds loopback only and
never deploys. To run the same end-to-end checks and exit automatically:

```sh
mise exec -- npm run demo -- --smoke
```

For normal development, `mise run dev` serves http://127.0.0.1:8787 using separate
state at `.wrangler/state/`. `GET /api/health` returns `{"status":"ok"}`; the
home page is empty until you import an album into that environment.
Publishing and draft preview there require your own local token.
Installation downloads public tool packages; the app, tests, D1 and R2 run locally.
Do not use `wrangler dev --remote` or set bindings to `remote: true` casually.
The explicit tool list scopes installation to this project, avoiding attempts
to install unrelated tools inherited from personal/ancestor mise configurations.

The lockfile covers macOS ARM64 and Linux x64 (CI). Other supported mise platforms
need a reviewed lockfile extension with
`mise lock --platform macos-arm64,linux-x64,<your-platform>` before locked install;
they have not been validated. Conda-forge supplies isolated FFmpeg/FFprobe and
ExifTool environments, including their libraries and Perl. No separate conda,
Homebrew libraries, or system Perl installation is needed. Normal host OS/runtime
libraries are still required; these are not fully hermetic containers.

## Daily commands

Use `mise exec --` for npm commands unless your shell already activates mise.
Do not rely on a globally installed Wrangler or media tool.

| Command | Purpose |
| --- | --- |
| `mise run setup` | `npm ci`, then local D1 migrations without an interactive prompt |
| `mise run dev` | Wrangler local Worker, assets, D1, R2 and offline Images simulation |
| `mise exec -- npm run demo` | Generate/import synthetic mixed media and keep the demo server running on port 8790 |
| `mise exec -- npm run demo -- --smoke` | Run the isolated end-to-end demo checks and stop |
| `mise exec -- npm run test:browser:install` | One-time download of Playwright's Chromium, Firefox and WebKit |
| `mise run test:browser` | Run the browser tests against the synthetic demo (not part of `check`) |
| `mise exec -- npm run db:migrate` | Apply migrations to local D1; may ask for confirmation |
| `mise exec -- npm test` | Worker-runtime integration tests and Node CLI tests |
| `mise exec -- npm run typecheck` | Strict Worker and separate Node CLI TypeScript checks |
| `mise exec -- npm run types:generate` | Regenerate committed runtime/binding types after config changes |
| `mise exec -- npm run types:check` | Fail if generated types are stale |
| `mise exec -- npm run lint` | Biome source lint |
| `mise exec -- npm run format` | Format supported source/config files |
| `mise exec -- npm run format:check` | Check formatting without writes |
| `mise exec -- npm run build` | Wrangler bundle/static-assets dry run; **does not deploy** |
| `mise exec -- npm run doctor` | Execute ExifTool, FFmpeg and FFprobe version probes |
| `mise exec -- npm run cli -- --help` | Publisher CLI usage |
| `mise run check` | Generated types, typechecking, lint, format, tests, dry-run build, plus `check:publisher` |
| `mise run check:publisher` | Python publisher only: ruff lint/format, `ty` type check, pytest |
| `mise exec -- uv run --directory publisher topbins --help` | Python publisher CLI (replacing `cli/`; see [publisher/README.md](publisher/README.md)) |

`doctor` exits nonzero for missing, broken or timed-out tools with a mise recovery
instruction. It is a tool-execution check, not a media compatibility or
sanitization test. Persistent failures must be investigated, not bypassed.
Never point tests at private exports to make checks pass.

Local state lives in ignored `.wrangler/state/`; Vitest uses isolated ephemeral
storage and does not reuse that development state. The baseline migration is
intentionally a no-op; subsequent migrations add the catalog and team-scoped
seasons. Add forward-only numbered migrations; do not edit applied migrations.

## Browser tests

`e2e/gallery.spec.ts` drives the gallery and viewer in real Chromium, Firefox and
WebKit with Playwright: the last justified row matching the row above, the
single-column mobile layout, viewer open/arrow keys/Escape with the `?photo=`
URL, neighbour prefetch, and no console errors, CSP violations or 4xx/5xx
responses. `e2e/layout.spec.ts` checks row layout on a synthetic mix of 3:2, 16:9
and 4:5 images at several widths: one height per row, full-width rows near the
target height, and re-layout across the mobile breakpoint. Tests use
auto-waiting rather than sleeps.

```sh
mise exec -- npm run test:browser:install   # once; browsers live in Playwright's cache, outside mise
mise run test:browser
```

Playwright starts `npm run demo` itself (or reuses one already on port 8790), so
only the synthetic demo media is involved and nothing touches a deployed site.
Run one browser with `mise exec -- npx playwright test --project chromium`; after
a failure, `mise exec -- npx playwright show-report` opens the HTML report. The
tests are separate from `mise run check` and vitest; CI runs them in their own
`browser` job, which installs the browsers with `playwright install --with-deps`
(WebKit and Firefox on Linux need system libraries) and uploads the Playwright
report on failure.

## Import and preview a match locally

Follow [the publishing CLI guide](docs/publishing-cli.md) for the JSON manifest,
credential setup, metadata/profile policy, and retry/replacement behavior:

```sh
mise exec -- npm run cli -- import ./exports --manifest ./match.json --endpoint http://127.0.0.1:8787
```

This command assumes **you have created `exports/`, exported media into it, and
written `match.json`**. These example input paths are not supplied by the
repository; use the demo above for a no-preparation trial. Both default input
paths are ignored by Git to help keep private media and local manifests out.

The first import creates a draft. Open the returned `/preview/...` URL and use
username `publisher` with your local publisher token as the password.
Add `--publish` to expose the album in your **local** gallery. Re-importing a
published album without that flag preserves its publication state. The CLI
accepts loopback HTTP, or HTTPS with a Cloudflare Access service token (see
[Access](docs/access.md)).

## Stack and layout

- `src/worker.ts`: routes to explicit catalog, publisher, media, and site handlers.
  Catalog reads apply visibility and media projection in one database statement.
  No open R2 proxy or SPA fallback.
- `src/pages.ts` / `src/site.ts`: server-rendered team/season/match pages and
  authenticated preview. All pages remain no-store/noindex during this local
  implementation phase.
- `public/`: CSS and progressive media-viewer JavaScript. Pages and source
  downloads work without JavaScript; the viewer adds modal, touch, keyboard, and
  individual-link behavior. Clips use native controls and never load in the grid.
  No additional frontend framework or build tool.
- `publisher/`: the Python 3.15 publishing CLI (standard library only), being
  ported from `cli/` with identical API requests and state files. It reads TOML
  manifests. See [publisher/README.md](publisher/README.md).
- `cli/`: Node 24 native TypeScript entry point, isolated from Worker types.
  ExifTool sanitizes temporary copies without modifying source exports.
  FFprobe validates video, FFmpeg stream-copies MP4s for fast start and extracts
  a poster without transcoding the clip. `cli/demo.ts` supplies synthetic inputs
  and an isolated local environment.
- `migrations/`: D1 migrations; team → season → match catalog and separate
  publisher-only metadata tables.
- `test/`: Vitest using Cloudflare's current `@cloudflare/vitest-plugin` in
  workerd, plus Node-based CLI and rendering tests. Synthetic JPEG tests execute
  the pinned media tools and verify pixel equality, metadata removal, private
  keyword retention, profile handling, stable IDs, retry, and replacement.
  Video tests verify packet equality, audio retention, metadata removal, rotation,
  poster extraction, range/conditional responses, and visibility.
  The intentionally truncated-upload case can produce a local R2 emulator
  "Network connection lost" diagnostic; it asserts a 400 response and staging
  cleanup. Investigate that diagnostic if it occurs outside this negative test.
- `wrangler.jsonc`: local-safe binding source of truth. `worker-configuration.d.ts`
  is generated and committed, never manually edited.
- `mise.toml` / `mise.lock`: exact Node/media-tool versions and resolved
  platform-specific packages/checksums. npm is the version bundled with Node;
  npm dependencies are exact-pinned with `package-lock.json`.

Wrangler, TypeScript, Vitest and Biome are project npm dependencies rather than
duplicated mise tools. This keeps JavaScript tooling in one dependency graph.
Git, mise itself, the host OS, and a browser are the externally supplied tools.
Biome intentionally excludes Markdown to preserve the landed spec/instructions;
SQL, TOML, YAML and prose are reviewed separately, not claimed as linted/formatted.

CI runs installation, local migrations, real media-tool version probes and the
same `mise run check` plus `npm run demo -- --smoke` on Ubuntu. The check job has
read-only repository permission and no Cloudflare credentials, and checks for
tracked-file drift. Separately,
Cloudflare Workers Builds runs the same checks before deploying branch-named
public Previews using shared staging storage. No Cloudflare token is stored in
GitHub. See [PR previews](docs/pr-previews.md) for the Cloudflare build settings,
access boundaries, explicit staging migrations and branch-deletion cleanup.
Actions are SHA-pinned; Dependabot proposes npm and Actions updates. Toolchain
updates require changing pins, regenerating both locks/types as appropriate, and
running the documented checks. For mise lock updates:

```sh
mise lock --platform macos-arm64,linux-x64
```

## Cloudflare and implementation boundaries

See [docs/cloudflare.md](docs/cloudflare.md) for read-only account findings,
binding choices, transformation limits, costs, secrets and approval-gated setup.
Production deployment remains manual; PR preview deployment is automated.
The approved scaffold is available at https://photos.kocolosk.net with dedicated
D1/R2 resources. Only the placeholder is public on production: its `workers.dev`,
version URLs and public bucket domains remain disabled. PR previews use a separate
Worker and staging storage. No production gallery or media has been published.
The ignored machine-local remote config is separate from the local dev config;
see the remote setup record for identifiers and verification. Local setup/checks
still require no Cloudflare credentials.

Remaining work under the spec:

- A real HTTPS import through Cloudflare Access (the application, service token and
  Worker verifier are deployed and verified; see [Access](docs/access.md)), launch
  policies, and real-device checks. Real managed Images validation passed on
  2026-11-13 (see [cloudflare.md](docs/cloudflare.md)).
- Approval of any further embedded ICC profiles before importing exports that
  contain them. Unknown profiles fail closed rather than leak embedded text or
  change colors by assigning another profile.
- Explicit deletion/unpublishing UX, complete catalog/asset backup and recovery,
  rights/contact approval, and real-device launch checks.

The authenticated API exports each album's private metadata; a full-site export
and recovery command is not implemented. See [the API contract](docs/publishing-api.md).
The full SPEC acceptance checklist is **not** satisfied by these local checks.
Video upload is currently a single request under 100,000,000 bytes; larger
camera originals need a smaller web export. No multipart upload, server
transcoder, Cloudflare Stream, or publishing-time mute option is implemented.

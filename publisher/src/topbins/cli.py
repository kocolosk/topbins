"""`topbins` command line: import an export folder, or check the media tools."""

import argparse
import sys
from pathlib import Path

from topbins.doctor import inspect_tools
from topbins.errors import PublishError
from topbins.importer import DEFAULT_MANIFEST, import_folder

_EPILOG = f"""\
The manifest defaults to <folder>/{DEFAULT_MANIFEST}; see docs/publishing-cli.md.

Credentials come from the environment, never from arguments:
  http://localhost endpoints  TOPBINS_PUBLISH_TOKEN
  https:// endpoints          TOPBINS_ACCESS_CLIENT_ID and TOPBINS_ACCESS_CLIENT_SECRET
                              (a Cloudflare Access service token)
Plain HTTP is accepted only for loopback.
"""

_DOCTOR_HINT = (
    "unavailable or broken. Run mise install --locked, then topbins doctor. "
    "Do not repair a system installation for this project."
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="topbins",
        description="Publish a local folder of match photos and videos.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    imports = commands.add_parser(
        "import",
        help="sanitize and publish an export folder",
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    imports.add_argument("folder", type=Path, help="folder of exported media")
    imports.add_argument(
        "--manifest",
        type=Path,
        help=f"match manifest (TOML); default <folder>/{DEFAULT_MANIFEST}",
    )
    imports.add_argument(
        "--endpoint", required=True, help="gallery origin, e.g. https://example.org"
    )
    imports.add_argument(
        "--publish", action="store_true", help="publish the album, not just a draft"
    )
    imports.add_argument(
        "--replace",
        action="store_true",
        help="allow changed sources to replace published media",
    )
    commands.add_parser(
        "doctor", help="check that ExifTool, FFmpeg and FFprobe can execute"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "doctor":
        tools = inspect_tools()
        for tool in tools:
            detail = tool.version if tool.ok else _DOCTOR_HINT
            print(f"{'OK' if tool.ok else 'FAIL'} {tool.command}: {detail}")
        return 0 if all(tool.ok for tool in tools) else 1
    try:
        import_folder(
            args.folder,
            args.manifest,
            args.endpoint,
            publish=args.publish,
            replace=args.replace,
        )
    except PublishError as error:
        print(error, file=sys.stderr)
        return 1
    return 0

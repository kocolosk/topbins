"""Shared fixtures. All media are synthetic: generated here by FFmpeg/ExifTool."""

import base64
import json
import subprocess
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

# Public CC0 fixture, not a private export. Base64 keeps the small binary
# reviewable without a network/host color-profile dependency.
# https://github.com/saucecontrol/Compact-ICC-Profiles/blob/bdd84663061bc4ae95ca70decff54f581e27f702/profiles/sRGB-v2-magic.icc
SRGB_PROFILE = base64.b64decode(
    "AAAC4GxjbXMCEAAAbW50clJHQiBYWVogB+IAAwAUAAkADgAdYWNzcE1TRlQAAAAAc2F3c2N0cmwAAAAA"
    "AAAAAAAAAAAAAPbWAAEAAAAA0y1oYW5kk7I0qQ6wIoqY/Zqvo2eJmwAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAJZGVzYwAAAPAAAABfY3BydAAAAQwAAAAMd3RwdAAAARgAAAAUclhZWgAAASwAAAAU"
    "Z1hZWgAAAUAAAAAUYlhZWgAAAVQAAAAUclRSQwAAAWgAAAF4Z1RSQwAAAWgAAAF4YlRSQwAAAWgAAAF4"
    "ZGVzYwAAAAAAAAAFc1JHQgAAAAAAAAAAAAAAAHRleHQAAAAAQ0MwAFhZWiAAAAAAAADzVAABAAAAARbJ"
    "WFlaIAAAAAAAAG+gAAA48gAAA49YWVogAAAAAAAAYpYAALeJAAAY2lhZWiAAAAAAAAAkoAAAD4UAALbE"
    "Y3VydgAAAAAAAAC2AAAAHAA4AFQAcACMAKgAxADhAQABIgFGAW0BlQHBAfACIAJVAosCxAMBAz8DggPG"
    "BA4EWQSnBPkFTAWkBf4GXAa+ByEHigf0CGMI1QlJCcMKPwq/C0ILyQxUDOENdA4JDqIPQA/gEIURLRHa"
    "EooTPhP2FLIVcRY2Fv0XyhiZGW4aRhsiHAMc5x3QHr0friCkIZ4inCOfJKUlsSbAJ9Uo7SoKKyssUS18"
    "Lqov3jEWMlIzlDTZNiQ3czjGOiA7fDzfPkU/sEEhQpZEEEWPRxJIm0ooS7tNUU7uUI9SNVPgVZBXRVkA"
    "Wr5chF5MYBth72PHZaZniWlxa19tUW9KcUZzSnVRd155cXuIfaZ/yIHwhB6GUIiJisWNCY9RkZ+T85ZL"
    "mKubDp14n+eiW6TWp1ap26xnrvexj7Qqtsy5dLwhvtXBjcRMxxDJ2syrz3/SXNU92CTbEt4E4P7j/OcB"
    "6gztHPA081D2c/mb/Mr//w=="
)
TOKEN = "synthetic-test-token"
BASIC_MANIFEST = """\
id = "match"
title = "Match"
date = 2024-01-01
visibility = "unlisted"

[team]
id = "team"
title = "Team"

[season]
id = "season"
title = "Season"
"""


def tool(*args: str) -> bytes:
    return subprocess.run(args, check=True, capture_output=True).stdout


def exiftool_json(path: Path, *flags: str) -> str:
    return tool("exiftool", "-j", "-G1", *flags, str(path)).decode()


def make_jpeg(path: Path) -> None:
    tool(
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=32x24",
        "-frames:v", "1", "-threads", "1", str(path),
    )  # fmt: skip


@dataclass
class Recorded:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes

    def json(self) -> dict:
        return json.loads(self.body)


type Responder = Callable[[Recorded], tuple[int, bytes]]


def default_responder(request: Recorded) -> tuple[int, bytes]:
    if request.method in ("GET", "HEAD"):
        return 404, b""
    return 200, json.dumps({"previewUrl": "/preview/test"}).encode()


class StubServer:
    """A loopback stand-in for the publisher API that records every request."""

    def __init__(self) -> None:
        self.requests: list[Recorded] = []
        self.respond: Responder = default_responder
        self.on_request: Callable[[], None] = lambda: None
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                recorded = Recorded(
                    self.command,
                    self.path,
                    dict(self.headers.items()),
                    self.rfile.read(length),
                )
                stub.on_request()
                stub.requests.append(recorded)
                status, body = stub.respond(recorded)
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            do_GET = do_HEAD = do_PUT = _handle

            def log_message(self, format: str, *args: object) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def find(self, method: str, fragment: str) -> list[Recorded]:
        return [r for r in self.requests if r.method == method and fragment in r.path]

    def __enter__(self) -> StubServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()


@pytest.fixture
def server() -> Iterator[StubServer]:
    with StubServer() as stub:
        yield stub


@pytest.fixture
def token(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("TOPBINS_PUBLISH_TOKEN", TOKEN)
    return TOKEN

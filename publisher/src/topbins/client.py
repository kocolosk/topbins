"""Publisher API client: endpoint credentials, retries and redirect refusal."""

import http.client
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from topbins.errors import PublishError

_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})
_USER_AGENT = "topbins-publisher"
TIMEOUT_SECONDS = 30
ATTEMPTS = 3


@dataclass(frozen=True)
class Credentials:
    headers: dict[str, str]
    # Values that must never be echoed back to the terminal.
    secrets: tuple[str, ...] = field(repr=False)

    def __repr__(self) -> str:
        return "Credentials(<redacted>)"


def endpoint_credentials(
    endpoint: str, environment: Mapping[str, str]
) -> tuple[str, Credentials]:
    """Return the endpoint origin and the credentials to send to it.

    Loopback HTTP uses the local shared token. Any remote endpoint must be HTTPS
    and authenticates with a Cloudflare Access service token; the shared token
    is never sent over the network.
    """
    invalid = PublishError(
        "Endpoint must be an https:// origin or an explicit http://localhost "
        "loopback origin"
    )
    try:
        url = urlsplit(endpoint)
        _ = url.port
    except ValueError:
        raise invalid from None
    host = url.hostname
    if (
        not host
        or url.username is not None
        or url.password is not None
        or url.path not in ("", "/")
        or url.query
        or url.fragment
        or url.scheme not in ("http", "https")
        or (url.scheme == "http" and host not in _LOOPBACK)
    ):
        raise invalid
    origin = f"{url.scheme}://{url.netloc.lower()}"
    if url.scheme == "http":
        token = environment.get("TOPBINS_PUBLISH_TOKEN")
        if not token:
            raise PublishError("Set TOPBINS_PUBLISH_TOKEN in the environment")
        return origin, Credentials({"Authorization": f"Bearer {token}"}, (token,))
    client_id = environment.get("TOPBINS_ACCESS_CLIENT_ID")
    secret = environment.get("TOPBINS_ACCESS_CLIENT_SECRET")
    if not client_id or not secret:
        raise PublishError(
            "Set TOPBINS_ACCESS_CLIENT_ID and TOPBINS_ACCESS_CLIENT_SECRET "
            "(a Cloudflare Access service token) in the environment"
        )
    return origin, Credentials(
        {"CF-Access-Client-Id": client_id, "CF-Access-Client-Secret": secret},
        (client_id, secret),
    )


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


class _PassThrough(urllib.request.HTTPErrorProcessor):
    """Return every response as-is: no exceptions for 4xx/5xx, no redirects."""

    def http_response(
        self, request: urllib.request.Request, response: http.client.HTTPResponse
    ) -> http.client.HTTPResponse:
        return response

    https_response = http_response


_opener = urllib.request.build_opener(_PassThrough)


class RedirectError(PublishError):
    def __init__(self, method: str) -> None:
        super().__init__(
            f"{method} request was redirected (for example to a Cloudflare "
            "Access login). Check the service token and that its Access policy "
            "allows this path."
        )


def request(
    url: str,
    credentials: Credentials,
    method: str,
    body: bytes | None = None,
    content_type: str | None = None,
    extra_headers: Mapping[str, str] | None = None,
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> Response:
    headers = {"User-Agent": _USER_AGENT, **credentials.headers}
    if content_type:
        headers["Content-Type"] = content_type
    headers.update(extra_headers or {})
    for attempt in range(ATTEMPTS):
        try:
            req = urllib.request.Request(  # noqa: S310 (origin validated above)
                url, data=body, headers=headers, method=method
            )
            with _opener.open(req, timeout=TIMEOUT_SECONDS) as response:
                status = response.status
                data = response.read()
            if 300 <= status < 400:
                raise RedirectError(method)
            if status < 500 and status != 429:
                return Response(status, data)
        except RedirectError:
            raise
        except urllib.error.URLError, http.client.HTTPException, OSError:
            # Network errors and timeouts are safe to retry because writes are PUTs.
            pass
        if attempt < ATTEMPTS - 1:
            sleep(0.25 * 2**attempt)
    raise PublishError(f"{method} request failed after retries")

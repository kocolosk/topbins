import pytest
from conftest import StubServer

from topbins.client import Credentials, endpoint_credentials, request
from topbins.errors import PublishError

SHARED = {"TOPBINS_PUBLISH_TOKEN": "synthetic-shared-token"}
ACCESS = {
    "TOPBINS_ACCESS_CLIENT_ID": "synthetic-id.access",
    "TOPBINS_ACCESS_CLIENT_SECRET": "synthetic-secret",
}


def test_uses_the_shared_bearer_token_only_for_loopback_http() -> None:
    for endpoint in ("http://127.0.0.1:8787", "http://localhost:8787/", "http://[::1]"):
        _, credentials = endpoint_credentials(endpoint, SHARED | ACCESS)
        assert credentials.headers == {"Authorization": "Bearer synthetic-shared-token"}
    with pytest.raises(PublishError, match="TOPBINS_PUBLISH_TOKEN"):
        endpoint_credentials("http://127.0.0.1:8787", ACCESS)


def test_uses_only_access_service_token_headers_for_remote_https() -> None:
    origin, credentials = endpoint_credentials(
        "https://Photos.Example.test", SHARED | ACCESS
    )
    assert origin == "https://photos.example.test"
    assert credentials.headers == {
        "CF-Access-Client-Id": "synthetic-id.access",
        "CF-Access-Client-Secret": "synthetic-secret",
    }
    assert "synthetic-shared-token" not in repr(credentials)
    with pytest.raises(PublishError, match="TOPBINS_ACCESS_CLIENT_ID"):
        endpoint_credentials("https://photos.example.test", SHARED)
    with pytest.raises(PublishError, match="TOPBINS_ACCESS_CLIENT_SECRET"):
        endpoint_credentials(
            "https://photos.example.test", {"TOPBINS_ACCESS_CLIENT_ID": "id"}
        )


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://photos.example.test",
        "ftp://photos.example.test",
        "https://user:pass@photos.example.test",
        "https://photos.example.test/api",
        "https://photos.example.test/?q=1",
        "https://photos.example.test/#x",
        "https://photos.example.test:notaport",
        "photos.example.test",
    ],
)
def test_rejects_remote_plain_http_and_ambiguous_endpoints(endpoint: str) -> None:
    with pytest.raises(PublishError, match="loopback"):
        endpoint_credentials(endpoint, SHARED | ACCESS)


CREDENTIALS = Credentials({"Authorization": "Bearer t"}, ("t",))


def test_retries_server_errors_then_returns(server: StubServer) -> None:
    statuses = iter([503, 429, 200])
    server.respond = lambda _: (next(statuses), b"{}")
    delays: list[float] = []
    response = request(f"{server.url}/x", CREDENTIALS, "GET", sleep=delays.append)
    assert response.status == 200
    assert delays == [0.25, 0.5]
    assert server.requests[0].headers["Authorization"] == "Bearer t"


def test_returns_client_errors_without_retrying(server: StubServer) -> None:
    server.respond = lambda _: (404, b"")
    assert request(f"{server.url}/x", CREDENTIALS, "HEAD").status == 404
    assert len(server.requests) == 1


def test_gives_up_after_three_attempts(server: StubServer) -> None:
    server.respond = lambda _: (500, b"")
    with pytest.raises(PublishError, match="failed after retries"):
        request(f"{server.url}/x", CREDENTIALS, "PUT", b"x", sleep=lambda _: None)
    assert len(server.requests) == 3


def test_refuses_redirects_such_as_an_access_login(server: StubServer) -> None:
    server.respond = lambda _: (302, b"")
    with pytest.raises(PublishError, match="redirected"):
        request(f"{server.url}/x", CREDENTIALS, "GET")
    assert len(server.requests) == 1

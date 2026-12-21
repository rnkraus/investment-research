"""Verify local HTTP policy through FastAPI without opening sockets or starting services."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from investment_research.main import create_app
from investment_research.settings import ApiSettings


@pytest.mark.parametrize(
    "host", ["localhost:8000", "127.0.0.1:8000", "[::1]:8000", "LOCALHOST:8000"]
)
def test_local_health_and_web_request(host: str) -> None:
    client = TestClient(create_app(ApiSettings()), headers={"Host": host})
    assert client.get("/health").status_code == 200
    assert (
        client.post(
            "/health",
            headers={
                "Origin": "http://localhost:3000",
                "X-Research-Request": "1",
                "Sec-Fetch-Site": "same-origin",
            },
        ).status_code
        == 405
    )


@pytest.mark.parametrize(
    "host",
    [
        "api:8000",
        "testserver",
        "localhost:3000",
        "localhost",
        "localhost:8001",
        "localhost.invalid:8000",
        "0.0.0.0:8000",
        "localhost:8000,localhost:8000",
    ],
)
def test_host_runtime_rejects_untrusted_authorities(host: str) -> None:
    response = TestClient(create_app(ApiSettings())).get(
        "/health",
        headers={
            "Host": host,
            "X-Forwarded-Host": "localhost:8000",
            "Forwarded": "host=localhost:8000",
            "X-Forwarded-Proto": "http",
        },
    )
    assert response.status_code == 403


@pytest.mark.parametrize(
    "origin",
    [
        "null",
        "",
        "http://localhost:3000/",
        "http://localhost:3000/path",
        "http://localhost:3000?x",
        "http://localhost:3000#fragment",
        "http://user@localhost:3000",
        "http://localhost:3001",
        "http://api:8000",
        "https://localhost:3000",
        "http://localhost:3000 http://localhost:3000",
    ],
)
def test_only_exact_http_web_origins_are_allowed(origin: str) -> None:
    client = TestClient(create_app(ApiSettings()), base_url="http://127.0.0.1:8000")
    assert client.get("/health", headers={"Origin": origin}).status_code == 403


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_browser_writes_without_origin_are_rejected(method: str) -> None:
    client = TestClient(create_app(ApiSettings()), base_url="http://localhost:8000")
    assert client.request(method, "/health", headers={"Sec-Fetch-Mode": "cors"}).status_code == 403
    assert client.request(method, "/health").status_code == 405


def test_container_proxy_and_randomized_ports() -> None:
    settings = ApiSettings(
        runtime_location="container", api_host="0.0.0.0", published_api_port=58001, web_port=53001
    )
    client = TestClient(create_app(settings), base_url="http://api:8000")
    for host in ("127.0.0.1", "localhost", "[::1]"):
        response = client.get("/health", headers={"Origin": f"http://{host}:53001"})
        assert response.status_code == 200
    assert client.get("/health", headers={"Origin": "http://localhost:3000"}).status_code == 403
    assert client.get("http://127.0.0.1:58001/health").status_code == 200
    assert client.get("http://127.0.0.1:8000/health").status_code == 200
    assert client.get("http://api:58001/health").status_code == 403


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_write_boundary_requires_marker_for_browser_requests(method: str) -> None:
    client = TestClient(create_app(ApiSettings()), base_url="http://localhost:8000")
    origin = {"Origin": "http://localhost:3000"}
    marked = {**origin, "X-Research-Request": "1"}
    # The health route returns 405 only after the boundary accepts the request.
    for headers in ({}, marked, {**marked, "Sec-Fetch-Site": "same-origin"}):
        assert client.request(method, "/health", headers=headers).status_code == 405
    for headers in (
        origin,
        {**origin, "X-Research-Request": "0"},
        {**marked, "Origin": "http://localhost:3001"},
        {**marked, "Sec-Fetch-Site": "same-site"},
        {**marked, "Sec-Fetch-Site": "cross-site"},
        {"Referer": "http://localhost:3000/"},
        {"Sec-Fetch-Site": "same-origin", "X-Research-Request": "1"},
    ):
        assert client.request(method, "/health", headers=headers).status_code == 403


_WEB_HEADERS = [(b"host", b"localhost:8000"), (b"origin", b"http://localhost:3000")]


@pytest.mark.parametrize(
    "headers",
    [
        [],
        _WEB_HEADERS,
        _WEB_HEADERS + [(b"x-research-request", b"1")] * 2,
        _WEB_HEADERS + [(b"x-research-request", b"1")] + [(b"sec-fetch-site", b"same-origin")] * 2,
        [(b"host", b"localhost:8000")] * 2,
        [
            (b"host", b"localhost:8000"),
            (b"origin", b"http://localhost:3000"),
            (b"origin", b"http://localhost:3000"),
        ],
    ],
)
def test_missing_or_duplicate_headers_rejected_before_body_read(
    headers: list[tuple[bytes, bytes]],
) -> None:
    app = create_app(ApiSettings())
    receive = AsyncMock(side_effect=AssertionError("request body consumed"))
    send = AsyncMock()
    asyncio.run(
        app(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/v1/documents",
                "headers": headers,
                "query_string": b"",
            },
            receive,
            send,
        )
    )
    receive.assert_not_called()
    assert send.await_args_list[0].args[0]["status"] == 403

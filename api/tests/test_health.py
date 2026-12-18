"""GET /health, called directly and through the Lambda handler, plus the CORS origin rules."""

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import allowed_origins, handler


def test_health(client: TestClient) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_api_docs_served_in_local_mode(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 200  # off in aws mode: see test_aws.py


class FakeLambdaContext:
    """Stand-in for the context object AWS passes to every Lambda call."""

    function_name = "cad-instant-quote-api"
    aws_request_id = "test-request-id"


def http_api_event(method: str, path: str) -> dict[str, Any]:
    """The JSON an API Gateway HTTP API (payload v2.0) sends to Lambda, with no body."""
    return {
        "version": "2.0",
        "routeKey": "$default",
        "rawPath": path,
        "rawQueryString": "",
        "headers": {},
        "requestContext": {
            "http": {"method": method, "path": path, "protocol": "HTTP/1.1", "sourceIp": "127.0.0.1", "userAgent": "pytest"},
            "requestId": "test-request-id",
            "stage": "$default",
        },
        "isBase64Encoded": False,
    }


def test_health_through_lambda() -> None:
    response = handler(http_api_event("GET", "/health"), FakeLambdaContext())  # type: ignore[arg-type]

    assert response["statusCode"] == 200
    assert json.loads(response["body"]) == {"status": "ok"}


@pytest.mark.parametrize(
    ("origin", "allowed"),
    [("http://localhost:5173", True), ("https://evil.example.com", False)],
    ids=["client-dev-server", "other-origin"],
)
def test_cors_header_only_for_allowed_origin(client: TestClient, origin: str, allowed: bool) -> None:
    response = client.get("/health", headers={"Origin": origin})

    assert response.status_code == 200  # CORS doesn't block on the server; the browser does
    assert response.headers.get("access-control-allow-origin") == (origin if allowed else None)


@pytest.mark.unit  # pure function, no app
def test_allowed_origins_parses_env_value() -> None:
    value = " https://a.example.com, https://b.example.com/ ,, *, http://localhost:5173"

    assert allowed_origins(value) == ["http://localhost:5173", "https://a.example.com", "https://b.example.com"]

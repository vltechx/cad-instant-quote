"""Abuse limits in the app: request body size (413) and ID length (422).

Both are rejected before any real work: a big body before FastAPI parses it or checks the token,
an over-long ID before it reaches the store (DynamoDB would answer a 2 KB+ key with a 500).
"""

import json
from collections.abc import Iterator
from typing import Any

from fastapi.testclient import TestClient

from app.logs import CORRELATION_HEADER
from app.main import MAX_BODY_BYTES, handler
from app.models import MAX_ID_LENGTH
from conftest import ALICE, auth

JSON = {"Content-Type": "application/json"}
LONG_FILE_ID = "fil_" + "a" * MAX_ID_LENGTH
UNKNOWN_FILE_ID = "fil_" + "0" * 32  # the real length, but no such file


def chunks(total: int, size: int = 16 * 1024) -> Iterator[bytes]:
    """A body sent with Transfer-Encoding: chunked, so there is no Content-Length to trust."""
    while total > 0:
        yield b"x" * min(size, total)
        total -= size


# ---- body size ----


def test_big_body_is_rejected_before_the_token_check(client: TestClient) -> None:
    response = client.post("/v1/quotes", content=b"x" * (MAX_BODY_BYTES + 1), headers=JSON)  # no token

    assert response.status_code == 413
    assert response.headers[CORRELATION_HEADER]  # still traceable


def test_body_at_the_limit_goes_on_to_the_normal_checks(client: TestClient) -> None:
    body = b'{"pad":"' + b"x" * (MAX_BODY_BYTES - 10) + b'"}'  # valid JSON, exactly at the limit
    assert len(body) == MAX_BODY_BYTES

    response = client.post("/v1/quotes", content=body, headers=JSON)

    assert response.status_code == 401  # reached the token check


def test_big_chunked_body_is_rejected(client: TestClient) -> None:
    response = client.post("/v1/files", content=chunks(MAX_BODY_BYTES + 1), headers={**JSON, **auth(ALICE)})

    assert response.status_code == 413


def test_small_chunked_body_still_reaches_the_route(client: TestClient) -> None:
    """The middleware reads a chunked body to measure it; the route must still get it."""
    body = json.dumps({"name": "cube.stl", "size_bytes": 1397, "content_type": "model/stl"}).encode()

    response = client.post("/v1/files", content=iter([body]), headers={**JSON, **auth(ALICE)})

    assert response.status_code == 201


def test_big_body_is_rejected_on_lambda() -> None:
    """Through Mangum, as API Gateway calls it: the event has a body but no Content-Length header."""
    event: dict[str, Any] = {
        "version": "2.0",
        "routeKey": "$default",
        "rawPath": "/v1/quotes",
        "rawQueryString": "",
        "headers": {"content-type": "application/json"},
        "requestContext": {
            "http": {"method": "POST", "path": "/v1/quotes", "protocol": "HTTP/1.1", "sourceIp": "127.0.0.1", "userAgent": "pytest"},
            "requestId": "test-request-id",
            "stage": "$default",
        },
        "body": "x" * (MAX_BODY_BYTES + 1),
        "isBase64Encoded": False,
    }

    response = handler(event, object())  # type: ignore[arg-type]

    assert response["statusCode"] == 413


# ---- ID length ----


def test_over_long_file_id_is_422(client: TestClient) -> None:
    assert client.get(f"/v1/files/{LONG_FILE_ID}", headers=auth(ALICE)).status_code == 422


def test_over_long_quote_id_is_422(client: TestClient) -> None:
    assert client.get(f"/v1/quotes/quo_{'a' * MAX_ID_LENGTH}", headers=auth(ALICE)).status_code == 422


def test_unknown_id_of_normal_length_is_still_404(client: TestClient) -> None:
    assert client.get(f"/v1/files/{UNKNOWN_FILE_ID}", headers=auth(ALICE)).status_code == 404


def test_over_long_id_in_a_quote_request_is_422(client: TestClient) -> None:
    body = {"file_ids": [LONG_FILE_ID], "material": "PA12", "process": "SLS", "quantity": 1}

    response = client.post("/v1/quotes", json=body, headers={**auth(ALICE), "Idempotency-Key": "key-long-id-01"})

    assert response.status_code == 422

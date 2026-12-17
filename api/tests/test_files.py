"""Phase 2: POST /v1/files, GET /v1/files/{id}, auth, tenant isolation and the local upload endpoint."""

import pytest
from fastapi.testclient import TestClient

from app.config import MAX_UPLOAD_BYTES
from app.storage import safe_file_name, storage_key
from app.services import Services
from conftest import ALICE, BOB, CAROL, Api, auth, read_sample

CUBE = read_sample("cube_10mm.stl")


def test_register_returns_upload_link(api: Api) -> None:
    response = api.register("cube_10mm.stl", CUBE)

    assert response.status_code == 201
    body = response.json()
    assert body["file_id"].startswith("fil_")
    assert body["status"] == "awaiting_upload"
    assert body["upload_method"] == "POST"
    assert body["upload_url"] == "http://testserver/local/uploads"
    assert body["upload_fields"]["key"] == f"acme/{body['file_id']}/cube_10mm.stl"  # tenant prefix
    assert body["expires_at"]


def test_new_file_is_awaiting_upload(api: Api) -> None:
    file_id = api.register("cube_10mm.stl", CUBE).json()["file_id"]

    body = api.get_file(file_id).json()

    assert body["status"] == "awaiting_upload"
    assert body["name"] == "cube_10mm.stl"
    assert body["analysis"] is None
    assert "tenant_id" not in body and "s3_key" not in body  # internal fields stay internal


@pytest.mark.parametrize("name", ["part.obj", "part.stl.exe", "part", "part.step"])
def test_unsupported_type_is_400(api: Api, name: str) -> None:
    response = api.register(name, CUBE)

    assert response.status_code == 400
    assert "Unsupported file type" in response.json()["detail"]


@pytest.mark.parametrize(
    ("size_bytes", "shown"),
    [(MAX_UPLOAD_BYTES + 1, "25.1"), (31 * 1024 * 1024 + 200_000, "31.2")],
    ids=["one-byte-over", "31-mb"],
)
def test_too_large_is_400(client: TestClient, size_bytes: int, shown: str) -> None:
    body = {"name": "huge.stl", "size_bytes": size_bytes, "content_type": "model/stl"}

    response = client.post("/v1/files", json=body, headers=auth(ALICE))

    assert response.status_code == 400
    assert response.json()["detail"] == f"File is too large: {shown} MB. The limit is 25 MB."


def test_exactly_the_limit_is_allowed(client: TestClient) -> None:
    body = {"name": "big.stl", "size_bytes": MAX_UPLOAD_BYTES, "content_type": "model/stl"}

    assert client.post("/v1/files", json=body, headers=auth(ALICE)).status_code == 201


@pytest.mark.parametrize(
    "body",
    [
        {"name": "a.stl", "size_bytes": 0, "content_type": "model/stl"},
        {"name": "a.stl", "content_type": "model/stl"},
        {"name": "a.stl", "size_bytes": 10, "content_type": "model/stl", "extra": 1},
    ],
    ids=["zero-size", "missing-size", "unknown-field"],
)
def test_invalid_body_is_422(client: TestClient, body: dict[str, object]) -> None:
    assert client.post("/v1/files", json=body, headers=auth(ALICE)).status_code == 422


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic abc"}])
def test_missing_or_bad_token_is_401(client: TestClient, headers: dict[str, str]) -> None:
    body = {"name": "a.stl", "size_bytes": 10, "content_type": "model/stl"}

    response = client.post("/v1/files", json=body, headers=headers)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_other_tenant_gets_404_not_403(api: Api) -> None:
    file_id = api.register("cube_10mm.stl", CUBE, token=ALICE).json()["file_id"]

    mine = api.get_file(file_id, token=BOB)
    missing = api.get_file("fil_doesnotexist", token=BOB)

    assert mine.status_code == missing.status_code == 404
    assert mine.json() == missing.json()  # identical answers: no way to tell "exists" from "not yours"


def test_same_tenant_other_user_can_read(api: Api) -> None:
    file_id = api.register("cube_10mm.stl", CUBE, token=ALICE).json()["file_id"]

    assert api.get_file(file_id, token=CAROL).status_code == 200


def test_upload_stores_bytes(api: Api, services: Services) -> None:
    created = api.register("cube_10mm.stl", CUBE).json()

    response = api.upload(created, CUBE)

    assert response.status_code == 204
    assert services.storage.get_bytes(created["upload_fields"]["key"]) == CUBE


def test_upload_larger_than_declared_is_rejected(api: Api) -> None:
    created = api.register("cube_10mm.stl", b"x" * 10).json()

    response = api.upload(created, CUBE)  # far more than the 10 bytes declared

    assert response.status_code == 400


def test_tampered_upload_fields_are_rejected(api: Api) -> None:
    created = api.register("cube_10mm.stl", CUBE).json()
    created["upload_fields"]["key"] = "globex/fil_x/evil.stl"  # try to write into another tenant

    assert api.upload(created, CUBE).status_code == 403


@pytest.mark.parametrize(
    ("name", "expected"),
    [("cube.stl", "cube.stl"), ("../../etc/passwd.stl", "passwd.stl"), ("C:\\parts\\my part.stl", "my_part.stl")],
)
@pytest.mark.unit  # pure function, no app
def test_safe_file_name(name: str, expected: str) -> None:
    assert safe_file_name(name) == expected


@pytest.mark.unit  # pure function, no app
def test_storage_key_has_tenant_prefix() -> None:
    assert storage_key("acme", "fil_1", "a b.stl") == "acme/fil_1/a_b.stl"


def test_correlation_id_is_echoed_or_created(client: TestClient) -> None:
    echoed = client.get("/health", headers={"X-Correlation-ID": "abc-123"})
    created = client.get("/health")
    unsafe = client.get("/health", headers={"X-Correlation-ID": "bad id\nwith newline"})

    assert echoed.headers["x-correlation-id"] == "abc-123"
    assert len(created.headers["x-correlation-id"]) == 32
    assert unsafe.headers["x-correlation-id"] != "bad id\nwith newline"

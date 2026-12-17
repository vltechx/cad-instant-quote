"""Shared pytest fixtures. pytest loads this file automatically before running tests.

Each test gets a fresh app (new in-memory store and queues), so tests never see each other's data.
"""

import logging
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.local_runner import LocalRunner
from app.logs import CONTEXT_FIELDS, correlation_id_var
from app.main import create_app
from app.services import Services

SAMPLES_DIR = Path(__file__).parent.parent / "samples"

ALICE = "dev-acme-alice"  # tenant acme
CAROL = "dev-acme-carol"  # tenant acme, another user
BOB = "dev-globex-bob"  # tenant globex
PROCESS = {"PA12": "SLS", "RESIN": "SLA"}


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def read_sample(name: str) -> bytes:
    return (SAMPLES_DIR / name).read_bytes()


@pytest.fixture
def sample_bytes() -> Callable[[str], bytes]:
    """Returns a function that reads a file from samples/, e.g. sample_bytes("cube_10mm.stl")."""
    return read_sample


@pytest.fixture
def app() -> FastAPI:
    # testserver: the host TestClient uses, so the local upload URL points back at this app.
    return create_app(Settings(app_mode="local", public_base_url="http://testserver", step_enabled=False))


@pytest.fixture
def services(app: FastAPI) -> Services:
    services: Services = app.state.services
    return services


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    """Calls the FastAPI app in-process. No real server or network needed.

    Not used as a context manager, so the local background worker loop does not start:
    tests run queued work explicitly with `api.process()`, which keeps them deterministic.
    """
    return TestClient(app)


class Api:
    """Small helpers for the multi-step flow, so tests read like the user's journey."""

    def __init__(self, client: TestClient, services: Services) -> None:
        self.client = client
        self.services = services

    def register(self, name: str, data: bytes, token: str = ALICE, content_type: str = "model/stl") -> httpx2.Response:
        body = {"name": name, "size_bytes": len(data), "content_type": content_type}
        return self.client.post("/v1/files", json=body, headers=auth(token))

    def upload(self, created: dict[str, Any], data: bytes, name: str = "part.stl") -> httpx2.Response:
        """Post the signed fields plus the file, the way a browser posts to S3."""
        return self.client.post(created["upload_url"], data=created["upload_fields"], files={"file": (name, data)})

    def upload_sample(self, sample: str, token: str = ALICE) -> str:
        """Register and upload a sample file; returns its file ID."""
        data = read_sample(sample)
        created = self.register(sample, data, token).json()
        assert self.upload(created, data, sample).status_code == 204
        return str(created["file_id"])

    def get_file(self, file_id: str, token: str = ALICE) -> httpx2.Response:
        return self.client.get(f"/v1/files/{file_id}", headers=auth(token))

    def create_quote(
        self,
        file_ids: list[str],
        material: str = "PA12",
        quantity: int = 1,
        token: str = ALICE,
        key: str | None = None,
    ) -> httpx2.Response:
        body = {"file_ids": file_ids, "material": material, "process": PROCESS[material], "quantity": quantity}
        headers = {**auth(token), "Idempotency-Key": key or str(uuid.uuid4())}
        return self.client.post("/v1/quotes", json=body, headers=headers)

    def get_quote(self, quote_id: str, token: str = ALICE) -> httpx2.Response:
        return self.client.get(f"/v1/quotes/{quote_id}", headers=auth(token))

    def process(self) -> None:
        """Run the workers until every queue is empty (delays skipped)."""
        runner: LocalRunner = self.client.app.state.runner  # type: ignore[attr-defined]
        runner.run_until_idle()


# ---- aws mode: a stand-in for API Gateway's JWT authorizer ----
# Cognito users in tests: the bearer token stands for a verified access token whose `sub` is below.
ALICE_SUB = "a1a1a1a1-0000-4000-8000-000000000001"
BOB_SUB = "b2b2b2b2-0000-4000-8000-000000000002"


def authorizer_event(sub: str, token_use: str = "access") -> dict[str, Any]:
    """The part of an HTTP API (payload 2.0) Lambda event that a JWT authorizer fills in."""
    claims = {"sub": sub, "token_use": token_use, "client_id": "test-web-client", "scope": "openid email profile"}
    return {"requestContext": {"authorizer": {"jwt": {"claims": claims}}}}


class FakeJwtAuthorizer:
    """Wraps the app like API Gateway does in aws mode: a known bearer token becomes verified claims
    in scope["aws.event"] (where Mangum puts the Lambda event). Any other request passes through
    without claims, so the app's own 401 is tested too (real API Gateway would stop it earlier)."""

    def __init__(self, app: FastAPI, subs: dict[str, str]) -> None:
        self.app = app
        self.subs = subs

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            header = dict(scope["headers"]).get(b"authorization", b"").decode()
            sub = self.subs.get(header.removeprefix("Bearer "))
            if sub:
                scope = {**scope, "aws.event": authorizer_event(sub)}
        await self.app(scope, receive, send)


def aws_client(app: FastAPI) -> TestClient:
    """A TestClient for an aws-mode app, behind the fake authorizer: ALICE and BOB are two Cognito users."""
    return TestClient(FakeJwtAuthorizer(app, {ALICE: ALICE_SUB, BOB: BOB_SUB}))


@pytest.fixture
def api(client: TestClient, services: Services) -> Api:
    return Api(client, services)


class LogCapture(logging.Handler):
    """Keeps each app log line as a dict: message, correlation ID and the extra fields."""

    def __init__(self) -> None:
        super().__init__()
        self.events: list[dict[str, Any]] = []

    def emit(self, record: logging.LogRecord) -> None:
        event = {"msg": record.getMessage(), "correlation_id": correlation_id_var.get()}
        event.update({f: getattr(record, f) for f in CONTEXT_FIELDS if hasattr(record, f)})
        self.events.append(event)

    def messages(self, msg: str) -> list[dict[str, Any]]:
        return [e for e in self.events if e["msg"] == msg]


@pytest.fixture
def logs() -> Iterator[LogCapture]:
    capture = LogCapture()
    logger = logging.getLogger("app")
    logger.addHandler(capture)
    yield capture
    logger.removeHandler(capture)


# ---------------------------------------------------------------- test levels (make test-unit / -integration / -e2e)
LEVELS = ("unit", "integration", "e2e")
MODULE_LEVEL = {
    "test_analysis": "unit",
    "test_thickness": "unit",
    "test_pricing": "unit",
    "test_units": "unit",
    "test_template": "unit",
    "test_auth": "unit",
    "test_e2e": "e2e",
}


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Give every test one level: its own @pytest.mark.<level> if set, else its module's, else integration."""
    for item in items:
        if not any(item.get_closest_marker(level) for level in LEVELS):
            module = item.nodeid.split("::")[0].rsplit("/", 1)[-1].removesuffix(".py")
            item.add_marker(MODULE_LEVEL.get(module, "integration"))

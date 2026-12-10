"""Phase 8: WebSocket /v1/notifications (local) and signed partner webhooks (stretch)."""

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.notifications import LocalNotifier, quote_event
from app.services import Services
from app.webhooks import SIGNATURE_HEADER, WebhookDispatcher, sign, verify
from conftest import ALICE, BOB, Api


def analyzed(api: Api, sample: str = "cube_10mm.stl", token: str = ALICE) -> str:
    file_id = api.upload_sample(sample, token)
    api.process()
    return file_id


def test_quote_ready_is_pushed(api: Api, client: TestClient) -> None:
    file_id = analyzed(api)
    with client.websocket_connect("/v1/notifications") as ws:
        ws.send_json({"type": "auth", "token": ALICE})
        assert ws.receive_json() == {"type": "subscribed"}

        quote_id = api.create_quote([file_id]).json()["quote_id"]
        api.process()

        event = ws.receive_json()
        assert event["type"] == "quote.ready"
        assert event["quote_id"] == quote_id
        assert event["event_id"].startswith("evt_")


def test_failed_quote_is_pushed(api: Api, client: TestClient) -> None:
    file_id = analyzed(api, "bar_400x20x20mm.stl")
    with client.websocket_connect("/v1/notifications") as ws:
        ws.send_json({"type": "auth", "token": ALICE})
        ws.receive_json()
        api.create_quote([file_id])
        api.process()

        assert ws.receive_json()["type"] == "quote.failed"


def test_events_only_go_to_the_same_tenant(api: Api, client: TestClient) -> None:
    alice_file = analyzed(api, token=ALICE)
    bob_file = analyzed(api, token=BOB)
    with client.websocket_connect("/v1/notifications") as ws:
        ws.send_json({"type": "auth", "token": BOB})
        ws.receive_json()

        api.create_quote([alice_file], token=ALICE)
        api.process()
        bob_quote = api.create_quote([bob_file], token=BOB).json()["quote_id"]
        api.process()

        assert ws.receive_json()["quote_id"] == bob_quote  # alice's event never arrived


@pytest.mark.parametrize("first_message", [{"type": "auth", "token": "wrong"}, {"type": "hello"}])
def test_bad_auth_closes_the_socket(client: TestClient, first_message: dict[str, str]) -> None:
    with client.websocket_connect("/v1/notifications") as ws:
        ws.send_json(first_message)
        assert ws.receive_json()["type"] == "error"
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def test_other_site_origin_is_refused(client: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(
        "/v1/notifications", headers={"Origin": "https://evil.example.com"}
    ) as ws:
        ws.receive_json()


def test_client_origin_is_accepted(client: TestClient) -> None:
    with client.websocket_connect("/v1/notifications", headers={"Origin": "http://localhost:5173"}) as ws:
        ws.send_json({"type": "auth", "token": ALICE})
        assert ws.receive_json() == {"type": "subscribed"}


# ------------------------------------------------------------------ webhooks

SECRET = "whsec_test"


@pytest.mark.unit  # pure function, no app
def test_signature_round_trip() -> None:
    body = b'{"type":"quote.ready"}'
    header = sign(SECRET, body, 1_700_000_000)

    assert verify(SECRET, body, header, now=1_700_000_010)
    assert not verify(SECRET, b'{"type":"quote.failed"}', header, now=1_700_000_010)  # body changed
    assert not verify("other-secret", body, header, now=1_700_000_010)
    assert not verify(SECRET, body, header, now=1_700_000_000 + 301)  # too old: replay refused
    assert not verify(SECRET, body, "garbage", now=1_700_000_000)


class FakePartner:
    """Answers with the given statuses in order and records what it received."""

    def __init__(self, *statuses: int | Exception) -> None:
        self.statuses = list(statuses)
        self.received: list[tuple[bytes, dict[str, str]]] = []

    def __call__(self, url: str, body: bytes, headers: dict[str, str]) -> int:
        self.received.append((body, headers))
        status = self.statuses.pop(0)
        if isinstance(status, Exception):
            raise status
        return status


def dispatcher(partner: FakePartner, sleeps: list[float]) -> WebhookDispatcher:
    return WebhookDispatcher("https://partner.example/hooks", SECRET, sender=partner, sleep=sleeps.append, background=False)


def test_webhook_retries_with_backoff_until_success() -> None:
    partner, sleeps = FakePartner(503, OSError("reset"), 200), list[float]()
    send = dispatcher(partner, sleeps)

    send("acme", quote_event("ready", "quo_1"))

    assert len(partner.received) == 3
    assert sleeps == [1, 2]  # exponential backoff
    body, headers = partner.received[-1]
    assert verify(SECRET, body, headers[SIGNATURE_HEADER])
    payload: dict[str, Any] = json.loads(body)
    assert (payload["type"], payload["tenant_id"], payload["quote_id"]) == ("quote.ready", "acme", "quo_1")
    assert len({json.loads(b)["event_id"] for b, _ in partner.received}) == 1  # same event_id on every retry


def test_webhook_does_not_retry_a_4xx() -> None:
    partner, sleeps = FakePartner(400), list[float]()

    dispatcher(partner, sleeps)("acme", quote_event("ready", "quo_1"))

    assert len(partner.received) == 1


def test_webhook_gives_up_after_max_attempts() -> None:
    partner, sleeps = FakePartner(*[500] * 5), list[float]()

    dispatcher(partner, sleeps)("acme", quote_event("ready", "quo_1"))

    assert len(partner.received) == 5


def test_worker_events_reach_the_partner(api: Api, services: Services) -> None:
    partner = FakePartner(200)
    assert isinstance(services.notifier, LocalNotifier)
    services.notifier._extra_sinks.append(dispatcher(partner, []))
    file_id = analyzed(api)

    quote_id = api.create_quote([file_id]).json()["quote_id"]
    api.process()

    [(body, _)] = partner.received
    assert json.loads(body)["quote_id"] == quote_id

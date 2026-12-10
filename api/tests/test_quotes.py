"""Phase 4: POST /v1/quotes (202 + idempotency), the quote worker, and GET /v1/quotes/{id}."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.common import utcnow
from app.models import Analysis
from app.queues import InMemoryQueue
from app.services import Services
from app.workers import dfm_worker, quote_worker
from conftest import ALICE, BOB, CAROL, Api, LogCapture, auth


@pytest.fixture
def analyze_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    real = dfm_worker.analyze_file

    def counting(name: str, data: bytes) -> Analysis:
        calls.append(name)
        return real(name, data)

    monkeypatch.setattr(dfm_worker, "analyze_file", counting)
    return calls


def analyzed_sample(api: Api, sample: str = "cube_10mm.stl", token: str = ALICE) -> str:
    file_id = api.upload_sample(sample, token)
    api.process()
    return file_id


def quote_queue(services: Services) -> InMemoryQueue:
    assert isinstance(services.quote_queue, InMemoryQueue)
    return services.quote_queue


def test_quote_returns_202_then_ready(api: Api) -> None:
    file_id = analyzed_sample(api)

    created = api.create_quote([file_id])

    assert created.status_code == 202
    body = created.json()
    assert body["status"] == "processing"
    assert body["status_url"] == f"/v1/quotes/{body['quote_id']}"
    assert api.get_quote(body["quote_id"]).json()["status"] == "processing"

    api.process()

    quote = api.get_quote(body["quote_id"]).json()
    assert quote["status"] == "ready"
    assert quote["total_usd"] == 25.30  # 1 cm³ × $0.30 + $25 setup
    assert quote["unit_price_usd"] == 0.30
    assert quote["lead_time_days"] == 5
    assert quote["warnings"] == []
    assert quote["dfm_version"] == "dfm-v1"
    assert quote["is_fake"] is True and "FAKE" in quote["disclaimer"]
    valid_until = datetime.fromisoformat(quote["valid_until"])
    assert timedelta(days=6, hours=23) < valid_until - utcnow() <= timedelta(days=7)


def test_open_box_is_quoted_with_a_warning(api: Api) -> None:
    file_id = analyzed_sample(api, "open_box_10mm.stl")
    quote_id = api.create_quote([file_id]).json()["quote_id"]

    api.process()

    quote = api.get_quote(quote_id).json()
    assert quote["status"] == "ready"
    assert [(w["file_id"], w["code"]) for w in quote["warnings"]] == [(file_id, "NOT_WATERTIGHT")]


def test_too_large_part_gets_no_quote(api: Api) -> None:
    file_id = analyzed_sample(api, "bar_400x20x20mm.stl")
    quote_id = api.create_quote([file_id]).json()["quote_id"]

    api.process()

    quote = api.get_quote(quote_id).json()
    assert quote["status"] == "failed"
    assert quote["total_usd"] is None
    assert [w["code"] for w in quote["warnings"]] == ["EXCEEDS_BUILD_VOLUME"]
    assert "No quote" in quote["error"]


def test_requote_with_new_material_does_not_rerun_analysis(api: Api, analyze_calls: list[str], logs: LogCapture) -> None:
    file_id = analyzed_sample(api)
    first = api.create_quote([file_id], "PA12", 1).json()["quote_id"]
    second = api.create_quote([file_id], "RESIN", 30).json()["quote_id"]

    api.process()

    assert analyze_calls == ["cube_10mm.stl"]  # geometry ran once, for the upload
    assert api.get_quote(first).json()["total_usd"] == 25.30
    resin = api.get_quote(second).json()
    assert resin["total_usd"] == 38.50  # $25 + 30 × 1 cm³ × $0.45
    assert resin["lead_time_days"] == 4
    assert len(logs.messages("priced without touching geometry")) == 2


def test_quote_before_analysis_is_requeued_then_priced(api: Api, services: Services, logs: LogCapture) -> None:
    file_id = api.upload_sample("cube_10mm.stl")  # uploaded, not analyzed yet
    quote_id = api.create_quote([file_id]).json()["quote_id"]

    [message] = quote_queue(services).receive(ignore_delays=True)
    quote_worker.handle_message(message.body, services)  # price before the DFM worker has run

    assert api.get_quote(quote_id).json()["status"] == "processing"
    [requeued] = logs.messages("analysis not ready; quote re-queued")
    assert requeued["file_id"] == file_id
    assert len(quote_queue(services)) == 1

    api.process()

    assert api.get_quote(quote_id).json()["status"] == "ready"


def test_quote_fails_after_too_many_attempts(api: Api, services: Services, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(quote_worker, "QUOTE_MAX_ATTEMPTS", 3)
    file_id = api.upload_sample("cube_10mm.stl")
    quote_id = api.create_quote([file_id]).json()["quote_id"]

    for _ in range(3):  # never run the DFM worker
        [message] = quote_queue(services).receive(ignore_delays=True)
        quote_worker.handle_message(message.body, services)

    quote = api.get_quote(quote_id).json()
    assert quote["status"] == "failed"
    assert "Timed out" in quote["error"]


def test_file_not_uploaded_is_409(api: Api) -> None:
    file_id = api.register("cube_10mm.stl", b"x" * 100).json()["file_id"]

    assert api.create_quote([file_id]).status_code == 409


def test_failed_file_is_422(api: Api) -> None:
    created = api.register("broken.stl", b"garbage").json()
    api.upload(created, b"garbage")
    api.process()

    assert api.create_quote([created["file_id"]]).status_code == 422


def test_same_key_same_body_returns_the_first_quote(api: Api, services: Services) -> None:
    file_id = analyzed_sample(api)

    first = api.create_quote([file_id], key="key-retry-0001")
    retry = api.create_quote([file_id], key="key-retry-0001")

    assert first.status_code == retry.status_code == 202
    assert retry.json()["quote_id"] == first.json()["quote_id"]
    assert retry.headers["idempotent-replayed"] == "true"
    assert quote_queue(services).sent_count == 1  # priced once


def test_replay_reports_current_status(api: Api) -> None:
    file_id = analyzed_sample(api)
    api.create_quote([file_id], key="key-retry-0002")
    api.process()

    retry = api.create_quote([file_id], key="key-retry-0002")

    assert retry.json()["status"] == "ready"


def test_same_key_different_body_is_422(api: Api) -> None:
    file_id = analyzed_sample(api)
    api.create_quote([file_id], quantity=1, key="key-retry-0003")

    response = api.create_quote([file_id], quantity=2, key="key-retry-0003")

    assert response.status_code == 422
    assert "different request" in response.json()["detail"]


def test_keys_are_scoped_per_tenant(api: Api) -> None:
    alice_file = analyzed_sample(api, token=ALICE)
    bob_file = analyzed_sample(api, token=BOB)

    a = api.create_quote([alice_file], token=ALICE, key="shared-key-0001").json()["quote_id"]
    b = api.create_quote([bob_file], token=BOB, key="shared-key-0001").json()["quote_id"]

    assert a != b


def test_two_requests_at_once_create_one_quote(api: Api, services: Services) -> None:
    file_id = analyzed_sample(api)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: api.create_quote([file_id], key="key-race-00001"), range(8)))

    assert {r.status_code for r in results} == {202}
    assert len({r.json()["quote_id"] for r in results}) == 1
    assert quote_queue(services).sent_count == 1


def test_missing_idempotency_key_is_422(client: TestClient, api: Api) -> None:
    file_id = analyzed_sample(api)
    body = {"file_ids": [file_id], "material": "PA12", "process": "SLS", "quantity": 1}

    assert client.post("/v1/quotes", json=body, headers=auth(ALICE)).status_code == 422


@pytest.mark.parametrize(
    "changes",
    [{"process": "SLA"}, {"quantity": 0}, {"quantity": 1001}, {"material": "STEEL"}, {"file_ids": []}],
    ids=["wrong-process", "zero-quantity", "too-many", "unknown-material", "no-files"],
)
def test_invalid_quote_body_is_422(client: TestClient, api: Api, changes: dict[str, object]) -> None:
    file_id = analyzed_sample(api)
    body = {"file_ids": [file_id], "material": "PA12", "process": "SLS", "quantity": 1, **changes}

    response = client.post("/v1/quotes", json=body, headers={**auth(ALICE), "Idempotency-Key": "key-invalid-01"})

    assert response.status_code == 422


def test_other_tenant_gets_404_for_file_and_quote(api: Api) -> None:
    file_id = analyzed_sample(api, token=ALICE)
    quote_id = api.create_quote([file_id], token=ALICE).json()["quote_id"]

    assert api.create_quote([file_id], token=BOB).status_code == 404  # can't quote someone else's file
    assert api.get_quote(quote_id, token=BOB).status_code == 404
    assert api.get_quote(quote_id, token=CAROL).status_code == 200  # same tenant


def test_expired_quote_reports_expired(api: Api, services: Services) -> None:
    file_id = analyzed_sample(api)
    quote_id = api.create_quote([file_id]).json()["quote_id"]
    api.process()
    record = services.store.get_quote(quote_id)
    assert record is not None
    services.store.put_quote(record.model_copy(update={"valid_until": utcnow() - timedelta(seconds=1)}))

    assert api.get_quote(quote_id).json()["status"] == "expired"


def test_multi_file_quote_adds_lines(api: Api) -> None:
    cube = analyzed_sample(api)
    box = analyzed_sample(api, "open_box_10mm.stl")
    quote_id = api.create_quote([cube, box], quantity=2).json()["quote_id"]

    api.process()

    quote = api.get_quote(quote_id).json()
    assert [line["file_id"] for line in quote["lines"]] == [cube, box]
    assert quote["total_usd"] == pytest.approx(sum(line["quote"]["total_usd"] for line in quote["lines"]))


def test_file_that_fails_after_the_quote_request_fails_the_quote(api: Api) -> None:
    created = api.register("broken.stl", b"garbage").json()
    api.upload(created, b"garbage")  # uploaded, so POST /v1/quotes still accepts it
    quote_id = api.create_quote([created["file_id"]]).json()["quote_id"]

    api.process()  # the DFM worker fails the file, then the quote worker sees it

    quote = api.get_quote(quote_id).json()
    assert quote["status"] == "failed"
    assert "could not be analyzed" in quote["error"]
    assert quote["total_usd"] is None


def test_redelivered_message_for_a_finished_quote_is_ignored(api: Api, services: Services, logs: LogCapture) -> None:
    file_id = analyzed_sample(api)
    quote_id = api.create_quote([file_id]).json()["quote_id"]
    [message] = quote_queue(services).receive(ignore_delays=True)
    quote_worker.handle_message(message.body, services)
    first = api.get_quote(quote_id).json()

    quote_worker.handle_message(message.body, services)  # SQS delivers at least once

    assert api.get_quote(quote_id).json() == first
    assert len(logs.messages("quote already finished; duplicate message ignored")) == 1

"""End-to-end, local mode: the whole flow from "pick a file" to "quote ready", one step at a time.

Other tests check each rule on its own. This one walks the nine steps in order, checks the status
after each, and follows one correlation ID through the HTTP calls, both queue messages and every
worker log line. It uses the same code as `make run`: in-memory store and queues, the local
upload endpoint standing in for S3, and the local runner standing in for Lambda's SQS triggers.
"""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.common import sha256_hex
from app.local_runner import LocalRunner
from app.services import Services
from conftest import ALICE, LogCapture, auth, read_sample

CORRELATION_ID = "e2e-flow-0001"


def record_sends(monkeypatch: pytest.MonkeyPatch, services: Services) -> dict[str, list[dict[str, Any]]]:
    """Keep a copy of every message sent to the two queues (they are still delivered as usual)."""
    sent: dict[str, list[dict[str, Any]]] = {"file": [], "quote": []}
    for name, queue in (("file", services.file_queue), ("quote", services.quote_queue)):
        original = queue.send

        def send(message: dict[str, Any], delay_seconds: int = 0, _name: str = name, _original: Any = original) -> None:
            sent[_name].append(dict(message))
            _original(message, delay_seconds)

        monkeypatch.setattr(queue, "send", send)
    return sent


def test_whole_flow_from_register_to_ready_quote(
    client: TestClient, services: Services, logs: LogCapture, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = record_sends(monkeypatch, services)
    runner: LocalRunner = client.app.state.runner  # type: ignore[attr-defined]
    headers = {**auth(ALICE), "X-Correlation-ID": CORRELATION_ID}
    data = read_sample("cube_10mm.stl")

    def file_status(file_id: str) -> dict[str, Any]:
        body: dict[str, Any] = client.get(f"/v1/files/{file_id}", headers=auth(ALICE)).json()
        return body

    # 1-2. Register: only metadata goes to the API; it answers with a signed, size-limited upload form.
    registered = client.post(
        "/v1/files", json={"name": "cube_10mm.stl", "size_bytes": len(data), "content_type": "model/stl"}, headers=headers
    )
    assert registered.status_code == 201
    assert registered.headers["x-correlation-id"] == CORRELATION_ID
    created = registered.json()
    file_id = created["file_id"]
    assert file_status(file_id)["status"] == "awaiting_upload"

    # 3. Upload straight to storage (here: the local stand-in for S3).
    uploaded = client.post(created["upload_url"], data=created["upload_fields"], files={"file": ("cube_10mm.stl", data)})
    assert uploaded.status_code == 204

    # 4. The storage event marked the file uploaded and queued one analysis, carrying the request's ID.
    assert file_status(file_id)["status"] == "uploaded"
    assert sent["file"] == [{"type": "analyze_file", "file_id": file_id, "correlation_id": CORRELATION_ID}]

    # 5. The DFM worker measures the part once and stores the result by file hash + DFM version.
    runner.run_until_idle()
    analyzed = file_status(file_id)
    assert analyzed["status"] == "analyzed"
    assert analyzed["sha256"] == sha256_hex(data)
    assert analyzed["dfm_version"] == "dfm-v1"
    assert analyzed["analysis"]["warnings"] == []

    # 6. Ask for a quote: 202 at once, and one job on the quote queue with the same correlation ID.
    body = {"file_ids": [file_id], "material": "PA12", "process": "SLS", "quantity": 1}
    requested = client.post("/v1/quotes", json=body, headers={**headers, "Idempotency-Key": "e2e-key-0001"})
    assert requested.status_code == 202
    assert requested.headers["x-correlation-id"] == CORRELATION_ID
    quote_id = requested.json()["quote_id"]
    assert requested.json()["status"] == "processing"
    assert sent["quote"] == [{"type": "price_quote", "quote_id": quote_id, "correlation_id": CORRELATION_ID, "attempt": 1}]

    # 7-8. The quote worker prices it from the stored analysis and marks it ready.
    runner.run_until_idle()

    # 9. The client reads the result (this GET is also the polling fallback).
    quote = client.get(f"/v1/quotes/{quote_id}", headers=auth(ALICE)).json()
    assert quote["status"] == "ready"
    assert quote["total_usd"] == 25.30
    assert quote["lead_time_days"] == 5
    assert quote["warnings"] == []
    assert quote["dfm_version"] == "dfm-v1"
    assert quote["is_fake"] is True

    # The same correlation ID is on every step's log line: API, storage event, both workers.
    for message in ("file registered", "file uploaded; analysis queued", "file analyzed", "quote requested", "quote ready"):
        lines = logs.messages(message)
        assert lines, f"no log line {message!r}"
        assert {line["correlation_id"] for line in lines} == {CORRELATION_ID}, message

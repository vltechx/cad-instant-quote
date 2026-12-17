"""Phase 3: upload event → file queue → DFM worker → analysis store, keyed by SHA-256 + DFM version."""

import json
from typing import Any

import pytest

from app.config import DFM_VERSION
from app.models import Analysis
from app.queues import AnalyzeFileMessage, InMemoryQueue
from app.services import Services
from app.workers import dfm_worker
from app.workers.on_file_uploaded import handle_s3_event, s3_object_created_event
from app.workers.sqs_batch import process_sqs_batch
from conftest import Api, LogCapture, auth, read_sample


@pytest.fixture
def analyze_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Counts real geometry runs, so tests can prove the cache skipped them."""
    calls: list[str] = []
    real = dfm_worker.analyze_file

    def counting(name: str, data: bytes) -> Analysis:
        calls.append(name)
        return real(name, data)

    monkeypatch.setattr(dfm_worker, "analyze_file", counting)
    return calls


def test_upload_marks_file_uploaded_and_queues_analysis(api: Api, services: Services) -> None:
    file_id = api.upload_sample("cube_10mm.stl")

    assert api.get_file(file_id).json()["status"] == "uploaded"
    assert len(services.file_queue) == 1  # type: ignore[arg-type]


def test_worker_analyzes_cube(api: Api) -> None:
    file_id = api.upload_sample("cube_10mm.stl")

    api.process()

    body = api.get_file(file_id).json()
    assert body["status"] == "analyzed"
    assert body["dfm_version"] == "dfm-v3"
    assert len(body["sha256"]) == 64
    assert body["analysis"]["volume_mm3"] == 1000.0
    assert body["analysis"]["warnings"] == []


@pytest.mark.parametrize(
    ("sample", "code", "severity"),
    [("bar_400x20x20mm.stl", "EXCEEDS_BUILD_VOLUME", "error"), ("open_box_10mm.stl", "NOT_WATERTIGHT", "warning")],
)
def test_dfm_warnings_are_reported(api: Api, sample: str, code: str, severity: str) -> None:
    file_id = api.upload_sample(sample)

    api.process()

    body = api.get_file(file_id).json()
    assert body["status"] == "analyzed"  # a DFM error is a finding, not a processing failure
    assert [(w["code"], w["severity"]) for w in body["analysis"]["warnings"]] == [(code, severity)]


def test_unreadable_file_fails(api: Api) -> None:
    data = b"this is not an stl file"
    created = api.register("broken.stl", data).json()
    api.upload(created, data)

    api.process()

    body = api.get_file(created["file_id"]).json()
    assert body["status"] == "failed"
    assert "STL" in body["error"]
    assert body["analysis"] is None


def test_same_file_twice_is_analyzed_once(api: Api, services: Services, analyze_calls: list[str], logs: LogCapture) -> None:
    first = api.upload_sample("cube_10mm.stl")
    second = api.upload_sample("cube_10mm.stl")

    api.process()

    assert analyze_calls == ["cube_10mm.stl"]  # geometry ran once
    assert len(services.analyses) == 1  # type: ignore[arg-type]
    a, b = api.get_file(first).json(), api.get_file(second).json()
    assert a["status"] == b["status"] == "analyzed"
    assert a["sha256"] == b["sha256"]
    assert sorted(e["analysis_cache"] for e in logs.messages("file analyzed")) == ["hit", "miss"]


def test_new_dfm_version_does_not_reuse_old_results(
    api: Api, analyze_calls: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    first = api.upload_sample("cube_10mm.stl")
    api.process()

    monkeypatch.setattr(dfm_worker, "DFM_VERSION", DFM_VERSION + "-next")
    second = api.upload_sample("cube_10mm.stl")
    api.process()

    assert len(analyze_calls) == 2
    assert api.get_file(first).json()["dfm_version"] == DFM_VERSION
    assert api.get_file(second).json()["dfm_version"] == DFM_VERSION + "-next"


def test_duplicate_queue_message_is_ignored(api: Api, services: Services, analyze_calls: list[str]) -> None:
    file_id = api.upload_sample("cube_10mm.stl")
    record = services.store.get_file(file_id)
    assert record is not None
    services.file_queue.send(AnalyzeFileMessage(file_id=file_id, correlation_id="dup").model_dump())

    api.process()

    assert analyze_calls == ["cube_10mm.stl"]


def test_duplicate_s3_event_is_ignored(api: Api, services: Services) -> None:
    file_id = api.upload_sample("cube_10mm.stl")
    record = services.store.get_file(file_id)
    assert record is not None

    handle_s3_event(s3_object_created_event("local", record.s3_key, record.size_bytes), services)

    assert services.file_queue.sent_count == 1  # type: ignore[attr-defined]


def test_event_for_unknown_key_is_ignored(services: Services) -> None:
    handle_s3_event(s3_object_created_event("local", "acme/fil_nope/x.stl", 1), services)
    handle_s3_event(s3_object_created_event("local", "not-a-file-key", 1), services)

    assert services.file_queue.sent_count == 0  # type: ignore[attr-defined]


def test_s3_event_keys_are_url_decoded(api: Api, services: Services) -> None:
    data = read_sample("cube_10mm.stl")
    created = api.register("my part.stl", data).json()  # stored as my_part.stl, so no decoding surprise
    key = created["upload_fields"]["key"]
    services.storage.put_bytes(key, data)  # type: ignore[attr-defined]

    handle_s3_event(s3_object_created_event("bucket", key.replace("/", "%2F"), len(data)), services)

    assert api.get_file(created["file_id"]).json()["status"] == "uploaded"


def test_worker_logs_carry_the_request_correlation_id(api: Api, logs: LogCapture) -> None:
    data = read_sample("cube_10mm.stl")
    body = {"name": "cube_10mm.stl", "size_bytes": len(data), "content_type": "model/stl"}
    created = api.client.post("/v1/files", json=body, headers={**auth("dev-acme-alice"), "X-Correlation-ID": "corr-42"}).json()
    api.upload(created, data)

    api.process()

    [analyzed] = logs.messages("file analyzed")
    assert analyzed["correlation_id"] == "corr-42"
    assert analyzed["file_id"] == created["file_id"]


def test_failing_message_goes_to_dead_letters(api: Api, services: Services, monkeypatch: pytest.MonkeyPatch) -> None:
    file_id = api.upload_sample("cube_10mm.stl")

    def broken(key: str) -> bytes:
        raise ConnectionError("storage is down")

    monkeypatch.setattr(services.storage, "get_bytes", broken)
    api.process()

    queue = services.file_queue
    assert isinstance(queue, InMemoryQueue)
    assert [m["file_id"] for m in queue.dead_letters] == [file_id]


def test_sqs_batch_reports_only_failed_messages() -> None:
    def handle(message: dict[str, Any]) -> None:
        if message["n"] == 2:
            raise ValueError("boom")

    event = {"Records": [{"messageId": f"m{n}", "body": json.dumps({"n": n})} for n in (1, 2, 3)]}

    assert process_sqs_batch(event, handle) == {"batchItemFailures": [{"itemIdentifier": "m2"}]}

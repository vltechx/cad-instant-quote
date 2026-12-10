"""File queue → analysis store. Runs once per file, usually before anyone asks for a price.

1. Download the file and hash it (SHA-256).
2. Look up (sha256, DFM_VERSION) in the analysis store. A hit means an identical file was already
   analyzed with the same checks: reuse it and skip the geometry work.
3. Otherwise measure the geometry and run the DFM checks (app/analysis.py), and save the result.
4. Mark the file `analyzed` (or `failed` if it can't be read as a mesh).

SQS delivers "at least once", so a message can arrive twice. A file that is already analyzed or
failed is skipped, which makes the worker safe to run again.
"""

import logging
import time
from typing import Any

from app.analysis import InvalidMeshError, analyze_stl
from app.common import sha256_hex, utcnow
from app.config import DFM_VERSION
from app.logs import correlation_context
from app.models import Analysis, FileRecord, FileStatus
from app.queues import AnalyzeFileMessage
from app.services import Services, lambda_services
from app.workers.sqs_batch import process_sqs_batch

log = logging.getLogger(__name__)


STEP_EXTENSIONS = (".step", ".stp")


def analyze_file(name: str, data: bytes) -> Analysis:
    """Pick the analyzer for the file type. Raises InvalidMeshError for unreadable files."""
    if name.lower().endswith(STEP_EXTENSIONS):
        from app.step_analysis import analyze_step_bytes  # loads Open CASCADE only when needed

        return analyze_step_bytes(data)
    return analyze_stl(data)


def _save_status(services: Services, record: FileRecord, status: FileStatus, **changes: Any) -> FileRecord:
    updated = record.model_copy(update={"status": status, "updated_at": utcnow(), **changes})
    services.store.put_file(updated)
    return updated


def _get_or_compute(services: Services, record: FileRecord, data: bytes) -> tuple[str, Analysis, str]:
    """(sha256, analysis, "hit" or "miss"). Only a miss runs the geometry code."""
    sha = sha256_hex(data)
    cached = services.analyses.get(sha, DFM_VERSION)
    if cached is not None:
        return sha, cached, "hit"
    analysis = analyze_file(record.name, data)
    services.analyses.put(sha, DFM_VERSION, analysis)
    return sha, analysis, "miss"


def handle_message(message: dict[str, Any], services: Services) -> None:
    msg = AnalyzeFileMessage.model_validate(message)
    with correlation_context(msg.correlation_id):
        record = services.store.get_file(msg.file_id)
        if record is None:
            log.warning("file record missing; message dropped", extra={"file_id": msg.file_id})
            return
        if record.status in ("analyzed", "failed"):
            log.info("file already processed; duplicate message ignored", extra={"file_id": record.file_id})
            return

        record = _save_status(services, record, "analyzing")
        started = time.perf_counter()
        data = services.storage.get_bytes(record.s3_key)
        try:
            sha, analysis, cache = _get_or_compute(services, record, data)
        except InvalidMeshError as exc:
            _save_status(services, record, "failed", error=str(exc))
            log.info("file could not be analyzed", extra={"file_id": record.file_id, "status": "failed"})
            return

        _save_status(services, record, "analyzed", sha256=sha, dfm_version=DFM_VERSION, error=None)
        log.info(
            "file analyzed",
            extra={
                "file_id": record.file_id,
                "status": "analyzed",
                "sha256": sha,
                "dfm_version": DFM_VERSION,
                "analysis_cache": cache,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )


def lambda_handler(event: dict[str, Any], context: object) -> dict[str, list[dict[str, str]]]:
    """Lambda entry point (SQS trigger): handler "app.workers.dfm_worker.lambda_handler"."""
    services = lambda_services()
    return process_sqs_batch(event, lambda message: handle_message(message, services))

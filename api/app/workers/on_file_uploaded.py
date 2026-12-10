"""S3 "object created" event → mark the file `uploaded` and queue it for analysis.

In aws mode S3 invokes this Lambda directly when a file lands in the bucket. Locally the upload
endpoint calls `handle_s3_event` with the same event shape. The file is found from its key
({tenant_id}/{file_id}/{name}), never by scanning records.

It is deliberately tiny: the status flips to `uploaded` straight away (so the client sees progress),
and the slow geometry work goes on the file queue, where SQS buffers bursts and keeps failures in a DLQ.
"""

import logging
from typing import Any
from urllib.parse import unquote_plus

from app.common import utcnow
from app.logs import correlation_context
from app.queues import AnalyzeFileMessage
from app.services import Services, lambda_services
from app.storage import file_id_from_key

log = logging.getLogger(__name__)


def s3_object_created_event(bucket: str, key: str, size: int) -> dict[str, Any]:
    """The minimal shape of an S3 event notification (used by the local upload endpoint and tests)."""
    return {"Records": [{"eventName": "ObjectCreated:Post", "s3": {"bucket": {"name": bucket}, "object": {"key": key, "size": size}}}]}


def handle_s3_event(event: dict[str, Any], services: Services) -> None:
    for record in event.get("Records", []):
        if not str(record.get("eventName", "")).startswith("ObjectCreated"):
            continue
        key = unquote_plus(record["s3"]["object"]["key"])  # S3 URL-encodes keys in events
        mark_uploaded(services, key)


def mark_uploaded(services: Services, key: str) -> None:
    file_id = file_id_from_key(key)
    record = services.store.get_file(file_id) if file_id else None
    if record is None or record.s3_key != key:
        log.warning("object created for an unknown key; ignored")  # the key itself is not logged: it holds a file name
        return

    with correlation_context(record.correlation_id):
        if record.status != "awaiting_upload":
            log.info("duplicate upload event ignored", extra={"file_id": record.file_id, "status": record.status})
            return  # S3 events can arrive more than once
        services.store.put_file(record.model_copy(update={"status": "uploaded", "updated_at": utcnow()}))
        message = AnalyzeFileMessage(file_id=record.file_id, correlation_id=record.correlation_id)
        services.file_queue.send(message.model_dump())
        log.info("file uploaded; analysis queued", extra={"file_id": record.file_id, "tenant_id": record.tenant_id, "status": "uploaded"})


def lambda_handler(event: dict[str, Any], context: object) -> None:
    """Lambda entry point: handler "app.workers.on_file_uploaded.lambda_handler"."""
    handle_s3_event(event, lambda_services())

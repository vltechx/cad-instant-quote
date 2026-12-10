"""Shared Lambda glue for SQS-triggered workers.

Lambda receives up to N SQS messages per call. If one fails we report only that one back
("partial batch response"), so SQS retries it alone and the others are not processed twice.
After maxReceiveCount failures SQS moves it to the dead-letter queue.
"""

import json
import logging
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)

MessageHandler = Callable[[dict[str, Any]], None]


def process_sqs_batch(event: dict[str, Any], handle: MessageHandler) -> dict[str, list[dict[str, str]]]:
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        try:
            handle(json.loads(record["body"]))
        except Exception:
            log.exception("message failed; SQS will retry it", extra={"queue": record.get("eventSourceARN", "")})
            failures.append({"itemIdentifier": record["messageId"]})
    return {"batchItemFailures": failures}

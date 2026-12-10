"""Quote queue → priced quote. Runs once per quote and never touches geometry.

It only reads the analysis store. If a file's analysis isn't there yet (the user clicked "Get quote"
while the DFM worker was still busy), the message goes back on the queue with a short delay.
After QUOTE_MAX_ATTEMPTS the quote fails rather than waiting forever.

Because geometry and pricing only meet in the analysis store, re-quoting the same part with a new
material or quantity is just arithmetic: no download, no mesh parsing.
"""

import logging
import time
from datetime import timedelta
from typing import Any

from app.analysis import has_errors
from app.common import utcnow
from app.config import QUOTE_MAX_ATTEMPTS, QUOTE_RETRY_DELAY_SECONDS, QUOTE_VALID_DAYS
from app.logs import correlation_context
from app.notifications import quote_event
from app.models import Analysis, DfmWarning, FileRecord, FileWarning, QuoteLine, QuoteRecord
from app.pricing import quote_part
from app.queues import PriceQuoteMessage
from app.services import Services, lambda_services
from app.workers.sqs_batch import process_sqs_batch

log = logging.getLogger(__name__)

Analyzed = list[tuple[FileRecord, Analysis]]


class NotReady(Exception):
    """At least one file has no analysis yet."""


class CannotQuote(Exception):
    """At least one file can never be quoted (missing or failed)."""


def _load_analyses(services: Services, quote: QuoteRecord) -> Analyzed:
    pairs: Analyzed = []
    for file_id in quote.file_ids:
        record = services.store.get_file(file_id)
        if record is None or record.status == "failed":
            raise CannotQuote(f"File {file_id} could not be analyzed.")
        analysis = None
        if record.status == "analyzed" and record.sha256 and record.dfm_version:
            analysis = services.analyses.get(record.sha256, record.dfm_version)
        if analysis is None:
            raise NotReady(file_id)
        pairs.append((record, analysis))
    return pairs


def _tag_warnings(pairs: Analyzed) -> list[FileWarning]:
    return [FileWarning(file_id=f.file_id, **w.model_dump()) for f, a in pairs for w in a.warnings]


def _dfm_versions(pairs: Analyzed) -> str:
    return ",".join(sorted({f.dfm_version for f, _ in pairs if f.dfm_version}))


def _price(quote: QuoteRecord, pairs: Analyzed) -> QuoteRecord:
    lines = [
        QuoteLine(file_id=f.file_id, file_name=f.name, quote=quote_part(a.volume_mm3, quote.material, quote.quantity))
        for f, a in pairs
    ]
    now = utcnow()
    return quote.model_copy(
        update={
            "status": "ready",
            "lines": lines,
            "unit_price_usd": round(sum(line.quote.unit_price_usd for line in lines), 2),
            "total_usd": round(sum(line.quote.total_usd for line in lines), 2),
            "lead_time_days": max(line.quote.lead_time_days for line in lines),
            "warnings": _tag_warnings(pairs),
            "dfm_version": _dfm_versions(pairs),
            "valid_until": now + timedelta(days=QUOTE_VALID_DAYS),
        }
    )


def _finish(services: Services, quote: QuoteRecord) -> None:
    """Save the final state, then tell the client (WebSocket) and any partner (webhook)."""
    services.store.put_quote(quote)
    log.info(f"quote {quote.status}", extra={"quote_id": quote.quote_id, "status": quote.status, "dfm_version": quote.dfm_version})
    services.notifier.publish(quote.tenant_id, quote_event(quote.status, quote.quote_id))


def _retry_later(services: Services, quote: QuoteRecord, msg: PriceQuoteMessage, waiting_for: str) -> None:
    if msg.attempt >= QUOTE_MAX_ATTEMPTS:
        _finish(services, quote.model_copy(update={"status": "failed", "error": "Timed out waiting for the part analysis."}))
        return
    services.store.put_quote(quote.model_copy(update={"attempts": msg.attempt}))
    services.quote_queue.send(msg.model_copy(update={"attempt": msg.attempt + 1}).model_dump(), delay_seconds=QUOTE_RETRY_DELAY_SECONDS)
    log.info("analysis not ready; quote re-queued", extra={"quote_id": quote.quote_id, "file_id": waiting_for, "attempt": msg.attempt})


def price_quote(services: Services, quote: QuoteRecord, msg: PriceQuoteMessage) -> None:
    started = time.perf_counter()
    try:
        pairs = _load_analyses(services, quote)
    except NotReady as exc:
        _retry_later(services, quote, msg, waiting_for=str(exc))
        return
    except CannotQuote as exc:
        _finish(services, quote.model_copy(update={"status": "failed", "error": str(exc)}))
        return

    warnings = _tag_warnings(pairs)
    if has_errors([DfmWarning(**w.model_dump(exclude={"file_id"})) for w in warnings]):
        failed = {"status": "failed", "warnings": warnings, "dfm_version": _dfm_versions(pairs)}
        _finish(services, quote.model_copy(update={**failed, "error": "A part cannot be made as-is (see the DFM errors). No quote."}))
        return
    _finish(services, _price(quote, pairs))
    log.info("priced without touching geometry", extra={"quote_id": quote.quote_id, "duration_ms": round((time.perf_counter() - started) * 1000, 2)})


def handle_message(message: dict[str, Any], services: Services) -> None:
    msg = PriceQuoteMessage.model_validate(message)
    with correlation_context(msg.correlation_id):
        quote = services.store.get_quote(msg.quote_id)
        if quote is None:
            log.warning("quote record missing; message dropped", extra={"quote_id": msg.quote_id})
            return
        if quote.status != "processing":
            log.info("quote already finished; duplicate message ignored", extra={"quote_id": quote.quote_id})
            return
        price_quote(services, quote, msg)


def lambda_handler(event: dict[str, Any], context: object) -> dict[str, list[dict[str, str]]]:
    """Lambda entry point (SQS trigger): handler "app.workers.quote_worker.lambda_handler"."""
    services = lambda_services()
    return process_sqs_batch(event, lambda message: handle_message(message, services))

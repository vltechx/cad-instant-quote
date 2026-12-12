"""/v1/quotes: ask for a price (202, priced in the background) and read the result.

Idempotency: a client that times out and retries must not create a second quote. Every
POST carries an `Idempotency-Key` (a UUID made per click). We store
(tenant_id, key) → (hash of the body, quote_id) for 24 hours with an atomic "insert if absent":
- same key, same body → the first quote again (nothing new is created or queued);
- same key, different body → 422, because the client is reusing a key by mistake.
"""

import logging
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Response

from app.auth import Caller, CallerDep
from app.common import canonical_hash, new_id, utcnow
from app.config import IDEMPOTENCY_TTL_SECONDS, QUOTE_RETENTION_DAYS
from app.files import NOT_FOUND, IdPath, get_owned_file
from app.limits import enforce_daily_limit
from app.logs import correlation_id_var
from app.models import CreateQuoteRequest, CreateQuoteResponse, FileRecord, IdempotencyRecord, QuoteRecord, QuoteResponse
from app.pricing import DISCLAIMER
from app.queues import PriceQuoteMessage
from app.services import Services, get_services
from app.store import Store

log = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/quotes", tags=["quotes"])
ServicesDep = Annotated[Services, Depends(get_services)]
IdempotencyKey = Annotated[
    str,
    Header(alias="Idempotency-Key", min_length=8, max_length=128, description="A new UUID per user action, reused on retries."),
]


def status_url(quote_id: str) -> str:
    return f"/v1/quotes/{quote_id}"


def get_owned_quote(store: Store, quote_id: str, caller: Caller) -> QuoteRecord:
    record = store.get_quote(quote_id)
    if record is None or record.tenant_id != caller.tenant_id:
        raise HTTPException(status_code=404, detail="Quote not found.")
    return record


def _check_files_ready(files: list[FileRecord]) -> None:
    for record in files:
        if record.status == "awaiting_upload":
            raise HTTPException(status_code=409, detail=f"File {record.file_id} has not been uploaded yet.")
        if record.status == "failed":
            raise HTTPException(status_code=422, detail=f"File {record.file_id} could not be analyzed: {record.error}")


def _replay(store: Store, existing: IdempotencyRecord, request_hash: str, response: Response) -> CreateQuoteResponse:
    if existing.request_hash != request_hash:
        raise HTTPException(status_code=422, detail="This Idempotency-Key was already used with a different request.")
    quote = store.get_quote(existing.quote_id)
    response.headers["Idempotent-Replayed"] = "true"
    log.info("idempotent replay; returning the first quote", extra={"quote_id": existing.quote_id})
    status = quote.to_response(utcnow()).status if quote else "processing"
    return CreateQuoteResponse(quote_id=existing.quote_id, status=status, status_url=status_url(existing.quote_id))


@router.post(
    "",
    status_code=202,
    responses={
        **NOT_FOUND,
        409: {"description": "A file has not been uploaded yet."},
        422: {"description": "Invalid body, a failed file, or an Idempotency-Key reused with a different body."},
        429: {"description": "Daily quote limit reached for this tenant. Retry-After says when it resets."},
    },
)
def create_quote(
    body: CreateQuoteRequest,
    idempotency_key: IdempotencyKey,
    caller: CallerDep,
    services: ServicesDep,
    response: Response,
) -> CreateQuoteResponse:
    """Queue a FAKE quote. Returns at once; poll status_url (or listen for quote.ready) for the price."""
    store = services.store
    files = [get_owned_file(store, file_id, caller) for file_id in body.file_ids]
    _check_files_ready(files)

    now = utcnow()
    request_hash = canonical_hash(body.model_dump(mode="json"))
    earlier = store.find_idempotency_key(caller.tenant_id, idempotency_key, now)
    if earlier is not None:  # a retry: replay it before counting, so retries never use up the daily limit
        return _replay(store, earlier, request_hash, response)
    enforce_daily_limit(services.usage, services.settings, caller.tenant_id, "quotes", now)

    quote_id = new_id("quo")
    claim = IdempotencyRecord(
        tenant_id=caller.tenant_id,
        key=idempotency_key,
        request_hash=request_hash,
        quote_id=quote_id,
        expires_at=now + timedelta(seconds=IDEMPOTENCY_TTL_SECONDS),
    )
    existing = store.claim_idempotency_key(claim, now)
    if existing is not None:  # another request with this key won the race since the check above
        return _replay(store, existing, request_hash, response)

    store.put_quote(
        QuoteRecord(
            quote_id=quote_id,
            status="processing",
            file_ids=body.file_ids,
            material=body.material,
            process=body.process,
            quantity=body.quantity,
            created_at=now,
            disclaimer=DISCLAIMER,
            tenant_id=caller.tenant_id,
            user_id=caller.user_id,
            correlation_id=correlation_id_var.get(),
            expires_at=now + timedelta(days=QUOTE_RETENTION_DAYS),
        )
    )
    services.quote_queue.send(PriceQuoteMessage(quote_id=quote_id, correlation_id=correlation_id_var.get()).model_dump())
    log.info("quote requested", extra={"quote_id": quote_id, "tenant_id": caller.tenant_id, "status": "processing"})
    return CreateQuoteResponse(quote_id=quote_id, status="processing", status_url=status_url(quote_id))


@router.get("/{quote_id}", responses={404: {"description": "No such quote, or it belongs to another tenant."}})
def get_quote(quote_id: IdPath, caller: CallerDep, services: ServicesDep) -> QuoteResponse:
    """Status of a quote, with the FAKE price, lead time and DFM warnings once ready. Also the polling fallback."""
    return get_owned_quote(services.store, quote_id, caller).to_response(utcnow())

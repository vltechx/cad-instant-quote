"""/v1/files: register a file (get an upload link) and read its status and analysis."""

import logging
import math
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path

from app.auth import Caller, CallerDep
from app.common import new_id, utcnow
from app.config import MAX_UPLOAD_BYTES, UPLOAD_URL_TTL_SECONDS
from app.limits import enforce_daily_limit
from app.logs import correlation_id_var
from app.models import MAX_ID_LENGTH, CreateFileRequest, CreateFileResponse, FileRecord, FileResponse
from app.services import Services, get_services
from app.storage import storage_key
from app.store import Store

log = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/files", tags=["files"])
ServicesDep = Annotated[Services, Depends(get_services)]
# An ID in the URL. Over-long IDs get 422 here instead of reaching DynamoDB (which would answer 500).
IdPath = Annotated[str, Path(max_length=MAX_ID_LENGTH)]

STL_EXTENSIONS = (".stl",)
STEP_EXTENSIONS = (".step", ".stp")  # only when build123d is installed (STEP_ENABLED)

NOT_FOUND: dict[int | str, dict[str, Any]] = {404: {"description": "No such file, or it belongs to another tenant (same answer, on purpose)."}}


def allowed_extensions(step_enabled: bool) -> tuple[str, ...]:
    return STL_EXTENSIONS + (STEP_EXTENSIONS if step_enabled else ())


def get_owned_file(store: Store, file_id: str, caller: Caller) -> FileRecord:
    """The file, if it belongs to the caller's tenant. Otherwise 404, never 403, so IDs can't be probed."""
    record = store.get_file(file_id)
    if record is None or record.tenant_id != caller.tenant_id:
        raise HTTPException(status_code=404, detail="File not found.")
    return record


def too_large_message(size_bytes: int) -> str:
    """The size is rounded up, so a file just over the limit never reads as "25.0 MB"."""
    megabytes = math.ceil(size_bytes / (1024 * 1024) * 10) / 10
    return f"File is too large: {megabytes:.1f} MB. The limit is {MAX_UPLOAD_BYTES // (1024 * 1024)} MB."


def _check_upload_request(body: CreateFileRequest, step_enabled: bool) -> None:
    allowed = allowed_extensions(step_enabled)
    if not body.name.lower().endswith(allowed):
        raise HTTPException(status_code=400, detail=f"Unsupported file type. Allowed: {', '.join(allowed)}.")
    if body.size_bytes > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail=too_large_message(body.size_bytes))


@router.post(
    "",
    status_code=201,
    responses={
        400: {"description": "Unsupported file type, or too large."},
        401: {"description": "No valid token."},
        429: {"description": "Daily file limit reached for this tenant. Retry-After says when it resets."},
    },
)
def register_file(body: CreateFileRequest, caller: CallerDep, services: ServicesDep) -> CreateFileResponse:
    """Save a file record and return a pre-signed upload link (valid 15 minutes) for exactly one key."""
    _check_upload_request(body, services.settings.step_enabled)
    now = utcnow()
    enforce_daily_limit(services.usage, services.settings, caller.tenant_id, "files", now)
    file_id = new_id("fil")
    record = FileRecord(
        file_id=file_id,
        tenant_id=caller.tenant_id,
        user_id=caller.user_id,
        name=body.name,
        size_bytes=body.size_bytes,
        content_type=body.content_type,
        s3_key=storage_key(caller.tenant_id, file_id, body.name),
        status="awaiting_upload",
        created_at=now,
        updated_at=now,
        correlation_id=correlation_id_var.get(),  # workers log this ID too
    )
    services.store.put_file(record)
    target = services.storage.presign_upload(record.s3_key, body.content_type, body.size_bytes, UPLOAD_URL_TTL_SECONDS)
    log.info("file registered", extra={"file_id": file_id, "tenant_id": caller.tenant_id, "status": record.status})
    return CreateFileResponse(
        file_id=file_id,
        status=record.status,
        upload_url=target.url,
        upload_fields=target.fields,
        expires_at=target.expires_at,
    )


@router.get("/{file_id}", responses=NOT_FOUND)
def get_file(file_id: IdPath, caller: CallerDep, services: ServicesDep) -> FileResponse:
    """Status of a file, plus its measurements and DFM warnings once analyzed."""
    record = get_owned_file(services.store, file_id, caller)
    analysis = None
    if record.status == "analyzed" and record.sha256 and record.dfm_version:
        analysis = services.analyses.get(record.sha256, record.dfm_version)
    return record.to_response(analysis)

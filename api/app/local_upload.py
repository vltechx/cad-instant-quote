"""LOCAL ONLY: a stand-in for S3's pre-signed POST endpoint. Not mounted in aws mode.

The client posts the signed form fields plus the file here, exactly as it would post to S3.
Like S3 it answers 204 with no body, 403 for a bad or expired signature and 400 for a size outside
the declared range.
"""

import logging

from fastapi import APIRouter, HTTPException, Request, Response
from starlette.datastructures import UploadFile  # what request.form() returns (FastAPI's UploadFile subclasses it)

from app.services import LOCAL_UPLOAD_PATH, Services
from app.storage import LocalStorage, UploadRejected
from app.workers.on_file_uploaded import handle_s3_event, s3_object_created_event

log = logging.getLogger(__name__)

router = APIRouter(tags=["local only"])


@router.post(LOCAL_UPLOAD_PATH, status_code=204, response_class=Response)
async def local_upload(request: Request) -> Response:
    """LOCAL ONLY. Mimics an S3 pre-signed POST upload. In aws mode the client posts to S3 instead."""
    services: Services = request.app.state.services
    storage = services.storage
    if not isinstance(storage, LocalStorage):
        raise HTTPException(status_code=404, detail="Not found.")

    form = await request.form()
    upload = form.get("file")
    if not isinstance(upload, UploadFile):
        raise HTTPException(status_code=400, detail="Missing form field `file`.")
    fields = {name: value for name, value in form.items() if isinstance(value, str)}
    data = await upload.read()

    try:
        key = storage.accept_upload(fields, data)
    except UploadRejected as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc

    log.info("local upload stored", extra={"event": "object_created"})
    # In aws mode S3 sends this event to the on_file_uploaded Lambda; locally we call it ourselves.
    handle_s3_event(s3_object_created_event("local", key, len(data)), services)
    return Response(status_code=204)

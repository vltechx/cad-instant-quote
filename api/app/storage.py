"""File storage: hand out upload links, and read files back for analysis.

In aws mode this is S3 with a pre-signed POST (`S3Storage`, phase 6). In local mode `LocalStorage`
plays the same role: it signs the upload form with HMAC, and the local-only endpoint
`POST /local/uploads` checks the signature, expiry, content type and size, just as S3 would.
Either way the API's job ends at "here is where to upload"; the bytes never pass through /v1.
"""

import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Protocol

from app.common import utcnow

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

_UNSAFE_CHARS = re.compile(r"[^A-Za-z0-9._-]+")


def safe_file_name(name: str) -> str:
    """Last path part only, with anything unusual replaced, so it is a harmless S3 key segment."""
    base = PurePosixPath(name.replace("\\", "/")).name
    return _UNSAFE_CHARS.sub("_", base)[-100:] or "file"


def storage_key(tenant_id: str, file_id: str, name: str) -> str:
    """{tenant_id}/{file_id}/{name}: one prefix per tenant, and the file ID is readable from the key."""
    return f"{tenant_id}/{file_id}/{safe_file_name(name)}"


def file_id_from_key(key: str) -> str | None:
    parts = key.split("/")
    return parts[1] if len(parts) == 3 else None


@dataclass(frozen=True)
class UploadTarget:
    url: str
    fields: dict[str, str]
    expires_at: datetime


class BlobStorage(Protocol):
    def presign_upload(self, key: str, content_type: str, max_bytes: int, expires_in: int) -> UploadTarget: ...
    def get_bytes(self, key: str) -> bytes: ...


class UploadRejected(Exception):
    """The local upload broke one of the signed rules. `status` mirrors what S3 would answer."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode()


class LocalStorage:
    """LOCAL ONLY. Keeps files in memory and mimics S3's pre-signed POST rules."""

    def __init__(self, upload_url: str, secret: bytes | None = None) -> None:
        self._upload_url = upload_url
        self._secret = secret or secrets.token_bytes(32)  # new each start: old links stop working
        self._lock = threading.Lock()
        self._blobs: dict[str, bytes] = {}

    def _sign(self, policy: str) -> str:
        return hmac.new(self._secret, policy.encode(), hashlib.sha256).hexdigest()

    def presign_upload(self, key: str, content_type: str, max_bytes: int, expires_in: int) -> UploadTarget:
        expires_at = utcnow() + timedelta(seconds=expires_in)
        rules = {"key": key, "content_type": content_type, "max_bytes": max_bytes, "expires": expires_at.timestamp()}
        policy = _b64(json.dumps(rules).encode())
        fields = {"key": key, "Content-Type": content_type, "policy": policy, "signature": self._sign(policy)}
        return UploadTarget(url=self._upload_url, fields=fields, expires_at=expires_at)

    def accept_upload(self, fields: dict[str, str], data: bytes) -> str:
        """Check a submitted upload form against its signed policy, then store the bytes. Returns the key."""
        policy = fields.get("policy", "")
        if not hmac.compare_digest(self._sign(policy), fields.get("signature", "")):
            raise UploadRejected(403, "Invalid upload signature.")
        rules = json.loads(base64.urlsafe_b64decode(policy))
        if utcnow().timestamp() > rules["expires"]:
            raise UploadRejected(403, "The upload link has expired.")
        if fields.get("key") != rules["key"] or fields.get("Content-Type") != rules["content_type"]:
            raise UploadRejected(403, "Form fields do not match the signed policy.")
        if not 1 <= len(data) <= rules["max_bytes"]:
            raise UploadRejected(400, f"File size must be between 1 and {rules['max_bytes']} bytes (content-length-range).")
        self.put_bytes(rules["key"], data)
        return str(rules["key"])

    def put_bytes(self, key: str, data: bytes) -> None:
        with self._lock:
            self._blobs[key] = data

    def get_bytes(self, key: str) -> bytes:
        with self._lock:
            return self._blobs[key]


class S3Storage:
    """aws mode. A private bucket; clients upload with a pre-signed POST and never get read access."""

    def __init__(self, bucket: str, client: "S3Client") -> None:
        self._bucket = bucket
        self._client = client

    def presign_upload(self, key: str, content_type: str, max_bytes: int, expires_in: int) -> UploadTarget:
        """A signed form for exactly this key. S3 itself refuses a different key, a different
        Content-Type, an expired form, or a body outside 1..max_bytes (content-length-range)."""
        expires_at = utcnow() + timedelta(seconds=expires_in)
        post = self._client.generate_presigned_post(
            Bucket=self._bucket,
            Key=key,
            Fields={"Content-Type": content_type},
            Conditions=[{"Content-Type": content_type}, ["content-length-range", 1, max_bytes]],
            ExpiresIn=expires_in,
        )
        return UploadTarget(url=post["url"], fields=post["fields"], expires_at=expires_at)

    def get_bytes(self, key: str) -> bytes:
        return self._client.get_object(Bucket=self._bucket, Key=key)["Body"].read()

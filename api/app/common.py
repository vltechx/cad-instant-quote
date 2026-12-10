"""Small helpers shared by the API and the workers."""

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any


def utcnow() -> datetime:
    """Timezone-aware UTC time. Always use this, never naive datetime.now()."""
    return datetime.now(UTC)


def new_id(prefix: str) -> str:
    """Random, unguessable ID with a readable type prefix, e.g. "fil_3f2a...". Like Stripe's IDs."""
    return f"{prefix}_{uuid.uuid4().hex}"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_hash(payload: dict[str, Any]) -> str:
    """Hash of a JSON payload that ignores key order and spacing (used for idempotency checks)."""
    return sha256_hex(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())

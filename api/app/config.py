"""Settings read from environment variables, plus fixed limits.

Node analogy: a typed wrapper around `process.env`, read once at startup. SAM sets these variables
on each Lambda (phase 7); locally the defaults below are enough.
"""

import importlib.util
import os
from dataclasses import dataclass
from typing import Literal

AppMode = Literal["local", "aws"]

DFM_VERSION = "dfm-v3"  # bump when the DFM checks change, so old analyses are not reused
MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB: a binary STL of ~520k triangles. Mirrored in client/src/api/types.ts
UPLOAD_URL_TTL_SECONDS = 15 * 60  # pre-signed upload link lifetime
QUOTE_VALID_DAYS = 7  # a ready quote's price is honoured for this long
QUOTE_RETENTION_DAYS = 30  # DynamoDB TTL deletes quote records after this
FILE_RETENTION_DAYS = 30  # DynamoDB TTL deletes file records this long after registration
IDEMPOTENCY_TTL_SECONDS = 24 * 60 * 60
QUOTE_RETRY_DELAY_SECONDS = 2  # quote worker re-queue delay while the analysis isn't ready
QUOTE_MAX_ATTEMPTS = 30  # about a minute of waiting before the quote fails

# Fake dev tokens for local use: "token=tenant:user,...". Not secrets: they only work in local mode.
# aws mode ignores DEV_TOKENS entirely and uses Google sign-in (Cognito). Two users in "acme" show
# that ownership is per tenant.
LOCAL_DEV_TOKENS = "dev-acme-alice=acme:alice,dev-acme-carol=acme:carol,dev-globex-bob=globex:bob"


def _step_installed() -> bool:
    """True when build123d (Open CASCADE) is installed, which STEP analysis needs (phase 9)."""
    return importlib.util.find_spec("build123d") is not None


@dataclass(frozen=True)
class Settings:
    app_mode: AppMode = "local"
    allowed_origins: str = ""  # extra CORS origins, comma-separated
    dev_tokens: str = LOCAL_DEV_TOKENS
    public_base_url: str = "http://localhost:8000"  # local mode: where the client sends uploads
    step_enabled: bool = False
    partner_webhook_url: str = ""  # stretch goal: POST signed events here (e.g. a webhook.site URL)
    partner_webhook_secret: str = ""
    # Per-tenant daily limits (see limits.py). 0 = no limit, the local default; SAM sets them in aws mode.
    daily_file_limit: int = 0
    daily_quote_limit: int = 0
    unlimited_tenants: str = ""  # comma-separated tenant IDs the limits skip (aws mode: the owner's Cognito sub)
    # aws mode only: resource names, set by SAM
    bucket_name: str = ""
    files_table: str = ""
    quotes_table: str = ""
    analyses_table: str = ""
    idempotency_table: str = ""
    usage_table: str = ""
    file_queue_url: str = ""
    quote_queue_url: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ
        mode: AppMode = "aws" if env.get("APP_MODE", "local") == "aws" else "local"
        step = env.get("STEP_ENABLED")
        return cls(
            app_mode=mode,
            allowed_origins=env.get("ALLOWED_ORIGINS", ""),
            # aws mode: never read, so a leftover DEV_TOKENS variable can't open the API.
            dev_tokens=env.get("DEV_TOKENS", LOCAL_DEV_TOKENS) if mode == "local" else "",
            public_base_url=env.get("PUBLIC_BASE_URL", cls.public_base_url).rstrip("/"),
            step_enabled=step.lower() == "true" if step is not None else _step_installed(),
            partner_webhook_url=env.get("PARTNER_WEBHOOK_URL", ""),
            partner_webhook_secret=env.get("PARTNER_WEBHOOK_SECRET", ""),
            daily_file_limit=int(env.get("DAILY_FILE_LIMIT") or 0),
            daily_quote_limit=int(env.get("DAILY_QUOTE_LIMIT") or 0),
            unlimited_tenants=env.get("UNLIMITED_TENANTS", ""),
            bucket_name=env.get("BUCKET_NAME", ""),
            files_table=env.get("FILES_TABLE", ""),
            quotes_table=env.get("QUOTES_TABLE", ""),
            analyses_table=env.get("ANALYSES_TABLE", ""),
            idempotency_table=env.get("IDEMPOTENCY_TABLE", ""),
            usage_table=env.get("USAGE_TABLE", ""),
            file_queue_url=env.get("FILE_QUEUE_URL", ""),
            quote_queue_url=env.get("QUOTE_QUEUE_URL", ""),
        )

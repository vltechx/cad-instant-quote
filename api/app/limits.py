"""Per-tenant daily limits: how many files one tenant may register, and quotes it may request, per UTC day.

Why: with sign-in open to any Google account, the API throttle and concurrency caps still bound the
bill, but one busy user could use up that shared capacity. A daily count per tenant keeps it fair.
In aws mode a tenant is one Cognito user, so this is a per-user limit.

Only work that costs something counts: a registered file (it leads to an upload and a DFM run) and a
new quote (a pricing run). Rejected requests (400, 404, 409, 422) and idempotent replays don't count.
Over the limit: 429 with a Retry-After header (seconds until 00:00 UTC). Limit 0 = no limit.
Tenants in UNLIMITED_TENANTS (the owner) skip the limits. In aws mode that is a Cognito `sub`, not an
email: on the Lite tier the access token carries no email, and the sub never changes for an account.

The counter is a small interface like the stores: in memory locally, an atomic DynamoDB update in aws
mode, so two requests at once can't both take the last slot.
"""

import threading
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING, Literal, Protocol

from botocore.exceptions import ClientError
from fastapi import HTTPException

from app.config import Settings

if TYPE_CHECKING:
    from mypy_boto3_dynamodb import DynamoDBClient

UsageKind = Literal["files", "quotes"]
LABELS: dict[UsageKind, str] = {"files": "file uploads", "quotes": "quotes"}


class UsageCounter(Protocol):
    def try_use(self, tenant_id: str, kind: UsageKind, day: date, limit: int) -> bool:
        """Add one to the tenant's count for `day` if it is below `limit`. Atomic. False = limit reached."""
        ...


class InMemoryUsageCounter:
    """LOCAL ONLY. Counts in a dict behind a lock (the in-memory twin of DynamoDB's conditional update)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts: dict[tuple[str, UsageKind, date], int] = {}

    def try_use(self, tenant_id: str, kind: UsageKind, day: date, limit: int) -> bool:
        key = (tenant_id, kind, day)
        with self._lock:
            used = self._counts.get(key, 0)
            if used >= limit:
                return False
            self._counts[key] = used + 1
            return True


class DynamoUsageCounter:
    """One item per tenant, kind and day: pk "{tenant_id}#{kind}#{YYYY-MM-DD}", a number `uses`, and a TTL
    that deletes it two days later. The add and the limit check are one conditional UpdateItem."""

    def __init__(self, client: "DynamoDBClient", table: str) -> None:
        self.client = client
        self.table = table

    def try_use(self, tenant_id: str, kind: UsageKind, day: date, limit: int) -> bool:
        expires_at = next_reset(day) + timedelta(days=1)
        try:
            self.client.update_item(
                TableName=self.table,
                Key={"pk": {"S": f"{tenant_id}#{kind}#{day.isoformat()}"}},
                UpdateExpression="ADD #uses :one SET expires_at = :expires_at",
                ConditionExpression="attribute_not_exists(#uses) OR #uses < :limit",
                ExpressionAttributeNames={"#uses": "uses"},
                ExpressionAttributeValues={
                    ":one": {"N": "1"},
                    ":limit": {"N": str(limit)},
                    ":expires_at": {"N": str(int(expires_at.timestamp()))},
                },
            )
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            return False


def next_reset(day: date) -> datetime:
    """00:00 UTC after `day`, when the counts start again."""
    return datetime.combine(day + timedelta(days=1), time(), tzinfo=UTC)


def daily_limit(settings: Settings, tenant_id: str, kind: UsageKind) -> int:
    """Today's limit for this tenant and kind. 0 = no limit (limits off, or an unlimited tenant)."""
    unlimited = {tenant.strip() for tenant in settings.unlimited_tenants.split(",") if tenant.strip()}
    if tenant_id in unlimited:
        return 0
    return settings.daily_file_limit if kind == "files" else settings.daily_quote_limit


def enforce_daily_limit(counter: UsageCounter, settings: Settings, tenant_id: str, kind: UsageKind, now: datetime) -> None:
    """Count one use, or raise 429 if the tenant has used up today's limit."""
    limit = daily_limit(settings, tenant_id, kind)
    if limit <= 0:
        return
    day = now.date()
    if not counter.try_use(tenant_id, kind, day, limit):
        retry_after = max(1, int((next_reset(day) - now).total_seconds()))
        raise HTTPException(
            status_code=429,
            detail=f"Daily limit reached: {limit} {LABELS[kind]} per day. It resets at 00:00 UTC.",
            headers={"Retry-After": str(retry_after)},
        )

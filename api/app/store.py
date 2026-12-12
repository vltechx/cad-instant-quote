"""Where records live: an interface (Protocol) plus an in-memory implementation for local mode and tests.

Angular analogy: the Protocol is an injection token's interface; routes and workers depend on it,
and `services.py` decides which implementation to provide (in-memory now, DynamoDB in aws mode).

Two separate interfaces on purpose:
- `Store`: files, quotes and idempotency keys (the API's own records).
- `AnalysisStore`: geometry results keyed by file SHA-256 + DFM version. It is the only place the
  DFM worker and the quote worker meet. Redis could sit in front of it later without touching callers.
"""

import threading
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Protocol, TypeVar

from botocore.exceptions import ClientError
from pydantic import BaseModel

from app.config import FILE_RETENTION_DAYS
from app.models import Analysis, FileRecord, IdempotencyRecord, QuoteRecord

if TYPE_CHECKING:
    from mypy_boto3_dynamodb import DynamoDBClient
    from mypy_boto3_dynamodb.type_defs import AttributeValueTypeDef

M = TypeVar("M", bound=BaseModel)


class Store(Protocol):
    def put_file(self, record: FileRecord) -> None: ...
    def get_file(self, file_id: str) -> FileRecord | None: ...
    def put_quote(self, record: QuoteRecord) -> None: ...
    def get_quote(self, quote_id: str) -> QuoteRecord | None: ...

    def find_idempotency_key(self, tenant_id: str, key: str, now: datetime) -> IdempotencyRecord | None:
        """The live record holding (tenant_id, key), if any. Read only: lets a retry replay without counting."""
        ...

    def claim_idempotency_key(self, record: IdempotencyRecord, now: datetime) -> IdempotencyRecord | None:
        """Save `record` only if no live record exists for (tenant_id, key). Atomic.

        Returns None when the claim succeeded (the caller should create the quote), or the record
        that already holds the key (the caller should replay it or reject the request).
        """
        ...


class AnalysisStore(Protocol):
    def get(self, sha256: str, dfm_version: str) -> Analysis | None: ...
    def put(self, sha256: str, dfm_version: str, analysis: Analysis) -> None: ...


class InMemoryStore:
    """LOCAL ONLY. Dicts behind one lock. Copies on the way in and out, like a real database would."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._files: dict[str, FileRecord] = {}
        self._quotes: dict[str, QuoteRecord] = {}
        self._idempotency: dict[tuple[str, str], IdempotencyRecord] = {}

    def put_file(self, record: FileRecord) -> None:
        with self._lock:
            self._files[record.file_id] = record.model_copy(deep=True)

    def get_file(self, file_id: str) -> FileRecord | None:
        with self._lock:
            record = self._files.get(file_id)
            return record.model_copy(deep=True) if record else None

    def put_quote(self, record: QuoteRecord) -> None:
        with self._lock:
            self._quotes[record.quote_id] = record.model_copy(deep=True)

    def get_quote(self, quote_id: str) -> QuoteRecord | None:
        with self._lock:
            record = self._quotes.get(quote_id)
            return record.model_copy(deep=True) if record else None

    def find_idempotency_key(self, tenant_id: str, key: str, now: datetime) -> IdempotencyRecord | None:
        with self._lock:
            existing = self._idempotency.get((tenant_id, key))
            return existing.model_copy() if existing and existing.expires_at > now else None

    def claim_idempotency_key(self, record: IdempotencyRecord, now: datetime) -> IdempotencyRecord | None:
        key = (record.tenant_id, record.key)
        with self._lock:  # check-and-set under one lock = DynamoDB's conditional put
            existing = self._idempotency.get(key)
            if existing and existing.expires_at > now:
                return existing.model_copy()
            self._idempotency[key] = record.model_copy()
            return None


class InMemoryAnalysisStore:
    """LOCAL ONLY. Analyses keyed by (sha256, dfm_version)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[tuple[str, str], Analysis] = {}

    def get(self, sha256: str, dfm_version: str) -> Analysis | None:
        with self._lock:
            analysis = self._items.get((sha256, dfm_version))
            return analysis.model_copy(deep=True) if analysis else None

    def put(self, sha256: str, dfm_version: str, analysis: Analysis) -> None:
        with self._lock:
            self._items[(sha256, dfm_version)] = analysis.model_copy(deep=True)

    def __len__(self) -> int:
        return len(self._items)


# ----------------------------------------------------------------------------------------------
# aws mode: DynamoDB. Every table has one string key `pk`. The record itself is stored as a JSON
# string in `body` (simple, and avoids DynamoDB's Decimal-for-floats rule); only the key and the
# TTL attribute `expires_at` (epoch seconds) are real attributes. Lookups are always by key: no scans.
# ----------------------------------------------------------------------------------------------


def _item(pk: str, record: BaseModel, expires_at: datetime | None = None) -> "dict[str, AttributeValueTypeDef]":
    item: dict[str, AttributeValueTypeDef] = {"pk": {"S": pk}, "body": {"S": record.model_dump_json()}}
    if expires_at is not None:
        item["expires_at"] = {"N": str(int(expires_at.timestamp()))}
    return item


class DynamoTable:
    """Get and put JSON records by key in one table."""

    def __init__(self, client: "DynamoDBClient", table: str) -> None:
        self.client = client
        self.table = table

    def put(self, pk: str, record: BaseModel, expires_at: datetime | None = None) -> None:
        self.client.put_item(TableName=self.table, Item=_item(pk, record, expires_at))

    def get(self, pk: str, model: type[M]) -> M | None:
        # Strongly consistent: a status written a moment ago by a worker must be visible now.
        item = self.client.get_item(TableName=self.table, Key={"pk": {"S": pk}}, ConsistentRead=True).get("Item")
        return model.model_validate_json(item["body"]["S"]) if item else None


class DynamoStore:
    def __init__(self, client: "DynamoDBClient", files_table: str, quotes_table: str, idempotency_table: str) -> None:
        self._files = DynamoTable(client, files_table)
        self._quotes = DynamoTable(client, quotes_table)
        self._idempotency = DynamoTable(client, idempotency_table)

    def put_file(self, record: FileRecord) -> None:
        # Counted from registration, so later status updates don't push the deletion back.
        self._files.put(record.file_id, record, expires_at=record.created_at + timedelta(days=FILE_RETENTION_DAYS))

    def get_file(self, file_id: str) -> FileRecord | None:
        return self._files.get(file_id, FileRecord)

    def put_quote(self, record: QuoteRecord) -> None:
        self._quotes.put(record.quote_id, record, expires_at=record.expires_at)

    def get_quote(self, quote_id: str) -> QuoteRecord | None:
        return self._quotes.get(quote_id, QuoteRecord)

    def find_idempotency_key(self, tenant_id: str, key: str, now: datetime) -> IdempotencyRecord | None:
        existing = self._idempotency.get(f"{tenant_id}#{key}", IdempotencyRecord)
        return existing if existing and existing.expires_at > now else None  # TTL deletion can lag

    def claim_idempotency_key(self, record: IdempotencyRecord, now: datetime) -> IdempotencyRecord | None:
        """Conditional put: succeeds only if the key is new, or its old record has expired.

        TTL deletion is lazy (it can lag by hours), so an expired item may still exist; the
        condition treats it as free. Two requests at once: exactly one put succeeds, and the
        other reads the winner's record.
        """
        pk = f"{record.tenant_id}#{record.key}"
        table = self._idempotency
        try:
            table.client.put_item(
                TableName=table.table,
                Item=_item(pk, record, record.expires_at),
                ConditionExpression="attribute_not_exists(pk) OR expires_at < :now",
                ExpressionAttributeValues={":now": {"N": str(int(now.timestamp()))}},
            )
            return None
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
        return table.get(pk, IdempotencyRecord)


class DynamoAnalysisStore:
    """Analyses keyed by "{sha256}#{dfm_version}". No TTL: results stay valid until the version changes."""

    def __init__(self, client: "DynamoDBClient", table: str) -> None:
        self._table = DynamoTable(client, table)

    def get(self, sha256: str, dfm_version: str) -> Analysis | None:
        return self._table.get(f"{sha256}#{dfm_version}", Analysis)

    def put(self, sha256: str, dfm_version: str, analysis: Analysis) -> None:
        self._table.put(f"{sha256}#{dfm_version}", analysis)

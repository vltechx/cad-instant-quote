"""Unit tests for the small pure helpers: no app, no HTTP, no queues.

Each block tests one rule that the API and workers depend on, so a regression shows up here with a
precise name instead of as a confusing failure deep inside a flow test.
"""

from datetime import timedelta

import pytest
from pydantic import ValidationError

from app.analysis import analyze_stl
from app.auth import Caller, parse_dev_tokens
from app.common import canonical_hash, new_id, sha256_hex, utcnow
from app.config import DFM_VERSION
from app.logs import accept_correlation_id
from app.models import MAX_FILES_PER_QUOTE, MAX_QUANTITY, CreateFileRequest, CreateQuoteRequest, IdempotencyRecord
from app.storage import file_id_from_key, storage_key
from app.store import InMemoryAnalysisStore, InMemoryStore
from conftest import read_sample

# ---------------------------------------------------------------- models and validation


def quote_body(**changes: object) -> dict[str, object]:
    return {"file_ids": ["fil_1"], "material": "PA12", "process": "SLS", "quantity": 1, **changes}


def test_valid_quote_request() -> None:
    request = CreateQuoteRequest.model_validate(quote_body(material="RESIN", process="SLA", quantity=30))
    assert (request.material, request.process, request.quantity) == ("RESIN", "SLA", 30)


@pytest.mark.parametrize(
    "changes",
    [
        {"process": "SLA"},  # PA12 is SLS, not SLA
        {"file_ids": ["fil_1", "fil_1"]},  # repeats: use quantity instead
        {"file_ids": []},
        {"file_ids": [f"fil_{i}" for i in range(MAX_FILES_PER_QUOTE + 1)]},
        {"quantity": 0},
        {"quantity": MAX_QUANTITY + 1},
        {"material": "STEEL"},
        {"price": 1},  # unknown fields are refused, not silently ignored
    ],
)
def test_invalid_quote_request(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        CreateQuoteRequest.model_validate(quote_body(**changes))


@pytest.mark.parametrize("changes", [{"size_bytes": 0}, {"name": ""}, {"owner": "bob"}])
def test_invalid_file_request(changes: dict[str, object]) -> None:
    body: dict[str, object] = {"name": "cube.stl", "size_bytes": 10, "content_type": "model/stl", **changes}
    with pytest.raises(ValidationError):
        CreateFileRequest.model_validate(body)


# ---------------------------------------------------------------- auth helper


def test_parse_dev_tokens() -> None:
    tokens = parse_dev_tokens(" tok1=acme:alice , tok2=globex:bob")
    assert tokens == {"tok1": Caller(tenant_id="acme", user_id="alice"), "tok2": Caller(tenant_id="globex", user_id="bob")}


@pytest.mark.parametrize("value", ["", "tok-only", "tok=acme", "tok=:alice", "=acme:alice"])
def test_malformed_dev_tokens_are_skipped(value: str) -> None:
    assert parse_dev_tokens(value) == {}


# ---------------------------------------------------------------- hashing and IDs


def test_sha256_hex_known_value() -> None:
    assert sha256_hex(b"") == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def test_canonical_hash_ignores_key_order_but_not_values() -> None:
    a = canonical_hash({"material": "PA12", "quantity": 1})
    assert a == canonical_hash({"quantity": 1, "material": "PA12"})
    assert a != canonical_hash({"material": "PA12", "quantity": 2})


def test_new_ids_have_a_prefix_and_do_not_repeat() -> None:
    ids = {new_id("fil") for _ in range(100)}
    assert len(ids) == 100 and all(i.startswith("fil_") for i in ids)


# ---------------------------------------------------------------- idempotency logic


def claim(store: InMemoryStore, tenant: str, key: str, quote_id: str, expires_in: timedelta = timedelta(hours=24)) -> IdempotencyRecord | None:
    now = utcnow()
    record = IdempotencyRecord(tenant_id=tenant, key=key, request_hash="h", quote_id=quote_id, expires_at=now + expires_in)
    return store.claim_idempotency_key(record, now)


def test_first_claim_wins_and_later_claims_get_the_first_record() -> None:
    store = InMemoryStore()
    assert claim(store, "acme", "k1", "quo_first") is None  # None = "you own it now"
    existing = claim(store, "acme", "k1", "quo_second")
    assert existing is not None and existing.quote_id == "quo_first"


def test_idempotency_keys_are_per_tenant() -> None:
    store = InMemoryStore()
    assert claim(store, "acme", "k1", "quo_a") is None
    assert claim(store, "globex", "k1", "quo_b") is None


def test_expired_idempotency_key_can_be_claimed_again() -> None:
    store = InMemoryStore()
    assert claim(store, "acme", "k1", "quo_old", expires_in=timedelta(seconds=-1)) is None
    assert claim(store, "acme", "k1", "quo_new") is None


# ---------------------------------------------------------------- analysis key (file hash + DFM version)


def test_analysis_store_is_keyed_by_hash_and_dfm_version() -> None:
    data = read_sample("cube_10mm.stl")
    store = InMemoryAnalysisStore()
    store.put(sha256_hex(data), DFM_VERSION, analyze_stl(data))

    assert store.get(sha256_hex(data), DFM_VERSION) is not None
    assert store.get(sha256_hex(data), DFM_VERSION + "-next") is None  # a new DFM version never reuses old results
    assert store.get(sha256_hex(data + b" "), DFM_VERSION) is None  # one byte different = another file


# ---------------------------------------------------------------- storage keys and correlation IDs


def test_storage_key_round_trip() -> None:
    key = storage_key("acme", "fil_1", "../../etc/cube 10mm.stl")
    assert key.startswith("acme/fil_1/") and ".." not in key
    assert file_id_from_key(key) == "fil_1"
    assert file_id_from_key("not-a-key") is None


@pytest.mark.parametrize("value, kept", [("abc-123", True), (None, False), ("", False), ("bad id\n", False), ("x" * 500, False)])
def test_accept_correlation_id(value: str | None, kept: bool) -> None:
    result = accept_correlation_id(value)
    assert (result == value) is kept
    assert result  # never empty

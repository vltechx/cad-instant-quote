"""Per-tenant daily limits (app/limits.py): files and quotes per UTC day, 429 over the limit.

The app here has small limits (2 files, 1 quote) so the tests stay short. The default app in conftest
has no limits (0), like local mode, so the other tests are unaffected.
"""

from datetime import UTC, date, datetime

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.config import Settings
from app.limits import InMemoryUsageCounter, daily_limit, enforce_daily_limit, next_reset
from app.main import create_app
from app.services import Services
from conftest import ALICE, BOB, CAROL, Api

FILE_LIMIT = 2
QUOTE_LIMIT = 1


@pytest.fixture
def limited() -> Api:
    settings = Settings(
        app_mode="local",
        public_base_url="http://testserver",
        step_enabled=False,
        daily_file_limit=FILE_LIMIT,
        daily_quote_limit=QUOTE_LIMIT,
        unlimited_tenants="owner-tenant, globex",  # bob's tenant plays the owner
    )
    app = create_app(settings)
    services: Services = app.state.services
    return Api(TestClient(app), services)


def test_files_over_the_daily_limit_get_429_with_retry_after(limited: Api) -> None:
    data = b"solid x\nendsolid x\n"
    for _ in range(FILE_LIMIT):
        assert limited.register("part.stl", data).status_code == 201

    refused = limited.register("part.stl", data)

    assert refused.status_code == 429
    assert refused.json()["detail"] == "Daily limit reached: 2 file uploads per day. It resets at 00:00 UTC."
    assert 0 < int(refused.headers["Retry-After"]) <= 24 * 60 * 60


def test_the_limit_is_per_tenant(limited: Api) -> None:
    data = b"solid x\nendsolid x\n"
    for _ in range(FILE_LIMIT):
        limited.register("part.stl", data, token=ALICE)

    assert limited.register("part.stl", data, token=CAROL).status_code == 429  # same tenant (acme), shared count
    assert limited.register("part.stl", data, token=BOB).status_code == 201  # another tenant (unlimited, below)


def test_rejected_files_do_not_count(limited: Api) -> None:
    for _ in range(3):
        assert limited.register("notes.txt", b"hello").status_code == 400  # wrong type: refused before counting

    assert limited.register("part.stl", b"solid x\nendsolid x\n").status_code == 201


def test_quotes_over_the_limit_get_429_but_retries_still_replay(limited: Api) -> None:
    file_id = limited.upload_sample("cube_10mm.stl")
    limited.process()

    first = limited.create_quote([file_id], key="click-0001")
    retry = limited.create_quote([file_id], key="click-0001")  # same click retried: replays, doesn't count
    another = limited.create_quote([file_id], quantity=2, key="click-0002")

    assert first.status_code == 202
    assert retry.status_code == 202 and retry.json()["quote_id"] == first.json()["quote_id"]
    assert another.status_code == 429
    assert another.json()["detail"] == "Daily limit reached: 1 quotes per day. It resets at 00:00 UTC."


def test_quote_checks_run_before_counting(limited: Api) -> None:
    created = limited.register("part.stl", b"solid x\nendsolid x\n").json()

    assert limited.create_quote([created["file_id"]]).status_code == 409  # not uploaded yet: not counted
    assert limited.create_quote(["fil_" + "0" * 32]).status_code == 404  # not counted either

    file_id = limited.upload_sample("cube_10mm.stl")
    limited.process()
    assert limited.create_quote([file_id]).status_code == 202  # the one allowed quote is still there


@pytest.mark.unit
def test_counts_start_again_the_next_utc_day() -> None:
    counter = InMemoryUsageCounter()
    today, tomorrow = date(2026, 12, 12), date(2026, 12, 13)

    assert counter.try_use("acme", "files", today, 1)
    assert not counter.try_use("acme", "files", today, 1)
    assert not counter.try_use("acme", "files", today, 1)  # a refusal doesn't add to the count
    assert counter.try_use("acme", "files", tomorrow, 1)
    assert counter.try_use("acme", "quotes", today, 1)  # files and quotes are counted apart


@pytest.mark.unit
def test_zero_means_no_limit_and_retry_after_counts_to_midnight_utc() -> None:
    counter = InMemoryUsageCounter()
    now = datetime(2026, 12, 12, 23, 59, 0, tzinfo=UTC)
    for _ in range(100):
        enforce_daily_limit(counter, Settings(), "acme", "files", now)  # default 0 = no limit: never raises

    one_quote = Settings(daily_quote_limit=1)
    enforce_daily_limit(counter, one_quote, "acme", "quotes", now)
    with pytest.raises(HTTPException) as refused:
        enforce_daily_limit(counter, one_quote, "acme", "quotes", now)
    assert refused.value.status_code == 429
    assert refused.value.headers == {"Retry-After": "60"}
    assert next_reset(now.date()) == datetime(2026, 12, 13, tzinfo=UTC)


def test_unlimited_tenants_skip_both_limits(limited: Api) -> None:
    data = b"solid x\nendsolid x\n"
    for _ in range(FILE_LIMIT + 3):
        assert limited.register("part.stl", data, token=BOB).status_code == 201  # globex is in unlimited_tenants

    file_id = limited.upload_sample("cube_10mm.stl", token=BOB)
    limited.process()
    for quantity in range(1, QUOTE_LIMIT + 4):
        assert limited.create_quote([file_id], quantity=quantity, token=BOB).status_code == 202


@pytest.mark.unit
def test_daily_limit_per_tenant_and_kind() -> None:
    settings = Settings(daily_file_limit=20, daily_quote_limit=50, unlimited_tenants=" owner-sub ,other-sub")

    assert daily_limit(settings, "someone", "files") == 20
    assert daily_limit(settings, "someone", "quotes") == 50
    assert daily_limit(settings, "owner-sub", "files") == 0  # spaces around IDs are ignored
    assert daily_limit(settings, "other-sub", "quotes") == 0
    assert daily_limit(settings, "owner", "files") == 20  # exact IDs only, no prefix match

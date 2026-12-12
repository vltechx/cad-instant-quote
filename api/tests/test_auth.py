"""Google sign-in through Cognito: claim-to-tenant mapping (aws mode) and the sign-in allowlist trigger.

Pure functions, no app and no AWS. The end-to-end wiring (claims in a real Lambda event → caller →
S3 key prefix) is in test_aws.py.
"""

from typing import Any

import pytest

from app.auth import Caller, caller_from_claims, jwt_claims
from app.workers import pre_token_generation
from app.workers.pre_token_generation import SignInRefused, handle_event, is_allowed, parse_allowed_emails
from conftest import ALICE_SUB, authorizer_event

# ---- claims → caller ----


def test_access_token_claims_map_to_one_tenant_per_user() -> None:
    claims = jwt_claims(authorizer_event(ALICE_SUB))

    assert caller_from_claims(claims) == Caller(tenant_id=ALICE_SUB, user_id=ALICE_SUB)


def test_id_token_is_refused() -> None:
    """Same issuer and audience as an access token, so API Gateway lets it through; the app doesn't."""
    assert caller_from_claims(jwt_claims(authorizer_event(ALICE_SUB, token_use="id"))) is None


@pytest.mark.parametrize(
    "claims",
    [None, {}, {"token_use": "access"}, {"token_use": "access", "sub": ""}, {"token_use": "access", "sub": 42}],
    ids=["none", "empty", "no-sub", "blank-sub", "non-string-sub"],
)
def test_claims_without_a_usable_sub_are_refused(claims: dict[str, Any] | None) -> None:
    assert caller_from_claims(claims) is None


@pytest.mark.parametrize(
    "event",
    [None, {}, {"requestContext": {}}, {"requestContext": {"authorizer": {"jwt": {}}}}, {"requestContext": {"authorizer": {"jwt": {"claims": "x"}}}}],
    ids=["no-event", "empty", "no-authorizer", "no-claims", "claims-not-a-dict"],
)
def test_events_without_authorizer_claims_give_none(event: Any) -> None:
    assert jwt_claims(event) is None


# ---- allowlist (pre token generation trigger) ----


def cognito_event(email: str | None) -> dict[str, Any]:
    """The parts of a V1_0 pre token generation event the trigger reads."""
    attributes = {"sub": ALICE_SUB} | ({"email": email} if email is not None else {})
    return {"version": "1", "triggerSource": "TokenGeneration_HostedAuth", "request": {"userAttributes": attributes}, "response": {}}


def test_allowed_emails_are_trimmed_lowercased_and_blank_entries_dropped() -> None:
    assert parse_allowed_emails(" Me@Example.com, ,other@example.com,") == {"me@example.com", "other@example.com"}


@pytest.mark.parametrize(
    ("email", "allowed", "expected"),
    [
        ("me@example.com", frozenset({"me@example.com"}), True),
        ("ME@Example.COM ", frozenset({"me@example.com"}), True),
        ("someone@example.com", frozenset({"me@example.com"}), False),
        (None, frozenset({"me@example.com"}), False),
        ("anyone@example.com", frozenset(), True),
        (None, frozenset(), True),
    ],
    ids=["listed", "case-and-space", "not-listed", "no-email", "empty-list-allows-all", "empty-list-no-email"],
)
def test_is_allowed(email: str | None, allowed: frozenset[str], expected: bool) -> None:
    assert is_allowed(email, allowed) is expected


def test_trigger_returns_the_event_unchanged_for_an_allowed_email() -> None:
    event = cognito_event("me@example.com")

    assert handle_event(event, frozenset({"me@example.com"})) == cognito_event("me@example.com")


def test_trigger_refuses_sign_in_for_other_emails() -> None:
    with pytest.raises(SignInRefused, match="not allowed"):
        handle_event(cognito_event("someone@example.com"), frozenset({"me@example.com"}))


def test_lambda_handler_reads_the_allowlist_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOWED_EMAILS", "me@example.com")

    assert pre_token_generation.lambda_handler(cognito_event("me@example.com"), object())["request"]
    with pytest.raises(SignInRefused):
        pre_token_generation.lambda_handler(cognito_event("someone@example.com"), object())

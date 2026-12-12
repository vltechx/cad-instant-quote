"""Cognito "pre token generation" trigger: refuse sign-in for emails not on the allowlist.

Cognito calls this (event version V1_0, which the Lite tier supports) every time it is about to issue
tokens: at sign-in and at each refresh. Raising an error makes Cognito refuse, so the user gets no
tokens and the client shows the error. Removing an email from ALLOWED_EMAILS therefore locks that user
out at their next refresh (within an hour), not just at their next sign-in.

An empty ALLOWED_EMAILS allows everyone that Google lets through (in Google's Testing mode, only the
test users listed there). Kept import-light (no boto3, numpy) so a cold start fits Cognito's 5-second limit.
"""

import logging
import os
from typing import Any

log = logging.getLogger(__name__)


class SignInRefused(Exception):
    """Cognito shows the message to the client as the error description."""


def parse_allowed_emails(value: str) -> frozenset[str]:
    """"A@x.com, b@y.com" → {"a@x.com", "b@y.com"}. Emails compare case-insensitively."""
    return frozenset(email.strip().lower() for email in value.split(",") if email.strip())


def is_allowed(email: str | None, allowed: frozenset[str]) -> bool:
    if not allowed:
        return True
    return email is not None and email.strip().lower() in allowed


def handle_event(event: dict[str, Any], allowed: frozenset[str]) -> dict[str, Any]:
    email = event.get("request", {}).get("userAttributes", {}).get("email")
    if not is_allowed(email, allowed):
        # The email itself is not logged (personal data); the trigger source is enough to debug.
        log.warning("sign-in refused: email not on the allowlist (trigger %s)", event.get("triggerSource"))
        raise SignInRefused("This account is not allowed to use this app.")
    return event  # unchanged: we don't customise tokens


def lambda_handler(event: dict[str, Any], context: object) -> dict[str, Any]:
    """Lambda entry point: handler "app.workers.pre_token_generation.lambda_handler"."""
    return handle_event(event, parse_allowed_emails(os.environ.get("ALLOWED_EMAILS", "")))

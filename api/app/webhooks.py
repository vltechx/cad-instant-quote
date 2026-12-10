"""Partner webhooks (stretch goal): POST each event to a partner's server, signed with HMAC.

Signature header, Stripe-style:  X-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<body>">
- The partner recomputes the HMAC with the shared secret, so it knows the event came from us and
  wasn't changed on the way.
- The timestamp is signed too, and receivers reject old ones (5 minutes), so a captured request
  can't be replayed later.
- `event_id` in the body lets the receiver ignore duplicates: we retry, so it may get one twice.

Delivery retries with exponential backoff (1 s, 2 s, 4 s, ...). Locally it runs on a background
thread. A real system would put deliveries on their own queue with a DLQ, store one secret per
partner (Secrets Manager), and show partners a delivery log.
"""

import hashlib
import hmac
import json
import logging
import threading
import time
import urllib.request
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)

SIGNATURE_HEADER = "X-Signature"
TOLERANCE_SECONDS = 300
MAX_ATTEMPTS = 5

Sender = Callable[[str, bytes, dict[str, str]], int]  # (url, body, headers) → HTTP status


def sign(secret: str, body: bytes, timestamp: int) -> str:
    digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def verify(secret: str, body: bytes, header: str, now: int | None = None) -> bool:
    """What a partner runs on receipt. Constant-time compare; rejects stale timestamps."""
    try:
        parts = dict(item.split("=", 1) for item in header.split(","))
        timestamp = int(parts["t"])
    except (KeyError, ValueError):
        return False
    if abs((now or int(time.time())) - timestamp) > TOLERANCE_SECONDS:
        return False
    return hmac.compare_digest(sign(secret, body, timestamp), header)


def urllib_sender(url: str, body: bytes, headers: dict[str, str]) -> int:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310 (URL comes from our own config)
        return int(response.status)


class WebhookDispatcher:
    """Sends each event to one configured partner URL (enough to show the idea)."""

    def __init__(
        self,
        url: str,
        secret: str,
        sender: Sender = urllib_sender,
        sleep: Callable[[float], None] = time.sleep,
        background: bool = True,
    ) -> None:
        self._url = url
        self._secret = secret
        self._sender = sender
        self._sleep = sleep
        self._background = background

    def __call__(self, tenant_id: str, event: dict[str, Any]) -> None:
        body = json.dumps({**event, "tenant_id": tenant_id}, separators=(",", ":")).encode()
        if self._background:
            threading.Thread(target=self.deliver, args=(body, event["event_id"]), daemon=True).start()
        else:
            self.deliver(body, event["event_id"])

    def deliver(self, body: bytes, event_id: str) -> bool:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            headers = {"Content-Type": "application/json", SIGNATURE_HEADER: sign(self._secret, body, int(time.time()))}
            try:
                status = self._sender(self._url, body, headers)
            except OSError:
                status = 0  # network error: retry
            if 200 <= status < 300:
                log.info("webhook delivered", extra={"event": event_id, "attempt": attempt})
                return True
            if 400 <= status < 500 and status != 429:
                break  # the partner rejected it; retrying won't help
            self._sleep(2 ** (attempt - 1))
        log.warning("webhook delivery failed", extra={"event": event_id, "attempt": attempt})
        return False

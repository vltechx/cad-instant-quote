"""Push "quote ready" to whoever is waiting, instead of making them poll.

- Local mode: `LocalNotifier` fans events out to WebSocket connections, grouped by tenant.
- aws mode: `LogOnlyNotifier`. API Gateway HTTP APIs can't hold WebSockets, so clients poll
  GET /v1/quotes/{id} (the fallback that always works). The next step would be an API Gateway
  WebSocket API: store connection IDs in DynamoDB on $connect, and have the quote worker call
  `apigatewaymanagementapi.post_to_connection` for the tenant's connections.
- Either way, a partner server can get the same event as a signed webhook (app/webhooks.py).

Events carry a unique `event_id`, so receivers can drop duplicates.
"""

import asyncio
import logging
import threading
from collections.abc import Callable
from typing import Any, Protocol

from app.common import new_id, utcnow

log = logging.getLogger(__name__)

Event = dict[str, Any]


def quote_event(status: str, quote_id: str) -> Event:
    """{"type": "quote.ready" | "quote.failed", "event_id", "occurred_at", "quote_id", "status"}."""
    return {
        "type": f"quote.{status}",
        "event_id": new_id("evt"),
        "occurred_at": utcnow().isoformat(),
        "quote_id": quote_id,
        "status": status,
    }


class Notifier(Protocol):
    def publish(self, tenant_id: str, event: Event) -> None: ...


class Subscription:
    """One WebSocket's inbox. Workers publish from their own thread, so hand-off goes through the loop."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self.queue: asyncio.Queue[Event] = asyncio.Queue()

    def deliver(self, event: Event) -> None:
        self.loop.call_soon_threadsafe(self.queue.put_nowait, event)


class LocalNotifier:
    """LOCAL ONLY. In-process pub/sub: tenant_id → open WebSocket subscriptions."""

    def __init__(self, extra_sinks: list[Callable[[str, Event], None]] | None = None) -> None:
        self._lock = threading.Lock()
        self._subscribers: dict[str, set[Subscription]] = {}
        self._extra_sinks = extra_sinks or []  # e.g. partner webhooks

    def subscribe(self, tenant_id: str) -> Subscription:
        subscription = Subscription(asyncio.get_running_loop())
        with self._lock:
            self._subscribers.setdefault(tenant_id, set()).add(subscription)
        return subscription

    def unsubscribe(self, tenant_id: str, subscription: Subscription) -> None:
        with self._lock:
            self._subscribers.get(tenant_id, set()).discard(subscription)

    def publish(self, tenant_id: str, event: Event) -> None:
        with self._lock:
            targets = list(self._subscribers.get(tenant_id, ()))
        for subscription in targets:
            subscription.deliver(event)
        for sink in self._extra_sinks:
            sink(tenant_id, event)
        log.info("notification published", extra={"quote_id": event.get("quote_id"), "event": event["type"]})


class LogOnlyNotifier:
    """aws mode: no push channel yet; clients poll. Partner webhooks could be added as extra sinks."""

    def __init__(self, extra_sinks: list[Callable[[str, Event], None]] | None = None) -> None:
        self._extra_sinks = extra_sinks or []

    def publish(self, tenant_id: str, event: Event) -> None:
        for sink in self._extra_sinks:
            sink(tenant_id, event)
        log.info("quote finished; clients poll for it", extra={"quote_id": event.get("quote_id"), "event": event["type"]})

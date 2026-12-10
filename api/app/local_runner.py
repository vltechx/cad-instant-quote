"""LOCAL ONLY: plays the part of Lambda's SQS triggers.

It takes due messages from the in-memory queues and calls the matching worker. `make run` starts
`run_forever` as a background task; tests call `run_until_idle` so they decide exactly when work happens.
A handler that raises gets the message back with a delay, and after 3 tries it goes to the queue's
dead-letter list, like an SQS redrive policy.
"""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.queues import InMemoryQueue
from app.services import Services
from app.workers import dfm_worker, quote_worker

log = logging.getLogger(__name__)

Handler = Callable[[dict[str, Any], Services], None]


@dataclass
class Route:
    queue: InMemoryQueue
    handler: Handler


class LocalRunner:
    def __init__(self, services: Services, routes: list[Route]) -> None:
        self.services = services
        self.routes = routes

    def process_ready(self, ignore_delays: bool = False) -> int:
        """One pass over every queue. Returns how many messages were handled."""
        handled = 0
        for route in self.routes:
            for message in route.queue.receive(ignore_delays=ignore_delays):
                handled += 1
                try:
                    route.handler(message.body, self.services)
                except Exception:
                    log.exception("local worker failed; message will be retried", extra={"queue": route.queue.name})
                    route.queue.give_back(message)
        return handled

    def run_until_idle(self, ignore_delays: bool = True, max_passes: int = 200) -> None:
        """Keep processing until all queues are empty (tests use this)."""
        for _ in range(max_passes):
            if self.process_ready(ignore_delays=ignore_delays) == 0:
                return
        raise RuntimeError("queues did not drain; a message keeps re-queuing itself")

    async def run_forever(self, interval_seconds: float = 0.2) -> None:
        """Background loop for `make run`. Workers are CPU-bound, so they run in a thread."""
        while True:
            await asyncio.to_thread(self.process_ready)
            await asyncio.sleep(interval_seconds)


def _queue(services: Services, name: str) -> InMemoryQueue:
    queue = getattr(services, name)
    if not isinstance(queue, InMemoryQueue):
        raise TypeError("the local runner only works with in-memory queues")
    return queue


def build_local_runner(services: Services) -> LocalRunner:
    # File queue first: in one pass, analysis can finish before pricing looks for it.
    return LocalRunner(
        services,
        [
            Route(_queue(services, "file_queue"), dfm_worker.handle_message),
            Route(_queue(services, "quote_queue"), quote_worker.handle_message),
        ],
    )

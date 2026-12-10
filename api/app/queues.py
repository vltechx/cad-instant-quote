"""Queues between the API and the workers, and the messages that travel on them.

Two queues, one job each:
- file queue: "analyze this file" (geometry, once per file).
- quote queue: "price this quote" (once per quote).
In aws mode these are SQS queues (`SqsQueue`, phase 6). Locally `InMemoryQueue` holds the messages
and `LocalRunner` (local_runner.py) hands them to the workers, like Lambda's SQS trigger does.

Every message carries the correlation ID, so worker logs line up with the API request that caused them.
"""

import json
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pydantic import BaseModel

if TYPE_CHECKING:
    from mypy_boto3_sqs import SQSClient

SQS_MAX_DELAY_SECONDS = 900


class AnalyzeFileMessage(BaseModel):
    type: Literal["analyze_file"] = "analyze_file"
    file_id: str
    correlation_id: str


class PriceQuoteMessage(BaseModel):
    type: Literal["price_quote"] = "price_quote"
    quote_id: str
    correlation_id: str
    attempt: int = 1  # goes up each time the worker re-queues while waiting for the analysis


class Queue(Protocol):
    name: str

    def send(self, message: dict[str, Any], delay_seconds: int = 0) -> None: ...


@dataclass
class QueuedMessage:
    body: dict[str, Any]
    available_at: float  # time.monotonic() value; like SQS DelaySeconds
    receive_count: int = 0


@dataclass
class InMemoryQueue:
    """LOCAL ONLY. A list of messages behind a lock, with delays and a dead-letter list."""

    name: str
    max_receives: int = 3  # like an SQS redrive policy: after 3 failed tries, move to the DLQ
    dead_letters: list[dict[str, Any]] = field(default_factory=list)
    _items: list[QueuedMessage] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    sent_count: int = 0

    def send(self, message: dict[str, Any], delay_seconds: int = 0) -> None:
        with self._lock:
            self._items.append(QueuedMessage(body=message, available_at=time.monotonic() + delay_seconds))
            self.sent_count += 1

    def receive(self, ignore_delays: bool = False) -> list[QueuedMessage]:
        """Take every message that is due (or all of them, when tests skip the delays)."""
        now = time.monotonic()
        with self._lock:
            ready = [m for m in self._items if ignore_delays or m.available_at <= now]
            self._items = [m for m in self._items if m not in ready]
        for message in ready:
            message.receive_count += 1
        return ready

    def give_back(self, message: QueuedMessage, delay_seconds: int = 1) -> None:
        """A handler failed: retry later, or dead-letter it after too many tries."""
        with self._lock:
            if message.receive_count >= self.max_receives:
                self.dead_letters.append(message.body)
                return
            message.available_at = time.monotonic() + delay_seconds
            self._items.append(message)

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)


class SqsQueue:
    """aws mode. Messages are JSON; Lambda's SQS trigger delivers them to the worker."""

    def __init__(self, name: str, url: str, client: "SQSClient") -> None:
        self.name = name
        self._url = url
        self._client = client

    def send(self, message: dict[str, Any], delay_seconds: int = 0) -> None:
        self._client.send_message(
            QueueUrl=self._url,
            MessageBody=json.dumps(message),
            DelaySeconds=min(delay_seconds, SQS_MAX_DELAY_SECONDS),
        )

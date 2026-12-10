"""LOCAL ONLY: WebSocket /v1/notifications pushes quote.ready / quote.failed to the client.

Protocol (JSON text frames):
  client → {"type": "auth", "token": "<bearer token>"}     must be the first message, within 5 s
  server → {"type": "subscribed"}                          then, for the caller's tenant:
  server → {"type": "quote.ready", "event_id", "quote_id", "status", "occurred_at"}

Why the token goes in a message: browsers can't set an Authorization header on a WebSocket, and
the rule is "never in the URL" (URLs end up in logs). Why the Origin check: CORS does not apply to
WebSockets, so the server itself must refuse pages from other sites (cross-site WebSocket hijacking).
"""

import asyncio
import contextlib
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.auth import Caller
from app.notifications import LocalNotifier, Subscription
from app.services import Services

log = logging.getLogger(__name__)

router = APIRouter()

AUTH_TIMEOUT_SECONDS = 5
POLICY_VIOLATION = 1008  # WebSocket close code


async def _authenticate(ws: WebSocket, services: Services) -> Caller | None:
    try:
        first = await asyncio.wait_for(ws.receive_json(), timeout=AUTH_TIMEOUT_SECONDS)
    except (TimeoutError, ValueError, WebSocketDisconnect):
        return None
    if not isinstance(first, dict) or first.get("type") != "auth":
        return None
    return services.dev_tokens.get(str(first.get("token", "")))


async def _forward_events(ws: WebSocket, subscription: Subscription) -> None:
    while True:
        await ws.send_json(await subscription.queue.get())


async def _wait_for_disconnect(ws: WebSocket) -> None:
    while True:
        await ws.receive_text()  # raises WebSocketDisconnect when the client goes away


@router.websocket("/v1/notifications")
async def notifications(ws: WebSocket) -> None:
    services: Services = ws.app.state.services
    notifier = services.notifier
    origin = ws.headers.get("origin")
    if not isinstance(notifier, LocalNotifier) or (origin is not None and origin not in ws.app.state.allowed_origins):
        await ws.close(code=POLICY_VIOLATION)
        return

    await ws.accept()
    caller = await _authenticate(ws, services)
    if caller is None:
        with contextlib.suppress(Exception):
            await ws.send_json({"type": "error", "detail": "Send {\"type\": \"auth\", \"token\": ...} first."})
            await ws.close(code=POLICY_VIOLATION)
        return

    subscription = notifier.subscribe(caller.tenant_id)
    await ws.send_json({"type": "subscribed"})
    log.info("notifications subscribed", extra={"tenant_id": caller.tenant_id})
    tasks = {asyncio.create_task(_forward_events(ws, subscription)), asyncio.create_task(_wait_for_disconnect(ws))}
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        notifier.unsubscribe(caller.tenant_id, subscription)

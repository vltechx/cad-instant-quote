"""FastAPI app for cad-instant-quote: middleware, routers and the Lambda entry point.

`create_app()` builds a fresh app (tests make one per test, so in-memory state never leaks between
them). `app` is the instance uvicorn serves locally; `handler` is the one Lambda calls.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from mangum import Mangum

from app import files, local_upload, quotes, ws
from app.config import Settings
from app.logs import CORRELATION_HEADER, accept_correlation_id, configure_logging, correlation_id_var
from app.services import LOCAL_UPLOAD_PATH, build_services

CLIENT_DEV_ORIGIN = "http://localhost:5173"  # the React plugin simulator's Vite dev server
MAX_BODY_BYTES = 64 * 1024  # the biggest real body (a quote with 10 file IDs) is under 1 KB


def allowed_origins(extra: str) -> list[str]:
    """The client dev server plus the comma-separated origins in `extra` (from ALLOWED_ORIGINS)."""
    origins = [CLIENT_DEV_ORIGIN]
    for origin in extra.split(","):
        origin = origin.strip().rstrip("/")  # browsers send origins without a trailing slash
        if origin and origin != "*" and origin not in origins:  # never allow every site
            origins.append(origin)
    return origins


async def correlation_id_middleware(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    """Accept the caller's X-Correlation-ID (or make one), use it for every log line, and send it back."""
    correlation_id = accept_correlation_id(request.headers.get(CORRELATION_HEADER))
    token = correlation_id_var.set(correlation_id)
    try:
        response = await call_next(request)
    finally:
        correlation_id_var.reset(token)
    response.headers[CORRELATION_HEADER] = correlation_id
    return response


async def body_too_large(request: Request) -> bool:
    """True if the body is over MAX_BODY_BYTES. Trusts Content-Length when sent; otherwise (a chunked
    body) reads it. On Lambda the body is already in memory, so reading costs nothing extra."""
    declared = request.headers.get("content-length")
    if declared is not None:
        return not declared.isdigit() or int(declared) > MAX_BODY_BYTES
    return len(await request.body()) > MAX_BODY_BYTES  # Starlette replays the body to the route


async def body_size_middleware(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    """Answer 413 to big bodies before FastAPI parses them or checks the token, so an anonymous caller
    can't make the Lambda parse megabytes of JSON just to get a 401. The local-only upload endpoint
    is exempt: it carries the file itself (in aws mode the file goes straight to S3)."""
    if request.url.path != LOCAL_UPLOAD_PATH and await body_too_large(request):
        return JSONResponse(status_code=413, content={"detail": f"Request body is larger than {MAX_BODY_BYTES // 1024} KB."})
    return await call_next(request)


@asynccontextmanager
async def local_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Local mode: process the in-memory queues in the background while the server runs."""
    task = asyncio.create_task(app.state.runner.run_forever())
    yield
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    configure_logging()

    local = settings.app_mode == "local"
    app = FastAPI(
        title="cad-instant-quote API",
        version="0.1.0",
        description="Instant FAKE quotes and DFM feedback for CAD parts. A learning project; prices are not real.",
        lifespan=local_lifespan if local else None,
        # aws mode: no /docs, /redoc or /openapi.json. API Gateway's catch-all route takes no token,
        # so they would publish the API's whole shape to anyone. Locally they stay for trying it out.
        docs_url="/docs" if local else None,
        redoc_url="/redoc" if local else None,
        openapi_url="/openapi.json" if local else None,
    )
    app.state.services = build_services(settings)
    app.state.runner = None
    if local:
        # Imported only here: the runner pulls in the workers (numpy, trimesh), which the API
        # Lambda doesn't need, so its cold start stays shorter.
        from app.local_runner import build_local_runner

        app.state.runner = build_local_runner(app.state.services)

    app.state.allowed_origins = allowed_origins(settings.allowed_origins)

    # Middleware added later runs earlier. Order of a request: CORS → correlation ID → body size → route,
    # so even a 413 carries the correlation ID and CORS headers.
    app.middleware("http")(body_size_middleware)
    app.middleware("http")(correlation_id_middleware)
    # Added last, so it runs first: even error responses get CORS headers.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=app.state.allowed_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", CORRELATION_HEADER],
        expose_headers=[CORRELATION_HEADER],  # lets browser code read it
    )

    app.include_router(files.router)
    app.include_router(quotes.router)
    if local:
        app.include_router(local_upload.router)
        app.include_router(ws.router)

    @app.get("/health")
    def health() -> dict[str, str]:
        """Lets a caller (or a load balancer) check that the service is up. Not versioned: not part of the API contract."""
        return {"status": "ok"}

    return app


app = create_app()

# AWS Lambda entry point (handler "app.main.handler" in template.yaml, phase 7).
# Mangum turns API Gateway events into ASGI requests for `app`, and the responses back.
# Locally, uvicorn serves `app` directly and never touches this.
handler = Mangum(app, lifespan="off")

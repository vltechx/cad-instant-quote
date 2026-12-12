"""Builds the store, storage and queues for the current mode, in one place.

Angular analogy: this is the providers array. Routes ask for `Services` through FastAPI's
`Depends(get_services)`, and workers get the same object, so nothing else knows which mode it runs in.
"""

from collections.abc import Callable
from dataclasses import dataclass
from functools import cache

import boto3
from botocore.config import Config
from fastapi import Request

from app.auth import Caller, parse_dev_tokens
from app.config import Settings
from app.limits import DynamoUsageCounter, InMemoryUsageCounter, UsageCounter
from app.logs import configure_logging
from app.notifications import Event, LocalNotifier, LogOnlyNotifier, Notifier
from app.queues import InMemoryQueue, Queue, SqsQueue
from app.storage import BlobStorage, LocalStorage, S3Storage
from app.store import AnalysisStore, DynamoAnalysisStore, DynamoStore, InMemoryAnalysisStore, InMemoryStore, Store
from app.webhooks import WebhookDispatcher

LOCAL_UPLOAD_PATH = "/local/uploads"


@dataclass
class Services:
    settings: Settings
    dev_tokens: dict[str, Caller]
    store: Store
    analyses: AnalysisStore
    storage: BlobStorage
    file_queue: Queue
    quote_queue: Queue
    notifier: Notifier
    usage: UsageCounter  # per-tenant daily counts (limits.py)


def build_services(settings: Settings) -> Services:
    return build_aws_services(settings) if settings.app_mode == "aws" else build_local_services(settings)


def webhook_sinks(settings: Settings) -> list[Callable[[str, Event], None]]:
    """Stretch goal: also send each event to a partner URL, if one is configured."""
    if settings.partner_webhook_url and settings.partner_webhook_secret:
        return [WebhookDispatcher(settings.partner_webhook_url, settings.partner_webhook_secret)]
    return []


def build_local_services(settings: Settings) -> Services:
    return Services(
        settings=settings,
        dev_tokens=parse_dev_tokens(settings.dev_tokens),
        store=InMemoryStore(),
        analyses=InMemoryAnalysisStore(),
        storage=LocalStorage(upload_url=settings.public_base_url + LOCAL_UPLOAD_PATH),
        file_queue=InMemoryQueue("file-queue"),
        quote_queue=InMemoryQueue("quote-queue"),
        notifier=LocalNotifier(extra_sinks=webhook_sinks(settings)),
        usage=InMemoryUsageCounter(),
    )


def build_aws_services(settings: Settings) -> Services:
    """Real AWS clients. Credentials and region come from the Lambda's role and environment."""
    region = boto3.session.Session().region_name or "us-east-1"  # Lambda sets AWS_REGION
    s3 = boto3.client(
        "s3",
        # Regional virtual-host URLs (bucket.s3.<region>.amazonaws.com) and SigV4, so a brand-new
        # bucket's pre-signed POST doesn't hit a redirect, which browsers can't follow for CORS uploads.
        endpoint_url=f"https://s3.{region}.amazonaws.com",
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
    )
    sqs = boto3.client("sqs")
    dynamodb = boto3.client("dynamodb")
    return Services(
        settings=settings,
        dev_tokens={},  # aws mode: callers come from Cognito token claims (see auth.get_caller)
        store=DynamoStore(dynamodb, settings.files_table, settings.quotes_table, settings.idempotency_table),
        analyses=DynamoAnalysisStore(dynamodb, settings.analyses_table),
        storage=S3Storage(settings.bucket_name, s3),
        file_queue=SqsQueue("file-queue", settings.file_queue_url, sqs),
        quote_queue=SqsQueue("quote-queue", settings.quote_queue_url, sqs),
        notifier=LogOnlyNotifier(extra_sinks=webhook_sinks(settings)),
        usage=DynamoUsageCounter(dynamodb, settings.usage_table),
    )


@cache
def lambda_services() -> Services:
    """For worker Lambdas: built once per container (cold start), then reused by every invocation."""
    configure_logging()
    return build_services(Settings.from_env())


def get_services(request: Request) -> Services:
    """FastAPI dependency: the Services object created at startup."""
    services: Services = request.app.state.services
    return services

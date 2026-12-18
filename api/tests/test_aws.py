"""Phase 6: the AWS wrappers (S3 pre-signed POST, SQS, DynamoDB) against moto, an in-memory fake AWS.

No AWS account or network is used. moto checks our boto3 calls (parameters, conditional writes,
key shapes); it doesn't prove IAM or CORS settings, which phase 7's template covers.
"""

import base64
import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final, Literal

import boto3
import pytest
from fastapi.testclient import TestClient
from mangum import Mangum
from moto import mock_aws

from app.common import utcnow
from app.config import Settings
from app.limits import DynamoUsageCounter
from app.main import create_app
from app.models import Analysis, BoundingBox, FileRecord, IdempotencyRecord
from app.queues import SqsQueue
from app.services import Services
from app.storage import S3Storage
from app.store import DynamoAnalysisStore, DynamoStore
from app.workers import dfm_worker, quote_worker
from app.workers.on_file_uploaded import handle_s3_event, s3_object_created_event
from conftest import ALICE, ALICE_SUB, BOB, auth, authorizer_event, aws_client, read_sample

REGION: Final[Literal["us-east-2"]] = "us-east-2"
BUCKET = "cad-instant-quote-uploads-test"
TABLES = {"files": "files", "quotes": "quotes", "analyses": "analyses", "idempotency": "idempotency", "usage": "usage"}


@pytest.fixture
def aws(monkeypatch: pytest.MonkeyPatch) -> Iterator[Settings]:
    """Fake credentials (so nothing can reach real AWS), then moto's fake S3, SQS and DynamoDB."""
    for name, value in {
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "AWS_SESSION_TOKEN": "testing",
        "AWS_DEFAULT_REGION": REGION,
    }.items():
        monkeypatch.setenv(name, value)
    with mock_aws():
        boto3.client("s3").create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        sqs = boto3.client("sqs")
        file_queue = sqs.create_queue(QueueName="file-queue")["QueueUrl"]
        quote_queue = sqs.create_queue(QueueName="quote-queue")["QueueUrl"]
        dynamodb = boto3.client("dynamodb")
        for table in TABLES.values():
            dynamodb.create_table(
                TableName=table,
                KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST",
            )
        yield Settings(
            app_mode="aws",
            bucket_name=BUCKET,
            files_table=TABLES["files"],
            quotes_table=TABLES["quotes"],
            analyses_table=TABLES["analyses"],
            idempotency_table=TABLES["idempotency"],
            usage_table=TABLES["usage"],
            file_queue_url=file_queue,
            quote_queue_url=quote_queue,
        )


def receive_all(queue_url: str) -> list[dict[str, Any]]:
    messages = boto3.client("sqs").receive_message(QueueUrl=queue_url, MaxNumberOfMessages=10).get("Messages", [])
    return [json.loads(m["Body"]) for m in messages]


def test_presigned_post_limits_size_type_and_key(aws: Settings) -> None:
    storage = S3Storage(BUCKET, boto3.client("s3", region_name=REGION))

    target = storage.presign_upload("acme/fil_1/cube.stl", "model/stl", 1397, 900)

    assert BUCKET in target.url
    assert target.fields["key"] == "acme/fil_1/cube.stl"
    policy = json.loads(base64.b64decode(target.fields["policy"]))
    assert ["content-length-range", 1, 1397] in policy["conditions"]
    assert {"Content-Type": "model/stl"} in policy["conditions"]
    assert {"key": "acme/fil_1/cube.stl"} in policy["conditions"]
    assert target.fields["x-amz-algorithm"] == "AWS4-HMAC-SHA256"  # SigV4


def test_s3_get_bytes(aws: Settings) -> None:
    client = boto3.client("s3", region_name=REGION)
    client.put_object(Bucket=BUCKET, Key="acme/fil_1/a.stl", Body=b"solid")

    assert S3Storage(BUCKET, client).get_bytes("acme/fil_1/a.stl") == b"solid"


def test_sqs_send(aws: Settings) -> None:
    queue = SqsQueue("quote-queue", aws.quote_queue_url, boto3.client("sqs"))

    queue.send({"quote_id": "quo_1"})

    assert receive_all(aws.quote_queue_url) == [{"quote_id": "quo_1"}]


def test_dynamodb_idempotency_claim_is_conditional(aws: Settings) -> None:
    store = DynamoStore(boto3.client("dynamodb"), "files", "quotes", "idempotency")
    now = utcnow()

    def claim(quote_id: str, expires_in: timedelta = timedelta(hours=24)) -> IdempotencyRecord | None:
        record = IdempotencyRecord(tenant_id="acme", key="k1", request_hash="h", quote_id=quote_id, expires_at=now + expires_in)
        return store.claim_idempotency_key(record, now)

    assert claim("quo_first") is None  # we own the key
    existing = claim("quo_second")
    assert existing is not None and existing.quote_id == "quo_first"  # the conditional put refused


def test_dynamodb_expired_idempotency_key_can_be_reused(aws: Settings) -> None:
    store = DynamoStore(boto3.client("dynamodb"), "files", "quotes", "idempotency")
    now = utcnow()
    old = IdempotencyRecord(tenant_id="acme", key="k1", request_hash="h", quote_id="quo_old", expires_at=now - timedelta(seconds=1))
    store.claim_idempotency_key(old, now - timedelta(days=1))
    new = old.model_copy(update={"quote_id": "quo_new", "expires_at": now + timedelta(hours=24)})

    assert store.claim_idempotency_key(new, now) is None  # TTL hasn't deleted it yet, but it is expired


def test_dynamodb_find_idempotency_key_reads_only_live_records(aws: Settings) -> None:
    store = DynamoStore(boto3.client("dynamodb"), "files", "quotes", "idempotency")
    now = utcnow()
    live = IdempotencyRecord(tenant_id="acme", key="k1", request_hash="h", quote_id="quo_1", expires_at=now + timedelta(hours=1))
    store.claim_idempotency_key(live, now)

    found = store.find_idempotency_key("acme", "k1", now)
    assert found is not None and found.quote_id == "quo_1"
    assert store.find_idempotency_key("globex", "k1", now) is None  # keys are per tenant
    assert store.find_idempotency_key("acme", "k1", now + timedelta(hours=2)) is None  # expired, TTL not run yet


def test_dynamodb_usage_counter_stops_at_the_limit_and_expires(aws: Settings) -> None:
    counter = DynamoUsageCounter(boto3.client("dynamodb"), "usage")
    today, tomorrow = date(2026, 12, 12), date(2026, 12, 13)

    assert [counter.try_use("acme", "files", today, 2) for _ in range(3)] == [True, True, False]
    assert counter.try_use("acme", "files", tomorrow, 2)  # a new day
    assert counter.try_use("globex", "files", today, 2)  # another tenant

    item = boto3.client("dynamodb").get_item(TableName="usage", Key={"pk": {"S": "acme#files#2026-12-12"}})["Item"]
    assert item["uses"] == {"N": "2"}  # the refused third try didn't add
    assert int(item["expires_at"]["N"]) == int(datetime(2026, 12, 14, tzinfo=UTC).timestamp())  # TTL: two days on


def test_dynamodb_analysis_store_round_trip(aws: Settings) -> None:
    analyses = DynamoAnalysisStore(boto3.client("dynamodb"), "analyses")
    analysis = Analysis(
        volume_mm3=1000.0,
        surface_area_mm2=600.0,
        bounding_box=BoundingBox(min=[0, 0, 0], max=[10, 10, 10], size=[10, 10, 10]),
        watertight=True,
        triangle_count=12,
        warnings=[],
    )
    analyses.put("abc", "dfm-v1", analysis)

    assert analyses.get("abc", "dfm-v1") == analysis
    assert analyses.get("abc", "dfm-v3") is None


def test_quote_records_get_a_ttl(aws: Settings) -> None:
    """The quotes table's TTL attribute must be set, or old quotes would be kept forever."""
    app = create_app(aws)
    services: Services = app.state.services
    file_id = full_upload(aws_client(app), services, aws)
    quote_id = aws_client(app).post(
        "/v1/quotes",
        json={"file_ids": [file_id], "material": "PA12", "process": "SLS", "quantity": 1},
        headers={**auth(ALICE), "Idempotency-Key": "key-ttl-0001"},
    ).json()["quote_id"]

    item = boto3.client("dynamodb").get_item(TableName="quotes", Key={"pk": {"S": quote_id}})["Item"]

    assert int(item["expires_at"]["N"]) > utcnow().timestamp()



def test_file_records_expire_30_days_after_registration(aws: Settings) -> None:
    """The files table's TTL, counted from registration: status updates must not push it back."""
    app = create_app(aws)
    file_id = full_upload(aws_client(app), app.state.services, aws)  # registered, then updated twice

    item = boto3.client("dynamodb").get_item(TableName="files", Key={"pk": {"S": file_id}})["Item"]
    record = FileRecord.model_validate_json(item["body"]["S"])

    assert record.status == "analyzed"
    assert int(item["expires_at"]["N"]) == int((record.created_at + timedelta(days=30)).timestamp())


def test_api_docs_off_in_aws_mode(aws: Settings) -> None:
    """API Gateway's catch-all route takes no token, so on AWS the docs would be public: don't serve them."""
    client = aws_client(create_app(aws))

    for path in ["/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"]:
        assert client.get(path).status_code == 404, path
    assert client.get("/health").status_code == 200  # still public, still answers


def full_upload(client: TestClient, services: Services, aws: Settings) -> str:
    """Register, 'upload' (moto can't receive a browser form, so put_object), fire the S3 event, analyze."""
    data = read_sample("cube_10mm.stl")
    created = client.post(
        "/v1/files", json={"name": "cube_10mm.stl", "size_bytes": len(data), "content_type": "model/stl"}, headers=auth(ALICE)
    ).json()
    key = created["upload_fields"]["key"]
    boto3.client("s3").put_object(Bucket=BUCKET, Key=key, Body=data)
    handle_s3_event(s3_object_created_event(BUCKET, key, len(data)), services)
    for message in receive_all(aws.file_queue_url):
        dfm_worker.handle_message(message, services)
    return str(created["file_id"])


def test_full_flow_in_aws_mode(aws: Settings) -> None:
    app = create_app(aws)
    client = aws_client(app)  # ALICE and BOB are two Cognito users, so two tenants
    services: Services = app.state.services
    assert not any(getattr(r, "path", "") == "/local/uploads" for r in app.routes)  # local-only route is gone

    file_id = full_upload(client, services, aws)
    assert client.get(f"/v1/files/{file_id}", headers=auth(ALICE)).json()["status"] == "analyzed"
    assert client.get(f"/v1/files/{file_id}", headers=auth(BOB)).status_code == 404

    created = client.post(
        "/v1/quotes",
        json={"file_ids": [file_id], "material": "PA12", "process": "SLS", "quantity": 1},
        headers={**auth(ALICE), "Idempotency-Key": "key-aws-00001"},
    )
    assert created.status_code == 202
    for message in receive_all(aws.quote_queue_url):
        quote_worker.handle_message(message, services)

    quote = client.get(created.json()["status_url"], headers=auth(ALICE)).json()
    assert (quote["status"], quote["total_usd"]) == ("ready", 25.30)


def test_aws_mode_ignores_dev_tokens(aws: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Once Cognito is on, the local dev tokens (or a leftover DEV_TOKENS variable) open nothing."""
    monkeypatch.setenv("APP_MODE", "aws")
    monkeypatch.setenv("DEV_TOKENS", "dev-acme-alice=acme:alice")
    assert Settings.from_env().dev_tokens == ""

    response = TestClient(create_app(aws)).get("/v1/files/fil_x", headers=auth(ALICE))  # no authorizer claims

    assert response.status_code == 401


def lambda_event(method: str, path: str, sub: str | None, body: dict[str, Any] | None = None) -> dict[str, Any]:
    """An HTTP API (payload 2.0) event as API Gateway sends it, with the authorizer's claims if `sub` is given."""
    event: dict[str, Any] = {
        "version": "2.0",
        "routeKey": "ANY /v1/{proxy+}",
        "rawPath": path,
        "rawQueryString": "",
        "headers": {"content-type": "application/json"},
        "requestContext": {
            "http": {"method": method, "path": path, "protocol": "HTTP/1.1", "sourceIp": "127.0.0.1", "userAgent": "pytest"},
            "requestId": "test-request-id",
            "stage": "$default",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }
    if sub:
        event["requestContext"]["authorizer"] = authorizer_event(sub)["requestContext"]["authorizer"]
    return event


def test_lambda_reads_the_caller_from_authorizer_claims(aws: Settings) -> None:
    """Through Mangum, as on AWS: the user's Cognito `sub` becomes their tenant, and the S3 key's prefix."""
    handler = Mangum(create_app(aws), lifespan="off")
    body = {"name": "cube_10mm.stl", "size_bytes": 1397, "content_type": "model/stl"}

    response = handler(lambda_event("POST", "/v1/files", ALICE_SUB, body), object())  # type: ignore[arg-type]

    assert response["statusCode"] == 201
    assert json.loads(response["body"])["upload_fields"]["key"].startswith(f"{ALICE_SUB}/")


def test_lambda_answers_cors_preflight_without_a_token(aws: Settings) -> None:
    """The OPTIONS route has no JWT check, so the app must answer preflight itself: allowed origin only."""
    handler = Mangum(create_app(aws), lifespan="off")
    preflight = {"access-control-request-method": "POST", "access-control-request-headers": "authorization,content-type"}

    def ask(origin: str) -> dict[str, Any]:
        event = lambda_event("OPTIONS", "/v1/files", sub=None)
        event["routeKey"] = "OPTIONS /v1/{proxy+}"
        event["headers"] = {"origin": origin, **preflight}
        return handler(event, object())  # type: ignore[arg-type]

    allowed = ask("http://localhost:5173")
    assert allowed["statusCode"] == 200
    assert allowed["headers"]["access-control-allow-origin"] == "http://localhost:5173"
    assert "authorization" in allowed["headers"]["access-control-allow-headers"].lower()

    other = ask("https://evil.example")
    assert other["statusCode"] == 400
    assert "access-control-allow-origin" not in other["headers"]


def test_lambda_without_authorizer_claims_is_401(aws: Settings) -> None:
    handler = Mangum(create_app(aws), lifespan="off")

    response = handler(lambda_event("GET", "/v1/files/fil_x", sub=None), object())  # type: ignore[arg-type]

    assert response["statusCode"] == 401

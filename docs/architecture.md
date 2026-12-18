# Architecture

How a CAD tool gets an instant quote and DFM (design for manufacturing) feedback from a cloud
service, step by step, with the reason behind each design choice.

## The pieces

```mermaid
flowchart LR
    subgraph Client["CAD plugin (React simulator)"]
        UI[Instant Quote panel]
    end

    subgraph API["API: API Gateway HTTP API + Lambda (FastAPI)"]
        Files["/v1/files"]
        Quotes["/v1/quotes"]
    end

    S3[(S3 bucket<br/>private, 1-day lifecycle)]
    Up[on_file_uploaded<br/>Lambda]
    FQ[[file queue<br/>SQS + DLQ]]
    DFM[DFM worker<br/>Lambda]
    QQ[[quote queue<br/>SQS + DLQ]]
    QW[quote worker<br/>Lambda]

    subgraph DB["DynamoDB"]
        FT[(files)]
        AT[(analyses<br/>sha256 + dfm version)]
        QT[(quotes)]
        IT[(idempotency keys)]
    end

    UI -- "1-2. POST /v1/files (metadata)" --> Files
    Files -- "pre-signed POST" --> UI
    UI -- "3. upload bytes directly" --> S3
    S3 -- "4. object created" --> Up
    Up -- "mark uploaded" --> FT
    Up --> FQ
    FQ -- "5" --> DFM
    DFM -- "download" --> S3
    DFM -- "once per file hash" --> AT
    DFM -- "mark analyzed" --> FT
    UI -- "6. POST /v1/quotes + Idempotency-Key" --> Quotes
    Quotes --> IT
    Quotes --> QT
    Quotes --> QQ
    QQ -- "7" --> QW
    QW -- "read only" --> AT
    QW -- "ready + price" --> QT
    QW -. "8. quote.ready (WebSocket locally)" .-> UI
    UI -- "9. GET /v1/quotes/{id}" --> Quotes
```

## The flow in 9 steps

1. **Export.** In a real tool the plugin exports STL or STEP: locally from the CAD session, on a PLM
   server, or in the vendor's cloud. Here the user picks a file in the React "plugin simulator".
2. **Register.** `POST /v1/files` sends only name, size and content type. The API saves a file record
   (`awaiting_upload`) and returns a file ID plus a pre-signed S3 POST form for exactly one key,
   valid 15 minutes.
3. **Upload direct.** The browser posts the file straight to the private bucket. The API never carries
   the bytes: no Lambda payload limits (6 MB), no paying for Lambda time while bytes stream.
4. **React to arrival.** S3's "object created" event invokes the small `on_file_uploaded` Lambda. It
   reads the file ID from the key, marks the record `uploaded` and puts "analyze this file" on the
   **file queue**.
5. **Analyze once, early.** The **DFM worker** reads the file queue, downloads the file, hashes it,
   and looks up `(sha256, dfm-v3)` in the **analysis store**. On a miss it measures the geometry and
   runs the DFM checks (build volume, watertight; holes for STEP), saves the result, and marks the
   file `analyzed`. This usually finishes before the user even picks a material.
6. **Request a quote.** `POST /v1/quotes` with file IDs, material, process, quantity and an
   `Idempotency-Key` header returns **202** with a quote ID and `status_url` at once, and puts
   "price this quote" on the **quote queue**.
7. **Price it.** The **quote worker** reads the analysis from the store. If it isn't there yet, the
   message is re-queued with a 2-second delay (up to 30 tries). Then it computes price and lead time,
   records the DFM version, sets `valid_until`, and marks the quote `ready`, or `failed` for a part
   with DFM errors.
8. **Notify.** Locally, a WebSocket pushes `quote.ready` to the panel. On AWS the panel polls (see
   below). Partners can get the same event as an HMAC-signed webhook.
9. **Show results.** The panel calls `GET /v1/quotes/{id}` and shows price, lead time and DFM
   warnings. The same call is the polling fallback, so the push channel is only an optimization.

### One change from the brief

The project brief ([CLAUDE.md](../CLAUDE.md)) has S3 sending "object created" to the file queue. Here S3 invokes the tiny
`on_file_uploaded` Lambda directly, and that Lambda feeds the file queue. Reasons:
- the status flips to `uploaded` straight away (the panel shows progress), before analysis starts;
- the queue (buffering, retries, DLQ) sits in front of the slow, CPU-heavy step, where it matters;
- it gives the three worker Lambdas the brief asks for, with two SQS-triggered.

S3 retries failed async invocations twice. A stricter design would put S3 → SQS → handler; the
trade-off is one more queue.

## The API

| Call | Sends | Returns |
|---|---|---|
| `POST /v1/files` | `name`, `size_bytes`, `content_type`; `Authorization: Bearer` | **201** `file_id`, `upload_url`, `upload_method`, `upload_fields`, `expires_at` |
| `POST` to `upload_url` | `upload_fields` then `file`, as multipart form | **204** from S3 (or `/local/uploads` locally) |
| `GET /v1/files/{id}` | | **200** `status` (`awaiting_upload` → `uploaded` → `analyzing` → `analyzed` / `failed`), `analysis` when ready, `sha256`, `dfm_version` |
| `POST /v1/quotes` | `file_ids`, `material`, `process`, `quantity`; `Idempotency-Key` | **202** `quote_id`, `status: processing`, `status_url` |
| `GET /v1/quotes/{id}` | | **200** `status` (`processing`, `ready`, `failed`, `expired`), `unit_price_usd`, `total_usd`, `lead_time_days`, `lines`, `warnings`, `valid_until`, `dfm_version` |
| `GET /health` | | **200** `{"status":"ok"}` |
| WebSocket `/v1/notifications` (local only) | first message `{"type":"auth","token":...}` | `{"type":"quote.ready", "event_id", "quote_id", ...}` |

Errors use FastAPI's shape, `{"detail": ...}`: **400** bad input (file type, size), **401** no or bad
token, **404** not found *or not yours*, **409** file not uploaded yet, **422** validation, failed
file, or idempotency mismatch, **429** daily limit reached (per tenant: files and quotes per UTC day,
with `Retry-After`). Every response carries `X-Correlation-ID`.

Interactive docs: `http://localhost:8000/docs` (use **Authorize** with `dev-acme-alice`). On AWS the
app serves no `/docs`, `/redoc` or `/openapi.json`: the route they'd use takes no token, so they'd be public.

## Design rules, and why

| Rule | Where | Why |
|---|---|---|
| `/v1` in every path | `files.py`, `quotes.py` | Plugins in the field update slowly. A breaking change ships as `/v2` while `/v1` keeps serving old installs. |
| Token in `Authorization`, never in the URL | `auth.py` | URLs land in browser history, proxy and access logs. One dependency (`get_caller`) does the check: dev tokens locally, Cognito JWT claims on AWS (verified by API Gateway before Lambda runs). Adding Google sign-in touched only that function. |
| 404, not 403, for someone else's file or quote | `get_owned_file`, `get_owned_quote` | A 403 confirms the ID exists. Same answer for "missing" and "not yours" means IDs can't be probed. |
| Ownership by tenant, not user | same | Colleagues in one organisation share parts and quotes; organisations never see each other's. |
| Tenant prefix in keys: `{tenant}/{file_id}/{name}` | `storage.py` | IAM, lifecycle rules and audits can work per tenant, and the file ID is readable from the key. |
| Pre-signed POST with `content-length-range` | `S3Storage.presign_upload` | A pre-signed PUT can't cap the size; a POST policy can. The client can't upload more than it declared, to any other key, or after 15 minutes. |
| `.stl` only (plus `.step`/`.stp` with STEP support), else 400 | `files.py` | Reject early and cheaply, before any upload. |
| Idempotency: `(tenant, key)` → `(body hash, quote_id)`, 24 h | `quotes.py`, `store.py` | Plugins retry on timeouts. Same key + same body replays the first quote; same key + different body is a client bug (422). DynamoDB conditional put: two requests at once can't both win. |
| Two queues, one store | workers | Geometry is slow and per file; pricing is fast and per quote. They only meet in the analysis store, so re-quoting with another material or quantity never re-runs geometry. |
| Analysis key = SHA-256 + DFM version | `dfm_worker.py` | Identical uploads (very common: the same part re-exported) skip analysis. Bumping the version (`dfm-v2` → `dfm-v3`) never reuses stale results, and each quote records which version produced its warnings. |
| Look up by key or ID, never scan | `store.py`, `on_file_uploaded.py` | Scans get slower and costlier as data grows; key lookups don't. |
| Quotes expire (`valid_until`, 7 days) | `quote_worker.py` | Material prices change. After that `GET` reports `expired`. Records are deleted after 30 days (TTL). |
| Correlation ID everywhere | `logs.py`, queue messages | One ID follows a request through the API, the queue and both workers: paste it into CloudWatch Logs Insights to see the whole story. |
| Structured JSON logs, no file contents | `logs.py` | Machine-searchable fields (`file_id`, `quote_id`, `analysis_cache`, `duration_ms`). CAD files are customer IP; even file names stay out of logs where possible. |
| Fake quotes say so | `pricing.py`, `is_fake: true` | Learning project: no number can be mistaken for an offer. |

## Local mode vs aws mode

Everything goes through small interfaces (`Store`, `AnalysisStore`, `BlobStorage`, `Queue`,
`Notifier`), and `services.py` picks the implementation, like an Angular providers array.

| | `APP_MODE=local` (default) | `APP_MODE=aws` |
|---|---|---|
| Records | in-memory dicts | DynamoDB (4 tables) |
| Files | in memory, `POST /local/uploads` checks an HMAC-signed policy like S3 does | S3 pre-signed POST |
| Queues | in-memory, drained by a background task (`LocalRunner`) | SQS → Lambda triggers |
| Upload event | the upload endpoint calls `on_file_uploaded` | S3 event notification |
| Push | WebSocket `/v1/notifications` | none yet: clients poll |

Tests run in local mode, plus `moto` tests for the AWS wrappers and a full aws-mode flow against
moto, so `make test` never needs an AWS account.

## Notifications on AWS

API Gateway **HTTP** APIs can't hold WebSockets, so the deployed panel polls `GET /v1/quotes/{id}`
with backoff (0.5 s → 4 s). The next step would be an API Gateway **WebSocket** API: `$connect`
authenticates and stores `(tenant_id, connection_id)` in DynamoDB, `$disconnect` removes it, and
the quote worker calls `apigatewaymanagementapi.post_to_connection` for the tenant's connections.
Polling stays as the fallback either way.

Partner servers can get the same events as webhooks (`app/webhooks.py`): JSON body with an
`event_id`, header `X-Signature: t=<unix>,v1=<HMAC-SHA256("<t>.<body>")>`, 5-minute replay window,
retries with exponential backoff, no retry on 4xx. In production deliveries would get their own
queue and DLQ, and each partner its own secret.

## STEP support: zip vs image Lambda

STEP files hold an exact B-Rep, so volume and area are exact and holes can be found (cylindrical
faces that face their axis and wrap 360°). Reading STEP needs Open CASCADE (build123d + OCP),
about 700 MB installed.

| | Zip Lambda (current) | Container-image Lambda | ECS/Fargate task |
|---|---|---|---|
| Size limit | 250 MB unzipped, layers included: **too small** | 10 GB | none |
| Cold start | fast | slower (large image; Lambda caches it) | task start ~30-60 s, or keep one running |
| Cost when idle | 0 | 0, plus ECR storage (~$0.10/GB-month) | 0 if scaled to zero, otherwise per hour |
| Max run time | 15 min | 15 min | unlimited |
| Fits this design | STL only | **yes, same SQS trigger, just a different package** | for very heavy files |

Choice: keep the API and the small workers as zip Lambdas, and make only the **DFM worker** a
container image when STEP is needed (`api/docker/dfm-worker-step.Dockerfile`). To switch it in
`template.yaml`:

```yaml
  DfmWorkerFunction:
    Type: AWS::Serverless::Function
    Properties:
      PackageType: Image          # instead of Handler/Runtime/CodeUri
      MemorySize: 2048            # OCC is happier with more memory (and gets more CPU)
      ...
    Metadata:
      DockerTag: step
      DockerContext: .
      Dockerfile: docker/dfm-worker-step.Dockerfile
```

…set `STEP_ENABLED: "true"` on `ApiFunction` so it accepts `.step`/`.stp`, and let SAM create the
ECR repository (`sam deploy --resolve-image-repos`). Locally, `make install-step` is all it takes.

## What a real system would add

- **Redis (ElastiCache) in front of the analysis store** for sub-millisecond reads on hot parts. Not
  used here: it isn't serverless and costs money even when idle. `AnalysisStore` is an interface, so
  a read-through cache slots in without touching the workers.
- **Organisation tenants and roles**: today each Google user is their own tenant. A real system would
  map users to their organisation (Cognito groups, a custom attribute, or the customer's own IdP via
  SAML/OIDC) and check scopes per route. Only `get_caller` changes.
- **Per-partner rate limits and quotas** (API Gateway usage plans or a token bucket per tenant),
  instead of one shared throttle.
- **Multipart upload** for big assemblies (S3 multipart with pre-signed part URLs, resumable).
- **Malware scanning** of uploads before analysis (S3 → scanner → only then the file queue).
- **CloudTrail data events** on the bucket, and an audit log of who quoted what.
- **Retention policy** per customer (CAD files are IP): configurable lifecycle, deletion on request.
- **EKS or ECS workers scaled by queue length** (KEDA on `ApproximateNumberOfMessages`) for heavy
  CAD kernels, GPU meshing, or jobs longer than 15 minutes.
- **Transactional writes** (`TransactWriteItems`) for the idempotency key and the quote record,
  so a crash between the two can't leave a key pointing at nothing.
- **Real pricing**: machine capacity, nesting, material stock, a pricing service with its own versions.
- **OpenAPI-generated client types** instead of hand-written TypeScript mirrors.
- **Observability**: X-Ray traces and dashboards. (The template already has alarms on request volume,
  4xx/5xx and DLQ depth.)

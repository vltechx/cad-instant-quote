# cad-instant-quote

> **Personal learning project.** Every quote is **FAKE**: the rates are invented and no price is a real
> offer. It isn't used in production and isn't affiliated with any company.

An engineer clicks **Get quote** inside a CAD tool (SolidWorks, NX, Fusion, Onshape or similar) and,
within seconds, sees a price, a lead time and DFM (design for manufacturing) warnings, without
leaving the CAD tool. This repo builds that flow end
to end, the way a manufacturing marketplace might serve a CAD plugin. The part file goes straight
to private storage. Its geometry is analyzed once, in the background, and that analysis is reused
for every later quote. Each quote is priced asynchronously, and the plugin polls for the result. A
React app, the **CAD plugin simulator**, stands in for the plugin; a real plugin would be C#/C++
with an embedded web panel. The backend runs on AWS serverless (API Gateway, Lambda, S3, SQS,
DynamoDB) and also fully locally with no AWS account.

## Tech stack

- **Languages:** Python 3.12, TypeScript (strict)
- **Frameworks and libraries:** FastAPI + Pydantic v2 (on Lambda via Mangum), boto3, trimesh + numpy for STL geometry, React 19 + Vite + TanStack Query; optional build123d (Open CASCADE) for STEP
- **AWS services:** API Gateway (HTTP API), Lambda (arm64), S3, SQS with dead-letter queues, DynamoDB, CloudWatch Logs, IAM; deployed with AWS SAM
- **Testing tools:** pytest, pytest-cov, moto (fake AWS), mypy (strict), Playwright, `tsc`

## Architecture

```mermaid
flowchart TB
    C["CAD plugin simulator<br/>(React)"]
    API["HTTP API<br/>(FastAPI on Lambda)"]
    S3[("S3<br/>private uploads")]
    U["on_file_uploaded<br/>(Lambda)"]
    FQ[["file queue<br/>SQS + DLQ"]]
    D["DFM worker<br/>(Lambda)"]
    AS[("analysis store<br/>DynamoDB<br/>key = SHA-256 + DFM version")]
    QQ[["quote queue<br/>SQS + DLQ"]]
    Q["quote worker<br/>(Lambda)"]
    QT[("quotes table<br/>DynamoDB")]

    C -- "1-2 POST /v1/files" --> API
    C -- "3 upload (pre-signed POST)" --> S3
    S3 -- "4 object created" --> U --> FQ --> D
    D -- "5 measure + DFM checks" --> AS
    C -- "6 POST /v1/quotes" --> API -- "job" --> QQ --> Q
    AS -. "7 read analysis" .-> Q
    Q -- "8 price, mark ready" --> QT
    C -- "9 GET /v1/quotes/{id} (poll)" --> API
    QT -. "read" .-> API
```

Geometry and pricing are separate pipelines that meet only in the analysis store. A file is analyzed
once; quoting it again with another material or quantity only re-runs pricing. More detail and the
trade-offs are in [docs/architecture.md](docs/architecture.md).

## The flow in 9 steps

1. **Export:** the user picks a STEP or STL file. In this repo that's the simulator's file picker.
2. **Register:** `POST /v1/files` sends only name, size and type. The API returns a file ID and a
   pre-signed upload form, valid for 15 minutes.
3. **Upload direct:** the browser posts the file straight to private S3. The API never carries the bytes.
4. **React to arrival:** S3 fires "object created". A small Lambda marks the file `uploaded` and puts
   a job on the file queue.
5. **Analyze once, early:** the DFM worker measures the part, runs the DFM checks and stores the result
   by file SHA-256 + DFM version. This often finishes before anyone asks for a price.
6. **Request a quote:** `POST /v1/quotes` (with an `Idempotency-Key`) returns **202** and a quote ID at
   once, and queues a pricing job.
7. **Price it:** the quote worker reads the stored analysis. If it isn't ready yet, the job is
   re-queued with a short delay.
8. **Mark ready:** the quote worker saves price, lead time and warnings. Locally it also pushes
   `quote.ready` over a WebSocket.
9. **Show results:** the client calls `GET /v1/quotes/{id}` (on AWS by polling with backoff) and shows
   price, lead time and the DFM checklist.

## API

| Call | Sends | Returns |
|---|---|---|
| `POST /v1/files` | name, size_bytes, content_type; bearer token | **201** file_id, upload_url + signed fields, expires_at |
| `GET /v1/files/{id}` | file ID | **200** status `awaiting_upload` → `uploaded` → `analyzing` → `analyzed` / `failed`, plus the analysis |
| `POST /v1/quotes` | file_ids, material, process, quantity; `Idempotency-Key` header | **202** quote_id, status `processing`, status_url |
| `GET /v1/quotes/{id}` | quote ID | **200** status, unit price, total, lead time, DFM warnings, `valid_until`, `dfm_version` |
| `GET /health` | nothing | **200** `{"status": "ok"}` |

Errors: 400 bad input, 401 missing or bad token, 404 not found *or not yours*, 409 file not uploaded
yet, 422 validation or idempotency mismatch. Interactive docs at `/docs` when running.

## Design decisions

- **`/v1` in every path.** A breaking change ships as `/v2` while plugins already installed keep using `/v1`.
- **Token in the `Authorization` header, never in the URL.** URLs end up in logs and browser history.
  One dependency (`get_caller`) maps the token to `{tenant_id, user_id}`, so OAuth/JWT would replace
  only that.
- **404, not 403, plus tenant isolation.** Another organisation's file or quote looks exactly like one
  that doesn't exist, so IDs can't be probed. Ownership is checked per tenant, not just per user.
- **Tenant-prefixed S3 keys** `{tenant_id}/{file_id}/{name}`. They allow per-tenant policies and
  audits, and the file ID comes from the key without a table scan.
- **Pre-signed POST with a size limit.** The signed policy pins the key, the content type and
  `content-length-range`, so S3 itself rejects a bigger file. It expires in 15 minutes.
- **Idempotency keys with a TTL.** `(tenant, key)` is stored with a hash of the body for 24 hours.
  The same body returns the first quote; a different body gets 422. A DynamoDB conditional put makes
  two simultaneous retries create one quote.
- **Two queues, one analysis store.** Geometry runs once per file and pricing once per quote. The
  analysis key is **file SHA-256 + DFM version**: identical uploads skip analysis, a new DFM version
  never reuses stale results, and every quote records the version behind its warnings.
- **Dead-letter queues.** After 3 failed tries a message moves to a DLQ instead of retrying forever.
  The SQS triggers report partial batch failures, so one bad message doesn't retry the whole batch.
- **Quotes expire.** Each quote has `valid_until` (7 days), and after that it reads `expired`.
  Records are deleted after 30 days (DynamoDB TTL).
- **Correlation IDs.** `X-Correlation-ID` is accepted or created, returned in the response, carried in
  both queue messages, and written on every log line. One ID follows a request through all four
  Lambdas.
- **Polling on AWS, WebSocket locally.** API Gateway HTTP APIs don't do WebSockets, so on AWS the
  client polls with backoff (the same `GET` is the fallback everywhere). An API Gateway WebSocket API
  is the documented next step.
- **Abuse and cost limits.** Throttling caps the rate, not the monthly total, so there are several
  layers: the API is throttled to 5 req/s (burst 10) on every route; the API Lambda and the upload
  trigger have reserved concurrency and each worker is capped at 2 by its SQS trigger; bodies over
  64 KB get 413 before parsing or the token check; IDs over 64 characters get 422; and five
  CloudWatch alarms (request volume, 4xx, 5xx, each DLQ) email you through SNS. All within the free tier.
- **No Redis, on purpose.** A real system would cache analyses in Redis, but ElastiCache isn't
  serverless and bills while idle. The store sits behind an interface, so Redis could go in front later.

## Run it locally (no AWS needed)

Needs Python 3.12, Node 22 and `make`. Local mode uses an in-memory store and queues, and a local
endpoint that stands in for S3.

```bash
# terminal 1: the API
cd api
make install        # creates .venv, installs packages
make test           # strict type check + all tests
make run            # http://localhost:8000/docs

# terminal 2: the CAD plugin simulator
cd client
npm install
npm run dev         # http://localhost:5173
```

Try it in the browser:

| Pick | Result |
|---|---|
| `api/samples/cube_10mm.stl`, then **Get quote** | $25.30, 5 days, no warnings |
| Same part, switched to resin × 30 | $38.50, 4 days, instantly (the log says `priced without touching geometry`) |
| `api/samples/open_box_10mm.stl` | "not watertight" warning, still quoted |
| `api/samples/bar_400x20x20mm.stl` | "exceeds build volume" error, no quote |
| **Debug** → switch to bob @ globex | the same file and quote now return 404 |

Optional: `make install-step` (about 700 MB) adds STEP/STP support locally through build123d / Open CASCADE.

## Deploy to AWS (optional)

Prerequisites: an AWS account with the AWS CLI signed in, the [AWS SAM CLI](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html),
Docker (SAM builds inside a Lambda-like container) and Python 3.12.

```bash
cd api
make tokens >> .env     # random bearer tokens for the cloud API (.env is never committed)
echo 'ALARM_EMAIL=you@example.com' >> .env   # optional: where alarms send email (confirm the first one)
make deploy             # tests, sam build, then sam deploy (shows the change set and asks first)
make delete             # removes everything again
```

Then point the client at it in `client/.env.local` (never committed), using the `ApiUrl` output and
your tokens: see [client/.env.example](client/.env.example).

**What it creates** in us-east-2 (change it in `samconfig.toml`):
- an HTTP API (throttled to 5 req/s, burst 10, on every route);
- four arm64 Lambdas, each with its own least-privilege role and a 14-day log group. The API and the
  upload trigger have reserved concurrency (2 each); the two workers are capped at 2 by their SQS triggers;
- one private S3 bucket (encrypted, public access blocked, HTTPS only, uploads deleted after 1 day);
- two SQS queues, each with a dead-letter queue;
- four on-demand DynamoDB tables (TTL deletes files and quotes after 30 days, idempotency keys after 24 hours);
- five CloudWatch alarms and one SNS topic: more than 3,000 requests in an hour, a burst of 4xx
  (throttled or bad tokens), any run of 5xx, and a message in either DLQ. Five of the ten free alarms.

**Expected cost: under $1/month while idle**, and a few dollars at most with regular testing. The only
steady cost is the SQS triggers polling while idle, roughly 0.6–1M requests a month per queue against
1M free; Lambda, API Gateway and DynamoDB are pay per request. **Tip:** before deploying, create a $5
monthly budget alarm (Billing → Budgets) with email alerts at 80% and 100%. If your account's Lambda
concurrency limit is only 10, use `make deploy RESERVED_CONCURRENCY=0` (AWS keeps 100 unreserved,
so the two reservations need a limit of at least 104).

I deployed it to my own account to smoke-test it. Prices, cache hits, tenant 404s and idempotent
retries matched the local run. There's no public demo.

## Testing

| Level | Command | What it covers |
|---|---|---|
| Unit | `make test-unit` | Geometry (volume, bounding box, watertight, build-volume fit), pricing, request validation, the auth token parser, hashing and the analysis key, idempotency claims, storage keys, correlation IDs, the SAM template's DLQ, bucket, concurrency, TTL and alarm settings |
| Integration | `make test-integration` | Every API route with the in-memory store and queues; request size (413) and ID length (422) limits, also through the Lambda handler; the upload handler and both workers (dedupe, re-queue, dead letters, duplicates); notifications and signed webhooks; the AWS wrappers against `moto` (pre-signed POST policy, SQS, DynamoDB conditional writes and TTL) |
| End-to-end (API) | `make test-e2e` | The whole flow in local mode: register → upload → storage event → DFM worker → analyzed → POST quote → quote worker → ready, with one correlation ID followed through both queues and every log line |
| End-to-end (browser) | `cd client && npm run test:e2e` | Playwright starts the API and the client, picks `cube_10mm.stl` in a real browser and waits for $25.30 |
| Client types | `cd client && npm run typecheck` | Strict TypeScript for the app and the browser test |
| Coverage | `make coverage` | All Python tests, with branch coverage per module (HTML report in `api/htmlcov/`) |

`make test` runs strict `mypy` and then every Python test. No test needs AWS credentials. STEP tests
skip unless `make install-step` was run. The browser test uses your installed Google Chrome; without
it, run `npx playwright install chromium` and set `E2E_BROWSER_CHANNEL=chromium`.

## Limitations, and what a real system would add

This is a teaching-sized system, not a product. The main gaps:

- **Auth:** the bearer tokens are fixed dev tokens. A real system would use OAuth/OIDC with JWTs,
  checked by an API Gateway authorizer.
- **Caching:** analyses live in DynamoDB only. A real system would put a Redis cache in front.
- **Push on AWS:** the client polls. An API Gateway WebSocket API would push `quote.ready`.
- **Big files:** a single pre-signed POST, capped at 50 MB. Large assemblies need multipart,
  resumable uploads.
- **Abuse limits:** one global API throttle shared by everyone, plus concurrency caps and request
  limits. A real system would add per-partner rate limits and quotas.
- **STEP on AWS:** the deployed DFM worker handles STL. STEP needs the worker as a container-image
  Lambda (Open CASCADE is too big for a zip). The Dockerfile and steps are in
  [docs/architecture.md](docs/architecture.md#step-support-zip-vs-image-lambda).
- **Audit and data handling:** a real system would add CloudTrail data events, an audit log, and a
  per-customer retention policy for CAD files (they're IP), plus malware scanning of uploads.
- **Scale-out:** a real system would run heavy geometry kernels on ECS/EKS workers scaled by queue
  length.
- **Pricing:** invented rates (a setup fee plus volume × rate × quantity). Real pricing depends on
  machines, nesting, materials and demand.

## Layout

```
api/                 Python 3.12, FastAPI, Pydantic v2, boto3, trimesh
  app/               routes, auth, models, store/storage/queue wrappers (local + AWS), workers
  tests/             pytest: unit, integration (incl. moto), end-to-end
  samples/           small STL and STEP parts used by tests and the demo
  template.yaml      AWS SAM: every resource listed above
  docker/            DFM worker image with STEP support (not deployed by default)
client/              Vite + React 19 + TypeScript + TanStack Query: the CAD plugin simulator
  e2e/               Playwright browser test
docs/architecture.md the 9 steps, design rules with the "why", trade-offs, next steps
CLAUDE.md            the project brief and working rules used while building it
```

## How it was built

I built this as a personal learning project with [Claude Code](https://claude.com/claude-code),
in small phases, and reviewed every change. The geometry analysis and pricing modules were copied
from an earlier project of mine,
[test-gen-agent](https://github.com/vltechx/test-gen-agent) (`part-analyzer-api`).

## License

[MIT](LICENSE)

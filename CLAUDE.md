# cad-instant-quote

Personal learning project: instant quotes and DFM feedback from a CAD plugin, with a FastAPI + AWS serverless backend.

## Working rules
- **Small steps.** One phase at a time, then stop, summarise, and wait for "next".
- **Explain every file** created and why, in plain words. Map Python ideas to TypeScript/Node, and
  React ideas to Angular, where it helps.
- Type hints everywhere in Python; strict TypeScript. Keep functions small.
- Tests must pass before stopping (`make test` in `api/`, `npm run typecheck` in `client/`).
- Never commit secrets, `.env`, `.env.local`, AWS account IDs or real customer data.
  Quotes are **fake** and must say so.
- Prefer the simplest thing that shows the idea. No over-engineering.
- Before any step that creates or changes AWS resources, say what it creates and what it may cost,
  and wait for an OK.
- Git: commit locally in small, logical commits. No remote yet (GitHub upload comes later).
- Never run `make deploy` / `sam deploy` or push to GitHub unless asked: both are the owner's call.

## Goal
An engineer clicks "Get quote" in a CAD tool and sees a price, lead time and DFM warnings in seconds,
without leaving the CAD tool. This repo builds that flow end to end, with a React app standing in for
the CAD plugin:

1. **Export STEP or STL** (in the real world: locally in CAD, on the server in PLM, or in the vendor's
   cloud). Here: the user picks a file in the React "plugin simulator".
2. **Register the file:** `POST /v1/files` sends only name, size and content type. The API saves a file
   record and returns a file ID plus a pre-signed S3 upload link for one key, valid 15 minutes.
3. **Upload direct:** the client uploads the file straight to a private S3 bucket. The API never
   carries the bytes.
4. **React to arrival:** S3 sends "object created" to the **file queue** (SQS). A handler reads the
   file ID from the key and marks the record `uploaded`.
5. **Analyze once, early:** the **DFM worker** reads the file queue, downloads the file, measures the
   geometry, runs DFM checks and saves the result in the **analysis store**, keyed by
   **file hash + DFM version**. It runs once per file, often before the user asks for a price.
6. **Request a quote:** `POST /v1/quotes` carries file IDs, material, process and quantity, plus an
   `Idempotency-Key` header. It returns **202** and a quote ID at once, and puts the job on the
   **quote queue**.
7. **Price it:** the **quote worker** reads the analysis from the store (if it isn't ready yet,
   re-queue with a short delay), computes price and lead time, saves the quote and marks it `ready`.
8. **Notify:** push "quote ready" to the client (WebSocket locally; see phase 8 for AWS). Partner
   servers would get a signed webhook (stretch goal).
9. **Show results:** the client calls `GET /v1/quotes/{id}` and shows price, lead time and DFM
   warnings. The same call is the **polling fallback**.

## The API (versioned from day one)

| Call | Sends | Returns |
|---|---|---|
| `POST /v1/files` | name, size_bytes, content_type; bearer token in the header | 201: file_id, upload_url, upload fields/headers, expires_at |
| `PUT` or `POST` to the pre-signed URL | the file itself, straight to S3 | 200/204 from S3 |
| `GET /v1/files/{id}` | file ID | 200: status `awaiting_upload` → `uploaded` → `analyzing` → `analyzed` / `failed`, plus the analysis when ready |
| `POST /v1/quotes` | file_ids, material, process, quantity; `Idempotency-Key` header | 202: quote_id, status `processing`, status_url |
| `GET /v1/quotes/{id}` | quote ID | 200: status, unit price, total, lead time, DFM warnings, `valid_until`, `dfm_version` |
| `GET /health` | nothing | 200 `{"status":"ok"}` |

## Design rules
- **`/v1` in every path.** A breaking change would go to `/v2` while `/v1` keeps running.
- **Token in the `Authorization` header, never in the URL.** Locally a simple dev token maps to a
  caller `{tenant_id, user_id}`. Keep the check in one dependency (`get_caller`) so real OAuth/JWT can
  replace it later.
- **404, not 403,** for a file or quote that belongs to someone else, so IDs can't be probed.
  Ownership is checked by **tenant** (organisation), not just user.
- **Tenant prefix in S3 keys:** `{tenant_id}/{file_id}/{original_name}`.
- **Pre-signed POST with a size limit:** `generate_presigned_post` with a `content-length-range`
  condition, so the client can't upload more than it declared. Expiry 15 minutes.
- **Allowed types:** `.stl` now (`.step`/`.stp` in phase 9). Reject others with 400.
- **Idempotency:** store `(tenant_id, Idempotency-Key) → quote_id` with a hash of the request body and
  a 24-hour TTL. Same key and same body returns the first quote; same key with a different body
  returns 422. In DynamoDB use a conditional put so two requests at once can't both create a quote.
- **Two queues, one store:** geometry once per file, pricing once per quote. They meet only through the
  analysis store. Re-quoting the same part with a new material or quantity must not re-run geometry.
- **Analysis key = file SHA-256 + DFM version** (for example `dfm-v1`). An identical upload skips
  analysis. Bumping the DFM version never reuses stale results, and every quote records which version
  produced its warnings.
- **Look up the file by its S3 key or ID,** never by scanning all records.
- **Quotes expire:** set `valid_until` (for example 7 days). Prices are never cached long.
- **Correlation ID:** accept or create an `X-Correlation-ID` header, log it in every step (API, queue
  message, workers), and return it.
- **Errors:** 400 bad input, 404 not found or not yours, 409 file not uploaded yet, 422 validation or
  idempotency mismatch, 429 daily limit reached. FastAPI's error shape.
- **Logging:** structured JSON logs with correlation ID, file ID, quote ID. No file contents in logs.

## Stack
- **API and workers:** Python 3.12, FastAPI, Pydantic v2, boto3, trimesh + numpy (STL), pytest.
- **AWS (via AWS SAM):** API Gateway HTTP API + Lambda (Mangum) for the API; S3 (private, SSE-KMS or
  SSE-S3, block public access, lifecycle rule deleting uploads after 1 day); two SQS queues with
  dead-letter queues; two worker Lambdas triggered by SQS; DynamoDB tables for files, quotes, analyses
  and idempotency keys (on-demand billing, TTL on idempotency and old quotes).
- **Client:** Vite + React 19 + TypeScript + TanStack Query; three.js for the STL preview (lazy chunk).
- **Tooling:** `api/Makefile` with `make help` (default), `venv`, `install`, `run`, `test`, `build`,
  `deploy`, `delete`, `clean`. `.env.example` with placeholders.

Redis (ElastiCache) is part of the real design for speed, but it's not serverless and costs money even
when idle, so here the analysis store is **DynamoDB only**, behind a small interface so Redis could be
added in front later. The README says so.

## Reused code
Copied (not rewritten) from `github.com/vltechx/test-gen-agent`:
- `part-analyzer-api/app/analysis.py` → `api/app/analysis.py` (DFM worker core)
- `part-analyzer-api/app/pricing.py` → `api/app/pricing.py` (quote worker core)
- `part-analyzer-api/app/models.py` → `api/app/models.py` (extend, keep field names)
- `part-analyzer-api/samples/*.stl` and tests → `api/samples/`, `api/tests/`
- Later: `template.yaml`, `samconfig.toml` (phase 7), `console/src/pages/PartAnalyzerPage.tsx` and
  `console/src/api/partAnalyzer.ts` (phase 5), `step-analyzer/` (phase 9).

## Folder layout
```
cad-instant-quote/
  CLAUDE.md
  README.md            # what it is, the diagram, how to run, design decisions
  docs/architecture.md # the 9 steps, the API table, the design rules above
  api/
    app/
      main.py          # FastAPI app, routers, Mangum handler
      auth.py          # get_caller (dev token now, JWT later)
      models.py        # request/response models
      files.py         # /v1/files routes
      quotes.py        # /v1/quotes routes
      storage.py       # S3 wrapper (pre-signed POST, download)
      store.py         # repository interface + DynamoDB and in-memory implementations
      queues.py        # SQS wrapper + in-memory implementation
      analysis.py      # copied from part-analyzer-api
      pricing.py       # copied from part-analyzer-api
      workers/
        on_file_uploaded.py  # S3 event → mark uploaded, enqueue analysis
        dfm_worker.py        # file queue → analysis store
        quote_worker.py      # quote queue → priced quote
    tests/
    samples/
    template.yaml
    samconfig.toml
    requirements.txt
    requirements-dev.txt
    Makefile
  client/              # React "CAD plugin simulator"
    src/...
    .env.example
```

## Local mode (no AWS needed for development)
- `APP_MODE=local`: in-memory or SQLite store, in-memory queues processed by a background task, and a
  local "upload" endpoint that mimics the pre-signed URL (clearly marked local-only). Everything works
  with `make run` and the client's `npm run dev`.
- `APP_MODE=aws`: real S3, SQS and DynamoDB from environment variables set by SAM.
- Tests run in local mode, so `make test` needs no AWS. A small number of tests use `moto` to check the
  AWS wrappers.

## Current state (all phases built; STL-only stack deployed)
- Commands: `cd api && make install && make test && make run`; `cd client && npm install && npm run typecheck && npm run dev`.
  `make install-step` adds STEP (build123d, ~700 MB). `make` lists everything.
- Tests: strict mypy + pytest (local mode, moto for AWS wrappers, STEP tests skip without build123d).
  Levels by marker: `make test-unit`, `make test-integration`, `make test-e2e`; `make coverage`.
  Browser test: `cd client && npm run test:e2e` (Playwright, uses installed Chrome, own ports 8010/5174).
- Public-repo prep (MIT license, neutral wording, README for readers) is done; pushing is the owner's call.
- Verified offline: `sam validate --lint`, `sam build` (one shared 118 MB build), `sam local invoke`
  of ApiFunction, the STEP DFM image (`api/docker/`) analyzing a STEP file on linux/arm64.
- Deployed 2026-12-10: stack `cad-instant-quote` in us-east-2, STL-only (zip DFM worker, no STEP
  image), reserved concurrency 2. Smoke-tested live (same prices as local, cache hits, 404 across
  tenants, idempotent retry). The API URL and tokens live only in gitignored `api/.env` and
  `client/.env.local`. `make delete` removes the stack.
- Change from the brief: S3 invokes `on_file_uploaded` directly; it feeds the file queue in front of
  the DFM worker (see docs/architecture.md, "One change from the brief").
- Abuse/cost limits (deployed 2026-12-11; alarm email confirmed): reserved concurrency on the upload trigger too,
  413 for bodies over 64 KB (before auth), 422 for IDs over 64 chars, files-table TTL 30 days, five
  CloudWatch alarms + SNS (email from `ALARM_EMAIL` in gitignored `api/.env`, NoEcho parameter).
  AWS Budgets: `MonthlyCostBudget` in template.yaml ($5/month, credits excluded, emails ALARM_EMAIL at 80% actual
  and 100% forecast). The account also has an older "My Zero-Spend Budget" that includes credits (never fires).
- Per-tenant daily limits (app/limits.py): 20 files and 50 quotes per UTC day in aws mode (template
  parameters; 0 = off, the local default), atomic count in a DynamoDB UsageTable with 2-day TTL, 429 +
  Retry-After. Idempotent replays and rejected requests don't count. The owner is exempt via
  `UNLIMITED_TENANTS` (Cognito sub, NoEcho param, value only in gitignored api/.env). Sign-in is meant to be open to any
  Google account (empty `ALLOWED_EMAILS` + Google app published). `make deploy` always passes
  AllowedEmails/WebAppOrigin/AlarmEmail (quoted): SAM keeps a left-out parameter's previous value.
- Google sign-in (deployed 2026-12-11, tested on localhost): Cognito Lite user pool, Google only, PKCE
  public client, JWT authorizer on `ANY /v1/{proxy+}` (`$default` stays public: /health; /docs, /redoc, /openapi.json are off in aws mode, not deployed yet), CORS in
  API Gateway. `OPTIONS /v1/{proxy+}` has no authorizer, else CORS preflight (no token) gets 401; the
  app answers it for allowed origins only. Google OAuth client lives in an existing Google Cloud project.
- Client hosted on Vercel (2026-12-11, Hobby plan, deployed with the Vercel CLI from `client/`, not
  connected to GitHub yet, so a push doesn't redeploy). `WEB_APP_ORIGIN` in api/.env holds its origins (comma-separated: Vercel URL + custom domain).
  The public site address (https://cadquote.vipin.lambat.org) is in the README as the live demo and in
  client/index.html's og: link-preview tags (owner's choice, 2026-12-17); still never commit the Vercel URL, the API URL or any other value from the .env files. Cognito remembers the last Google account:
  the sign-in card's "Try another account" ends the Cognito session after an allowlist refusal. aws mode: caller = Cognito `sub` (one tenant per user, access tokens only); DEV_TOKENS
  ignored. Allowlist via a V1_0 pre-token-generation Lambda (`ALLOWED_EMAILS`). Client: `VITE_AUTH_MODE`
  dev|cognito, oidc-client-ts + react-oidc-context, tokens in sessionStorage
  (a reload stays signed in; `useResumeSession` renews an expired access token with the refresh token on load). Google values only in api/.env.
- Sample parts in the client (`SampleButtons`, files in `client/public/samples/`, copies of `api/samples/`).
  Signed out (cognito mode), `PreviewCard` shows a sample or the visitor's own STL in 3D only: no API
  calls. In the plugin panel (signed in, or dev mode) a sample is uploaded like a picked file: DFM + quote.
  E2E tests in `signin.spec.ts` and `quote.spec.ts`.
- DFM is dfm-v2 (2026-12-17): five checks in one catalogue (`DFM_CHECKS` in analysis.py), and
  `Analysis.checks` lists each with passed/warning/error. Deployed 2026-12-17 (API via `make deploy`,
  client via Vercel CLI); files analyzed before that keep dfm-v1 results (client falls back to the warnings list).
- dfm-v3 (deployed 2026-12-17: API via `make deploy`, client via Vercel CLI; files analyzed earlier keep dfm-v2): THIN_WALLS replaces TOO_THIN. app/thickness.py casts a ray
  inward per triangle (numpy grid; rays capped at 10 mm; >250k triangles: 250k-ray sample, no stored map);
  `Analysis.wall_thickness.values` = base64, one byte per triangle in STL order (load_mesh uses
  process=False + merge_vertices so the order holds). Viewer paints thin triangles red. Samples:
  l_bracket_thin/thick_wall.stl (api/scripts/make_bracket_samples.py). Benchmarked in the Lambda arm64
  image at 1024 MB / 0.58 vCPU: 1M triangles ≈ 23-29 s, ~870 MB peak; the STL load alone peaks ~810 MB
  (pre-existing, trimesh). A pass on a sample carries `DfmCheck.note` ("Passed on a sample of N of M
  triangles."). Upload limit lowered 50 → 25 MB (API `MAX_UPLOAD_BYTES`, client `MAX_UPLOAD_MB`, checked
  in the browser before registering). Deploy order: API first, then client.
- Viewer (client/src/viewer/): `PartScene` (three.js, no React) with views, display modes, section
  plane, DFM highlights; `ViewerControls` (toolbars, section popover, dimensions bar); `geometry.ts`
  (volume, open edges, winding, bodies). "Show in 3D" state lives in App.tsx (`highlight`).
  Auto-highlight (2026-12-18): when the analysis arrives, PluginPanel shows the worst failed check by
  itself (`autoHighlight` in viewer/highlights.ts; once per file, so "Hide" sticks; unreliable or unkept
  thickness maps stay on demand). Deployed 2026-12-18 (client only, Vercel CLI).
- Extras beyond the brief: `mypy --strict` in `make test`; WebSocket auth by first message + Origin
  check; HMAC partner webhooks; `expired` quote status; multi-file quotes (one line per file).

## Phases (one per session; stop after each)
- [x] 1. **Setup.** Repo skeleton, CLAUDE.md, README stub, Makefile, venv, requirements, `GET /health`,
  one passing test. Copy `analysis.py`, `pricing.py`, `models.py` and the sample STLs, with tests passing.
- [x] 2. **Files API (local).** `POST /v1/files` and `GET /v1/files/{id}`; `get_caller`; 404-not-403;
  tenant prefix; type and size checks; local upload endpoint; tests.
- [x] 3. **DFM worker (local).** "File uploaded" handler, file queue, DFM worker writing to the analysis
  store by SHA-256 + DFM version; status moves to `analyzed`; dedupe test (same file twice → one analysis).
- [x] 4. **Quotes API (local).** `POST /v1/quotes` (202, idempotency rules), quote queue, quote worker
  (re-queue if analysis isn't ready), `GET /v1/quotes/{id}` with `valid_until` and `dfm_version`; tests
  for idempotency (same body, different body, two at once), 409 when not uploaded, re-quote without
  re-analysis.
- [x] 5. **React plugin simulator.** Single CAD-side-panel-style UI: pick file → live status steps →
  material, process, quantity → "Get quote" → price, lead time, DFM checklist. Polls with backoff; new
  Idempotency-Key per click; correlation ID in a "debug" drawer. Label: "CAD plugin simulator (a real
  plugin would be C#/C++ with an embedded web panel)".
- [x] 6. **AWS wiring.** `storage.py`, `queues.py`, DynamoDB store; pre-signed POST with
  content-length-range; moto tests. No deploy yet.
- [x] 7. **SAM deploy.** S3 bucket (private, encryption, block public access, 1-day lifecycle, CORS,
  event notification to the file queue), two SQS queues + DLQs, DynamoDB tables with TTL, API Lambda +
  HTTP API, three worker Lambdas, least-privilege IAM per function, log retention, throttling, reserved
  concurrency, AWS Budgets alarm suggestion. **Say what it creates and the expected monthly cost before
  `make deploy`.**
- [x] 8. **Notifications.** Local FastAPI WebSocket `/v1/notifications` pushing `quote.ready`. On AWS:
  polling by default, document API Gateway WebSocket as the next step. Stretch: HMAC-signed partner
  webhooks with retries and event IDs.
- [x] 9. **STEP support (stretch).** `.step/.stp` via `step-analyzer` (build123d / Open CASCADE); needs a
  container-image Lambda or ECS task. Explain the trade-off before building.
- [x] 10. **Polish.** README with Mermaid architecture diagram, design decisions with "why", "what a real
  system would add" (Redis, OAuth/JWT, per-partner rate limits, multipart upload, CloudTrail, retention
  policy, EKS workers scaled by queue length), and a 2-minute demo script.

## Definition of done
- `make test` and `npm run typecheck` pass.
- Locally: `samples/cube_10mm.stl` → analyzed → Get quote → $25.30 for 1 × PA12, no warnings.
  `bar_400x20x20mm.stl` → error, no quote. `open_box_10mm.stl` → warning, still quoted.
- Re-quoting the same file with RESIN × 30 is fast and does not re-run analysis (visible in logs).
- Retrying `POST /v1/quotes` with the same Idempotency-Key returns the same quote ID.
- Another tenant's token gets 404 for my file and quote.
- README explains every design rule above in one or two lines each.

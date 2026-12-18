# cad-instant-quote

> **Personal learning project.** Every quote is **FAKE**: the rates are invented and no price is a real
> offer. It isn't used in production and isn't affiliated with any company.

**Live demo: [cadquote.vipin.lambat.org](https://cadquote.vipin.lambat.org).** The 3D viewer and the sample parts
work right away; sign in with Google to run the DFM checks and get a (fake) quote. Each account gets 20 files
and 50 quotes a day.

![The CAD plugin simulator: an open box in the 3D viewport with its open edges in red, and the DFM checks panel showing 4/5 passed](docs/images/hero.png)

An engineer clicks **Get quote** inside a CAD tool and,
within seconds, sees a price, a lead time and DFM (design for manufacturing) warnings, without
leaving the CAD tool. This repo builds that flow end
to end, the way a manufacturing marketplace might serve a CAD plugin. The part file goes straight
to private storage. Its geometry is analyzed once, in the background, and that analysis is reused
for every later quote. Each quote is priced asynchronously, and the plugin polls for the result. A
React app, the **CAD plugin simulator**, stands in for the plugin; a real plugin would be C#/C++
with an embedded web panel. Its pretend CAD viewport shows the picked STL in 3D, read in the
browser with three.js (open parts show their inside in orange). Before sign-in, visitors can already
open the sample parts or their own STL in that viewer; nothing is sent to the API until they sign in.
After sign-in, the same sample buttons sit beside the file picker and run the full upload → DFM → quote flow.
The viewport has CAD-style tools: fit and zoom, Iso/Front/Top/Right views, display modes (shaded,
edges, wireframe, X-ray), a section plane with a slider, and a dimensions bar (mm and inches). The
plugin panel lists every DFM check with its outcome, and the worst failed one is marked on the part as
soon as the analysis arrives, no click needed (open edges or thin walls in red, the build volume as a
box, loose bodies in amber). **Hide in 3D** / **Show in 3D** hides it or switches to another check. The backend runs on
AWS serverless (API Gateway, Lambda, S3, SQS, DynamoDB) and also fully locally with no AWS account.

## See it

Pick a sample part, watch it upload and get analyzed, and get a (fake) quote. Then see failed DFM checks
on the part itself: open edges, and walls under 1 mm painted red, with a section cut that shows the thin
wall next to the thick base:

![Demo: the cube passes 5/5 DFM checks and is quoted at $25.30; the open box fails "closed solid" and its open edges show in red; the thin-wall bracket's 0.6 mm wall is painted red, the part is turned, and a section cut from the front shows the thin wall next to the 4 mm base](docs/images/demo.gif)

The images, and the link-preview image `client/public/og-image.png`, are made by a script, in local
mode with fake users: `cd client && npm run screenshots` (needs ffmpeg).

## Tech stack

- **Languages:** Python 3.12, TypeScript (strict)
- **Backend:** FastAPI + Pydantic v2 (Uvicorn locally, Lambda via Mangum on AWS), boto3, trimesh + numpy for STL geometry and DFM checks; optional build123d (Open CASCADE) for STEP
- **Frontend:** React 19 + Vite + TanStack Query; oidc-client-ts + react-oidc-context for Google sign-in (Authorization Code + PKCE); three.js and its add-ons (OrbitControls, STLLoader, fat lines, BufferGeometryUtils) for the 3D viewer: views, display modes, section plane, dimensions and DFM highlights
- **AWS services:** API Gateway (HTTP API with a JWT authorizer), Cognito (Google sign-in), Lambda (arm64), S3, SQS with dead-letter queues, DynamoDB, CloudWatch Logs and alarms, SNS, IAM; deployed with AWS SAM
- **Hosting:** the client is a static build on Vercel; the API and workers run in AWS
- **Testing tools:** pytest, pytest-cov, moto (fake AWS), mypy (strict), Playwright, `tsc`

## Architecture

```mermaid
flowchart TB
    C["CAD plugin simulator<br/>(React)"]
    G["Google sign-in<br/>(Cognito)"]
    API["HTTP API + JWT check<br/>(FastAPI on Lambda)"]
    S3[("S3<br/>private uploads")]
    U["on_file_uploaded<br/>(Lambda)"]
    FQ[["file queue<br/>SQS + DLQ"]]
    D["DFM worker<br/>(Lambda)"]
    AS[("analysis store<br/>DynamoDB<br/>key = SHA-256 + DFM version")]
    QQ[["quote queue<br/>SQS + DLQ"]]
    Q["quote worker<br/>(Lambda)"]
    QT[("quotes table<br/>DynamoDB")]

    C -- "0 sign in (AWS only)" --> G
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
yet, 422 validation or idempotency mismatch. Interactive docs at `/docs` when running locally.

## Design decisions

- **`/v1` in every path.** A breaking change ships as `/v2` while plugins already installed keep using `/v1`.
- **Token in the `Authorization` header, never in the URL.** URLs end up in logs and browser history.
  One dependency (`get_caller`) maps the caller to `{tenant_id, user_id}`: fake dev tokens locally,
  verified Cognito claims on AWS. Swapping one for the other touched only that function.
- **Google sign-in, checked before Lambda runs.** On AWS, API Gateway's JWT authorizer verifies the
  Cognito access token on every `/v1` call; a missing or bad token gets 401 without invoking Lambda.
  Only CORS preflight (`OPTIONS`) skips the check, because browsers never send a token with it; the
  app answers it for allowed origins only. The browser uses Authorization Code + PKCE (no client secret) and keeps tokens in `sessionStorage` (this tab only), so a reload stays signed in.
  Details in [Sign-in](#sign-in-google-through-cognito).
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
- **DFM checks (dfm-v3).** Fits the 380 × 284 × 380 mm build volume (any 90° turn; error, no quote),
  closed solid, one body (no floating parts), faces point outward, walls at least 1 mm thick (warnings).
  The analysis lists every check run with its outcome, not just the failures, so the client can show
  "4/5 passed". Each change to the checks bumped the version (v1 → v2 added three checks; v2 → v3 made
  the thickness check real), so old results are re-run, never reused.
- **Wall thickness, per triangle.** Each triangle shoots a ray straight into the part; the distance to
  the far side is the wall thickness there. Only numpy (the Lambda package has no ray-casting library),
  kept fast by three limits: rays stop at 10 mm (thicker counts as "thick"), a grid buckets the triangles
  by location so a ray only tests its neighbours, and huge triangles (big flat faces) sit on a short side
  list. The result is one byte per triangle, stored with the analysis, so the viewer paints thin spots
  red without re-measuring. One 1 mm limit for every material, because the analysis runs once per file,
  before a material is chosen. Measured against the worker's limits (Lambda image, 1024 MB): a
  1M-triangle STL takes about 25 s and fits in memory, with room to spare now that uploads stop at
  25 MB (about 520k triangles). Past 250k triangles a fixed sample of rays is used and the map isn't
  stored (a DynamoDB item holds 400 KB); a pass then says "Passed on a sample of N of M triangles."
- **Problems show on the part by themselves, one at a time.** A red patch on the part reads faster than a
  line in a list, so the worst failed check (errors first) is painted as soon as the analysis arrives.
  Only one, because open edges and thin walls are both red. Once hidden it stays hidden for that file,
  and an unreliable thickness map is only shown on request: the viewer doesn't paint red on its own
  that it can't vouch for.
  Faces pointing inward make the result unreliable, and the check says so.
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
  64 KB get 413 before parsing or the token check; IDs over 64 characters get 422; each user may
  register 20 files and request 50 quotes per UTC day (then 429 with `Retry-After`; retries of the same
  click don't count), so one busy user can't use up everyone's share (the owner can be exempted by
  Cognito user ID in `UNLIMITED_TENANTS`; the access token carries no email on the free tier); and five CloudWatch alarms
  (request volume, 4xx, 5xx, each DLQ) email you through SNS. All within the free tier.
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
| `api/samples/l_bracket_thin_wall.stl` | the 0.6 mm wall turns red by itself; still quoted |
| `api/samples/l_bracket_thick_wall.stl` | 2 mm wall, all 5 checks pass |
| **Debug** → switch to bob @ globex | the same file and quote now return 404 |

Optional: `make install-step` (about 700 MB) adds STEP/STP support locally through build123d / Open CASCADE.

## Deploy to AWS (optional)

Prerequisites: an AWS account with the AWS CLI signed in, the [AWS SAM CLI](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html),
Docker (SAM builds inside a Lambda-like container) and Python 3.12.

```bash
cd api
# First set up Google sign-in: see "Sign-in" below (a Google OAuth client and three values in .env).
echo 'ALARM_EMAIL=you@example.com' >> .env   # optional: where alarms send email (confirm the first one)
make deploy             # tests, sam build, then sam deploy (shows the change set and asks first)
make delete             # removes everything again
```

Then point the client at it in `client/.env.local` (never committed), using the stack's outputs:
see [client/.env.example](client/.env.example).

**What it creates** in us-east-2 (change it in `samconfig.toml`):
- an HTTP API (throttled to 5 req/s, burst 10, on every route), with a Cognito JWT authorizer on `/v1/*`;
- a Cognito user pool (Lite tier) with Google as the only sign-in, a login domain, an app client for
  the browser, and a small sign-in Lambda that enforces the email allowlist;
- four arm64 Lambdas, each with its own least-privilege role and a 14-day log group. The API and the
  upload trigger have reserved concurrency (2 each); the two workers are capped at 2 by their SQS triggers;
- one private S3 bucket (encrypted, public access blocked, HTTPS only, uploads deleted after 1 day);
- two SQS queues, each with a dead-letter queue;
- four on-demand DynamoDB tables (TTL deletes files and quotes after 30 days, idempotency keys after 24 hours);
- five CloudWatch alarms and one SNS topic: more than 3,000 requests in an hour, a burst of 4xx
  (throttled or bad tokens), any run of 5xx, and a message in either DLQ. Five of the ten free alarms;
- a $5 monthly AWS Budgets cost budget (`MonthlyBudgetUsd`) that emails the alarm address at 80% of actual
  spend and when the forecast passes 100%. It leaves credits out: on the Free plan credits pay the bill,
  so a budget that counted them would never see any spend. Created only when `ALARM_EMAIL` is set.

**Expected cost: under $1/month while idle**, and a few dollars at most with regular testing. The only
steady cost is the SQS triggers polling while idle, roughly 0.6–1M requests a month per queue against
1M free; Lambda, API Gateway and DynamoDB are pay per request. The budget above is account-wide (the first
two budgets in an account are free). If your account's Lambda
concurrency limit is only 10, use `make deploy RESERVED_CONCURRENCY=0` (AWS keeps 100 unreserved,
so the two reservations need a limit of at least 104).

## Sign-in (Google through Cognito)

Locally nothing changes: `make run` and `npm run dev` use fake dev tokens. On AWS, only people who sign
in with Google (and, if you set it, whose email is on your allowlist) can call `/v1`. `/health` stays
public; `/docs` and `/openapi.json` exist only locally.

**How it works.** The client sends you to Cognito's login domain, which hands off straight to Google.
Google sends you back through Cognito to the client with a one-time code, and the client swaps the code
(plus its PKCE verifier) for tokens. Every API call carries the access token; API Gateway checks its
signature, issuer, expiry and app client before Lambda runs. The API reads the user's `sub` from the
verified claims, and **each user is their own tenant**, so tenant isolation and 404-not-403 work as
before. A sign-in Lambda refuses emails that aren't in `ALLOWED_EMAILS`, at sign-in and at every token
refresh. Tokens are kept in `sessionStorage`, not `localStorage`: a reload stays signed in, closing the
tab signs out, and nothing stays on disk after the browser closes. If the access token (1 hour) expired
while you were away, the client swaps the refresh token (1 day) for new ones on load; if that fails, you
see the sign-in card again. The trade-off: a script injected into the page could read the tokens while
the tab is open (in-memory tokens avoided that, at the cost of signing in again on every reload).

**Cost.** Cognito's Lite tier is free for up to 10,000 monthly active users who sign in with a social
provider like Google, with no 12-month expiry, and it's available on the AWS Free plan. The prefix login
domain, the JWT authorizer and the sign-in Lambda are free at this size. A Google OAuth client is free.

**Setup.**
1. Pick a login domain prefix: `cd api && make auth-prefix >> .env`. Your Cognito domain will be
   `https://<prefix>.auth.us-east-2.amazoncognito.com`.
2. In Google Cloud Console (any project; no billing needed):
   - *Google Auth Platform → Branding / Audience*: an **External** app in **Testing** mode, with your
     Google account as a **test user**. Only test users can sign in while it's in Testing.
   - *Clients → Create client → Web application*. Authorized JavaScript origin:
     `https://<prefix>.auth.us-east-2.amazoncognito.com`. Authorized redirect URI:
     `https://<prefix>.auth.us-east-2.amazoncognito.com/oauth2/idpresponse`.
3. Put the client ID and secret in `api/.env` as `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`, and
   your email in `ALLOWED_EMAILS` (comma-separated for more). They go to CloudFormation as hidden
   (NoEcho) parameters; the secret only ever reaches Cognito, never the browser.
   To let **any** Google account in: leave `ALLOWED_EMAILS` empty and, in Google Auth Platform →
   Audience, **Publish app** (out of Testing). The daily limits (`DAILY_FILE_LIMIT`, `DAILY_QUOTE_LIMIT`,
   default 20 and 50 per user) still apply.
4. `make deploy`.
5. In `client/.env.local`: `VITE_AUTH_MODE=cognito`, `VITE_API_URL` (output `ApiUrl`), and
   `VITE_COGNITO_AUTHORITY`, `VITE_COGNITO_CLIENT_ID`, `VITE_COGNITO_DOMAIN` (outputs `CognitoAuthority`,
   `CognitoClientId`, `CognitoDomain`). All public. Then `npm run dev` and sign in.

**Wrong Google account?** Cognito remembers the last account on its login domain and reuses it
without asking Google again. If the allowlist refuses it, the sign-in card shows **Try another account**,
which ends the Cognito session so Google lets you choose.

**Hosting the client (Vercel).** A static Vite build, so any static host works. On Vercel:
1. Create a project from the `client` folder (Root Directory `client`; the Vite preset builds
   `npm run build` into `dist`). `client/.vercelignore` keeps `.env` files out of CLI uploads.
2. Add the same five `VITE_` variables for Production. None is a secret, and `VITE_DEV_TOKENS` is never
   set there.
3. Deploy, then set `WEB_APP_ORIGIN` in `api/.env` to the production origin (`https://…`, no trailing
   slash) and `make deploy` again. That adds it to Cognito's callback and sign-out URLs, API Gateway
   CORS, S3 upload CORS and the API's allowed origins. Google needs no change: it only ever returns to
   Cognito.

**A custom domain** is one more origin in the same variable, comma-separated:
`WEB_APP_ORIGIN=https://<project>.vercel.app,https://<your-domain>`, then `make deploy`. The client needs no
change: it sends its own `window.location.origin` as the redirect, so each address works once Cognito lists it.
Until then, Cognito answers `redirect_mismatch`.

Only the listed origins can sign in; Vercel's preview deployments get other addresses, which Cognito
rejects.

I deployed it to my own account to smoke-test it, with the client hosted as above. Prices, cache hits,
tenant 404s and idempotent retries matched the local run. Sign-in is open to any Google account, with
the daily limits above per user.

## Testing

| Level | Command | What it covers |
|---|---|---|
| Unit | `make test-unit` | Geometry (volume, bounding box, watertight, build-volume fit), pricing, request validation, the dev token parser, Cognito claims → caller (access tokens only, one tenant per user), the sign-in allowlist, hashing and the analysis key, idempotency claims, storage keys, correlation IDs, the SAM template's DLQ, bucket, concurrency, TTL, alarm, Cognito, authorizer and CORS settings |
| Integration | `make test-integration` | Every API route with the in-memory store and queues; request size (413) and ID length (422) limits, also through the Lambda handler; per-user daily limits (429, per tenant, retries and rejected requests don't count); aws mode reading the caller from authorizer claims through Mangum (and 401 without them, even with a dev token); the upload handler and both workers (dedupe, re-queue, dead letters, duplicates); notifications and signed webhooks; the AWS wrappers against `moto` (pre-signed POST policy, SQS, DynamoDB conditional writes and TTL) |
| End-to-end (API) | `make test-e2e` | The whole flow in local mode: register → upload → storage event → DFM worker → analyzed → POST quote → quote worker → ready, with one correlation ID followed through both queues and every log line |
| End-to-end (browser) | `cd client && npm run test:e2e` | Playwright starts the API and the client. Local mode: pick `cube_10mm.stl` and wait for 5/5 DFM checks and $25.30; the sample buttons through DFM and quote (open box warning shown in 3D, bar blocked); the viewer's views, display modes and section plane. Cognito mode (Cognito is stubbed, so no Google account is needed): "Sign in with Google" goes to Cognito with PKCE and Google preselected, with no dev tokens and no API calls; an allowlist refusal shows a friendly message and "Try another account"; the signed-out 3D preview; a reload stays signed in (sessionStorage), renews an expired token, and falls back to the sign-in card when the refresh token is gone |
| Client types | `cd client && npm run typecheck` | Strict TypeScript for the app and the browser test |
| Coverage | `make coverage` | All Python tests, with branch coverage per module (HTML report in `api/htmlcov/`) |

`make test` runs strict `mypy` and then every Python test. No test needs AWS credentials. STEP tests
skip unless `make install-step` was run. The browser test uses your installed Google Chrome; without
it, run `npx playwright install chromium` and set `E2E_BROWSER_CHANNEL=chromium`.

## Limitations, and what a real system would add

This is a teaching-sized system, not a product. The main gaps:

- **Tenants:** each signed-in user is their own tenant. A real system would map users to their
  organisation (Cognito groups, a custom attribute or the customer's own IdP), with roles and scopes.
- **Caching:** analyses live in DynamoDB only. A real system would put a Redis cache in front.
- **Push on AWS:** the client polls. An API Gateway WebSocket API would push `quote.ready`.
- **Big files:** a single pre-signed POST, capped at 25 MB (checked in the browser first, then by the
  API and by S3's size condition). Large assemblies need multipart, resumable uploads.
- **Abuse limits:** one global API throttle shared by everyone, concurrency caps, request limits and
  fixed per-user daily counts. A real system would add per-partner rate limits and paid quotas.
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
  scripts/           make_bracket_samples.py: rebuilds the two L-bracket samples
  template.yaml      AWS SAM: every resource listed above
  docker/            DFM worker image with STEP support (not deployed by default)
client/              Vite + React 19 + TypeScript + TanStack Query: the CAD plugin simulator
  src/viewer/        the 3D viewer: three.js scene, toolbars, geometry checks
  e2e/               Playwright browser tests (and screenshots.spec.ts, which makes the README and link-preview images)
docs/architecture.md the 9 steps, design rules with the "why", trade-offs, next steps
docs/images/         README screenshot and demo GIF
CLAUDE.md            the project brief and working rules used while building it
```

## How it was built

I built this as a personal learning project with [Claude Code](https://claude.com/claude-code),
in small phases, and reviewed every change. The geometry analysis and pricing modules were copied
from an earlier project of mine,
[test-gen-agent](https://github.com/vltechx/test-gen-agent) (`part-analyzer-api`).

## License

[MIT](LICENSE)

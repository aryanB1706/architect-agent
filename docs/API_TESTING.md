# API Testing Guide

This guide covers the deployed Rkitect AI API: authentication, available
documentation formats, a ready-to-run curl request, and expected responses.

## Base URL and authentication

- **Base URL (live):** `https://rkitect-ai.onrender.com`
- **Health check:** public, no API key.
- **Business endpoints (`/v1/...`):** require the header
  `X-API-Key: $RKITECT_API_KEY`.
  - Missing header: `401` with `error.code = "missing_api_key"`.
  - Wrong header: `403` with `error.code = "invalid_api_key"`.
- The live `API_KEY` is managed in the Render dashboard
  (`rkitect-ai` -> **Environment** -> `API_KEY`). Share it privately with
  evaluators; **never commit it** to the repository or place it in public
  documentation. Rotate the key after any private chat or screen-sharing leak.

## API documentation options

1. **Static OpenAPI 3.1 specification:** [`docs/openapi.json`](openapi.json)
   - Import it into Postman, Insomnia, Swagger Editor, or Stoplight.
   - Includes the full `ApartmentPlan` schema, all `/v1` endpoints, auth scheme,
     and error envelopes.
2. **Postman collection:** [`docs/postman_collection.json`](postman_collection.json)
   - Import the file into Postman.
   - Set collection variables `base_url` (defaults to
     `https://rkitect-ai.onrender.com`) and `api_key` (your Render `API_KEY`).
   - Requests: `Health check`, `Submit review` (automatically saves `run_id`),
     `Get review`, `Get traces`, and `Submit decisions`.
3. **Local Swagger UI:** the production deployment intentionally disables
   `/docs` and `/openapi.json` (`APP_ENV=production`), matching the repository
   security rule. To browse Swagger locally:
   ```powershell
   # .env: APP_ENV=development (default for local work)
   .\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
   # Open http://127.0.0.1:8000/docs
   ```

## Ready-to-run curl request

Run from the repository root so the relative fixture path resolves. Set
`RKITECT_API_KEY` in your shell to the key shared privately; it is never stored
in the repository.

```bash
curl -sS -X POST "https://rkitect-ai.onrender.com/v1/reviews" \
  -H "X-API-Key: $RKITECT_API_KEY" \
  -H "Content-Type: application/json" \
  --data-binary @tests/fixtures/sample_plan.json
```

Expected: HTTP `202 Accepted` with a response like:

```json
{
  "run_id": "a2ed29e0-dd95-45c3-9180-adcc0d794816",
  "status": "queued",
  "approval_status": "not_required",
  "findings": [],
  "approvals": [],
  "decisions": [],
  "traces": [],
  "...": "other review fields"
}
```

The request is read-only with respect to external systems; it queues one review
row in PostgreSQL and returns immediately. See the `-i` flag if you want the
status line and headers.

### PowerShell (Windows) equivalent

```powershell
$env:RKITECT_API_KEY = Read-Host -Prompt "API key"
curl.exe -sS -X POST "https://rkitect-ai.onrender.com/v1/reviews" `
  -H "X-API-Key: $env:RKITECT_API_KEY" `
  -H "Content-Type: application/json" `
  --data-binary "@tests/fixtures/sample_plan.json"
```

Use `curl.exe` in PowerShell (`curl` is an alias for `Invoke-WebRequest`).
The API key stays in the environment variable and is not echoed in the command.

## Endpoints

| Method | Path | Auth | Success | Purpose |
|---|---|---|---|---|
| `GET` | `/health` | Public | `200` | Liveness probe (`status`, `service`, `environment`) |
| `POST` | `/v1/reviews` | `X-API-Key` | `202` | Validate and queue a review (`application/json` plan, or `multipart/form-data` with field `file`) |
| `GET` | `/v1/reviews/{run_id}` | `X-API-Key` | `200` | Retrieve persisted review status, findings, approvals, decisions, and traces |
| `GET` | `/v1/reviews/{run_id}/traces` | `X-API-Key` | `200` | Retrieve sanitized chronological execution traces |
| `POST` | `/v1/reviews/{run_id}/decisions` | `X-API-Key` | `200` | Submit accepted/rejected decisions while a run is `awaiting_approval` |

### Health

```bash
curl -sS https://rkitect-ai.onrender.com/health
```

Expected: `{"status":"ok","service":"Rkitect AI","environment":"production"}`.

### Retrieve a review

```bash
curl -sS "https://rkitect-ai.onrender.com/v1/reviews/$RUN_ID" \
  -H "X-API-Key: $RKITECT_API_KEY"
```

### Retrieve traces

```bash
curl -sS "https://rkitect-ai.onrender.com/v1/reviews/$RUN_ID/traces" \
  -H "X-API-Key: $RKITECT_API_KEY"
```

Response shape: `{"run_id": "...", "status": "...", "traces": [...]}`.

### Submit approval decisions

```bash
curl -sS -X POST "https://rkitect-ai.onrender.com/v1/reviews/$RUN_ID/decisions" \
  -H "X-API-Key: $RKITECT_API_KEY" \
  -H "Content-Type: application/json" \
  --data '{"decisions":[{"finding_id":"'$FINDING_ID'","decision":"accepted"}]}'
```

- Requires one `accepted` or `rejected` decision per pending finding.
- The run must be in `awaiting_approval` status for a `200` response.
- Repeating the same decision is idempotent; changing a recorded decision
  returns `409 decision_conflict`.
- **Current implementation boundary:** `POST /v1/reviews` persists new runs as
  `queued`, and no durable background worker invokes the graph yet. Calling
  decisions on a newly queued run therefore returns:
  ```json
  {
    "error": {
      "code": "review_not_awaiting_approval",
      "message": "Decisions can only be submitted while a review awaits approval",
      "details": null,
      "run_id": "2e1baa78-eafb-410b-9b31-0c64c43343bf"
    }
  }
  ```

### Multipart plan upload

```bash
curl -sS -X POST "https://rkitect-ai.onrender.com/v1/reviews" \
  -H "X-API-Key: $RKITECT_API_KEY" \
  -F "file=@tests/fixtures/sample_plan.json;type=application/json"
```

## Error envelope

All application errors use the same JSON shape:

```json
{
  "error": {
    "code": "invalid_plan",
    "message": "The supplied plan is not valid",
    "details": [],
    "run_id": null
  }
}
```

| Status | Typical codes | When |
|---|---|---|
| `401` | `missing_api_key` | `X-API-Key` header absent |
| `403` | `invalid_api_key` | API key does not match |
| `404` | `review_not_found`, `finding_not_found` | Unknown run or finding ID |
| `409` | `review_not_awaiting_approval`, `decision_conflict` | Run not paused for approval, or conflicting decision |
| `413` | `plan_too_large` | Plan exceeds `MAX_PLAN_BYTES` (default 2,000,000 bytes) |
| `415` | `unsupported_media_type` | Content type is not JSON or multipart form-data |
| `422` | `invalid_plan`, `validation_error`, `plan_file_required` | Schema/body validation failures with field details |
| `500` | `internal_error` | Unexpected error (safe envelope, no internal details) |
| `503` | `database_unavailable`, `llm_not_configured` | Dependency unavailable or missing configuration |

## Live API walkthrough helper

For a scripted end-to-end check of the deployed API (health, submit, retrieve,
decisions behavior, invalid-plan validation):

```powershell
$env:RKITECT_API_KEY = Read-Host -Prompt "API key"
.\.venv\Scripts\python.exe -m scripts.demo_api_walkthrough
```

Expected output (run IDs vary):

```text
[1/5] GET  /health -> 200 status=ok environment=production
[2/5] POST /v1/reviews -> 202 status=queued run_id=<uuid>
[3/5] GET  /v1/reviews/{run_id} -> 200 status=queued findings=0 approvals=0 traces=0
[4/5] POST /v1/reviews/{run_id}/decisions -> 409 error.code=review_not_awaiting_approval (expected 409 while the run is queued)
[5/5] POST /v1/reviews (invalid plan) -> 422 error.code=invalid_plan (expected 422)
All live API checks passed against https://rkitect-ai.onrender.com
```

The helper uses only the Python standard library and never prints the key.

## Cold-start note

The Render free web service spins down after about 15 minutes without traffic.
The first request after idle can take roughly one minute while the instance
wakes. Run a `/health` request a minute before a live demo or evaluation, and
keep a 5-10 minute uptime ping active for the 72-hour evaluation window.

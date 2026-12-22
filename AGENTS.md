# AGENTS.md

Instructions for coding agents and contributors working on Rkitect AI.

## Purpose

Rkitect AI is a production-minded agentic architectural design review system. Input is structured JSON geometry plus a design brief. Output is an evidence-grounded review report with persistent run state, execution traces, and human approval for major recommendations.

## Non-negotiables

- Use Python 3.11+ features and full type annotations.
- Use Pydantic v2 at all external boundaries: API requests, LLM structured outputs, and persisted JSON.
- Do not build a frontend or a computer vision/image parsing pipeline. Input is structured JSON geometry only.
- Deterministic geometry code in `app/geometry/` must not import or call LLMs.
- Agents must never compute or invent measurements. They reason over evidence and cite evidence IDs.
- Every finding must cite at least `GROUNDING_MIN_EVIDENCE` valid evidence IDs. The grounding validator is mandatory.
- High and critical recommendations require human approval. Never auto-approve them.
- All LLM calls go through `app/agents/llm.py`. Do not call Groq or LangChain chat models from other modules.
- Persist run state, approvals, and execution traces. `run_id` is the LangGraph `thread_id`.
- Graph nodes and service operations must be safe to retry and resume.
- No secrets in code, logs, prompts, fixtures, or commits. Never log API keys or raw plan payloads by default.
- Do not create tables automatically in production. Use Alembic migrations.
- Do not add features outside the requested task. Keep changes scoped.

## Architecture boundaries

| Layer | May import | Must not import or do |
|---|---|---|
| `app/schemas` | Pydantic, standard library | DB, LLM, FastAPI, geometry libraries |
| `app/geometry` | Shapely, schemas, standard library | LLM, DB, FastAPI |
| `app/agents` | Schemas, evidence models, `app/agents/llm.py`, deterministic geometry evidence/tools | DB sessions, FastAPI request objects, raw SQL |
| `app/orchestration` | Agents, geometry, services, schemas, LangGraph | Raw SQL, direct Groq calls |
| `app/services` | Orchestration, repositories, schemas | FastAPI `Request`/`Response`, direct LLM calls |
| `app/api` | Services, schemas, core dependencies | Direct DB queries, direct LLM calls |
| `app/db` | SQLAlchemy, Alembic, schemas | FastAPI, LLM, agent logic |
| `app/observability` | structlog, schemas, standard library | Domain decisions |

Dependency direction is one-way: `api -> services -> orchestration -> agents -> schemas`, `agents -> geometry -> schemas`, `orchestration -> geometry -> schemas`, and `services -> db`. Do not create cycles.

## Coding rules

- Prefer async for I/O: FastAPI handlers, database sessions, and LLM calls. CPU-bound geometry may be synchronous.
- Use `structlog` for logs. Do not use `print`.
- Raise explicit domain errors from `app/core/errors.py`; map them to consistent API errors.
- Use `tenacity` for transient network/database retries. Do not blindly retry validation failures.
- Validate LLM output with Pydantic. Allow one repair attempt with the validation error, then fail the agent explicitly.
- Use SQLAlchemy 2.0 style: `Mapped`, `mapped_column`, `select()`.
- Use timezone-aware UTC timestamps and JSONB for flexible payloads.
- No mutable module-level state except the cached settings object.
- Keep functions small and pure where possible. Geometry and grounding logic must be unit-testable without a database or network.
- Add docstrings for public modules, classes, and functions. Add inline comments only where logic is non-obvious.
- Follow `ruff` formatting and lint rules. `mypy app` must pass in strict mode.
- Tests use arrange/act/assert, deterministic fixtures, and fake LLM clients. No network calls by default.
- Mark tests requiring PostgreSQL with `@pytest.mark.integration` and tests calling Groq with `@pytest.mark.live`.

## Evidence and agent rules

- Evidence IDs are deterministic within a plan hash and unique across runs. Never reuse an ID from another run.
- Evidence includes `id`, `category`, `subject_ids`, `metric`, `value`, `unit`, `method`, `provenance`, and `limitations`.
- Findings include `id`, `agent`, `category`, `severity`, `title`, `claim`, `evidence_ids`, `recommendation`, `confidence`, `requires_human_approval`, `assumptions`, `finding_type`, and `grounding_status`.
- Findings distinguish `verified` conditions from `potential_risk` findings; proxy, assumption-based, or insufficient-data findings use `potential_risk`.
- Findings with missing, unknown, or category-mismatched evidence are marked `unsupported` and excluded from approved recommendations.
- Contradictions must reference both sides: brief claim, constraint, or evidence IDs.
- Uncertainty records distinguish missing data, ambiguous interpretation, and unverified assumptions.
- Conflict resolution must state the tradeoff, the evidence used, and alternatives considered. No silent overrides.
- Severity policy: critical and high require human approval; medium and low follow configuration.
- Prompt changes require updating prompt version identifiers and affected fixture/contract tests.

## LangGraph rules

- State is a typed `TypedDict` or Pydantic model with explicit reducers. Do not put arbitrary objects or database sessions in state.
- Nodes return partial state updates.
- Use `Send` for specialist fan-out. Do not call specialist agents sequentially inside one node.
- Human approval uses `interrupt()` and resumes with `Command(resume=...)`. Never busy-wait or poll inside a node.
- Use `PostgresSaver` for checkpointing. `thread_id` must equal `run_id`.
- Every node emits started, completed, or failed trace events with timing.
- Node failures are recorded in state and traces. Specialist failure is isolated; run-level failure marks the run `failed`.
- Graph construction belongs in `app/orchestration/graph.py`; conditional edges belong in `app/orchestration/routing.py`.
- Nodes must be idempotent or guarded against duplicate side effects on resume.

## Database rules

- Use `app/db/base.py` as the declarative base with naming conventions.
- UUID primary keys, timezone-aware timestamps, JSONB for structured payloads.
- All schema changes require an Alembic migration. Never edit a migration that has been applied in a shared environment.
- Review autogenerated migrations; do not rely on them blindly.
- Repositories encapsulate queries. Services must not build SQL.
- Use transactions for multi-step writes. Use `app/db/session.py` helpers: `get_db()` for request sessions, `session_scope()` for service/background transactions, and `transaction(session)` for explicit or nested transactions. Lock the run row or use a version check on state transitions.
- Current indexes: `reviews(run_id)` unique, `reviews(status, created_at)`, `agent_findings(review_id, agent_name)`, `agent_findings(review_id, category)`, `approval_decisions(decision)`, `approval_decisions(finding_id)` unique, `agent_traces(review_id, created_at)`, and `agent_traces(review_id, agent_name)`.
- Database connection settings come from `DATABASE_URL` or `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, and optional `POSTGRES_SSLMODE`. `DATABASE_URL` overrides the discrete settings and is parsed by SQLAlchemy. Never hardcode credentials or build connection URLs by hand.
- LangGraph checkpoint tables are managed by `PostgresSaver` in the configured schema. Do not hand-edit them.

## API rules

- All business endpoints live under `/api/v1`.
- Use Pydantic request and response models. Never return ORM objects.
- `POST /api/v1/reviews` returns `202` with `run_id`. Long-running work happens in the runner, not the request handler.
- Approval submission validates that the run is `awaiting_approval` and is idempotent for repeated identical decisions.
- Error body shape: `{ "error": { "code", "message", "details", "run_id" } }`.
- Require `X-API-Key` on business endpoints. Keep `/health` public.
- Enforce `MAX_PLAN_BYTES` and reject unsupported schema versions with `422`.
- Disable OpenAPI docs in production.

## Security rules

- Secrets come from environment variables only. `.env` is ignored by git.
- Redact API keys and tokens from logs and traces.
- Do not log raw prompts or full plan payloads unless debug logging is explicitly enabled and redaction is applied.
- Validate all input with Pydantic. No `eval`, no dynamic imports from input, no user-controlled file paths.
- Restrict hosts and CORS by default. CORS is empty unless explicitly configured.
- Terminate HTTPS at Caddy. Do not publish the API container port directly in production.
- Dependency changes must pass the full verification suite.

## Commands

PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
Copy-Item .env.example .env

ruff check .
ruff format --check .
mypy app
pytest
pytest -m "not integration and not live"
pytest -m integration
pytest -m live

uvicorn app.main:app --reload
alembic upgrade head
alembic revision --autogenerate -m "message"

docker compose up -d db
docker compose up -d --build
docker compose run --rm api alembic upgrade head
```

Bash:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
cp .env.example .env

ruff check .
ruff format --check .
mypy app
pytest -m "not integration and not live"

uvicorn app.main:app --reload
alembic upgrade head
```

`scripts/verify.ps1` and `scripts/verify.sh` run lint, format check, type check, and non-integration tests.

## Verification before finishing

1. Run `ruff check .`.
2. Run `ruff format --check .`.
3. Run `mypy app`.
4. Run `pytest -m "not integration and not live"`. Run integration tests when PostgreSQL is available.
5. If API routes changed, start the app and check `/health` and the affected endpoint.
6. If graph behavior changed, run the fake-LLM graph test and verify interrupt/resume behavior.
7. If the database layer changed, generate or update the Alembic migration and test upgrade/downgrade.
8. Update `README.md` and this file when commands, contracts, or boundaries change.
9. Confirm no `.env`, secrets, or generated artifacts are staged.

## Definition of done

- Feature implemented with typed interfaces and explicit error paths.
- Unit tests cover core logic; integration tests cover API, persistence, and graph flow where applicable.
- Finding-producing agents enforce evidence grounding.
- Execution trace events emitted for new graph nodes and LLM calls.
- Database changes include an Alembic migration.
- API or schema changes documented in `README.md` and covered by tests.
- Verification commands pass, except tests explicitly marked `integration` or `live` when their dependencies are unavailable.

## Current scaffold status

Implemented:

- `app/core/config.py` settings, including PostgreSQL environment variables.
- `app/main.py` app factory, public `GET /health`, Swagger UI outside production, and database engine shutdown lifespan.
- Pydantic v2 plan, brief, finding, recommendation, decision, and review response schemas with strict input validation.
- `POST /v1/reviews`, `GET /v1/reviews/{run_id}`, `GET /v1/reviews/{run_id}/traces`, and `POST /v1/reviews/{run_id}/decisions`; business routes require `X-API-Key`.
- JSON and multipart JSON-file plan submission with a configured byte limit and consistent error envelopes.
- Review and decision service operations that persist/retrieve review state outside route handlers.
- `app/db/base.py` declarative base.
- `app/db/models.py` SQLAlchemy 2.0 models: `Review` (including validated plan JSON), `AgentFinding`, `ApprovalDecision`, `AgentTrace`.
- `app/db/session.py` async engine, session factory, `get_db`, `session_scope`, and `transaction` helpers.
- Alembic environment, initial migration `c59265dfaa1e_create_review_tables`, and plan payload migration `e7b6c1a0492d_add_plan_data_to_reviews`.
- Dockerfile, Caddyfile, Compose file, tooling config.
- `tests/fixtures/sample_plan.json`, health/API/schema tests, and database integration tests.
- Render deployment configuration: root `render.yaml` Blueprint (Docker web service + Render Postgres), `requirements-prod.txt` pinned runtime dependencies, `deploy/render-start.sh` startup migration and Uvicorn launcher, `DATABASE_URL` settings support, production host/CORS middleware, and `docs/RENDER_DEPLOYMENT.md` runbook with environment checklist and verification curls.
- Brief Analyst Agent (`app/agents/brief_extractor.py`), shared LangChain/Groq gateway (`app/agents/llm.py`) with structured Pydantic output, transient retries, one validation repair attempt, and token usage accounting, versioned extraction prompt, extended `StructuredBrief` schema, and mocked-LLM unit tests.
- Uncertainty Detection Agent (`app/agents/uncertainty.py`) with deterministic checks for missing north/scale/sill heights, ambiguous room usage, conflicting adjacency/numeric constraints, brief-versus-plan conflicts, unsupported assumptions, and unknowns; optional semantic LLM pass, clarification questions, `Uncertainty`/`UncertaintyReport` schemas, and unit tests.
- Deterministic geometry tools (`app/geometry/tools.py`) for room dimensions, room area, same-level adjacency, door connections, declared window information, furniture clearance, and plan geometry validation; unit-bearing measurements, explicit unsupported/warning flags, deterministic evidence via `EvidenceBuilder` (`app/geometry/evidence_builder.py`), evidence and geometry schemas (`app/schemas/evidence.py`, `app/schemas/geometry.py`), LangChain `StructuredTool` adapters (`app/orchestration/geometry_tools.py`), and unit tests.
- Category-scoped deterministic evidence collectors (`app/geometry/specialist_evidence.py`) for circulation, daylight, privacy, furniture clearances, and adjacency; they call only geometry tools/evidence builder and never invoke LLMs.
- Five specialist review agents (`app/agents/specialists/`) sharing `SpecialistAgent` (`base.py`) and the Groq gateway, with versioned category-specific prompts (`app/agents/prompts/specialists.py`), deterministic plan-scoped finding IDs, evidence-ID/category grounding checks, explicit assumption labels, `verified`/`potential_risk` classification, configured approval enforcement, and mocked-LLM unit tests.
- Coordinator synthesis (`app/agents/synthesis.py`) with validated cross-agent disagreement records, and the checkpointable LangGraph workflow in `app/orchestration/` with parallel specialist fan-out, error routing, execution traces, and human approval interrupt/resume.
- Repository layer (`app/db/repositories.py`) and the workflow runner (`app/services/runner.py`) that persist review status, structured brief, uncertainties, specialist findings, synthesis, approval queue, decisions, and traces idempotently from graph state.
- Trace retrieval API/service (`app/api/v1/traces.py`, `app/services/trace_service.py`) and structured logging with mandatory secret/prompt/reasoning redaction (`app/core/logging.py`, `app/observability/tracing.py`).
- Unit tests for persistence, retrieval, and redaction plus a PostgreSQL integration test covering the full workflow, approval decision, and retrieval path.
- Compact two-bedroom workflow demonstration (`scripts/demo_workflow.py`, `scripts/demo_deterministic_checks.py`, `scripts/demo_live_workflow.py`) with an original CC0-1.0 structured-plan fixture (`tests/fixtures/demo_compact_two_bedroom.json`), regression tests (`tests/unit/test_demo_workflow.py`), and the written report `docs/DEMO.md`.
- Safety evaluation dataset (`tests/fixtures/safety_evaluation_dataset.json`) with sample briefs and expected safety behaviours, executed deterministically with mocked LLM responses by `tests/unit/test_safety_evaluation_dataset.py` for unsupported claims, missing dimensions, contradictory constraints, low-confidence findings, agent disagreements, and human approval requirements.
- Submission and evidence package: Rubric-aligned `SUBMISSION.md`, one-page architecture diagram (`docs/architecture-diagram.{pdf,png,svg}` with `docs/ARCHITECTURE_DIAGRAM.md`), static OpenAPI snapshot (`docs/openapi.json`), Postman collection (`docs/postman_collection.json`), API testing guide (`docs/API_TESTING.md`), five-minute demo runbook (`docs/DEMO_SCRIPT.md`), development log (`docs/DEVELOPMENT_LOG.md`), and a standard-library live API walkthrough helper (`scripts/demo_api_walkthrough.py`) with unit tests.

Still not implemented:

- Automatic queued-run processing and a durable background worker. The workflow graph is not yet invoked by the review API.

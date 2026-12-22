# Rkitect AI - Architecture Diagram

One-page architecture reference for the implemented Rkitect AI design-review pipeline.
It shows the workflow stages and agents, deterministic tools, shared state, human
approval, and failure handling in a single view.

![Rkitect AI system architecture diagram](architecture-diagram.png)

**Submission files:**

| Format | File | Best for |
|---|---|---|
| PNG (3600 x 2160) | [`architecture-diagram.png`](architecture-diagram.png) | Slides, assignment upload, quick viewing |
| SVG (vector) | [`architecture-diagram.svg`](architecture-diagram.svg) | Infinite zoom, editing, print |
| PDF (one page, vector) | [`architecture-diagram.pdf`](architecture-diagram.pdf) | Direct document submission |

## How to read the diagram

The diagram has three horizontal bands:

1. **Review workflow (LangGraph `StateGraph`, `run_id = thread_id`)**
   `POST /v1/reviews` ingests and validates the plan, then the graph runs the Brief
   Analyst, uncertainty detection, plan validation, parallel specialist fan-out
   (circulation, daylight, privacy, furniture clearances, adjacency), coordinator
   synthesis, and the human approval gate.
2. **Shared services and control plane**
   The shared LLM gateway is the single entry point for every Groq call. The
   deterministic Shapely geometry kernel and evidence builder produce ID-addressable
   evidence without any LLM dependency. Evidence grounding and the human decisions
   API sit alongside them.
3. **State, persistence, and failure handling**
   Typed `ReviewState` feeds the graph; PostgreSQL stores application tables and
   LangGraph checkpoints. The failure-handling and grounding-quarantine cards list
   the isolation and escalation rules; the runtime card records the deployment
   shape and the current background-worker boundary.

## Key invariants shown

- **Deterministic measurements only.** Geometry tools compute all metrics; LLM
  agents reason over supplied evidence and cite evidence IDs.
- **Mandatory grounding gate.** Every finding must cite at least
  `GROUNDING_MIN_EVIDENCE` valid evidence IDs from its own category. Missing,
  unknown, or mismatched citations mark the finding `unsupported`, downgrade it to
  `potential_risk`, and exclude it from approvals and the approved report.
- **Explicit uncertainty and conflicts.** Missing data, ambiguous interpretation,
  and unverified assumptions are recorded as uncertainties with clarification
  questions. Cross-agent disagreements state the tradeoff, the evidence used, and
  the alternatives considered; there are no silent overrides.
- **Human approval is never automatic.** Supported critical/high findings,
  findings flagged `requires_human_approval`, and escalated disagreements enter the
  approval queue. The graph pauses with `interrupt()` and resumes only through
  `POST /v1/reviews/{run_id}/decisions` with one accepted/rejected decision per
  pending finding.
- **Failure handling is explicit and traced.** Run-level node or tool failures
  route to `workflow_failed`; a specialist failure is isolated and recorded while
  the run continues with partial findings; LLM calls retry transient errors and
  allow one validation repair before failing explicitly; invalid approval resume
  payloads fail safely; every node emits `started`, `completed`, or `failed` trace
  events. API errors use consistent envelopes (`401`, `403`, `409`, `413`, `415`,
  `422`, `500`, `503`).
- **Retries and resume are safe.** `merge_records` deduplicates findings, errors,
  traces, and tool calls by ID so checkpointed nodes can be replayed without
  duplicating output; `PostgresSaver` stores checkpoints under
  `thread_id = run_id`.

## Current implementation boundary

The diagram reflects the implemented code in this repository, including one known
limitation: the API currently persists new reviews as `queued` and does not yet
run a durable background worker that invokes the graph. `execute_review_run()`
exists in `app/services/runner.py` and the full graph, approval interrupt/resume,
persistence, and trace paths are covered by tests, but the review API is not yet
connected to a worker that processes queued runs automatically.

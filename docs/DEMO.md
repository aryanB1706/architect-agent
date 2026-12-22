# Demonstration report: compact two-bedroom apartment

**Date:** 2026-12-22  
**Configured model:** `openai/gpt-oss-120b` via Groq (free tier: 8,000 tokens/minute)  
**Input fixture:** [`tests/fixtures/demo_compact_two_bedroom.json`](../tests/fixtures/demo_compact_two_bedroom.json)

## 1. What this demonstrates

The brief asks for a compact two-bedroom apartment for a couple who work from home and
host parents, with an open living room, a visually connected but not fully exposed
kitchen, a private primary bedroom, and more storage without narrow circulation.

This report shows:

1. Which conclusions the agents can make safely and which they cannot verify.
2. A contradiction/trade-off extracted from the brief.
3. Clarification questions generated before high-confidence analysis.
4. A recommendation held for human approval, and the resume after a decision.
5. A second run with a plan-input failure and a specialist/model failure.
6. An unsupported claim that is blocked, downgraded, and labelled as an assumption.
7. Persistence of run state, findings, approvals, and traces in PostgreSQL.

Two complementary runs are used:

- **Offline workflow demo** (`scripts/demo_workflow.py`): real deterministic geometry,
  evidence, uncertainty detection, graph, approval interrupt/resume, and failure paths;
  LLM-backed agents are contract-level stubs so it is reproducible without a network.
- **Live workflow run** (`scripts/demo_live_workflow.py`): the same graph and fixture with
  the real Groq-backed brief analyst, specialist agents, and synthesis agent.

| Requirement | Where demonstrated |
|---|---|
| Safe conclusions vs. unverifiable items | §4 |
| Contradiction or trade-off from the brief | §5 |
| Clarification question before high-confidence analysis | §5 |
| Recommendation held for human approval | §6, §10 |
| Second run with unreadable plan, missing field, or model/tool failure | §7 |
| Unsupported claim blocked, downgraded, or labelled | §8 |
| Original input fixture with a clear licence | §2 |

## 2. Input asset

The fixture is an original, hand-authored structured plan, not derived from any
third-party drawing. Its metadata declares:

- `fixture_origin`: original test fixture created for Rkitect AI.
- `license`: CC0-1.0 public-domain dedication.

It contains six rooms (living, kitchen, hall, bathroom, bedroom 2 / study, primary
bedroom), six declared doors, three windows, four furniture objects, four measurable
constraints, and three adjacency requirements. Measured room area is **92.00 m²**,
matching the brief's approximate 92 m².

The plan deliberately includes:

- A primary bedroom entered directly from the living room, although requirement A2
  prohibits that direct access.
- An eight-seat dining table placed 200 mm from a wall with a 900 mm clearance
  requirement.
- Windows with no height or sill-height data.
- No north angle and an explicitly unreliable drawing scale.
- A room labelled `Bedroom 2 / Study`.
- No dedicated storage room, despite the storage goal.

## 3. Reproducing the artifacts

```powershell
# Offline workflow: real deterministic stages and graph, stubbed LLM agents.
python -m scripts.demo_workflow

# Deterministic geometry artifact.
python -m scripts.demo_deterministic_checks

# Live Groq run (requires GROQ_API_KEY). The free tier is 8k tokens/minute, so
# specialist calls are paced and the run is limited to two specialists.
python -m scripts.demo_live_workflow --interval 65 --decision accepted `
    --specialists furniture_clearances,circulation

# Failure, grounding, and persistence suites.
pytest tests/unit/test_failure_paths.py -v
pytest "tests/unit/test_specialist_agents.py::test_fabricated_evidence_is_marked_unsupported_and_downgraded" -v
pytest tests/integration/test_workflow_persistence.py -v
```

## 4. Safe conclusions vs. unverifiable items

These results come from the deterministic geometry kernel
([`docs/demo/deterministic_checks.json`](demo/deterministic_checks.json)), not from an LLM.

### Established safely from the supplied geometry

| Conclusion | Measured value |
|---|---|
| Total room area matches the brief | 92.00 m² |
| Primary bedroom has a declared direct door to the living room | 900 mm door `door-living-primary` |
| A2 `prohibited_direct_access` is violated | `status: violated` |
| Dining-table clearance fails the supplied requirement | 200 mm available vs 900 mm required |
| Kitchen–living required adjacency is satisfied | 3,000 mm shared boundary, 1,800 mm door |
| Bedroom 2–hall required adjacency is satisfied | 3,400 mm shared boundary, 800 mm door |

### Explicitly not verifiable with the supplied data

| Question | Why it cannot be answered |
|---|---|
| True north and orientation-dependent daylight/privacy | `north_angle_deg` is absent; no direction may be assumed |
| Daylight performance or window-to-floor ratio | Height and sill height are missing for all three windows; ratio status is `unsupported` |
| Whether dimensions are reliable | Drawing scale is marked unreliable |
| Whether neighbouring buildings overlook the apartment | No survey data; only an assumption is available |
| Whether the primary bedroom is visually private | Only the door connection is proven; sightlines, swings, glazing, and blinds are not modelled |
| Whether an eight-seat table and an open living room can both be satisfied | This is a design trade-off, not a measurable pass/fail |

## 5. Contradictions, trade-offs, and clarification questions

The deterministic uncertainty detector (`UNC-003`) identifies the brief's explicit
tension:

> A 8-seat dining table requirement may conflict with the open living space preference;
> a large table can dominate or obstruct the open living area.

> **Question:** Is a 8-seat dining table mandatory, or would a smaller or convertible
> table be acceptable to preserve the open living space?

Other generated questions include:

- What is the north direction (north angle in degrees) for the apartment plan?
- Can you confirm the drawing scale and verify that the plan dimensions are reliable?
- What are the missing window dimensions (sill height, height) for the three windows?
- Which primary use should `Bedroom 2 / Study` have (bedroom, study, or guest room)?
- Can you confirm or correct the assumption that neighbouring buildings do not overlook
  the apartment?

The full uncertainty report is in
[`docs/demo/offline_workflow.txt`](demo/offline_workflow.txt).

## 6. Human approval gate

The offline run feeds the graph a supported high-severity privacy finding and an
unsupported daylight finding:

- Supported privacy finding `FND-privacy-demo-001` enters the approval queue.
- Unsupported daylight finding `FND-daylight-demo-001` is **not** queued.
- The graph pauses with `status: awaiting_approval`.
- After the human accepts the queued finding, the graph resumes and ends `completed`
  with the recorded decision `accepted`.

No high or critical recommendation is auto-approved.

## 7. Second run: plan and model/tool failures

The second offline run injects a daylight specialist failure:

- Run status: `completed`.
- Error record: `specialist_daylight: specialist_failed`.
- Preserved findings: `FND-privacy-demo-002`.
- Failed trace step: `specialist_daylight: failed`.

The specialist failure is isolated: the run does not silently become fully successful,
the failure is recorded in state and traces, and completed findings survive.

Plan-input failures are also rejected explicitly:

- Unreadable plan bytes: one `json_invalid` validation error.
- Missing room polygon: rejected at `levels.0.rooms.0.polygon` with a `missing` error.

The broader failure suite in
[`docs/demo/failure_paths.txt`](demo/failure_paths.txt) covers 16 scenarios, including
unreadable files, invalid JSON, missing dimensions, Groq timeouts, invalid structured
output, database unavailability, specialist failure, invalid approval payloads, and
crash recovery. All 16 pass.

## 8. Unsupported claim handling

The fabricated-evidence test
([`docs/demo/unsupported_claim.txt`](demo/unsupported_claim.txt)) returns a daylight
claim citing `EV-FAKE-000000`, which does not exist in the supplied evidence:

- `grounding_status` becomes `unsupported`.
- `finding_type` is downgraded from `verified` to `potential_risk`.
- The finding receives an explicit assumption label explaining that its citations could
  not be verified.

The workflow tests in [`tests/unit/test_demo_workflow.py`](../tests/unit/test_demo_workflow.py)
also verify that:

- the approval queue excludes unsupported findings, and
- the finding schema rejects an unsupported finding re-labelled as `verified`.

## 9. Persistence

[`docs/demo/persistence.txt`](demo/persistence.txt) records the PostgreSQL integration
test. It persists a full workflow run, then retrieves:

- `awaiting_approval` status,
- structured brief and synthesis,
- one finding and one pending approval,
- geometry tool traces,
- the ordered trace API response,

and finally submits an `accepted` decision, after which the run is `completed` with
approval status `approved`.

## 10. Live Groq run

```powershell
python -m scripts.demo_live_workflow --interval 65 --decision accepted `
    --specialists furniture_clearances,circulation
```

Artifact: [`docs/demo/live_run.json`](demo/live_run.json). This is the real LangGraph
workflow with the real Groq-backed agents (model `openai/gpt-oss-120b`).

Groq's free tier allows 8,000 tokens per minute. Specialist calls are therefore
serialized with a 65-second pacing interval. An earlier attempt with all five
specialists exceeded the per-minute allowance: the specialist calls failed with
`llm_request_failed`, and the failures were isolated and recorded rather than crashing
the run. The offline demo covers all five specialist contracts; this live pass runs two
and completes the approval cycle.

| Stage | Result |
|---|---|
| Brief analyst | completed (6.3 s) |
| Uncertainty detection | 11 uncertainty records, 11 clarification questions (deterministic pass; semantic LLM pass disabled) |
| Plan validation | valid |
| Furniture specialist | 2 grounded findings, both high severity |
| Circulation specialist | 2 grounded findings: 1 high, 1 medium |
| Synthesis | 4 recommendations, 3 clarification records |
| Approval gate | paused `awaiting_approval` with 3 pending high-severity findings |
| Human decision | all 3 accepted |
| Final status | `completed` |

The live findings were all `supported`:

| Agent | Severity | Type | Finding |
|---|---|---|---|
| Furniture | high | verified | Sofa clearance is 500 mm vs the 600 mm requirement |
| Furniture | high | verified | Eight-seat dining table clearance is 200 mm vs the 900 mm requirement |
| Circulation | high | verified | A 900 mm door directly connects living room and primary bedroom, violating A2 |
| Circulation | medium | potential_risk | Hall-to-bathroom door is 700 mm wide, narrower than typical comfort guidance |

The three high findings were queued for approval with decision `pending`; nothing was
auto-approved. After the explicit `accepted` decisions, the queue recorded all three as
`accepted` and the run finished `completed`.

The synthesis also raised clarifications tied to the findings:

- Confirm the drawing scale, because dimension-based conclusions are provisional.
- Confirm whether the eight-seat dining table is mandatory, given the open-living goal.
- Clarify the assumptions behind the medium-severity circulation finding.

Transient rate-limit responses were retried transparently during the run (the furniture
call succeeded on attempt 4 and synthesis on attempt 9). No agent failed in the final
artifact, which contains no error records and no failed trace steps.

## 11. Verification

| Check | Result |
|---|---|
| `ruff check .` | pass |
| `ruff format --check .` | pass |
| `mypy app` | pass (70 source files) |
| `pytest -m "not integration and not live"` | 133 passed, 5 deselected |
| `pytest -m integration` (PostgreSQL available) | 5 passed |

## 12. Limitations

- The plan is a synthetic fixture; it is not a construction drawing.
- Daylight findings are proxies, not a daylight simulation.
- Privacy findings concern declared doors and windows, not modelled sightlines.
- The live run's specialist calls are paced to the provider's free-tier token limit;
  this affects runtime, not the workflow structure.
- The workflow API endpoint currently queues runs; execution of queued runs still
  requires the runner/worker path.

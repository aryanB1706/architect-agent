r"""Live demonstration of the Rkitect AI workflow on the compact apartment brief.

Runs the real LangGraph workflow with the real Groq-backed agents against
``tests/fixtures/demo_compact_two_bedroom.json``. Groq's free tier caps requests at
8,000 tokens per minute, so the default run uses the two specialists whose prompts fit
comfortably within that allowance and serializes their calls with a pacing interval.
The run then pauses at the human-approval interrupt and is resumed with explicit
decisions.

Requires ``GROQ_API_KEY`` (loaded from ``.env`` by application settings).

Usage:
    .\.venv\Scripts\python.exe -m scripts.demo_live_workflow
    .\.venv\Scripts\python.exe -m scripts.demo_live_workflow --interval 65 --decision accepted
    .\.venv\Scripts\python.exe -m scripts.demo_live_workflow `
        --specialists circulation,daylight,privacy,furniture_clearances,adjacency
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar
from uuid import UUID, uuid4

from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import InMemorySaver

from app.agents.brief_extractor import BriefAnalystAgent
from app.agents.specialists import (
    AdjacencyReviewAgent,
    CirculationReviewAgent,
    DaylightReviewAgent,
    FurnitureClearanceReviewAgent,
    PrivacyReviewAgent,
)
from app.agents.synthesis import ReviewSynthesisAgent
from app.agents.uncertainty import UncertaintyDetectionAgent
from app.geometry.specialist_evidence import PlanInput
from app.orchestration.geometry_tools import build_geometry_tools
from app.orchestration.graph import build_review_graph, resume_review, run_review
from app.orchestration.state import create_initial_review_state
from app.schemas.brief import StructuredBrief
from app.schemas.findings import AgentFinding
from app.schemas.plan import ApartmentPlan
from app.schemas.uncertainty import Uncertainty

T = TypeVar("T")

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = REPO_ROOT / "tests" / "fixtures" / "demo_compact_two_bedroom.json"
DEFAULT_OUTPUT = REPO_ROOT / "docs" / "demo" / "live_run.json"
# The free tier's 8,000 TPM limit cannot hold all five verbose specialist prompts plus
# output tokens, so the reproducible default is the two-specialist pass documented in
# docs/DEMO.md. Pass --specialists with a comma-separated list for a larger quota.
DEFAULT_SPECIALISTS = (
    "furniture_clearances",
    "circulation",
)


class MinutePacer:
    """Serialize calls and keep at least one interval between their completions."""

    def __init__(self, interval_seconds: float) -> None:
        self._interval = interval_seconds
        self._last_finished = 0.0
        self._lock = asyncio.Lock()

    async def run(self, operation: Callable[[], Awaitable[T]]) -> T:
        """Run one operation after the pacing delay has elapsed."""
        async with self._lock:
            remaining = self._interval - (time.monotonic() - self._last_finished)
            if remaining > 0:
                await asyncio.sleep(remaining)
            try:
                return await operation()
            finally:
                self._last_finished = time.monotonic()


class PacedSpecialist:
    """Wrap a real specialist so its LLM call respects the provider token budget."""

    def __init__(self, inner: Any, pacer: MinutePacer) -> None:
        self.agent_name: str = inner.agent_name
        self._inner = inner
        self._pacer = pacer

    async def review(
        self,
        plan: PlanInput,
        structured_brief: StructuredBrief | Mapping[str, Any] | None = None,
        uncertainties: Sequence[Uncertainty] = (),
    ) -> list[AgentFinding]:
        """Run the real specialist with the brief and category-scoped evidence.

        The complete uncertainty report is still produced by the graph and returned in
        the final state. It is not repeated inside every specialist prompt because that
        would push the free-tier request above the provider's per-minute token cap.
        """
        return await self._pacer.run(
            lambda: self._inner.review(
                plan,
                structured_brief=structured_brief,
                uncertainties=(),
            )
        )


@dataclass
class DemoDependencies:
    """Graph dependencies wired to real agents with paced specialist calls."""

    brief_analyst: BriefAnalystAgent
    uncertainty_detector: UncertaintyDetectionAgent
    specialists: Mapping[str, PacedSpecialist]
    synthesizer: ReviewSynthesisAgent
    geometry_tools: Mapping[str, BaseTool]


def build_dependencies(
    interval_seconds: float,
    specialist_names: Sequence[str] = DEFAULT_SPECIALISTS,
) -> DemoDependencies:
    """Construct the real agents used by the demonstration."""
    pacer = MinutePacer(interval_seconds)
    available = {
        "circulation": CirculationReviewAgent(),
        "daylight": DaylightReviewAgent(),
        "privacy": PrivacyReviewAgent(),
        "furniture_clearances": FurnitureClearanceReviewAgent(),
        "adjacency": AdjacencyReviewAgent(),
    }
    unknown = sorted(set(specialist_names) - set(available))
    if unknown:
        raise ValueError(f"Unknown specialist names: {', '.join(unknown)}")
    specialists = {name: PacedSpecialist(available[name], pacer) for name in specialist_names}
    return DemoDependencies(
        brief_analyst=BriefAnalystAgent(),
        uncertainty_detector=UncertaintyDetectionAgent(enable_semantic_analysis=False),
        specialists=specialists,
        synthesizer=ReviewSynthesisAgent(),
        geometry_tools={tool.name: tool for tool in build_geometry_tools()},
    )


def summarize(
    run_id: UUID,
    paused: Mapping[str, Any],
    final: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Extract the demonstration-relevant workflow output without prompts or plan data."""
    queue_before = list(paused.get("approval_queue") or [])
    queue_after = list((final or paused).get("approval_queue") or [])
    return {
        "run_id": str(run_id),
        "plan_fixture": str(FIXTURE_PATH.relative_to(REPO_ROOT)),
        "paused_status": paused.get("status"),
        "final_status": (final or {}).get("status"),
        "plan_validation": paused.get("plan_validation"),
        "structured_brief": paused.get("structured_brief"),
        "uncertainties": paused.get("uncertainties", []),
        "clarification_questions": paused.get("clarification_questions", []),
        "findings": paused.get("specialist_findings", []),
        "synthesis": paused.get("synthesis", {}),
        "agent_disagreements": paused.get("agent_disagreements", []),
        "approval_queue_before": [
            {
                "finding_id": str(item.get("finding_id")),
                "decision": item.get("decision"),
                "severity": (item.get("finding") or {}).get("severity"),
                "title": (item.get("finding") or {}).get("title"),
            }
            for item in queue_before
        ],
        "approval_queue_after": [
            {
                "finding_id": str(item.get("finding_id")),
                "decision": item.get("decision"),
                "severity": (item.get("finding") or {}).get("severity"),
                "title": (item.get("finding") or {}).get("title"),
            }
            for item in queue_after
        ],
        "errors": paused.get("errors", []),
        "traces": paused.get("execution_traces", []),
    }


async def write_artifact(output: str, result: Mapping[str, Any]) -> Path:
    """Write the JSON result artifact off the event loop."""
    output_path = Path(output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(result, indent=2, default=str)
    await asyncio.to_thread(output_path.write_text, payload, encoding="utf-8")
    return output_path


async def run_demo(args: argparse.Namespace) -> int:
    """Execute the live workflow, resume the approval gate, and write the artifact."""
    os.environ.setdefault("LLM_MAX_RETRIES", "12")

    plan = ApartmentPlan.model_validate(json.loads(FIXTURE_PATH.read_text(encoding="utf-8")))
    run_id = uuid4()
    specialist_names = [name.strip() for name in args.specialists.split(",") if name.strip()]
    graph = build_review_graph(
        dependencies=build_dependencies(args.interval, specialist_names),
        checkpointer=InMemorySaver(),
    )

    paused = await run_review(graph, create_initial_review_state(run_id, plan))
    queue = list(paused.get("approval_queue") or [])
    if paused.get("status") == "failed":
        output_path = await write_artifact(args.output, summarize(run_id, paused, None))
        print(f"DEMO_FAILED: workflow failed; artifact={output_path}")
        return 1
    if args.require_approval and not queue:
        output_path = await write_artifact(args.output, summarize(run_id, paused, None))
        print(f"DEMO_FAILED: no approval items; artifact={output_path}")
        return 2

    decisions = [
        {
            "finding_id": str(item["finding_id"]),
            "decision": args.decision,
        }
        for item in queue
    ]
    final = await resume_review(graph, run_id, {"decisions": decisions}) if decisions else None

    result = summarize(run_id, paused, final)
    output_path = await write_artifact(args.output, result)

    print(f"run_id={run_id}")
    print(f"paused_status={result['paused_status']}")
    print(f"final_status={result['final_status']}")
    print(f"uncertainties={len(result['uncertainties'])}")
    print(f"clarification_questions={len(result['clarification_questions'])}")
    print(f"findings={len(result['findings'])}")
    print(f"approval_items={len(queue)}")
    print(f"artifact={output_path}")
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse command-line options for the demonstration."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--interval",
        type=float,
        default=65.0,
        help="Seconds between specialist calls (default: 65 for the free tier).",
    )
    parser.add_argument(
        "--decision",
        choices=("accepted", "rejected"),
        default="accepted",
        help="Human decision applied to every queued approval item.",
    )
    parser.add_argument(
        "--specialists",
        default=",".join(DEFAULT_SPECIALISTS),
        help=(
            "Comma-separated specialist names to run (default: furniture_clearances and "
            "circulation for the free-tier allowance)."
        ),
    )
    parser.add_argument(
        "--output",
        default=str(DEFAULT_OUTPUT),
        help="Where to write the JSON result artifact.",
    )
    parser.add_argument(
        "--require-approval",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Fail when no finding requires human approval.",
    )
    return parser.parse_args(argv)


def main() -> int:
    """Run the demonstration from the command line."""
    return asyncio.run(run_demo(parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())

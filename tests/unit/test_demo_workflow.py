"""Regression tests for the compact two-bedroom workflow demonstration.

These tests exercise the same helpers as ``scripts/demo_workflow.py`` so the
documented demonstration stays reproducible.
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError
from scripts.demo_live_workflow import parse_args as parse_live_args
from scripts.demo_live_workflow import summarize as summarize_live_run
from scripts.demo_workflow import (
    build_dependencies,
    build_structured_brief,
    load_demo_plan,
    privacy_finding,
    run_deterministic_analysis,
    run_uncertainty_detection,
    unverified_daylight_finding,
)

from app.geometry.specialist_evidence import collect_privacy_evidence
from app.orchestration.graph import build_review_graph, resume_review, run_review
from app.orchestration.state import create_initial_review_state, review_config
from app.schemas.findings import AgentFinding
from app.schemas.plan import ApartmentPlan

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "demo_compact_two_bedroom.json"


def test_demo_fixture_is_original_and_declares_licence() -> None:
    data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))

    assert "Original test fixture" in data["metadata"]["fixture_origin"]
    assert data["metadata"]["license"]


def test_demo_plan_is_valid_and_totals_92_sqm() -> None:
    plan = load_demo_plan()

    results = run_deterministic_analysis(plan)

    assert results.geometry_valid is True
    assert results.total_area_m2 == pytest.approx(92.0)


def test_deterministic_evidence_flags_primary_bedroom_direct_access() -> None:
    plan = load_demo_plan()

    results = run_deterministic_analysis(plan)
    privacy = collect_privacy_evidence(plan)

    assert results.a2_status == "violated"
    assert any(
        item.metric == "direct_door_connection"
        and {"room-living", "room-primary"} <= set(item.subject_ids)
        for item in privacy.evidence
    )


def test_daylight_ratio_is_unsupported_without_window_height() -> None:
    results = run_deterministic_analysis(load_demo_plan())

    assert "unsupported_missing_window_height" in results.daylight_ratio_statuses
    assert "unsupported_no_declared_windows" in results.daylight_ratio_statuses


async def test_uncertainty_report_covers_contradiction_clarifications_and_assumptions() -> None:
    plan = load_demo_plan()
    structured = build_structured_brief(plan)

    report = await run_uncertainty_detection(plan, structured)

    contradiction = next(
        item
        for item in report.uncertainties
        if item.type == "contradictory_requirement" and "dining table" in item.description
    )
    assert "8-seat" in contradiction.description
    assert "open living" in contradiction.clarification_question.lower()

    assert any(
        item.type == "ambiguous_requirement" and "Bedroom 2 / Study" in item.description
        for item in report.uncertainties
    )
    assert any(item.type == "unsupported_assumption" for item in report.uncertainties)

    questions = " ".join(report.clarification_questions).lower()
    assert "north direction" in questions
    assert "drawing scale" in questions
    assert "window dimensions" in questions or "sill height" in questions


async def test_workflow_pauses_for_supported_high_finding_and_blocks_unsupported() -> None:
    plan = load_demo_plan()
    structured = build_structured_brief(plan)
    results = run_deterministic_analysis(plan)
    dependencies = build_dependencies(
        structured,
        privacy=[privacy_finding(results)],
        daylight=[unverified_daylight_finding()],
    )
    run_id = uuid4()
    graph = build_review_graph(dependencies=dependencies, checkpointer=InMemorySaver())

    paused = await graph.ainvoke(
        create_initial_review_state(run_id, plan),
        config=review_config(run_id),
    )

    queue_ids = [item["finding_id"] for item in paused["approval_queue"]]
    assert paused["status"] == "awaiting_approval"
    assert queue_ids == ["FND-privacy-demo-001"]
    assert "FND-daylight-demo-001" not in queue_ids

    completed = await resume_review(
        graph,
        run_id,
        {"decisions": [{"finding_id": queue_ids[0], "decision": "accepted"}]},
    )

    assert completed["status"] == "completed"
    assert completed["approval_queue"][0]["decision"] == "accepted"


async def test_second_run_specialist_failure_preserves_completed_findings() -> None:
    plan = load_demo_plan()
    structured = build_structured_brief(plan)
    results = run_deterministic_analysis(plan)
    medium = privacy_finding(results).model_copy(
        update={
            "id": "FND-privacy-demo-002",
            "severity": "medium",
            "requires_human_approval": False,
        }
    )
    dependencies = build_dependencies(
        structured,
        privacy=[medium],
        daylight_error=RuntimeError("simulated Groq timeout"),
    )
    graph = build_review_graph(dependencies=dependencies, checkpointer=InMemorySaver())

    result = await run_review(graph, create_initial_review_state(uuid4(), plan))

    assert result["status"] == "completed"
    assert [item["id"] for item in result["specialist_findings"]] == ["FND-privacy-demo-002"]
    assert any(
        item["node"] == "specialist_daylight" and item["code"] == "specialist_failed"
        for item in result["errors"]
    )
    assert any(
        item["node"] == "specialist_daylight" and item["status"] == "failed"
        for item in result["execution_traces"]
    )


def test_unreadable_and_incomplete_plans_are_rejected() -> None:
    with pytest.raises(ValidationError):
        ApartmentPlan.model_validate_json(b"\xff\xfe\x00")

    data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    data["levels"][0]["rooms"][0].pop("polygon")
    with pytest.raises(ValidationError) as exc_info:
        ApartmentPlan.model_validate(data)
    assert "polygon" in str(exc_info.value)


def test_unsupported_findings_cannot_be_marked_verified() -> None:
    payload = {
        **unverified_daylight_finding().model_dump(),
        "finding_type": "verified",
    }

    with pytest.raises(ValidationError) as exc_info:
        AgentFinding.model_validate(payload)

    assert "unsupported findings cannot be marked as verified" in str(exc_info.value)


def test_live_demo_defaults_to_free_tier_specialist_subset() -> None:
    args = parse_live_args([])

    assert args.specialists.split(",") == ["furniture_clearances", "circulation"]
    assert args.interval == 65.0
    assert args.decision == "accepted"


def test_live_demo_summary_records_approval_resume_without_plan_payloads() -> None:
    run_id = uuid4()
    paused = {
        "status": "awaiting_approval",
        "approval_queue": [
            {
                "finding_id": "FND-1",
                "decision": "pending",
                "finding": {"severity": "high", "title": "Grounded finding"},
            }
        ],
        "specialist_findings": [{"id": "FND-1"}],
        "errors": [],
        "execution_traces": [],
    }
    final = {
        "status": "completed",
        "approval_queue": [
            {
                "finding_id": "FND-1",
                "decision": "accepted",
                "finding": {"severity": "high", "title": "Grounded finding"},
            }
        ],
    }

    summary = summarize_live_run(run_id, paused, final)

    assert summary["paused_status"] == "awaiting_approval"
    assert summary["final_status"] == "completed"
    assert summary["approval_queue_before"][0]["decision"] == "pending"
    assert summary["approval_queue_after"][0]["decision"] == "accepted"
    assert "plan_geometry" not in summary

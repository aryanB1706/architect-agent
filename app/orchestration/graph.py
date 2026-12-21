"""Build the checkpointable LangGraph review workflow."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.pregel import Pregel
from langgraph.types import Command

from app.orchestration.nodes import GraphDependencies, create_workflow_nodes
from app.orchestration.routing import (
    route_after_approval_queue,
    route_after_step,
    route_specialists,
)
from app.orchestration.state import ReviewState


def build_review_graph(
    *,
    dependencies: GraphDependencies | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
) -> Pregel[ReviewState, Any, ReviewState, ReviewState]:
    """Compile the workflow; pass a PostgresSaver for durable, resumable production runs."""
    if dependencies is None:
        from app.orchestration.nodes import default_graph_dependencies

        dependencies = default_graph_dependencies()

    nodes = create_workflow_nodes(dependencies)
    specialist_names = list(dependencies.specialists)
    specialist_nodes = [f"specialist_{name}" for name in specialist_names]

    builder = StateGraph(ReviewState)
    for name, node in nodes.items():
        builder.add_node(name, node)
    builder.add_node("workflow_failed", lambda _: {})

    builder.add_edge(START, "brief_analyst")
    builder.add_conditional_edges(
        "brief_analyst",
        route_after_step,
        {"continue": "uncertainty_detection", "failed": "workflow_failed"},
    )
    builder.add_conditional_edges(
        "uncertainty_detection",
        route_after_step,
        {"continue": "plan_validation", "failed": "workflow_failed"},
    )
    builder.add_conditional_edges(
        "plan_validation",
        route_after_step,
        {"continue": "specialist_analysis", "failed": "workflow_failed"},
    )
    builder.add_conditional_edges(
        "specialist_analysis",
        lambda state: route_specialists(state, specialist_names),
        [*specialist_nodes, "synthesis"],
    )
    for node_name in specialist_nodes:
        builder.add_edge(node_name, "synthesis")
    builder.add_conditional_edges(
        "synthesis",
        route_after_step,
        {"continue": "human_approval_queue", "failed": "workflow_failed"},
    )
    builder.add_conditional_edges(
        "human_approval_queue",
        route_after_approval_queue,
        {"failed": "workflow_failed", "wait": "await_human_approval", "end": END},
    )
    builder.add_edge("await_human_approval", END)
    builder.add_edge("workflow_failed", END)
    return builder.compile(checkpointer=checkpointer)


async def run_review(
    graph: Pregel[ReviewState, Any, ReviewState, ReviewState],
    initial_state: ReviewState,
) -> dict[str, Any]:
    """Invoke a review using the required run_id/thread_id checkpoint key."""
    return await graph.ainvoke(
        initial_state,
        config={"configurable": {"thread_id": str(UUID(initial_state["run_id"]))}},
    )


async def resume_review(
    graph: Pregel[ReviewState, Any, ReviewState, ReviewState],
    run_id: UUID | str,
    decisions: dict[str, Any],
) -> dict[str, Any]:
    """Resume a human-approval interrupt with explicit decision data."""
    normalized_run_id = str(UUID(str(run_id)))
    return await graph.ainvoke(
        Command(resume=decisions),
        config={"configurable": {"thread_id": normalized_run_id}},
    )

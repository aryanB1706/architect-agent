"""Unit tests for the Uncertainty Detection Agent."""

from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage, BaseMessage

from app.agents.llm import LLMGateway
from app.agents.uncertainty import UncertaintyDetectionAgent
from app.core.config import Settings
from app.schemas.brief import FurnitureRequirement, RoomRequirement, StructuredBrief
from app.schemas.plan import (
    AdjacencyRequirement,
    ApartmentConstraint,
    ApartmentConstraints,
    ApartmentPlan,
)

EXAMPLE_BRIEF = (
    "Client wants a compact two-bedroom apartment for a couple working from home "
    "who occasionally host parents."
)


class FakeRunnable:
    """Fake runnable that replays queued LLM responses."""

    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.calls: list[list[BaseMessage]] = []

    async def ainvoke(self, messages: list[BaseMessage]) -> Any:
        self.calls.append(list(messages))
        if not self.responses:
            raise AssertionError("fake LLM received more calls than expected")
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


class FakeChatModel:
    """Fake chat model exposing the LangChain structured-output hook."""

    def __init__(self, responses: list[Any]) -> None:
        self.runnable = FakeRunnable(responses)

    def with_structured_output(
        self,
        schema: Any,
        *,
        include_raw: bool = False,
        **kwargs: Any,
    ) -> FakeRunnable:
        return self.runnable


def make_structured_brief(**overrides: Any) -> StructuredBrief:
    data: dict[str, Any] = {
        "original_brief": EXAMPLE_BRIEF,
        "required_rooms": [],
        "client_preferences": [],
        "functional_requirements": [],
        "apartment_constraints": [],
        "furniture_requirements": [],
        "success_criteria": [],
        "assumptions": [],
        "unknowns": [],
        "source_references": [],
    }
    data.update(overrides)
    return StructuredBrief.model_validate(data)


def base_raw_plan() -> dict[str, Any]:
    return {
        "project": {
            "id": "apt-1",
            "name": "Two-bedroom apartment",
            "units": "mm",
            "north_angle_deg": 0,
        },
        "metadata": {},
        "levels": [
            {
                "id": "L1",
                "rooms": [
                    {"id": "room-living", "name": "Living", "type": "living"},
                    {"id": "room-kitchen", "name": "Kitchen", "type": "kitchen"},
                ],
                "windows": [
                    {
                        "id": "win-living",
                        "room_id": "room-living",
                        "sill_height_mm": 900,
                    }
                ],
                "furniture": [],
            }
        ],
        "constraints": [],
        "adjacency_requirements": [],
    }


def semantic_response(uncertainties: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "raw": AIMessage(
            content="semantic uncertainties",
            usage_metadata={"input_tokens": 100, "output_tokens": 50, "total_tokens": 150},
            response_metadata={"model_name": "test-groq-model"},
        ),
        "parsed": {"uncertainties": uncertainties},
        "parsing_error": None,
    }


def assert_uncertainty_shape(uncertainty: Any) -> None:
    assert uncertainty.id
    assert uncertainty.description
    assert uncertainty.type in {
        "missing_information",
        "ambiguous_requirement",
        "contradictory_requirement",
        "unsupported_assumption",
        "clarification_required",
    }
    assert uncertainty.impact in {"critical", "high", "medium", "low"}
    assert 0 <= uncertainty.confidence <= 1
    assert uncertainty.clarification_question.endswith("?")


async def test_missing_north_scale_and_sill_heights_are_detected() -> None:
    raw_plan = {
        "project": {"id": "apt-1", "name": "Apartment", "units": "mm"},
        "metadata": {"notes": "Drawing scale may be unreliable."},
        "levels": [
            {
                "id": "L1",
                "rooms": [{"id": "room-living", "name": "Living", "type": "living"}],
                "windows": [
                    {
                        "id": "win-living",
                        "room_id": "room-living",
                        "width_mm": 1800,
                    }
                ],
                "furniture": [],
            }
        ],
    }
    agent = UncertaintyDetectionAgent(enable_semantic_analysis=False)

    report = await agent.detect(
        EXAMPLE_BRIEF,
        make_structured_brief(),
        ApartmentConstraints(),
        raw_plan,
    )

    for uncertainty in report.uncertainties:
        assert_uncertainty_shape(uncertainty)

    north = next(item for item in report.uncertainties if "north" in item.description.lower())
    assert north.type == "missing_information"
    assert "north" in north.clarification_question.lower()

    sill = next(item for item in report.uncertainties if "sill" in item.description.lower())
    assert sill.type == "missing_information"
    assert "win-living" in sill.description
    assert "win-living" in sill.clarification_question

    scale = next(item for item in report.uncertainties if "scale" in item.description.lower())
    assert scale.type == "ambiguous_requirement"
    assert "scale" in scale.clarification_question.lower()
    assert "reliable" in scale.clarification_question.lower()

    assert report.clarification_questions
    assert north.clarification_question in report.clarification_questions


async def test_apartment_plan_model_with_missing_north_and_sill_is_detected() -> None:
    plan = ApartmentPlan.model_validate(
        {
            "schema_version": "1.0",
            "project": {"id": "apt-1", "name": "Apartment"},
            "brief": {"text": EXAMPLE_BRIEF},
            "levels": [
                {
                    "id": "L1",
                    "rooms": [
                        {
                            "id": "room-living",
                            "name": "Living",
                            "type": "living",
                            "polygon": [[0, 0], [4000, 0], [4000, 3000], [0, 3000]],
                        }
                    ],
                    "walls": [
                        {
                            "id": "wall-living",
                            "start": [0, 0],
                            "end": [4000, 0],
                            "thickness_mm": 200,
                            "type": "exterior",
                        }
                    ],
                    "windows": [
                        {
                            "id": "win-living",
                            "room_id": "room-living",
                            "wall_id": "wall-living",
                            "position": [1000, 0],
                            "width_mm": 1500,
                            "orientation_deg": 180,
                        }
                    ],
                }
            ],
        }
    )
    assert plan.project.north_angle_deg is None
    agent = UncertaintyDetectionAgent(enable_semantic_analysis=False)

    report = await agent.detect(
        EXAMPLE_BRIEF,
        make_structured_brief(),
        plan.apartment_constraints,
        plan,
    )

    descriptions = " ".join(item.description.lower() for item in report.uncertainties)
    assert "north direction is missing" in descriptions
    assert "sill heights are unavailable" in descriptions


async def test_ambiguous_bedroom_study_usage_is_detected() -> None:
    raw_plan = base_raw_plan()
    raw_plan["levels"][0]["rooms"].extend(
        [
            {"id": "room-primary", "name": "Primary bedroom", "type": "bedroom"},
            {"id": "room-bedroom-2", "name": "Bedroom 2 / Study", "type": "bedroom"},
        ]
    )
    structured = make_structured_brief(
        required_rooms=[
            {"name": "Bedroom", "purpose": "unknown", "quantity": 2},
        ],
        functional_requirements=["couple working from home", "occasionally host parents"],
    )
    agent = UncertaintyDetectionAgent(enable_semantic_analysis=False)

    report = await agent.detect(EXAMPLE_BRIEF, structured, ApartmentConstraints(), raw_plan)

    ambiguous = [
        item
        for item in report.uncertainties
        if item.type == "ambiguous_requirement" and "Bedroom 2 / Study" in item.description
    ]
    assert ambiguous
    assert "Bedroom 2 / Study" in ambiguous[0].clarification_question
    assert ambiguous[0].clarification_question.endswith("?")


async def test_secondary_bedroom_usage_is_ambiguous_for_wfh_and_guest_brief() -> None:
    raw_plan = base_raw_plan()
    raw_plan["levels"][0]["rooms"].extend(
        [
            {"id": "room-primary", "name": "Primary bedroom", "type": "bedroom"},
            {"id": "room-bedroom-2", "name": "Bedroom 2", "type": "bedroom"},
        ]
    )
    structured = make_structured_brief(
        functional_requirements=["couple working from home", "occasionally host parents"],
    )
    agent = UncertaintyDetectionAgent(enable_semantic_analysis=False)

    report = await agent.detect(EXAMPLE_BRIEF, structured, ApartmentConstraints(), raw_plan)

    ambiguous = [
        item
        for item in report.uncertainties
        if item.type == "ambiguous_requirement" and "Bedroom 2" in item.description
    ]
    assert ambiguous
    assert "work-from-home" in ambiguous[0].description


async def test_eight_seat_dining_table_conflicts_with_open_living_preference() -> None:
    raw_plan = base_raw_plan()
    print_brief = "Client wants an open living space and an eight-seat dining table for hosting."
    structured = make_structured_brief(
        original_brief=print_brief,
        client_preferences=["open living room preference"],
        furniture_requirements=[
            {
                "item": "eight-seat dining table",
                "room": "Living room",
                "quantity": 1,
                "requirements": [],
                "source_references": [print_brief],
            }
        ],
    )
    raw_plan["levels"][0]["furniture"].append(
        {
            "id": "furn-dining",
            "room_id": "room-living",
            "type": "dining_table",
            "seats": 8,
        }
    )
    agent = UncertaintyDetectionAgent(enable_semantic_analysis=False)

    report = await agent.detect(print_brief, structured, ApartmentConstraints(), raw_plan)

    conflict = next(
        item
        for item in report.uncertainties
        if item.type == "contradictory_requirement" and "dining table" in item.description.lower()
    )
    assert "open living" in conflict.description.lower()
    assert "8-seat" in conflict.description
    assert "dining table" in conflict.clarification_question.lower()


async def test_contradictory_adjacency_and_numeric_constraints_are_detected() -> None:
    constraints = ApartmentConstraints(
        constraints=[
            ApartmentConstraint(
                id="C1",
                type="min_clearance",
                target="room-living",
                value=900,
                unit="mm",
            ),
            ApartmentConstraint(
                id="C2",
                type="max_clearance",
                target="room-living",
                value=600,
                unit="mm",
            ),
        ],
        adjacency_requirements=[
            AdjacencyRequirement(
                id="A1",
                room_a="room-kitchen",
                room_b="room-living",
                relation="required",
            ),
            AdjacencyRequirement(
                id="A2",
                room_a="room-kitchen",
                room_b="room-living",
                relation="prohibited_direct_access",
            ),
        ],
    )
    agent = UncertaintyDetectionAgent(enable_semantic_analysis=False)

    report = await agent.detect(
        EXAMPLE_BRIEF,
        make_structured_brief(),
        constraints,
        base_raw_plan(),
    )

    contradictions = [
        item for item in report.uncertainties if item.type == "contradictory_requirement"
    ]
    adjacency = next(
        item
        for item in contradictions
        if "adjacency requirements conflict" in item.description.lower()
    )
    assert "Kitchen" in adjacency.description
    assert "Living" in adjacency.description
    assert "direct access" in adjacency.clarification_question

    numeric = next(
        item for item in contradictions if "C1" in item.description and "C2" in item.description
    )
    assert "900" in numeric.description
    assert "600" in numeric.description
    assert "clearance" in numeric.clarification_question


async def test_brief_open_kitchen_conflicts_with_prohibited_adjacency() -> None:
    brief = "Kitchen should be open to the living room."
    constraints = ApartmentConstraints(
        adjacency_requirements=[
            AdjacencyRequirement(
                id="A2",
                room_a="room-kitchen",
                room_b="room-living",
                relation="prohibited_direct_access",
            )
        ]
    )
    structured = make_structured_brief(
        original_brief=brief,
        client_preferences=["open kitchen to living room"],
    )
    agent = UncertaintyDetectionAgent(enable_semantic_analysis=False)

    report = await agent.detect(brief, structured, constraints, base_raw_plan())

    conflict = next(
        item
        for item in report.uncertainties
        if item.type == "contradictory_requirement"
        and "A2" in item.description
        and "open kitchen/living" in item.description
    )
    assert "A2" in conflict.source_references


async def test_missing_required_room_is_detected() -> None:
    structured = make_structured_brief(
        required_rooms=[
            RoomRequirement(name="Study", purpose="work from home", quantity=1),
        ]
    )
    agent = UncertaintyDetectionAgent(enable_semantic_analysis=False)

    report = await agent.detect(EXAMPLE_BRIEF, structured, ApartmentConstraints(), base_raw_plan())

    missing = next(
        item
        for item in report.uncertainties
        if item.type == "missing_information" and "Study" in item.description
    )
    assert "study" in missing.clarification_question.lower()


async def test_unsupported_assumptions_and_unknowns_produce_questions() -> None:
    structured = make_structured_brief(
        assumptions=["Bedrooms are intended for sleeping"],
        unknowns=["client_preferences: unknown", "room purpose for Bedroom 2: unknown"],
        furniture_requirements=[FurnitureRequirement(item="desk", room="Bedroom 2", quantity=1)],
    )
    agent = UncertaintyDetectionAgent(enable_semantic_analysis=False)

    report = await agent.detect(EXAMPLE_BRIEF, structured, ApartmentConstraints(), None)

    assumption = next(
        item for item in report.uncertainties if item.type == "unsupported_assumption"
    )
    assert "Bedrooms are intended for sleeping" in assumption.description
    assert assumption.clarification_question.startswith("Can you confirm")

    questions = {item.clarification_question for item in report.uncertainties}
    assert "What are the client's design preferences?" in questions
    assert "What is the intended purpose of Bedroom 2?" in questions
    assert "No apartment plan data was supplied" in " ".join(
        item.description for item in report.uncertainties
    )


async def test_semantic_llm_output_is_merged_and_deduplicated() -> None:
    raw_plan = base_raw_plan()
    raw_plan["project"].pop("north_angle_deg")
    model = FakeChatModel(
        [
            semantic_response(
                [
                    {
                        "description": "North direction is missing from the plan; "
                        "orientation-dependent daylight and privacy analysis cannot be confirmed.",
                        "type": "missing_information",
                        "impact": "high",
                        "confidence": 0.99,
                        "clarification_question": (
                            "What is the north direction (north angle in degrees) for the "
                            "apartment plan?"
                        ),
                        "source_references": ["project.north_angle_deg"],
                    },
                    {
                        "description": "Balcony access is not shown on the plan.",
                        "type": "clarification_required",
                        "impact": "medium",
                        "confidence": 0.65,
                        "clarification_question": "How is the balcony accessed from the apartment?",
                        "source_references": ["plan_data"],
                    },
                ]
            )
        ]
    )
    gateway = LLMGateway(
        settings=Settings(groq_model="test-groq-model"),
        chat_model=model,  # type: ignore[arg-type]
    )
    agent = UncertaintyDetectionAgent(gateway=gateway)

    report = await agent.detect(
        EXAMPLE_BRIEF,
        make_structured_brief(),
        ApartmentConstraints(),
        raw_plan,
    )

    balcony = next(item for item in report.uncertainties if "Balcony access" in item.description)
    assert balcony.type == "clarification_required"
    assert balcony.clarification_question in report.clarification_questions

    north_matches = [
        item
        for item in report.uncertainties
        if "north direction is missing" in item.description.lower()
    ]
    assert len(north_matches) == 1
    assert len(model.runnable.calls) == 1
    assert [item.id for item in report.uncertainties] == [
        f"UNC-{index:03d}" for index in range(1, len(report.uncertainties) + 1)
    ]


async def test_semantic_llm_failure_degrades_to_deterministic_uncertainties() -> None:
    raw_plan = base_raw_plan()
    raw_plan["project"].pop("north_angle_deg")
    gateway = LLMGateway(settings=Settings(groq_api_key=""))
    agent = UncertaintyDetectionAgent(gateway=gateway, enable_semantic_analysis=True)

    report = await agent.detect(
        EXAMPLE_BRIEF,
        make_structured_brief(),
        ApartmentConstraints(),
        raw_plan,
    )

    assert any(
        "north direction is missing" in item.description.lower() for item in report.uncertainties
    )
    assert report.clarification_questions

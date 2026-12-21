"""Unit tests for the Brief Analyst Agent with mocked LLM responses."""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from pydantic import ValidationError

from app.agents.brief_extractor import BriefAnalystAgent
from app.agents.llm import LLMGateway
from app.core.config import Settings
from app.core.errors import LLMConfigurationError, LLMError, LLMValidationError
from app.schemas.brief import BriefExtraction, RoomRequirement, StructuredBrief
from app.schemas.plan import ClientBrief

EXAMPLE_BRIEF = (
    "Client wants a compact two-bedroom apartment for a couple working from home "
    "who occasionally host parents."
)


class FakeRunnable:
    """Fake structured-output runnable that replays queued responses."""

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
        self.requested_schema: Any = None
        self.include_raw: bool | None = None
        self.kwargs: dict[str, Any] = {}

    def with_structured_output(
        self,
        schema: Any,
        *,
        include_raw: bool = False,
        **kwargs: Any,
    ) -> FakeRunnable:
        self.requested_schema = schema
        self.include_raw = include_raw
        self.kwargs = dict(kwargs)
        return self.runnable


def make_raw_message(content: str = "structured response") -> AIMessage:
    return AIMessage(
        content=content,
        usage_metadata={"input_tokens": 120, "output_tokens": 80, "total_tokens": 200},
        response_metadata={"model_name": "test-groq-model"},
    )


def make_structured_response(extraction: dict[str, Any]) -> dict[str, Any]:
    return {
        "raw": make_raw_message(),
        "parsed": extraction,
        "parsing_error": None,
    }


def make_invalid_response(error: str = "bad structured output") -> dict[str, Any]:
    return {
        "raw": make_raw_message("{not valid json"),
        "parsed": None,
        "parsing_error": ValueError(error),
    }


def make_agent(responses: list[Any]) -> tuple[BriefAnalystAgent, FakeChatModel]:
    model = FakeChatModel(responses)
    settings = Settings(llm_max_retries=2, groq_model="test-groq-model")
    gateway = LLMGateway(settings=settings, chat_model=model)  # type: ignore[arg-type]
    return BriefAnalystAgent(gateway=gateway), model


async def test_extracts_structured_brief_from_example() -> None:
    extraction = {
        "required_rooms": [
            {
                "name": "Bedroom",
                "purpose": "sleeping",
                "quantity": 2,
                "source_references": ["two-bedroom apartment"],
            },
            {
                "name": "Living room",
                "purpose": "",
                "quantity": 1,
                "source_references": [],
            },
        ],
        "client_preferences": ["compact layout"],
        "functional_requirements": [
            "space for a couple working from home",
            "occasional guest accommodation for parents",
        ],
        "apartment_constraints": ["compact apartment"],
        "furniture_requirements": [
            {
                "item": "desk",
                "room": "Bedroom",
                "quantity": 2,
                "requirements": ["work-from-home setup"],
                "source_references": ["working from home"],
            }
        ],
        "success_criteria": ["supports working from home and hosting parents"],
        "assumptions": [],
        "unknowns": [
            "open living room preference: unknown",
            "kitchen privacy preference: unknown",
            "storage requirements: unknown",
        ],
        "source_references": [EXAMPLE_BRIEF],
    }
    agent, model = make_agent([make_structured_response(extraction)])

    result = await agent.analyze(EXAMPLE_BRIEF)

    assert isinstance(result, StructuredBrief)
    assert result.original_brief == EXAMPLE_BRIEF
    assert model.requested_schema is BriefExtraction
    assert model.include_raw is True
    assert [(room.name, room.quantity, room.purpose) for room in result.required_rooms] == [
        ("Bedroom", 2, "sleeping"),
        ("Living room", 1, "unknown"),
    ]
    assert result.client_preferences == ["compact layout"]
    assert result.functional_requirements == [
        "space for a couple working from home",
        "occasional guest accommodation for parents",
    ]
    assert result.apartment_constraints == ["compact apartment"]
    assert result.furniture_requirements[0].item == "desk"
    assert result.furniture_requirements[0].room == "Bedroom"
    assert result.furniture_requirements[0].requirements == ["work-from-home setup"]
    assert result.success_criteria == ["supports working from home and hosting parents"]
    assert "open living room preference: unknown" in result.unknowns
    assert "kitchen privacy preference: unknown" in result.unknowns
    assert "storage requirements: unknown" in result.unknowns
    assert "room purpose for Living room: unknown" in result.unknowns
    assert result.source_references == [EXAMPLE_BRIEF]


async def test_missing_information_is_marked_unknown() -> None:
    extraction = {
        "required_rooms": [{"name": "Bedroom", "purpose": "Unknown", "quantity": 1}],
        "furniture_requirements": [{"item": "bed"}],
    }
    agent, _ = make_agent([make_structured_response(extraction)])

    result = await agent.analyze(EXAMPLE_BRIEF)

    assert result.required_rooms[0].purpose == "unknown"
    assert result.furniture_requirements[0].room == "unknown"
    assert result.client_preferences == []
    assert "room purpose for Bedroom: unknown" in result.unknowns
    assert "client_preferences: unknown" in result.unknowns
    assert "functional_requirements: unknown" in result.unknowns
    assert "apartment_constraints: unknown" in result.unknowns
    assert "success_criteria: unknown" in result.unknowns
    assert result.original_brief == EXAMPLE_BRIEF


async def test_accepts_client_brief_and_includes_explicit_goals() -> None:
    extraction = {
        "required_rooms": [{"name": "Bedroom", "purpose": "sleeping", "quantity": 2}],
        "client_preferences": ["open living room"],
        "functional_requirements": ["work from home"],
        "apartment_constraints": ["compact"],
        "furniture_requirements": [{"item": "desk", "room": "Bedroom"}],
        "success_criteria": ["comfortable daily living"],
    }
    agent, model = make_agent([make_structured_response(extraction)])

    result = await agent.analyze(
        ClientBrief(
            text=EXAMPLE_BRIEF,
            goals=["Keep the apartment bright"],
            assumptions=["Two occupants"],
        )
    )

    assert result.original_brief == EXAMPLE_BRIEF
    assert result.required_rooms[0].purpose == "sleeping"
    assert model.runnable.calls[0][1].content.find("Keep the apartment bright") >= 0
    assert model.runnable.calls[0][1].content.find("Two occupants") >= 0


async def test_repairs_malformed_response_once() -> None:
    extraction = {
        "required_rooms": [{"name": "Bedroom", "purpose": "sleeping", "quantity": 2}],
        "client_preferences": [],
        "functional_requirements": ["work from home"],
        "apartment_constraints": [],
        "furniture_requirements": [],
        "success_criteria": [],
    }
    agent, model = make_agent(
        [
            make_invalid_response("required_rooms: Input should be a valid list"),
            make_structured_response(extraction),
        ]
    )

    result = await agent.analyze(EXAMPLE_BRIEF)

    assert result.required_rooms[0].quantity == 2
    assert len(model.runnable.calls) == 2
    assert len(model.runnable.calls[1]) == 4
    assert isinstance(model.runnable.calls[1][2], AIMessage)
    repair_message = model.runnable.calls[1][-1]
    assert isinstance(repair_message, HumanMessage)
    assert "did not pass validation" in str(repair_message.content)
    assert "required_rooms: Input should be a valid list" in str(repair_message.content)


async def test_repairs_pydantic_validation_failure_in_parsed_payload() -> None:
    malformed = make_structured_response({"required_rooms": "not-a-list"})
    valid = make_structured_response(
        {
            "required_rooms": [{"name": "Bedroom", "purpose": "sleeping"}],
            "client_preferences": ["quiet"],
            "functional_requirements": ["sleep"],
            "apartment_constraints": [],
            "furniture_requirements": [],
            "success_criteria": [],
        }
    )
    agent, model = make_agent([malformed, valid])

    result = await agent.analyze(EXAMPLE_BRIEF)

    assert result.required_rooms == [
        RoomRequirement(name="Bedroom", purpose="sleeping", quantity=1)
    ]
    assert len(model.runnable.calls) == 2


async def test_raises_validation_error_after_single_repair_attempt() -> None:
    agent, model = make_agent(
        [
            make_invalid_response("first failure"),
            make_invalid_response("second failure"),
        ]
    )

    with pytest.raises(LLMValidationError) as exc_info:
        await agent.analyze(EXAMPLE_BRIEF)

    assert exc_info.value.code == "llm_output_invalid"
    assert len(model.runnable.calls) == 2


async def test_retries_transient_error_then_succeeds() -> None:
    extraction = {
        "required_rooms": [{"name": "Bedroom", "purpose": "sleeping"}],
        "client_preferences": [],
        "functional_requirements": [],
        "apartment_constraints": [],
        "furniture_requirements": [],
        "success_criteria": [],
    }
    agent, model = make_agent(
        [
            ConnectionError("temporary network failure"),
            make_structured_response(extraction),
        ]
    )

    result = await agent.analyze(EXAMPLE_BRIEF)

    assert result.original_brief == EXAMPLE_BRIEF
    assert len(model.runnable.calls) == 2


async def test_transient_error_exhaustion_raises_llm_error() -> None:
    agent, model = make_agent(
        [
            ConnectionError("temporary network failure"),
            ConnectionError("still unavailable"),
        ]
    )

    with pytest.raises(LLMError) as exc_info:
        await agent.analyze(EXAMPLE_BRIEF)

    assert exc_info.value.code == "llm_unavailable"
    assert len(model.runnable.calls) == 2


async def test_missing_groq_api_key_raises_configuration_error() -> None:
    settings = Settings(groq_api_key="")
    gateway = LLMGateway(settings=settings)

    with pytest.raises(LLMConfigurationError) as exc_info:
        await gateway.structured(
            output_schema=BriefExtraction,
            messages=[HumanMessage(content="hello")],
        )

    assert exc_info.value.code == "llm_not_configured"


def test_room_purpose_none_is_normalized_to_unknown() -> None:
    draft = BriefExtraction.model_validate(
        {"required_rooms": [{"name": "Kitchen", "purpose": None}]}
    )

    assert draft.required_rooms[0].purpose == "unknown"


def test_brief_extraction_rejects_wrong_field_types() -> None:
    with pytest.raises(ValidationError):
        BriefExtraction.model_validate({"required_rooms": "two bedrooms"})


async def test_gpt_oss_uses_strict_json_schema_structured_output() -> None:
    model = FakeChatModel([make_structured_response({"required_rooms": []})])
    settings = Settings(llm_max_retries=2, groq_model="openai/gpt-oss-120b")
    gateway = LLMGateway(settings=settings, chat_model=model)  # type: ignore[arg-type]

    result = await gateway.structured(
        output_schema=BriefExtraction,
        messages=[HumanMessage(content="hello")],
    )

    assert result.output.required_rooms == []
    assert model.kwargs == {"method": "json_schema", "strict": True}

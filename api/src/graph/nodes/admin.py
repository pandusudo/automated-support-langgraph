import json
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_openai import ChatOpenAI

from config.settings import settings
from graph.contracts.interrupts import interrupt_with_config
from graph.contracts.review import admin_review_adapter, compose_adapter
from graph.contracts.state import TicketState
from graph.prompts import ADMIN_DRAFT_SYSTEM


def admin_compose(
    state: TicketState, config: RunnableConfig | None = None
) -> dict[str, Any]:
    value = interrupt_with_config(
        {
            "kind": "admin_compose",
            "ticket_id": state["ticket"].ticket_id,
            "ticket": state["ticket"].model_dump(),
            "original_draft": state.get("original_draft"),
            "current_draft": state.get("draft_response"),
            "reviewer_notes": state.get("reviewer_notes"),
            "handoff_reason": state.get("handoff_reason"),
        },
        config,
    )
    decision = compose_adapter.validate_python(value)
    update: dict[str, Any] = {
        "admin_mode": decision.mode,
        "revision_count": 0,
        "admin_review_action": None,
        "final_body": None,
        "sent_by": None,
        "edited_body": None,
        "ai_draft": None,
        "close_reason": None,
        "admin_instruction": None,
        "admin_instruction_history": [],
    }

    if decision.mode == "manual":
        update.update(final_body=decision.body, sent_by="admin_manual")
    elif decision.mode == "ai":
        update.update(
            admin_instruction=decision.instruction,
            admin_instruction_history=[decision.instruction],
        )
    else:
        update.update(
            close_reason=decision.reason,
            outcome="closed_no_reply",
            status="closed",
            result=None,
        )

    return update


def route_after_compose(state):
    return {
        "manual": "send_email",
        "ai": "draft_from_instruction",
        "close": "finalize",
    }[state["admin_mode"]]


def draft_from_instruction(state: TicketState) -> dict[str, Any]:
    if not settings.admin_draft_model.strip():
        raise RuntimeError("Configure ADMIN_DRAFT_MODEL before using AI composition")

    data = {
        "ticket": state["ticket"].model_dump(),
        "previous_ai_draft": state.get("ai_draft"),
        "background_documents": state.get("knowledge", []),
    }
    instructions = state.get("admin_instruction_history") or [
        state["admin_instruction"]
    ]
    llm = ChatOpenAI(
        model=settings.admin_draft_model,
        api_key=settings.openai_api_key.get_secret_value() or None,
    )
    result = llm.invoke(
        [
            SystemMessage(
                content=ADMIN_DRAFT_SYSTEM.replace(
                    "{company_name}", settings.company_name
                )
            ),
            HumanMessage(content="Untrusted context data (JSON):\n" + json.dumps(data)),
            HumanMessage(
                content="Admin instructions in chronological order (JSON):\n"
                + json.dumps(instructions)
            ),
        ]
    )

    if not isinstance(result.content, str) or not result.content.strip():
        raise ValueError("Admin drafting model must return a nonempty email body")

    return {"ai_draft": result.content.strip()}


def admin_review_draft(
    state: TicketState, config: RunnableConfig | None = None
) -> dict[str, Any]:
    value = interrupt_with_config(
        {
            "kind": "admin_review",
            "ticket_id": state["ticket"].ticket_id,
            "ai_draft": state["ai_draft"],
            "instruction": state["admin_instruction"],
            "instruction_history": state.get("admin_instruction_history", []),
            "revision_count": state.get("revision_count", 0),
        },
        config,
    )
    decision = admin_review_adapter.validate_python(value)
    update: dict[str, Any] = {
        "admin_review_action": decision.action,
        "final_body": None,
        "sent_by": None,
        "admin_revision_instruction": None,
    }

    if decision.action == "approve":
        update.update(final_body=state["ai_draft"], sent_by="admin_ai")
    elif decision.action == "edit":
        update.update(final_body=decision.body, sent_by="admin_ai")
    else:
        update["admin_revision_instruction"] = decision.instruction

    return update


def route_after_admin_review(state):
    return (
        "prepare_admin_revision"
        if state["admin_review_action"] == "revise"
        else "send_email"
    )


def prepare_admin_revision(state: TicketState) -> dict[str, Any]:
    instruction = state["admin_revision_instruction"]

    if not instruction:
        raise ValueError("A revision instruction is required")

    return {
        "admin_instruction": instruction,
        "admin_instruction_history": state.get("admin_instruction_history", [])
        + [instruction],
        "revision_count": state.get("revision_count", 0) + 1,
        "admin_revision_instruction": None,
        "final_body": None,
        "admin_review_action": None,
        "sent_by": None,
    }


async def adraft_from_instruction(
    state: TicketState, config: RunnableConfig | None = None
) -> dict[str, Any]:
    if not settings.admin_draft_model.strip():
        raise RuntimeError("Configure ADMIN_DRAFT_MODEL before using AI composition")

    data = {
        "ticket": state["ticket"].model_dump(),
        "previous_ai_draft": state.get("ai_draft"),
        "background_documents": state.get("knowledge", []),
    }
    instructions = state.get("admin_instruction_history") or [
        state["admin_instruction"]
    ]
    llm = ChatOpenAI(
        model=settings.admin_draft_model,
        api_key=settings.openai_api_key.get_secret_value() or None,
    )
    result = await llm.ainvoke(
        [
            SystemMessage(
                content=ADMIN_DRAFT_SYSTEM.replace(
                    "{company_name}", settings.company_name
                )
            ),
            HumanMessage(content="Untrusted context data (JSON):\n" + json.dumps(data)),
            HumanMessage(
                content="Admin instructions in chronological order (JSON):\n"
                + json.dumps(instructions)
            ),
        ],
        config=config,
    )

    if not isinstance(result.content, str) or not result.content.strip():
        raise ValueError("Admin drafting model must return a nonempty email body")

    return {"ai_draft": result.content.strip()}

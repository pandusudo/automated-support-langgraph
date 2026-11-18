import json
import re

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_openai import ChatOpenAI

from config.settings import settings
from graph.contracts.state import TicketState

RELEVANCE_THRESHOLD = 50
URGENCY_ESCALATION_THRESHOLD = 80


def assess_risk_gate(state: TicketState) -> str:
    """After drafting, decide whether to auto-send or require human review.

    Structured triage and evidence assessments require review during evaluation.
    Legacy checkpoints keep the existing score and urgency gate.
    """
    from graph.nodes.handling import validate_email_body

    if state.get("evidence_status") is not None or state.get("triage") is not None:
        return "human_review_checkpoint"

    try:
        validate_email_body(state.get("draft_response"))
    except ValueError:
        return "human_review_checkpoint"

    if state.get("draft_issue") or state.get("regenerate_count", 0):
        return "human_review_checkpoint"

    relevance = state.get("relevance_score", 0)
    urgency = state.get("urgency_score", 0)

    if relevance >= RELEVANCE_THRESHOLD and urgency < URGENCY_ESCALATION_THRESHOLD:
        return "send_email"

    return "human_review_checkpoint"


def generate_email(state: TicketState) -> dict:
    """Generate the AI-drafted email to the user using the retrieved knowledge."""
    ticket = state["ticket"]
    knowledge = state.get("knowledge", [])
    from graph.prompts import EMAIL_SYSTEM

    llm = ChatOpenAI(
        model=settings.draft_model,
        api_key=settings.openai_api_key.get_secret_value() or None,
        temperature=0,
    )
    messages = [
        SystemMessage(
            content=EMAIL_SYSTEM.replace("{company_name}", settings.company_name)
        ),
        HumanMessage(
            content=json.dumps(
                {
                    "ticket": ticket.model_dump(),
                    "knowledge": knowledge,
                    "references": state.get("document_references", []),
                    "previous_draft": state.get("previous_draft"),
                }
            )
        ),
    ]

    if state.get("reviewer_notes"):
        messages.append(
            HumanMessage(content="Reviewer revision notes: " + state["reviewer_notes"])
        )

    result = llm.invoke(messages)
    issue = (
        "non_text"
        if not isinstance(result.content, str)
        else "empty"
        if not result.content.strip()
        else None
    )

    if issue:
        return {"draft_issue": issue, "draft_response": None, "result": None}

    assert isinstance(result.content, str)
    body = result.content.strip()

    return {
        "draft_issue": "unresolved_todo"
        if re.search(r"\{\{TODO:.*?\}\}", body, re.DOTALL)
        else None,
        "draft_response": body,
        "result": body,
        "original_draft": state.get("original_draft") or body,
    }


async def agenerate_email(
    state: TicketState, config: RunnableConfig | None = None
) -> dict:
    """Generate the AI-drafted email to the user using the retrieved knowledge."""
    ticket = state["ticket"]
    knowledge = state.get("knowledge", [])
    from graph.prompts import EMAIL_SYSTEM

    llm = ChatOpenAI(
        model=settings.draft_model,
        api_key=settings.openai_api_key.get_secret_value() or None,
        temperature=0,
    )
    messages = [
        SystemMessage(
            content=EMAIL_SYSTEM.replace("{company_name}", settings.company_name)
        ),
        HumanMessage(
            content=json.dumps(
                {
                    "ticket": ticket.model_dump(),
                    "knowledge": knowledge,
                    "references": state.get("document_references", []),
                    "previous_draft": state.get("previous_draft"),
                }
            )
        ),
    ]

    if state.get("reviewer_notes"):
        messages.append(
            HumanMessage(content="Reviewer revision notes: " + state["reviewer_notes"])
        )

    result = await llm.ainvoke(messages, config=config)
    issue = (
        "non_text"
        if not isinstance(result.content, str)
        else "empty"
        if not result.content.strip()
        else None
    )

    if issue:
        return {"draft_issue": issue, "draft_response": None, "result": None}

    assert isinstance(result.content, str)
    body = result.content.strip()

    return {
        "draft_issue": "unresolved_todo"
        if re.search(r"\{\{TODO:.*?\}\}", body, re.DOTALL)
        else None,
        "draft_response": body,
        "result": body,
        "original_draft": state.get("original_draft") or body,
    }

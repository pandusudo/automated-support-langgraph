import json
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field

from config.settings import settings
from graph.contracts.state import Ticket, TicketState

MAX_RETRIES = 2


def create_ticket(state: TicketState) -> dict:
    """First node: build a structured ticket from the raw inputs."""
    ticket = Ticket(
        ticket_id=state["ticket_id"], raw_text=state["content"], email=state["email"]
    )

    return {
        "ticket": ticket,
        "current_query": state["content"],
        "previous_queries": [state["content"]],
        "retry_count": 0,
        "regenerate_count": 0,
        "max_retries": MAX_RETRIES,
    }


class TicketAssessment(BaseModel):
    """Structured output for the ticket assessment node."""

    urgency_score: int = Field(ge=0, le=100, description="Urgency score from 0 to 100")
    scope_decision: Literal["in_scope", "out_of_scope", "uncertain"]
    scope_reason: str = Field(min_length=1)
    scope_reason_code: Literal[
        "supported_topic", "unrelated_topic", "insufficient_context", "mixed_topics"
    ]


def assess_ticket(state: TicketState) -> dict:
    """Score urgency (0-100) and check if the ticket is in scope.

    0 urgency means low urgency, 100 means very high urgency. in_scope is true
    when the request is relevant to our company, false otherwise.
    """
    ticket = state["ticket"]
    llm = ChatOpenAI(
        model=settings.assessment_model,
        api_key=settings.openai_api_key.get_secret_value() or None,
        temperature=0,
    ).with_structured_output(TicketAssessment)
    from graph.prompts import SCOPE_SYSTEM

    result = TicketAssessment.model_validate(
        llm.invoke(
            [
                SystemMessage(
                    content=SCOPE_SYSTEM
                    + "\nBusiness profile: "
                    + json.dumps(
                        {
                            "name": settings.company_name,
                            "description": settings.company_description,
                            "support_topics": settings.support_topics,
                        }
                    )
                ),
                HumanMessage(
                    content=json.dumps(
                        {"email": ticket.email, "ticket": ticket.raw_text}
                    )
                ),
            ]
        )
    )

    return {
        "urgency_score": result.urgency_score,
        "scope_decision": result.scope_decision,
        "scope_reason": result.scope_reason,
        "scope_reason_code": result.scope_reason_code,
        "in_scope": {"in_scope": True, "out_of_scope": False, "uncertain": None}[
            result.scope_decision
        ],
    }


def out_of_scope_response(state: TicketState) -> dict:
    """Node: produce a response for out-of-scope tickets."""

    return {"result": "Sorry, I can't help you with that"}


def route_after_assess(state: TicketState) -> str:
    """Route to the out-of-scope response or continue scoring relevance."""
    decision = state.get("scope_decision")

    if decision == "uncertain" or (decision is None and state.get("in_scope") is None):
        return "scope_review_checkpoint"

    if decision == "out_of_scope" or (
        decision is None and state.get("in_scope") is False
    ):
        return "out_of_scope"

    return "score_relevance"


async def aassess_ticket(
    state: TicketState, config: RunnableConfig | None = None
) -> dict:
    """Score urgency (0-100) and check if the ticket is in scope.

    0 urgency means low urgency, 100 means very high urgency. in_scope is true
    when the request is relevant to our company, false otherwise.
    """
    ticket = state["ticket"]
    llm = ChatOpenAI(
        model=settings.assessment_model,
        api_key=settings.openai_api_key.get_secret_value() or None,
        temperature=0,
    ).with_structured_output(TicketAssessment)
    from graph.prompts import SCOPE_SYSTEM

    result = TicketAssessment.model_validate(
        await llm.ainvoke(
            [
                SystemMessage(
                    content=SCOPE_SYSTEM
                    + "\nBusiness profile: "
                    + json.dumps(
                        {
                            "name": settings.company_name,
                            "description": settings.company_description,
                            "support_topics": settings.support_topics,
                        }
                    )
                ),
                HumanMessage(
                    content=json.dumps(
                        {"email": ticket.email, "ticket": ticket.raw_text}
                    )
                ),
            ],
            config=config,
        )
    )

    return {
        "urgency_score": result.urgency_score,
        "scope_decision": result.scope_decision,
        "scope_reason": result.scope_reason,
        "scope_reason_code": result.scope_reason_code,
        "in_scope": {"in_scope": True, "out_of_scope": False, "uncertain": None}[
            result.scope_decision
        ],
    }

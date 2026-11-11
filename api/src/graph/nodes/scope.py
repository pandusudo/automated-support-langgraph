import time

from langchain_core.runnables import RunnableConfig

from config.settings import settings
from graph.contracts.interrupts import interrupt_with_config
from graph.contracts.review import ScopeDecision


def prepare_scope_review(state):
    return {"review_started_at": time.time()}


def scope_review_checkpoint(state, config: RunnableConfig | None = None):
    value = interrupt_with_config(
        {
            "kind": "scope_review",
            "ticket_id": state["ticket"].ticket_id,
            "ticket": state["ticket"].model_dump(),
            "company_name": settings.company_name,
            "company_description": settings.company_description,
            "support_topics": settings.support_topics,
            "urgency_score": state.get("urgency_score"),
            "scope_reason": state.get("scope_reason"),
            "scope_reason_code": state.get("scope_reason_code"),
        },
        config,
    )
    decision = ScopeDecision.model_validate(value)

    return {
        "scope_review_decision": decision.decision,
        "scope_review_reason": decision.reason,
    }


def apply_scope_review(state):
    return {
        "in_scope": state["scope_review_decision"] == "in_scope",
        "scope_review_wait_seconds": max(0, time.time() - state["review_started_at"]),
    }


def route_after_scope_review(state):
    return "score_relevance" if state["in_scope"] else "out_of_scope_response"

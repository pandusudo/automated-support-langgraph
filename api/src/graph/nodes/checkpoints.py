from langchain_core.runnables import RunnableConfig

from graph.contracts.interrupts import interrupt_with_config
from graph.contracts.state import TicketState


def human_review_checkpoint(
    state: TicketState, config: RunnableConfig | None = None
) -> dict:
    from graph.contracts.review import review_adapter

    value = interrupt_with_config(
        {
            "kind": "review",
            "ticket_id": state["ticket"].ticket_id,
            "ticket": state["ticket"].model_dump(),
            "ai_response": state.get("draft_response"),
            "knowledge": state.get("knowledge", []),
            "references": state.get("document_references", []),
            "reasons": state.get("review_reasons", []),
            "urgency_score": state.get("urgency_score"),
            "relevance_score": state.get("relevance_score"),
            "evidence_status": state.get("evidence_status"),
            "triage": state.get("triage"),
            "relevance_reasoning": state.get("relevance_reasoning"),
        },
        config,
    )
    decision = review_adapter.validate_python(value)

    if decision.decision == "approve" and not state.get("draft_response"):
        raise ValueError(
            "Cannot approve a ticket without a draft; edit or regenerate instead"
        )

    return {
        "review_decision": decision.decision,
        "edited_body": getattr(decision, "edited_body", None),
        "reviewer_notes": getattr(
            decision, "reviewer_notes", state.get("reviewer_notes")
        ),
    }

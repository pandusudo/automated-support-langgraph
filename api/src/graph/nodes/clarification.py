"""Render reviewed question templates from structured assessment output."""

from graph.contracts.clarification import ClarificationField
from graph.contracts.state import TicketState

MAX_ROUNDS = 2

QUESTIONS: dict[ClarificationField, str] = {
    "feature": "Which feature are you trying to use?",
    "step": "At which step does the problem occur?",
    "error": "If you see an error message, what does it say? Leave out any private information.",
    "expected_result": "What did you expect to happen at that step?",
    "timing": "When did you first notice the problem?",
}


def available_fields(state: TicketState) -> list[ClarificationField]:
    asked = set(state.get("asked_clarification_fields") or [])
    proposed = state.get("clarification_fields") or []

    return [field for field in dict.fromkeys(proposed) if field not in asked][:2]


def should_clarify(state: TicketState) -> bool:
    triage = state.get("triage") or {}

    return (
        triage.get("action") == "clarification_candidate"
        and (
            state.get("in_scope") is True
            or (
                state.get("scope_decision") == "uncertain"
                and state.get("scope_reason_code") == "insufficient_context"
            )
        )
        and state.get("scope_reason_code") != "mixed_topics"
        and (state.get("urgency_score") or 0) < 80
        and (state.get("clarification_rounds") or 0) < MAX_ROUNDS
        and bool(available_fields(state))
    )


def prepare_clarification(state: TicketState) -> TicketState:
    fields = available_fields(state)
    greeting = "Thanks for contacting support. Could you share a little more detail?"
    body = "\n\n".join([greeting, *(QUESTIONS[field] for field in fields)])

    return {"clarification_body": body, "clarification_fields": fields}

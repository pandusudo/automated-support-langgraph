import hashlib
import re
import time
from collections.abc import Callable
from difflib import SequenceMatcher

from config.settings import settings
from graph.contracts.state import Ticket
from utils.delivery import bind_delivery, run_sender


def prepare_review(state):
    reasons = []

    if state.get("auto_reply_withdrawn"):
        reasons.append("The approved FAQ is no longer eligible for automatic delivery")

    if state.get("draft_issue"):
        reasons.append("Draft cannot be sent: " + state["draft_issue"])

    if state.get("rewrite_issue"):
        reasons.append("Query rewrite failed: " + state["rewrite_issue"])

    evidence = state.get("evidence_status")

    if evidence == "sufficient":
        reasons.append("Evidence-based draft requires human review")
    elif evidence in ("empty", "partial", "conflicting", "invalid"):
        reasons.append("Retrieved evidence requires review: " + evidence)
    elif (state.get("relevance_score") or 0) < 50 and state.get(
        "retry_count", 0
    ) >= state.get("max_retries", 2):
        reasons.append("CRAG relevance insufficient after retries")

    if (state.get("urgency_score") or 0) >= 80:
        reasons.append("Urgency requires human review")

    if state.get("regenerate_count", 0):
        reasons.append("Regenerated draft requires approval")

    return {"review_started_at": time.time(), "review_reasons": reasons}


def finish_review(state):
    return {
        "review_wait_seconds": state.get("review_wait_seconds", 0)
        + max(0, time.time() - state["review_started_at"])
    }


def route_after_human(state):
    decision = state["review_decision"]

    if decision in ("approve", "edit"):
        return "send_email"

    if (
        decision == "regenerate"
        and state.get("regenerate_count", 0) < settings.max_regenerate
    ):
        return "prepare_regeneration"

    return "manual_handoff"


def prepare_regeneration(state):
    return {
        "regenerate_count": state.get("regenerate_count", 0) + 1,
        "previous_draft": state.get("draft_response"),
        "review_decision": None,
        "edited_body": None,
    }


def validate_email_body(body):
    if not body or not body.strip():
        raise ValueError("Cannot send an empty email")

    if re.search(r"\{\{TODO:.*?\}\}", body, re.DOTALL):
        raise ValueError("Resolve {{TODO: ...}} placeholders before sending")


def send_email(state, ticket_repository, sender):
    mode = state.get("admin_mode")

    if mode:
        valid_manual = mode == "manual" and state.get("sent_by") == "admin_manual"
        valid_ai = (
            mode == "ai"
            and state.get("sent_by") == "admin_ai"
            and state.get("admin_review_action") in ("approve", "edit")
        )

        if not (valid_manual or valid_ai):
            raise ValueError("Admin email requires an explicit send decision")

        body = state.get("final_body") or ""
    else:
        body = state.get("edited_body") or state.get("draft_response") or ""

    validate_email_body(body)

    ticket = state["ticket"]
    key = ticket.ticket_id + ":" + hashlib.sha256(body.encode()).hexdigest()

    if ticket_repository.claim(key, ticket.ticket_id, body):
        bind_delivery(sender, key)(ticket.email, body)
        ticket_repository.delivered(key)

    reviewed = state.get("review_decision") in ("approve", "edit")
    outcome = "auto_sent"

    if reviewed:
        outcome = "edited" if state["review_decision"] == "edit" else "approved"

        if state.get("regenerate_count", 0):
            outcome = "regenerated_then_sent"

    if mode:
        outcome = "manual_sent"

    return {
        "final_body": body,
        "result": body,
        "sent_by": state["sent_by"]
        if mode
        else ("human_review" if reviewed else "auto"),
        "outcome": outcome,
        "status": "resolved" if mode or reviewed else "auto_resolved",
    }


def manual_handoff(state, ticket_repository):
    reason = (
        "reviewer rejected"
        if state["review_decision"] == "reject"
        else "regenerate cap reached"
    )
    ticket_repository.handoff(state["ticket"].ticket_id, reason)

    return {
        "handoff_reason": reason,
        "status": "needs manual handling",
        "outcome": None,
    }


def finalize(state, ticket_repository):
    original = state.get("original_draft")
    final = state.get("final_body")
    outcome = "out_of_scope" if state.get("in_scope") is False else state.get("outcome")
    status = "out_of_scope" if outcome == "out_of_scope" else state.get("status")
    details = {
        key: state.get(key)
        for key in (
            "draft_issue",
            "rewrite_issue",
            "scope_decision",
            "scope_reason",
            "scope_reason_code",
            "scope_review_decision",
            "scope_review_reason",
            "scope_review_wait_seconds",
            "triage",
            "sent_by",
            "handoff_reason",
            "original_draft",
            "final_body",
            "review_decision",
            "admin_mode",
            "admin_instruction",
            "admin_instruction_history",
            "ai_draft",
            "close_reason",
        )
    }

    details.update(
        outcome=outcome,
        status=status,
        regenerate_count=state.get("regenerate_count", 0),
        revision_count=state.get("revision_count", 0),
        ai_draft_similarity=SequenceMatcher(None, state["ai_draft"], final).ratio()
        if state.get("ai_draft") and final
        else None,
        review_wait_seconds=state.get("review_wait_seconds", 0),
        similarity=SequenceMatcher(None, original, final).ratio()
        if original and final
        else None,
    )
    ticket_repository.finalize(state["ticket"].ticket_id, details)

    return {"outcome": outcome, "status": status}


def route_after_rewrite(state):
    return "prepare_review" if state.get("rewrite_issue") else "score_relevance"


async def asend_email(state, ticket_repository, sender):
    mode = state.get("admin_mode")

    if mode:
        valid_manual = mode == "manual" and state.get("sent_by") == "admin_manual"
        valid_ai = (
            mode == "ai"
            and state.get("sent_by") == "admin_ai"
            and state.get("admin_review_action") in ("approve", "edit")
        )

        if not (valid_manual or valid_ai):
            raise ValueError("Admin email requires an explicit send decision")

        body = state.get("final_body") or ""
    else:
        body = state.get("edited_body") or state.get("draft_response") or ""

    ticket = state["ticket"]
    await adeliver_email(
        ticket,
        ticket_repository,
        sender,
        key=response_delivery_key(state, body),
        body=body,
        in_reply_to=state.get("inbound_message_id"),
    )

    reviewed = state.get("review_decision") in ("approve", "edit")
    outcome = "auto_sent"

    if reviewed:
        outcome = "edited" if state["review_decision"] == "edit" else "approved"

        if state.get("regenerate_count", 0):
            outcome = "regenerated_then_sent"

    if mode:
        outcome = "manual_sent"

    return {
        "final_body": body,
        "result": body,
        "sent_by": state["sent_by"]
        if mode
        else ("human_review" if reviewed else "auto"),
        "outcome": outcome,
        "status": "resolved" if mode or reviewed else "auto_resolved",
    }


def response_delivery_key(state, body: str) -> str:
    ticket_id = state["ticket"].ticket_id
    revision = state.get("conversation_revision") or 0
    prefix = f"{ticket_id}:turn:{revision}" if revision else ticket_id

    return prefix + ":" + hashlib.sha256(body.encode()).hexdigest()


async def adeliver_email(
    ticket: Ticket,
    ticket_repository,
    sender: Callable[[str, str], None],
    *,
    key: str,
    body: str,
    in_reply_to: str | None = None,
    clarification_fields: list[str] | None = None,
) -> None:
    validate_email_body(body)

    claim = (
        await ticket_repository.claim_clarification(
            key, ticket.ticket_id, body, clarification_fields
        )
        if clarification_fields
        else await ticket_repository.claim(key, ticket.ticket_id, body)
    )

    if claim:
        await run_sender(bind_delivery(sender, key, in_reply_to), ticket.email, body)
        await ticket_repository.delivered(key)


async def amanual_handoff(state, ticket_repository):
    reason = (
        "reviewer rejected"
        if state["review_decision"] == "reject"
        else "regenerate cap reached"
    )
    await ticket_repository.handoff(state["ticket"].ticket_id, reason)

    return {
        "handoff_reason": reason,
        "status": "needs manual handling",
        "outcome": None,
    }


async def afinalize(state, ticket_repository):
    original = state.get("original_draft")
    final = state.get("final_body")
    outcome = "out_of_scope" if state.get("in_scope") is False else state.get("outcome")
    status = "out_of_scope" if outcome == "out_of_scope" else state.get("status")
    details = {
        key: state.get(key)
        for key in (
            "draft_issue",
            "rewrite_issue",
            "scope_decision",
            "scope_reason",
            "scope_reason_code",
            "scope_review_decision",
            "scope_review_reason",
            "scope_review_wait_seconds",
            "triage",
            "sent_by",
            "handoff_reason",
            "original_draft",
            "final_body",
            "review_decision",
            "admin_mode",
            "admin_instruction",
            "admin_instruction_history",
            "ai_draft",
            "close_reason",
        )
    }

    details.update(
        outcome=outcome,
        status=status,
        regenerate_count=state.get("regenerate_count", 0),
        revision_count=state.get("revision_count", 0),
        ai_draft_similarity=SequenceMatcher(None, state["ai_draft"], final).ratio()
        if state.get("ai_draft") and final
        else None,
        review_wait_seconds=state.get("review_wait_seconds", 0),
        similarity=SequenceMatcher(None, original, final).ratio()
        if original and final
        else None,
    )
    await ticket_repository.finalize(state["ticket"].ticket_id, details)

    return {"outcome": outcome, "status": status}

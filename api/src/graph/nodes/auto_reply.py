"""Gate autonomous FAQ delivery using the configured answer and its source."""

import hashlib

from config.auto_reply import ApprovedFAQ, normalize_faq_text
from config.settings import settings
from graph.contracts.state import TicketState
from graph.nodes.handling import validate_email_body


def approved_answer(state: TicketState) -> str | None:
    if (
        not settings.auto_reply_enabled
        or state.get("conversation_truncated")
        or state.get("scope_decision") != "in_scope"
        or state.get("in_scope") is not True
        or (state.get("triage") or {}).get("action") != "evaluate_knowledge"
        or (state.get("triage") or {}).get("reason_code") != "routine"
        or state.get("evidence_status") != "sufficient"
        or state.get("relevance_score") != 100
    ):
        return None

    urgency = state.get("urgency_score")

    if urgency is None or not 0 <= urgency < 50:
        return None

    question = normalize_faq_text(state["ticket"].raw_text)
    faq = next(
        (
            entry
            for entry in settings.auto_reply_faqs
            if any(
                normalize_faq_text(variant) == question for variant in entry.questions
            )
        ),
        None,
    )

    if faq is None or not has_approved_evidence(state, faq):
        return None

    try:
        validate_email_body(faq.answer)
    except ValueError:
        return None

    return faq.answer


def has_approved_evidence(state: TicketState, faq: ApprovedFAQ) -> bool:
    cited_ids = set(state.get("cited_chunk_ids") or [])
    references = state.get("document_references") or []
    chunks = state.get("knowledge") or []

    return any(
        reference.get("chunk_id") in cited_ids
        and hashlib.sha256(chunk.encode()).hexdigest() == faq.source_sha256
        and " ".join(faq.answer.split()) in " ".join(chunk.split())
        for chunk, reference in zip(chunks, references)
    )

import uuid
from typing import Literal, TypedDict

from pydantic import BaseModel, Field

from graph.contracts.clarification import ClarificationField
from graph.contracts.triage import TriageDecision


class Ticket(BaseModel):
    """Structured ticket object produced by the first node."""

    ticket_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    raw_text: str
    email: str


EvidenceStatus = Literal["sufficient", "empty", "partial", "conflicting", "invalid"]


class TicketState(TypedDict, total=False):
    content: str
    email: str
    urgency_score: int | None
    in_scope: bool | None
    relevance_score: int | None
    relevance_reasoning: str | None
    cited_chunk_ids: list[int]
    evidence_status: EvidenceStatus
    knowledge: list[str]
    ticket: Ticket
    current_query: str | None
    previous_queries: list[str]
    retry_count: int
    max_retries: int
    result: str | None
    draft_response: str | None
    approved_faq_body: str | None
    auto_reply_withdrawn: bool
    status: str | None
    ticket_id: str
    review_decision: Literal["approve", "edit", "regenerate", "reject"] | None
    edited_body: str | None
    reviewer_notes: str | None
    regenerate_count: int
    final_body: str | None
    sent_by: Literal["auto", "human_review", "admin_manual", "admin_ai"] | None
    outcome: (
        Literal[
            "auto_sent",
            "approved",
            "edited",
            "regenerated_then_sent",
            "manual_sent",
            "closed_no_reply",
            "out_of_scope",
            "escalated",
        ]
        | None
    )
    handoff_reason: str | None
    review_started_at: float
    review_wait_seconds: float
    original_draft: str | None
    previous_draft: str | None
    document_references: list[dict]
    review_reasons: list[str]

    admin_mode: Literal["manual", "ai", "close"] | None
    admin_instruction: str | None
    admin_instruction_history: list[str]
    ai_draft: str | None
    revision_count: int
    admin_review_action: Literal["approve", "edit", "revise"] | None
    admin_revision_instruction: str | None
    close_reason: str | None

    scope_decision: Literal["in_scope", "out_of_scope", "uncertain"]
    scope_reason: str
    scope_reason_code: str
    scope_review_decision: Literal["in_scope", "out_of_scope"]
    scope_review_reason: str
    scope_review_wait_seconds: float
    triage: TriageDecision
    investigation_acknowledgment_body: str | None
    conversation_revision: int
    conversation_truncated: bool
    inbound_message_id: str | None
    clarification_fields: list[ClarificationField]
    asked_clarification_fields: list[ClarificationField]
    clarification_rounds: int
    clarification_body: str | None

    draft_issue: Literal["empty", "non_text", "unresolved_todo"] | None
    rewrite_issue: Literal["empty", "non_text", "duplicate"] | None

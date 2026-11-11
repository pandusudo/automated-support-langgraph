"""Ticket HTTP request and response contracts."""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from graph.contracts.review import (
    AdminReviewDecision,
    ComposeDecision,
    Decision,
    ReviewDecision,
    ScopeDecision,
)


class TicketCreate(BaseModel):
    content: str
    email: EmailStr


class PendingResponse(BaseModel):
    interrupt_id: str
    kind: Literal["scope_review", "review", "admin_compose", "admin_review"]
    payload: dict[str, Any]
    thread_id: str
    status: Literal["pending_review"]


class TicketResponse(BaseModel):
    # Graph output varies by lifecycle stage. Preserve its existing public fields.
    model_config = ConfigDict(extra="allow")
    thread_id: str
    status: str | None = None
    outcome: str | None = None
    result: str | None = None
    final_body: str | None = None
    sent_by: str | None = None
    interrupt_id: str | None = None
    kind: Literal["scope_review", "review", "admin_compose", "admin_review"] | None = (
        None
    )
    payload: dict[str, Any] | None = None


class ReviewResume(Decision):
    interrupt_id: str = Field(min_length=1)
    kind: Literal["review"]
    review: ReviewDecision


class ComposeResume(Decision):
    interrupt_id: str = Field(min_length=1)
    kind: Literal["admin_compose"]
    compose: ComposeDecision


class AdminReviewResume(Decision):
    interrupt_id: str = Field(min_length=1)
    kind: Literal["admin_review"]
    review: AdminReviewDecision


class ScopeResume(Decision):
    interrupt_id: str = Field(min_length=1)
    kind: Literal["scope_review"]
    review: ScopeDecision


ResumeRequest = Annotated[
    ReviewResume | ComposeResume | AdminReviewResume | ScopeResume,
    Field(discriminator="kind"),
]

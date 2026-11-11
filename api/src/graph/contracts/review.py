from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Approve(Decision):
    decision: Literal["approve"]


class Edit(Decision):
    decision: Literal["edit"]
    edited_body: str = Field(min_length=1)


class Regenerate(Decision):
    decision: Literal["regenerate"]
    reviewer_notes: str = Field(min_length=1)


class Reject(Decision):
    decision: Literal["reject"]


ReviewDecision = Annotated[
    Approve | Edit | Regenerate | Reject, Field(discriminator="decision")
]
review_adapter: TypeAdapter[ReviewDecision] = TypeAdapter(ReviewDecision)


class ManualCompose(Decision):
    mode: Literal["manual"]
    body: str = Field(min_length=1)


class AICompose(Decision):
    mode: Literal["ai"]
    instruction: str = Field(min_length=1)


class CloseCompose(Decision):
    mode: Literal["close"]
    reason: str = Field(min_length=1)


ComposeDecision = Annotated[
    ManualCompose | AICompose | CloseCompose, Field(discriminator="mode")
]
compose_adapter: TypeAdapter[ComposeDecision] = TypeAdapter(ComposeDecision)


class AdminApprove(Decision):
    action: Literal["approve"]


class AdminEdit(Decision):
    action: Literal["edit"]
    body: str = Field(min_length=1)


class AdminRevise(Decision):
    action: Literal["revise"]
    instruction: str = Field(min_length=1)


AdminReviewDecision = Annotated[
    AdminApprove | AdminEdit | AdminRevise, Field(discriminator="action")
]
admin_review_adapter: TypeAdapter[AdminReviewDecision] = TypeAdapter(
    AdminReviewDecision
)


class ScopeDecision(Decision):
    decision: Literal["in_scope", "out_of_scope"]
    reason: str = Field(min_length=1)

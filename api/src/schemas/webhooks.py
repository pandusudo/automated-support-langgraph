"""Generic inbound-email integration contract."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StrictBool, field_validator

MessageID = Annotated[
    str,
    Field(max_length=320, pattern=r"^<[^<>\s@\x00-\x1f\x7f]+@[^<>\s@\x00-\x1f\x7f]+>$"),
]


class EmailWebhook(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: str = Field(
        min_length=1, max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"
    )
    sender: EmailStr
    subject: str = Field(max_length=1000)
    body: str = Field(min_length=1)
    message_id: MessageID | None = None
    in_reply_to: MessageID | None = None
    sender_verified: StrictBool = False

    @field_validator("body")
    @classmethod
    def nonblank_body(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Email body must not be blank")

        return value


class EmailEventStatus(BaseModel):
    event_id: str
    ticket_id: str
    status: Literal[
        "queued",
        "processing",
        "pending_review",
        "completed",
        "failed",
        "needs_reconciliation",
    ]
    status_url: str

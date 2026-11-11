"""Generic inbound-email integration contract."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


class EmailWebhook(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: str = Field(
        min_length=1, max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"
    )
    sender: EmailStr
    subject: str = Field(max_length=1000)
    body: str = Field(min_length=1)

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

"""Database tables for delivery tracking and persisted ticket outcomes."""

from datetime import datetime

from sqlalchemy import JSON, Column, DateTime, UniqueConstraint
from sqlmodel import Field, SQLModel


class Delivery(SQLModel, table=True):
    __table_args__ = (UniqueConstraint("message_id", name="uq_delivery_message_id"),)

    key: str = Field(primary_key=True)
    ticket_id: str = Field(index=True)
    status: str
    body: str
    message_id: str | None = None
    clarification_fields: list[str] | None = Field(
        default=None, sa_column=Column(JSON(none_as_null=True))
    )
    conversation_revision: int | None = None
    sent_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True))
    )


class TicketOutcome(SQLModel, table=True):
    ticket_id: str = Field(primary_key=True)
    details: dict = Field(sa_column=Column(JSON, nullable=False))

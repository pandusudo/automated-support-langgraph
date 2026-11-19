"""Database tables for delivery tracking and persisted ticket outcomes."""

from sqlalchemy import JSON, Column, UniqueConstraint
from sqlmodel import Field, SQLModel


class Delivery(SQLModel, table=True):
    __table_args__ = (UniqueConstraint("message_id", name="uq_delivery_message_id"),)

    key: str = Field(primary_key=True)
    ticket_id: str = Field(index=True)
    status: str
    body: str
    message_id: str | None = None


class TicketOutcome(SQLModel, table=True):
    ticket_id: str = Field(primary_key=True)
    details: dict = Field(sa_column=Column(JSON, nullable=False))

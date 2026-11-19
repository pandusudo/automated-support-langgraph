"""Durable inbound email and publish intent; no broker-owned state here."""

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import Column, DateTime, Index, UniqueConstraint
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class EmailEvent(SQLModel, table=True):
    __tablename__ = "email_event"
    __table_args__ = (
        UniqueConstraint("source", "event_id", name="uq_email_event_source_event"),
        UniqueConstraint(
            "ticket_id", "revision", name="uq_email_event_ticket_revision"
        ),
        Index("ix_email_event_recovery", "status", "heartbeat_at", "updated_at"),
    )
    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    source: str = "generic"
    event_id: str
    ticket_id: str
    revision: int = 0
    message_id: str | None = None
    in_reply_to: str | None = None
    sender_verified: bool = False
    payload_hash: str
    sender: str
    subject: str
    body: str
    status: str = "queued"
    attempts: int = 0
    run_token: str | None = None
    heartbeat_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True))
    )
    next_attempt_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True))
    )
    last_error_type: str | None = None
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    created_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )


class EmailOutbox(SQLModel, table=True):
    __tablename__ = "email_outbox"
    __table_args__ = (
        Index("ix_email_outbox_pending", "published_at", "available_at", "lease_until"),
    )
    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    event_id: str = Field(foreign_key="email_event.id", unique=True)
    task_id: str = Field(default_factory=lambda: str(uuid4()), unique=True)
    attempts: int = 0
    available_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    lease_token: str | None = None
    lease_until: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True))
    )
    published_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True))
    )


class EmailRecoveryAction(SQLModel, table=True):
    __tablename__ = "email_recovery_action"
    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    event_id: str = Field(foreign_key="email_event.id", index=True)
    action: str
    delivery_key: str | None = None
    note: str
    created_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )

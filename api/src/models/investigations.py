"""Durable queue for tickets requiring investigation."""

from datetime import datetime, timezone

from sqlalchemy import JSON, CheckConstraint, Column, DateTime, Index
from sqlmodel import Field, SQLModel


class InvestigationCase(SQLModel, table=True):
    __tablename__ = "investigation_case"
    __table_args__ = (
        CheckConstraint(
            "destination IN ('support', 'engineering', 'security')",
            name="ck_investigation_destination",
        ),
        CheckConstraint(
            "status IN ('open', 'assigned', 'closed')",
            name="ck_investigation_status",
        ),
        Index("ix_investigation_queue", "status", "destination", "created_at"),
    )

    ticket_id: str = Field(primary_key=True, foreign_key="ticket.ticket_id")
    destination: str
    reason_code: str
    summary: dict = Field(sa_column=Column(JSON, nullable=False))
    status: str = "open"
    opened_revision: int = 0
    assigned_to: str | None = None
    close_reason: str | None = None
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    assigned_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True))
    )
    closed_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True))
    )

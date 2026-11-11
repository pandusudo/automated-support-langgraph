"""Database tables for delivery tracking and persisted ticket outcomes."""

from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel


class Delivery(SQLModel, table=True):
    key: str = Field(primary_key=True)
    ticket_id: str = Field(index=True)
    status: str
    body: str


class TicketOutcome(SQLModel, table=True):
    ticket_id: str = Field(primary_key=True)
    details: dict = Field(sa_column=Column(JSON, nullable=False))

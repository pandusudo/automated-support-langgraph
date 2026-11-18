"""Database table models, imported here to register SQLModel metadata."""

from models.documents import Document, DocumentEmbedding
from models.email_events import EmailEvent, EmailOutbox, EmailRecoveryAction
from models.investigations import InvestigationCase
from models.outcomes import Delivery, TicketOutcome
from models.tickets import Ticket

__all__ = [
    "Document",
    "DocumentEmbedding",
    "Ticket",
    "Delivery",
    "TicketOutcome",
    "EmailEvent",
    "EmailOutbox",
    "EmailRecoveryAction",
    "InvestigationCase",
]

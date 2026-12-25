"""Ticket persistence, delivery claims, outcomes, and database locks."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from config.db import engine
from graph.contracts.state import Ticket as WorkflowTicket
from models.email_events import EmailEvent
from models.investigations import InvestigationCase
from models.outcomes import Delivery, TicketOutcome
from models.tickets import Ticket
from repositories.investigations import InvestigationRepository
from services.errors import ApplicationError, ErrorKind
from utils.delivery import delivery_message_id


class TicketRepository:
    """Reuse a caller's session, or open a short session for standalone operations."""

    execution_token: str | None = None
    execution_event_id: str | None = None
    execution_revision: int = 0

    def __init__(self, session: Session | None = None):
        self.session = session

    @contextmanager
    def _session(self) -> Iterator[Session]:
        if self.session is not None:
            yield self.session
        else:
            with Session(engine) as session:
                yield session

    def create(self, ticket: WorkflowTicket) -> None:
        with self._session() as session:
            existing = session.exec(
                select(Ticket).where(Ticket.ticket_id == ticket.ticket_id)
            ).first()

            if existing is None:
                session.add(
                    Ticket(
                        ticket_id=ticket.ticket_id,
                        title=ticket.raw_text[:120],
                        content=ticket.raw_text,
                        email=ticket.email,
                        status="processing",
                    )
                )
                session.commit()

    def open_investigation(
        self, ticket_id: str, investigation: InvestigationCase
    ) -> None:
        if investigation.ticket_id != ticket_id:
            raise ValueError("Investigation ticket ID mismatch")

        with self._session() as session:
            InvestigationRepository(session).open(investigation)

    def start_turn(self, ticket_id: str) -> None:
        with self._session() as session:
            session.exec(
                update(Ticket)
                .where(Ticket.ticket_id == ticket_id)
                .values(status="processing")
            )
            session.commit()

    def handoff(self, ticket_id: str, reason: str) -> None:
        with self._session() as session:
            ticket = session.exec(
                select(Ticket).where(Ticket.ticket_id == ticket_id)
            ).one()
            ticket.status = "needs manual handling"
            ticket.handoff_reason = reason
            session.add(ticket)
            session.commit()

    def claim(
        self,
        key: str,
        ticket_id: str,
        body: str,
        clarification_fields: list[str] | None = None,
    ) -> bool:
        with self._session() as session:
            if self.execution_token is not None:
                newer_reply = session.exec(
                    select(EmailEvent.id)
                    .where(
                        EmailEvent.ticket_id == ticket_id,
                        EmailEvent.revision > self.execution_revision,
                    )
                    .limit(1)
                ).first()

                if newer_reply is not None:
                    existing = session.get(Delivery, key)

                    if existing is not None and existing.status == "sent":
                        return False

                    raise ApplicationError(
                        ErrorKind.CONFLICT,
                        "A newer customer reply supersedes this response",
                    )

            session.add(
                Delivery(
                    key=key,
                    ticket_id=ticket_id,
                    body=body,
                    status="claimed",
                    message_id=delivery_message_id(key),
                    clarification_fields=clarification_fields,
                    conversation_revision=self.execution_revision
                    if clarification_fields
                    else None,
                )
            )

            try:
                session.commit()

                return True
            except IntegrityError:
                session.rollback()
                record = session.get(Delivery, key)

                if record is not None and record.status == "not_sent":
                    if self.execution_token is not None:
                        self.verify_execution(session, ticket_id)

                    result = session.exec(
                        update(Delivery)
                        .where(Delivery.key == key, Delivery.status == "not_sent")
                        .values(status="claimed", message_id=delivery_message_id(key))
                        .returning(Delivery.key)
                    )
                    session.commit()

                    if result.scalar_one_or_none() is not None:
                        return True

                    raise RuntimeError(
                        "Delivery claim changed; reconcile before retrying"
                    )

                if record is None or record.status != "sent":
                    raise RuntimeError(
                        "Delivery requires reconciliation; refusing automatic resend"
                    ) from None

                return False

    def verify_execution(self, session: Session, ticket_id: str) -> None:
        statement = select(EmailEvent.revision).where(
            EmailEvent.ticket_id == ticket_id,
            EmailEvent.run_token == self.execution_token,
        )

        if self.execution_event_id is not None:
            statement = statement.where(EmailEvent.id == self.execution_event_id)

        revision = session.exec(statement.with_for_update()).one_or_none()

        if revision is None:
            raise RuntimeError("Refusing stale worker database write")

        self.execution_revision = revision

    def delivered(self, key: str) -> None:
        with self._session() as session:
            record = session.get(Delivery, key)

            if record is None:
                raise RuntimeError("Missing delivery claim")

            record.status = "sent"
            record.sent_at = datetime.now(timezone.utc)
            session.add(record)
            session.commit()

    def delivery_status(self, key: str) -> str | None:
        with self._session() as session:
            record = session.get(Delivery, key)

            return record.status if record is not None else None

    def finalize(self, ticket_id: str, details: dict[str, Any]) -> None:
        with self._session() as session:
            session.merge(TicketOutcome(ticket_id=ticket_id, details=details))
            ticket = session.exec(
                select(Ticket).where(Ticket.ticket_id == ticket_id)
            ).one()
            ticket.status = details["status"]
            session.add(ticket)
            session.commit()

    @contextmanager
    def lock(self, ticket_id: str) -> Iterator[None]:
        # Keep the lock on a separate transaction: writes may commit the supplied
        # session during resume, but the lock must cover the entire operation.
        with engine.begin() as connection:
            connection.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:id, 0))"),
                {"id": ticket_id},
            )
            yield

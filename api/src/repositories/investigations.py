"""Idempotent case creation and atomic operator transitions."""

from collections.abc import Sequence
from datetime import datetime, timezone

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import Session, col, select

from models.email_events import EmailEvent
from models.investigations import InvestigationCase
from services.errors import ApplicationError, ErrorKind


class InvestigationRepository:
    def __init__(self, session: Session):
        self.session = session

    def open(self, investigation: InvestigationCase) -> None:
        # Only a newly assessed turn can reopen a closed investigation.
        statement = insert(InvestigationCase).values(**investigation.model_dump())
        self.session.exec(
            statement.on_conflict_do_update(
                index_elements=["ticket_id"],
                set_={
                    "destination": statement.excluded.destination,
                    "reason_code": statement.excluded.reason_code,
                    "summary": statement.excluded.summary,
                    "opened_revision": statement.excluded.opened_revision,
                    "status": "open",
                    "assigned_to": None,
                    "assigned_at": None,
                    "close_reason": None,
                    "closed_at": None,
                },
                where=(
                    (InvestigationCase.status == "closed")
                    & (
                        InvestigationCase.opened_revision
                        < investigation.opened_revision
                    )
                ),
            )
        )
        self.session.commit()

    def list_cases(
        self, status: str, destination: str | None, limit: int, offset: int
    ) -> Sequence[InvestigationCase]:
        statement = select(InvestigationCase)

        if status == "active":
            statement = statement.where(
                col(InvestigationCase.status).in_(("open", "assigned"))
            )
        else:
            statement = statement.where(InvestigationCase.status == status)

        if destination is not None:
            statement = statement.where(InvestigationCase.destination == destination)

        return self.session.exec(
            statement.order_by(
                InvestigationCase.created_at, InvestigationCase.ticket_id
            )
            .offset(offset)
            .limit(limit)
        ).all()

    def get(self, ticket_id: str) -> InvestigationCase:
        investigation = self.session.get(InvestigationCase, ticket_id)

        if investigation is None:
            raise ApplicationError(ErrorKind.NOT_FOUND, "Investigation case not found")

        return investigation

    def customer_replies(self, ticket_id: str) -> list[dict]:
        rows = self.session.exec(
            select(EmailEvent.revision, EmailEvent.subject, EmailEvent.body)
            .where(EmailEvent.ticket_id == ticket_id, EmailEvent.revision > 0)
            .order_by(EmailEvent.revision)
        )

        return [
            {"revision": revision, "subject": subject, "body": body}
            for revision, subject, body in rows
        ]

    def claim(
        self, ticket_id: str, operator: str, engineering: bool
    ) -> InvestigationCase:
        statement = (
            update(InvestigationCase)
            .where(
                InvestigationCase.ticket_id == ticket_id,
                InvestigationCase.status == "open",
            )
            .values(
                status="assigned",
                assigned_to=operator,
                assigned_at=datetime.now(timezone.utc),
            )
        )

        if engineering:
            statement = statement.where(
                InvestigationCase.destination == "support"
            ).values(destination="engineering")

        claimed = self.session.exec(
            statement.returning(InvestigationCase)
        ).scalar_one_or_none()

        if claimed is None:
            current = self.get(ticket_id)

            if engineering and current.status == "open":
                raise ApplicationError(
                    ErrorKind.CONFLICT, "Only support cases can be moved to engineering"
                )

            raise ApplicationError(
                ErrorKind.CONFLICT, "Investigation case is no longer open"
            )

        self.session.commit()

        self.session.refresh(claimed)

        return claimed

    def close(self, ticket_id: str, operator: str, reason: str) -> InvestigationCase:
        statement = (
            update(InvestigationCase)
            .where(
                InvestigationCase.ticket_id == ticket_id,
                InvestigationCase.status == "assigned",
                InvestigationCase.assigned_to == operator,
            )
            .values(
                status="closed",
                close_reason=reason,
                closed_at=datetime.now(timezone.utc),
            )
            .returning(InvestigationCase)
        )
        closed = self.session.exec(statement).scalar_one_or_none()

        if closed is None:
            self.get(ticket_id)

            raise ApplicationError(
                ErrorKind.CONFLICT,
                "Only the assigned operator can close an active case",
            )

        self.session.commit()

        self.session.refresh(closed)

        return closed

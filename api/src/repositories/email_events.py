"""Event and outbox are committed together; Redis is never called here."""

import hashlib
import json
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from models.email_events import EmailEvent, EmailOutbox
from models.investigations import InvestigationCase
from models.outcomes import Delivery, TicketOutcome
from models.tickets import Ticket
from repositories.email_recovery import RecoveryRepository
from schemas.webhooks import EmailWebhook
from services.errors import ApplicationError, ErrorKind


class EmailEventRepository(RecoveryRepository):
    def __init__(self, engine: AsyncEngine):
        self.engine = engine

    async def operational_stats(self) -> dict:
        """Durable workload counts, not Redis queue depth or historical metrics."""
        statuses = dict.fromkeys(
            (
                "queued",
                "processing",
                "pending_review",
                "completed",
                "failed",
                "needs_reconciliation",
            ),
            0,
        )

        async with self.engine.connect() as conn:
            rows = await conn.execute(
                select(EmailEvent.status, func.count()).group_by(EmailEvent.status)
            )
            statuses.update({status: count for status, count in rows})
            oldest_age = (
                await conn.execute(
                    select(
                        func.extract(
                            "epoch", func.now() - func.min(EmailEvent.created_at)
                        )
                    ).where(EmailEvent.status == "queued")
                )
            ).scalar_one()
            unpublished = EmailOutbox.published_at.is_(None)
            ready = (
                unpublished
                & (EmailOutbox.available_at <= func.now())
                & (
                    EmailOutbox.lease_until.is_(None)
                    | (EmailOutbox.lease_until < func.now())
                )
            )
            outbox = (
                (
                    await conn.execute(
                        select(
                            func.count().filter(unpublished).label("unpublished"),
                            func.count().filter(ready).label("ready"),
                        ).select_from(EmailOutbox)
                    )
                )
                .mappings()
                .one()
            )
            stale = (
                await conn.execute(
                    select(func.count())
                    .select_from(EmailEvent)
                    .join(EmailOutbox, EmailEvent.id == EmailOutbox.event_id)
                    .where(self.stale_condition())
                )
            ).scalar_one()

        return {
            "events": statuses,
            "oldest_queued_age_seconds": max(0, round(float(oldest_age)))
            if oldest_age is not None
            else None,
            "outbox": dict(outbox),
            "stale_candidates": stale,
        }

    async def accept(self, payload: EmailWebhook) -> dict:
        canonical = json.dumps(
            payload.model_dump(mode="json", exclude_defaults=True),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        digest = hashlib.sha256(canonical.encode()).hexdigest()

        async with self.engine.begin() as conn:
            existing = await self.find_event(conn, payload.event_id)

            if existing is not None:
                return self.check_duplicate(existing, digest)

            ticket_id = await self.link_reply(conn, payload)
            event = EmailEvent(
                event_id=payload.event_id,
                ticket_id=ticket_id or str(uuid4()),
                revision=await self.revision(conn, ticket_id) + 1 if ticket_id else 0,
                payload_hash=digest,
                sender=str(payload.sender),
                subject=payload.subject,
                body=payload.body,
                message_id=payload.message_id,
                in_reply_to=payload.in_reply_to,
                sender_verified=payload.sender_verified,
            )
            inserted = (
                await conn.execute(
                    insert(EmailEvent)
                    .values(**event.model_dump())
                    .on_conflict_do_nothing(constraint="uq_email_event_source_event")
                    .returning(EmailEvent.id)
                )
            ).scalar_one_or_none()

            if inserted is not None:
                outbox = EmailOutbox(event_id=event.id)
                await conn.execute(
                    insert(EmailOutbox)
                    .values(**outbox.model_dump(exclude={"available_at"}))
                    .values(available_at=func.now())
                )

            return self.check_duplicate(
                await self.find_event(conn, payload.event_id), digest
            )

    @staticmethod
    async def find_event(conn: AsyncConnection, event_id: str):
        return (
            (
                await conn.execute(
                    select(EmailEvent.__table__).where(
                        EmailEvent.source == "generic", EmailEvent.event_id == event_id
                    )
                )
            )
            .mappings()
            .one_or_none()
        )

    @staticmethod
    def check_duplicate(row, digest: str) -> dict:
        if row is None:
            raise RuntimeError("Accepted email event was not found")

        if row["payload_hash"] != digest:
            raise ApplicationError(
                ErrorKind.CONFLICT, "Event ID already exists with a different payload"
            )

        return dict(row)

    @staticmethod
    async def link_reply(conn: AsyncConnection, payload: EmailWebhook) -> str | None:
        if not payload.in_reply_to or not payload.sender_verified:
            return None

        ticket_id = (
            await conn.execute(
                select(Delivery.ticket_id)
                .join(EmailEvent, EmailEvent.ticket_id == Delivery.ticket_id)
                .where(
                    Delivery.message_id == payload.in_reply_to,
                    EmailEvent.revision == 0,
                    EmailEvent.sender == str(payload.sender),
                )
            )
        ).scalar_one_or_none()

        if ticket_id is None:
            return None

        locked = (
            await conn.execute(
                select(
                    func.pg_try_advisory_xact_lock(func.hashtextextended(ticket_id, 0))
                )
            )
        ).scalar_one()

        if not locked:
            raise ApplicationError(
                ErrorKind.UNAVAILABLE, "Ticket is busy; retry the email event"
            )

        status = (
            await conn.execute(
                select(Delivery.status).where(
                    Delivery.message_id == payload.in_reply_to
                )
            )
        ).scalar_one_or_none()

        if status == "claimed":
            raise ApplicationError(
                ErrorKind.UNAVAILABLE,
                "Parent delivery is unconfirmed; retry the email event",
            )

        return ticket_id if status == "sent" else None

    @staticmethod
    async def revision(conn: AsyncConnection, ticket_id: str) -> int:
        return (
            await conn.execute(
                select(func.coalesce(func.max(EmailEvent.revision), 0)).where(
                    EmailEvent.ticket_id == ticket_id
                )
            )
        ).scalar_one()

    async def current_revision(self, ticket_id: str) -> int:
        async with self.engine.connect() as conn:
            return await self.revision(conn, ticket_id)

    async def supersede_older_events(self, ticket_id: str, revision: int) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(
                update(EmailEvent)
                .where(
                    EmailEvent.ticket_id == ticket_id,
                    EmailEvent.revision < revision,
                    EmailEvent.status.in_(("queued", "processing", "pending_review")),
                )
                .values(
                    status="completed",
                    run_token=None,
                    heartbeat_at=None,
                    next_attempt_at=None,
                    updated_at=func.now(),
                )
            )

    async def active_investigation(self, ticket_id: str) -> bool:
        async with self.engine.connect() as conn:
            return (
                await conn.execute(
                    select(InvestigationCase.ticket_id).where(
                        InvestigationCase.ticket_id == ticket_id,
                        InvestigationCase.status.in_(("open", "assigned")),
                    )
                )
            ).first() is not None

    async def conversation(
        self, ticket_id: str, revision: int
    ) -> tuple[list[str], list[list[str]]]:
        async with self.engine.connect() as conn:
            messages = (
                await conn.execute(
                    select(EmailEvent.subject, EmailEvent.body)
                    .where(
                        EmailEvent.ticket_id == ticket_id,
                        EmailEvent.revision <= revision,
                    )
                    .order_by(
                        (EmailEvent.revision == 0).desc(), EmailEvent.revision.desc()
                    )
                    .limit(6)
                )
            ).all()
            rounds = (
                (
                    await conn.execute(
                        select(Delivery.clarification_fields)
                        .where(
                            Delivery.ticket_id == ticket_id,
                            Delivery.status == "sent",
                            Delivery.clarification_fields.is_not(None),
                        )
                        .order_by(Delivery.conversation_revision)
                    )
                )
                .scalars()
                .all()
            )

        chronological = [*messages[:1], *reversed(messages[1:])]

        return [
            f"{subject}\n\n{body}".strip() for subject, body in chronological
        ], list(rounds)

    @staticmethod
    def expired_clarification_query():
        newer_reply = (
            select(EmailEvent.id)
            .where(
                EmailEvent.ticket_id == Delivery.ticket_id,
                EmailEvent.revision > Delivery.conversation_revision,
            )
            .exists()
        )
        return (
            select(Delivery.ticket_id)
            .join(Ticket, Ticket.ticket_id == Delivery.ticket_id)
            .where(
                Ticket.status == "waiting_customer",
                Delivery.clarification_fields.is_not(None),
                Delivery.status == "sent",
                Delivery.sent_at <= func.now() - timedelta(days=7),
                ~newer_reply,
            )
        )

    async def expired_clarifications(self) -> list[str]:
        async with self.engine.connect() as conn:
            return list(
                (
                    await conn.execute(
                        self.expired_clarification_query()
                        .order_by(Delivery.sent_at)
                        .limit(100)
                    )
                ).scalars()
            )

    async def expire_clarification(self, ticket_id: str) -> bool:
        async with self.engine.begin() as conn:
            due = (
                await conn.execute(
                    self.expired_clarification_query()
                    .where(Delivery.ticket_id == ticket_id)
                    .limit(1)
                )
            ).scalar_one_or_none()

            if due is None:
                return False

            details = (
                await conn.execute(
                    select(TicketOutcome.details).where(
                        TicketOutcome.ticket_id == ticket_id
                    )
                )
            ).scalar_one()
            await conn.execute(
                update(Ticket)
                .where(Ticket.ticket_id == ticket_id)
                .values(status="closed")
            )
            await conn.execute(
                update(TicketOutcome)
                .where(TicketOutcome.ticket_id == ticket_id)
                .values(
                    details={
                        **details,
                        "status": "closed",
                        "outcome": "closed_no_reply",
                        "close_reason": "no_customer_reply",
                    }
                )
            )

        return True

    async def replies(self, ticket_id: str) -> list[dict]:
        async with self.engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(
                        EmailEvent.revision,
                        EmailEvent.event_id,
                        EmailEvent.sender,
                        EmailEvent.subject,
                        EmailEvent.body,
                        EmailEvent.created_at,
                    )
                    .where(EmailEvent.ticket_id == ticket_id, EmailEvent.revision > 0)
                    .order_by(EmailEvent.revision)
                )
            ).mappings()

            return [dict(row) for row in rows]

    async def get(self, event_id: str) -> dict:
        async with self.engine.connect() as conn:
            row = await self.find_event(conn, event_id)

            if row is None:
                raise ApplicationError(ErrorKind.NOT_FOUND, "Email event not found")

            return dict(row)

    async def get_internal(self, event_id: str) -> dict:
        async with self.engine.connect() as conn:
            row = (
                (
                    await conn.execute(
                        select(EmailEvent.__table__).where(EmailEvent.id == event_id)
                    )
                )
                .mappings()
                .one_or_none()
            )

            if row is None:
                raise ApplicationError(ErrorKind.NOT_FOUND, "Email event not found")

            return dict(row)

    async def set_status(self, event_id: str, status: str) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(
                update(EmailEvent)
                .where(EmailEvent.id == event_id)
                .values(
                    status=status,
                    run_token=None,
                    heartbeat_at=None,
                    next_attempt_at=None,
                    updated_at=func.now(),
                )
            )

    async def uncertain_delivery(self, ticket_id: str) -> bool:
        async with self.engine.connect() as conn:
            return (
                await conn.execute(
                    select(Delivery.key)
                    .where(
                        Delivery.ticket_id == ticket_id,
                        Delivery.status.not_in(("sent", "not_sent")),
                    )
                    .limit(1)
                )
            ).first() is not None

    async def sync_ticket(self, ticket_id: str, snapshot) -> None:
        from services.email_processing import checkpoint_status

        async with self.engine.begin() as conn:
            await conn.execute(
                update(EmailEvent)
                .where(
                    EmailEvent.ticket_id == ticket_id,
                    EmailEvent.revision
                    == (snapshot.values.get("conversation_revision") or 0),
                )
                .values(
                    status=checkpoint_status(snapshot),
                    run_token=None,
                    heartbeat_at=None,
                    next_attempt_at=None,
                    updated_at=func.now(),
                )
            )

    async def mark_ticket_failure(self, ticket_id: str, revision: int = 0) -> None:
        status = (
            "needs_reconciliation"
            if await self.uncertain_delivery(ticket_id)
            else "failed"
        )

        async with self.engine.begin() as conn:
            await conn.execute(
                update(EmailEvent)
                .where(
                    EmailEvent.ticket_id == ticket_id, EmailEvent.revision == revision
                )
                .values(
                    status=status,
                    run_token=None,
                    heartbeat_at=None,
                    next_attempt_at=None,
                    updated_at=func.now(),
                )
            )

    async def delivery_statuses(self, ticket_id: str) -> list[dict]:
        async with self.engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(Delivery.key, Delivery.status).where(
                        Delivery.ticket_id == ticket_id
                    )
                )
            ).mappings()

            return [dict(row) for row in rows]

"""Event and outbox are committed together; Redis is never called here."""

import hashlib
import json
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from models.email_events import EmailEvent, EmailOutbox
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
            payload.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        digest = hashlib.sha256(canonical.encode()).hexdigest()
        event = EmailEvent(
            event_id=payload.event_id,
            ticket_id=str(uuid4()),
            payload_hash=digest,
            sender=str(payload.sender),
            subject=payload.subject,
            body=payload.body,
        )

        async with self.engine.begin() as conn:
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
                await conn.execute(insert(EmailOutbox).values(**outbox.model_dump()))

            row = (
                (
                    await conn.execute(
                        select(EmailEvent.__table__).where(
                            EmailEvent.source == "generic",
                            EmailEvent.event_id == payload.event_id,
                        )
                    )
                )
                .mappings()
                .one()
            )

            if row["payload_hash"] != digest:
                raise ApplicationError(
                    ErrorKind.CONFLICT,
                    "Event ID already exists with a different payload",
                )

            return dict(row)

    async def get(self, event_id: str) -> dict:
        async with self.engine.connect() as conn:
            row = (
                (
                    await conn.execute(
                        select(EmailEvent.__table__).where(
                            EmailEvent.source == "generic",
                            EmailEvent.event_id == event_id,
                        )
                    )
                )
                .mappings()
                .one_or_none()
            )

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
        from sqlalchemy import update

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
        from models.outcomes import Delivery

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
        from sqlalchemy import update

        from services.email_processing import checkpoint_status

        async with self.engine.begin() as conn:
            await conn.execute(
                update(EmailEvent)
                .where(EmailEvent.ticket_id == ticket_id)
                .values(
                    status=checkpoint_status(snapshot),
                    run_token=None,
                    heartbeat_at=None,
                    next_attempt_at=None,
                    updated_at=func.now(),
                )
            )

    async def mark_ticket_failure(self, ticket_id: str) -> None:
        from sqlalchemy import update

        status = (
            "needs_reconciliation"
            if await self.uncertain_delivery(ticket_id)
            else "failed"
        )

        async with self.engine.begin() as conn:
            await conn.execute(
                update(EmailEvent)
                .where(EmailEvent.ticket_id == ticket_id)
                .values(
                    status=status,
                    run_token=None,
                    heartbeat_at=None,
                    next_attempt_at=None,
                    updated_at=func.now(),
                )
            )

    async def delivery_statuses(self, ticket_id: str) -> list[dict]:
        from models.outcomes import Delivery

        async with self.engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(Delivery.key, Delivery.status).where(
                        Delivery.ticket_id == ticket_id
                    )
                )
            ).mappings()

            return [dict(row) for row in rows]

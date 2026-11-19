"""Recovery writes are transactional and executed under the shared ticket lock."""

from datetime import timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import and_, func, or_, select, update

from jobs.retry_policy import LOST_MESSAGE_SECONDS, MAX_ATTEMPTS, STALE_SECONDS
from models.email_events import EmailEvent, EmailOutbox, EmailRecoveryAction
from models.outcomes import Delivery
from services.errors import ApplicationError, ErrorKind


class RecoveryRepository:
    def __init__(self, engine):
        self.engine = engine

    async def due(self, event_id: str) -> bool:
        async with self.engine.connect() as conn:
            row = (
                await conn.execute(
                    select(EmailEvent.id).where(
                        EmailEvent.id == event_id,
                        or_(
                            EmailEvent.next_attempt_at.is_(None),
                            EmailEvent.next_attempt_at <= func.now(),
                        ),
                    )
                )
            ).first()

            return row is not None

    async def begin_attempt(self, event_id: str) -> dict | None:
        async with self.engine.begin() as conn:
            row = (
                (
                    await conn.execute(
                        update(EmailEvent)
                        .where(
                            EmailEvent.id == event_id,
                            EmailEvent.status.in_(("queued", "processing")),
                            EmailEvent.attempts < MAX_ATTEMPTS,
                            or_(
                                EmailEvent.next_attempt_at.is_(None),
                                EmailEvent.next_attempt_at <= func.now(),
                            ),
                        )
                        .values(
                            attempts=EmailEvent.attempts + 1,
                            run_token=str(uuid4()),
                            heartbeat_at=func.now(),
                            updated_at=func.now(),
                            next_attempt_at=None,
                            status="processing",
                            last_error_type=None,
                        )
                        .returning(*EmailEvent.__table__.columns)
                    )
                )
                .mappings()
                .one_or_none()
            )

            return dict(row) if row else None

    async def heartbeat(self, event_id: str, token: str) -> None:
        async with self.engine.begin() as conn:
            result = await conn.execute(
                update(EmailEvent)
                .where(
                    EmailEvent.id == event_id,
                    EmailEvent.run_token == token,
                    EmailEvent.status == "processing",
                )
                .values(heartbeat_at=func.now(), updated_at=func.now())
            )

            if result.rowcount != 1:
                raise RuntimeError("Worker execution lease is no longer current")

    async def finish_attempt(
        self,
        event_id: str,
        token: str,
        status: str,
        error_type: str | None = None,
        delay: int | None = None,
    ):
        async with self.engine.begin() as conn:
            result = await conn.execute(
                update(EmailEvent)
                .where(EmailEvent.id == event_id, EmailEvent.run_token == token)
                .values(
                    status=status,
                    run_token=None,
                    heartbeat_at=None,
                    updated_at=func.now(),
                    last_error_type=error_type,
                    next_attempt_at=func.now() + timedelta(seconds=delay)
                    if delay is not None
                    else None,
                )
            )

            if result.rowcount != 1:
                raise RuntimeError("Refusing stale worker completion")

            if delay is not None:
                await self.reset_outbox(conn, event_id, delay)

    async def reset_outbox(self, conn, event_id: str, delay: int):
        await conn.execute(
            update(EmailOutbox)
            .where(EmailOutbox.event_id == event_id)
            .values(
                published_at=None,
                available_at=func.now() + timedelta(seconds=delay),
                lease_token=None,
                lease_until=None,
                task_id=str(uuid4()),
            )
        )

    async def requeue(
        self,
        event_id: str,
        delay: int = 0,
        *,
        reset_attempts: bool = False,
        action: str | None = None,
        note: str = "",
    ):
        async with self.engine.begin() as conn:
            values: dict[str, Any] = dict(
                status="queued",
                run_token=None,
                heartbeat_at=None,
                updated_at=func.now(),
                next_attempt_at=func.now() + timedelta(seconds=delay),
            )

            if reset_attempts:
                values["attempts"] = 0

            await conn.execute(
                update(EmailEvent).where(EmailEvent.id == event_id).values(**values)
            )
            await self.reset_outbox(conn, event_id, delay)

            if action:
                audit = EmailRecoveryAction(event_id=event_id, action=action, note=note)
                await conn.execute(
                    EmailRecoveryAction.__table__.insert().values(**audit.model_dump())
                )

    def stale_condition(self):
        return or_(
            and_(
                EmailEvent.status == "processing",
                func.coalesce(EmailEvent.heartbeat_at, EmailEvent.updated_at)
                < func.now() - timedelta(seconds=STALE_SECONDS),
            ),
            and_(
                EmailEvent.status == "queued",
                EmailOutbox.published_at
                < func.now() - timedelta(seconds=LOST_MESSAGE_SECONDS),
                or_(
                    EmailEvent.next_attempt_at.is_(None),
                    EmailEvent.next_attempt_at <= func.now(),
                ),
            ),
        )

    async def stale_ids(self, limit: int = 100) -> list[str]:
        async with self.engine.connect() as conn:
            return list(
                (
                    await conn.execute(
                        select(EmailEvent.id)
                        .join(EmailOutbox, EmailEvent.id == EmailOutbox.event_id)
                        .where(self.stale_condition())
                        .order_by(EmailEvent.updated_at)
                        .limit(limit)
                    )
                ).scalars()
            )

    async def is_stale(self, event_id: str) -> bool:
        async with self.engine.connect() as conn:
            return (
                await conn.execute(
                    select(EmailEvent.id)
                    .join(EmailOutbox, EmailEvent.id == EmailOutbox.event_id)
                    .where(EmailEvent.id == event_id, self.stale_condition())
                )
            ).first() is not None

    async def reconcile(self, event: dict, delivery_key: str, decision: str, note: str):
        async with self.engine.begin() as conn:
            row = (
                (
                    await conn.execute(
                        select(Delivery.__table__)
                        .where(
                            Delivery.key == delivery_key,
                            Delivery.ticket_id == event["ticket_id"],
                        )
                        .with_for_update()
                    )
                )
                .mappings()
                .one_or_none()
            )

            if row is None or row["status"] != "claimed":
                raise ApplicationError(
                    ErrorKind.CONFLICT,
                    "Delivery must be an unresolved claim belonging to this ticket",
                )

            if event["status"] not in ("needs_reconciliation", "failed"):
                raise ApplicationError(
                    ErrorKind.CONFLICT, "Event is not awaiting delivery reconciliation"
                )

            await conn.execute(
                update(Delivery)
                .where(Delivery.key == delivery_key)
                .values(
                    status=decision, sent_at=func.now() if decision == "sent" else None
                )
            )
            audit = EmailRecoveryAction(
                event_id=event["id"],
                action="delivery_" + decision,
                delivery_key=delivery_key,
                note=note,
            )
            await conn.execute(
                EmailRecoveryAction.__table__.insert().values(**audit.model_dump())
            )

    async def begin_resume(self, ticket_id: str, revision: int = 0) -> dict | None:
        """Track a human-authorized HTTP execution without consuming a job retry."""

        async with self.engine.begin() as conn:
            row = (
                (
                    await conn.execute(
                        update(EmailEvent)
                        .where(
                            EmailEvent.ticket_id == ticket_id,
                            EmailEvent.revision == revision,
                        )
                        .values(
                            status="processing",
                            run_token=str(uuid4()),
                            heartbeat_at=func.now(),
                            updated_at=func.now(),
                            next_attempt_at=None,
                        )
                        .returning(*EmailEvent.__table__.columns)
                    )
                )
                .mappings()
                .one_or_none()
            )

            return dict(row) if row else None

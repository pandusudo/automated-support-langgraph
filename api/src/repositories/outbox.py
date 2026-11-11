"""Short transactions with fenced leases; publishing happens after commit."""

from datetime import timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import Engine, func, or_, select, update

from models.email_events import EmailOutbox


class OutboxRepository:
    def __init__(self, engine: Engine):
        self.engine = engine

    def claim(self) -> dict | None:
        with self.engine.begin() as conn:
            row = (
                conn.execute(
                    select(EmailOutbox.__table__)
                    .where(
                        EmailOutbox.published_at.is_(None),
                        EmailOutbox.available_at <= func.now(),
                        or_(
                            EmailOutbox.lease_until.is_(None),
                            EmailOutbox.lease_until < func.now(),
                        ),
                    )
                    .order_by(EmailOutbox.available_at, EmailOutbox.id)
                    .with_for_update(skip_locked=True)
                    .limit(1)
                )
                .mappings()
                .one_or_none()
            )

            if row is None:
                return None

            token = str(uuid4())
            conn.execute(
                update(EmailOutbox)
                .where(EmailOutbox.id == row["id"])
                .values(
                    lease_token=token,
                    lease_until=func.now() + timedelta(seconds=30),
                    attempts=EmailOutbox.attempts + 1,
                )
            )

            return {**row, "lease_token": token}

    def finish(self, row: dict, published: bool) -> None:
        values: dict[str, Any] = {"lease_token": None, "lease_until": None}

        if published:
            values["published_at"] = func.now()
        else:
            values["available_at"] = func.now() + timedelta(seconds=30)

        with self.engine.begin() as conn:
            conn.execute(
                update(EmailOutbox)
                .where(
                    EmailOutbox.id == row["id"],
                    EmailOutbox.lease_token == row["lease_token"],
                )
                .values(**values)
            )

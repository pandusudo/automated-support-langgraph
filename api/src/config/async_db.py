"""Async transaction lock shared by ticket creation and review."""

from contextlib import asynccontextmanager

from psycopg import AsyncConnection

from config.settings import settings
from services.errors import ApplicationError, ErrorKind


@asynccontextmanager
async def async_ticket_lock(ticket_id: str):
    async with await AsyncConnection.connect(
        settings.database_url.get_secret_value(),
        connect_timeout=5,
        prepare_threshold=0 if settings.postgres_pooler_enabled else 5,
    ) as conn:
        async with conn.transaction():
            cursor = await conn.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))",
                (ticket_id,),
            )
            row = await cursor.fetchone()

            if not row or not row[0]:
                raise ApplicationError(
                    ErrorKind.CONFLICT, "Ticket is already being processed"
                )

            yield

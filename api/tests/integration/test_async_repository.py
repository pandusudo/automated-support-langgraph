import asyncio
import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import SQLModel

from graph.contracts.state import Ticket
from repositories.async_graph import AsyncTicketRepository


def test_async_repository_transactions_persist():
    url = os.environ.get("TEST_DATABASE_URL")

    if not url:
        pytest.skip("Set TEST_DATABASE_URL")

    schema = "async_test_" + uuid.uuid4().hex
    admin = create_engine(url)

    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))

    async def run():
        engine = create_async_engine(
            make_url(url).set(drivername="postgresql+psycopg"),
            connect_args={"options": f"-csearch_path={schema},public"},
        )

        try:
            async with engine.begin() as conn:
                await conn.run_sync(
                    lambda connection: SQLModel.metadata.create_all(
                        connection, checkfirst=False
                    )
                )

            repo = AsyncTicketRepository(engine)
            ticket = Ticket(
                ticket_id="native", raw_text="help", email="test@example.com"
            )
            await repo.create(ticket)
            await repo.create(ticket)
            assert await repo.claim("key", "native", "body")

            with pytest.raises(RuntimeError, match="reconciliation"):
                await repo.claim("key", "native", "body")

            await repo.delivered("key")
            assert not await repo.claim("key", "native", "body")
            await repo.finalize("native", {"status": "resolved"})

            async with engine.connect() as conn:
                assert (
                    await conn.execute(text("SELECT status FROM ticket"))
                ).scalar_one() == "resolved"
        finally:
            await engine.dispose()

    try:
        asyncio.run(run())
    finally:
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))

        admin.dispose()

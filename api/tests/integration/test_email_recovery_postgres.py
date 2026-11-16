import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import SecretStr
from sqlalchemy import select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_email_outbox import database as isolated_database  # noqa: F401
from test_email_outbox import payload

from config.async_db import async_ticket_lock
from config.settings import settings
from graph.contracts.state import Ticket
from models.email_events import EmailEvent, EmailOutbox, EmailRecoveryAction
from repositories.async_graph import AsyncTicketRepository
from repositories.email_events import EmailEventRepository
from services.email_processing import process_event
from services.email_recovery import manual_retry, reconcile_delivery, recover_event
from services.errors import ApplicationError


@pytest.fixture
def database(isolated_database):  # noqa: F811 -- pytest fixture injection
    return isolated_database


@asynccontextmanager
async def repository(database, monkeypatch):
    url, kwargs, _ = database
    url = make_url(url).update_query_dict({"options": kwargs["options"]})
    monkeypatch.setattr(
        settings, "database_url", SecretStr(url.render_as_string(hide_password=False))
    )
    engine = create_async_engine(url.set(drivername="postgresql+psycopg"))

    try:
        yield EmailEventRepository(engine)
    finally:
        await engine.dispose()


def workflow(*, values=True, complete=False, interrupted=False, error=None):
    snapshot = SimpleNamespace(
        values={"ticket_id": "stored", "status": "resolved" if complete else None}
        if values
        else {},
        next=() if complete else ("assess_ticket",),
        tasks=[SimpleNamespace(interrupts=["review"])] if interrupted else [],
    )

    return Mock(
        aget_state=AsyncMock(return_value=snapshot),
        ainvoke=AsyncMock(side_effect=error),
    )


def test_retry_transaction_budget_and_audit(database, monkeypatch):
    async def run():
        async with repository(database, monkeypatch) as repo:
            event = await repo.accept(payload())
            graph = workflow(values=False, error=ConnectionError("test-only failure"))

            for attempt in (1, 2, 3):
                async with repo.engine.begin() as conn:
                    await conn.execute(update(EmailEvent).values(next_attempt_at=None))

                status = await process_event(event["id"], repo, graph)
                assert status == ("failed" if attempt == 3 else "queued")
                stored = await repo.get_internal(event["id"])
                assert stored["attempts"] == attempt
                assert stored["run_token"] is None
                assert stored["last_error_type"] == "ConnectionError"

                async with repo.engine.connect() as conn:
                    outbox = (
                        (await conn.execute(select(EmailOutbox.__table__)))
                        .mappings()
                        .one()
                    )
                    assert outbox["published_at"] is None

                    if attempt < 3:
                        assert stored["next_attempt_at"] is not None
                        assert outbox["available_at"] == stored["next_attempt_at"]

            assert await process_event(event["id"], repo, graph) == "failed"
            assert graph.ainvoke.await_count == 3

            with pytest.raises(ApplicationError, match="reset-attempts"):
                await manual_retry(
                    event["id"], repo, graph, "Corrected test configuration"
                )

            assert (
                await manual_retry(
                    event["id"], repo, graph, "Corrected test configuration", True
                )
                == "queued"
            )
            assert (await repo.get_internal(event["id"]))["attempts"] == 0

            async with repo.engine.connect() as conn:
                assert (
                    await conn.execute(select(EmailRecoveryAction.action))
                ).scalar_one() == "manual_retry_reset"

    asyncio.run(run())


def test_recovery_respects_active_lock_and_checkpoint_completion(database, monkeypatch):
    async def run():
        async with repository(database, monkeypatch) as repo:
            event = await repo.accept(payload())
            await repo.begin_attempt(event["id"])

            async with repo.engine.begin() as conn:
                await conn.execute(
                    update(EmailEvent).values(
                        heartbeat_at=text("now() - interval '2 minutes'")
                    )
                )

            assert await repo.stale_ids() == [event["id"]]
            graph = workflow(complete=True)

            async with async_ticket_lock(event["ticket_id"]):
                assert await recover_event(event["id"], repo, graph) == "busy"

            assert await recover_event(event["id"], repo, graph) == "completed"
            graph.ainvoke.assert_not_called()
            assert (await repo.get_internal(event["id"]))["attempts"] == 1

    asyncio.run(run())


def test_lost_broker_message_requeues_without_consuming_attempt(database, monkeypatch):
    async def run():
        async with repository(database, monkeypatch) as repo:
            event = await repo.accept(payload())

            async with repo.engine.begin() as conn:
                await conn.execute(
                    update(EmailOutbox).values(
                        published_at=text("now() - interval '21 minutes'")
                    )
                )

            assert await repo.stale_ids() == [event["id"]]
            assert (
                await recover_event(event["id"], repo, workflow(values=False))
                == "queued"
            )
            assert (await repo.get_internal(event["id"]))["attempts"] == 0

            async with repo.engine.connect() as conn:
                assert (
                    await conn.execute(select(EmailOutbox.published_at))
                ).scalar_one() is None

            assert not await repo.is_stale(event["id"])

    asyncio.run(run())


def test_operational_stats_distinguish_workload_outbox_and_stale(database, monkeypatch):
    async def run():
        async with repository(database, monkeypatch) as repo:
            empty = await repo.operational_stats()
            assert sum(empty["events"].values()) == 0
            assert empty["oldest_queued_age_seconds"] is None
            assert empty["outbox"] == {"unpublished": 0, "ready": 0}

            first = await repo.accept(payload("stats-1"))
            await repo.accept(payload("stats-2"))
            queued = await repo.operational_stats()
            assert queued["events"]["queued"] == 2
            assert queued["outbox"] == {"unpublished": 2, "ready": 2}
            assert queued["oldest_queued_age_seconds"] >= 0

            await repo.begin_attempt(first["id"])

            async with repo.engine.begin() as conn:
                await conn.execute(
                    update(EmailEvent)
                    .where(EmailEvent.id == first["id"])
                    .values(heartbeat_at=text("now() - interval '2 minutes'"))
                )
                await conn.execute(
                    update(EmailOutbox)
                    .where(EmailOutbox.event_id == first["id"])
                    .values(lease_until=text("now() + interval '1 minute'"))
                )

            counts = await repo.operational_stats()
            assert counts["events"]["processing"] == 1
            assert counts["events"]["queued"] == 1
            assert counts["outbox"] == {"unpublished": 2, "ready": 1}
            assert counts["stale_candidates"] == 1
            assert "customer@example.com" not in str(counts)
            assert "original" not in str(counts)

    asyncio.run(run())


def test_stale_execution_token_cannot_write_or_claim(database, monkeypatch):
    async def run():
        async with repository(database, monkeypatch) as repo:
            event = await repo.accept(payload())
            old = await repo.begin_attempt(event["id"])
            new = await repo.begin_attempt(event["id"])
            ticket = Ticket(
                ticket_id=event["ticket_id"], raw_text="Test", email="test@example.com"
            )
            stale = AsyncTicketRepository(repo.engine).fenced(old["run_token"])

            with pytest.raises(RuntimeError, match="stale worker"):
                await stale.create(ticket)

            with pytest.raises(RuntimeError, match="lease"):
                await repo.heartbeat(event["id"], old["run_token"])

            with pytest.raises(RuntimeError, match="stale worker"):
                await repo.finish_attempt(event["id"], old["run_token"], "completed")

            current = AsyncTicketRepository(repo.engine).fenced(new["run_token"])
            await current.create(ticket)

            with pytest.raises(RuntimeError, match="stale worker"):
                await stale.claim("delivery-key", event["ticket_id"], "Test")

            assert await current.claim("delivery-key", event["ticket_id"], "Test")

    asyncio.run(run())


@pytest.mark.parametrize("decision,claim_again", [("sent", False), ("not_sent", True)])
def test_operator_reconciliation_is_audited_and_never_sends(
    database, monkeypatch, decision, claim_again
):
    async def run():
        async with repository(database, monkeypatch) as repo:
            event = await repo.accept(payload())
            tickets = AsyncTicketRepository(repo.engine)
            await tickets.create(
                Ticket(
                    ticket_id=event["ticket_id"],
                    raw_text="Test",
                    email="test@example.com",
                )
            )
            assert await tickets.claim("delivery-key", event["ticket_id"], "Test")
            await repo.set_status(event["id"], "needs_reconciliation")
            graph = workflow()

            with pytest.raises(ApplicationError, match="Resolve all delivery"):
                await manual_retry(event["id"], repo, graph, "Checked fake inbox")

            await reconcile_delivery(
                event["id"], repo, "delivery-key", decision, "Checked fake inbox"
            )
            assert not await repo.uncertain_delivery(event["ticket_id"])
            assert (
                await manual_retry(
                    event["id"], repo, graph, "Continue after fake inbox check"
                )
                == "queued"
            )
            graph.ainvoke.assert_not_called()
            execution = await repo.begin_attempt(event["id"])
            tickets = tickets.fenced(execution["run_token"])

            assert (
                await tickets.claim("delivery-key", event["ticket_id"], "Test")
                is claim_again
            )

            async with repo.engine.connect() as conn:
                actions = list(
                    (await conn.execute(select(EmailRecoveryAction.action))).scalars()
                )
                assert "delivery_" + decision in actions
                assert "manual_retry" in actions

    asyncio.run(run())

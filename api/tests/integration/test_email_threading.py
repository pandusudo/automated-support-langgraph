import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from langgraph.checkpoint.memory import MemorySaver
from pydantic import SecretStr
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_email_outbox import database as database
from test_email_outbox import payload

from config.async_db import async_ticket_lock
from config.settings import settings
from graph.contracts.state import Ticket
from graph.graph import build_graph
from graph.nodes import assessment, drafting, retrieval
from models.investigations import InvestigationCase
from repositories.async_graph import AsyncTicketRepository
from repositories.email_events import EmailEventRepository
from schemas.tickets import ReviewResume
from schemas.webhooks import EmailWebhook
from services import tickets
from services.email_processing import process_event
from services.errors import ApplicationError, ErrorKind
from utils.delivery import delivery_message_id


async def setup_parent(events, repository, *, sent=True):
    root = await events.accept(payload())
    key = f"{root['ticket_id']}:prior-message"
    assert await repository.claim(key, root["ticket_id"], "Previous support email")

    if sent:
        await repository.delivered(key)

    return root, delivery_message_id(key)


def reply(event_id, parent, *, sender="customer@example.com", verified=True):
    return EmailWebhook(
        event_id=event_id,
        sender=sender,
        subject="Re: Help",
        body="The error now happens with a PNG cover.",
        message_id=f"<{event_id}@example.com>",
        in_reply_to=parent,
        sender_verified=verified,
    )


@pytest.fixture
def threading_runtime(database, monkeypatch):
    url, kwargs, _ = database
    database_url = make_url(url).update_query_dict({"options": kwargs["options"]})
    monkeypatch.setattr(
        settings,
        "database_url",
        SecretStr(database_url.render_as_string(hide_password=False)),
    )

    @asynccontextmanager
    async def runtime():
        engine = create_async_engine(database_url.set(drivername="postgresql+psycopg"))

        try:
            yield EmailEventRepository(engine), AsyncTicketRepository(engine)
        finally:
            await engine.dispose()

    return runtime


def test_verified_replies_share_revision_without_replaying_graph(threading_runtime):
    async def run():
        async with threading_runtime() as (events, repository):
            root, parent = await setup_parent(events, repository)
            ticket_id = root["ticket_id"]
            await repository.create(
                Ticket(ticket_id=ticket_id, raw_text="Original", email=root["sender"])
            )
            await repository.open_investigation(
                ticket_id,
                InvestigationCase(
                    ticket_id=ticket_id,
                    destination="support",
                    reason_code="suspected_technical_issue",
                    summary={},
                ),
            )
            first = await events.accept(reply("first", parent))
            second = await events.accept(reply("second", parent))
            duplicate = await events.accept(reply("first", parent))

            assert first["ticket_id"] == second["ticket_id"] == ticket_id
            assert (first["revision"], second["revision"]) == (1, 2)
            assert duplicate["id"] == first["id"]

            with pytest.raises(ApplicationError) as conflict:
                await events.accept(reply("first", "<wrong@example.com>"))
            assert conflict.value.kind == ErrorKind.CONFLICT

            graph = Mock(aget_state=AsyncMock(return_value=SimpleNamespace(values={})))
            assert await process_event(second["id"], events, graph) == "completed"
            assert await process_event(first["id"], events, graph) == "completed"
            assert (await events.get_internal(root["id"]))["status"] == "completed"
            assert [row["revision"] for row in await events.replies(ticket_id)] == [
                1,
                2,
            ]
            graph.ainvoke.assert_not_called()

    asyncio.run(run())


def test_headerless_unknown_unverified_and_mismatched_messages_start_new_tickets(
    threading_runtime,
):
    async def run():
        async with threading_runtime() as (events, repository):
            root, parent = await setup_parent(events, repository)

            for message in (
                payload("compose"),
                reply("unverified", parent, verified=False),
                reply("different", parent, sender="different@example.com"),
                reply("unknown", "<unknown@example.com>"),
            ):
                row = await events.accept(message)
                assert row["ticket_id"] != root["ticket_id"]
                assert row["revision"] == 0

            assert await events.replies(root["ticket_id"]) == []

    asyncio.run(run())


def test_reply_waits_for_shared_lock_and_unconfirmed_parent(threading_runtime):
    async def run():
        async with threading_runtime() as (events, repository):
            root, parent = await setup_parent(events, repository, sent=False)
            ticket_id = root["ticket_id"]
            message = reply("first", parent)

            async with async_ticket_lock(ticket_id):
                with pytest.raises(ApplicationError) as busy:
                    await events.accept(message)
                assert busy.value.kind == ErrorKind.UNAVAILABLE

            with pytest.raises(ApplicationError) as uncertain:
                await events.accept(message)
            assert uncertain.value.kind == ErrorKind.UNAVAILABLE
            assert await events.current_revision(ticket_id) == 0

            await repository.delivered(f"{ticket_id}:prior-message")
            assert (await events.accept(message))["ticket_id"] == ticket_id

    asyncio.run(run())


def test_new_reply_blocks_stale_approval_and_replayed_delivery(
    threading_runtime, monkeypatch
):
    async def assess(state):
        return {"in_scope": True, "urgency_score": 90}

    async def retrieve(state, repository, config):
        return {"relevance_score": 90}

    async def draft(state):
        return {"draft_response": "Please try again without the cover."}

    monkeypatch.setattr(assessment, "aassess_ticket", assess)
    monkeypatch.setattr(retrieval, "ascore_relevance", retrieve)
    monkeypatch.setattr(drafting, "agenerate_email", draft)
    monkeypatch.setattr(tickets, "async_ticket_lock", async_ticket_lock)
    sender = Mock()

    async def run():
        async with threading_runtime() as (events, repository):
            root, parent = await setup_parent(events, repository)
            ticket_id = root["ticket_id"]
            graph = build_graph(
                MemorySaver(), repository, sender, Mock(), async_mode=True
            )
            assert await process_event(root["id"], events, graph) == "pending_review"

            pending = await tickets.pending(graph, ticket_id, events)
            approval = ReviewResume(
                interrupt_id=pending["interrupt_id"],
                kind="review",
                review={"decision": "approve"},
            )
            new_event = await events.accept(reply("new-info", parent))
            stale = await tickets.pending(graph, ticket_id, events)
            assert stale["payload"]["conversation_revision"] == 1
            assert stale["payload"]["stale"] is True

            with pytest.raises(ApplicationError) as conflict:
                await tickets.resume(graph, repository, ticket_id, approval, events)
            assert conflict.value.kind == ErrorKind.CONFLICT
            assert (await events.get("new-info"))["status"] == "queued"
            assert (await events.get_internal(root["id"]))["status"] == "pending_review"

            async with async_ticket_lock(ticket_id):
                execution = await events.begin_resume(ticket_id)
                fenced = repository.fenced(execution["run_token"], execution["id"])
                assert execution["id"] == root["id"]

                with pytest.raises(ApplicationError) as replay:
                    await fenced.claim("old-draft", ticket_id, "Stale")
                assert replay.value.kind == ErrorKind.CONFLICT

                # A prior successful delivery can still be finalized after a crash.
                assert not await fenced.claim(
                    f"{ticket_id}:prior-message", ticket_id, "Previous support email"
                )

            sender.assert_not_called()
            assert (
                await process_event(new_event["id"], events, graph) == "pending_review"
            )
            current = await tickets.pending(graph, ticket_id, events)
            assert current["interrupt_id"] != pending["interrupt_id"]
            assert current["payload"]["conversation_revision"] == 1
            assert not current["payload"].get("stale")
            result = await tickets.resume(
                graph,
                repository,
                ticket_id,
                approval.model_copy(update={"interrupt_id": current["interrupt_id"]}),
                events,
            )
            assert result["status"] == "resolved"
            assert (await events.get_internal(new_event["id"]))["status"] == "completed"

    asyncio.run(run())
    sender.assert_called_once()

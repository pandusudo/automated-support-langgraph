import asyncio
import os
import quopri
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy import update
from test_email_outbox import payload
from test_email_threading import database as database
from test_email_threading import reply
from test_email_threading import threading_runtime as threading_runtime

from config.settings import settings
from graph.graph import build_graph
from graph.nodes import assessment, drafting, investigation, retrieval, triage
from models.outcomes import Delivery
from models.tickets import Ticket
from services.email_processing import process_event
from services.email_recovery import expire_waiting_ticket
from utils.delivery import delivery_message_id, smtp_send


@pytest.fixture
def clarification_graph(monkeypatch):
    assessments = Mock()

    async def assess(state, config=None):
        assessments(state)
        content = state["ticket"].raw_text

        if "E102" in content:
            return {
                "in_scope": True,
                "triage": triage.decide_triage(
                    content, "suspected_technical_issue", ""
                ),
            }

        if "Verified details" in content:
            return {
                "in_scope": True,
                "triage": triage.decide_triage(content, "routine", ""),
            }

        return {
            "in_scope": None,
            "scope_decision": "uncertain",
            "scope_reason_code": "insufficient_context",
            "triage": triage.decide_triage(content, "missing_customer_information", ""),
            "clarification_fields": ["step", "timing"]
            if state.get("clarification_rounds")
            else ["step", "error"],
        }

    monkeypatch.setattr(assessment, "aassess_ticket", assess)
    monkeypatch.setattr(
        investigation,
        "extraction_model",
        lambda: Mock(ainvoke=AsyncMock(return_value={"parsed": None})),
    )
    monkeypatch.setattr(
        retrieval,
        "ascore_relevance",
        AsyncMock(
            return_value={"evidence_status": "sufficient", "relevance_score": 100}
        ),
    )

    async def draft(state):
        return {"draft_response": "A supported answer."}

    monkeypatch.setattr(drafting, "agenerate_email", draft)

    def build(repository, sender):
        return build_graph(MemorySaver(), repository, sender, Mock(), async_mode=True)

    return build, assessments


async def start_ticket(events, graph):
    event = await events.accept(payload(body="I can't create a campaign."))
    assert await process_event(event["id"], events, graph) == "completed"
    ticket_id = event["ticket_id"]
    snapshot = await graph.aget_state({"configurable": {"thread_id": ticket_id}})
    assert snapshot.values["status"] == "waiting_customer"
    assert not snapshot.next

    return ticket_id, delivery_message_id(f"{ticket_id}:clarification:0")


def test_question_and_verified_reply_to_investigation(
    threading_runtime, clarification_graph, monkeypatch
):
    build, assess = clarification_graph
    mailhog_url = os.getenv("TEST_MAILHOG_URL")
    mailhog_smtp_port = os.getenv("TEST_MAILHOG_SMTP_PORT")
    use_mailhog = bool(mailhog_url and mailhog_smtp_port)
    sender = smtp_send if use_mailhog else Mock()

    if use_mailhog:
        monkeypatch.setattr(settings, "smtp_host", "127.0.0.1")
        monkeypatch.setattr(settings, "smtp_port", int(mailhog_smtp_port))
        monkeypatch.setattr(settings, "smtp_from", "support@example.test")
        monkeypatch.setattr(settings, "smtp_starttls", False)
        monkeypatch.setattr(settings, "smtp_username", "")

    def mailhog_messages():
        data = (
            httpx.get(f"{mailhog_url}/api/v2/messages", timeout=5)
            .raise_for_status()
            .json()
        )
        return [
            (
                {
                    key.lower(): value[0]
                    for key, value in item["Content"]["Headers"].items()
                },
                quopri.decodestring(item["Content"]["Body"]).decode(),
            )
            for item in data["items"]
        ]

    async def run():
        async with threading_runtime() as (events, repository):
            graph = build(repository, sender)
            ticket_id, parent = await start_ticket(events, graph)

            if use_mailhog:
                messages = await asyncio.to_thread(mailhog_messages)
                assert any(
                    "At which step" in body and headers["message-id"] == parent
                    for headers, body in messages
                )
            else:
                assert "At which step" in sender.call_args.args[1]

            message = reply("reply-e102", parent).model_copy(
                update={"body": "It fails at Publish with error E102."}
            )
            event = await events.accept(message)
            assert event["ticket_id"] == ticket_id
            assert await process_event(event["id"], events, graph) == "completed"
            assert await process_event(event["id"], events, graph) == "completed"
            assert await events.active_investigation(ticket_id)

            if use_mailhog:
                messages = await asyncio.to_thread(mailhog_messages)
                assert any(
                    ticket_id in body
                    and headers.get("in-reply-to") == message.message_id
                    for headers, body in messages
                )

    asyncio.run(run())
    assert assess.call_count == 2
    second = assess.call_args.args[0]
    assert "I can't create a campaign." in second["content"]
    assert "E102" in second["content"]
    assert second["asked_clarification_fields"] == ["step", "error"]


def test_clarification_caps_rounds_and_avoids_repeat_questions(
    threading_runtime, clarification_graph
):
    build, _ = clarification_graph
    sender = Mock()

    async def run():
        async with threading_runtime() as (events, repository):
            graph = build(repository, sender)
            ticket_id, parent = await start_ticket(events, graph)
            first_reply = await events.accept(reply("first", parent))
            assert await process_event(first_reply["id"], events, graph) == "completed"
            assert "When did you first notice" in sender.call_args.args[1]
            assert "At which step" not in sender.call_args.args[1]
            parent = delivery_message_id(f"{ticket_id}:clarification:1")
            second_reply = await events.accept(reply("second", parent))
            assert (
                await process_event(second_reply["id"], events, graph)
                == "pending_review"
            )
            assert sender.call_count == 2

    asyncio.run(run())


def test_expiry_closes_without_email_and_verified_reply_reopens(
    threading_runtime, clarification_graph
):
    build, _ = clarification_graph
    sender = Mock()

    async def run():
        async with threading_runtime() as (events, repository):
            graph = build(repository, sender)
            ticket_id, parent = await start_ticket(events, graph)

            async with events.engine.begin() as conn:
                await conn.execute(
                    update(Delivery)
                    .where(Delivery.ticket_id == ticket_id)
                    .values(sent_at=datetime.now(timezone.utc) - timedelta(days=8))
                )

            assert ticket_id in await events.expired_clarifications()
            assert await expire_waiting_ticket(ticket_id, events)
            assert not await expire_waiting_ticket(ticket_id, events)

            async with events.engine.connect() as conn:
                status = (
                    (
                        await conn.execute(
                            Ticket.__table__.select().where(
                                Ticket.ticket_id == ticket_id
                            )
                        )
                    )
                    .mappings()
                    .one()["status"]
                )

            assert status == "closed"
            sender.assert_called_once()
            event = await events.accept(
                reply("late", parent).model_copy(update={"body": "Verified details"})
            )
            assert await process_event(event["id"], events, graph) == "pending_review"
            assert sender.call_count == 1

            async with events.engine.connect() as conn:
                status = (
                    (
                        await conn.execute(
                            Ticket.__table__.select().where(
                                Ticket.ticket_id == ticket_id
                            )
                        )
                    )
                    .mappings()
                    .one()["status"]
                )

            assert status == "processing"

    asyncio.run(run())

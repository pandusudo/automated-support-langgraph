import asyncio
import json
import os
import quopri
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI
from langgraph.checkpoint.memory import MemorySaver
from pydantic import SecretStr
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import Session
from test_email_outbox import database as database
from test_email_outbox import payload

from config.settings import settings
from graph.contracts.state import Ticket
from graph.graph import build_graph
from graph.nodes import assessment, investigation, triage
from jobs import investigations
from models.investigations import InvestigationCase
from models.outcomes import Delivery, TicketOutcome
from repositories import tickets
from repositories.async_graph import AsyncTicketRepository
from repositories.email_events import EmailEventRepository
from repositories.investigations import InvestigationRepository
from repositories.tickets import TicketRepository
from routers.webhooks import router as webhook_router
from services import email_processing
from services.email_processing import process_event
from services.email_recovery import manual_retry, reconcile_delivery
from services.errors import ApplicationError, ErrorKind
from utils.delivery import smtp_send


@pytest.fixture
def investigation_runtime(database, monkeypatch):
    url, kwargs, engine = database
    worker_url = (
        make_url(url)
        .update_query_dict({"options": kwargs["options"]})
        .render_as_string(hide_password=False)
    )
    monkeypatch.setattr(settings, "database_url", SecretStr(worker_url))

    async def assess(state):
        return {
            "in_scope": True,
            "triage": triage.decide_triage(
                state["content"], "suspected_technical_issue", ""
            ),
        }

    monkeypatch.setattr(assessment, "aassess_ticket", assess)
    model = Mock(ainvoke=AsyncMock(return_value={"parsed": None}))
    monkeypatch.setattr(investigation, "extraction_model", lambda: model)

    @asynccontextmanager
    async def runtime(sender):
        async_engine = create_async_engine(
            make_url(worker_url).set(drivername="postgresql+psycopg")
        )

        try:
            events = EmailEventRepository(async_engine)
            graph = build_graph(
                MemorySaver(),
                AsyncTicketRepository(async_engine),
                sender,
                Mock(),
                async_mode=True,
            )
            yield events, graph
        finally:
            await async_engine.dispose()

    return engine, runtime


@pytest.mark.parametrize(
    ("report", "destination"),
    [
        ("Campaign creation failed with E102.", "support"),
        ("My account was hacked.", "security"),
    ],
)
def test_webhook_acknowledgment(
    investigation_runtime, monkeypatch, report, destination
):
    engine, runtime = investigation_runtime
    mailhog_url = os.getenv("TEST_MAILHOG_URL")
    mailhog_smtp_port = os.getenv("TEST_MAILHOG_SMTP_PORT")
    use_mailhog = bool(mailhog_url and mailhog_smtp_port and destination == "support")
    sender = smtp_send if use_mailhog else Mock()
    monkeypatch.setattr(
        settings, "email_webhook_token", SecretStr("investigation-test")
    )

    if use_mailhog:
        monkeypatch.setattr(settings, "smtp_host", "127.0.0.1")
        monkeypatch.setattr(settings, "smtp_port", int(mailhog_smtp_port))
        monkeypatch.setattr(settings, "smtp_from", "support@example.test")
        monkeypatch.setattr(settings, "smtp_starttls", False)
        monkeypatch.setattr(settings, "smtp_username", "")

    async def run():
        async with runtime(sender) as (events, graph):
            app = FastAPI()
            app.include_router(webhook_router)
            app.state.email_event_repository = events
            transport = httpx.ASGITransport(app=app)
            headers = {"Authorization": "Bearer investigation-test"}
            message = payload(body=report)
            data = message.model_dump(mode="json")

            async with httpx.AsyncClient(
                transport=transport, base_url="http://test", headers=headers
            ) as client:
                response = await client.post("/webhooks/email", json=data)
                assert response.status_code == 202
                event = await events.get(message.event_id)
                assert await process_event(event["id"], events, graph) == "completed"

                repeat = await client.post("/webhooks/email", json=data)
                assert repeat.status_code == 202
                assert repeat.json()["ticket_id"] == event["ticket_id"]
                assert await process_event(event["id"], events, graph) == "completed"

            return event["ticket_id"]

    ticket_id = asyncio.run(run())
    delivery_key = f"{ticket_id}:investigation_ack"
    body = investigation.acknowledgment_body(ticket_id)

    with Session(engine) as session:
        cases = InvestigationRepository(session).list_cases(
            "active", destination, 10, 0
        )
        assert len(cases) == 1
        assert cases[0].ticket_id == ticket_id
        assert cases[0].status == "open"
        assert cases[0].summary["reported_issue"].endswith(report)
        assert session.get(TicketOutcome, ticket_id).details["outcome"] == "escalated"
        delivery = session.get(Delivery, delivery_key)

        if destination == "support":
            assert delivery.status == "sent"
            if not use_mailhog:
                sender.assert_called_once_with("customer@example.com", body)
        else:
            assert delivery is None
            sender.assert_not_called()

    if use_mailhog:
        messages = (
            httpx.get(f"{mailhog_url}/api/v2/messages", timeout=5)
            .raise_for_status()
            .json()
        )
        matching = [
            message
            for message in messages["items"]
            if ticket_id in quopri.decodestring(message["Content"]["Body"]).decode()
        ]
        assert len(matching) == 1
        headers = {
            key.lower(): value
            for key, value in matching[0]["Content"]["Headers"].items()
        }
        assert headers["to"] == ["customer@example.com"]
        assert headers["message-id"] == [delivery.message_id]

        async def reply_from_mailhog():
            async with runtime(sender) as (events, graph):
                reply = await events.accept(
                    payload("customer-reply", "I retried with a PNG cover.").model_copy(
                        update={
                            "in_reply_to": headers["message-id"][0],
                            "sender_verified": True,
                        }
                    )
                )
                assert reply["ticket_id"] == ticket_id
                assert reply["revision"] == 1
                assert await process_event(reply["id"], events, graph) == "completed"

        asyncio.run(reply_from_mailhog())


def test_direct_ticket_escalation_does_not_send(investigation_runtime):
    engine, runtime = investigation_runtime
    sender = Mock()
    ticket_id = "direct-investigation"

    async def run():
        async with runtime(sender) as (_, graph):
            result = await graph.ainvoke(
                {
                    "content": "Campaign creation failed with E102.",
                    "email": "a@example.com",
                },
                {"configurable": {"thread_id": ticket_id}},
            )
            assert result["outcome"] == "escalated"

    asyncio.run(run())
    sender.assert_not_called()

    with Session(engine) as session:
        assert InvestigationRepository(session).get(ticket_id).status == "open"


def test_case_write_failure_prevents_acknowledgment(investigation_runtime, monkeypatch):
    _, runtime = investigation_runtime
    sender = Mock()
    monkeypatch.setattr(
        AsyncTicketRepository,
        "open_investigation",
        AsyncMock(side_effect=RuntimeError("Simulated database failure")),
    )

    async def run():
        async with runtime(sender) as (events, graph):
            event = await events.accept(
                payload(body="Campaign creation failed with E102.")
            )
            assert await process_event(event["id"], events, graph) == "failed"

    asyncio.run(run())
    sender.assert_not_called()


@pytest.mark.parametrize("smtp_ambiguous", [False, True])
def test_acknowledgment_recovery_does_not_resend(
    investigation_runtime, monkeypatch, smtp_ambiguous
):
    engine, runtime = investigation_runtime
    sender = Mock(side_effect=TimeoutError if smtp_ambiguous else None)
    delivered = AsyncTicketRepository.delivered

    async def interrupt_after_delivery(repository, key):
        await delivered(repository, key)
        raise TimeoutError("Simulated crash after recording delivery")

    if not smtp_ambiguous:
        monkeypatch.setattr(
            AsyncTicketRepository, "delivered", interrupt_after_delivery
        )
        monkeypatch.setattr(email_processing, "retry_delay", lambda attempts: 0)

    async def run():
        async with runtime(sender) as (events, graph):
            event = await events.accept(
                payload(body="Campaign creation failed with E102.")
            )
            ticket_id = event["ticket_id"]
            event_id = event["id"]
            first_status = "needs_reconciliation" if smtp_ambiguous else "queued"

            assert await process_event(event_id, events, graph) == first_status

            with Session(engine) as session:
                assert InvestigationRepository(session).get(ticket_id).status == "open"
                assert (
                    session.get(TicketOutcome, ticket_id).details["outcome"]
                    == "escalated"
                )

            if smtp_ambiguous:
                assert await process_event(event_id, events, graph) == first_status
                await reconcile_delivery(
                    event_id,
                    events,
                    f"{ticket_id}:investigation_ack",
                    "sent",
                    "Confirmed",
                )
                assert (
                    await manual_retry(event_id, events, graph, "Confirmed") == "queued"
                )

            assert await process_event(event_id, events, graph) == "completed"

    asyncio.run(run())
    sender.assert_called_once()


def test_case_replay_and_concurrent_claims(database):
    _, _, engine = database
    ticket = Ticket(raw_text="Campaign creation failed", email="a@example.com")

    with Session(engine) as session:
        TicketRepository(session).create(ticket)

    def open_case(_):
        with Session(engine) as session:
            InvestigationRepository(session).open(
                InvestigationCase(
                    ticket_id=ticket.ticket_id,
                    destination="support",
                    reason_code="suspected_technical_issue",
                    summary={"reported_issue": ticket.raw_text},
                )
            )

    def claim(operator):
        with Session(engine) as session:
            try:
                case = InvestigationRepository(session).claim(
                    ticket.ticket_id, operator, engineering=True
                )
            except ApplicationError as error:
                assert error.kind == ErrorKind.CONFLICT

                return None

            return case.assigned_to

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(open_case, range(2)))
        owners = [
            owner for owner in pool.map(claim, ["operator-1", "operator-2"]) if owner
        ]

    assert len(owners) == 1

    with Session(engine) as session:
        repository = InvestigationRepository(session)
        case = repository.get(ticket.ticket_id)
        assert case.destination == "engineering"
        assert case.status == "assigned"

        with pytest.raises(ApplicationError) as conflict:
            repository.close(ticket.ticket_id, "other-operator", "Checked")
        assert conflict.value.kind == ErrorKind.CONFLICT
        repository.close(ticket.ticket_id, owners[0], "Investigation complete")

    # Simulate worker recovery after the DB commit and the operator's close.
    open_case(None)

    with Session(engine) as session:
        repository = InvestigationRepository(session)
        assert not repository.list_cases("active", None, 10, 0)
        closed = repository.list_cases("closed", "engineering", 10, 0)
        assert len(closed) == 1
        assert closed[0].assigned_to == owners[0]
        assert closed[0].close_reason == "Investigation complete"


def test_cli_claim_show_and_close(database, monkeypatch, capsys):
    _, _, engine = database
    monkeypatch.setattr(investigations, "engine", engine)
    monkeypatch.setattr(tickets, "engine", engine)
    ticket = Ticket(raw_text="Customer's report", email="a@example.com")

    with Session(engine) as session:
        repository = TicketRepository(session)
        repository.create(ticket)
        repository.open_investigation(
            ticket.ticket_id,
            InvestigationCase(
                ticket_id=ticket.ticket_id,
                destination="security",
                reason_code="security_report",
                summary={"reported_issue": ticket.raw_text},
            ),
        )

    args = {"ticket_id": ticket.ticket_id, "operator": "alice"}
    investigations.execute(Namespace(command="claim", engineering=False, **args))
    result = json.loads(capsys.readouterr().out)
    assert result["assigned_to"] == "alice"
    assert "summary" not in result

    investigations.execute(Namespace(command="show", **args))
    assert (
        json.loads(capsys.readouterr().out)["summary"]["reported_issue"]
        == ticket.raw_text
    )

    investigations.execute(Namespace(command="close", reason="Checked", **args))
    assert json.loads(capsys.readouterr().out)["status"] == "closed"

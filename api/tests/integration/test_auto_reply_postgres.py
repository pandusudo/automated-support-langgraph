import asyncio
import hashlib
import os
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver
from test_email_threading import database as database
from test_email_threading import threading_runtime as threading_runtime

from config.auto_reply import ApprovedFAQ
from config.embedding import EMBEDDING_DIM
from config.settings import settings
from graph.graph import build_graph
from graph.nodes import assessment, drafting, retrieval
from models.documents import Document
from repositories.async_graph import AsyncDocumentRepository, AsyncTicketRepository
from schemas.webhooks import EmailWebhook
from services import email_processing
from services.email_processing import process_event
from utils.delivery import delivery_message_id, smtp_send

QUESTION = "Where can I manage my campaigns?"
ANSWER = "Open the Campaigns page to view and manage your campaigns."


@pytest.fixture
def auto_reply_graph(monkeypatch):
    monkeypatch.setattr(settings, "auto_reply_enabled", True)
    monkeypatch.setattr(
        settings,
        "auto_reply_faqs",
        [
            ApprovedFAQ(
                questions=[QUESTION],
                answer=ANSWER,
                source_sha256=hashlib.sha256(ANSWER.encode()).hexdigest(),
            )
        ],
    )

    async def assess(state, config=None):
        return {
            "in_scope": True,
            "scope_decision": "in_scope",
            "triage": {
                "action": "evaluate_knowledge",
                "reason_code": "routine",
                "detail": "",
            },
            "urgency_score": 10,
        }

    async def draft(state, config=None):
        return {"draft_response": "Draft for staff review."}

    monkeypatch.setattr(assessment, "aassess_ticket", assess)
    monkeypatch.setattr(drafting, "agenerate_email", draft)
    vector = [1.0] + [0.0] * (EMBEDDING_DIM - 1)
    monkeypatch.setattr(
        retrieval,
        "OpenAIEmbeddings",
        lambda **_: Mock(aembed_query=AsyncMock(return_value=vector)),
    )

    async def build(events, repository, sender):
        documents = AsyncDocumentRepository(events.engine)
        await documents.call(
            "save_document",
            Document(title="Campaign FAQ", content=ANSWER),
            [{"content": ANSWER, "start_offset": 0, "end_offset": len(ANSWER)}],
            [vector],
            {},
        )
        rows = await documents.search_knowledge(QUESTION, vector, 5)
        response = {
            "parsed": {
                "score": 100,
                "reasoning": "The approved chunk answers the question.",
                "evidence_status": "sufficient",
                "cited_chunk_ids": [rows[0].id],
            }
        }
        model = Mock(ainvoke=AsyncMock(return_value=response))
        monkeypatch.setattr(retrieval, "relevance_model", lambda: model)

        return build_graph(
            MemorySaver(), repository, sender, documents, async_mode=True
        )

    return build


def message(event_id="approved-faq"):
    return EmailWebhook(
        event_id=event_id, sender="customer@example.com", subject="", body=QUESTION
    )


def test_approved_faq_reaches_mailhog_once(
    threading_runtime, auto_reply_graph, monkeypatch
):
    url = os.getenv("TEST_MAILHOG_URL")
    port = os.getenv("TEST_MAILHOG_SMTP_PORT")
    use_mailhog = bool(url and port)
    sender = smtp_send if use_mailhog else Mock()

    if use_mailhog:
        monkeypatch.setattr(settings, "smtp_host", "127.0.0.1")
        monkeypatch.setattr(settings, "smtp_port", int(port))
        monkeypatch.setattr(settings, "smtp_from", "support@example.test")
        monkeypatch.setattr(settings, "smtp_starttls", False)
        monkeypatch.setattr(settings, "smtp_username", "")

    async def run():
        async with threading_runtime() as (events, repository):
            graph = await auto_reply_graph(events, repository, sender)
            event = await events.accept(message())
            assert await process_event(event["id"], events, graph) == "completed"
            duplicate = await events.accept(message())
            assert duplicate["id"] == event["id"]
            assert await process_event(duplicate["id"], events, graph) == "completed"

            snapshot = await graph.aget_state(
                {"configurable": {"thread_id": event["ticket_id"]}}
            )
            assert snapshot.values["status"] == "auto_resolved"
            assert snapshot.values["final_body"] == ANSWER
            assert not snapshot.next
            deliveries = await events.delivery_statuses(event["ticket_id"])
            assert len(deliveries) == 1
            assert deliveries[0]["status"] == "sent"

            return delivery_message_id(deliveries[0]["key"])

    message_id = asyncio.run(run())

    if use_mailhog:
        messages = (
            httpx.get(f"{url}/api/v2/messages", timeout=5).raise_for_status().json()
        )
        matching = [
            item
            for item in messages["items"]
            if any(
                name.lower() == "message-id" and values == [message_id]
                for name, values in item["Content"]["Headers"].items()
            )
        ]
        assert len(matching) == 1
        assert matching[0]["Content"]["Body"].strip() == ANSWER
    else:
        sender.assert_called_once_with("customer@example.com", ANSWER)


@pytest.mark.parametrize("delivered_before_retry", [False, True])
def test_disabling_auto_reply_while_delivery_is_pending(
    threading_runtime, auto_reply_graph, monkeypatch, delivered_before_retry
):
    sender = Mock()
    monkeypatch.setattr(email_processing, "retry_delay", lambda _: 0)
    delivered = AsyncTicketRepository.delivered

    async def fail_after_delivery(repository, key):
        await delivered(repository, key)
        raise TimeoutError("Worker interrupted after recording delivery")

    async def fail_before_claim(repository, key, ticket_id, body):
        raise TimeoutError("Worker interrupted before claiming delivery")

    if delivered_before_retry:
        monkeypatch.setattr(AsyncTicketRepository, "delivered", fail_after_delivery)
    else:
        monkeypatch.setattr(AsyncTicketRepository, "claim", fail_before_claim)

    async def run():
        async with threading_runtime() as (events, repository):
            graph = await auto_reply_graph(events, repository, sender)
            event = await events.accept(message())
            assert await process_event(event["id"], events, graph) == "queued"

            monkeypatch.setattr(settings, "auto_reply_enabled", False)
            expected = "completed" if delivered_before_retry else "pending_review"
            assert await process_event(event["id"], events, graph) == expected
            snapshot = await graph.aget_state(
                {"configurable": {"thread_id": event["ticket_id"]}}
            )

            if delivered_before_retry:
                assert snapshot.values["status"] == "auto_resolved"
            else:
                assert snapshot.values["draft_response"] is None

            another = await events.accept(message("disabled-faq"))
            assert await process_event(another["id"], events, graph) == "pending_review"

    asyncio.run(run())
    assert sender.call_count == int(delivered_before_retry)

import os

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")


@pytest.fixture
def setup_graph(monkeypatch):
    from unittest.mock import Mock

    from helpers import FakeTicketRepository
    from langgraph.checkpoint.memory import MemorySaver

    from graph import graph as module

    def make(urgent=True, relevance=90, in_scope=True):
        ticket_repository = FakeTicketRepository()
        sender = Mock()
        draft = Mock(
            side_effect=lambda state: {
                "draft_response": "draft",
                "result": "draft",
                "original_draft": state.get("original_draft") or "draft",
            }
        )
        monkeypatch.setattr(
            module,
            "assess_ticket",
            lambda state: {"urgency_score": 90 if urgent else 10, "in_scope": in_scope},
        )
        monkeypatch.setattr(
            module,
            "score_relevance",
            lambda state, repository: {"relevance_score": relevance},
        )
        monkeypatch.setattr(
            module,
            "rewrite_query",
            lambda state: {"retry_count": state["retry_count"] + 1},
        )
        monkeypatch.setattr(module, "generate_email", draft)
        graph = module.build_graph(MemorySaver(), ticket_repository, sender)
        config = {"configurable": {"thread_id": "ticket-1"}}
        initial = {
            "ticket_id": "ticket-1",
            "content": "help",
            "email": "customer@example.com",
        }

        return graph, config, initial, ticket_repository, sender, draft

    return make


@pytest.fixture(autouse=True)
def isolated_async_ticket_lock(monkeypatch):
    from contextlib import asynccontextmanager

    from services import tickets

    @asynccontextmanager
    async def lock(ticket_id):
        yield

    monkeypatch.setattr(tickets, "async_ticket_lock", lock)

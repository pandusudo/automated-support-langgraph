import asyncio
from unittest.mock import AsyncMock, Mock

from helpers import FakeTicketRepository
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from graph.graph import build_graph
from graph.nodes import assessment


def test_async_tickets_overlap_and_forward_config(monkeypatch):
    async def run():
        arrived = 0
        both = asyncio.Event()

        async def answer(messages, *, config):
            nonlocal arrived
            assert config["configurable"]["thread_id"] in {"a", "b"}
            arrived += 1

            if arrived == 2:
                both.set()

            await asyncio.wait_for(both.wait(), timeout=2)

            return {
                "urgency_score": 1,
                "scope_decision": "out_of_scope",
                "scope_reason": "unrelated",
                "scope_reason_code": "unrelated_topic",
                "triage_reason_code": "routine",
                "triage_detail": "",
            }

        llm = Mock(ainvoke=AsyncMock(side_effect=answer))
        monkeypatch.setattr(
            assessment,
            "ChatOpenAI",
            Mock(return_value=Mock(with_structured_output=Mock(return_value=llm))),
        )
        repo = FakeTicketRepository()
        adapter = Mock(
            create=AsyncMock(side_effect=repo.create),
            finalize=AsyncMock(side_effect=repo.finalize),
        )
        graph = build_graph(
            MemorySaver(), adapter, Mock(), document_repository=Mock(), async_mode=True
        )
        results = await asyncio.gather(
            *[
                graph.ainvoke(
                    {"ticket_id": key, "email": "a@example.com", "content": "help"},
                    {"configurable": {"thread_id": key}},
                )
                for key in ["a", "b"]
            ]
        )
        assert {r["ticket"].ticket_id for r in results} == {"a", "b"}
        assert all(r["outcome"] == "out_of_scope" for r in results)

    asyncio.run(run())


def test_async_graph_resumes_sync_checkpoint(setup_graph):
    async def run():
        graph, config, initial, repo, sender, draft = setup_graph()
        graph.invoke(initial, config)
        result = await graph.ainvoke(Command(resume={"decision": "approve"}), config)
        assert result["status"] == "resolved"
        sender.assert_called_once()

    asyncio.run(run())

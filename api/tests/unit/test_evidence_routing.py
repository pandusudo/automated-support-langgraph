import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from helpers import FakeTicketRepository
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from graph import graph as graph_module
from graph.contracts.state import Ticket
from graph.nodes import retrieval

ROWS = [("Check the payout dashboard.", 1, 7, 0.01, "Payout FAQ", {})]
REASON = "The payout FAQ does not specify weekend processing times."


@pytest.mark.parametrize(
    ("assessment", "status", "rewrites"),
    [
        (("sufficient", [7]), "sufficient", 0),
        (("partial", [7]), "partial", 2),
        (("conflicting", [7]), "conflicting", 0),
        (("sufficient", [7, 99]), "invalid", 0),
        (("sufficient", []), "invalid", 0),
        (None, "invalid", 0),
    ],
)
def test_evidence_controls_drafting_and_delivery(
    monkeypatch, assessment, status, rewrites
):
    repository = Mock()
    repository.search_knowledge.return_value = ROWS
    monkeypatch.setattr(retrieval, "OpenAIEmbeddings", Mock())
    scoring = Mock()
    scoring.invoke.return_value = {
        "parsed": {
            "score": 100,
            "reasoning": REASON,
            "evidence_status": assessment[0],
            "cited_chunk_ids": assessment[1],
        }
        if assessment
        else None,
    }
    monkeypatch.setattr(retrieval, "relevance_model", lambda: scoring)
    monkeypatch.setattr(
        graph_module,
        "assess_ticket",
        lambda state: {"in_scope": True, "urgency_score": 10},
    )
    monkeypatch.setattr(
        graph_module,
        "rewrite_query",
        lambda state: {"retry_count": state["retry_count"] + 1},
    )
    draft = Mock(return_value={"draft_response": "Check your payout dashboard."})
    monkeypatch.setattr(graph_module, "generate_email", draft)
    sender = Mock()
    graph = graph_module.build_graph(
        MemorySaver(), FakeTicketRepository(), sender, repository
    )
    config = {"configurable": {"thread_id": "evidence-ticket"}}

    result = graph.invoke(
        {"content": "When will my Friday payout arrive?", "email": "a@example.com"},
        config,
    )

    review = result["__interrupt__"][0]
    assert review.value["kind"] == "review"
    assert review.value["evidence_status"] == status
    assert review.value["references"][0]["chunk_id"] == 7
    assert result["retry_count"] == rewrites
    assert repository.search_knowledge.call_count == rewrites + 1
    sender.assert_not_called()

    if status == "sufficient":
        draft.assert_called_once()
        graph.invoke(Command(resume={review.id: {"decision": "approve"}}), config)
        sender.assert_called_once_with("a@example.com", "Check your payout dashboard.")
    else:
        draft.assert_not_called()
        assert review.value["ai_response"] is None
        assert review.value["reasons"] == [
            f"Retrieved evidence requires review: {status}"
        ]

    if status == "partial":
        assert review.value["relevance_reasoning"] == REASON


def test_async_retrieval_validates_citations_and_forwards_config(monkeypatch):
    embeddings = Mock(aembed_query=AsyncMock(return_value=[0.1]))
    monkeypatch.setattr(retrieval, "OpenAIEmbeddings", lambda **kwargs: embeddings)
    repository = Mock(search_knowledge=AsyncMock(return_value=ROWS))
    scoring = Mock(
        ainvoke=AsyncMock(
            return_value={
                "parsed": {
                    "score": 100,
                    "reasoning": REASON,
                    "evidence_status": "sufficient",
                    "cited_chunk_ids": [99],
                }
            }
        )
    )
    monkeypatch.setattr(retrieval, "relevance_model", lambda: scoring)
    state = {"ticket": Ticket(raw_text="Payout timing?", email="a@example.com")}
    config = {"configurable": {"thread_id": "evidence-ticket"}}

    result = asyncio.run(retrieval.ascore_relevance(state, repository, config))

    assert result["evidence_status"] == "invalid"
    assert retrieval.route_after_relevance(result) == "human_review_checkpoint"
    scoring.ainvoke.assert_awaited_once()
    assert scoring.ainvoke.call_args.kwargs["config"] == config

from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from graph.contracts.state import Ticket
from graph.nodes import drafting, retrieval


@pytest.mark.parametrize("body", ["", "  ", ["text block"]])
def test_generation_rejects_invalid_body(monkeypatch, body):
    llm = Mock()
    llm.invoke.return_value.content = body
    monkeypatch.setattr(drafting, "ChatOpenAI", Mock(return_value=llm))
    result = drafting.generate_email(
        {"ticket": Ticket(raw_text="Help", email="a@example.com")}
    )

    assert result["draft_issue"]
    assert result["draft_response"] is None


@pytest.mark.parametrize("query", ["", " ORIGINAL   QUERY ", ["invalid"]])
def test_rewrite_validation(monkeypatch, query):
    llm = Mock()
    llm.invoke.return_value.content = query
    monkeypatch.setattr(retrieval, "ChatOpenAI", Mock(return_value=llm))
    result = retrieval.rewrite_query(
        {"content": "original query", "previous_queries": ["original query"]}
    )

    assert result["rewrite_issue"]


def test_rewrite_history(monkeypatch):
    llm = Mock()
    llm.invoke.return_value.content = "payout eligibility"
    monkeypatch.setattr(retrieval, "ChatOpenAI", Mock(return_value=llm))
    result = retrieval.rewrite_query(
        {"content": "original", "previous_queries": ["original"], "retry_count": 0}
    )
    assert result["previous_queries"] == ["original", "payout eligibility"]
    assert result["retry_count"] == 1
    assert llm.invoke.call_args.args[0][0].type == "system"


def test_empty_knowledge_skips_scoring_model(monkeypatch):
    session = Mock()
    session.connection.return_value.execute.return_value.fetchall.return_value = []
    monkeypatch.setattr(
        retrieval.document_repository,
        "Session",
        Mock(
            return_value=Mock(
                __enter__=Mock(return_value=session), __exit__=Mock(return_value=False)
            )
        ),
    )
    embeddings = Mock()
    embeddings.embed_query.return_value = [0.1] * 1536
    monkeypatch.setattr(retrieval, "OpenAIEmbeddings", Mock(return_value=embeddings))
    chat = Mock()
    monkeypatch.setattr(retrieval, "ChatOpenAI", chat)
    result = retrieval.score_relevance(
        {"ticket": Ticket(raw_text="question", email="a@example.com")}
    )
    assert result["relevance_score"] == 0
    assert result["evidence_status"] == "empty"
    assert result["knowledge"] == result["document_references"] == []
    chat.assert_not_called()


@pytest.mark.parametrize("score", [-1, 101])
def test_score_bounds(score):
    with pytest.raises(ValidationError):
        retrieval.RelevanceScore(
            score=score,
            reasoning="evidence",
            evidence_status="sufficient",
            cited_chunk_ids=[7],
        )

from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from langgraph.types import Command

from errors import register_error_handlers
from graph import graph as module
from graph.nodes import drafting, retrieval
from routers.tickets import router


def test_todo_routes_to_review(setup_graph, monkeypatch):
    graph, config, initial, ticket_repository, sender, draft = setup_graph(urgent=False)
    monkeypatch.setattr(module, "generate_email", drafting.generate_email)
    llm = Mock()
    llm.invoke.return_value.content = "Reply {{TODO: amount}}"
    monkeypatch.setattr(drafting, "ChatOpenAI", Mock(return_value=llm))
    graph = module.build_graph(graph.checkpointer, ticket_repository, sender)
    result = graph.invoke(initial, config)
    assert result["__interrupt__"][0].value["kind"] == "review"
    assert result["draft_issue"] == "unresolved_todo"
    sender.assert_not_called()
    result = graph.invoke(
        Command(resume={"decision": "edit", "edited_body": "Corrected reply"}), config
    )
    assert result["final_body"] == "Corrected reply"
    sender.assert_called_once()


def test_invalid_rewrite_routes_to_review(setup_graph, monkeypatch):
    graph, config, initial, ticket_repository, sender, draft = setup_graph(relevance=0)
    monkeypatch.setattr(module, "rewrite_query", retrieval.rewrite_query)
    llm = Mock()
    llm.invoke.return_value.content = initial["content"]
    monkeypatch.setattr(retrieval, "ChatOpenAI", Mock(return_value=llm))
    graph = module.build_graph(graph.checkpointer, ticket_repository, sender)
    result = graph.invoke(initial, config)
    assert result["__interrupt__"][0].value["kind"] == "review"
    assert result["retry_count"] == 1
    assert result["rewrite_issue"] == "duplicate"
    assert not any("exhaust" in reason for reason in result["review_reasons"])
    llm.invoke.assert_called_once()
    sender.assert_not_called()


def test_stale_id_and_missing_id(setup_graph):
    graph, config, initial, ticket_repository, sender, draft = setup_graph()
    graph.invoke(initial, config)
    app = FastAPI()
    register_error_handlers(app)
    app.state.graph, app.state.ticket_repository = graph, ticket_repository
    app.include_router(router)

    with TestClient(app) as client:
        endpoint = "/tickets/ticket-1/resume"
        old_id = client.get("/tickets/ticket-1/pending").json()["interrupt_id"]
        assert (
            client.post(
                endpoint, json={"kind": "review", "review": {"decision": "approve"}}
            ).status_code
            == 422
        )
        response = client.post(
            endpoint,
            json={
                "kind": "review",
                "interrupt_id": old_id,
                "review": {"decision": "regenerate", "reviewer_notes": "Clarify"},
            },
        )
        assert response.status_code == 200
        new_id = response.json()["interrupt_id"]
        assert new_id != old_id
        assert (
            client.post(
                endpoint,
                json={
                    "kind": "review",
                    "interrupt_id": old_id,
                    "review": {"decision": "approve"},
                },
            ).status_code
            == 409
        )
        sender.assert_not_called()
        assert (
            client.post(
                endpoint,
                json={
                    "kind": "review",
                    "interrupt_id": new_id,
                    "review": {"decision": "approve"},
                },
            ).status_code
            == 200
        )
        sender.assert_called_once()

from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from helpers import FakeTicketRepository, post_resume
from langgraph.types import Command

from errors import register_error_handlers
from graph.contracts.state import Ticket
from graph.nodes.handling import send_email
from routers.tickets import router


@pytest.mark.parametrize("decision", ["approve", "edit", "reject"])
def test_review_branches(setup_graph, decision):
    graph, config, initial, ticket_repository, sender, draft = setup_graph()
    assert graph.invoke(initial, config)["__interrupt__"]
    value = {"decision": decision}

    if decision == "edit":
        value["edited_body"] = "changed"

    result = graph.invoke(Command(resume=value), config)
    assert draft.call_count == 1
    assert sender.call_count == (0 if decision == "reject" else 1)
    assert (
        result["outcome"]
        == {"approve": "approved", "edit": "edited", "reject": None}[decision]
    )

    if decision == "reject":
        assert result["__interrupt__"][0].value["kind"] == "admin_compose"
        assert "ticket-1" not in ticket_repository.outcomes
    else:
        assert "ticket-1" in ticket_repository.outcomes

    if decision == "edit":
        assert result["final_body"] == "changed"


def test_auto_and_out_of_scope(setup_graph):
    for in_scope in [True, False]:
        graph, config, initial, ticket_repository, sender, draft = setup_graph(
            urgent=False, in_scope=in_scope
        )
        result = graph.invoke(initial, config)
        assert result["outcome"] == ("auto_sent" if in_scope else "out_of_scope")
        assert sender.call_count == int(in_scope)


def test_regeneration_cap_and_purity(setup_graph):
    graph, config, initial, ticket_repository, sender, draft = setup_graph()
    graph.invoke(initial, config)

    for count in [1, 2]:
        result = graph.invoke(
            Command(resume={"decision": "regenerate", "reviewer_notes": "clarify"}),
            config,
        )
        assert result["__interrupt__"]
        assert result["regenerate_count"] == count
        assert draft.call_count == count + 1
        assert result["retry_count"] == 0
        assert sender.call_count == 0

    result = graph.invoke(
        Command(resume={"decision": "regenerate", "reviewer_notes": "again"}), config
    )
    assert result["handoff_reason"] == "regenerate cap reached"
    assert result["__interrupt__"][0].value["kind"] == "admin_compose"
    assert not ticket_repository.outcomes
    assert draft.call_count == 3


def test_regenerate_then_approve(setup_graph):
    graph, config, initial, ticket_repository, sender, draft = setup_graph()
    graph.invoke(initial, config)
    graph.invoke(
        Command(resume={"decision": "regenerate", "reviewer_notes": "clarify"}), config
    )
    result = graph.invoke(Command(resume={"decision": "approve"}), config)
    assert result["outcome"] == "regenerated_then_sent"
    assert draft.call_count == 2
    assert sender.call_count == 1


def test_idempotency_and_guard():
    ticket_repository, sender = FakeTicketRepository(), Mock()
    state = {
        "ticket": Ticket(ticket_id="one", raw_text="hi", email="a@example.com"),
        "draft_response": "hello",
    }
    send_email(state, ticket_repository, sender)
    send_email(state, ticket_repository, sender)
    assert sender.call_count == 1
    state["draft_response"] = "hello {{TODO: amount}}"

    with pytest.raises(ValueError, match="TODO"):
        send_email(state, ticket_repository, sender)

    assert sender.call_count == 1


def test_api(setup_graph):
    graph, config, initial, ticket_repository, sender, draft = setup_graph()
    graph.invoke(initial, config)
    app = FastAPI()
    register_error_handlers(app)
    app.state.graph, app.state.ticket_repository = graph, ticket_repository
    app.include_router(router)

    with TestClient(app) as client:
        assert client.get("/tickets/ticket-1/pending").json()["kind"] == "review"
        assert client.get("/tickets/unknown/pending").status_code == 404
        assert (
            post_resume(
                client,
                "/tickets/ticket-1/resume",
                json={"kind": "review", "review": {"decision": "edit"}},
            ).status_code
            == 422
        )
        result = post_resume(
            client,
            "/tickets/ticket-1/resume",
            json={"kind": "review", "review": {"decision": "approve"}},
        )
        assert result.status_code == 200, result.text
        assert client.get("/tickets/ticket-1/pending").status_code == 409
        assert (
            post_resume(
                client,
                "/tickets/ticket-1/resume",
                json={"kind": "review", "review": {"decision": "approve"}},
            ).status_code
            == 409
        )


def test_no_draft_approval(setup_graph):
    graph, config, initial, ticket_repository, sender, draft = setup_graph(relevance=0)
    graph.invoke(initial, config)

    with pytest.raises(ValueError, match="without a draft"):
        graph.invoke(Command(resume={"decision": "approve"}), config)

    assert sender.call_count == 0
    assert draft.call_count == 0


def test_invalid_resume_inside_node(setup_graph):
    graph, config, initial, ticket_repository, sender, draft = setup_graph()
    graph.invoke(initial, config)

    with pytest.raises(ValueError):
        graph.invoke(Command(resume={"decision": "edit", "edited_body": "   "}), config)

    assert sender.call_count == 0
    assert draft.call_count == 1


def test_ambiguous_delivery_is_not_retried():
    ticket_repository = FakeTicketRepository()
    sender = Mock(side_effect=TimeoutError("SMTP acknowledgement lost"))
    state = {
        "ticket": Ticket(ticket_id="one", raw_text="hi", email="a@example.com"),
        "draft_response": "hello",
    }

    with pytest.raises(TimeoutError):
        send_email(state, ticket_repository, sender)

    with pytest.raises(RuntimeError, match="reconciliation"):
        send_email(state, ticket_repository, sender)

    assert sender.call_count == 1


def test_kind_mismatch(setup_graph):
    from types import SimpleNamespace

    graph, config, initial, ticket_repository, sender, draft = setup_graph()
    graph.invoke(initial, config)
    app = FastAPI()
    register_error_handlers(app)
    app.state.ticket_repository = ticket_repository
    snapshot = graph.get_state(config)
    task = SimpleNamespace(
        interrupts=[
            SimpleNamespace(id="test-interrupt", value={"kind": "admin_compose"})
        ]
    )
    app.state.graph = SimpleNamespace(
        aget_state=AsyncMock(
            return_value=SimpleNamespace(values=snapshot.values, tasks=[task])
        )
    )
    app.include_router(router)

    with TestClient(app) as client:
        response = post_resume(
            client,
            "/tickets/ticket-1/resume",
            json={"kind": "review", "review": {"decision": "approve"}},
        )
        assert response.status_code == 409


def test_legacy_edit_endpoint(setup_graph):
    graph, config, initial, ticket_repository, sender, draft = setup_graph()
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)

    with TestClient(app) as client:
        assert (
            client.post(
                "/tickets/ticket-1/review", json={"action": "edited"}
            ).status_code
            == 410
        )

    sender.assert_not_called()


def test_generation_prompt_contains_notes_and_previous_draft(monkeypatch):
    from graph.nodes import drafting

    llm = Mock()
    llm.invoke.return_value.content = "revised"
    monkeypatch.setattr(drafting, "ChatOpenAI", Mock(return_value=llm))
    result = drafting.generate_email(
        {
            "ticket": Ticket(ticket_id="one", raw_text="help", email="a@example.com"),
            "reviewer_notes": "Explain expiry",
            "previous_draft": "original answer",
            "original_draft": "first answer",
            "retry_count": 2,
        }
    )
    prompt = "\n".join(message.content for message in llm.invoke.call_args.args[0])
    assert "Explain expiry" in prompt
    assert "original answer" in prompt
    assert result["original_draft"] == "first answer"
    assert "retry_count" not in result


def test_review_payload_references_and_wait(setup_graph):
    graph, config, initial, ticket_repository, sender, draft = setup_graph()
    result = graph.invoke(initial, config)
    payload = result["__interrupt__"][0].value
    assert payload["ticket_id"] == "ticket-1"
    assert payload["reasons"]
    assert "references" in payload
    graph.invoke(Command(resume={"decision": "approve"}), config)
    assert ticket_repository.outcomes["ticket-1"]["review_wait_seconds"] >= 0
    assert ticket_repository.outcomes["ticket-1"]["similarity"] == 1.0

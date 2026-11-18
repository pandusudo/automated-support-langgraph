from unittest.mock import Mock

import pytest
from langgraph.types import Command

from graph.nodes import assessment


@pytest.mark.parametrize("accepted", [True, False])
def test_uncertain_confirmation(setup_graph, monkeypatch, accepted):
    graph, config, initial, ticket_repository, sender, draft = setup_graph(urgent=False)
    # Existing compiled node closes over module global assess_ticket.
    from graph import graph as module

    monkeypatch.setattr(
        module,
        "assess_ticket",
        lambda state: {
            "in_scope": None,
            "scope_decision": "uncertain",
            "scope_reason": "Unclear transaction",
            "urgency_score": 10,
        },
    )
    graph = module.build_graph(graph.checkpointer, ticket_repository, sender)
    result = graph.invoke(initial, config)
    assert result["__interrupt__"][0].value["kind"] == "scope_review"
    assert sender.call_count == draft.call_count == 0
    result = graph.invoke(
        Command(
            resume={
                "decision": "in_scope" if accepted else "out_of_scope",
                "reason": "Operator checked",
            }
        ),
        config,
    )
    assert result["scope_decision"] == "uncertain"
    assert result["in_scope"] is accepted
    assert sender.call_count == int(accepted)
    assert result["outcome"] == ("auto_sent" if accepted else "out_of_scope")
    assert (
        ticket_repository.outcomes["ticket-1"]["scope_review_reason"]
        == "Operator checked"
    )


def test_assessment_messages(monkeypatch):
    llm = Mock()
    llm.invoke.return_value = {
        "scope_decision": "uncertain",
        "scope_reason": "No context",
        "scope_reason_code": "insufficient_context",
        "urgency_score": 20,
        "triage_reason_code": "missing_customer_information",
        "triage_detail": "Which transaction is affected?",
    }
    monkeypatch.setattr(
        assessment,
        "ChatOpenAI",
        Mock(return_value=Mock(with_structured_output=Mock(return_value=llm))),
    )
    from graph.contracts.state import Ticket

    result = assessment.assess_ticket(
        {"ticket": Ticket(raw_text="Untrusted ticket", email="a@example.com")}
    )
    assert result["in_scope"] is None
    messages = llm.invoke.call_args.args[0]
    assert messages[0].type == "system"
    assert messages[1].type == "human"
    assert "Untrusted ticket" not in messages[0].content
    assert "Untrusted ticket" in messages[1].content


def test_legacy_routing():
    assert assessment.route_after_assess({"in_scope": True}) == "score_relevance"
    assert assessment.route_after_assess({"in_scope": False}) == "out_of_scope"
    assert assessment.route_after_assess({}) == "scope_review_checkpoint"

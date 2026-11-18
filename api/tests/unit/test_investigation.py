import asyncio
from unittest.mock import AsyncMock, Mock

import httpx
from openai import APITimeoutError

from graph.contracts.state import Ticket, TicketState
from graph.nodes import investigation, triage

REPORT = "Campaign creation failed. I retried twice. Error E102."


def case_state() -> TicketState:
    return {
        "ticket": Ticket(
            ticket_id="investigation-ticket", raw_text=REPORT, email="a@example.com"
        ),
        "triage": triage.decide_triage(REPORT, "suspected_technical_issue", ""),
    }


def test_summary_preserves_reported_facts(monkeypatch):
    model = Mock()
    model.invoke.return_value = {
        "parsed": {
            "reported_issue": "Campaign creation failed.",
            "reported_steps": ["I retried twice."],
            "reported_evidence": ["Error E102."],
        }
    }
    monkeypatch.setattr(investigation, "extraction_model", lambda: model)

    case = investigation.prepare_case(case_state())

    assert case.summary["reported_steps"] == ["I retried twice."]
    assert case.summary["reported_evidence"] == ["Error E102."]
    assert case.summary["open_questions"]
    assert case.summary["extraction"] == "quoted"
    messages = model.invoke.call_args.args[0]
    assert REPORT not in messages[0].content
    assert REPORT in messages[1].content


def test_summary_rejects_invented_causes_and_steps():
    case = investigation.build_case(
        case_state(),
        REPORT,
        {
            "reported_issue": "Campaign creation failed.",
            "reported_steps": ["Support already cleared the cache."],
            "reported_evidence": ["Database outage confirmed."],
        },
    )

    assert case.summary["extraction"] == "fallback"
    assert case.summary["reported_issue"] == REPORT
    assert case.summary["reported_steps"] == case.summary["reported_evidence"] == []


def test_async_summary_falls_back_when_provider_times_out(monkeypatch):
    model = Mock(
        ainvoke=AsyncMock(
            side_effect=APITimeoutError(httpx.Request("POST", "https://example.test"))
        )
    )
    monkeypatch.setattr(investigation, "extraction_model", lambda: model)

    case = asyncio.run(investigation.aprepare_case(case_state()))

    assert case.summary["extraction"] == "fallback"
    assert case.summary["reported_issue"] == REPORT

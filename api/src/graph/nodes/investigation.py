"""Extract reported facts and prepare a case for investigation."""

import json

from langchain_core.exceptions import OutputParserException
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_openai import ChatOpenAI
from openai import OpenAIError
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from config.settings import settings
from graph.contracts.state import TicketState
from graph.prompts import INVESTIGATION_SYSTEM
from models.investigations import InvestigationCase

MAX_REPORT_LENGTH = 8_000


def acknowledgment_body(ticket_id: str) -> str:
    return (
        "Thanks for contacting support. We’ve received your report and queued it "
        f"for investigation. Your reference is {ticket_id}."
    )


class ReportExtract(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    reported_issue: str = Field(min_length=1, max_length=500)
    reported_steps: list[str] = Field(max_length=5)
    reported_evidence: list[str] = Field(max_length=5)


def extract_messages(report: str) -> list[SystemMessage | HumanMessage]:
    return [
        SystemMessage(content=INVESTIGATION_SYSTEM),
        HumanMessage(content=json.dumps({"customer_report": report})),
    ]


def extraction_model():
    return ChatOpenAI(
        model=settings.assessment_model,
        api_key=settings.openai_api_key.get_secret_value() or None,
        temperature=0,
        timeout=10,
        max_retries=0,
    ).with_structured_output(ReportExtract, include_raw=True)


def build_case(
    state: TicketState, report: str, extraction: object
) -> InvestigationCase:
    result = None

    try:
        candidate = ReportExtract.model_validate(extraction)
    except ValidationError:
        pass
    else:
        excerpts = [
            candidate.reported_issue,
            *candidate.reported_steps,
            *candidate.reported_evidence,
        ]

        if all(
            excerpt and len(excerpt) <= 500 and excerpt in report
            for excerpt in excerpts
        ):
            result = candidate

    triage = state["triage"]
    security = triage["action"] == "security_investigation_candidate"
    summary = (
        result.model_dump()
        if result is not None
        else {
            "reported_issue": report[:500].strip(),
            "reported_steps": [],
            "reported_evidence": [],
        }
    )
    summary["extraction"] = "quoted" if result is not None else "fallback"
    summary["open_questions"] = (
        ["Which activity was unexpected, and when did it occur?"]
        if security
        else ["What steps reproduce the issue, and what result was expected?"]
    )

    return InvestigationCase(
        ticket_id=state["ticket"].ticket_id,
        destination="security" if security else "support",
        reason_code=triage["reason_code"],
        summary=summary,
        opened_revision=state.get("conversation_revision") or 0,
    )


def prepare_case(state: TicketState) -> InvestigationCase:
    report = state["ticket"].raw_text[:MAX_REPORT_LENGTH]
    parsed = None

    try:
        parsed = extraction_model().invoke(extract_messages(report))["parsed"]
    except (OpenAIError, OutputParserException, ValidationError):
        pass  # Persist the original report excerpt as the fallback.

    return build_case(state, report, parsed)


async def aprepare_case(
    state: TicketState, config: RunnableConfig | None = None
) -> InvestigationCase:
    report = state["ticket"].raw_text[:MAX_REPORT_LENGTH]
    parsed = None

    try:
        response = await extraction_model().ainvoke(
            extract_messages(report), config=config
        )
        parsed = response["parsed"]
    except (OpenAIError, OutputParserException, ValidationError):
        pass  # Persist the original report excerpt as the fallback.

    return build_case(state, report, parsed)

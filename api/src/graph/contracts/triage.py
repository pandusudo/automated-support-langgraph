from typing import Literal, TypedDict

TriageReason = Literal[
    "routine",
    "sensitive_operation",
    "security_report",
    "suspected_technical_issue",
    "missing_customer_information",
]

TriageAction = Literal[
    "evaluate_knowledge",
    "human_review",
    "security_investigation_candidate",
    "investigation_candidate",
    "clarification_candidate",
]


class TriageDecision(TypedDict):
    action: TriageAction
    reason_code: TriageReason
    detail: str

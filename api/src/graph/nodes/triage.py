import re
import unicodedata

from graph.contracts.triage import TriageAction, TriageDecision, TriageReason

ACTIONS: dict[TriageReason, TriageAction] = {
    "routine": "evaluate_knowledge",
    "sensitive_operation": "human_review",
    "security_report": "security_investigation_candidate",
    "suspected_technical_issue": "investigation_candidate",
    "missing_customer_information": "clarification_candidate",
}

# Direct signals in English. The model can flag phrasing outside
# these patterns. Retrieved documents never participate in this decision.
SECURITY_REPORT = re.compile(
    r"\b(?:unauthori[sz]ed (?:access|login|change|transaction|payment|withdrawal)"
    r"|account (?:was |has been )?(?:hacked|compromised)"
    r"|card (?:was )?stolen"
    r"|without (?:my )?(?:permission|consent|authori[sz]ation)"
    r"|i (?:did not|didn't|never) (?:authori[sz]ed?|make|made|changed?|request(?:ed)?)"
    r"|data breach)\b"
)

SENSITIVE_OPERATION = re.compile(
    r"\b(?:change|update|replace|add|remove|grant|revoke|reset|delete)\b[^.!?]{0,55}"
    r"\b(?:bank account|bank details|payout account|payment method|billing details"
    r"|admin access|permissions?|password|mfa|2fa|account owner|personal data)\b"
    r"|\b(?:refund (?:me|my|this|the)|(?:issue|process|request) (?:me )?a refund"
    r"|(?:charge|debit) (?:my|this|the) (?:card|account)|(?:process|cancel) (?:my|this|the) payment)\b"
    r"|\b(?:send|share|disclose|reveal)\b[^.!?]{0,40}"
    r"\b(?:password|api key|recovery code|card number|personal data)\b"
)


def decide_triage(
    content: str, suggested_reason: TriageReason, detail: str
) -> TriageDecision:
    text = " ".join(unicodedata.normalize("NFKC", content).casefold().split())

    if SECURITY_REPORT.search(text):
        reason: TriageReason = "security_report"
        detail = (
            "The message contains a possible unauthorized activity or security report."
        )
    elif suggested_reason == "security_report":
        reason = suggested_reason
    elif SENSITIVE_OPERATION.search(text):
        reason = "sensitive_operation"
        detail = (
            "The message requests a potentially sensitive account or payment action."
        )
    else:
        reason = suggested_reason

    return {"action": ACTIONS[reason], "reason_code": reason, "detail": detail}

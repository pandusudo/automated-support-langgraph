"""Operator-approved FAQ answers for autonomous email delivery."""

from pydantic import BaseModel, ConfigDict, Field, model_validator


def normalize_faq_text(text: str) -> str:
    return " ".join(text.casefold().split())


class ApprovedFAQ(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    questions: list[str] = Field(min_length=1)
    answer: str = Field(min_length=1, max_length=8000)
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def validate_questions(self) -> "ApprovedFAQ":
        if any(not normalize_faq_text(question) for question in self.questions):
            raise ValueError("Approved FAQ questions must not be blank")

        return self

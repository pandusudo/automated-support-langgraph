from pydantic import Field, SecretStr, ValidationError, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from config.auto_reply import ApprovedFAQ, normalize_faq_text


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    database_url: SecretStr = Field(min_length=1)
    openai_api_key: SecretStr = SecretStr("")

    company_name: str = Field(default="GiveKind", min_length=1)
    company_description: str = Field(
        default="A fundraising platform for campaigns, donations, payouts, and account management.",
        min_length=1,
    )
    support_topics: list[str] = Field(
        default_factory=lambda: [
            "campaigns",
            "donations",
            "payouts",
            "account settings",
        ],
        min_length=1,
    )

    @field_validator("company_name", "company_description")
    @classmethod
    def validate_business_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Business profile must not be blank")

        return value.strip()

    @field_validator("support_topics")
    @classmethod
    def validate_topics(cls, value: list[str]) -> list[str]:
        if not value or any(not topic.strip() for topic in value):
            raise ValueError("Support topics must contain nonempty entries")

        return [topic.strip() for topic in value]

    postgres_pooler_enabled: bool = False
    chunk_max_tokens: int = Field(default=512, ge=8)
    chunk_overlap_tokens: int = Field(default=64, ge=0)

    @field_validator("chunk_overlap_tokens")
    @classmethod
    def validate_overlap(cls, value: int, info: ValidationInfo) -> int:
        if value >= info.data.get("chunk_max_tokens", 512):
            raise ValueError("Overlap must be smaller than chunk_max_tokens")

        return value

    assessment_model: str = Field(default="gpt-4o-mini", min_length=1)
    relevance_model: str = Field(default="gpt-4o-mini", min_length=1)
    rewrite_model: str = Field(default="gpt-4o-mini", min_length=1)
    draft_model: str = Field(default="gpt-4o-mini", min_length=1)
    auto_reply_enabled: bool = False
    auto_reply_faqs: list[ApprovedFAQ] = Field(default_factory=list)

    @field_validator("auto_reply_faqs")
    @classmethod
    def validate_auto_reply_faqs(cls, value: list[ApprovedFAQ]) -> list[ApprovedFAQ]:
        questions = [
            normalize_faq_text(question)
            for entry in value
            for question in entry.questions
        ]

        if len(questions) != len(set(questions)):
            raise ValueError("Approved FAQ questions must be unique")

        return value

    @field_validator(
        "assessment_model", "relevance_model", "rewrite_model", "draft_model"
    )
    @classmethod
    def validate_model(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Model must not be blank")

        return value.strip()

    email_webhook_token: SecretStr = SecretStr("")
    celery_broker_url: SecretStr = SecretStr("redis://localhost:6380/0")
    celery_worker_concurrency: int = Field(default=4, ge=1, le=32)
    worker_db_pool_size: int = Field(default=2, ge=2, le=10)
    worker_checkpoint_pool_size: int = Field(default=2, ge=1, le=10)

    max_regenerate: int = 2
    admin_draft_model: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_from: str = ""
    smtp_starttls: bool = True


def load_settings() -> Settings:
    try:
        return Settings()  # type: ignore[call-arg]
    except ValidationError as error:
        # Do not print the exception, its JSON, or its input dictionary.
        fields = sorted(
            {
                str(item["loc"][0]).upper()
                for item in error.errors(include_input=False, include_url=False)
                if item["loc"] and item["loc"][0] in Settings.model_fields
            }
        )
        message = "Invalid application configuration: " + ", ".join(fields)
    # Raise outside the handler so validation frames and raw inputs aren't in
    # the displayed traceback, including FastAPI CLI's rich exception renderer.

    raise RuntimeError(
        message + ". Set these values in api/.env or the environment; see .env.example."
    ) from None


settings = load_settings()

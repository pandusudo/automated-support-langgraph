import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from config.settings import Settings

FAKE_KEY = "test-openai-secret-canary"
FAKE_PASSWORD = "test-smtp-secret-canary"
FAKE_DB = "postgresql://user:test-db-secret-canary@localhost/test"


def test_credentials_are_redacted():
    config = Settings(
        _env_file=None,
        database_url=FAKE_DB,
        openai_api_key=FAKE_KEY,
        smtp_password=FAKE_PASSWORD,
    )

    for rendered in [
        str(config),
        repr(config),
        config.model_dump_json(),
        repr(config.model_dump()),
    ]:
        for secret in [FAKE_KEY, FAKE_PASSWORD, FAKE_DB]:
            assert secret not in rendered

    assert config.openai_api_key.get_secret_value() == FAKE_KEY
    assert config.smtp_password.get_secret_value() == FAKE_PASSWORD
    assert config.database_url.get_secret_value() == FAKE_DB


def test_validation_error_hides_input():
    with pytest.raises(ValidationError) as caught:
        Settings(
            _env_file=None,
            database_url=FAKE_DB,
            openai_api_key=FAKE_KEY,
            smtp_password=FAKE_PASSWORD,
            smtp_port="invalid",
        )

    rendered = str(caught.value)
    assert "smtp_port" in rendered
    assert FAKE_KEY not in rendered
    assert FAKE_PASSWORD not in rendered
    assert FAKE_DB not in rendered
    assert "input_value" not in rendered


@pytest.mark.parametrize("invalid_field", ["missing_database", "smtp_port"])
def test_startup_failure_does_not_expose_secrets(tmp_path, invalid_field):
    content = f"OPENAI_API_KEY={FAKE_KEY}\nSMTP_PASSWORD={FAKE_PASSWORD}\n"

    if invalid_field == "smtp_port":
        content += f"DATABASE_URL={FAKE_DB}\nSMTP_PORT=not-a-port\n"

    (tmp_path / ".env").write_text(content)
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() not in {name.upper() for name in Settings.model_fields}
    }
    env["PYTHONPATH"] = str(Path("src").resolve())
    result = subprocess.run(
        [sys.executable, "-c", "import config.settings"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert (
        "DATABASE_URL" if invalid_field == "missing_database" else "SMTP_PORT"
    ) in output
    assert "Invalid application configuration" in output

    for secret in [FAKE_KEY, FAKE_PASSWORD, FAKE_DB]:
        assert secret not in output

    assert "input_value" not in output


def test_fastapi_cli_failure_hides_secret_inputs(tmp_path):
    (tmp_path / ".env").write_text(
        f"OPENAI_API_KEY={FAKE_KEY}\nSMTP_PASSWORD={FAKE_PASSWORD}\n"
    )
    app_path = tmp_path / "app.py"
    app_path.write_text(
        "from config.settings import settings\nfrom fastapi import FastAPI\napp = FastAPI()\n"
    )
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() not in {name.upper() for name in Settings.model_fields}
    }
    env["PYTHONPATH"] = str(Path("src").resolve())
    env["TYPER_STANDARD_TRACEBACK"] = "1"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from fastapi_cli.cli import main; main()",
            "dev",
            str(app_path),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert "Invalid application configuration: DATABASE_URL" in output
    assert FAKE_KEY not in output
    assert FAKE_PASSWORD not in output
    assert "input_value" not in output


def test_workflow_models_are_configurable_from_environment(monkeypatch):
    values = {
        "ASSESSMENT_MODEL": "assessment-test",
        "RELEVANCE_MODEL": "relevance-test",
        "REWRITE_MODEL": "rewrite-test",
        "DRAFT_MODEL": "draft-test",
    }

    for key, value in values.items():
        monkeypatch.setenv(key, value)

    config = Settings(_env_file=None, database_url=FAKE_DB)

    for key, value in values.items():
        assert getattr(config, key.lower()) == value


@pytest.mark.parametrize(
    "field", ["assessment_model", "relevance_model", "rewrite_model", "draft_model"]
)
def test_workflow_model_rejects_blank(field):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url=FAKE_DB, **{field: "   "})


@pytest.mark.parametrize(
    "field,value",
    [
        ("celery_worker_concurrency", 0),
        ("celery_worker_concurrency", 33),
        ("worker_db_pool_size", 1),
        ("worker_checkpoint_pool_size", 0),
    ],
)
def test_worker_capacity_rejects_invalid_limits(field, value):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url=FAKE_DB, **{field: value})


def test_worker_capacity_is_configurable(monkeypatch):
    from config.settings import settings
    from jobs.celery_app import create_celery_app

    monkeypatch.setenv("CELERY_WORKER_CONCURRENCY", "2")
    config = Settings(_env_file=None, database_url=FAKE_DB)
    monkeypatch.setattr(
        settings, "celery_worker_concurrency", config.celery_worker_concurrency
    )
    app = create_celery_app()

    try:
        assert app.conf.worker_concurrency == 2
        assert app.conf.worker_prefetch_multiplier == 1
    finally:
        app.close()

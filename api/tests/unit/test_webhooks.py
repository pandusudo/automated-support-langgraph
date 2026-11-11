import asyncio
from unittest.mock import AsyncMock

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from config.settings import settings
from errors import register_error_handlers
from routers.webhooks import router

PAYLOAD = {
    "event_id": "email-001",
    "sender": "customer@example.com",
    "subject": "Help",
    "body": "Cannot log in",
}
AUTH = {"Authorization": "Bearer test-webhook-token"}


def application(monkeypatch):
    monkeypatch.setattr(
        settings, "email_webhook_token", SecretStr("test-webhook-token")
    )
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    repo = AsyncMock()
    repo.accept.return_value = repo.get.return_value = {
        **PAYLOAD,
        "ticket_id": "ticket-1",
        "status": "queued",
        "payload_hash": "private",
    }
    app.state.email_event_repository = repo

    return app, repo


def test_webhook_requires_auth_and_configuration(monkeypatch):
    app, repo = application(monkeypatch)

    with TestClient(app) as client:
        for headers in ({}, {"Authorization": "Bearer incorrect"}):
            assert (
                client.post(
                    "/webhooks/email", json=PAYLOAD, headers=headers
                ).status_code
                == 401
            )
            assert (
                client.get("/webhooks/email/email-001", headers=headers).status_code
                == 401
            )

        monkeypatch.setattr(settings, "email_webhook_token", SecretStr(""))
        assert (
            client.post("/webhooks/email", json=PAYLOAD, headers=AUTH).status_code
            == 503
        )

    repo.accept.assert_not_called()


def test_accept_and_status_expose_only_safe_fields(monkeypatch):
    app, repo = application(monkeypatch)

    with TestClient(app) as client:
        accepted = client.post("/webhooks/email", json=PAYLOAD, headers=AUTH)
        assert accepted.status_code == 202
        assert set(accepted.json()) == {"event_id", "ticket_id", "status", "status_url"}
        status = client.get(accepted.json()["status_url"], headers=AUTH)
        assert status.json() == accepted.json()

        for update in (
            {"body": "  "},
            {"sender": "invalid"},
            {"event_id": "../private"},
            {"unexpected": True},
        ):
            assert (
                client.post(
                    "/webhooks/email", json={**PAYLOAD, **update}, headers=AUTH
                ).status_code
                == 422
            )


def test_chunked_size_limit_without_content_length(monkeypatch):
    app, repo = application(monkeypatch)

    async def chunks():
        for _ in range(17):
            yield b"x" * 65536

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            result = await client.post(
                "/webhooks/email",
                content=chunks(),
                headers={**AUTH, "Content-Type": "application/json"},
            )
            assert result.status_code == 413

    asyncio.run(run())
    repo.accept.assert_not_called()


def test_database_failure_returns_retryable_error_without_logging_email(
    monkeypatch, caplog
):
    from sqlalchemy.exc import SQLAlchemyError

    app, repo = application(monkeypatch)
    repo.accept.side_effect = SQLAlchemyError("private-email-body-and-credentials")

    with TestClient(app) as client:
        response = client.post("/webhooks/email", json=PAYLOAD, headers=AUTH)

    assert response.status_code == 503
    assert "private-email" not in response.text
    assert "private-email" not in caplog.text

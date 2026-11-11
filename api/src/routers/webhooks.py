"""Authenticate and cap the request stream before JSON validation."""

import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from config.settings import settings
from repositories.email_events import EmailEventRepository
from schemas.errors import ERROR_RESPONSES
from schemas.webhooks import EmailEventStatus, EmailWebhook
from services import webhooks

bearer = HTTPBearer(auto_error=False)
MAX_BODY = 1024 * 1024


async def require_token(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
):
    expected = settings.email_webhook_token.get_secret_value()

    if not expected.strip():
        raise HTTPException(503, "Email webhook is not configured")

    if credentials is None or not secrets.compare_digest(
        credentials.credentials.encode(), expected.encode()
    ):
        raise HTTPException(
            401, "Invalid webhook credentials", headers={"WWW-Authenticate": "Bearer"}
        )


class EmailWebhookRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def bounded(request: Request):
            await require_token(await bearer(request))

            if request.method == "POST":
                body = bytearray()

                async for part in request.stream():
                    if len(body) + len(part) > MAX_BODY:
                        raise HTTPException(413, "Maximum webhook size is 1 MiB")

                    body.extend(part)

                request._body = bytes(body)

            return await handler(request)

        return bounded


router = APIRouter(
    prefix="/webhooks/email",
    tags=["email webhooks"],
    route_class=EmailWebhookRoute,
    dependencies=[Depends(require_token)],
    responses={**ERROR_RESPONSES, 401: {"description": "Invalid credentials"}},
)


def repository(request: Request) -> EmailEventRepository:
    return request.app.state.email_event_repository


RepositoryDep = Annotated[EmailEventRepository, Depends(repository)]


@router.post("", status_code=202, response_model=EmailEventStatus)
async def accept_email(payload: EmailWebhook, repo: RepositoryDep):
    return await webhooks.accept(repo, payload)


@router.get("/{event_id}", response_model=EmailEventStatus)
async def event_status(event_id: str, repo: RepositoryDep):
    return await webhooks.status(repo, event_id)

"""Inbound email acceptance and safe public status mapping."""

from sqlalchemy.exc import SQLAlchemyError

from repositories.email_events import EmailEventRepository
from schemas.webhooks import EmailEventStatus, EmailWebhook
from services.errors import ApplicationError, ErrorKind


def response(row: dict) -> EmailEventStatus:
    return EmailEventStatus(
        event_id=row["event_id"],
        ticket_id=row["ticket_id"],
        status=row["status"],
        status_url="/webhooks/email/" + row["event_id"],
    )


async def accept(
    repository: EmailEventRepository, payload: EmailWebhook
) -> EmailEventStatus:
    try:
        return response(await repository.accept(payload))
    except SQLAlchemyError:
        raise ApplicationError(
            ErrorKind.UNAVAILABLE, "Email storage unavailable"
        ) from None


async def status(repository: EmailEventRepository, event_id: str) -> EmailEventStatus:
    try:
        return response(await repository.get(event_id))
    except SQLAlchemyError:
        raise ApplicationError(
            ErrorKind.UNAVAILABLE, "Email storage unavailable"
        ) from None

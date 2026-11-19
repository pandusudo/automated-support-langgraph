"""Delivery claims are durable; ambiguous SMTP results require reconciliation."""

import hashlib
import smtplib
import ssl
from email.message import EmailMessage
from functools import partial

from config.settings import settings


def delivery_message_id(key: str) -> str:
    digest = hashlib.sha256(key.encode()).hexdigest()

    return f"<{digest}@support-ticket.local>"


def smtp_send(
    recipient: str,
    body: str,
    *,
    message_id: str | None = None,
    in_reply_to: str | None = None,
) -> None:
    if not settings.smtp_host or not settings.smtp_from:
        raise RuntimeError("Configure SMTP_HOST and SMTP_FROM before sending")

    message = EmailMessage()
    message["From"] = settings.smtp_from
    message["To"] = recipient
    message["Subject"] = "Your support request"

    if message_id is not None:
        message["Message-ID"] = message_id

    if in_reply_to is not None:
        message["In-Reply-To"] = in_reply_to
        message["References"] = in_reply_to

    message.set_content(body)

    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as smtp:
        if settings.smtp_starttls:
            smtp.starttls(context=ssl.create_default_context())

        if settings.smtp_username:
            smtp.login(
                settings.smtp_username, settings.smtp_password.get_secret_value()
            )

        refused = smtp.send_message(message)

        if refused:
            raise RuntimeError("SMTP recipient rejected")


def bind_delivery(sender, key: str, in_reply_to: str | None = None):
    # Keep the two-argument injected sender interface used by callers and tests.
    if sender is smtp_send:
        return partial(
            sender, message_id=delivery_message_id(key), in_reply_to=in_reply_to
        )

    return sender


async def run_sender(sender, recipient: str, body: str) -> None:
    """Keep ownership until a blocking SMTP call finishes, including cancellation."""
    import asyncio

    task = asyncio.create_task(asyncio.to_thread(sender, recipient, body))

    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        # A thread cannot be cancelled. Drain it before releasing the ticket lock.
        try:
            await task
        except Exception:
            pass  # Delivery remains claimed and requires operator reconciliation.

        raise

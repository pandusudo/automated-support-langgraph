"""Delivery claims are durable; ambiguous SMTP results require reconciliation."""

import smtplib
import ssl
from email.message import EmailMessage

from config.settings import settings


def smtp_send(recipient: str, body: str) -> None:
    if not settings.smtp_host or not settings.smtp_from:
        raise RuntimeError("Configure SMTP_HOST and SMTP_FROM before sending")

    message = EmailMessage()
    message["From"] = settings.smtp_from
    message["To"] = recipient
    message["Subject"] = "Your support request"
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

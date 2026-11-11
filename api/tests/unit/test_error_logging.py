import errno
import smtplib

import httpx
from openai import AuthenticationError
from sqlalchemy.exc import OperationalError

from utils.error_logging import error_details


def test_provider_diagnostics_exclude_message_headers_body_and_notes():
    response = httpx.Response(
        401,
        request=httpx.Request(
            "POST",
            "https://example.test",
            headers={"Authorization": "Bearer private-key"},
        ),
    )
    error = AuthenticationError(
        "private-email-body",
        response=response,
        body={"code": "invalid_api_key", "message": "private-prompt"},
    )
    error.__notes__ = [
        "During task with name 'assess_ticket' and id '11111111-1111-1111-1111-111111111111'",
        "private-secret-note",
    ]
    details = error_details(error)
    assert details["error_type"] == "AuthenticationError"
    assert details["status_code"] == 401
    assert details["node"] == "assess_ticket"
    assert details["provider_code"] == "invalid_api_key"
    assert "private-" not in repr(details)


def test_smtp_and_network_codes_without_raw_errors():
    details = error_details(smtplib.SMTPAuthenticationError(535, b"private-password"))
    assert details["smtp_code"] == 535
    assert "private-password" not in repr(details)
    details = error_details(ConnectionRefusedError(errno.ECONNREFUSED, "private-host"))
    assert details["errno"] == errno.ECONNREFUSED
    assert "private-host" not in repr(details)


def test_wrapped_database_diagnostics_do_not_include_sql_or_parameters():
    class DriverError(Exception):
        sqlstate = "28P01"

    error = OperationalError(
        "INSERT private-email",
        {"password": "private-password"},
        DriverError("private-dsn"),
    )
    details = error_details(error)
    assert details["sqlstate"] == "28P01"
    assert "private-" not in repr(details)


def test_traceback_omits_source_and_locals():
    namespace = {}
    from utils.error_logging import SOURCE_ROOT

    code = compile(
        'def failing():\n    secret = "private-password"\n    raise ValueError(secret)\n',
        str(SOURCE_ROOT / "graph/nodes/drafting.py"),
        "exec",
    )
    exec(code, namespace)
    try:
        namespace["failing"]()
    except ValueError as error:
        details = error_details(error)
    assert details["locations"] == ["graph/nodes/drafting.py:3:failing"]
    assert "private-password" not in repr(details)

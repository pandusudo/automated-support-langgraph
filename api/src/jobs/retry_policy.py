"""Conservative retry classification; never inspect or persist raw error messages."""

import asyncio
import errno

from billiard.exceptions import SoftTimeLimitExceeded
from openai import APIConnectionError, APIStatusError, APITimeoutError
from sqlalchemy.exc import DBAPIError

MAX_ATTEMPTS = 3
RETRY_DELAYS = (30, 120)
HEARTBEAT_SECONDS = 15
STALE_SECONDS = 60
LOST_MESSAGE_SECONDS = 1200


def transient(error: BaseException) -> bool:
    if isinstance(
        error,
        (
            asyncio.TimeoutError,
            TimeoutError,
            SoftTimeLimitExceeded,
            APIConnectionError,
            APITimeoutError,
            ConnectionError,
        ),
    ):
        return True

    if isinstance(error, APIStatusError):
        if getattr(error, "code", None) in (
            "insufficient_quota",
            "billing_hard_limit_reached",
            "account_deactivated",
        ):
            return False

        return error.status_code in (408, 409, 429) or error.status_code >= 500

    if isinstance(error, OSError):
        return error.errno in (
            errno.ECONNREFUSED,
            errno.ECONNRESET,
            errno.ETIMEDOUT,
            errno.ENETUNREACH,
            errno.EHOSTUNREACH,
        )

    if isinstance(error, DBAPIError):
        state = getattr(error.orig, "sqlstate", None) or getattr(
            error.orig, "pgcode", None
        )

        return (
            error.connection_invalidated
            or state in ("40001", "40P01", "57P01", "53300")
            or (isinstance(state, str) and state.startswith("08"))
        )

    return False


def retry_delay(attempts: int) -> int:
    return RETRY_DELAYS[min(max(attempts - 1, 0), len(RETRY_DELAYS) - 1)]

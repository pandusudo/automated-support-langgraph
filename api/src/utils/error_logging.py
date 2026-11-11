"""Operational error metadata without exception messages, payloads, or locals."""

import re
import traceback
from pathlib import Path

SOURCE_ROOT = Path(__file__).resolve().parents[1]
SAFE_PROVIDER_CODES = {
    "insufficient_quota",
    "rate_limit_exceeded",
    "model_not_found",
    "invalid_api_key",
    "context_length_exceeded",
    "billing_hard_limit_reached",
    "account_deactivated",
}


def error_details(error: BaseException) -> dict:
    chain: list[BaseException] = []
    seen = set()
    current = error

    while id(current) not in seen and len(chain) < 8:
        seen.add(id(current))
        chain.append(current)
        next_error = current.__cause__

        if next_error is None and not current.__suppress_context__:
            next_error = current.__context__

        if next_error is None:
            break

        current = next_error

    details: dict = {
        "error_type": type(error).__name__,
        "cause_types": [type(item).__name__ for item in chain[1:]],
    }
    frames = []

    for item in chain:
        for note in getattr(item, "__notes__", None) or []:
            if not isinstance(note, str):
                continue

            match = re.match(
                r"^During task with name '([a-z_]{1,64})' and id '[a-f0-9-]+'$", note
            )

            if match:
                details.setdefault("node", match.group(1))

        for frame in traceback.extract_tb(item.__traceback__):
            try:
                filename = Path(frame.filename).resolve().relative_to(SOURCE_ROOT)
            except ValueError:
                continue

            frames.append(f"{filename.as_posix()}:{frame.lineno}:{frame.name}")

        # SQLAlchemy wraps DB driver errors in orig; inspect metadata only.
        candidates = [item, getattr(item, "orig", None)]

        for candidate in candidates:
            for attr in ("status_code", "smtp_code", "errno"):
                value = getattr(candidate, attr, None)

                if isinstance(value, int):
                    details.setdefault(attr, value)

            state = getattr(candidate, "sqlstate", None) or getattr(
                candidate, "pgcode", None
            )

            if isinstance(state, str) and re.fullmatch(r"[A-Z0-9]{5}", state):
                details.setdefault("sqlstate", state)

            code = getattr(candidate, "code", None)

            if isinstance(code, str) and code in SAFE_PROVIDER_CODES:
                details.setdefault("provider_code", code)

    details["locations"] = frames[-16:]

    return details

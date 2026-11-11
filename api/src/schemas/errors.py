"""Shared HTTP error response contract."""

from typing import Any

from pydantic import BaseModel


class ErrorResponse(BaseModel):
    detail: str | list[dict[str, Any]] | dict[str, Any]


ERROR_RESPONSES = {
    code: {"model": ErrorResponse}
    for code in (404, 409, 410, 413, 415, 422, 500, 502, 503)
}

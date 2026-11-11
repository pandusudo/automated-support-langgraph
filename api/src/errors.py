"""Application-wide HTTP error handling; keep FastAPI's detail contract."""

import logging

from fastapi import FastAPI, Request
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

from services.errors import ApplicationError, ErrorKind

logger = logging.getLogger(__name__)

APPLICATION_STATUS = {
    ErrorKind.NOT_FOUND: 404,
    ErrorKind.CONFLICT: 409,
    ErrorKind.INVALID_INPUT: 422,
    ErrorKind.UNSUPPORTED_MEDIA: 415,
    ErrorKind.TOO_LARGE: 413,
    ErrorKind.UNAVAILABLE: 503,
    ErrorKind.UPSTREAM_FAILURE: 502,
    ErrorKind.PERSISTENCE_FAILURE: 500,
}


async def handle_application_error(request: Request, exc: Exception):
    assert isinstance(exc, ApplicationError)

    return await handle_http_error(
        request, HTTPException(APPLICATION_STATUS[exc.kind], exc.message)
    )


async def handle_http_error(request: Request, exc: Exception):
    assert isinstance(exc, HTTPException)

    if exc.status_code >= 500:
        logger.error(
            "HTTP %s for %s %s", exc.status_code, request.method, request.url.path
        )

    return await http_exception_handler(request, exc)


async def handle_unexpected_error(request: Request, exc: Exception):
    logger.error(
        "Unhandled error for %s %s",
        request.method,
        request.url.path,
        exc_info=(type(exc), exc, exc.__traceback__),
    )

    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


async def handle_validation_error(request: Request, exc: Exception):
    assert isinstance(exc, RequestValidationError)

    return await request_validation_exception_handler(request, exc)


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApplicationError, handle_application_error)
    app.add_exception_handler(HTTPException, handle_http_error)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    app.add_exception_handler(Exception, handle_unexpected_error)

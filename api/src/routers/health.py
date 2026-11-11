"""Basic application health endpoint."""

from fastapi import APIRouter

router = APIRouter(tags=["health"])


@router.get("/")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/live")
def live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/ready")
def ready() -> dict[str, str]:
    from fastapi import HTTPException

    from config.migrations import check_schema

    try:
        check_schema()
    except Exception:
        raise HTTPException(503, "Database not ready") from None

    return {"status": "ready"}

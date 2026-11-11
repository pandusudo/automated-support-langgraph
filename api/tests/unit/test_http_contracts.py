import logging

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from errors import register_error_handlers
from schemas.documents import DocumentResponse


def make_app():
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/failure")
    def failure():
        raise RuntimeError("private database credentials")

    @app.get("/expected")
    def expected():
        raise HTTPException(429, "Try later", headers={"Retry-After": "30"})

    @app.get("/validate")
    def validate(count: int):
        return count

    @app.get("/document", response_model=DocumentResponse)
    def document():
        return {
            "id": 1,
            "title": "Policy",
            "source": None,
            "filename": None,
            "mime_type": None,
            "ingestion_version": "structure-v1",
            "extraction_metadata": {},
            "content": "policy text",
            "embedding": [0.1],
        }

    return app


def test_unexpected_error_is_json_and_logged(caplog):
    with TestClient(make_app(), raise_server_exceptions=False) as client:
        with caplog.at_level(logging.ERROR):
            response = client.get("/failure")

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert "private database credentials" not in response.text
    assert any(record.exc_info for record in caplog.records)


def test_expected_errors_preserve_status_detail_and_headers():
    with TestClient(make_app()) as client:
        response = client.get("/expected")
        assert response.status_code == 429
        assert response.json() == {"detail": "Try later"}
        assert response.headers["retry-after"] == "30"
        assert client.get("/missing").json() == {"detail": "Not Found"}
        validation = client.get("/validate?count=invalid")
        assert validation.status_code == 422
        assert validation.json()["detail"][0]["loc"] == ["query", "count"]


def test_document_response_excludes_database_relationships():
    with TestClient(make_app()) as client:
        response = client.get("/document")

    assert response.status_code == 200
    assert response.json()["content"] == "policy text"
    assert "embedding" not in response.json()


def test_document_router_maps_service_errors():
    from unittest.mock import Mock

    from config.db import get_session
    from routers.documents import router

    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    session = Mock()
    session.get.return_value = None
    app.dependency_overrides[get_session] = lambda: session

    with TestClient(app) as client:
        missing = client.get("/documents/123")
        assert missing.status_code == 404
        assert missing.json() == {"detail": "Document not found"}
        unsupported = client.post(
            "/documents/upload",
            data={"title": "Policy"},
            files={"file": ("policy.txt", b"hello", "text/plain")},
        )
        assert unsupported.status_code == 415
        assert unsupported.json() == {"detail": "Only PDF and DOCX are supported"}
        invalid = client.get("/documents?limit=101")
        assert invalid.status_code == 422

    session.add.assert_not_called()


def test_ticket_response_documents_lifecycle_without_adding_absent_fields():
    from routers.tickets import router
    from schemas.tickets import TicketResponse

    app = FastAPI()
    app.include_router(router)
    fields = app.openapi()["components"]["schemas"]["TicketResponse"]["properties"]
    assert {
        "thread_id",
        "status",
        "outcome",
        "interrupt_id",
        "payload",
    } <= fields.keys()
    original = {"thread_id": "ticket-1", "custom_graph_field": "preserved"}
    assert (
        TicketResponse.model_validate(original).model_dump(exclude_unset=True)
        == original
    )


def test_health_router_has_no_demo_items_endpoint():
    from routers.health import router

    app = FastAPI()
    app.include_router(router)

    with TestClient(app) as client:
        assert client.get("/").json() == {"status": "ok"}
        assert client.get("/items/1").status_code == 404

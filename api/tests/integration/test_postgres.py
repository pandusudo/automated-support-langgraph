"""Opt-in integration test; creates and removes its own schema."""

import os
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from graph.contracts.state import Ticket
from repositories import tickets as module


def test_postgres_migration_delivery_and_outcome(monkeypatch):
    url = os.environ.get("TEST_DATABASE_URL")

    if not url:
        pytest.skip("Set TEST_DATABASE_URL to run PostgreSQL integration tests")

    admin = create_engine(url)
    schema = "campaignguard_test_" + uuid.uuid4().hex

    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))

    engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})

    try:
        with engine.connect() as connection:
            raw = connection.connection.driver_connection

            with raw.cursor() as cursor:
                cursor.execute(Path("migrations/001_post_review.sql").read_text())

            raw.commit()

        monkeypatch.setattr(module, "engine", engine)
        ticket_repository = module.TicketRepository()
        ticket = Ticket(
            ticket_id="integration", raw_text="help", email="test@example.com"
        )
        ticket_repository.create(ticket)
        ticket_repository.create(ticket)
        assert ticket_repository.claim("key", ticket.ticket_id, "body")

        with pytest.raises(RuntimeError, match="reconciliation"):
            ticket_repository.claim("key", ticket.ticket_id, "body")

        ticket_repository.delivered("key")
        assert ticket_repository.claim("key", ticket.ticket_id, "body") is False
        ticket_repository.handoff(ticket.ticket_id, "reviewer rejected")

        with ticket_repository.lock(ticket.ticket_id):
            ticket_repository.finalize(
                ticket.ticket_id, {"status": "needs manual handling", "outcome": None}
            )

        ticket_repository.finalize(
            ticket.ticket_id,
            {
                "status": "resolved",
                "outcome": "manual_sent",
                "sent_by": "admin_ai",
                "admin_mode": "ai",
                "admin_instruction": "Be brief",
                "admin_instruction_history": ["Decline refund", "Be brief"],
                "ai_draft": "Refund expired",
                "final_body": "Refund expired",
                "revision_count": 1,
                "ai_draft_similarity": 1.0,
            },
        )

        with engine.connect() as connection:
            assert (
                connection.execute(text("SELECT count(*) FROM ticketoutcome")).scalar()
                == 1
            )
            details = connection.execute(
                text("SELECT details FROM ticketoutcome")
            ).scalar_one()
            assert details["admin_mode"] == "ai"
            assert details["revision_count"] == 1
            assert details["admin_instruction_history"] == [
                "Decline refund",
                "Be brief",
            ]
            assert details["ai_draft"] == details["final_body"]
    finally:
        engine.dispose()

        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))

        admin.dispose()


def test_document_legacy_migration_and_chunks():
    from sqlmodel import Session

    from models.documents import Document, DocumentEmbedding

    url = os.environ.get("TEST_DATABASE_URL")

    if not url:
        pytest.skip("Set TEST_DATABASE_URL with pgvector installed")

    admin = create_engine(url)
    schema = "ingestion_test_" + uuid.uuid4().hex

    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))

    engine = create_engine(
        url, connect_args={"options": f"-csearch_path={schema},public"}
    )

    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "CREATE TABLE document (id SERIAL PRIMARY KEY, title VARCHAR NOT NULL, content VARCHAR NOT NULL, source VARCHAR)"
                )
            )
            connection.execute(
                text(
                    "CREATE TABLE documentembedding (id SERIAL PRIMARY KEY, document_id INTEGER REFERENCES document(id), embedding vector(1536) NOT NULL, content VARCHAR NOT NULL)"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO document (title, content) VALUES ('old [chunk 1/1]', 'legacy content')"
                )
            )

        with engine.connect() as connection:
            raw = connection.connection.driver_connection

            with raw.cursor() as cursor:
                cursor.execute(
                    Path("migrations/002_document_ingestion.sql").read_text()
                )

            raw.commit()

        with Session(engine) as session:
            legacy = session.get(Document, 1)
            assert legacy.ingestion_version == "legacy_chunk"
            assert legacy.content == "legacy content"
            parent = Document(title="new", content="First. Second.")
            session.add(parent)
            session.flush()

            for index, body in enumerate(["First.", "Second."]):
                session.add(
                    DocumentEmbedding(
                        document_id=parent.id,
                        chunk_index=index,
                        content=body,
                        embedding=[0.1] * 1536,
                    )
                )

            session.commit()
            session.refresh(parent)
            assert len(parent.embedding) == 2
            assert parent.ingestion_version == "structure-v1"

        with engine.connect() as connection:
            assert (
                connection.execute(
                    text(
                        "SELECT count(*) FROM documentembedding WHERE to_tsvector('english', content) @@ plainto_tsquery('english', 'Second')"
                    )
                ).scalar()
                == 1
            )
    finally:
        engine.dispose()

        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))

        admin.dispose()

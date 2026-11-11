"""Hybrid search keeps its result contract and the caller's transaction."""

import asyncio

import pytest
from sqlalchemy import func
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import Session, select
from test_email_outbox import database as isolated_database  # noqa: F401

from config.embedding import EMBEDDING_DIM
from models.documents import Document, DocumentEmbedding
from repositories.async_graph import AsyncDocumentRepository
from repositories.documents import DocumentRepository


@pytest.fixture
def database(isolated_database):  # noqa: F811 -- pytest fixture injection
    return isolated_database


def test_hybrid_search_ranking_columns_and_transaction(database):
    url, kwargs, engine = database
    vector = [1.0] + [0.0] * (EMBEDDING_DIM - 1)
    other_vector = [0.0, 1.0] + [0.0] * (EMBEDDING_DIM - 2)

    def verify(rows):
        assert len(rows) == 2
        assert set(rows[0]._mapping) == {
            "content",
            "document_id",
            "id",
            "rrf_score",
            "document_title",
            "chunk_metadata",
        }
        assert [row.document_title for row in rows] == ["Refund policy", "Shipping"]
        assert rows[0].content == "Refund policy details"
        assert rows[0].chunk_metadata == {"pages": [1]}
        assert float(rows[0].rrf_score) == pytest.approx(2 / 61)
        assert float(rows[1].rrf_score) == pytest.approx(1 / 62)
        assert rows[0].document_id != rows[1].document_id
        assert rows[0].id != rows[1].id

    with Session(engine) as session:
        for title, content, embedding in (
            ("Refund policy", "Refund policy details", vector),
            ("Shipping", "Shipping information", other_vector),
        ):
            document = Document(title=title, content=content)
            session.add(document)
            session.flush()
            session.add(
                DocumentEmbedding(
                    document_id=document.id,
                    content=content,
                    embedding=embedding,
                    chunk_metadata={"pages": [1]},
                )
            )

        session.flush()
        repository = DocumentRepository(session)
        verify(repository.search_knowledge("refund", vector, 2))
        assert len(repository.search_knowledge("refund", vector, 1)) == 1

        # Search must see flushed writes without committing the caller's work.
        with Session(engine) as observer:
            assert observer.exec(select(func.count()).select_from(Document)).one() == 0

        session.commit()

    async def search_async():
        async_engine = create_async_engine(
            make_url(url).set(drivername="postgresql+psycopg"), connect_args=kwargs
        )

        try:
            rows = await AsyncDocumentRepository(async_engine).search_knowledge(
                "refund", vector, 2
            )
            verify(rows)
        finally:
            await async_engine.dispose()

    asyncio.run(search_async())

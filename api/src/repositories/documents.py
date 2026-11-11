"""Document queries and atomic persistence of documents and embeddings."""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Row
from sqlmodel import Session, select

from config.db import engine
from models.documents import Document, DocumentEmbedding


class DocumentRepository:
    """Reuse a caller's session, or open a short session for standalone operations."""

    def __init__(self, session: Session | None = None):
        self.session = session

    @contextmanager
    def _session(self) -> Iterator[Session]:
        if self.session is not None:
            yield self.session
        else:
            with Session(engine) as session:
                yield session

    def save_document(
        self,
        doc: Document,
        pieces: list[dict[str, Any]],
        vectors: list[list[float]],
        metadata: dict[str, Any],
    ) -> None:
        with self._session() as session:
            try:
                session.add(doc)
                session.flush()

                if len(pieces) != len(vectors):
                    raise ValueError("Embedding count mismatch")

                for index, (piece, vector) in enumerate(zip(pieces, vectors)):
                    pages = [
                        page["page"]
                        for page in metadata.get("pages", [])
                        if page["end_offset"] > piece["start_offset"]
                        and page["start_offset"] < piece["end_offset"]
                    ]
                    session.add(
                        DocumentEmbedding(
                            document_id=doc.id,
                            chunk_index=index,
                            chunk_metadata={"pages": pages},
                            embedding=vector,
                            **piece,
                        )
                    )

                session.commit()
                session.refresh(doc)
            except Exception:
                session.rollback()

                raise

    def list_documents(self, offset: int, limit: int) -> Sequence[Document]:
        with self._session() as session:
            return session.exec(
                select(Document).order_by(Document.id).offset(offset).limit(limit)
            ).all()

    def get_document(self, document_id: int) -> Document | None:
        with self._session() as session:
            return session.get(Document, document_id)

    def list_chunks(
        self, document_id: int, offset: int, limit: int
    ) -> Sequence[DocumentEmbedding]:
        with self._session() as session:
            return session.exec(
                select(DocumentEmbedding)
                .where(DocumentEmbedding.document_id == document_id)
                .order_by(DocumentEmbedding.chunk_index)
                .offset(offset)
                .limit(limit)
            ).all()

    def search_knowledge(
        self, query_text: str, query_vector: list[float], limit: int
    ) -> Sequence[Row[Any]]:
        vector_literal = "[" + ",".join(str(x) for x in query_vector) + "]"

        stmt = text(
            """
            WITH bm25 AS (
                SELECT document_id, id, content,
                       ts_rank_cd(to_tsvector('english', content), plainto_tsquery('english', :query_text), 32) AS bm25_score
                FROM documentembedding
                WHERE to_tsvector('english', content) @@ plainto_tsquery('english', :query_text)
                ORDER BY bm25_score DESC
                LIMIT :limit
            ),
            vector AS (
                SELECT document_id, id, content,
                       1 - (embedding <=> CAST(:query AS vector)) AS cos_sim
                FROM documentembedding
                ORDER BY embedding <=> CAST(:query AS vector)
                LIMIT :limit
            ),
            bm25_ranked AS (
                SELECT document_id, id, content, ROW_NUMBER() OVER (ORDER BY bm25_score DESC) AS rnk FROM bm25
            ),
            vector_ranked AS (
                SELECT document_id, id, content, ROW_NUMBER() OVER (ORDER BY cos_sim DESC) AS rnk FROM vector
            ),
            combined AS (
                SELECT document_id, id, content, rnk, 'bm25' AS source FROM bm25_ranked
                UNION ALL
                SELECT document_id, id, content, rnk, 'vector' AS source FROM vector_ranked
            )
            SELECT content, document_id, id,
                   SUM(1.0 / (60.0 + rnk)) AS rrf_score,
                   (SELECT title FROM document WHERE document.id = combined.document_id) AS document_title,
                   (SELECT chunk_metadata FROM documentembedding WHERE documentembedding.id = combined.id) AS chunk_metadata
            FROM combined
            GROUP BY content, document_id, id
            ORDER BY rrf_score DESC
            LIMIT :limit
            """
        )

        with self._session() as session:
            rows = (
                session.connection()
                .execute(
                    stmt,
                    parameters={
                        "query_text": query_text,
                        "query": vector_literal,
                        "limit": limit,
                    },
                )
                .fetchall()
            )

        return rows

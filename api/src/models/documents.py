from pgvector.sqlalchemy import Vector
from sqlalchemy import JSON, UniqueConstraint
from sqlmodel import Column, Field, Relationship, SQLModel

from config.embedding import EMBEDDING_DIM

# Storing company FAQ, document, and policy


class DocumentBase(SQLModel):
    title: str = Field(index=True)
    content: str
    source: str | None = Field(default=None, index=True)


class Document(DocumentBase, table=True):
    id: int | None = Field(default=None, primary_key=True)

    filename: str | None = None
    mime_type: str | None = None
    ingestion_version: str = "structure-v1"
    extraction_metadata: dict = Field(default_factory=dict, sa_column=Column(JSON))
    embedding: list["DocumentEmbedding"] = Relationship(back_populates="document")


class DocumentEmbedding(SQLModel, table=True):
    __table_args__ = (UniqueConstraint("document_id", "chunk_index"),)
    chunk_metadata: dict = Field(default_factory=dict, sa_column=Column(JSON))
    chunk_index: int = 0
    start_offset: int | None = None
    end_offset: int | None = None
    id: int | None = Field(default=None, primary_key=True)
    document_id: int = Field(foreign_key="document.id", index=True)
    embedding: list[float] = Field(
        sa_column=Column(Vector(EMBEDDING_DIM), nullable=False)
    )
    content: str

    document: Document | None = Relationship(back_populates="embedding")

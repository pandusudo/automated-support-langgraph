"""Document HTTP response contracts."""

from typing import Any

from pydantic import BaseModel


class DocumentSummary(BaseModel):
    id: int
    title: str
    source: str | None
    filename: str | None
    mime_type: str | None
    ingestion_version: str
    extraction_metadata: dict[str, Any]


class DocumentResponse(DocumentSummary):
    content: str


class DocumentChunkResponse(BaseModel):
    id: int
    document_id: int
    chunk_index: int
    start_offset: int | None
    end_offset: int | None
    chunk_metadata: dict[str, Any]
    content: str


class UploadResponse(BaseModel):
    document_id: int
    title: str
    chunk_count: int
    metadata: dict[str, Any]
    warnings: list[str]

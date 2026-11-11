"""Document ingestion and persistence operations."""

import logging
from typing import Any, BinaryIO

from openai import OpenAI
from sqlmodel import Session

from config.embedding import EMBEDDING_DIM, EMBEDDING_MODEL
from config.settings import settings
from models.documents import Document
from repositories.documents import DocumentRepository
from services.errors import ApplicationError, ErrorKind
from utils.ingestion import chunks, embed, extract

logger = logging.getLogger(__name__)
SUPPORTED = {
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


def upload_document(
    session: Session,
    stream: BinaryIO,
    content_type: str | None,
    filename: str | None,
    title: str,
    source: str | None = None,
) -> dict[str, Any]:
    if content_type not in SUPPORTED:
        raise ApplicationError(
            ErrorKind.UNSUPPORTED_MEDIA, "Only PDF and DOCX are supported"
        )

    raw = stream.read(10 * 1024 * 1024 + 1)

    if len(raw) > 10 * 1024 * 1024:
        raise ApplicationError(ErrorKind.TOO_LARGE, "Maximum file size is 10 MiB")

    metadata: dict = {}

    try:
        text, warnings = extract(raw, str(content_type), metadata)
    except Exception:
        logger.exception("Document extraction failed")

        raise ApplicationError(
            ErrorKind.INVALID_INPUT, "Document is corrupt, encrypted, or unsupported"
        ) from None

    if not text.strip():
        raise ApplicationError(
            ErrorKind.INVALID_INPUT, "No text extracted; OCR may be required"
        )

    pieces = chunks(text, settings.chunk_max_tokens, settings.chunk_overlap_tokens)

    try:
        vectors = embed(
            OpenAI(api_key=settings.openai_api_key.get_secret_value() or None),
            [piece["content"] for piece in pieces],
        )
    except Exception:
        logger.exception("Document embedding generation failed")

        raise ApplicationError(
            ErrorKind.UPSTREAM_FAILURE, "Embedding generation failed; no document saved"
        ) from None

    doc = Document(
        title=title,
        content=text,
        source=source,
        filename=filename,
        mime_type=content_type,
        extraction_metadata={
            **metadata,
            "warnings": warnings,
            "embedding_model": EMBEDDING_MODEL,
            "dimensions": EMBEDDING_DIM,
        },
    )

    try:
        DocumentRepository(session).save_document(doc, pieces, vectors, metadata)
    except Exception:
        logger.exception("Document persistence failed")

        raise ApplicationError(
            ErrorKind.PERSISTENCE_FAILURE, "Document persistence failed"
        ) from None

    return {
        "document_id": doc.id,
        "title": doc.title,
        "chunk_count": len(pieces),
        "metadata": doc.extraction_metadata,
        "warnings": warnings,
    }


def list_documents(
    session: Session,
    offset: int = 0,
    limit: int = 20,
) -> list[dict[str, Any]]:
    rows = DocumentRepository(session).list_documents(offset, limit)

    return [row.model_dump(exclude={"content"}) for row in rows]


def document_detail(session: Session, document_id: int) -> Document:
    doc = DocumentRepository(session).get_document(document_id)

    if doc is None:
        raise ApplicationError(ErrorKind.NOT_FOUND, "Document not found")

    return doc


def document_chunks(
    session: Session,
    document_id: int,
    offset: int = 0,
    limit: int = 50,
) -> list[dict[str, Any]]:
    document_detail(session, document_id)
    rows = DocumentRepository(session).list_chunks(document_id, offset, limit)

    return [row.model_dump(exclude={"embedding"}) for row in rows]

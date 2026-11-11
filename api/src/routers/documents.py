from fastapi import APIRouter, File, Form, Query, UploadFile

from config.db import SessionDep
from schemas.documents import (
    DocumentChunkResponse,
    DocumentResponse,
    DocumentSummary,
    UploadResponse,
)
from schemas.errors import ERROR_RESPONSES
from services import documents

router = APIRouter(prefix="/documents", tags=["documents"], responses=ERROR_RESPONSES)


@router.post("/upload", status_code=201, response_model=UploadResponse)
def upload_document(
    session: SessionDep,
    file: UploadFile = File(...),
    title: str = Form(...),
    source: str | None = Form(None),
):
    return documents.upload_document(
        session, file.file, file.content_type, file.filename, title, source
    )


@router.get("", response_model=list[DocumentSummary])
def list_documents(
    session: SessionDep,
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
):
    return documents.list_documents(session, offset, limit)


@router.get("/{document_id}", response_model=DocumentResponse)
def document_detail(document_id: int, session: SessionDep):
    return documents.document_detail(session, document_id)


@router.get("/{document_id}/chunks", response_model=list[DocumentChunkResponse])
def document_chunks(
    document_id: int,
    session: SessionDep,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
):
    return documents.document_chunks(session, document_id, offset, limit)

import io
from unittest.mock import Mock

import pytest
from docx import Document

from utils.ingestion import ENCODING, chunks, embed, extract


def test_docx_table_preserved():
    document = Document()
    document.add_paragraph("Refund terms")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Deadline"
    table.cell(0, 1).text = "30 days"
    output = io.BytesIO()
    document.save(output)
    text, warnings = extract(
        output.getvalue(),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    assert "Refund terms" in text
    assert "30 days" in text
    assert not warnings


@pytest.mark.parametrize(
    "text",
    ["abc " * 3000, "😀你好" * 1000, "a" * 10000, "First section.\n\nSecond section."],
)
def test_chunks_preserve_text_and_bounds(text):
    pieces = chunks(text)
    covered = set()

    for piece in pieces:
        assert len(ENCODING.encode(piece["content"])) <= 512
        assert piece["content"] == text[piece["start_offset"] : piece["end_offset"]]
        covered.update(range(piece["start_offset"], piece["end_offset"]))

    assert all(
        index in covered for index, char in enumerate(text) if not char.isspace()
    )


def test_embedding_count_guard():
    client = Mock()
    client.embeddings.create.return_value.data = []

    with pytest.raises(ValueError, match="Incomplete"):
        embed(client, ["hello"])


def test_upload_atomic_and_full_parent(monkeypatch):
    from models.documents import Document as Parent
    from models.documents import DocumentEmbedding
    from services import documents
    from services.errors import ApplicationError, ErrorKind

    file = Document()
    file.add_paragraph("Full parent source")
    file.add_paragraph("Second paragraph")
    buffer = io.BytesIO()
    file.save(buffer)
    monkeypatch.setattr(documents, "OpenAI", Mock())
    monkeypatch.setattr(
        documents, "embed", lambda client, texts: [[0.1] * 1536 for _ in texts]
    )
    session = Mock()

    def flush():
        session.add.call_args_list[0].args[0].id = 12

    session.flush.side_effect = flush

    def upload():
        return documents.upload_document(
            session,
            io.BytesIO(buffer.getvalue()),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "policy.docx",
            "Policy",
            None,
        )

    result = upload()
    assert result["document_id"] == 12
    parent = session.add.call_args_list[0].args[0]
    assert isinstance(parent, Parent)
    assert "Second paragraph" in parent.content
    children = [call.args[0] for call in session.add.call_args_list[1:]]
    assert all(isinstance(child, DocumentEmbedding) for child in children)
    assert [child.chunk_index for child in children] == list(range(len(children)))
    session.commit.assert_called_once()
    session.reset_mock()
    session.commit.side_effect = RuntimeError("DB failed")

    with pytest.raises(ApplicationError) as caught:
        upload()

    assert caught.value.kind == ErrorKind.PERSISTENCE_FAILURE
    session.rollback.assert_called_once()


def test_nested_table_and_merged_cells():
    file = Document()
    table = file.add_table(rows=1, cols=2)
    cell = table.cell(0, 0).merge(table.cell(0, 1))
    cell.text = "Merged rule"
    nested = cell.add_table(rows=1, cols=1)
    nested.cell(0, 0).text = "Nested exception"
    buffer = io.BytesIO()
    file.save(buffer)
    text, _ = extract(
        buffer.getvalue(),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    assert text.count("Merged rule") == 1
    assert "Nested exception" in text


def test_embedding_order_and_batches():
    client = Mock()

    def respond(**kwargs):
        return Mock(
            data=[
                Mock(index=i, embedding=[float(i + 1)] * 1536)
                for i in reversed(range(len(kwargs["input"])))
            ]
        )

    client.embeddings.create.side_effect = respond
    result = embed(client, ["text"] * 65)
    assert len(result) == 65
    assert client.embeddings.create.call_count == 2
    assert result[0][0] == 1
    assert result[63][0] == 64


def test_pdf_empty_page_warning():
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    buffer = io.BytesIO()
    writer.write(buffer)
    metadata = {}
    text, warnings = extract(buffer.getvalue(), "application/pdf", metadata)
    assert not text.strip()
    assert "Page 1" in warnings[0]
    assert metadata["pages"][0]["page"] == 1

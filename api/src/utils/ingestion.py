"""Structure-first text ingestion with Unicode-safe token bounds."""

import io
import math

import pypdf
import tiktoken
from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph

from config.embedding import EMBEDDING_DIM, EMBEDDING_MODEL

ENCODING = tiktoken.get_encoding("cl100k_base")


def extract(raw, mime, metadata=None):
    metadata = metadata if metadata is not None else {}
    warnings = []

    if mime == "application/pdf":
        reader = pypdf.PdfReader(io.BytesIO(raw))

        if reader.is_encrypted:
            raise ValueError("Encrypted PDF is unsupported")

        blocks = []
        pages = []
        position = 0

        for number, page in enumerate(reader.pages, 1):
            text = page.extract_text() or ""

            if not text.strip():
                warnings.append(
                    f"Page {number}: no text extracted; OCR may be required"
                )

            pages.append(
                {
                    "page": number,
                    "start_offset": position,
                    "end_offset": position + len(text),
                }
            )
            position += len(text) + 2
            blocks.append(text)

        metadata["pages"] = pages

        return "\n\n".join(blocks), warnings

    def content(container):
        parts = []

        for item in container.iter_inner_content():
            if isinstance(item, Paragraph):
                parts.append(item.text)
            elif isinstance(item, Table):
                for row in item.rows:
                    seen = set()
                    cells = []

                    for cell in row.cells:
                        if cell._tc not in seen:
                            seen.add(cell._tc)
                            cells.append(content(cell))

                    if any(cell.strip() for cell in cells):
                        parts.append(" | ".join(cells))

        return "\n\n".join(parts)

    return content(Document(io.BytesIO(raw))), warnings


def chunks(text, maximum=512, overlap=64):
    if maximum <= 0 or not 0 <= overlap < maximum:
        raise ValueError("Invalid chunk token limits")

    result = []
    start = 0

    while start < len(text):
        low, high = start + 1, min(len(text), start + maximum * 16)
        end = start

        while low <= high:
            middle = (low + high) // 2

            if (
                len(ENCODING.encode(text[start:middle], disallowed_special=()))
                <= maximum
            ):
                end = middle
                low = middle + 1
            else:
                high = middle - 1

        if end == start:
            raise ValueError("Token limit cannot accommodate a Unicode character")

        if end < len(text):
            for separator in ("\n\n", "\n", ". ", " "):
                boundary = text.rfind(separator, start, end)

                if boundary > start:
                    end = boundary + len(separator)
                    break

        body = text[start:end]

        if body.strip():
            result.append({"content": body, "start_offset": start, "end_offset": end})

        if end == len(text):
            break

        next_start = end
        # Never overlap across paragraph boundaries.

        if overlap and not body.endswith("\n\n"):
            overlap_floor = max(start + 1, text.rfind("\n\n", start, end) + 2)

            while (
                next_start > overlap_floor
                and len(
                    ENCODING.encode(text[next_start - 1 : end], disallowed_special=())
                )
                <= overlap
            ):
                next_start -= 1

        start = next_start

    return result


def embed(client, texts):
    vectors = []

    for offset in range(0, len(texts), 64):
        batch = texts[offset : offset + 64]
        response = client.embeddings.create(model=EMBEDDING_MODEL, input=batch)
        items = sorted(response.data, key=lambda item: item.index)

        if [item.index for item in items] != list(range(len(batch))):
            raise ValueError("Incomplete embedding response")

        for item in items:
            if len(item.embedding) != EMBEDDING_DIM or not all(
                math.isfinite(x) for x in item.embedding
            ):
                raise ValueError("Invalid embedding vector")

            vectors.append(item.embedding)

    return vectors

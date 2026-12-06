"""PDF -> text pages -> chunks. Pure functions with no app imports, so they are easy to test."""

import io
import re

from pypdf import PdfReader

MAX_PAGES = 50
MAX_CHARS = 1500  # same chunk size as the public handbook index
MIN_CHARS = 40


class DocumentError(Exception):
    """A problem with an uploaded document that the uploader can fix. Carries an HTTP status."""

    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.message = message
        self.status = status


def extract_pages(data: bytes) -> list[str]:
    """Return the text of each page. Rejects non-PDFs, encrypted files, too many pages, and scans with no text."""
    if not data.startswith(b"%PDF-"):
        raise DocumentError("That file is not a PDF")
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise DocumentError("Encrypted PDFs are not supported")
        if len(reader.pages) > MAX_PAGES:
            raise DocumentError(f"The PDF has more than {MAX_PAGES} pages")
        pages = [(page.extract_text() or "") for page in reader.pages]
    except DocumentError:
        raise
    except Exception as exc:  # malformed files raise many different errors
        raise DocumentError("Could not read that PDF") from exc
    if len("".join(pages).strip()) < MIN_CHARS:
        raise DocumentError("No readable text found. Scanned PDFs without a text layer are not supported")
    return pages


def _split_long(text: str) -> list[str]:
    """Split one long paragraph at sentence ends so each piece fits in MAX_CHARS."""
    if len(text) <= MAX_CHARS:
        return [text]
    out, cur = [], ""
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        while len(sentence) > MAX_CHARS:  # a single giant "sentence", e.g. a table
            if cur:
                out.append(cur)
                cur = ""
            out.append(sentence[:MAX_CHARS])
            sentence = sentence[MAX_CHARS:]
        if cur and len(cur) + len(sentence) + 1 > MAX_CHARS:
            out.append(cur)
            cur = ""
        cur = f"{cur} {sentence}".strip()
    if cur:
        out.append(cur)
    return out


def chunk_pages(pages: list[str]) -> list[dict]:
    """Return [{'page': 1-based number, 'text': chunk}]. Chunks never cross a page, so citations stay accurate."""
    chunks = []
    for number, raw in enumerate(pages, 1):
        text = re.sub(r"[ \t]+", " ", raw.replace("\r", ""))
        paragraphs = [" ".join(p.split()) for p in re.split(r"\n\s*\n", text)]
        cur = ""
        for para in (piece for p in paragraphs if p for piece in _split_long(p)):
            if cur and len(cur) + len(para) + 2 > MAX_CHARS:
                chunks.append({"page": number, "text": cur})
                cur = ""
            cur = f"{cur}\n\n{para}" if cur else para
        if cur:
            chunks.append({"page": number, "text": cur})
    return [c for c in chunks if len(c["text"]) >= MIN_CHARS]
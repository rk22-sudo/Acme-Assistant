"""Company documents: an HR admin uploads a PDF, it is chunked and embedded, and only that company can search it."""

import logging
import time
from pathlib import PurePath

import anyio
import numpy as np
from fastapi import APIRouter, Header, HTTPException, Request
from google.genai.errors import APIError
from sqlalchemy import delete, func, select

from app import authz, db, retrieval
from app.accounts import _active_caller, _caller_data
from app.embeddings import embed_texts
from app.guardrails import detect_injection, redact_pii
from app.llm import LLMConfigurationError
from app.pdf_text import DocumentError, chunk_pages, extract_pages

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_BYTES = 5 * 1024 * 1024
MAX_DOCS_PER_COMPANY = 10
MAX_CHUNKS_PER_DOC = 60  # the free tier allows about 1000 embeddings a day, shared by everyone
MAX_CHUNKS_PER_COMPANY = 200
BATCH = 32

# Called with a company id whenever that company's documents change (main.py adds the response-cache hook).
CHANGE_HOOKS: list = []


def _changed(company_id: int) -> None:
    retrieval.invalidate(company_id)
    for hook in CHANGE_HOOKS:
        hook(company_id)


def _clean_filename(raw: str) -> str:
    name = PurePath(raw.replace("\\", "/")).name.strip()
    if not name.lower().endswith(".pdf") or len(name) > 200 or len(name) < 5:
        raise HTTPException(status_code=422, detail="Upload a .pdf file (name up to 200 characters)")
    return name


async def _read_body(request: Request) -> bytes:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BYTES:
        raise HTTPException(status_code=413, detail=f"File is larger than {MAX_BYTES // (1024 * 1024)} MB")
    buf = bytearray()
    async for part in request.stream():
        buf.extend(part)
        if len(buf) > MAX_BYTES:
            raise HTTPException(status_code=413, detail=f"File is larger than {MAX_BYTES // (1024 * 1024)} MB")
    if not buf:
        raise HTTPException(status_code=422, detail="The file is empty")
    return bytes(buf)


def _admin(authorization: str | None) -> tuple[int, int]:
    """Return (user_id, company_id) for an active HR admin; otherwise raise 401/403."""
    with db.session_scope() as session:
        user, membership = _active_caller(session, authorization)
        if not authz.can_manage_members(_caller_data(user, membership)):
            raise HTTPException(status_code=403, detail="HR admin access is required")
        return user.id, membership.company_id


def _ingest(user_id: int, company_id: int, name: str, data: bytes) -> dict:
    pages = extract_pages(data)
    raw = chunk_pages(pages)

    kept, flagged, redacted = [], 0, {}
    for chunk in raw:
        if detect_injection(chunk["text"]):
            flagged += 1
            continue
        text, counts = redact_pii(chunk["text"], kinds=("SSN", "CARD"))
        for kind, n in counts.items():
            redacted[kind] = redacted.get(kind, 0) + n
        kept.append({**chunk, "text": text})
    if not kept:
        raise DocumentError("Every section looked like a prompt-injection attempt, so nothing was stored")
    if len(kept) > MAX_CHUNKS_PER_DOC:
        raise DocumentError(f"This PDF makes {len(kept)} chunks and the limit is {MAX_CHUNKS_PER_DOC}. Upload a shorter file")

    with db.session_scope() as session:
        if session.scalar(select(db.Document.id).where(
            db.Document.company_id == company_id, db.Document.filename == name,
        )) is not None:
            raise DocumentError("A document with that name already exists. Delete it first", status=409)
        docs = session.scalar(select(func.count()).select_from(db.Document).where(db.Document.company_id == company_id))
        used = session.scalar(select(func.count()).select_from(db.DocumentChunk).where(db.DocumentChunk.company_id == company_id))
        if docs >= MAX_DOCS_PER_COMPANY:
            raise DocumentError(f"Your company already has {MAX_DOCS_PER_COMPANY} documents. Delete one first", status=409)
        if used + len(kept) > MAX_CHUNKS_PER_COMPANY:
            raise DocumentError(
                f"That would use {used + len(kept)} of {MAX_CHUNKS_PER_COMPANY} allowed chunks. Delete a document first",
                status=409,
            )

    title = PurePath(name).stem
    inputs = [f"{title}\n{c['text']}" for c in kept]
    parts = []
    for i in range(0, len(inputs), BATCH):  # embed everything before touching the database
        parts.append(embed_texts(inputs[i:i + BATCH], "RETRIEVAL_DOCUMENT"))
        if i + BATCH < len(inputs):
            time.sleep(1)
    matrix = np.vstack(parts).astype(np.float32)

    with db.session_scope() as session:
        doc = db.Document(
            company_id=company_id, filename=name, pages=len(pages), chunk_count=len(kept),
            size_bytes=len(data), uploaded_by_user_id=user_id,
        )
        session.add(doc)
        session.flush()
        for index, (chunk, vector) in enumerate(zip(kept, matrix)):
            session.add(db.DocumentChunk(
                document_id=doc.id, company_id=company_id, chunk_index=index,
                page=chunk["page"], text=chunk["text"], vector=vector.tobytes(),
            ))
        document_id = doc.id
    _changed(company_id)
    logger.info("Document stored id=%s company=%s chunks=%s flagged=%s", document_id, company_id, len(kept), flagged)
    return {
        "document_id": document_id, "filename": name, "pages": len(pages), "chunks": len(kept),
        "skipped_injection": flagged, "redacted": redacted,
    }


def _list(company_id: int) -> dict:
    with db.session_scope() as session:
        docs = session.scalars(
            select(db.Document).where(db.Document.company_id == company_id).order_by(db.Document.id)
        ).all()
        used = sum(d.chunk_count for d in docs)
        return {
            "documents": [
                {"document_id": d.id, "filename": d.filename, "pages": d.pages, "chunks": d.chunk_count,
                 "size_bytes": d.size_bytes, "uploaded_at": d.created_at.isoformat()}
                for d in docs
            ],
            "limits": {"max_documents": MAX_DOCS_PER_COMPANY, "max_chunks": MAX_CHUNKS_PER_COMPANY, "chunks_used": used},
        }


def _delete(company_id: int, document_id: int) -> dict:
    with db.session_scope() as session:
        doc = session.scalar(select(db.Document).where(
            db.Document.id == document_id, db.Document.company_id == company_id,
        ))
        if doc is None:
            raise HTTPException(status_code=404, detail="Document not found")
        session.execute(delete(db.DocumentChunk).where(db.DocumentChunk.document_id == doc.id))
        session.delete(doc)
    _changed(company_id)
    return {"deleted": document_id}


@router.post("/company/documents")
async def upload_document(request: Request, filename: str, authorization: str | None = Header(default=None)):
    user_id, company_id = await anyio.to_thread.run_sync(_admin, authorization)
    name = _clean_filename(filename)
    data = await _read_body(request)
    try:
        return await anyio.to_thread.run_sync(_ingest, user_id, company_id, name, data)
    except DocumentError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    except LLMConfigurationError as exc:
        raise HTTPException(status_code=503, detail="The chat service is not configured") from exc
    except RuntimeError as exc:  # daily embedding quota
        raise HTTPException(status_code=503, detail="Embedding quota exhausted, try again later") from exc
    except APIError as exc:
        logger.error("Gemini embedding error code=%s", exc.code)
        raise HTTPException(
            status_code=503 if exc.code >= 500 else 502,
            detail="The embedding provider could not process the document",
        ) from exc


@router.get("/company/documents")
async def list_documents(authorization: str | None = Header(default=None)):
    _, company_id = await anyio.to_thread.run_sync(_admin, authorization)
    return await anyio.to_thread.run_sync(_list, company_id)


@router.delete("/company/documents/{document_id}")
async def delete_document(document_id: int, authorization: str | None = Header(default=None)):
    _, company_id = await anyio.to_thread.run_sync(_admin, authorization)
    return await anyio.to_thread.run_sync(_delete, company_id, document_id)
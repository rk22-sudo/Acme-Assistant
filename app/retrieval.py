import json
from functools import lru_cache
from pathlib import PurePath
from pathlib import Path

import numpy as np
from sqlalchemy import select

from app import db
from app.embeddings import embed_texts

INDEX = Path(__file__).resolve().parent.parent / "data" / "index"

# Per-company document index, loaded on first search and dropped when that company's documents change.
# It lives in this process only; a second server process would not see the change until it restarts.
_COMPANY: dict[int, tuple[list[dict], np.ndarray | None]] = {}


@lru_cache(maxsize=1)
def _load():
    chunks = json.loads((INDEX / "chunks.json").read_text(encoding="utf-8"))
    vectors = np.load(INDEX / "vectors.npy")
    return chunks, vectors


def invalidate(company_id: int | None = None) -> None:
    """Forget the cached index for one company (or all of them)."""
    if company_id is None:
        _COMPANY.clear()
    else:
        _COMPANY.pop(company_id, None)


def _company_index(company_id: int) -> tuple[list[dict], np.ndarray | None]:
    cached = _COMPANY.get(company_id)
    if cached is not None:
        return cached
    with db.session_scope() as session:
        rows = session.execute(
            select(db.DocumentChunk, db.Document.filename)
            .join(db.Document, db.Document.id == db.DocumentChunk.document_id)
            .where(db.DocumentChunk.company_id == company_id, db.Document.company_id == company_id)
            .order_by(db.DocumentChunk.id)
        ).all()
        chunks = [
            {
                "id": f"doc{c.document_id}:{c.chunk_index}",
                "source": f"company/{filename}",
                "url": "",  # no public page for a private document
                "title": PurePath(filename).stem,
                "heading": f"Page {c.page}",
                "text": c.text,
            }
            for c, filename in rows
        ]
        vectors = np.stack([np.frombuffer(c.vector, dtype=np.float32) for c, _ in rows]) if rows else None
    _COMPANY[company_id] = (chunks, vectors)
    return _COMPANY[company_id]


def search(query: str, k: int = 5, company_id: int | None = None) -> list[dict]:
    """Return the k most similar chunks, best first, each with a 'score'.

    Searches the public handbook index and, when company_id is given, only that company's own documents.
    """
    chunks, vectors = _load()
    q = embed_texts([query], "RETRIEVAL_QUERY")[0]
    scores = vectors @ q  # unit vectors, so this is cosine similarity
    top = np.argsort(scores)[::-1][:k]
    hits = [{**chunks[i], "score": float(scores[i])} for i in top]
    if company_id is not None:
        own_chunks, own_vectors = _company_index(company_id)
        if own_vectors is not None:
            own_scores = own_vectors @ q
            own_top = np.argsort(own_scores)[::-1][:k]
            hits += [{**own_chunks[i], "score": float(own_scores[i])} for i in own_top]
            hits.sort(key=lambda h: h["score"], reverse=True)
            hits = hits[:k]
    return hits
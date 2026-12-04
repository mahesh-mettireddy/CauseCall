"""Bounded lexical + optional rebuildable Chroma knowledge & scoped incident memory."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field

from causecall.ports import StateStore
from engine.leakcheck import sanitize_or_flag
from engine.pii_guard import get_pii_guard

logger = logging.getLogger("causecall.knowledge")

_REPO_ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_DOCS_PATH = _REPO_ROOT / "data" / "fixtures" / "docs.json"

# Lightweight cross-language / Hindi-Telugu transliteration hints mapped to English domain terms
_CROSS_LANG_ALIASES: dict[str, tuple[str, ...]] = {
    "samay": ("cutoff", "time", "timezone", "ist"),
    "baje": ("cutoff", "16:00", "4:00"),
    "kat": ("cutoff", "fee", "limit"),
    "shulk": ("fee", "1.25%", "decimal"),
    "seema": ("limit", "daily", "100000"),
    "dubara": ("duplicate", "idempotency"),
    "sandesh": ("sms", "notification", "retry"),
    "vyakti": ("beneficiary", "iban", "swift"),
    "samasya": ("error", "troubleshooting"),
    "khata": ("account", "beneficiary"),
    "paisa": ("fee", "decimal", "amount"),
    "dabbu": ("fee", "amount", "limit"),
    "samayam": ("cutoff", "time", "ist"),
}


class KnowledgeHit(BaseModel):
    source_kind: str
    doc_id: str
    title: str
    section: str
    snippet: str
    last_updated: str
    score: float
    tenant_id: Optional[str] = None
    source_revision: Optional[str] = None
    revision_matches: Optional[bool] = None
    requires_revalidation: bool = True
    standalone_causal_proof: bool = False
    backend: str = "lexical"
    provenance_note: str = (
        "Prior knowledge/summary requires revalidation against current runtime logs, "
        "records, and deployed commit SHA; never use as standalone causal proof."
    )


def _tokenize(text: str) -> set[str]:
    tokens = set(re.findall(r"[a-z0-9_.-]{2,}", text.lower()))
    expanded = set(tokens)
    for tok in tokens:
        if tok in _CROSS_LANG_ALIASES:
            expanded.update(_CROSS_LANG_ALIASES[tok])
    return expanded


def load_english_runbooks(docs_path: Optional[Path] = None) -> list[dict[str, str]]:
    """Load English SOP/runbook sections from data/fixtures/docs.json."""
    target = docs_path or _DEFAULT_DOCS_PATH
    if not target.exists():
        return []
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Failed to parse %s: %s", target, exc)
        return []

    chunks: list[dict[str, str]] = []
    docs = raw.get("docs") or raw.get("pages") or []
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        page_id = str(doc.get("page_id") or "")
        title = str(doc.get("title") or page_id)
        space = str(doc.get("space") or "RUNBOOKS")
        last_updated = str(doc.get("last_updated") or "")
        sections = doc.get("sections") or []
        if isinstance(sections, dict):
            for sec_name, sec_text in sections.items():
                chunks.append(
                    {
                        "page_id": page_id,
                        "title": title,
                        "space": space,
                        "last_updated": last_updated,
                        "section": str(sec_name),
                        "content": str(sec_text),
                    }
                )
        elif isinstance(sections, list):
            for sec in sections:
                if isinstance(sec, dict):
                    chunks.append(
                        {
                            "page_id": page_id,
                            "title": title,
                            "space": space,
                            "last_updated": last_updated,
                            "section": str(sec.get("heading") or "Section"),
                            "content": str(sec.get("content") or ""),
                        }
                    )
    return chunks


def _score_text(query_tokens: set[str], raw_query: str, haystack: str, doc_id: str) -> float:
    if not query_tokens:
        return 0.0
    hay_lower = haystack.lower()
    hay_tokens = _tokenize(haystack)
    overlap = len(query_tokens & hay_tokens)
    if overlap == 0 and doc_id.lower() not in raw_query.lower():
        return 0.0
    score = overlap / max(1, len(query_tokens))
    if doc_id and doc_id.lower() in raw_query.lower():
        score += 1.0
    return round(min(1.0, score), 4)


def search_runbooks(
    query: str,
    *,
    limit: int = 4,
    docs_path: Optional[Path] = None,
) -> list[KnowledgeHit]:
    """Bounded lexical search over English runbooks (PII-scrubbed, capped)."""
    capped_limit = max(1, min(limit, 10))
    guard = get_pii_guard()
    clean_query = guard.scrub(query or "", max_chars=500).scrubbed_text
    q_tokens = _tokenize(clean_query)
    chunks = load_english_runbooks(docs_path=docs_path)

    scored: list[tuple[float, dict[str, str]]] = []
    for chunk in chunks:
        hay = f"{chunk['page_id']} {chunk['title']} {chunk['section']} {chunk['content']}"
        s = _score_text(q_tokens, clean_query, hay, chunk["page_id"])
        if s > 0:
            scored.append((s, chunk))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    if not scored and chunks and clean_query.strip():
        # Return empty rather than fabricating relevance when nothing matches
        return []

    hits: list[KnowledgeHit] = []
    for s, chunk in scored[:capped_limit]:
        scrubbed_content = guard.scrub(chunk["content"], max_chars=400).scrubbed_text
        hits.append(
            KnowledgeHit(
                source_kind="runbook",
                doc_id=chunk["page_id"],
                title=chunk["title"],
                section=chunk["section"],
                snippet=scrubbed_content,
                last_updated=chunk["last_updated"],
                score=s,
                tenant_id=None,
                source_revision=None,
                requires_revalidation=True,
                standalone_causal_proof=False,
                backend="lexical",
                provenance_note="Runbook guidance — verify against deployed source SHA and runtime logs.",
            )
        )
    return hits


def index_verified_summary(
    store: StateStore,
    *,
    tenant_id: str,
    incident_id: str,
    source_revision: str,
    signature: str,
    summary_text: str,
    culprit_files: list[str],
    verified_at: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Persist a redacted, tenant/revision-scoped verified incident summary (if store supports it)."""
    if not hasattr(store, "save_knowledge_summary"):
        return None
    guard = get_pii_guard()
    clean_summary, _ = sanitize_or_flag(guard.scrub(summary_text, max_chars=600).scrubbed_text)
    ts = verified_at or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    summary_id = hashlib.sha256(
        f"{tenant_id}:{incident_id}:{source_revision}:{signature}".encode("utf-8")
    ).hexdigest()[:16]
    record = {
        "summary_id": f"KSUM-{summary_id}",
        "tenant_id": tenant_id,
        "incident_id": incident_id,
        "source_revision": source_revision,
        "signature": signature,
        "summary_text": clean_summary[:400],
        "culprit_files": list(culprit_files[:5]),
        "verified_at": ts,
        "requires_revalidation": True,
        "standalone_causal_proof": False,
    }
    store.save_knowledge_summary(tenant_id, record)  # type: ignore[attr-defined]
    return record


def search_verified_summaries(
    store: StateStore,
    *,
    tenant_id: str,
    query: str,
    source_revision: Optional[str] = None,
    limit: int = 3,
) -> list[KnowledgeHit]:
    """Retrieve tenant- and revision-scoped verified incident summaries (always requires_revalidation=True)."""
    if not hasattr(store, "list_knowledge_summaries"):
        return []
    capped_limit = max(1, min(limit, 5))
    guard = get_pii_guard()
    clean_query = guard.scrub(query or "", max_chars=500).scrubbed_text
    q_tokens = _tokenize(clean_query)

    rows: list[dict[str, Any]] = store.list_knowledge_summaries(tenant_id)  # type: ignore[attr-defined]
    scored: list[tuple[float, dict[str, Any], bool]] = []
    for row in rows:
        if row.get("tenant_id") != tenant_id:
            continue
        rev_match = True
        if source_revision:
            rev_match = row.get("source_revision") == source_revision
        hay = f"{row.get('signature', '')} {row.get('summary_text', '')} {' '.join(row.get('culprit_files') or [])}"
        s = _score_text(q_tokens, clean_query, hay, str(row.get("summary_id", "")))
        if s > 0:
            # Prefer matching source_revision, never drop disclosure
            boosted = s if rev_match else round(s * 0.65, 4)
            scored.append((boosted, row, rev_match))

    scored.sort(key=lambda item: item[0], reverse=True)
    hits: list[KnowledgeHit] = []
    for s, row, rev_match in scored[:capped_limit]:
        note = (
            "Tenant-scoped prior verified summary (requires_revalidation=True; never standalone causal proof)."
            if rev_match
            else "Tenant-scoped prior summary from DIFFERENT source revision (stale revision; requires full revalidation)."
        )
        hits.append(
            KnowledgeHit(
                source_kind="verified_summary",
                doc_id=str(row.get("summary_id")),
                title=f"Prior verified incident {row.get('incident_id')}",
                section=str(row.get("signature") or "verified_summary"),
                snippet=guard.scrub(str(row.get("summary_text") or ""), max_chars=400).scrubbed_text,
                last_updated=str(row.get("verified_at") or ""),
                score=s,
                tenant_id=tenant_id,
                source_revision=str(row.get("source_revision") or ""),
                revision_matches=rev_match,
                requires_revalidation=True,
                standalone_causal_proof=False,
                backend="lexical",
                provenance_note=note,
            )
        )
    return hits


def chroma_available() -> bool:
    """Return True only when chromadb is installed and explicitly enabled."""
    enabled = os.getenv("CAUSECALL_CHROMA_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
    return enabled and importlib.util.find_spec("chromadb") is not None


def rebuild_chroma_cache(
    store: StateStore,
    *,
    tenant_id: str,
    persist_dir: Optional[str | Path] = None,
) -> dict[str, Any]:
    """Rebuild optional derived Chroma cache strictly partitioned by tenant_id."""
    if not chroma_available():
        return {
            "rebuilt": False,
            "backend": "lexical",
            "reason": "chromadb optional dependency not installed or CAUSECALL_CHROMA_ENABLED!=true",
        }
    import chromadb  # type: ignore[import]

    target_dir = str(persist_dir or os.getenv("CAUSECALL_CHROMA_DIR", "data/chroma_cache"))
    client = chromadb.PersistentClient(path=target_dir)
    col_name = f"causecall_{re.sub(r'[^a-zA-Z0-9_-]', '_', tenant_id)}"
    try:
        client.delete_collection(col_name)
    except Exception:
        pass
    col = client.get_or_create_collection(name=col_name)

    docs: list[str] = []
    metadatas: list[dict[str, str]] = []
    ids: list[str] = []

    for idx, chunk in enumerate(load_english_runbooks()):
        docs.append(f"{chunk['title']} - {chunk['section']}: {chunk['content'][:400]}")
        metadatas.append(
            {
                "source_kind": "runbook",
                "doc_id": chunk["page_id"],
                "tenant_id": tenant_id,
                "source_revision": "runbook",
            }
        )
        ids.append(f"rb-{idx}-{chunk['page_id']}")

    if hasattr(store, "list_knowledge_summaries"):
        for row in store.list_knowledge_summaries(tenant_id):  # type: ignore[attr-defined]
            if row.get("tenant_id") != tenant_id:
                continue
            docs.append(str(row.get("summary_text") or "")[:400])
            metadatas.append(
                {
                    "source_kind": "verified_summary",
                    "doc_id": str(row.get("summary_id")),
                    "tenant_id": tenant_id,
                    "source_revision": str(row.get("source_revision") or ""),
                }
            )
            ids.append(str(row.get("summary_id")))

    if docs:
        col.add(documents=docs, metadatas=metadatas, ids=ids)
    return {"rebuilt": True, "backend": "chroma+lexical", "collection": col_name, "indexed_count": len(docs)}


def search_knowledge(
    store: StateStore,
    *,
    tenant_id: str,
    query: str,
    source_revision: Optional[str] = None,
    limit: int = 5,
) -> dict[str, Any]:
    """Combined bounded search across English runbooks and tenant-scoped verified summaries."""
    runbook_hits = search_runbooks(query, limit=min(limit, 4))
    summary_hits = search_verified_summaries(
        store,
        tenant_id=tenant_id,
        query=query,
        source_revision=source_revision,
        limit=min(limit, 3),
    )
    combined = (runbook_hits + summary_hits)[: max(1, min(limit, 8))]
    return {
        "backend": "chroma+lexical" if chroma_available() else "lexical",
        "chroma_enabled": chroma_available(),
        "tenant_id": tenant_id,
        "requires_revalidation": True,
        "hits": [h.model_dump(mode="json") for h in combined],
    }

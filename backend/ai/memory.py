"""
AI Memory — lightweight RAG without pgvector.

Stores plain-text memories per user (e.g. "My client Rahul pays late every
month"). Before every agent call, retrieves the top-3 most relevant memories
using keyword overlap scoring and injects them into the LLM system prompt.

This makes Dozi feel like it genuinely knows the user — their clients,
habits, preferences — without any vector database.
"""
import re
from datetime import datetime
from sqlalchemy.orm import Session

import models


_STOP = {"i", "a", "an", "the", "my", "is", "are", "was", "to", "of",
         "and", "or", "in", "on", "for", "with", "at", "by", "it", "me"}


def _keywords(text: str) -> set[str]:
    words = re.findall(r"[a-z]+", text.lower())
    return {w for w in words if w not in _STOP and len(w) > 2}


def save_memory(user_id: str, content: str, db: Session,
                source: str = "user") -> models.Memory:
    """Store a new memory. Deduplicate: skip if very similar text exists."""
    existing = db.query(models.Memory).filter(
        models.Memory.user_id == user_id).all()
    new_kw = _keywords(content)
    for m in existing:
        overlap = len(_keywords(m.content) & new_kw)
        if overlap >= max(3, len(new_kw) * 0.7):
            return m  # similar enough — don't duplicate
    mem = models.Memory(
        user_id=user_id,
        content=content.strip(),
        keywords=" ".join(new_kw),
        source=source,
    )
    db.add(mem)
    db.commit()
    db.refresh(mem)
    return mem


def retrieve_relevant(user_id: str, query: str, db: Session,
                      top_k: int = 3) -> list[str]:
    """Return top-k memory contents most relevant to query."""
    all_mems = db.query(models.Memory).filter(
        models.Memory.user_id == user_id).all()
    if not all_mems:
        return []
    q_kw = _keywords(query)
    scored = []
    for m in all_mems:
        m_kw = set((m.keywords or "").split())
        score = len(q_kw & m_kw)
        if score > 0:
            scored.append((score, m.content))
    scored.sort(reverse=True)
    return [c for _, c in scored[:top_k]]


def list_memories(user_id: str, db: Session) -> list[models.Memory]:
    return db.query(models.Memory).filter(
        models.Memory.user_id == user_id
    ).order_by(models.Memory.created_at.desc()).all()


def delete_memory(memory_id: str, user_id: str, db: Session) -> bool:
    m = db.get(models.Memory, memory_id)
    if not m or m.user_id != user_id:
        return False
    db.delete(m)
    db.commit()
    return True


def build_memory_context(user_id: str, query: str, db: Session) -> str:
    """Return a formatted string to inject into the LLM system prompt."""
    relevant = retrieve_relevant(user_id, query, db)
    if not relevant:
        return ""
    lines = ["Relevant context from user's memory:"]
    for r in relevant:
        lines.append(f"• {r}")
    return "\n".join(lines)

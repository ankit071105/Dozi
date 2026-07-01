"""
Client Health Score — 0 to 100, calculated from real data.

Components:
  • Recency of contact     (40 pts) — more recent = better
  • Payment status         (30 pts) — paid = full, pending/unknown = partial
  • Project status         (20 pts) — active/completed = good, stalled = bad
  • Open pending items     (10 pts) — fewer = better

The score is recalculated on every client fetch and stored in the DB.
"""
from datetime import datetime
from sqlalchemy.orm import Session

import models


def calculate_health_score(client: models.Client, db: Session,
                            now: datetime | None = None) -> int:
    now = now or datetime.now()
    score = 0

    # ── Contact recency (40 pts) ─────────────────────────────────────
    if client.last_contact_at:
        days = (now - client.last_contact_at).days
        if days <= 3:
            score += 40
        elif days <= 7:
            score += 32
        elif days <= 14:
            score += 20
        elif days <= 30:
            score += 10
        else:
            score += 0
    else:
        score += 5  # never contacted but at least they exist

    # ── Payment status (30 pts) ──────────────────────────────────────
    ps = (client.payment_status or "").lower()
    if ps in ("paid", "cleared", "settled"):
        score += 30
    elif ps in ("partial", "pending", "due"):
        score += 15
    elif ps in ("overdue", "late", "unpaid"):
        score += 0
    else:
        score += 20   # unknown — give benefit of the doubt

    # ── Project status (20 pts) ──────────────────────────────────────
    proj = (client.project_status or "").lower()
    if proj in ("completed", "delivered", "done"):
        score += 20
    elif proj in ("active", "ongoing", "in_progress"):
        score += 16
    elif proj in ("paused", "on_hold"):
        score += 8
    elif proj in ("stalled", "cancelled"):
        score += 0
    else:
        score += 12

    # ── Pending items (10 pts) ───────────────────────────────────────
    pending = len(client.pending_items or [])
    if pending == 0:
        score += 10
    elif pending <= 2:
        score += 6
    elif pending <= 5:
        score += 3
    else:
        score += 0

    return min(100, max(0, score))


def score_label(score: int) -> tuple[str, str]:
    """Return (label, hex_colour) for a score."""
    if score >= 75:
        return "Healthy", "#22C58B"
    if score >= 50:
        return "Moderate", "#FFB020"
    if score >= 25:
        return "At Risk", "#FF8C42"
    return "Critical", "#FF5A5F"


def ai_suggested_action(client: models.Client, score: int, user: models.User) -> str:
    """One-line suggested next action for a client."""
    from ai import llm_client
    if llm_client.has_llm():
        try:
            from agents.executors import _persona_modifier
            persona = _persona_modifier(user)
            return llm_client.chat([
                {"role": "system",
                 "content": f"STYLE: {persona} "
                            "Suggest ONE specific, actionable next step in one sentence. "
                            "Be concise. No bullet points."},
                {"role": "user",
                 "content": f"Client: {client.name}, Project: {client.project_name or 'N/A'}, "
                            f"Score: {score}/100, Payment: {client.payment_status}, "
                            f"Last contact: {client.last_contact_at}. "
                            f"Pending: {client.pending_items}"},
            ], temperature=0.4, max_tokens=60)
        except Exception:
            pass
    # Fallback
    if score < 30:
        return f"Reach out to {client.name} immediately — relationship needs attention."
    if score < 60:
        return f"Send {client.name} a quick update to keep momentum going."
    return f"Keep up the great work with {client.name}!"


def refresh_all_scores(user_id: str, db: Session):
    """Recalculate health scores for all clients. Call on every list fetch."""
    clients = db.query(models.Client).filter(
        models.Client.user_id == user_id).all()
    changed = False
    for c in clients:
        new_score = calculate_health_score(c, db)
        if c.relationship_score != new_score:
            c.relationship_score = new_score
            changed = True
    if changed:
        db.commit()

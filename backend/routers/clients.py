"""Lightweight built-in CRM with health scores and AI-suggested actions."""
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session
from typing import Optional

from database import get_db
from deps import get_current_user
import models, schemas
from ai.health_score import (calculate_health_score, score_label,
                              ai_suggested_action, refresh_all_scores)

router = APIRouter(prefix="/clients", tags=["clients"])


def _enrich(c: models.Client, user: models.User) -> dict:
    score = c.relationship_score or 0
    label, color = score_label(score)
    days_since = None
    if c.last_contact_at:
        days_since = (datetime.now() - c.last_contact_at).days
    return {
        "id": c.id, "name": c.name, "email": c.email, "company": c.company,
        "project_name": c.project_name, "project_status": c.project_status,
        "payment_status": c.payment_status, "notes": c.notes,
        "last_contact_at": c.last_contact_at,
        "pending_items": c.pending_items or [],
        "health_score": score,
        "health_label": label,
        "health_color": color,
        "days_since_contact": days_since,
        "suggested_action": ai_suggested_action(c, score, user),
    }


@router.get("")
def list_clients(user=Depends(get_current_user), db: Session = Depends(get_db)):
    refresh_all_scores(user.id, db)
    clients = db.query(models.Client).filter(models.Client.user_id == user.id)\
        .order_by(models.Client.relationship_score.asc()).all()
    return [_enrich(c, user) for c in clients]


@router.post("")
def create_client(data: schemas.ClientIn,
                  user=Depends(get_current_user), db: Session = Depends(get_db)):
    """Create a new client OR merge into the existing one with the same email.

    Prevents the bug where re-saying "add client X with email Y" creates a
    duplicate row. If a client with the same (lowercased) email already
    exists for this user, we update its non-empty fields and return it
    instead of inserting a new row.
    """
    payload = data.model_dump()
    incoming_email = (payload.get("email") or "").strip().lower()

    if incoming_email:
        existing = db.query(models.Client).filter(
            models.Client.user_id == user.id,
            models.Client.email.isnot(None),
        ).all()
        match = next((c for c in existing
                      if (c.email or "").strip().lower() == incoming_email), None)
        if match:
            # Merge: only overwrite fields the caller actually provided
            for k, v in payload.items():
                if v is None or v == "" or v == []:
                    continue
                # Don't change the email itself (we keyed on it)
                if k == "email":
                    continue
                setattr(match, k, v)
            match.relationship_score = calculate_health_score(match, db)
            db.commit(); db.refresh(match)
            return _enrich(match, user)

    c = models.Client(user_id=user.id, **payload)
    c.relationship_score = calculate_health_score(c, db)
    db.add(c); db.commit(); db.refresh(c)
    return _enrich(c, user)


class ClientUpdate(BaseModel):
    last_contact_at: Optional[datetime] = None
    payment_status: Optional[str] = None
    project_status: Optional[str] = None
    notes: Optional[str] = None
    pending_items: Optional[list] = None


@router.patch("/{cid}")
def update_client(cid: str, data: ClientUpdate,
                  user=Depends(get_current_user), db: Session = Depends(get_db)):
    c = db.get(models.Client, cid)
    if not c or c.user_id != user.id:
        raise HTTPException(404, "Client not found")
    for k, v in data.model_dump(exclude_none=True).items():
        setattr(c, k, v)
    c.relationship_score = calculate_health_score(c, db)
    db.commit(); db.refresh(c)
    return _enrich(c, user)


@router.post("/{cid}/contacted")
def mark_contacted(cid: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    """Quick tap to record that you spoke to this client today."""
    c = db.get(models.Client, cid)
    if not c or c.user_id != user.id:
        raise HTTPException(404, "Client not found")
    c.last_contact_at = datetime.now()
    c.relationship_score = calculate_health_score(c, db)
    db.commit(); db.refresh(c)
    return _enrich(c, user)


@router.delete("/{cid}")
def delete_client(cid: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    c = db.get(models.Client, cid)
    if not c or c.user_id != user.id:
        raise HTTPException(404, "Client not found")
    db.delete(c); db.commit()
    return {"ok": True}


@router.get("/weekly-report")
def weekly_report(user=Depends(get_current_user), db: Session = Depends(get_db)):
    from ai.weekly_report import get_latest_report
    r = get_latest_report(user.id, db)
    if not r:
        return {"available": False}
    return {
        "available": True,
        "week_start": r.week_start,
        "tasks_completed": r.tasks_completed,
        "tasks_missed": r.tasks_missed,
        "emails_sent": r.emails_sent,
        "automations_ran": r.automations_ran,
        "productivity_score": r.productivity_score,
        "ai_tip": r.ai_tip,
        "report_html": r.report_html,
        "created_at": r.created_at,
    }


@router.post("/dedupe")
def dedupe_clients(user=Depends(get_current_user), db: Session = Depends(get_db)):
    """One-shot cleanup: collapse all duplicate client rows by email.

    For each set of clients sharing the same lowercased email, the OLDEST
    row is kept and the others are deleted. Useful right after the dedupe
    fix is applied — call this once to clean up the existing duplicates.
    """
    all_clients = db.query(models.Client).filter(
        models.Client.user_id == user.id).order_by(models.Client.created_at).all()

    seen: dict[str, str] = {}   # email -> kept_client_id
    deleted = 0
    for c in all_clients:
        email_lower = (c.email or "").strip().lower()
        if not email_lower:
            continue
        if email_lower in seen:
            db.delete(c)
            deleted += 1
        else:
            seen[email_lower] = c.id
    db.commit()
    return {"ok": True, "deleted_duplicates": deleted,
            "remaining_clients": len(seen)}

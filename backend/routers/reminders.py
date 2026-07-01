"""Reminder CRUD + done/snooze/mute. Scoped to current user."""
from datetime import datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from database import get_db
from deps import get_current_user
import models, schemas

router = APIRouter(prefix="/reminders", tags=["reminders"])


def _get(db, user, rid) -> models.Reminder:
    r = db.get(models.Reminder, rid)
    if not r or r.user_id != user.id:
        raise HTTPException(404, "Reminder not found")
    return r


@router.get("", response_model=list[schemas.ReminderOut])
def list_reminders(status: str | None = None,
                   user=Depends(get_current_user), db: Session = Depends(get_db)):
    q = db.query(models.Reminder).filter(models.Reminder.user_id == user.id,
                                         models.Reminder.status != "deleted")
    if status:
        q = q.filter(models.Reminder.status == status)
    return q.order_by(models.Reminder.scheduled_at.asc().nullslast()).all()


@router.post("", response_model=schemas.ReminderOut)
def create_reminder(data: schemas.ReminderIn,
                    user=Depends(get_current_user), db: Session = Depends(get_db)):
    r = models.Reminder(user_id=user.id, **data.model_dump())
    db.add(r); db.commit(); db.refresh(r)
    return r


@router.post("/{rid}/done", response_model=schemas.ReminderOut)
def done(rid: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    r = _get(db, user, rid); r.status = "done"
    db.commit(); db.refresh(r)
    return r


@router.post("/{rid}/snooze", response_model=schemas.ReminderOut)
def snooze(rid: str, minutes: int = 60,
           user=Depends(get_current_user), db: Session = Depends(get_db)):
    r = _get(db, user, rid)
    r.status = "snoozed"; r.snoozed_until = datetime.utcnow() + timedelta(minutes=minutes)
    db.commit(); db.refresh(r)
    return r


@router.post("/{rid}/mute", response_model=schemas.ReminderOut)
def mute(rid: str, days: int = 7,
         user=Depends(get_current_user), db: Session = Depends(get_db)):
    r = _get(db, user, rid)
    r.status = "muted"; r.muted_until = datetime.utcnow() + timedelta(days=days)
    db.commit(); db.refresh(r)
    return r


@router.delete("/{rid}")
def soft_delete(rid: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    r = _get(db, user, rid); r.status = "deleted"; r.deleted_at = datetime.utcnow()
    db.commit()
    return {"ok": True}

"""
Automations router — create, list, pause, resume, delete, view logs.

Automation types supported:
  recurring_email  — email a recipient on a schedule with AI-written body
  recurring_reminder — create a reminder on a schedule
  daily_briefing   — (built into scheduler, managed via /auth/briefing-time)

The scheduler picks up active, unpaused automations and runs them when due.
"""
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session
from typing import Optional

from database import get_db
from deps import get_current_user
import models

router = APIRouter(prefix="/automations", tags=["automations"])


class AutomationIn(BaseModel):
    name: str
    trigger_type: str = "schedule"      # "schedule" | "interval"
    action_type: str                    # "recurring_email" | "recurring_reminder"
    # interval trigger
    interval_minutes: Optional[int] = None   # 1,5,10,30,60,360,720,1440,2880,custom
    # schedule trigger
    frequency: str = "daily"
    day_of_week: Optional[str] = None
    time_of_day: str = "09:00"
    # action
    prompt: str
    recipient_email: Optional[str] = None
    ends_at: Optional[datetime] = None


class AutomationOut(BaseModel):
    id: str
    name: str
    action_type: str
    frequency: str
    time_of_day: str
    day_of_week: Optional[str]
    prompt: str
    recipient_email: Optional[str]
    is_active: bool
    is_paused: bool
    run_count: int
    last_ran_at: Optional[datetime]
    created_at: datetime

    class Config:
        from_attributes = True


def _to_out(a: models.Automation) -> dict:
    tc = a.trigger_config or {}
    ac = a.action_config or {}
    is_interval = tc.get("trigger_type") == "interval"
    return {
        "id": a.id,
        "name": a.name,
        "action_type": a.action_type,
        "trigger_type": tc.get("trigger_type", "schedule"),
        "interval_minutes": tc.get("interval_minutes") if is_interval else None,
        "frequency": tc.get("frequency", "daily"),
        "time_of_day": tc.get("time_of_day", "09:00"),
        "day_of_week": tc.get("day_of_week"),
        "prompt": ac.get("prompt", ""),
        "recipient_email": ac.get("recipient_email"),
        "is_active": a.is_active,
        "is_paused": a.is_paused,
        "run_count": a.run_count,
        "last_ran_at": a.last_ran_at,
        "created_at": a.created_at,
    }


@router.get("")
def list_automations(user=Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.query(models.Automation).filter(
        models.Automation.user_id == user.id
    ).order_by(models.Automation.created_at.desc()).all()
    return [_to_out(a) for a in rows]


@router.post("")
def create_automation(data: AutomationIn,
                      user=Depends(get_current_user), db: Session = Depends(get_db)):
    if data.trigger_type == "interval":
        trigger_config = {
            "trigger_type": "interval",
            "interval_minutes": data.interval_minutes or 60,
        }
    else:
        trigger_config = {
            "trigger_type": "schedule",
            "frequency": data.frequency,
            "time_of_day": data.time_of_day,
            "day_of_week": data.day_of_week,
        }
    a = models.Automation(
        user_id=user.id,
        name=data.name,
        trigger_type=data.trigger_type,
        trigger_config=trigger_config,
        action_type=data.action_type,
        action_config={
            "prompt": data.prompt,
            "recipient_email": data.recipient_email,
        },
        is_active=True,
        is_paused=False,
    )
    db.add(a); db.commit(); db.refresh(a)
    return _to_out(a)


@router.post("/{aid}/pause")
def pause(aid: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    a = db.get(models.Automation, aid)
    if not a or a.user_id != user.id:
        raise HTTPException(404)
    a.is_paused = True
    db.commit()
    return {"ok": True}


@router.post("/{aid}/resume")
def resume(aid: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    a = db.get(models.Automation, aid)
    if not a or a.user_id != user.id:
        raise HTTPException(404)
    a.is_paused = False
    db.commit()
    return {"ok": True}


@router.delete("/{aid}")
def delete(aid: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    a = db.get(models.Automation, aid)
    if not a or a.user_id != user.id:
        raise HTTPException(404)
    db.delete(a)
    db.commit()
    return {"ok": True}


@router.get("/{aid}/logs")
def logs(aid: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    a = db.get(models.Automation, aid)
    if not a or a.user_id != user.id:
        raise HTTPException(404)
    rows = db.query(models.AutomationLog).filter(
        models.AutomationLog.automation_id == aid
    ).order_by(models.AutomationLog.ran_at.desc()).limit(20).all()
    return [{"ran_at": r.ran_at, "status": r.status, "result": r.result_summary}
            for r in rows]

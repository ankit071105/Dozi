"""Task CRUD + status controls. All scoped to the current user."""
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from database import get_db
from deps import get_current_user
import models, schemas

router = APIRouter(prefix="/tasks", tags=["tasks"])


def _get(db, user, task_id) -> models.Task:
    t = db.get(models.Task, task_id)
    if not t or t.user_id != user.id:
        raise HTTPException(404, "Task not found")
    return t


@router.get("", response_model=list[schemas.TaskOut])
def list_tasks(status: str | None = None,
               user: models.User = Depends(get_current_user),
               db: Session = Depends(get_db)):
    q = db.query(models.Task).filter(models.Task.user_id == user.id,
                                     models.Task.status != "deleted")
    if status:
        q = q.filter(models.Task.status == status)
    return q.order_by(models.Task.is_pinned.desc(), models.Task.created_at.desc()).all()


@router.post("", response_model=schemas.TaskOut)
def create_task(data: schemas.TaskIn,
                user: models.User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    t = models.Task(user_id=user.id, **data.model_dump())
    db.add(t); db.commit(); db.refresh(t)
    return t


@router.patch("/{task_id}", response_model=schemas.TaskOut)
def update_task(task_id: str, data: schemas.TaskUpdate,
                user: models.User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    t = _get(db, user, task_id)
    for k, v in data.model_dump(exclude_none=True).items():
        setattr(t, k, v)
    db.commit(); db.refresh(t)
    return t


@router.post("/{task_id}/complete", response_model=schemas.TaskOut)
def complete(task_id: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    t = _get(db, user, task_id)
    t.status = "completed"; t.completed_at = datetime.utcnow()
    db.commit(); db.refresh(t)
    return t


@router.post("/{task_id}/incomplete", response_model=schemas.TaskOut)
def incomplete(task_id: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    t = _get(db, user, task_id)
    t.status = "pending"; t.completed_at = None
    db.commit(); db.refresh(t)
    return t


@router.post("/{task_id}/pin", response_model=schemas.TaskOut)
def pin(task_id: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    t = _get(db, user, task_id)
    t.is_pinned = not t.is_pinned
    db.commit(); db.refresh(t)
    return t


@router.delete("/{task_id}")
def soft_delete(task_id: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    t = _get(db, user, task_id)
    t.status = "deleted"; t.deleted_at = datetime.utcnow()
    db.commit()
    return {"ok": True}

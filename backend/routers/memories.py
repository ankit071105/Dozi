"""Memories CRUD — let the user see/add/delete their stored memories."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from database import get_db
from deps import get_current_user
import models
from ai.memory import save_memory, list_memories, delete_memory

router = APIRouter(prefix="/memories", tags=["memories"])


class MemoryIn(BaseModel):
    content: str


@router.get("")
def get_memories(user=Depends(get_current_user), db: Session = Depends(get_db)):
    return [{"id": m.id, "content": m.content, "source": m.source,
             "created_at": m.created_at} for m in list_memories(user.id, db)]


@router.post("")
def add_memory(data: MemoryIn, user=Depends(get_current_user),
               db: Session = Depends(get_db)):
    m = save_memory(user.id, data.content, db)
    return {"id": m.id, "content": m.content, "message": "Memory saved."}


@router.delete("/{mid}")
def del_memory(mid: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    if not delete_memory(mid, user.id, db):
        raise HTTPException(404, "Memory not found")
    return {"ok": True}

"""Pydantic schemas (API contracts). Keep these in sync with the Flutter models."""
from datetime import datetime
from typing import Optional
from pydantic import BaseModel, EmailStr, ConfigDict


# ── Auth ────────────────────────────────────────────────────────────
class RegisterIn(BaseModel):
    name: str
    email: EmailStr
    password: str


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: str
    name: str


# ── Agent ───────────────────────────────────────────────────────────
class AskIn(BaseModel):
    message: str
    history: list[dict] = []   # [{"role": "user"/"assistant", "text": "..."}]


class AskOut(BaseModel):
    intent: dict
    result: dict


# ── Tasks ───────────────────────────────────────────────────────────
class TaskIn(BaseModel):
    title: str
    description: str = ""
    priority: str = "medium"
    due_date: Optional[datetime] = None
    reminder_count: int = 1           # 1 | 2 | 3 (custom uses reminder_gaps)
    reminder_gaps: list[int] = []     # custom gaps in minutes before due


class TaskUpdate(BaseModel):
    title: Optional[str] = None
    priority: Optional[str] = None
    due_date: Optional[datetime] = None
    is_pinned: Optional[bool] = None
    reminder_count: Optional[int] = None
    reminder_gaps: Optional[list[int]] = None


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    title: str
    description: str
    subtasks: list
    priority: str
    status: str
    due_date: Optional[datetime]
    is_pinned: bool
    reminder_count: int = 1
    reminder_gaps: list = []
    created_at: datetime


# ── Reminders ───────────────────────────────────────────────────────
class ReminderIn(BaseModel):
    title: str
    notes: str = ""
    scheduled_at: Optional[datetime] = None
    recurrence: str = "none"


class ReminderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    title: str
    notes: str
    scheduled_at: Optional[datetime]
    recurrence: str
    status: str
    created_at: datetime


# ── Clients ─────────────────────────────────────────────────────────
class ClientIn(BaseModel):
    name: str
    email: str = ""
    company: str = ""
    project_name: str = ""
    notes: str = ""


class ClientOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    email: str
    company: str
    project_name: str
    project_status: str
    payment_status: str
    relationship_score: int
    last_contact_at: Optional[datetime]
    notes: str


# ── Notifications ───────────────────────────────────────────────────
class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    title: str
    body: str
    type: str
    is_read: bool
    created_at: datetime

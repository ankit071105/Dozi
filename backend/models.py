"""All ORM models. JSON columns work on both SQLite and Postgres."""
import uuid
from datetime import datetime

from sqlalchemy import (
    Column, String, Text, Boolean, Integer, Float, DateTime, ForeignKey, JSON
)
from sqlalchemy.orm import relationship

from database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


class User(Base):
    __tablename__ = "users"
    id = Column(String, primary_key=True, default=_uuid)
    name = Column(String, nullable=False)
    email = Column(String, unique=True, index=True, nullable=False)
    password_hash = Column(String, nullable=False)
    email_verified = Column(Boolean, default=False)
    # AI coworker customization (set during onboarding)
    ai_name = Column(String, default="Dozi")
    ai_avatar = Column(String, default="sparkle")   # sparkle|male1|male2|female1|female2
    ai_role = Column(String, default="assistant")   # assistant|analyst|manager
    ai_personality = Column(String, default="friendly")  # friendly|professional|direct
    language_pref = Column(String, default="en")
    briefing_time = Column(String, default="09:00")
    last_briefed_on = Column(String, default="")
    focus_mode_active = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class OtpCode(Base):
    __tablename__ = "otp_codes"
    id = Column(String, primary_key=True, default=_uuid)
    email = Column(String, index=True, nullable=False)
    code = Column(String, nullable=False)
    purpose = Column(String, default="email_verify")
    expires_at = Column(DateTime, nullable=False)
    used = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class Task(Base):
    __tablename__ = "tasks"
    id = Column(String, primary_key=True, default=_uuid)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title = Column(String, nullable=False)
    description = Column(Text, default="")
    subtasks = Column(JSON, default=list)
    priority = Column(String, default="medium")           # high|medium|low
    status = Column(String, default="pending")            # pending|in_progress|completed|missed|snoozed|deleted
    due_date = Column(DateTime, nullable=True)
    snoozed_until = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    is_pinned = Column(Boolean, default=False)
    deleted_at = Column(DateTime, nullable=True)
    due_alerted = Column(Boolean, default=False)   # set once a 'due soon' alert fired
    reminder_count = Column(Integer, default=1)     # 1|2|3|custom
    reminder_gaps  = Column(JSON, default=list)     # [minutes_before, ...] e.g. [15,5,2]
    mark_complete_notified = Column(Boolean, default=False)  # popup fired after due
    created_at = Column(DateTime, default=datetime.utcnow)


class Reminder(Base):
    __tablename__ = "reminders"
    id = Column(String, primary_key=True, default=_uuid)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    task_id = Column(String, ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True)
    title = Column(String, nullable=False)
    notes = Column(Text, default="")
    scheduled_at = Column(DateTime, nullable=True)
    recurrence = Column(String, default="none")           # none|daily|weekly|custom
    recurrence_config = Column(JSON, default=dict)
    status = Column(String, default="active")             # active|done|missed|snoozed|muted|deleted
    snoozed_until = Column(DateTime, nullable=True)
    muted_until = Column(DateTime, nullable=True)
    last_fired_at = Column(DateTime, nullable=True)
    deleted_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class Automation(Base):
    __tablename__ = "automations"
    id = Column(String, primary_key=True, default=_uuid)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name = Column(String, nullable=False)
    trigger_type = Column(String)                         # time|condition|payment|recurring
    trigger_config = Column(JSON, default=dict)
    action_type = Column(String)                          # send_email|reminder|...
    action_config = Column(JSON, default=dict)
    is_active = Column(Boolean, default=True)
    is_paused = Column(Boolean, default=False)
    last_ran_at = Column(DateTime, nullable=True)
    run_count = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)


class Client(Base):
    __tablename__ = "clients"
    id = Column(String, primary_key=True, default=_uuid)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name = Column(String, nullable=False)
    email = Column(String, default="")
    phone = Column(String, default="")
    company = Column(String, default="")
    project_name = Column(String, default="")
    project_status = Column(String, default="active")
    last_contact_at = Column(DateTime, nullable=True)
    pending_items = Column(JSON, default=list)
    payment_status = Column(String, default="unknown")
    relationship_score = Column(Integer, default=70)
    notes = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)


class EmailLog(Base):
    __tablename__ = "email_logs"
    id = Column(String, primary_key=True, default=_uuid)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    client_id = Column(String, ForeignKey("clients.id", ondelete="SET NULL"), nullable=True)
    to_email = Column(String)
    subject = Column(String)
    body = Column(Text)
    sent_at = Column(DateTime, default=datetime.utcnow)
    reply_received = Column(Boolean, default=False)
    reply_at = Column(DateTime, nullable=True)


class Notification(Base):
    __tablename__ = "notifications"
    id = Column(String, primary_key=True, default=_uuid)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title = Column(String)
    body = Column(Text, default="")
    type = Column(String, default="reminder")             # reminder|task|briefing|report|nudge
    scheduled_at = Column(DateTime, nullable=True)
    delivered_at = Column(DateTime, nullable=True)
    is_delivered = Column(Boolean, default=False)
    is_read = Column(Boolean, default=False)
    action_payload = Column(JSON, default=dict)
    created_at = Column(DateTime, default=datetime.utcnow)


class Connector(Base):
    __tablename__ = "connectors"
    id = Column(String, primary_key=True, default=_uuid)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    type = Column(String, default="gmail")                # gmail only for now
    gmail_access_token = Column(Text, default="")         # ENCRYPTED
    gmail_refresh_token = Column(Text, default="")        # ENCRYPTED
    gmail_email = Column(String, default="")
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class Memory(Base):
    __tablename__ = "memories"
    id = Column(String, primary_key=True, default=_uuid)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    content = Column(Text, nullable=False)        # "My client Rahul always pays late"
    keywords = Column(Text, default="")           # space-separated for keyword search
    source = Column(String, default="user")       # user | auto
    created_at = Column(DateTime, default=datetime.utcnow)


class ChatFile(Base):
    """Files uploaded via chat composer. Stored on Drive AND indexed locally
    so subsequent chat turns can answer questions about them (mini-RAG).
    Auto-pruned in scheduler — keeps the last 30 days per user."""
    __tablename__ = "chat_files"
    id = Column(String, primary_key=True, default=_uuid)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    drive_file_id = Column(String, default="")   # ID in user's Google Drive
    filename = Column(String, default="upload")
    mime_type = Column(String, default="")
    web_view_link = Column(String, default="")   # https://drive.google.com/file/d/.../view
    extracted_text = Column(Text, default="")    # first ~20KB of text content
    summary = Column(Text, default="")           # one-line AI summary for retrieval
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class WeeklyReport(Base):
    __tablename__ = "weekly_reports"
    id = Column(String, primary_key=True, default=_uuid)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    week_start = Column(String)                   # YYYY-MM-DD of Monday
    tasks_completed = Column(Integer, default=0)
    tasks_missed = Column(Integer, default=0)
    emails_sent = Column(Integer, default=0)
    automations_ran = Column(Integer, default=0)
    productivity_score = Column(Float, default=0.0)
    ai_tip = Column(Text, default="")
    report_html = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)


class AutomationLog(Base):
    __tablename__ = "automation_logs"
    id = Column(String, primary_key=True, default=_uuid)
    automation_id = Column(String, ForeignKey("automations.id", ondelete="CASCADE"))
    ran_at = Column(DateTime, default=datetime.utcnow)
    status = Column(String, default="success")   # success | failed | skipped
    result_summary = Column(Text, default="")

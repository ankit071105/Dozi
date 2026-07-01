"""
Smart Nudge Engine — proactive, condition-based AI alerts.

Unlike reminders (which fire at a set time), nudges fire when Dozi
*notices something* in the user's data:

  • Productivity stall:  tasks pending but none completed in 3+ days
  • Overdue pile-up:     3+ overdue tasks accumulating
  • Client silence:      no contact with a client in 10+ days
  • Deadline cluster:    3+ tasks due within the next 24h
  • Empty week ahead:    no tasks scheduled for tomorrow

The AI writes a short, personal, actionable nudge message.
Nudges run once per day per user (deduplicated by last_nudged_on).
"""
from datetime import datetime, timedelta
from sqlalchemy.orm import Session

import models
from ai import llm_client


def _write_nudge(situation: str, user: models.User, detail: str) -> str:
    user_name = user.name
    if llm_client.has_llm():
        try:
            from agents.executors import _persona_modifier
            ai_name = getattr(user, "ai_name", "Dozi") or "Dozi"
            persona = _persona_modifier(user)
            return llm_client.chat([
                {"role": "system",
                 "content": f"You are {ai_name}, the user's AI coworker. "
                            f"STYLE: {persona} "
                            "Write a short, direct nudge notification (1-2 sentences). "
                            "Address the user by name. Be specific and actionable. "
                            "No emojis. Sound like a helpful colleague."},
                {"role": "user",
                 "content": f"User: {user_name}\nSituation: {situation}\nDetail: {detail}"},
            ], temperature=0.5, max_tokens=80)
        except Exception:
            pass
    # Fallback messages
    fallbacks = {
        "stall": f"{user_name}, you haven't completed a task in 3 days. Pick one small task and finish it today.",
        "overdue": f"{user_name}, you have overdue tasks piling up. Take 10 minutes now to either complete or reschedule them.",
        "client_silence": f"{user_name}, you haven't reached out to {detail} in over 10 days. A quick check-in could go a long way.",
        "cluster": f"{user_name}, you have several tasks due soon. Prioritise now to avoid a last-minute rush.",
        "empty": f"{user_name}, tomorrow looks empty on your schedule. Take a moment to plan ahead.",
    }
    return fallbacks.get(situation, f"{user_name}, Dozi noticed something worth your attention: {detail}")


def run_nudges(user: models.User, db: Session, now: datetime | None = None) -> int:
    """Check conditions and fire nudges. Returns number of nudges sent."""
    now = now or datetime.now()
    today_str = now.strftime("%Y-%m-%d")

    if (getattr(user, "last_nudged_on", "") or "") == today_str:
        return 0  # already nudged today

    nudges_sent = 0

    def push(title: str, body: str):
        nonlocal nudges_sent
        db.add(models.Notification(
            user_id=user.id, title=title, body=body, type="nudge",
            delivered_at=now, is_delivered=True,
        ))
        nudges_sent += 1

    tasks = db.query(models.Task).filter(
        models.Task.user_id == user.id,
        models.Task.status.notin_(["completed", "deleted"]),
    ).all()

    # ── 1. Productivity stall: pending tasks but none completed in 3 days ──
    three_days_ago = now - timedelta(days=3)
    recently_completed = db.query(models.Task).filter(
        models.Task.user_id == user.id,
        models.Task.status == "completed",
        models.Task.completed_at >= three_days_ago,
    ).count()
    if len(tasks) >= 2 and recently_completed == 0:
        msg = _write_nudge("stall", user, f"{len(tasks)} open tasks, 0 completed in 3 days")
        push("Time to get moving", msg)

    # ── 2. Overdue pile-up: 3+ overdue tasks ───────────────────────────────
    overdue = [t for t in tasks if t.due_date and t.due_date < now]
    if len(overdue) >= 3:
        titles = ", ".join(t.title for t in overdue[:3])
        msg = _write_nudge("overdue", user, f"Overdue: {titles}")
        push("Overdue tasks piling up", msg)

    # ── 3. Deadline cluster: 3+ tasks due in next 24h ──────────────────────
    tomorrow = now + timedelta(hours=24)
    due_soon = [t for t in tasks if t.due_date and now < t.due_date <= tomorrow]
    if len(due_soon) >= 3:
        msg = _write_nudge("cluster", user,
                           f"{len(due_soon)} tasks due in 24h: {', '.join(t.title for t in due_soon[:3])}")
        push("Busy day ahead", msg)

    # ── 4. Client silence: no contact in 10+ days ──────────────────────────
    ten_days_ago = now - timedelta(days=10)
    silent_clients = db.query(models.Client).filter(
        models.Client.user_id == user.id,
        models.Client.last_contact_at.isnot(None),
        models.Client.last_contact_at < ten_days_ago,
    ).limit(2).all()
    for client in silent_clients:
        days = (now - client.last_contact_at).days
        msg = _write_nudge("client_silence", user,
                           f"{client.name} — {days} days since last contact")
        push(f"Check in with {client.name}", msg)

    # ── 5. Empty week ahead: no tasks for tomorrow ─────────────────────────
    tomorrow_start = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0)
    tomorrow_end = tomorrow_start.replace(hour=23, minute=59, second=59)
    tomorrow_tasks = [t for t in tasks
                      if t.due_date and tomorrow_start <= t.due_date <= tomorrow_end]
    if len(tasks) > 0 and len(tomorrow_tasks) == 0 and now.hour >= 18:
        msg = _write_nudge("empty", user, "nothing scheduled for tomorrow")
        push("Plan tomorrow", msg)

    if nudges_sent > 0:
        try:
            user.last_nudged_on = today_str
        except Exception:
            pass
        db.commit()

    return nudges_sent

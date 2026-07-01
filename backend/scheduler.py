"""
APScheduler engine — Dozi's own calendar (no Google Calendar API).

Every minute it:
  1. Fires due reminders  -> in-app Notification + email to you.
  2. Alerts tasks due within the next 10 minutes -> Notification + email (once).
Recurring reminders are re-scheduled to their next occurrence.

Times are handled in LOCAL time (datetime.now()) so what you pick in the app
is what fires — no timezone surprises for a single-region demo.

Email is sent only if Gmail is connected; otherwise you still get the in-app
notification. (FCM phone-push when the app is closed is a separate add-on.)
"""
import logging
from datetime import datetime, timedelta

from apscheduler.schedulers.background import BackgroundScheduler

from config import settings
from database import SessionLocal
import models

log = logging.getLogger("dozi.scheduler")
scheduler = BackgroundScheduler(timezone=settings.TIMEZONE)

_RECUR = {"daily": timedelta(days=1), "weekly": timedelta(weeks=1)}
TASK_ALERT_LEAD_MIN = 10  # alert this many minutes before a task is due


def _email_user(db, user, subject, body):
    """Best-effort: email the user via their connected Gmail. Never raises."""
    try:
        from agents.executors import _gmail_connector, _send_via_gmail
        conn = _gmail_connector(user, db)
        if conn and user.email:
            _send_via_gmail(conn, user.email, subject, body)
            return True
    except Exception as e:  # noqa: BLE001
        log.warning("reminder email failed: %s", e)
    return False


def _notify(db, user_id, title, body, ntype, payload):
    db.add(models.Notification(
        user_id=user_id, title=title, body=body, type=ntype,
        delivered_at=datetime.now(), is_delivered=True, action_payload=payload,
    ))


def _tick():
    db = SessionLocal()
    try:
        now = datetime.now()

        # ── 1. Due reminders ─────────────────────────────────────────
        due = db.query(models.Reminder).filter(
            models.Reminder.status == "active",
            models.Reminder.scheduled_at.isnot(None),
            models.Reminder.scheduled_at <= now,
        ).all()

        for r in due:
            user = db.get(models.User, r.user_id)
            _notify(db, r.user_id, "Reminder", r.title, "reminder", {"reminder_id": r.id})
            if user:
                _email_user(db, user,
                            f"⏰ Reminder: {r.title}",
                            f"Hi {user.name},\n\nThis is your Dozi reminder:\n\n"
                            f"• {r.title}\n\n— Dozi")
            r.last_fired_at = now
            step = _RECUR.get(r.recurrence)
            if step:
                r.scheduled_at = r.scheduled_at + step   # keep recurring
            else:
                r.status = "done"                        # one-off complete

        # ── 2. Multi-reminder for tasks ──────────────────────────────
        # Default gaps (minutes before due): 1→[2], 2→[10,2], 3→[15,5,2]
        DEFAULT_GAPS = {1: [2], 2: [10, 2], 3: [15, 5, 2]}

        active_tasks = db.query(models.Task).filter(
            models.Task.status.in_(["pending", "in_progress"]),
            models.Task.due_date.isnot(None),
        ).all()

        for t in active_tasks:
            if not t.due_date:
                continue
            count = getattr(t, "reminder_count", 1) or 1
            gaps  = getattr(t, "reminder_gaps", None) or DEFAULT_GAPS.get(count, [2])
            user  = db.get(models.User, t.user_id)

            # Fire each gap if we're within that window (±1 min tolerance)
            for gap_min in gaps:
                fire_at = t.due_date - timedelta(minutes=gap_min)
                diff    = abs((now - fire_at).total_seconds())
                if diff <= 60:   # within the 1-min scheduler tick
                    ai_name = getattr(user, "ai_name", "Dozi") if user else "Dozi"
                    label   = f"in {gap_min} min" if gap_min > 1 else "in 1 min"
                    _notify(db, t.user_id,
                            f"⏰ Task due {label}",
                            f"{t.title} — due {label}",
                            "task", {"task_id": t.id})
                    if user and gap_min == min(gaps):
                        # Only email on the last (closest) reminder
                        _email_user(db, user,
                                    f"⏰ Task due soon: {t.title}",
                                    f"Hi {user.name},\n\n"
                                    f"Your task '{t.title}' is due in {gap_min} minutes.\n\n"
                                    f"— {ai_name}")
                    if not getattr(t, "due_alerted", False):
                        t.due_alerted = True

            # Mark-complete popup — fires 5 min AFTER due time, once
            after_due = (now - t.due_date).total_seconds()
            notified  = getattr(t, "mark_complete_notified", False)
            if after_due >= 300 and not notified:
                _notify(db, t.user_id,
                        "✅ Did you complete this?",
                        f"Mark '{t.title}' as done?",
                        "mark_complete", {"task_id": t.id})
                t.mark_complete_notified = True

        # ── 3. Daily briefing automation ─────────────────────────────
        hhmm = now.strftime("%H:%M")
        today_str = now.strftime("%Y-%m-%d")
        briefing_users = db.query(models.User).filter(
            models.User.briefing_time == hhmm,
        ).all()
        briefed = 0
        for user in briefing_users:
            if (user.last_briefed_on or "") == today_str:
                continue  # already sent today
            try:
                from agents.executors import build_briefing
                subject, body = build_briefing(user, db)
                _notify(db, user.id, "Daily briefing", body.split("\n\n")[0], "briefing", {})
                _email_user(db, user, subject, body)
                user.last_briefed_on = today_str
                briefed += 1
            except Exception as e:  # noqa: BLE001
                log.warning("briefing failed for %s: %s", user.id, e)

        # ── 4. Run due automations ────────────────────────────────────
        _run_automations(db, now, hhmm)

        # ── 5. Smart nudges (once per day per user) ───────────────────
        from ai.nudge_engine import run_nudges
        for u in db.query(models.User).all():
            try:
                run_nudges(u, db, now)
            except Exception as e:  # noqa: BLE001
                log.warning("nudge failed for %s: %s", u.id, e)

        # ── 6. Weekly report — every Sunday at 20:00 ──────────────────
        if now.weekday() == 6 and hhmm == "20:00":
            from ai.weekly_report import generate_weekly_report
            for u in db.query(models.User).all():
                try:
                    report = generate_weekly_report(u, db, now)
                    _notify(db, u.id, "Weekly Report Ready",
                            f"Score: {report.productivity_score}% | "
                            f"{report.tasks_completed} done, {report.tasks_missed} missed",
                            "report", {"report_id": report.id})
                    _email_user(db, u,
                                "Your Dozi Weekly Report", report.report_html)
                except Exception as e:  # noqa: BLE001
                    log.warning("weekly report failed for %s: %s", u.id, e)
            db.commit()

        if due or briefed:
            db.commit()
            log.info("Fired %d reminder(s), %d briefing(s)",
                     len(due), briefed)
    except Exception as e:  # noqa: BLE001
        log.exception("scheduler tick failed: %s", e)
    finally:
        db.close()


def start():
    if not scheduler.running:
        scheduler.add_job(_tick, "interval", minutes=1, id="dozi_tick",
                          replace_existing=True)
        scheduler.start()
        log.info("Scheduler started (%s)", settings.TIMEZONE)

_WEEKDAY_MAP = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
}


def _automation_due(a: models.Automation, hhmm: str, now: datetime) -> bool:
    tc = a.trigger_config or {}
    trigger_type = tc.get("trigger_type", "schedule")  # schedule | interval

    if trigger_type == "interval":
        interval_minutes = int(tc.get("interval_minutes", 60))
        if not a.last_ran_at:
            return True   # never run yet
        elapsed = (now - a.last_ran_at).total_seconds() / 60
        return elapsed >= interval_minutes

    # schedule-based (original behaviour)
    if tc.get("time_of_day") != hhmm:
        return False
    freq = tc.get("frequency", "daily")
    if freq == "daily":
        return True
    if freq == "weekly":
        day = tc.get("day_of_week", "").lower()
        return _WEEKDAY_MAP.get(day) == now.weekday()
    if freq == "monthly":
        day_num = tc.get("day_of_month", 1)
        return now.day == int(day_num)
    return False


def _run_automations(db, now: datetime, hhmm: str):
    autos = db.query(models.Automation).filter(
        models.Automation.is_active == True,   # noqa: E712
        models.Automation.is_paused == False,  # noqa: E712
    ).all()
    for a in autos:
        if not _automation_due(a, hhmm, now):
            continue
        # dedupe: don't run twice in the same minute
        if a.last_ran_at and a.last_ran_at.strftime("%Y-%m-%d %H:%M") == now.strftime("%Y-%m-%d %H:%M"):
            continue
        user = db.get(models.User, a.user_id)
        if not user:
            continue
        result = "ok"
        try:
            _exec_automation(a, user, db, now)
        except Exception as e:  # noqa: BLE001
            result = f"error: {e}"
            log.warning("automation %s failed: %s", a.id, e)
        db.add(models.AutomationLog(
            automation_id=a.id, ran_at=now, status="success" if result == "ok" else "failed",
            result_summary=result,
        ))
        a.last_ran_at = now
        a.run_count = (a.run_count or 0) + 1
    db.commit()


def _exec_automation(a: models.Automation, user, db, now: datetime):
    ac = a.action_config or {}
    prompt = ac.get("prompt", a.name)

    if a.action_type == "recurring_email":
        recipient = ac.get("recipient_email", user.email)
        from agents.executors import _draft_email, _gmail_connector, _send_via_gmail
        subject, body = _draft_email(recipient, prompt, user)
        conn = _gmail_connector(user, db)
        if conn:
            _send_via_gmail(conn, recipient, subject, body)
        db.add(models.EmailLog(
            user_id=user.id, to_email=recipient, subject=subject, body=body))
        _notify(db, user.id, f"Auto-email sent: {a.name}", f"To: {recipient}", "reminder",
                {"automation_id": a.id})

    elif a.action_type == "recurring_reminder":
        from datetime import timedelta
        when = now + timedelta(minutes=5)
        db.add(models.Reminder(
            user_id=user.id, title=prompt, scheduled_at=when, recurrence="none", status="active",
        ))
        _notify(db, user.id, f"Auto-reminder: {a.name}", prompt, "reminder",
                {"automation_id": a.id})

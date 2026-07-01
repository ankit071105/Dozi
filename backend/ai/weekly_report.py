"""
Weekly Performance Report — generated every Sunday, emailed + stored.

Analyses the full week from the DB:
- Tasks completed vs missed (productivity score)
- Emails sent, automations that ran
- Most productive day
- AI-generated personalised tip for next week
- Full HTML report stored in weekly_reports table
"""
from datetime import datetime, timedelta
from sqlalchemy.orm import Session

import models
from ai import llm_client


def _week_bounds(sunday: datetime) -> tuple[datetime, datetime]:
    """Return (monday_start, sunday_end) for the week ending on sunday."""
    monday = sunday - timedelta(days=6)
    start = monday.replace(hour=0, minute=0, second=0, microsecond=0)
    end = sunday.replace(hour=23, minute=59, second=59, microsecond=0)
    return start, end


def generate_weekly_report(user: models.User, db: Session,
                           now: datetime | None = None) -> models.WeeklyReport:
    now = now or datetime.now()
    start, end = _week_bounds(now)
    week_start_str = start.strftime("%Y-%m-%d")

    # Dedupe: only one report per week
    existing = db.query(models.WeeklyReport).filter(
        models.WeeklyReport.user_id == user.id,
        models.WeeklyReport.week_start == week_start_str,
    ).first()
    if existing:
        return existing

    # Gather data
    all_tasks = db.query(models.Task).filter(
        models.Task.user_id == user.id,
        models.Task.created_at.between(start, end),
    ).all()
    completed = [t for t in all_tasks if t.status == "completed"]
    missed = [t for t in all_tasks if t.status == "missed"]

    emails = db.query(models.EmailLog).filter(
        models.EmailLog.user_id == user.id,
        models.EmailLog.sent_at.between(start, end),
    ).count()

    auto_logs = db.query(models.AutomationLog).join(
        models.Automation,
        models.AutomationLog.automation_id == models.Automation.id,
    ).filter(
        models.Automation.user_id == user.id,
        models.AutomationLog.ran_at.between(start, end),
        models.AutomationLog.status == "success",
    ).count()

    total = len(all_tasks)
    score = round((len(completed) / total * 100) if total > 0 else 0, 1)

    # AI tip
    tip = _ai_tip(user, completed, missed, emails, score)

    # Build HTML report
    html = _build_html(user, start, end, completed, missed, emails, auto_logs, score, tip)

    report = models.WeeklyReport(
        user_id=user.id,
        week_start=week_start_str,
        tasks_completed=len(completed),
        tasks_missed=len(missed),
        emails_sent=emails,
        automations_ran=auto_logs,
        productivity_score=score,
        ai_tip=tip,
        report_html=html,
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    return report


def _ai_tip(user, completed, missed, emails, score) -> str:
    if not llm_client.has_llm():
        if score >= 80:
            return "Great week! Keep the momentum going."
        if score >= 50:
            return "Solid week. Try to tackle one more task each day next week."
        return "Tough week. Start Monday by completing one small task to build momentum."

    try:
        from agents.executors import _persona_modifier
        ai_name = getattr(user, "ai_name", "Dozi") or "Dozi"
        persona = _persona_modifier(user)
        c_titles = ", ".join(t.title for t in completed[:5]) or "none"
        m_titles = ", ".join(t.title for t in missed[:5]) or "none"
        tip = llm_client.chat([
            {"role": "system",
             "content": f"You are {ai_name}, an AI productivity coach. "
                        f"STYLE: {persona} "
                        "Give ONE specific, actionable tip (2-3 sentences max) "
                        "based on this week's data. Be personal, not generic. "
                        "No bullet points. Address the user by name."},
            {"role": "user",
             "content": f"Name: {user.name}. Score: {score}%. "
                        f"Completed: {c_titles}. Missed: {m_titles}. "
                        f"Emails sent: {emails}."},
        ], temperature=0.6, max_tokens=150)
        return tip.strip()
    except Exception:
        return "Review your missed tasks and schedule them for early next week."


def _build_html(user, start, end, completed, missed, emails, autos, score, tip) -> str:
    color = "#22C58B" if score >= 70 else "#FFB020" if score >= 40 else "#FF5A5F"
    c_rows = "".join(
        f'<tr><td><span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:#1E8E5C"></span></td><td>{t.title}</td><td>{t.priority}</td></tr>'
        for t in completed
    ) or "<tr><td colspan='3' style='color:#666'>None this week</td></tr>"
    m_rows = "".join(
        f'<tr><td><span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:#D68D24"></span></td><td>{t.title}</td><td>{t.priority}</td></tr>'
        for t in missed
    ) or "<tr><td colspan='3' style='color:#666'>None.</td></tr>"

    return f"""
<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <style>
    body {{ font-family: -apple-system, Arial, sans-serif; background: #0D0D14;
            color: #F3F3F8; margin: 0; padding: 20px; }}
    .card {{ background: #1A1A28; border-radius: 20px; padding: 28px;
             max-width: 560px; margin: 0 auto; border: 1px solid #26263A; }}
    .score {{ font-size: 64px; font-weight: 900; color: {color};
              text-align: center; margin: 20px 0 4px; }}
    .score-label {{ text-align: center; color: #9A9AAE; margin-bottom: 24px; }}
    h1 {{ font-size: 22px; margin: 0 0 4px; }}
    h2 {{ font-size: 16px; color: #9A9AAE; margin: 20px 0 8px; }}
    .stat-row {{ display: flex; gap: 12px; margin: 16px 0; }}
    .stat {{ flex: 1; background: #26263A; border-radius: 14px; padding: 14px;
             text-align: center; }}
    .stat-n {{ font-size: 28px; font-weight: 800; color: #6C4DF6; }}
    .stat-l {{ font-size: 12px; color: #9A9AAE; margin-top: 2px; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
    td {{ padding: 6px 8px; border-bottom: 1px solid #26263A; }}
    .tip {{ background: linear-gradient(135deg, #6C4DF6, #8E6CF8);
            border-radius: 16px; padding: 18px; margin-top: 20px; }}
    .tip-label {{ font-size: 12px; color: rgba(255,255,255,0.7);
                  font-weight: 700; margin-bottom: 6px; }}
  </style>
</head>
<body>
<div class="card">
  <h1>Weekly Report</h1>
  <p style="color:#9A9AAE; font-size:14px; margin:0">
    {start.strftime('%d %b')} – {end.strftime('%d %b %Y')} &nbsp;•&nbsp; {user.name}
  </p>

  <div class="score">{score}%</div>
  <div class="score-label">Productivity Score</div>

  <div class="stat-row">
    <div class="stat">
      <div class="stat-n">{len(completed)}</div>
      <div class="stat-l">Tasks done</div>
    </div>
    <div class="stat">
      <div class="stat-n" style="color:#FF5A5F">{len(missed)}</div>
      <div class="stat-l">Missed</div>
    </div>
    <div class="stat">
      <div class="stat-n" style="color:#00E0B8">{emails}</div>
      <div class="stat-l">Emails sent</div>
    </div>
    <div class="stat">
      <div class="stat-n" style="color:#FFB020">{autos}</div>
      <div class="stat-l">Auto-runs</div>
    </div>
  </div>

  <h2 style="color:#1E8E5C">Completed</h2>
  <table>{c_rows}</table>

  <h2 style="color:#D68D24">Missed</h2>
  <table>{m_rows}</table>

  <div class="tip">
    <div class="tip-label">Dozi's tip for next week</div>
    <div>{tip}</div>
  </div>
</div>
</body>
</html>"""


def get_latest_report(user_id: str, db: Session) -> models.WeeklyReport | None:
    return db.query(models.WeeklyReport).filter(
        models.WeeklyReport.user_id == user_id,
    ).order_by(models.WeeklyReport.created_at.desc()).first()

"""
Calendar executor — create Google Calendar events with Meet links.

When the agent detects a schedule_meeting intent, this module:
  1. Builds the event payload (title, time, attendees, description)
  2. Requests a Google Meet conference link via conferenceDataVersion=1
  3. Inserts the event into the user's primary calendar
  4. Sends a confirmation email to each attendee with the Meet link + details
  5. Returns a summary for the chat UI

The caller needs only pass the intent dict and the DB session.
"""
from datetime import datetime, timedelta, timezone
from sqlalchemy.orm import Session

import models
from ai import llm_client


# ── public entry point ─────────────────────────────────────────────────────

def schedule_meeting(intent: dict, user: models.User, db: Session) -> dict:
    """
    intent keys used:
      title        – meeting subject (or we infer from recipient)
      recipient    – attendee name or email
      recipient_email – explicit email if parser resolved it
      due_date     – ISO datetime string for the meeting start
      duration_minutes – optional, defaults to 60
      description  – optional agenda text
    """
    conn = _get_connector(user, db)
    if not conn:
        return {"ok": False, "kind": "meeting",
                "message": "Connect your Google account first (Profile → Connect Google)."}

    # ── Parse time ──────────────────────────────────────────────────────
    start_dt = _parse_start(intent)
    duration = int(intent.get("duration_minutes") or 60)
    end_dt = start_dt + timedelta(minutes=duration)

    # ── Resolve attendee ────────────────────────────────────────────────
    attendee_email = (
        intent.get("recipient_email")
        or _resolve_email(intent.get("recipient", ""), user, db)
    )

    # ── Build title / description ───────────────────────────────────────
    title = (
        intent.get("title")
        or f"Meeting with {intent.get('recipient', 'you')}"
    )
    description = intent.get("description") or _ai_description(
        title, user.name, attendee_email, start_dt, user)

    # ── Create Calendar event ───────────────────────────────────────────
    try:
        from googleapiclient.discovery import build as g_build
        from google.oauth2.credentials import Credentials
        from google.auth.transport.requests import Request
        from utils.encryption import decrypt, encrypt

        access = decrypt(conn.gmail_access_token) if conn.gmail_access_token else ""
        refresh = decrypt(conn.gmail_refresh_token) if conn.gmail_refresh_token else ""

        creds = Credentials(
            token=access,
            refresh_token=refresh,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=_cfg("GMAIL_CLIENT_ID"),
            client_secret=_cfg("GMAIL_CLIENT_SECRET"),
            scopes=[
                "https://www.googleapis.com/auth/gmail.send",
                "https://www.googleapis.com/auth/gmail.readonly",
                "https://www.googleapis.com/auth/calendar.events",
            ],
        )
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            conn.gmail_access_token = encrypt(creds.token)
            db.commit()

        cal_svc = g_build("calendar", "v3", credentials=creds)

        event_body = {
            "summary": title,
            "description": description,
            "start": {"dateTime": start_dt.isoformat(), "timeZone": "Asia/Kolkata"},
            "end": {"dateTime": end_dt.isoformat(), "timeZone": "Asia/Kolkata"},
            "conferenceData": {
                "createRequest": {
                    "requestId": f"dozi-{user.id[:8]}-{int(start_dt.timestamp())}",
                    "conferenceSolutionKey": {"type": "hangoutsMeet"},
                }
            },
        }

        if attendee_email:
            event_body["attendees"] = [
                {"email": user.gmail_email or ""},
                {"email": attendee_email},
            ]

        event = cal_svc.events().insert(
            calendarId="primary",
            body=event_body,
            conferenceDataVersion=1,
            sendUpdates="all",   # Google auto-emails attendees
        ).execute()

        meet_link = event.get("hangoutLink", "")
        event_link = event.get("htmlLink", "")

    except Exception as e:
        return {"ok": False, "kind": "meeting",
                "message": f"Could not create Calendar event: {e}"}

    # ── Also send a Dozi-branded confirmation email ─────────────────────
    if attendee_email:
        try:
            _send_invite_email(
                conn=conn, creds=creds,
                to=attendee_email,
                title=title,
                start=start_dt,
                duration=duration,
                meet_link=meet_link,
                description=description,
                organiser=user.name,
            )
        except Exception:
            pass   # Calendar event was created — don't fail over email

    # ── Return summary for chat UI ──────────────────────────────────────
    time_str = start_dt.strftime("%A, %d %B at %I:%M %p")
    msg_parts = [f"Meeting scheduled: **{title}**", f"When: {time_str} ({duration} min)"]
    if attendee_email:
        msg_parts.append(f"Attendee: {attendee_email} (invite sent)")
    if meet_link:
        msg_parts.append(f"Meet link: {meet_link}")

    # Store the meeting so subsequent turns ("now email all clients with
    # the meeting details") can reuse the REAL Meet link instead of letting
    # the LLM hallucinate a placeholder.
    try:
        from agents.executors import _LAST_MEET
        _LAST_MEET[user.id] = {
            "title": title,
            "when": time_str,
            "meet_link": meet_link,
            "start": start_dt.isoformat(),
            "attendee": attendee_email,
        }
    except Exception:
        pass

    return {
        "ok": True,
        "kind": "meeting",
        "message": "\n".join(msg_parts),
        "meet_link": meet_link,
        "event_link": event_link,
        "start": start_dt.isoformat(),
        "attendee": attendee_email,
    }


# ── helpers ────────────────────────────────────────────────────────────────

def _get_connector(user: models.User, db: Session):
    return db.query(models.Connector).filter(
        models.Connector.user_id == user.id,
        models.Connector.type == "gmail",
        models.Connector.is_active == True,  # noqa: E712
    ).first()


def _cfg(key: str) -> str:
    from config import settings
    return getattr(settings, key, "")


def _parse_start(intent: dict) -> datetime:
    """Parse due_date from intent. Falls back to regex on raw text, then +1h."""
    import re
    IST = timezone(timedelta(hours=5, minutes=30))
    raw_date = intent.get("due_date") or intent.get("start_time")
    if raw_date:
        try:
            dt = datetime.fromisoformat(str(raw_date).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=IST)
            return dt
        except Exception:
            pass

    # Regex fallback: scan the raw message for time phrases
    raw_text = (intent.get("raw") or "").lower()
    now = datetime.now(IST)

    # Match "at HH(:MM)? am/pm" or "HH(:MM)? am/pm"
    time_match = re.search(
        r"(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)",
        raw_text,
    )
    if time_match:
        hour = int(time_match.group(1))
        minute = int(time_match.group(2) or 0)
        period = time_match.group(3).replace(".", "").lower()
        if period.startswith("p") and hour < 12:
            hour += 12
        elif period.startswith("a") and hour == 12:
            hour = 0

        # Determine the date
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if "tomorrow" in raw_text:
            target += timedelta(days=1)
        elif "today" in raw_text or target > now:
            pass  # today (default)
        else:
            target += timedelta(days=1)  # past time today => move to tomorrow
        return target

    return now + timedelta(hours=1)


def _resolve_email(name: str, user: models.User, db: Session) -> str:
    """Try to find an email for the named person from the client list."""
    if not name:
        return ""
    clients = db.query(models.Client).filter(
        models.Client.user_id == user.id,
        models.Client.email.isnot(None),
    ).all()
    name_lower = name.lower()
    for c in clients:
        if name_lower in (c.name or "").lower():
            return c.email or ""
    return ""


def _ai_description(title: str, organiser: str, attendee: str,
                    start: datetime, user: "models.User") -> str:
    if not llm_client.has_llm():
        return (f"Meeting organised by {organiser} via Dozi.\n\n"
                f"Attendee: {attendee}\nTime: {start.strftime('%A, %d %B %Y at %I:%M %p IST')}")
    try:
        from agents.executors import _persona_modifier
        persona = _persona_modifier(user)
        ai_name = getattr(user, "ai_name", "Dozi") or "Dozi"
        return llm_client.chat([
            {"role": "system",
             "content": f"You are {ai_name}, the user's AI coworker. "
                        f"STYLE: {persona} "
                        "Write a meeting description (3-4 sentences). "
                        "Include the purpose, any agenda hints from the title, "
                        "and a note that it was scheduled via Dozi."},
            {"role": "user",
             "content": f"Meeting: {title}\nOrganiser: {organiser}\nAttendee: {attendee}"},
        ], temperature=0.4, max_tokens=120)
    except Exception:
        return f"Organised by {organiser} via Dozi."


def _send_invite_email(conn, creds, to: str, title: str, start: datetime,
                       duration: int, meet_link: str, description: str,
                       organiser: str):
    """Send a branded HTML email with meeting details."""
    import base64
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from googleapiclient.discovery import build as g_build

    time_str = start.strftime("%A, %d %B %Y")
    clock_str = start.strftime("%I:%M %p IST")
    meet_section = (
        f'<a href="{meet_link}" style="display:inline-block;'
        f'background:#0A6E78;color:#CFF0F4;padding:12px 24px;'
        f'border-radius:10px;text-decoration:none;font-weight:700;'
        f'margin-top:16px">Join Google Meet</a>'
    ) if meet_link else ""

    html = f"""<!DOCTYPE html>
<html><body style="font-family:-apple-system,Arial,sans-serif;
background:#071214;color:#E8F5F6;margin:0;padding:20px">
<div style="max-width:520px;margin:0 auto;background:#0B1A1D;
border-radius:20px;padding:32px;border:1px solid #1B3338">
  <div style="background:linear-gradient(135deg,#CFF0F4,#A8E0E6);
  border-radius:14px;padding:4px 12px;display:inline-block;margin-bottom:20px">
    <span style="color:#051F23;font-weight:900;font-size:15px">Dozi</span>
  </div>
  <h2 style="margin:0 0 6px;font-size:22px;font-weight:800">{title}</h2>
  <p style="color:#8AA3A6;margin:0 0 24px">Meeting invitation from {organiser}</p>
  <table style="width:100%;border-collapse:collapse">
    <tr><td style="padding:10px 0;border-bottom:1px solid #1B3338;
    color:#8AA3A6;font-size:13px;width:100px">Date</td>
        <td style="padding:10px 0;border-bottom:1px solid #1B3338;
        font-weight:600">{time_str}</td></tr>
    <tr><td style="padding:10px 0;border-bottom:1px solid #1B3338;
    color:#8AA3A6;font-size:13px">Time</td>
        <td style="padding:10px 0;border-bottom:1px solid #1B3338;
        font-weight:600">{clock_str}</td></tr>
    <tr><td style="padding:10px 0;color:#8AA3A6;font-size:13px">Duration</td>
        <td style="padding:10px 0;font-weight:600">{duration} minutes</td></tr>
  </table>
  {meet_section}
  <p style="color:#8AA3A6;font-size:13px;margin-top:24px;
  border-top:1px solid #1B3338;padding-top:16px">{description}</p>
  <p style="color:#3A5A5E;font-size:11px;margin-top:16px">
    Scheduled via Dozi — AI Coworker</p>
</div></body></html>"""

    plain = (f"Meeting: {title}\nDate: {time_str}\nTime: {clock_str}\n"
             f"Duration: {duration} min\n"
             + (f"Join: {meet_link}\n" if meet_link else "")
             + f"\n{description}\n\n— Scheduled via Dozi")

    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"Meeting invite: {title}"
    msg["From"] = conn.gmail_email or "me"
    msg["To"] = to
    msg.attach(MIMEText(plain, "plain"))
    msg.attach(MIMEText(html, "html"))

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    svc = g_build("gmail", "v1", credentials=creds)
    svc.users().messages().send(userId="me", body={"raw": raw}).execute()

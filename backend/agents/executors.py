"""
Executors — perform the parsed action AND persist it to the database.
Each returns a small dict describing the outcome (shown to the user).
"""
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

import models
from ai import llm_client

_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def _next_datetime(day: str | None, time_str: str | None, now: datetime) -> datetime | None:
    if not time_str:
        return None
    hh, mm = (int(x) for x in time_str.split(":"))
    target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if day and day.lower() in _WEEKDAYS:
        delta = (_WEEKDAYS.index(day.lower()) - now.weekday()) % 7
        target += timedelta(days=delta)
        if delta == 0 and target < now:
            target += timedelta(days=7)
    elif target < now:
        target += timedelta(days=1)
    return target


def _subtasks(title: str) -> list[str]:
    if not llm_client.has_llm():
        return []
    try:
        data = llm_client.chat_json([
            {"role": "system",
             "content": 'Break the task into 2-4 short subtasks. JSON: {"subtasks": ["..."]}'},
            {"role": "user", "content": title},
        ], temperature=0.2, max_tokens=200)
        return data.get("subtasks", [])
    except Exception:
        return []


def create_task(intent: dict, user: models.User, db: Session) -> dict:
    title = (intent.get("title") or intent.get("raw") or "Untitled task").strip()
    task = models.Task(
        user_id=user.id, title=title, priority="medium",
        subtasks=_subtasks(title), status="pending",
        due_date=_parse_iso(intent.get("due_date")),
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return {"ok": True, "kind": "task", "id": task.id,
            "message": f"Task created: {title}"}


def set_reminder(intent: dict, user: models.User, db: Session) -> dict:
    now = datetime.now()
    when = _parse_iso(intent.get("due_date")) or _next_datetime(
        intent.get("day"), intent.get("time"), now)
    rem = models.Reminder(
        user_id=user.id,
        title=(intent.get("title") or intent.get("raw") or "Reminder").strip(),
        scheduled_at=when,
        recurrence=intent.get("frequency", "once") if intent.get("frequency") in
        ("daily", "weekly", "monthly") else "none",
        status="active",
    )
    db.add(rem)
    db.commit()
    db.refresh(rem)
    label = when.strftime("%a %d %b, %H:%M") if when else "soon"
    return {"ok": True, "kind": "reminder", "id": rem.id,
            "message": f"Reminder set for {label}."}


import re as _re
import base64 as _base64
from email.mime.text import MIMEText as _MIMEText

# In-memory "last draft" per user so a follow-up "send it now" can send it.
# Demo-grade: resets on restart, assumes a single worker process.
_LAST_DRAFT: dict[str, dict] = {}
# Per-user memory of the most recently scheduled meeting. Lets later turns
# (like "now email all my clients with the meeting details") reuse the real
# Meet link instead of letting the LLM invent a placeholder.
_LAST_MEET: dict[str, dict] = {}

_EMAIL_RE = _re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_SEND_WORDS = ("send it", "send now", "send this", "send the mail",
               "send the email", "and send", "send mail", "send email",
               "just send", "send right now", "send asap")


def _wants_send(text: str) -> bool:
    t = (text or "").lower().strip()
    if t in ("send", "send it", "send it now", "send now"):
        return True
    return any(w in t for w in _SEND_WORDS)


def _find_email(text: str) -> str | None:
    m = _EMAIL_RE.search(text or "")
    return m.group(0) if m else None


def _persona_modifier(user: models.User) -> str:
    """Build a short style guide for the LLM based on the user's AI coworker
    personality + language preference. Used by email drafts, summaries, chat replies."""
    personality = getattr(user, "ai_personality", "friendly") or "friendly"
    lang = getattr(user, "language_pref", "en") or "en"

    tone_map = {
        "professional": "Use formal, precise language. Avoid contractions and slang. "
                        "Tone is polished and respectful.",
        "direct": "Be action-oriented, brief, and concrete. Lead with what matters. "
                  "Avoid hedging or pleasantries. Get to the point.",
        "friendly": "Use warm, casual language. Light contractions are fine. "
                    "Conversational but still professional.",
    }
    base = tone_map.get(personality, tone_map["friendly"])

    if lang == "hi":
        base += (
            " LANGUAGE: Respond in Hinglish — natural mix of Hindi and English "
            "that Indian Gen Z uses. Rules: "
            "Technical words stay English (email, task, meeting, Drive, deadline, "
            "reminder, schedule, payment, invoice, update). "
            "Conversational words go Hindi (kar, hai, nahi, abhi, kal, aaj, bhej, "
            "dekh, sahi, zyada, thoda, bilkul, yaar, bhai, chal). "
            "Write in Roman script only — NO Devanagari. "
            "Never use textbook Hindi. Sound like a friend texting."
        )
    return base.strip()


def _draft_email(recipient: str, raw: str, user: models.User) -> tuple[str, str]:
    """Return (subject, body). Uses the LLM if available, else a fallback.

    Body uses real line breaks: a greeting line, blank line, short paragraphs
    separated by blank lines, blank line, then the sign-off.
    """
    if llm_client.has_llm():
        try:
            persona = _persona_modifier(user)
            # Emails always go out in English regardless of the user's Hinglish
            # preference — clients may not understand Hinglish, and a Hinglish
            # invoice/follow-up looks unprofessional. Strip the language clause.
            if "LANGUAGE:" in persona:
                persona = persona.split("LANGUAGE:")[0].strip()
            persona += " Write the email in clear, professional English."
            data = llm_client.chat_json([
                {"role": "system",
                 "content": "Write a professional, well-formatted email. Return ONLY JSON: "
                            '{"subject": "...", "body": "..."}. '
                            f"STYLE: {persona}\n"
                            "FORMAT THE BODY EXACTLY LIKE THIS, using \\n for line breaks:\n"
                            "Line 1: a greeting, e.g. 'Hi <name>,'\n"
                            "Then a blank line (\\n\\n).\n"
                            "Then 1-3 short paragraphs, each separated by a blank line (\\n\\n).\n"
                            "Then a blank line, then 'Best regards,' on its own line (\\n), "
                            f"then '{user.name}' on the next line.\n"
                            f"Sign with the real name '{user.name}'. "
                            "Never use placeholders like [Your Name] or [Company]. "
                            "MEET LINK RULE: If the user's message contains an actual "
                            "'https://meet.google.com/...' URL or any other real video-call "
                            "link, you MUST include that exact link in the email body. "
                            "If no real link is provided, do NOT invent one — instead write "
                            "'I'll share the meeting link separately.' "
                            "Never write placeholders like '[Meet link]' or '[Zoom link]'."},
                {"role": "user",
                 "content": f"From: {user.name}\nTo: {recipient}\nWrite this email: {raw}"},
            ], temperature=0.5, max_tokens=700)
            subject = (data.get("subject") or "A quick note").strip()
            body = (data.get("body") or "").strip()
            if body:
                return subject, body
        except Exception:
            pass
    body = (f"Hi,\n\nJust reaching out regarding your request. "
            f"Let me know if you need anything else.\n\nBest regards,\n{user.name}")
    return "A quick note", body


def _gmail_connector(user: models.User, db: Session):
    return db.query(models.Connector).filter(
        models.Connector.user_id == user.id,
        models.Connector.type == "gmail",
        models.Connector.is_active == True,  # noqa: E712
    ).first()


def _text_to_html(body: str) -> str:
    import html as _html
    safe = _html.escape(body)
    paras = [p.strip() for p in safe.split("\n\n") if p.strip()]
    blocks = "".join(
        f"<p style='margin:0 0 14px'>{p.replace(chr(10), '<br>')}</p>" for p in paras
    )
    return ("<div style=\"font-family:-apple-system,Segoe UI,Roboto,Helvetica,"
            "Arial,sans-serif;font-size:15px;line-height:1.6;color:#1a1a1a\">"
            f"{blocks}</div>")


def _send_via_gmail(conn, to: str, subject: str, body: str,
                     attachments: list | None = None) -> dict:
    """Send an email via the Gmail API. attachments = list of
    {"filename": str, "data": bytes (or base64 str), "mime": "image/jpeg"}."""
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build
    from email.mime.multipart import MIMEMultipart
    from email.mime.image import MIMEImage
    from email.mime.base import MIMEBase
    from email import encoders
    from config import settings
    from utils.encryption import decrypt
    import base64 as _b64

    creds = Credentials(
        token=decrypt(conn.gmail_access_token),
        refresh_token=(decrypt(conn.gmail_refresh_token) or None),
        client_id=settings.GMAIL_CLIENT_ID,
        client_secret=settings.GMAIL_CLIENT_SECRET,
        token_uri="https://oauth2.googleapis.com/token",
        scopes=["https://www.googleapis.com/auth/gmail.send",
                "https://www.googleapis.com/auth/gmail.readonly",
                "https://www.googleapis.com/auth/calendar.events"],
    )
    if creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception:
            pass

    svc = build("gmail", "v1", credentials=creds)

    if attachments:
        # multipart/mixed: holds body alternatives + attachments
        outer = MIMEMultipart("mixed")
        outer["to"] = to
        outer["subject"] = subject
        # Body part
        alt = MIMEMultipart("alternative")
        alt.attach(_MIMEText(body, "plain"))
        alt.attach(_MIMEText(_text_to_html(body), "html"))
        outer.attach(alt)
        # Attachment parts
        total_size = 0
        for att in attachments[:10]:   # cap at 10 images per email
            data = att.get("data") or b""
            if isinstance(data, str):
                # Treat as base64
                try:
                    data = _b64.b64decode(data)
                except Exception:
                    continue
            if not data:
                continue
            total_size += len(data)
            if total_size > 20 * 1024 * 1024:   # 20 MB cap (Gmail limit ~25)
                break
            mime = att.get("mime", "image/jpeg")
            filename = att.get("filename", "image.jpg")
            if mime.startswith("image/"):
                part = MIMEImage(data, _subtype=mime.split("/", 1)[1])
            else:
                part = MIMEBase(*mime.split("/", 1))
                part.set_payload(data)
                encoders.encode_base64(part)
            part.add_header("Content-Disposition",
                            f'attachment; filename="{filename}"')
            outer.attach(part)
        raw = _base64.urlsafe_b64encode(outer.as_bytes()).decode()
    else:
        msg = MIMEMultipart("alternative")
        msg["to"] = to
        msg["subject"] = subject
        msg.attach(_MIMEText(body, "plain"))
        msg.attach(_MIMEText(_text_to_html(body), "html"))
        raw = _base64.urlsafe_b64encode(msg.as_bytes()).decode()

    return svc.users().messages().send(userId="me", body={"raw": raw}).execute()


def _bulk_send_clients(raw: str, user: models.User, db: Session,
                       attachments: list | None = None) -> dict:
    """Fan out a single AI-drafted email to all clients with emails on file."""
    conn = _gmail_connector(user, db)
    if not conn:
        return {"ok": False, "kind": "email",
                "message": "Gmail isn't connected. Go to Profile -> Connect Google first."}

    clients = db.query(models.Client).filter(
        models.Client.user_id == user.id,
        models.Client.email.isnot(None),
        models.Client.email != "",
    ).all()
    if not clients:
        return {"ok": False, "kind": "email",
                "message": "You don't have any clients with email addresses saved."}

    # Dedupe by email — your CRM may have the same email saved on multiple
    # client rows (data-entry mistakes). One email = one send, no matter how
    # many rows share it. The first client row wins for greeting personalisation.
    seen_emails: set[str] = set()
    unique_clients = []
    for c in clients:
        email_lower = (c.email or "").strip().lower()
        if not email_lower or email_lower in seen_emails:
            continue
        seen_emails.add(email_lower)
        unique_clients.append(c)
    clients = unique_clients

    # Cap at 50 to be safe with Gmail quotas
    if len(clients) > 50:
        clients = clients[:50]

    # If the user JUST scheduled a meeting in a previous turn, and this bulk
    # message references that meeting, inject the real Meet link so the LLM
    # has the truth instead of inventing a placeholder.
    last_meet = _LAST_MEET.get(user.id)
    raw_for_draft = raw
    if last_meet and any(w in raw.lower() for w in
                         ("meeting", "meet link", "gmeet", "the meet",
                          "the meeting", "discussion", "this meeting")):
        raw_for_draft = (
            f"{raw}\n\nContext: a meeting has already been scheduled. "
            f"Use these exact details in the email:\n"
            f"- Title: {last_meet.get('title','Meeting')}\n"
            f"- When: {last_meet.get('when','')}\n"
            f"- Google Meet link: {last_meet.get('meet_link','')}\n"
            f"Include the Meet link in the email body verbatim. "
            f"Do NOT write '[Meet link]' or any placeholder."
        )

    # Draft ONE shared email (LLM uses a generic "Hi there," greeting)
    subject, body = _draft_email("your clients", raw_for_draft, user)

    # Final safety net: if a real Meet link exists but the LLM somehow
    # omitted it, append it before the sign-off.
    if last_meet and last_meet.get("meet_link"):
        link = last_meet["meet_link"]
        if link not in body:
            # Insert above the sign-off if we can find one
            sign_idx = body.lower().rfind("best regards")
            insert_block = (
                f"\nJoin the meeting: {link}\n"
                f"When: {last_meet.get('when','')}\n\n"
            )
            if sign_idx > 0:
                body = body[:sign_idx] + insert_block + body[sign_idx:]
            else:
                body = f"{body.rstrip()}\n\n{insert_block}"

    sent_to = []
    failed = []
    for c in clients:
        # Personalise the greeting per client
        personalised = body
        if c.name and body.lower().startswith(("hi ", "hello ", "dear ")):
            # Replace the first line greeting
            lines = body.split("\n", 1)
            if len(lines) == 2:
                personalised = f"Hi {c.name},\n{lines[1]}"
        try:
            _send_via_gmail(conn, c.email, subject, personalised,
                            attachments=attachments)
            sent_to.append(c.email)
            db.add(models.EmailLog(
                user_id=user.id, to_email=c.email,
                subject=subject, body=personalised))
        except Exception as e:  # noqa: BLE001
            failed.append(f"{c.email} ({e})")
    db.commit()

    n = len(sent_to)
    parts = [f"Sent to {n} client{'' if n == 1 else 's'}."]
    if sent_to:
        preview = ", ".join(sent_to[:5])
        if len(sent_to) > 5:
            preview += f", and {len(sent_to) - 5} more"
        parts.append(f"Recipients: {preview}")
    if failed:
        parts.append(f"Failed: {len(failed)} (check logs)")
    if attachments:
        parts.append(f"Attached: {len(attachments)} image(s)")

    return {
        "ok": True, "kind": "bulk_email",
        "message": "\n".join(parts),
        "subject": subject, "body": body,
        "sent_count": n, "failed_count": len(failed),
    }



def send_email(intent: dict, user: models.User, db: Session) -> dict:
    raw = intent.get("raw", "")
    wants_send = _wants_send(raw)

    # Resolve recipient: prefer an email in the intent or the raw text.
    recipient = intent.get("recipient")
    if not recipient or "@" not in str(recipient):
        recipient = _find_email(raw) or recipient

    # Bulk-to-all-clients detection
    raw_lower = raw.lower()
    is_bulk = (
        any(p in raw_lower for p in (
            "all clients", "all my clients", "every client",
            "all the clients", "everyone in my crm", "all customers",
            "all my customers")) and
        # Only treat as bulk if no specific email was named
        (not recipient or "@" not in str(recipient))
    )
    if is_bulk:
        return _bulk_send_clients(raw, user, db,
                                  attachments=intent.get("attachments"))

    # Case 1: bare "send it now" with no new recipient/content -> send last draft.
    attachments = intent.get("attachments")
    if wants_send and (not recipient or "@" not in str(recipient)):
        pending = _LAST_DRAFT.get(user.id)
        if pending:
            return _do_send(pending["to"], pending["subject"], pending["body"],
                            user, db, attachments=attachments)
        return {"ok": False, "kind": "email",
                "message": "I don't have a draft to send. Tell me the recipient and what to say."}

    if not recipient or "@" not in str(recipient):
        return {"ok": False, "kind": "email",
                "message": "Who should I email? Please include the recipient's email address."}

    # Draft (always).
    subject, body = _draft_email(recipient, raw, user)
    _LAST_DRAFT[user.id] = {"to": recipient, "subject": subject, "body": body}

    # Case 2: message asked to send -> send right away.
    if wants_send:
        return _do_send(recipient, subject, body, user, db, attachments=attachments)

    # Case 3: draft only.
    return {"ok": True, "kind": "email_draft", "recipient": recipient,
            "subject": subject, "body": body, "needs_approval": True,
            "message": f"Drafted an email to {recipient}. Say \"send it now\" to send."}


def _do_send(to: str, subject: str, body: str, user: models.User, db: Session,
             attachments: list | None = None) -> dict:
    conn = _gmail_connector(user, db)
    if not conn:
        return {"ok": False, "kind": "email", "recipient": to, "body": body,
                "message": "Gmail isn't connected. Go to You -> Connect Gmail first."}
    try:
        _send_via_gmail(conn, to, subject, body, attachments=attachments)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "kind": "email", "recipient": to, "body": body,
                "message": f"Couldn't send: {e}"}

    db.add(models.EmailLog(user_id=user.id, to_email=to, subject=subject, body=body))
    db.commit()
    _LAST_DRAFT.pop(user.id, None)
    suffix = f" with {len(attachments)} attachment(s)" if attachments else ""
    return {"ok": True, "kind": "email_sent", "recipient": to,
            "subject": subject, "body": body,
            "message": f"Sent to {to}{suffix}."}


def generate_report(intent: dict, user: models.User, db: Session) -> dict:
    tasks = db.query(models.Task).filter(models.Task.user_id == user.id).all()
    open_n = sum(1 for t in tasks if t.status in ("pending", "in_progress"))
    done_n = sum(1 for t in tasks if t.status == "completed")
    rems = db.query(models.Reminder).filter(
        models.Reminder.user_id == user.id, models.Reminder.status == "active").count()

    if llm_client.has_llm():
        try:
            ai_name = getattr(user, "ai_name", "Dozi") or "Dozi"
            persona = _persona_modifier(user)
            msg = llm_client.chat([
                {"role": "system",
                 "content": f"You are {ai_name}, the user's AI coworker. "
                            f"STYLE: {persona}\n"
                            "Give a short briefing."},
                {"role": "user",
                 "content": f"Open tasks: {open_n}, completed: {done_n}, "
                            f"active reminders: {rems}. Request: {intent.get('raw')}"},
            ], temperature=0.4, max_tokens=300, long_context=True)
            return {"ok": True, "kind": "report", "message": msg}
        except Exception:
            pass
    return {"ok": True, "kind": "report",
            "message": f"You have {open_n} open task(s), {done_n} completed, "
                       f"and {rems} active reminder(s)."}


def _parse_iso(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).replace(tzinfo=None)
    except Exception:
        return None


def build_briefing(user: models.User, db: Session) -> tuple[str, str]:
    """Build (subject, body) for the daily briefing. Used by the scheduler."""
    from datetime import datetime as _dt
    today = _dt.now().date()

    open_tasks = db.query(models.Task).filter(
        models.Task.user_id == user.id,
        models.Task.status.in_(["pending", "in_progress"]),
    ).all()
    due_today = [t for t in open_tasks if t.due_date and t.due_date.date() == today]
    reminders = db.query(models.Reminder).filter(
        models.Reminder.user_id == user.id,
        models.Reminder.status == "active",
    ).all()
    rem_today = [r for r in reminders if r.scheduled_at and r.scheduled_at.date() == today]

    facts = (
        f"Open tasks: {len(open_tasks)} (due today: {len(due_today)}). "
        f"Active reminders today: {len(rem_today)}. "
        f"Today's tasks: {', '.join(t.title for t in due_today) or 'none'}. "
        f"Today's reminders: {', '.join(r.title for r in rem_today) or 'none'}."
    )

    ai_name = getattr(user, "ai_name", "Dozi") or "Dozi"
    subject = f"Your {ai_name} briefing — {today.strftime('%a, %d %b')}"

    if llm_client.has_llm():
        try:
            persona = _persona_modifier(user)
            body = llm_client.chat([
                {"role": "system",
                 "content": f"You are {ai_name}, the user's AI coworker. "
                            f"STYLE: {persona} "
                            "Write a morning briefing email body. "
                            "Start with 'Good morning, <name>!'. Use 2-3 short paragraphs "
                            "with blank lines between them. Mention what's due today and "
                            f"the #1 focus. End with 'Have a great day,\\n{ai_name}'. "
                            "Use \\n line breaks. No placeholders."},
                {"role": "user", "content": f"Name: {user.name}\nData: {facts}"},
            ], temperature=0.5, max_tokens=400, long_context=True)
            if body.strip():
                return subject, body.strip()
        except Exception:
            pass

    lines = [f"Good morning, {user.name}!", ""]
    if due_today:
        lines.append("Due today:")
        lines += [f"• {t.title}" for t in due_today]
        lines.append("")
    if rem_today:
        lines.append("Reminders today:")
        lines += [f"• {r.title}" for r in rem_today]
        lines.append("")
    if not due_today and not rem_today:
        lines.append("You're all clear today — great time to plan ahead.")
        lines.append("")
    lines.append("Have a great day,")
    lines.append("Dozi")
    return subject, "\n".join(lines)

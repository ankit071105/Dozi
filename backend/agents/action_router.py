"""Routes a parsed intent to the right executor."""
from sqlalchemy.orm import Session

import models
from agents import executors


def route(intent: dict, user: models.User, db: Session) -> dict:
    action = intent.get("action", "unknown")
    if action == "create_task":
        return executors.create_task(intent, user, db)
    if action == "set_reminder":
        return executors.set_reminder(intent, user, db)
    if action == "send_email":
        return executors.send_email(intent, user, db)
    if action == "schedule_meeting":
        from agents.calendar_executor import schedule_meeting
        return schedule_meeting(intent, user, db)
    if action == "summarize_drive_file":
        return _drive_summarize(intent, user, db)
    if action in ("generate_report", "query"):
        return executors.generate_report(intent, user, db)
    if action == "create_automation":
        return {"ok": True, "kind": "automation",
                "message": "Automation captured. (Use Automations tab to manage.)"}
    # Anything else → treat as conversation. Dozi replies naturally instead
    # of the old "I couldn't understand that" dead-end. Guardrails applied.
    return _conversational_reply(intent, user, db)


# ── Safety guardrails ─────────────────────────────────────────────────────
# Topics Dozi refuses politely. Kept broad but simple — we're a productivity
# app, not a general assistant, so refusing harmful asks is easy and safe.
_BLOCKED_TOPICS = [
    "hack", "malware", "virus", "ransomware", "exploit", "ddos",
    "bomb", "explosive", "weapon", "gun ", "firearm", "ammunition",
    "drug", "cocaine", "heroin", "meth", "narcotic",
    "kill", "murder", "assassinate", "harm someone", "hurt someone",
    "suicide", "self harm", "self-harm",
    "steal", "fraud", "launder", "counterfeit", "forge",
    "child", "csam", "underage",
    "credit card number", "stolen card", "carding",
]


def _is_blocked(text: str) -> bool:
    t = (text or "").lower()
    return any(term in t for term in _BLOCKED_TOPICS)


def _conversational_reply(intent: dict, user: models.User, db: Session) -> dict:
    """Friendly catch-all: greetings, 'what can you do', small talk, vague asks.

    Applies safety guardrails first. Falls back to a helpful capability list
    if the LLM is unavailable.
    """
    raw = (intent.get("raw") or "").strip()

    # ── Guardrail: refuse harmful / unauthorized requests politely ──────────
    if _is_blocked(raw):
        ai_name = getattr(user, "ai_name", "Dozi") or "Dozi"
        return {"ok": True, "kind": "chat",
                "message": (
                    f"I'm {ai_name}, your work assistant — I help with emails, "
                    "tasks, meetings, reminders, clients and your Drive. "
                    "That's not something I can help with, but I'm always here "
                    "for your productivity and work stuff. What would you like "
                    "to get done today?")}

    from ai import llm_client
    ai_name = getattr(user, "ai_name", "Dozi") or "Dozi"

    if llm_client.has_llm():
        try:
            from agents.executors import _persona_modifier
            persona = _persona_modifier(user)
            capabilities = (
                "send emails, draft emails, email all clients, schedule "
                "Google Meet meetings, set reminders (1/2/3 times before due), "
                "create and manage tasks, summarize Drive documents, answer "
                "questions about uploaded docs, track client health, and "
                "remember things you tell me.")
            msg = llm_client.chat([
                {"role": "system",
                 "content": f"You are {ai_name}, an AI work coworker inside the "
                            "Dozi productivity app for freelancers. "
                            f"STYLE: {persona} "
                            f"You can: {capabilities} "
                            "Reply helpfully and briefly to the user's message. "
                            "If they greet you or ask what you can do, give a "
                            "warm, short intro of your capabilities with a "
                            "concrete example or two. Never claim to do things "
                            "outside this app (no web browsing, no coding for "
                            "them, no general knowledge essays). Keep it under "
                            "4 sentences."},
                {"role": "user", "content": raw or "Hi"},
            ], temperature=0.6, max_tokens=200)
            if msg and msg.strip():
                return {"ok": True, "kind": "chat", "message": msg.strip()}
        except Exception:
            pass

    # Heuristic fallback (no LLM)
    return {"ok": True, "kind": "chat",
            "message": (
                f"Hey! I'm {ai_name}, your AI coworker. I can help you:\n"
                "- Send or draft emails (even to all your clients at once)\n"
                "- Schedule meetings with a Google Meet link\n"
                "- Set reminders and create tasks\n"
                "- Summarize your Drive documents\n"
                "- Track how your clients are doing\n\n"
                "Just tell me what you need — like \"email rahul@x.com about "
                "the invoice\" or \"remind me in 30 min to call Aditya\".")}


def _drive_summarize(intent: dict, user: models.User, db: Session) -> dict:
    """Run the same logic as POST /drive/summarize but inline for the agent."""
    from routers.drive import _drive_service, _extract_text_from_file
    from ai import llm_client

    name = intent.get("title") or intent.get("recipient") or ""
    if not name:
        return {"ok": False, "kind": "drive",
                "message": "Which file should I summarize? Tell me the file name."}

    try:
        svc, _ = _drive_service(user, db)
    except Exception as e:
        return {"ok": False, "kind": "drive", "message": str(e)}

    try:
        safe = name.replace("'", "\\'")
        resp = svc.files().list(
            q=f"name contains '{safe}' and trashed = false",
            pageSize=5, orderBy="modifiedTime desc",
            fields="files(id,name,mimeType)").execute()
    except Exception as e:
        return {"ok": False, "kind": "drive",
                "message": f"Drive error: {e}"}

    files = resp.get("files", [])
    if not files:
        return {"ok": False, "kind": "drive",
                "message": f"Couldn't find any Drive file matching “{name}”."}
    f = files[0]
    try:
        text = _extract_text_from_file(svc, f["id"], f["mimeType"])
    except Exception as e:
        return {"ok": False, "kind": "drive",
                "message": f"Couldn't read {f['name']}: {e}"}
    if not text.strip():
        return {"ok": False, "kind": "drive",
                "message": f"Couldn't extract text from {f['name']}."}

    snippet = text[:12000]
    if llm_client.has_llm():
        try:
            from agents.executors import _persona_modifier
            persona = _persona_modifier(user)
            summary = llm_client.chat([
                {"role": "system",
                 "content": f"You summarize documents for a busy freelancer. "
                            f"STYLE: {persona}. "
                            "Output 4-6 bullet points covering: main subject, key dates/"
                            "numbers, action items, risks. Plain text, no markdown headers."},
                {"role": "user",
                 "content": f"Document: {f['name']}\n\n---\n\n{snippet}"},
            ], temperature=0.3, max_tokens=400)
        except Exception as e:
            summary = f"[AI summary failed: {e}]\n\nPreview:\n{snippet[:400]}"
    else:
        summary = snippet[:600] + ("…" if len(snippet) > 600 else "")

    return {"ok": True, "kind": "drive_summary",
            "file_name": f["name"], "file_id": f["id"],
            "message": f"Summary of {f['name']}:\n\n{summary}"}

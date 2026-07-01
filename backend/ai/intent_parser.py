"""
Natural language → structured intent JSON.

Uses the LLM when a key is set; otherwise a regex/keyword heuristic so the
app is fully demoable with no API key at all.
"""
import re
from datetime import datetime, timedelta

from ai import llm_client

SYSTEM_PROMPT = """You are Dozi's intent parser. Convert the user's message into ONE JSON object.

Allowed "action": send_email, create_task, set_reminder, create_automation,
schedule_meeting, summarize_drive_file, generate_report, remember, forget, query, unknown.

CRITICAL ROUTING RULES:
- ANY mention of "Google Meet", "Meet link", "video call", "gmeet", or
  "schedule/set up/arrange a meeting" → action MUST be "schedule_meeting".
- ANY mention of "summarize [document/file/pdf/doc]" or "fetch ... from drive"
  → action MUST be "summarize_drive_file" with the file name in "title".
- "send_email" is for plain emails with NO meeting/Meet/call element.
- "remember" = store a fact.
- "forget" = delete a memory.

Return ONLY JSON:
{
  "action": "...",
  "recipient": "<name or null>",
  "recipient_email": "<email if mentioned or null>",
  "title": "<short title or null>",
  "content_type": "<project_update|follow_up|invoice_reminder|null>",
  "frequency": "<once|daily|weekly|monthly|null>",
  "day": "<weekday or null>",
  "time": "<HH:MM 24h or null>",
  "due_date": "<ISO datetime or null>",
  "duration_minutes": "<number or null>",
  "description": "<agenda or purpose or null>",
  "condition": "<text or null>",
  "memory_content": "<the fact to remember, or null>",
  "raw": "<original message>"
}
Resolve relative dates against the given 'today'.
"""

_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def parse_intent(message: str, now: datetime | None = None,
                 memory_context: str = "") -> dict:
    now = now or datetime.utcnow()
    if llm_client.has_llm():
        try:
            system = SYSTEM_PROMPT
            if memory_context:
                system += f"\n\n{memory_context}"
            data = llm_client.chat_json(
                [
                    {"role": "system", "content": system},
                    {"role": "user", "content": f"today is {now.isoformat()}\n\nUser: {message}"},
                ],
                temperature=0.0, max_tokens=400,
            )
            data.setdefault("raw", message)
            return data
        except Exception:
            pass  # fall through to heuristic
    return _heuristic(message, now)


def _heuristic(message: str, now: datetime) -> dict:
    text = message.lower().strip()
    intent = {"action": "unknown", "recipient": None, "title": None,
              "content_type": None, "frequency": "once", "day": None,
              "time": None, "due_date": None, "condition": None, "raw": message}

    # ── Greetings / chitchat / "what can you do" → conversation ────────────
    # Detect FIRST so they don't get greedily mislabeled as tasks/emails.
    _greetings = ("hi", "hello", "hey", "yo", "hii", "helo", "namaste",
                  "good morning", "good evening", "good afternoon", "sup",
                  "what's up", "whats up", "how are you", "kaise ho")
    _help_phrases = ("what can you do", "what do you do", "who are you",
                     "what are you", "help me", "what can i ask", "how does this work",
                     "what are your features", "kya kar sakte ho", "introduce yourself")
    stripped = text.rstrip("?!. ")
    if (stripped in _greetings or
            any(text.startswith(g + " ") or text == g for g in _greetings) or
            any(p in text for p in _help_phrases)):
        intent["action"] = "unknown"   # routed to _conversational_reply
        return intent

    # time like "2pm", "3:30 pm", "14:00"
    m = re.search(r'(\d{1,2})(?::(\d{2}))?\s*(am|pm)?', text)
    if m and m.group(3):
        h = int(m.group(1)) % 12 + (12 if m.group(3) == "pm" else 0)
        intent["time"] = f"{h:02d}:{m.group(2) or '00'}"

    for d in _WEEKDAYS:
        if d in text:
            intent["day"] = d
    if "every" in text or "daily" in text:
        intent["frequency"] = "daily" if "daily" in text else "weekly"

    # Drive summarize detection
    if (any(w in text for w in ("summarize", "summarise", "summary of")) and
        any(w in text for w in ("drive", "doc", "document", "pdf", "file", "report"))):
        intent["action"] = "summarize_drive_file"
        # Try to extract filename — look for quotes or "called X" or "named X"
        m = re.search(r'(?:called|named|titled)\s+"?([^"\.]+(?:\.[a-z]{2,4})?)"?',
                      text)
        if not m:
            m = re.search(r'"([^"]+)"', text)
        if not m:
            # File-like word ending in .pdf/.doc/.docx etc.
            m = re.search(r'\b([A-Za-z0-9_\-\s]+\.(?:pdf|docx?|txt|csv))\b',
                          text)
        if m:
            intent["title"] = m.group(1).strip()
        return intent
    # Meeting detection — must come BEFORE email check, since "send a meet link"
    # contains both "send" (email-ish) and "meet" (meeting). Meeting wins.
    if any(w in text for w in ("google meet", "gmeet", "meet link", "video call",
                               "schedule a meeting", "set up a meeting",
                               "sync with", "catchup with", "catch up with")):
        intent["action"] = "schedule_meeting"
        return intent
    if "meet" in text and any(w in text for w in ("with", "schedule", "tomorrow",
                                                    "today", "next", "at ")):
        intent["action"] = "schedule_meeting"
        return intent
    if any(w in text for w in ("remember that", "remember this", "don't forget", "note that", "save that")):
        intent["action"] = "remember"
        intent["memory_content"] = _strip_lead(message, (
            "remember that", "remember this", "don't forget that",
            "note that", "save that", "please remember"))
        return intent
    if any(w in text for w in ("remind", "reminder", "alert me")):
        intent["action"] = "set_reminder"
        intent["title"] = _strip_lead(message, ("remind me to", "remind me", "reminder to", "alert me to"))
    elif any(w in text for w in ("email", "mail", "send", "follow up", "follow-up")):
        intent["action"] = "send_email"
        intent["content_type"] = "follow_up"
        # crude recipient grab: word after "to"/"email"
        rm = re.search(r'(?:email|to|tell)\s+([A-Z][a-z]+)', message)
        intent["recipient"] = rm.group(1) if rm else None
    elif any(w in text for w in ("task", "add", "todo", "to-do", "finish", "do ")):
        intent["action"] = "create_task"
        intent["title"] = _strip_lead(message, ("add a task:", "add task", "task:", "add", "todo:"))
    elif "?" in text or text.startswith(("what", "how", "when", "show", "list")):
        intent["action"] = "query"
    else:
        # Genuinely unclear → conversational reply (not a silent task)
        intent["action"] = "unknown"

    if intent["title"]:
        intent["title"] = intent["title"].strip(" :.-")
    return intent


def _strip_lead(message: str, leads: tuple[str, ...]) -> str:
    low = message.lower()
    for lead in leads:
        if low.startswith(lead):
            return message[len(lead):].strip()
    return message

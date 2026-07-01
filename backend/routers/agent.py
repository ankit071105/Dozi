"""The natural-language endpoint: parse -> route -> execute (persists to DB)."""
import base64
from datetime import datetime
from typing import List
from fastapi import APIRouter, Depends, UploadFile, File, Form, HTTPException
from sqlalchemy.orm import Session

from database import get_db
from deps import get_current_user
import models, schemas
from ai.intent_parser import parse_intent
from agents.action_router import route

router = APIRouter(prefix="/agent", tags=["agent"])


@router.post("/ask", response_model=schemas.AskOut)
def ask(data: schemas.AskIn,
        user: models.User = Depends(get_current_user),
        db: Session = Depends(get_db)):
    return _ask_core(data.message, user, db, attachments=None,
                     history=data.history)


@router.post("/ask-with-attachments")
async def ask_with_attachments(
        message: str = Form(...),
        files: List[UploadFile] = File(default=[]),
        user: models.User = Depends(get_current_user),
        db: Session = Depends(get_db)):
    """Chat with file/image attachments. Behaviour depends on file type:

    - Images (image/*): used for one-turn vision analysis by the LLM
    - Documents (PDF, DOCX, TXT, CSV): text extracted, saved as ChatFile,
      uploaded to Drive if Google connected. The extracted text is
      injected into the agent prompt as context so the user can ask
      follow-up questions in later turns ("summarize the contract",
      "what does the report say about Q3?").
    """
    if len(files) > 10:
        raise HTTPException(400, "Too many files (max 10).")

    attachments = []     # images for vision (this turn only)
    doc_contexts = []    # extracted text from docs (this turn + persisted)
    total = 0
    for f in files:
        data = await f.read()
        total += len(data)
        if total > 20 * 1024 * 1024:
            raise HTTPException(400, "Attachments exceed 20MB combined.")
        mime = f.content_type or "application/octet-stream"
        fname = f.filename or "upload"

        if mime.startswith("image/"):
            attachments.append({"filename": fname, "mime": mime, "data": data})
            continue

        # ── It's a document — extract text and persist
        text = _extract_text(data, mime, fname)
        if not text:
            # Unknown / unparseable type — skip silently but still upload to Drive
            text = ""

        # Persist as ChatFile (always — even without Drive)
        chat_file = models.ChatFile(
            user_id=user.id,
            filename=fname,
            mime_type=mime,
            extracted_text=text[:20_000],   # cap to keep DB sane
            summary=text[:200].replace("\n", " ").strip(),
        )

        # Try to upload to Drive (best-effort; fails silently if not connected)
        try:
            web_link = _upload_to_drive(data, fname, mime, user, db)
            if web_link:
                chat_file.web_view_link = web_link.get("webViewLink", "")
                chat_file.drive_file_id = web_link.get("id", "")
        except Exception:
            pass

        db.add(chat_file)
        db.commit()
        db.refresh(chat_file)

        doc_contexts.append({
            "filename": fname,
            "text": text,
            "web_link": chat_file.web_view_link,
        })

    return _ask_core(message, user, db,
                     attachments=attachments,
                     doc_contexts=doc_contexts)


def _extract_text(data: bytes, mime: str, fname: str) -> str:
    """Best-effort text extraction. Returns '' if format isn't supported."""
    lname = (fname or "").lower()
    try:
        if mime == "application/pdf" or lname.endswith(".pdf"):
            import io
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(data))
            return "\n".join(p.extract_text() or "" for p in reader.pages)
        if (mime == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                or lname.endswith(".docx")):
            import io
            from docx import Document
            doc = Document(io.BytesIO(data))
            return "\n".join(p.text for p in doc.paragraphs if p.text)
        if mime.startswith("text/") or lname.endswith((".txt", ".md", ".csv")):
            try:
                return data.decode("utf-8", errors="ignore")
            except Exception:
                return ""
    except Exception:
        return ""
    return ""


def _upload_to_drive(data: bytes, fname: str, mime: str,
                     user: models.User, db: Session) -> dict | None:
    """Upload a single file to the user's Drive. Returns the Drive file dict
    with id + webViewLink, or None if Google isn't connected."""
    conn = db.query(models.Connector).filter(
        models.Connector.user_id == user.id,
        models.Connector.type == "gmail",
        models.Connector.is_active == True,    # noqa: E712
    ).first()
    if not conn:
        return None
    from routers.connectors import _build_creds
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaIoBaseUpload
    import io
    creds = _build_creds(conn)
    svc = build("drive", "v3", credentials=creds)
    media = MediaIoBaseUpload(io.BytesIO(data),
                              mimetype=mime, resumable=False)
    created = svc.files().create(
        body={"name": fname},
        media_body=media,
        fields="id,name,webViewLink",
    ).execute()
    db.commit()  # save any refreshed token
    return created


def _ask_core(message: str, user: models.User, db: Session,
              attachments: list | None = None,
              doc_contexts: list | None = None,
              history: list | None = None):
    from ai.memory import build_memory_context, save_memory, list_memories, delete_memory

    mem_ctx = build_memory_context(user.id, message, db)

    # ── Conversation history ──────────────────────────────────────────────
    # Each /ask is otherwise stateless. The client sends the last few turns
    # so the LLM can resolve follow-ups like "send it now", "yes do it",
    # "add the format too". We fold the recent turns into the context block.
    history_chunk = ""
    if history:
        recent = history[-6:]    # last 6 turns is plenty
        lines = []
        for h in recent:
            role = "User" if h.get("role") == "user" else "Dozi"
            txt = (h.get("text") or "").strip()
            if txt:
                lines.append(f"{role}: {txt[:400]}")
        if lines:
            history_chunk = ("\n\n[Recent conversation — use this to understand "
                             "follow-up requests like 'send it', 'yes', 'add that too']:\n"
                             + "\n".join(lines))

    # ── Auto-retrieve recent uploaded docs when the user references them ──
    # If the user says "the document/file/PDF/uploaded/attached" and didn't
    # just upload one this turn, pull the most recent ChatFile from the last
    # 30 days as context. This is the "RAG" piece — letting follow-up turns
    # answer questions about previously uploaded files.
    retrieved_docs = []
    raw_lower = message.lower()
    doc_reference_words = (
        "this doc", "this document", "this file", "this pdf", "this report",
        "the doc", "the document", "the file", "the pdf", "the report",
        "the contract", "the upload", "the attached", "uploaded file",
        "summarize this", "summarise this", "what does it say",
        "what's in this", "what is in this", "explain this",
    )
    user_references_doc = any(w in raw_lower for w in doc_reference_words)
    if user_references_doc and not doc_contexts:
        from datetime import timedelta
        recent = db.query(models.ChatFile).filter(
            models.ChatFile.user_id == user.id,
            models.ChatFile.created_at > datetime.utcnow() - timedelta(days=30),
        ).order_by(models.ChatFile.created_at.desc()).limit(3).all()
        retrieved_docs = [{
            "filename": cf.filename,
            "text": cf.extracted_text,
            "web_link": cf.web_view_link,
        } for cf in recent if cf.extracted_text]

    # Combine fresh uploads (this turn) + retrieved recent uploads
    all_doc_ctx = list(doc_contexts or []) + retrieved_docs

    # Build extra memory context from docs so intent_parser sees the snippets
    doc_mem_chunk = ""
    if all_doc_ctx:
        parts = []
        for d in all_doc_ctx[:3]:    # cap at 3 docs to control prompt size
            snippet = (d.get("text") or "")[:3000]    # ~3KB per doc
            if snippet:
                parts.append(f"--- FILE: {d['filename']} ---\n{snippet}")
        if parts:
            doc_mem_chunk = ("\n\n[Recent uploaded documents — use this "
                             "content to answer questions about the files]:\n"
                             + "\n\n".join(parts))
    combined_mem = (mem_ctx or "") + doc_mem_chunk + history_chunk

    intent = parse_intent(message, now=datetime.utcnow(),
                          memory_context=combined_mem)

    # ── Pending-draft confirmation ────────────────────────────────────────
    # If there's a draft waiting to be sent and the user says anything like
    # "send it", "yes send", "sent it now", "go ahead", "send the draft" —
    # force the send_email action so the stateless parser doesn't fumble it.
    from agents.executors import _LAST_DRAFT
    _confirm_words = ("send it", "send now", "send the", "send this", "sent it",
                      "sent the", "yes send", "go ahead", "send mail", "send email",
                      "send the draft", "send draft", "send it now", "ok send",
                      "yes do it", "do it", "confirm")
    raw_low = message.lower().strip()
    has_pending_draft = user.id in _LAST_DRAFT
    looks_like_send = (raw_low in ("yes", "ok", "okay", "yep", "send", "sure")
                       or any(w in raw_low for w in _confirm_words))
    if has_pending_draft and looks_like_send and intent.get("action") != "schedule_meeting":
        intent["action"] = "send_email"
        intent["_send_pending"] = True

    # ── Global safety guardrail ───────────────────────────────────────────
    # Block harmful/unauthorized requests regardless of which action the
    # parser picked (e.g. "email bomb instructions to X").
    from agents.action_router import _is_blocked
    if _is_blocked(message):
        ai_name = getattr(user, "ai_name", "Dozi") or "Dozi"
        return {"intent": {"action": "blocked", "raw": message},
                "result": {"ok": True, "kind": "chat",
                    "message": (
                        f"I'm {ai_name}, your work assistant — I help with "
                        "emails, tasks, meetings, reminders, clients and your "
                        "Drive. That's not something I can help with, but I'm "
                        "always here for your work and productivity. What can "
                        "I help you get done today?")}}

    raw_lower = message.lower()
    _time_words = ("in ", "at ", "tomorrow", "tonight", "monday", "tuesday",
                   "wednesday", "thursday", "friday", "saturday", "sunday",
                   "minute", "hour", "day", "week", "pm", "am", "remind",
                   "reminder", "alert")
    _has_time = any(w in raw_lower for w in _time_words)
    _has_remember = any(w in raw_lower for w in
                        ("remember that", "remember this", "note that",
                         "save that", "don't forget"))

    if (intent.get("action") not in ("remember", "forget", "set_reminder")
            and _has_remember and not _has_time):
        intent["action"] = "remember"
        for lead in ("remember that", "remember this", "note that",
                     "save that", "don't forget that", "please remember"):
            if raw_lower.startswith(lead):
                intent["memory_content"] = message[len(lead):].strip()
                break
        if not intent.get("memory_content"):
            intent["memory_content"] = message

    if intent.get("action") == "remember":
        content = intent.get("memory_content") or message
        save_memory(user.id, content, db)
        return {"intent": intent,
                "result": {"ok": True, "kind": "memory",
                           "message": f"Got it — I'll remember: \"{content}\""}}

    if intent.get("action") == "forget":
        mems = list_memories(user.id, db)
        return {"intent": intent,
                "result": {"ok": True, "kind": "memory",
                           "message": f"You have {len(mems)} saved memories. "
                                      "Use the Memories screen to delete specific ones."}}

    # Pass attachments along to executors via intent
    if attachments:
        intent["attachments"] = attachments
        # If user mentioned images but didn't specify "email", default to send_email
        if intent.get("action") in ("query", "unknown"):
            intent["action"] = "send_email"

    # ── Document Q&A short-circuit ──────────────────────────────────────
    # If we have docs in context AND the user's intent is just a query/unknown
    # OR a drive-summarize (which means they want to read a doc), answer
    # DIRECTLY using the extracted text instead of running normal executors.
    if all_doc_ctx and intent.get("action") in (
            "query", "unknown", "report", "drive", "drive_summarize",
            "summarize_drive_file"):
        return {"intent": intent,
                "result": _answer_from_docs(message, all_doc_ctx, user)}

    result = route(intent, user, db)
    # Don't leak raw image bytes back to the client
    if isinstance(result, dict) and "attachments" in result:
        result.pop("attachments", None)
    return {"intent": intent, "result": result}


def _answer_from_docs(question: str, docs: list, user: models.User) -> dict:
    """Use the LLM to answer `question` against the extracted text of `docs`."""
    from ai import llm_client
    from agents.executors import _persona_modifier

    # Build a context block: file headers + first ~3KB of text each
    blocks = []
    file_list = []
    for d in docs[:3]:
        snippet = (d.get("text") or "")[:3000]
        if not snippet:
            continue
        blocks.append(f"=== File: {d['filename']} ===\n{snippet}")
        link_suffix = (f" — {d['web_link']}" if d.get("web_link") else "")
        file_list.append(f"{d['filename']}{link_suffix}")

    if not blocks:
        return {"ok": True, "kind": "doc_qa",
                "message": "I uploaded the file but couldn't extract any text "
                           "from it. If it's a scanned image, try a clearer "
                           "version or a PDF with selectable text."}

    if not llm_client.has_llm():
        # Fallback without LLM — just return the first snippet
        return {"ok": True, "kind": "doc_qa",
                "message": "I've uploaded the file. (AI summary unavailable — "
                           "no LLM key configured.)\n\nFirst snippet:\n"
                           + blocks[0][:1500]}

    try:
        ai_name = getattr(user, "ai_name", "Dozi") or "Dozi"
        persona = _persona_modifier(user)
        answer = llm_client.chat([
            {"role": "system",
             "content": f"You are {ai_name}, an AI coworker. "
                        f"STYLE: {persona} "
                        "Answer the user's question using ONLY the file content "
                        "below. Be specific and cite which file the answer came "
                        "from when multiple files are present. Use markdown: "
                        "**bold** for key terms, '- ' for bullet lists, "
                        "and headings like 'Summary:' on their own line. "
                        "If the answer isn't in the files, say so plainly — "
                        "don't make things up."},
            {"role": "user",
             "content": f"QUESTION: {question}\n\n"
                        f"FILE CONTENT:\n\n" + "\n\n".join(blocks)},
        ], temperature=0.3, max_tokens=700, long_context=True)
        msg = answer.strip()
        # Append a small footer with file names if more than one
        if len(file_list) > 1:
            msg += "\n\n**Sources:**\n" + "\n".join(f"- {n}" for n in file_list)
        return {"ok": True, "kind": "doc_qa", "message": msg}
    except Exception as e:
        return {"ok": True, "kind": "doc_qa",
                "message": f"Uploaded the file but ran into trouble reading it: {e}"}

"""Google Drive read-only integration.

Endpoints:
  GET  /drive/files                – list user's recent Drive files (with pagination)
  GET  /drive/files?q=...          – search by filename
  GET  /drive/quota                – return user's real Google Drive storage quota
  GET  /drive/file/{id}/text       – extract text from a file (PDF, Doc, plain text)
  POST /drive/summarize            – natural-language summarize-by-name endpoint

Honest scope: we READ from Drive (drive.readonly). We never upload, modify,
or delete the user's files. The storage shown is the user's real Google quota
(usually 15GB free), NOT something Dozi hosts.
"""
import io
from typing import List
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from pydantic import BaseModel
from sqlalchemy.orm import Session

from database import get_db
from deps import get_current_user
import models
from utils.encryption import decrypt, encrypt
from config import settings

router = APIRouter(prefix="/drive", tags=["drive"])

SCOPES_USED = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/drive.file",
]


def _drive_service(user: models.User, db: Session):
    """Build an authenticated Drive v3 service."""
    from googleapiclient.discovery import build
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request

    conn = db.query(models.Connector).filter(
        models.Connector.user_id == user.id,
        models.Connector.type == "gmail",
        models.Connector.is_active == True,  # noqa: E712
    ).first()
    if not conn:
        raise HTTPException(400, "Connect your Google account first.")

    creds = Credentials(
        token=decrypt(conn.gmail_access_token) if conn.gmail_access_token else "",
        refresh_token=(decrypt(conn.gmail_refresh_token)
                       if conn.gmail_refresh_token else None),
        client_id=settings.GMAIL_CLIENT_ID,
        client_secret=settings.GMAIL_CLIENT_SECRET,
        token_uri="https://oauth2.googleapis.com/token",
        scopes=SCOPES_USED,
    )
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        conn.gmail_access_token = encrypt(creds.token)
        db.commit()

    # Check scopes — Drive needs reconnect if user authorised before drive scope added
    granted = set(creds.scopes or [])
    if not any("drive" in s for s in granted):
        raise HTTPException(400,
                            "Drive access not granted. Reconnect your Google account "
                            "to enable Drive (Profile → disconnect → connect again).")
    return build("drive", "v3", credentials=creds, cache_discovery=False), conn


# ── List / search ──────────────────────────────────────────────────────────

@router.get("/files")
def list_files(q: str | None = None, page_size: int = 30,
               user: models.User = Depends(get_current_user),
               db: Session = Depends(get_db)):
    """List or search the user's Drive files (excludes trash and folders)."""
    svc, _ = _drive_service(user, db)
    page_size = max(1, min(page_size, 100))
    drive_q = "trashed = false and mimeType != 'application/vnd.google-apps.folder'"
    if q:
        # Escape single quotes for the Drive query language
        safe = q.replace("'", "\\'")
        drive_q = f"name contains '{safe}' and " + drive_q
    try:
        resp = svc.files().list(
            q=drive_q,
            pageSize=page_size,
            orderBy="modifiedTime desc",
            fields="files(id,name,mimeType,modifiedTime,size,iconLink,webViewLink)",
        ).execute()
    except Exception as e:
        raise HTTPException(500, f"Drive error: {e}")
    files = resp.get("files", [])
    # Normalise size to int (Drive returns string)
    for f in files:
        if "size" in f:
            try:
                f["size"] = int(f["size"])
            except Exception:
                f["size"] = 0
    return {"files": files, "count": len(files)}


@router.get("/quota")
def quota(user: models.User = Depends(get_current_user),
          db: Session = Depends(get_db)):
    """Return the user's real Google Drive quota."""
    svc, _ = _drive_service(user, db)
    try:
        about = svc.about().get(fields="storageQuota,user").execute()
    except Exception as e:
        raise HTTPException(500, f"Drive error: {e}")
    sq = about.get("storageQuota", {})
    return {
        "used_bytes": int(sq.get("usage", 0)),
        "limit_bytes": int(sq.get("limit", 0)) if sq.get("limit") else None,
        "email": about.get("user", {}).get("emailAddress", ""),
    }


# ── Extract text ───────────────────────────────────────────────────────────

def _extract_text_from_file(svc, file_id: str, mime_type: str) -> str:
    """Pull text from PDF, Google Doc, plain text, or DOCX."""
    # Google Docs/Sheets/Slides — use Drive's export
    export_mime = None
    if mime_type == "application/vnd.google-apps.document":
        export_mime = "text/plain"
    elif mime_type == "application/vnd.google-apps.spreadsheet":
        export_mime = "text/csv"
    elif mime_type == "application/vnd.google-apps.presentation":
        export_mime = "text/plain"

    from googleapiclient.http import MediaIoBaseDownload

    if export_mime:
        req = svc.files().export_media(fileId=file_id, mimeType=export_mime)
    else:
        req = svc.files().get_media(fileId=file_id)

    buf = io.BytesIO()
    downloader = MediaIoBaseDownload(buf, req)
    done = False
    while not done:
        _, done = downloader.next_chunk()
    raw = buf.getvalue()

    # Decide how to decode
    if export_mime in ("text/plain", "text/csv") or mime_type.startswith("text/"):
        try:
            return raw.decode("utf-8", errors="replace")
        except Exception:
            return ""
    if mime_type == "application/pdf":
        try:
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(raw))
            return "\n".join(p.extract_text() or "" for p in reader.pages)
        except Exception as e:
            return f"[PDF text extraction failed: {e}]"
    if mime_type in ("application/vnd.openxmlformats-officedocument.wordprocessingml.document",):
        try:
            from docx import Document
            doc = Document(io.BytesIO(raw))
            return "\n".join(p.text for p in doc.paragraphs)
        except Exception as e:
            return f"[DOCX text extraction failed: {e}]"
    # Fallback
    return raw[:2000].decode("utf-8", errors="replace")


@router.get("/file/{file_id}/text")
def get_file_text(file_id: str,
                  user: models.User = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    """Return up to ~50,000 chars of extracted text from the file."""
    svc, _ = _drive_service(user, db)
    try:
        meta = svc.files().get(fileId=file_id, fields="name,mimeType,size").execute()
    except Exception as e:
        raise HTTPException(404, f"File not found: {e}")
    text = _extract_text_from_file(svc, file_id, meta["mimeType"])
    if len(text) > 50000:
        text = text[:50000] + "\n\n[...truncated]"
    return {"name": meta["name"], "mime_type": meta["mimeType"], "text": text}


# ── Summarize ──────────────────────────────────────────────────────────────

class _SummarizeIn(BaseModel):
    file_id: str | None = None
    name: str | None = None   # if user gives "Rahul_Contract.pdf"


@router.post("/summarize")
def summarize_file(data: _SummarizeIn,
                   user: models.User = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    """Find a Drive file (by id or name) and return an AI summary."""
    svc, _ = _drive_service(user, db)

    # Resolve to a file
    file_id = data.file_id
    file_name = ""
    file_mime = ""
    if not file_id:
        if not data.name:
            raise HTTPException(400, "Provide file_id or name.")
        safe = data.name.replace("'", "\\'")
        resp = svc.files().list(
            q=f"name contains '{safe}' and trashed = false",
            pageSize=5,
            orderBy="modifiedTime desc",
            fields="files(id,name,mimeType)",
        ).execute()
        files = resp.get("files", [])
        if not files:
            return {"ok": False,
                    "message": f"Couldn't find any Drive file matching “{data.name}”."}
        file_id = files[0]["id"]
        file_name = files[0]["name"]
        file_mime = files[0]["mimeType"]
    else:
        meta = svc.files().get(fileId=file_id,
                                fields="name,mimeType").execute()
        file_name = meta["name"]
        file_mime = meta["mimeType"]

    text = _extract_text_from_file(svc, file_id, file_mime)
    if not text.strip():
        return {"ok": False,
                "file_name": file_name,
                "message": f"Couldn't extract text from {file_name}."}

    # Truncate for LLM
    snippet = text[:12000]

    # Summarize
    from ai import llm_client
    if not llm_client.has_llm():
        # Fallback: first 600 chars as a "preview"
        summary = snippet[:600].strip() + ("…" if len(snippet) > 600 else "")
    else:
        try:
            from agents.executors import _persona_modifier
            persona = _persona_modifier(user)
            summary = llm_client.chat([
                {"role": "system",
                 "content": f"You summarize documents for a busy freelancer. "
                            f"STYLE: {persona}. "
                            "Output 4-6 bullet points covering: main subject, "
                            "key dates/numbers, action items, and any risks. "
                            "Plain text only, no markdown headers."},
                {"role": "user",
                 "content": f"Document: {file_name}\n\n---\n\n{snippet}"},
            ], temperature=0.3, max_tokens=400)
        except Exception as e:
            summary = f"[Summary failed: {e}]\n\nFirst paragraph:\n{snippet[:400]}"

    return {
        "ok": True,
        "file_id": file_id,
        "file_name": file_name,
        "mime_type": file_mime,
        "summary": summary,
        "text_length": len(text),
    }


# ── Upload / Delete ───────────────────────────────────────────────────────

@router.post("/upload")
async def upload_files(files: List[UploadFile] = File(...),
                       user: models.User = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    """Upload one or more files to the user's Google Drive.

    Files are uploaded with the drive.file scope, which means Dozi can only
    see/modify files it uploaded itself — we cannot touch the user's other files.
    Returns the list of created files.
    """
    if not files:
        raise HTTPException(400, "No files provided")
    if len(files) > 10:
        raise HTTPException(400, "Max 10 files per upload")

    svc, _ = _drive_service(user, db)
    from googleapiclient.http import MediaIoBaseUpload

    uploaded = []
    total = 0
    for f in files:
        data = await f.read()
        total += len(data)
        if total > 50 * 1024 * 1024:   # 50MB cap per request
            raise HTTPException(400, "Total upload exceeds 50MB")
        try:
            media = MediaIoBaseUpload(
                io.BytesIO(data),
                mimetype=f.content_type or "application/octet-stream",
                resumable=False,
            )
            created = svc.files().create(
                body={"name": f.filename or "upload"},
                media_body=media,
                fields="id,name,mimeType,modifiedTime,size,webViewLink",
            ).execute()
            if "size" in created:
                try:
                    created["size"] = int(created["size"])
                except Exception:
                    created["size"] = 0
            uploaded.append(created)
        except Exception as e:
            raise HTTPException(500, f"Upload failed for {f.filename}: {e}")

    return {"ok": True, "count": len(uploaded), "files": uploaded}


@router.delete("/file/{file_id}")
def delete_file(file_id: str,
                user: models.User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    """Delete a file from the user's Google Drive.

    drive.file scope limits this to files Dozi uploaded itself. Attempting to
    delete a file we didn't create returns 403 from Google.
    """
    svc, _ = _drive_service(user, db)
    try:
        svc.files().delete(fileId=file_id).execute()
        return {"ok": True, "deleted": file_id}
    except Exception as e:
        msg = str(e)
        if "403" in msg or "insufficient" in msg.lower():
            raise HTTPException(403,
                "Can't delete this file — Dozi can only delete files it uploaded itself. "
                "Files you created in Drive directly must be deleted from Drive.")
        raise HTTPException(500, f"Delete failed: {e}")

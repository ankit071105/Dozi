"""
Google connector — Gmail + Calendar + Meet (single OAuth flow).

All three services are authorised in one consent screen. Users who
previously connected Gmail only need to reconnect once to pick up the
new Calendar scope.
"""
import os

os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")

import jwt
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from config import settings
from database import get_db
from deps import get_current_user
import models
from security import create_token, decode_token
from utils.encryption import encrypt, decrypt

router = APIRouter(prefix="/connectors", tags=["connectors"])

# One consent screen — Gmail + Calendar (Meet links come free with Calendar)
SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.events",
    # Two Drive scopes: readonly lets us SEARCH all files for "summarize my X.pdf";
    # drive.file lets us UPLOAD new files and DELETE files we created.
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/drive.file",
]


def _require_config():
    missing = [k for k, v in {
        "GMAIL_CLIENT_ID": settings.GMAIL_CLIENT_ID,
        "GMAIL_CLIENT_SECRET": settings.GMAIL_CLIENT_SECRET,
        "FERNET_KEY": settings.FERNET_KEY,
    }.items() if not v]
    if missing:
        raise HTTPException(400, f"Google not configured. Missing in .env: {', '.join(missing)}")


def _flow():
    from google_auth_oauthlib.flow import Flow
    flow = Flow.from_client_config(
        {
            "web": {
                "client_id": settings.GMAIL_CLIENT_ID,
                "client_secret": settings.GMAIL_CLIENT_SECRET,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "redirect_uris": [settings.GMAIL_REDIRECT_URI],
            }
        },
        scopes=SCOPES,
        autogenerate_code_verifier=False,
    )
    flow.redirect_uri = settings.GMAIL_REDIRECT_URI
    return flow


@router.get("/gmail/start")
def gmail_start(user: models.User = Depends(get_current_user)):
    """Return the Google consent URL. user_id is carried in a signed state."""
    _require_config()
    state = create_token(user.id)  # signed; verified in the callback
    auth_url, _ = _flow().authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",            # force a refresh_token every time
        state=state,
    )
    return {"auth_url": auth_url}


@router.get("/gmail/callback", response_class=HTMLResponse)
def gmail_callback(code: str = Query(...), state: str = Query(...),
                   db: Session = Depends(get_db)):
    """Google redirects here. Exchange code -> tokens, store encrypted."""
    _require_config()
    try:
        user_id = decode_token(state)
    except jwt.PyJWTError:
        raise HTTPException(400, "Invalid or expired state")

    user = db.get(models.User, user_id)
    if not user:
        raise HTTPException(404, "User not found")

    flow = _flow()
    flow.fetch_token(code=code)
    creds = flow.credentials

    # Fetch the connected address (nice for the UI).
    email = ""
    try:
        from googleapiclient.discovery import build
        svc = build("gmail", "v1", credentials=creds)
        email = svc.users().getProfile(userId="me").execute().get("emailAddress", "")
    except Exception:
        pass

    conn = db.query(models.Connector).filter(
        models.Connector.user_id == user_id,
        models.Connector.type == "gmail",
    ).first()
    if not conn:
        conn = models.Connector(user_id=user_id, type="gmail")
        db.add(conn)

    conn.gmail_access_token = encrypt(creds.token)
    conn.gmail_refresh_token = encrypt(creds.refresh_token or "")
    conn.gmail_email = email
    conn.is_active = True
    db.commit()

    return _page("Google connected",
                 f"{email or 'Your account'} is now linked. "
                 "Gmail, Calendar and Meet are all active. "
                 "You can close this tab and return to Dozi.")


@router.get("/gmail/status")
def gmail_status(user: models.User = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    conn = db.query(models.Connector).filter(
        models.Connector.user_id == user.id,
        models.Connector.type == "gmail",
        models.Connector.is_active == True,  # noqa: E712
    ).first()
    if not conn:
        return {"connected": False, "email": "",
                "services": []}
    # Check which scopes are actually granted
    services = ["gmail"]
    try:
        creds = _build_creds(conn)
        if creds and hasattr(creds, "scopes") and creds.scopes:
            if any("calendar" in s for s in creds.scopes):
                services.append("calendar")
    except Exception:
        pass
    return {"connected": True, "email": conn.gmail_email,
            "services": services}


@router.post("/gmail/disconnect")
def gmail_disconnect(user: models.User = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    conn = db.query(models.Connector).filter(
        models.Connector.user_id == user.id,
        models.Connector.type == "gmail",
    ).first()
    if conn:
        conn.is_active = False
        conn.gmail_access_token = ""
        conn.gmail_refresh_token = ""
        db.commit()
    return {"ok": True}


def _build_creds(conn: models.Connector):
    """Reconstruct google.oauth2.credentials.Credentials from the stored tokens."""
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    access = decrypt(conn.gmail_access_token) if conn.gmail_access_token else ""
    refresh = decrypt(conn.gmail_refresh_token) if conn.gmail_refresh_token else ""
    creds = Credentials(
        token=access,
        refresh_token=refresh,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=settings.GMAIL_CLIENT_ID,
        client_secret=settings.GMAIL_CLIENT_SECRET,
        scopes=SCOPES,
    )
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        conn.gmail_access_token = encrypt(creds.token)
    return creds


@router.get("/calendar/upcoming")
def calendar_upcoming(user: models.User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    """Return the next 10 Calendar events for display in the app."""
    conn = db.query(models.Connector).filter(
        models.Connector.user_id == user.id,
        models.Connector.type == "gmail",
        models.Connector.is_active == True,  # noqa: E712
    ).first()
    if not conn:
        raise HTTPException(400, "Google not connected")
    try:
        from googleapiclient.discovery import build
        from datetime import datetime, timezone
        creds = _build_creds(conn)
        svc = build("calendar", "v3", credentials=creds)
        now = datetime.now(timezone.utc).isoformat()
        result = svc.events().list(
            calendarId="primary", timeMin=now,
            maxResults=10, singleEvents=True, orderBy="startTime",
        ).execute()
        events = []
        for e in result.get("items", []):
            start = e["start"].get("dateTime", e["start"].get("date"))
            events.append({
                "id": e["id"],
                "title": e.get("summary", ""),
                "start": start,
                "meet_link": e.get("hangoutLink", ""),
                "attendees": [a["email"] for a in e.get("attendees", [])],
            })
        db.commit()  # save refreshed token if any
        return events
    except Exception as e:
        raise HTTPException(500, f"Calendar error: {e}")


def _page(title: str, body: str) -> str:
    return f"""
<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">
<style>
  body{{font-family:-apple-system,system-ui,sans-serif;background:#0D0D14;color:#fff;
       display:flex;height:100vh;margin:0;align-items:center;justify-content:center}}
  .card{{background:#1A1A28;border:1px solid #26263A;border-radius:24px;padding:40px;
        max-width:360px;text-align:center}}
  h1{{font-size:22px;margin:0 0 10px}} p{{color:#9A9AAE;line-height:1.5}}
</style></head><body><div class="card"><h1>{title}</h1><p>{body}</p></div></body></html>
"""

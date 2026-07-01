"""
Gmail connector — the only connector. Send + read replies via Gmail API.
Tokens are stored ENCRYPTED and decrypted only here.

🔧 YOU: build the OAuth callback in a connectors router to obtain and store
the tokens (encrypted). Then email_executor can call send() below.
"""
import base64
from email.mime.text import MIMEText

from config import settings
from utils.encryption import decrypt

SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
]


def _service(enc_access: str, enc_refresh: str):
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    creds = Credentials(
        token=decrypt(enc_access), refresh_token=decrypt(enc_refresh),
        client_id=settings.GMAIL_CLIENT_ID, client_secret=settings.GMAIL_CLIENT_SECRET,
        token_uri="https://oauth2.googleapis.com/token", scopes=SCOPES,
    )
    return build("gmail", "v1", credentials=creds)


def send(enc_access, enc_refresh, to, subject, body) -> dict:
    svc = _service(enc_access, enc_refresh)
    msg = MIMEText(body); msg["to"] = to; msg["subject"] = subject
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    sent = svc.users().messages().send(userId="me", body={"raw": raw}).execute()
    return {"id": sent.get("id"), "to": to}

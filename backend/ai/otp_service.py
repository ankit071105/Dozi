"""Email OTP service for signup verification.

Sends a 6-digit code to the user's email. The code expires in 10 minutes.

Sending strategy (cascade):
  1. If SMTP_HOST + SMTP_USER + SMTP_PASS are set in .env → send via SMTP
     (production-ready: works with Gmail app-passwords, SendGrid, etc.)
  2. Otherwise → print the code to backend logs (demo mode; useful during
     hackathon dev when you don't want to wire up SMTP yet).

Phone OTP is intentionally NOT included — real SMS needs Twilio/MSG91
+ DLT in India, which isn't feasible in a hackathon build.
"""
import os
import random
import smtplib
import string
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from sqlalchemy.orm import Session

import models


CODE_LEN = 6
CODE_TTL_MIN = 10


def _generate_code() -> str:
    return "".join(random.choices(string.digits, k=CODE_LEN))


def generate_and_store(email: str, db: Session, purpose: str = "email_verify") -> str:
    """Create an OTP for the given email, invalidate older ones, persist."""
    # Mark older codes for this email/purpose as used (single-active-code policy)
    db.query(models.OtpCode).filter(
        models.OtpCode.email == email.lower(),
        models.OtpCode.purpose == purpose,
        models.OtpCode.used == False,  # noqa: E712
    ).update({models.OtpCode.used: True})

    code = _generate_code()
    rec = models.OtpCode(
        email=email.lower(),
        code=code,
        purpose=purpose,
        expires_at=datetime.utcnow() + timedelta(minutes=CODE_TTL_MIN),
        used=False,
    )
    db.add(rec)
    db.commit()
    return code


def verify(email: str, code: str, db: Session,
           purpose: str = "email_verify") -> bool:
    """Return True if code matches an unused, unexpired OTP. Marks used on success."""
    rec = db.query(models.OtpCode).filter(
        models.OtpCode.email == email.lower(),
        models.OtpCode.purpose == purpose,
        models.OtpCode.code == code,
        models.OtpCode.used == False,  # noqa: E712
        models.OtpCode.expires_at > datetime.utcnow(),
    ).order_by(models.OtpCode.created_at.desc()).first()
    if not rec:
        return False
    rec.used = True
    db.commit()
    return True


def send_via_smtp_or_log(email: str, code: str, name: str = "") -> dict:
    """Send the OTP email. Falls back to console log in dev mode.
    Returns {sent: bool, mode: 'smtp'|'log', error: str|None}."""
    smtp_host = os.getenv("SMTP_HOST", "").strip()
    smtp_user = os.getenv("SMTP_USER", "").strip()
    smtp_pass = os.getenv("SMTP_PASS", "").strip()
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_from = os.getenv("SMTP_FROM", smtp_user or "noreply@dozi.app")

    body_html = _build_html(name or email.split("@")[0], code)
    body_text = (
        f"Hi {name or 'there'},\n\n"
        f"Your Dozi verification code is: {code}\n\n"
        f"It expires in {CODE_TTL_MIN} minutes. If you didn't request this, "
        "you can ignore this email.\n\n— Dozi"
    )

    if not (smtp_host and smtp_user and smtp_pass):
        # Demo mode: log the code prominently
        print("\n" + "=" * 56)
        print(f"  EMAIL OTP (dev mode — no SMTP configured)")
        print(f"  to:   {email}")
        print(f"  code: {code}")
        print(f"  exp:  in {CODE_TTL_MIN} minutes")
        print("=" * 56 + "\n", flush=True)
        return {"sent": True, "mode": "log", "error": None}

    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = f"{code} is your Dozi verification code"
        msg["From"] = smtp_from
        msg["To"] = email
        msg.attach(MIMEText(body_text, "plain"))
        msg.attach(MIMEText(body_html, "html"))
        with smtplib.SMTP(smtp_host, smtp_port) as s:
            s.starttls()
            s.login(smtp_user, smtp_pass)
            s.sendmail(smtp_from, [email], msg.as_string())
        return {"sent": True, "mode": "smtp", "error": None}
    except Exception as e:  # noqa: BLE001
        # SMTP failed — fall back to log so user isn't blocked in dev
        print(f"\n[OTP fallback] SMTP failed ({e}). Code for {email}: {code}\n",
              flush=True)
        return {"sent": True, "mode": "log", "error": str(e)}


def _build_html(name: str, code: str) -> str:
    return f"""<!DOCTYPE html>
<html><body style="font-family:-apple-system,Arial,sans-serif;
background:#071214;color:#E8F5F6;margin:0;padding:24px">
<div style="max-width:480px;margin:0 auto;background:#0B1A1D;
border-radius:20px;padding:32px;border:1px solid #1B3338;text-align:center">
  <div style="background:linear-gradient(135deg,#CFF0F4,#A8E0E6);
  border-radius:14px;padding:4px 14px;display:inline-block;margin-bottom:24px">
    <span style="color:#051F23;font-weight:900;font-size:16px">Dozi</span>
  </div>
  <h2 style="margin:0 0 6px;font-size:22px">Verify your email</h2>
  <p style="color:#8AA3A6;margin:0 0 28px">Hi {name}, enter this code in the app:</p>
  <div style="display:inline-block;background:#102328;border:1px solid #1B3338;
  padding:18px 28px;border-radius:14px;margin-bottom:24px">
    <span style="font-size:36px;font-weight:900;letter-spacing:12px;
    color:#CFF0F4">{code}</span>
  </div>
  <p style="color:#8AA3A6;font-size:13px;margin:0">
    This code expires in {CODE_TTL_MIN} minutes. If you didn't request it,
    you can ignore this email.</p>
  <p style="color:#3A5A5E;font-size:11px;margin-top:24px;
  border-top:1px solid #1B3338;padding-top:16px">
    Sent by Dozi — AI Coworker for Gen Z freelancers</p>
</div></body></html>"""

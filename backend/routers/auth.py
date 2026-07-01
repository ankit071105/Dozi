"""Auth: register, login, me, OTP."""
from pydantic import BaseModel
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from database import get_db
from deps import get_current_user
import models, schemas
from security import hash_password, verify_password, create_token
from ai import otp_service

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", response_model=schemas.TokenOut)
def register(data: schemas.RegisterIn, db: Session = Depends(get_db)):
    if db.query(models.User).filter(models.User.email == data.email).first():
        raise HTTPException(400, "Email already registered")
    user = models.User(name=data.name, email=data.email,
                       password_hash=hash_password(data.password))
    db.add(user)
    db.commit()
    db.refresh(user)

    # Auto-send an OTP so the client can prompt the user to verify
    code = otp_service.generate_and_store(user.email, db)
    otp_service.send_via_smtp_or_log(user.email, code, name=user.name)

    return schemas.TokenOut(access_token=create_token(user.id),
                            user_id=user.id, name=user.name)


@router.post("/login", response_model=schemas.TokenOut)
def login(data: schemas.LoginIn, db: Session = Depends(get_db)):
    user = db.query(models.User).filter(models.User.email == data.email).first()
    if not user or not verify_password(data.password, user.password_hash):
        raise HTTPException(401, "Invalid email or password")
    return schemas.TokenOut(access_token=create_token(user.id),
                            user_id=user.id, name=user.name)


@router.get("/me")
def me(user: models.User = Depends(get_current_user)):
    return {"id": user.id, "name": user.name, "email": user.email,
            "email_verified": bool(getattr(user, "email_verified", False)),
            "ai_name": getattr(user, "ai_name", "Dozi") or "Dozi",
            "ai_avatar": getattr(user, "ai_avatar", "sparkle") or "sparkle",
            "ai_role": getattr(user, "ai_role", "assistant") or "assistant",
            "ai_personality": getattr(user, "ai_personality", "friendly") or "friendly",
            "briefing_time": user.briefing_time,
            "language_pref": user.language_pref}


class _AiCoworkerIn(BaseModel):
    ai_name: str
    ai_avatar: str = "sparkle"   # sparkle|male1|male2|female1|female2|photo


@router.patch("/ai-coworker")
def set_ai_coworker(data: _AiCoworkerIn,
                    user: models.User = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    name = (data.ai_name or "").strip()
    if not name:
        raise HTTPException(400, "AI coworker name required.")
    if len(name) > 30:
        raise HTTPException(400, "Name must be 30 characters or less.")
    user.ai_name = name
    if data.ai_avatar in ("sparkle", "male1", "male2", "female1", "female2", "photo"):
        user.ai_avatar = data.ai_avatar
    db.commit()
    return {"ok": True, "ai_name": user.ai_name, "ai_avatar": user.ai_avatar}


class _LangIn(BaseModel):
    language_pref: str   # "en" | "hi"


@router.patch("/language")
def set_language(data: _LangIn,
                 user: models.User = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    if data.language_pref not in ("en", "hi"):
        raise HTTPException(400, "language_pref must be 'en' or 'hi'")
    user.language_pref = data.language_pref
    db.commit()
    return {"ok": True, "language_pref": user.language_pref}


# ── OTP routes ─────────────────────────────────────────────────────────────

class _SendOtpIn(BaseModel):
    email: str | None = None  # if omitted, uses current user's email


class _VerifyOtpIn(BaseModel):
    code: str
    email: str | None = None


@router.post("/send-otp")
def send_otp(data: _SendOtpIn,
             user: models.User = Depends(get_current_user),
             db: Session = Depends(get_db)):
    email = (data.email or user.email).strip().lower()
    if not email:
        raise HTTPException(400, "Email required")
    code = otp_service.generate_and_store(email, db)
    result = otp_service.send_via_smtp_or_log(email, code, name=user.name)
    return {"ok": True, "delivery": result["mode"],
            "message": ("Verification code sent to your email." if result["mode"] == "smtp"
                        else "Verification code generated (check backend logs in dev mode).")}


@router.post("/verify-otp")
def verify_otp(data: _VerifyOtpIn,
               user: models.User = Depends(get_current_user),
               db: Session = Depends(get_db)):
    email = (data.email or user.email).strip().lower()
    if not data.code or len(data.code) != otp_service.CODE_LEN:
        raise HTTPException(400, f"Code must be {otp_service.CODE_LEN} digits")
    if not otp_service.verify(email, data.code, db):
        raise HTTPException(400, "Invalid or expired code.")
    user.email_verified = True
    db.commit()
    return {"ok": True, "email_verified": True}


class BriefingTimeIn(BaseModel):
    time: str  # "HH:MM" 24h


@router.patch("/briefing-time")
def set_briefing_time(data: BriefingTimeIn,
                      user: models.User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    import re
    if not re.fullmatch(r"[0-2]\d:[0-5]\d", data.time or ""):
        raise HTTPException(400, "time must be HH:MM (24h), e.g. 09:00")
    user.briefing_time = data.time
    user.last_briefed_on = ""
    db.commit()
    return {"ok": True, "briefing_time": user.briefing_time}

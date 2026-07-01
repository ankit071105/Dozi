"""Password hashing (pbkdf2_sha256, pure-Python) + JWT create/decode."""
from datetime import datetime, timedelta

import jwt
from passlib.context import CryptContext

from config import settings

# pbkdf2_sha256 avoids native bcrypt build issues — reliable everywhere.
_pwd = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")


def hash_password(password: str) -> str:
    return _pwd.hash(password)


def verify_password(password: str, hashed: str) -> bool:
    return _pwd.verify(password, hashed)


def create_token(user_id: str) -> str:
    payload = {
        "sub": user_id,
        "exp": datetime.utcnow() + timedelta(minutes=settings.JWT_EXPIRE_MINUTES),
        "iat": datetime.utcnow(),
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGO)


def decode_token(token: str) -> str:
    """Return user_id from a valid token, else raise jwt errors."""
    payload = jwt.decode(token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGO])
    return payload["sub"]

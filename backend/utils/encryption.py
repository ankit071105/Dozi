"""Encrypt connector tokens (Gmail) before they touch the DB."""
from cryptography.fernet import Fernet
from config import settings

_fernet = Fernet(settings.FERNET_KEY.encode()) if settings.FERNET_KEY else None


def encrypt(plaintext: str) -> str:
    if not _fernet:
        raise RuntimeError("FERNET_KEY not set")
    return _fernet.encrypt(plaintext.encode()).decode()


def decrypt(ciphertext: str) -> str:
    if not _fernet:
        raise RuntimeError("FERNET_KEY not set")
    return _fernet.decrypt(ciphertext.encode()).decode()


if __name__ == "__main__":
    print("FERNET_KEY=" + Fernet.generate_key().decode())

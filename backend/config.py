"""Central configuration. All secrets come from .env (never hard-code)."""
from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # ── Database ────────────────────────────────────────────────────
    # Default: local SQLite (zero setup, real persistence on disk).
    # To use Supabase/Postgres, set DATABASE_URL in .env, e.g.
    #   postgresql+psycopg://user:pass@host:5432/postgres
    DATABASE_URL: str = "sqlite:///./dozi.db"

    # ── Auth ────────────────────────────────────────────────────────
    # 🔧 YOU: set a long random string in production.
    JWT_SECRET: str = "change-me-in-production-please-32chars-min"
    JWT_ALGO: str = "HS256"
    JWT_EXPIRE_MINUTES: int = 60 * 24 * 7  # 7 days

    # ── AI: Groq (primary) ──────────────────────────────────────────
    GROQ_API_KEY: str = ""                      # 🔧 console.groq.com/keys
    GROQ_MODEL: str = "llama-3.3-70b-versatile"

    # ── AI: Gemini (fallback + long context + embeddings) ───────────
    GEMINI_API_KEY: str = ""                    # 🔧 aistudio.google.com/apikey
    GEMINI_MODEL: str = "gemini-1.5-flash"
    GEMINI_EMBED_MODEL: str = "text-embedding-004"
    PRIMARY_LLM: str = "groq"                   # "groq" or "gemini"

    # ── Token encryption (Gmail tokens) ─────────────────────────────
    FERNET_KEY: str = ""                        # 🔧 python -m utils.encryption

    # ── Gmail OAuth (optional) ──────────────────────────────────────
    GMAIL_CLIENT_ID: str = ""
    GMAIL_CLIENT_SECRET: str = ""
    GMAIL_REDIRECT_URI: str = "http://localhost:8000/connectors/gmail/callback"

    # ── App ─────────────────────────────────────────────────────────
    APP_ENV: str = "development"
    TIMEZONE: str = "Asia/Kolkata"


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()

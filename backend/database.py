"""SQLAlchemy engine + session. SQLite by default, Postgres via DATABASE_URL."""
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base

from config import settings

# check_same_thread is a SQLite-only flag (needed because the scheduler runs
# in a background thread). Harmless to omit for Postgres.
connect_args = (
    {"check_same_thread": False}
    if settings.DATABASE_URL.startswith("sqlite")
    else {}
)

engine = create_engine(settings.DATABASE_URL, connect_args=connect_args, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
Base = declarative_base()


def get_db():
    """FastAPI dependency: yields a session, always closes it."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db():
    """Create all tables, then apply tiny additive migrations."""
    import models  # noqa: F401 — registers models on Base
    Base.metadata.create_all(bind=engine)
    _migrate()


def _migrate():
    """Add columns that may be missing on an existing database (no data loss).

    create_all() never ALTERs existing tables, so new columns added to the
    models won't appear on an old dozi.db. These guarded ALTERs fix that.
    """
    statements = [
        "ALTER TABLE tasks ADD COLUMN due_alerted BOOLEAN DEFAULT 0",
        "ALTER TABLE users ADD COLUMN last_briefed_on VARCHAR DEFAULT ''",
        "ALTER TABLE users ADD COLUMN last_nudged_on VARCHAR DEFAULT ''",
        "ALTER TABLE users ADD COLUMN last_report_week VARCHAR DEFAULT ''",
        "ALTER TABLE clients ADD COLUMN health_score INTEGER DEFAULT 70",
        "ALTER TABLE clients ADD COLUMN last_contact_days INTEGER DEFAULT 0",
        "ALTER TABLE users ADD COLUMN email_verified BOOLEAN DEFAULT 0",
        "ALTER TABLE users ADD COLUMN ai_name VARCHAR DEFAULT 'Dozi'",
        "ALTER TABLE users ADD COLUMN ai_avatar VARCHAR DEFAULT 'sparkle'",
        "ALTER TABLE users ADD COLUMN ai_role VARCHAR DEFAULT 'assistant'",
        "ALTER TABLE users ADD COLUMN ai_personality VARCHAR DEFAULT 'friendly'",
        "ALTER TABLE tasks ADD COLUMN reminder_count INTEGER DEFAULT 1",
        "ALTER TABLE tasks ADD COLUMN reminder_gaps JSON DEFAULT '[]'",
        "ALTER TABLE tasks ADD COLUMN mark_complete_notified BOOLEAN DEFAULT 0",
    ]
    with engine.begin() as conn:
        for sql in statements:
            try:
                conn.exec_driver_sql(sql)
            except Exception:
                pass  # already exists -> ignore

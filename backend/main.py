"""
Dozi backend — FastAPI entry point.

Run:  uvicorn main:app --reload
Docs: http://localhost:8000/docs

Works out of the box on SQLite with no AI key (heuristic parser). Add a
GROQ_API_KEY for real AI parsing, and DATABASE_URL for Postgres/Supabase.
"""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from config import settings
from database import init_db
import scheduler
from ai.llm_client import has_llm
from routers import auth, agent, tasks, reminders, clients, notifications, connectors, automations, memories, drive

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    scheduler.start()
    yield


app = FastAPI(title="Dozi API", version="1.0.0", lifespan=lifespan)

# 🔧 YOU: restrict allow_origins to your app domain in production.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

for r in (auth, agent, tasks, reminders, clients, notifications, connectors, automations, memories, drive):
    app.include_router(r.router)


@app.get("/")
def health():
    return {
        "app": "Dozi",
        "env": settings.APP_ENV,
        "ai": "live" if has_llm() else "heuristic-fallback",
        "primary_llm": settings.PRIMARY_LLM,
        "db": "sqlite" if settings.DATABASE_URL.startswith("sqlite") else "postgres",
    }

# Dozi Backend — Clean install

## Setup (do this once)

```bash
cd backend-complete
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
cp .env.example .env
python -m utils.encryption    # prints a FERNET_KEY — paste into .env
```

Then edit `.env`:
- `GROQ_API_KEY=` your Groq key (or leave blank for heuristic fallback)
- `GMAIL_CLIENT_ID=` from Google Cloud Console
- `GMAIL_CLIENT_SECRET=` from Google Cloud Console
- `GMAIL_REDIRECT_URI=http://localhost:8000/connectors/gmail/callback`

## Run

```bash
source venv/bin/activate
uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

Backend will be at: http://localhost:8000
API docs at: http://localhost:8000/docs
Phone access: http://<your-laptop-ip>:8000

## Sanity check (if uvicorn fails)

```bash
source venv/bin/activate
python -c "import routers.connectors; print('OK')"
```

If that prints `OK`, run uvicorn. If it prints any error, that's the real
problem to fix (usually a missing package — fix with `pip install -r requirements.txt`).

## Endpoints

- POST /auth/register, /auth/login, GET /auth/me
- POST /auth/send-otp, /auth/verify-otp
- PATCH /auth/ai-coworker
- POST /agent/ask, /agent/ask-with-attachments
- GET/POST/PATCH/DELETE /tasks, /reminders, /clients, /notifications, /memories
- GET /automations, POST /automations
- Connectors: /connectors/gmail/start, /callback, /status, /disconnect
- Calendar: /connectors/calendar/upcoming
- Drive: /drive/files, /drive/quota, /drive/file/{id}/text, /drive/summarize,
         /drive/upload, DELETE /drive/file/{id}

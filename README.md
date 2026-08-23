# Schedulo Backend

FastAPI service for Schedulo. This service will own authentication integration, school configuration, timetable persistence, validation, and the OR-Tools CP-SAT scheduling engine.

## Local setup

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python run.py
```

Health check: `http://localhost:8000/health`

## Online delivery

The default `GOOGLE_MEET_MODE=demo` produces deterministic, clearly labelled
hackathon links. To create real Google Meet spaces, set
`GOOGLE_MEET_MODE=google` and provide a Google Workspace OAuth token in
`GOOGLE_MEET_ACCESS_TOKEN`.

For a reliable live demo without OAuth, create a real Meet room and set
`GOOGLE_MEET_MODE=static` with its full URL in `GOOGLE_MEET_STATIC_URL`. All
published periods will use that working room. Use **Sync links** after changing
the environment variables to replace links in an existing publication.

Email previews remain simulated until SMTP is configured. Set
`ENABLE_ONLINE_REMINDERS=1` with the `SMTP_*` values to run the guarded
background dispatcher. It checks every 30 seconds, sends at the school's
configured lead time, and records each class/date to prevent duplicate emails.

Run the test suite with:

```bash
pytest -q
```

## Modules

- `app/api/` — HTTP routes
- `app/models/` — database models
- `app/schemas/` — request/response schemas
- `app/services/` — application services
- `app/solver/` — CP-SAT model and diagnostics
- `tests/` — API and solver tests

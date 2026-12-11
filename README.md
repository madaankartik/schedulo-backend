# Schedulo Backend

FastAPI service for Schedulo. It stores the school setup, generates a
clash-free weekly timetable with Google OR-Tools CP-SAT, validates edits, and
plans cover when a teacher is absent.

## What it does

- **Timetable generation**: every lesson is placed with no teacher or class
  double-booking, per-class period limits, and before/after lunch rules. The
  solver then improves the result: double periods stay together, long runs of
  lessons are avoided, and each teacher's days are kept even. Optional hard
  limits cap a teacher's lessons per day and lessons in a row.
- **Rooms**: each section has a home room; subjects can need a lab, computer
  lab or ground for some of their weekly periods. No special room is
  double-booked and a section is only placed in a room that seats it.
- **CSV import**: teachers with their lessons, subjects, rooms and home rooms,
  each with a row-by-row preview. Comma, semicolon and tab files are accepted.
- **Conflict explanation**: when a timetable is impossible, the API says why in
  plain language with numbers and a suggested fix (for example, "12 lessons
  must fall in P6–P7 but there are only 10 such slots").
- **Validated edits**: moving or swapping a period is rejected if it creates a
  clash.
- **Absence cover**: mark a teacher absent for a date and get ranked
  substitutes (free that period, subject match, class familiarity, daily load).
  The cover plan is saved for that date and the weekly timetable is unchanged.
- **Online mode**: publish the timetable with meeting links and serve a student
  calendar.
- **Auth**: email/password and Google OAuth, with JWT access tokens. Every
  school route requires the token of the account that owns that school.

## Tech stack

Python, FastAPI, SQLAlchemy, Pydantic, Google OR-Tools CP-SAT. SQLite locally,
PostgreSQL when `DATABASE_URL` is set.

## Project structure

```text
app/api/        HTTP routes
app/models/     database models
app/schemas/    request and response schemas
app/services/   online publishing and reminders
app/solver/     CP-SAT timetable model, validation and conflict diagnostics
tests/          API and solver tests
```

## Run locally

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python run.py
```

The API runs at `http://localhost:8000` (health check: `/health`). With the
`DATABASE_URL` line removed from `.env`, it uses a local SQLite file.

## Environment variables

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | PostgreSQL connection string. Omit to use SQLite. |
| `FRONTEND_ORIGIN` | Allowed frontend origin(s) for CORS, comma separated. |
| `API_PUBLIC_URL` | Public URL of this API, used for the Google OAuth callback. |
| `JWT_SECRET` | Long random string used to sign access tokens. |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Google sign-in. Optional. |
| `GOOGLE_MEET_MODE` | `demo` (default, sample links), `static` or `google`. |
| `GOOGLE_MEET_STATIC_URL` | One real Meet room used for every period in `static` mode. |
| `GOOGLE_MEET_ACCESS_TOKEN` | Google Workspace token for `google` mode. |
| `ENABLE_ONLINE_REMINDERS`, `SMTP_*` | Email reminders. Off by default. |
| `SCHEDULO_POLISH_SECONDS` | Seconds spent improving a valid timetable. Default 6. |

## Tests

```bash
pytest -q
```

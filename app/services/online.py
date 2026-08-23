import hashlib
import os
import smtplib
from datetime import datetime, timezone
from email.message import EmailMessage

import httpx


DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]


def entry_key(entry: dict, index: int = 0) -> str:
    return str(
        entry.get("entryId")
        or "|".join(
            [
                str(entry.get("day", "")),
                str(entry.get("period", "")),
                str(entry.get("className", "")),
                str(entry.get("subject", "")),
                str(entry.get("teacher", "")),
                str(index),
            ]
        )
    )


def default_period_times(periods: int, start_minutes: int = 8 * 60 + 30) -> dict:
    times = {}
    for period in range(1, max(1, periods) + 1):
        start = start_minutes + (period - 1) * 50
        end = start + 45
        times[str(period)] = {
            "start": f"{start // 60:02d}:{start % 60:02d}",
            "end": f"{end // 60:02d}:{end % 60:02d}",
        }
    return times


def _demo_meet_url(school_id: int, key: str) -> str:
    token = hashlib.sha256(f"{school_id}:{key}".encode()).hexdigest()[:12]
    return f"https://meet.google.com/lookup/schedulo-{token}"


def create_meeting_space(school_id: int, key: str) -> dict:
    mode = os.getenv("GOOGLE_MEET_MODE", "demo").strip().lower()
    static_url = os.getenv("GOOGLE_MEET_STATIC_URL", "").strip()
    if (
        mode == "static"
        and static_url.startswith("https://meet.google.com/")
    ):
        return {
            "meetingUrl": static_url,
            "providerId": f"static:{hashlib.sha1(static_url.encode()).hexdigest()[:14]}",
            "provider": "google-meet",
            "simulated": False,
        }
    access_token = os.getenv("GOOGLE_MEET_ACCESS_TOKEN", "").strip()
    if mode == "google" and access_token:
        try:
            response = httpx.post(
                "https://meet.googleapis.com/v2/spaces",
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json",
                },
                json={},
                timeout=12,
            )
            response.raise_for_status()
            payload = response.json()
            return {
                "meetingUrl": payload["meetingUri"],
                "providerId": payload.get("name", ""),
                "provider": "google-meet",
                "simulated": False,
            }
        except (httpx.HTTPError, KeyError, ValueError):
            pass
    return {
        "meetingUrl": _demo_meet_url(school_id, key),
        "providerId": f"demo:{hashlib.sha1(key.encode()).hexdigest()[:14]}",
        "provider": "google-meet-demo",
        "simulated": True,
    }


def publish_online_timetable(school, *, force: bool = False) -> dict:
    setup = dict(school.setup or {})
    if setup.get("deliveryMode", "physical") != "online":
        raise ValueError("Switch this timetable to Online mode before publishing.")
    entries = school.timetable or []
    if not entries:
        raise ValueError("Approve a timetable before publishing it online.")

    previous = setup.get("onlinePublication") or {}
    previous_links = previous.get("links") or {}
    links = {}
    for index, entry in enumerate(entries):
        key = entry_key(entry, index)
        existing = previous_links.get(key)
        if existing and not force:
            links[key] = existing
            continue
        created = create_meeting_space(school.id, key)
        links[key] = {
            **created,
            "entryKey": key,
            "className": entry.get("className", ""),
            "teacher": entry.get("teacher", ""),
            "day": entry.get("day", ""),
            "period": entry.get("period"),
        }

    publication = {
        "status": "published",
        "version": int(previous.get("version") or 0) + 1,
        "publishedAt": datetime.now(timezone.utc).isoformat(),
        "provider": "google-meet",
        "simulated": any(item.get("simulated") for item in links.values()),
        "entries": len(entries),
        "links": links,
    }
    setup["onlinePublication"] = publication
    school.setup = setup
    return publication


def enrich_entries(entries: list[dict], publication: dict | None) -> list[dict]:
    links = (publication or {}).get("links") or {}
    enriched = []
    for index, entry in enumerate(entries or []):
        key = entry_key(entry, index)
        enriched.append({**entry, "online": links.get(key), "entryKey": key})
    return enriched


def _notification_day(entries: list[dict], preferred: str | None = None) -> str:
    available = [entry.get("day") for entry in entries if entry.get("day")]
    if preferred in available:
        return preferred
    today = datetime.now().strftime("%A")
    if today in available:
        return today
    return next((day for day in DAY_NAMES if day in available), today)


def build_reminder_jobs(school, *, preferred_day: str | None = None) -> list[dict]:
    setup = school.setup or {}
    publication = setup.get("onlinePublication") or {}
    if publication.get("status") != "published":
        return []
    students = setup.get("students") or []
    teachers = setup.get("teachers") or []
    teacher_email = {
        teacher.get("name"): teacher.get("email")
        for teacher in teachers
        if teacher.get("name") and teacher.get("email")
    }
    settings = setup.get("onlineSettings") or {}
    times = settings.get("periodTimes") or default_period_times(int(setup.get("periods") or 6))
    reminder_minutes = int(settings.get("reminderMinutes") or 10)
    entries = enrich_entries(school.timetable or [], publication)
    day = _notification_day(entries, preferred_day)
    jobs = []
    for entry in entries:
        if entry.get("day") != day or not (entry.get("online") or {}).get("meetingUrl"):
            continue
        recipients = [
            student.get("email")
            for student in students
            if student.get("className") == entry.get("className") and student.get("email")
        ]
        if teacher_email.get(entry.get("teacher")):
            recipients.append(teacher_email[entry.get("teacher")])
        period_time = times.get(str(entry.get("period")), {})
        jobs.append(
            {
                "entryKey": entry["entryKey"],
                "day": day,
                "period": entry.get("period"),
                "start": period_time.get("start", ""),
                "subject": entry.get("subject", ""),
                "className": entry.get("className", ""),
                "teacher": entry.get("teacher", ""),
                "meetingUrl": entry["online"]["meetingUrl"],
                "recipients": list(dict.fromkeys(recipients)),
                "reminderMinutes": reminder_minutes,
            }
        )
    return jobs


def dispatch_reminder(job: dict, *, dry_run: bool = True) -> dict:
    recipients = job.get("recipients") or []
    if dry_run or not recipients or not os.getenv("SMTP_HOST"):
        return {**job, "delivery": "simulated", "sent": False}

    message = EmailMessage()
    message["Subject"] = f"{job['subject']} begins in {job['reminderMinutes']} minutes"
    message["From"] = os.getenv("SMTP_FROM", "notifications@schedulo.local")
    message["To"] = ", ".join(recipients)
    message.set_content(
        f"{job['className']} · {job['subject']}\n"
        f"Teacher: {job['teacher']}\n"
        f"Starts at: {job['start']}\n"
        f"Join class: {job['meetingUrl']}\n"
    )
    port = int(os.getenv("SMTP_PORT", "587"))
    with smtplib.SMTP(os.environ["SMTP_HOST"], port, timeout=12) as smtp:
        smtp.starttls()
        if os.getenv("SMTP_USERNAME"):
            smtp.login(os.environ["SMTP_USERNAME"], os.getenv("SMTP_PASSWORD", ""))
        smtp.send_message(message)
    return {**job, "delivery": "email", "sent": True}


def dispatch_due_reminders(school, *, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now()
    jobs = build_reminder_jobs(school, preferred_day=now.strftime("%A"))
    setup = dict(school.setup or {})
    sent_keys = set(setup.get("sentReminderKeys") or [])
    results = []
    current_minutes = now.hour * 60 + now.minute
    for job in jobs:
        try:
            hour, minute = (int(part) for part in job["start"].split(":"))
        except (KeyError, ValueError, AttributeError):
            continue
        reminder_at = hour * 60 + minute - int(job.get("reminderMinutes") or 10)
        key = f"{now.date().isoformat()}:{job['entryKey']}"
        if reminder_at != current_minutes or key in sent_keys:
            continue
        results.append(dispatch_reminder(job, dry_run=False))
        sent_keys.add(key)

    if results:
        setup["sentReminderKeys"] = sorted(sent_keys)[-500:]
        setup["notificationLog"] = {
            "dispatchedAt": now.isoformat(),
            "dryRun": False,
            "count": len(results),
        }
        school.setup = setup
    return results

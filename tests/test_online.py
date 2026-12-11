from copy import deepcopy
from datetime import datetime

from app.api.routes import _ensure_demo_student
from app.models import School
from app.services.online import (
    build_reminder_jobs,
    default_period_times,
    dispatch_due_reminders,
    enrich_entries,
    publish_online_timetable,
)


def online_school() -> School:
    school = School(
        id=7,
        name="Green Valley Public School",
        academic_year="2026-27",
        timetable=[
            {
                "entryId": "english-6a-mon-1",
                "day": "Monday",
                "period": 1,
                "className": "Class 6 A",
                "subject": "English",
                "teacher": "Aarav Sharma",
            }
        ],
        setup={
            "deliveryMode": "online",
            "periods": 6,
            "onlineSettings": {
                "reminderMinutes": 10,
                "periodTimes": default_period_times(6),
            },
            "teachers": [
                {"name": "Aarav Sharma", "email": "aarav@greenvalley.edu"}
            ],
            "students": [
                {
                    "id": "student_001",
                    "name": "Riya Kapoor",
                    "email": "riya@greenvalley.edu",
                    "className": "Class 6 A",
                    "accessCode": "2468",
                }
            ],
        },
    )
    return school


def test_online_publication_adds_links_without_mutating_master_entries() -> None:
    school = online_school()
    original = deepcopy(school.timetable)

    publication = publish_online_timetable(school)
    enriched = enrich_entries(school.timetable, publication)

    assert school.timetable == original
    assert publication["status"] == "published"
    assert publication["simulated"] is True
    assert enriched[0]["online"]["meetingUrl"].startswith("https://meet.google.com/")


def test_republishing_reuses_existing_meeting_space() -> None:
    school = online_school()
    first = publish_online_timetable(school)
    second = publish_online_timetable(school)

    assert first["links"] == second["links"]
    assert second["version"] == 2


def test_static_mode_uses_a_real_meet_url(monkeypatch) -> None:
    meet_url = "https://meet.google.com/abc-defg-hij"
    monkeypatch.setenv("GOOGLE_MEET_MODE", "static")
    monkeypatch.setenv("GOOGLE_MEET_STATIC_URL", meet_url)
    school = online_school()

    publication = publish_online_timetable(school)
    link = next(iter(publication["links"].values()))

    assert link["meetingUrl"] == meet_url
    assert link["provider"] == "google-meet"
    assert link["simulated"] is False
    assert publication["simulated"] is False


def test_reminder_jobs_target_only_the_scheduled_class() -> None:
    school = online_school()
    publish_online_timetable(school)

    jobs = build_reminder_jobs(school, preferred_day="Monday")

    assert len(jobs) == 1
    assert jobs[0]["recipients"] == [
        "riya@greenvalley.edu",
        "aarav@greenvalley.edu",
    ]
    assert jobs[0]["reminderMinutes"] == 10


def test_due_reminders_are_dispatched_only_once(monkeypatch) -> None:
    school = online_school()
    publish_online_timetable(school)
    monkeypatch.setattr(
        "app.services.online.dispatch_reminder",
        lambda job, dry_run=False: {**job, "sent": True},
    )
    now = datetime(2026, 11, 30, 8, 20)

    first = dispatch_due_reminders(school, now=now)
    second = dispatch_due_reminders(school, now=now)

    assert len(first) == 1
    assert second == []


def test_demo_student_is_provisioned_for_an_online_school() -> None:
    school = online_school()
    school.setup = {**school.setup, "students": []}

    student = _ensure_demo_student(school)

    assert student["email"] == "riya@schedulo.school"
    assert student["className"] == "Class 6 A"
    assert school.setup["onlineSettings"]["schoolEmailDomain"] == "schedulo.school"

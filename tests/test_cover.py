import uuid
from datetime import date, timedelta

from fastapi.testclient import TestClient

from app.main import app
from app.solver.scheduler import longest_run

client = TestClient(app)

SECTIONS = ["Class 6 A", "Class 6 B", "Class 6 C"]
SUBJECTS = {"Maths": 5, "English": 5, "Science": 5, "Hindi": 5, "Art": 2}
TEACHERS = {"Maths": ["Asha", "Bina"], "English": ["Chitra", "Dev"], "Science": ["Esha", "Farid"], "Hindi": ["Gita", "Hari"], "Art": ["Indu"]}
SETUP = {
    "days": 5,
    "periods": 6,
    "classPeriods": {"Class 6": 6},
    "classes": ["Class 6"],
    "sections": {"Class 6": ["A", "B", "C"]},
    "limits": {"teacherMaxPerDay": 4, "teacherMaxConsecutive": 3},
    "teachers": [{"name": name} for names in TEACHERS.values() for name in names],
    "assignments": [
        {"teacher": TEACHERS[subject][index % len(TEACHERS[subject])], "subject": subject, "className": section, "periods": periods}
        for index, section in enumerate(SECTIONS)
        for subject, periods in SUBJECTS.items()
    ],
}


def next_weekday(weekday: int) -> date:
    today = date.today()
    return today + timedelta(days=(weekday - today.weekday()) % 7 or 7)


MONDAY = next_weekday(0)


def school() -> dict:
    email = f"{uuid.uuid4().hex[:10]}@example.test"
    token = client.post("/api/v1/auth/signup", json={"email": email, "password": "secret12", "full_name": "Coordinator"}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    school_id = client.post("/api/v1/organizations", json={"name": "Cover School"}, headers=headers).json()["school_id"]
    base = f"/api/v1/schools/{school_id}"
    client.put(f"{base}/setup", json={"setup": SETUP}, headers=headers)
    assert client.post(f"{base}/generate", headers=headers).json()["entries"]
    assert client.post(f"{base}/timetable/save-draft", headers=headers).status_code == 200
    timetable = client.get(f"{base}/timetable", headers=headers).json()["entries"]
    return {"base": base, "headers": headers, "timetable": timetable}


def preview(sch, when, absences):
    return client.post(f"{sch['base']}/absences/preview", json={"date": when.isoformat(), "absences": absences}, headers=sch["headers"]).json()


def save(sch, when, absences, **extra):
    return client.post(f"{sch['base']}/absences", json={"date": when.isoformat(), "absences": absences, **extra}, headers=sch["headers"])


def test_automatic_cover_stays_inside_the_schools_limits() -> None:
    sch = school()
    plan = preview(sch, MONDAY, [{"teacher": "Asha"}, {"teacher": "Chitra"}])
    assert plan["items"]
    own = {}
    for entry in sch["timetable"]:
        if entry["day"] == "Monday":
            own.setdefault(entry["teacher"], set()).add(entry["period"])
    for item in plan["items"]:
        if item["substitute"]:
            own.setdefault(item["substitute"], set()).add(item["period"])
            assert item["overLimit"] is False
    for teacher, periods in own.items():
        assert len(periods) <= 4, teacher
        assert longest_run(periods) <= 3, teacher
    assert plan["summary"]["taught"] + plan["summary"]["supervised"] + plan["summary"]["needsAttention"] == len(plan["items"])


def test_cover_type_says_whether_the_subject_is_actually_taught() -> None:
    sch = school()
    plan = preview(sch, MONDAY, [{"teacher": "Asha"}])
    for item in plan["items"]:
        chosen = next((c for c in item["candidates"] if c["teacher"] == item["substitute"]), None)
        if chosen:
            assert item["coverType"] == ("taught" if chosen["kind"] == "subject" else "supervised")
            assert ("teaches this subject" in item["reason"]) == (item["coverType"] == "taught")


def test_earlier_covers_this_week_lower_a_teachers_rank() -> None:
    sch = school()
    first = save(sch, MONDAY, [{"teacher": "Asha"}]).json()
    busy_helpers = {item["substitute"] for item in first["items"] if item["substitute"]}
    assert busy_helpers
    tuesday = preview(sch, MONDAY + timedelta(days=1), [{"teacher": "Asha"}])
    seen = [c for item in tuesday["items"] for c in item["candidates"] if c["teacher"] in busy_helpers]
    assert seen and all(c["coversThisWeek"] >= 1 for c in seen)
    assert any("this week" in c["reason"] for c in seen)


def test_part_day_absence_only_affects_those_periods() -> None:
    sch = school()
    whole = preview(sch, MONDAY, [{"teacher": "Asha"}])
    part = preview(sch, MONDAY, [{"teacher": "Asha", "fromPeriod": 4}])
    assert all(item["period"] >= 4 for item in part["items"])
    assert len(part["items"]) == sum(1 for item in whole["items"] if item["period"] >= 4)
    assert part["absences"][0]["fromPeriod"] == 4


def test_library_and_combined_sections_count_as_arranged() -> None:
    sch = school()
    plan = preview(sch, MONDAY, [{"teacher": "Asha"}])
    item = plan["items"][0]
    arranged = save(sch, MONDAY, [{"teacher": "Asha"}], substitutions=[{**item, "substitute": "", "arrangement": {"type": "library"}}])
    assert arranged.status_code == 200
    first = arranged.json()["items"][0]
    assert first["coverType"] == "arranged" and first["status"] == "covered"
    assert arranged.json()["summary"]["arranged"] == 1

    bad = save(sch, MONDAY, [{"teacher": "Asha"}], substitutions=[{**item, "substitute": "", "arrangement": {"type": "combine", "with": "Class 9 Z"}}])
    assert bad.status_code == 409

    if item["combineOptions"]:
        other = item["combineOptions"][0]["section"]
        good = save(sch, MONDAY, [{"teacher": "Asha"}], substitutions=[{**item, "substitute": "", "arrangement": {"type": "combine", "with": other}}])
        assert good.status_code == 200
        assert good.json()["items"][0]["reason"] == f"Combined with {other}"


def test_leave_of_several_days_saves_each_school_day_and_feeds_the_log() -> None:
    sch = school()
    friday = MONDAY + timedelta(days=4)
    saved = save(sch, MONDAY, [{"teacher": "Asha", "reason": "Leave"}], until=(MONDAY + timedelta(days=6)).isoformat()).json()
    later_days = [row["day"] for row in saved["alsoSaved"]]
    assert "Saturday" not in later_days and "Sunday" not in later_days
    assert later_days == ["Tuesday", "Wednesday", "Thursday", "Friday"]
    loaded = client.get(f"{sch['base']}/absences", params={"date": friday.isoformat()}, headers=sch["headers"]).json()
    assert loaded["saved"] is True and loaded["absences"][0]["teacher"] == "Asha"

    log = client.get(f"{sch['base']}/cover-log", params={"days": 60}, headers=sch["headers"]).json()
    asha_lessons = sum(1 for entry in sch["timetable"] if entry["teacher"] == "Asha")
    assert log["totals"]["affected"] == asha_lessons
    assert log["totals"]["kept"] + log["totals"]["uncovered"] == asha_lessons
    assert sum(row["covers"] for row in log["teachers"]) == log["totals"]["taught"] + log["totals"]["supervised"]
    assert log["absent"][0] == {"teacher": "Asha", "days": 5}
    # Cover is shared: nobody did all of it.
    assert len(log["teachers"]) > 1


def test_weekend_date_is_explained() -> None:
    sch = school()
    plan = preview(sch, MONDAY + timedelta(days=6), [{"teacher": "Asha"}])
    assert plan["items"] == []
    assert "Sunday is not a school day" in plan["note"]

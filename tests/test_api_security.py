import uuid

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def account() -> dict:
    """Sign up a coordinator with their own school and return what a browser would hold."""
    email = f"{uuid.uuid4().hex[:10]}@example.test"
    signup = client.post(
        "/api/v1/auth/signup",
        json={"email": email, "password": "secret12", "full_name": "Test Coordinator"},
    ).json()
    headers = {"Authorization": f"Bearer {signup['access_token']}"}
    organization = client.post(
        "/api/v1/organizations", json={"name": "Test School"}, headers=headers
    ).json()
    return {"headers": headers, "school_id": organization["school_id"]}


SETUP = {
    "days": 5,
    "periods": 4,
    "classPeriods": {"Class 6": 4},
    "classes": ["Class 6"],
    "sections": {"Class 6": ["A", "B"]},
    "teachers": [{"name": "Asha"}, {"name": "Bina"}, {"name": "Chitra"}],
    "assignments": [
        {"teacher": "Asha", "subject": "Maths", "className": "Class 6 A", "periods": 10},
        {"teacher": "Bina", "subject": "Hindi", "className": "Class 6 A", "periods": 10},
        {"teacher": "Bina", "subject": "Hindi", "className": "Class 6 B", "periods": 5},
        {"teacher": "Chitra", "subject": "Art", "className": "Class 6 B", "periods": 5},
    ],
}


def school_with_timetable() -> dict:
    owner = account()
    base = f"/api/v1/schools/{owner['school_id']}"
    assert client.put(f"{base}/setup", json={"setup": SETUP}, headers=owner["headers"]).status_code == 200
    generated = client.post(f"{base}/generate", headers=owner["headers"]).json()
    assert generated["entries"], generated
    assert client.post(f"{base}/timetable/save-draft", headers=owner["headers"]).status_code == 200
    return {**owner, "base": base}


def test_school_routes_need_a_login() -> None:
    owner = account()
    base = f"/api/v1/schools/{owner['school_id']}"

    assert client.get(base).status_code == 401
    assert client.put(f"{base}/setup", json={"setup": {}}).status_code == 401
    assert client.post(f"{base}/generate").status_code == 401
    assert client.get(f"{base}/timetable").status_code == 401
    assert client.get(f"{base}/absences", params={"date": "2026-11-30"}).status_code == 401
    assert client.get(base, headers={"Authorization": "Bearer not-a-real-token"}).status_code == 401


def test_one_school_cannot_read_or_change_another() -> None:
    owner = account()
    stranger = account()
    base = f"/api/v1/schools/{owner['school_id']}"
    client.put(f"{base}/setup", json={"setup": SETUP}, headers=owner["headers"])

    assert client.get(base, headers=stranger["headers"]).status_code == 404
    assert client.put(f"{base}/setup", json={"setup": {}}, headers=stranger["headers"]).status_code == 404
    assert client.post(f"{base}/generate", headers=stranger["headers"]).status_code == 404

    kept = client.get(base, headers=owner["headers"]).json()
    assert kept["setup"]["assignments"] == SETUP["assignments"]


def test_anonymous_school_creation_is_gone() -> None:
    assert client.post("/api/v1/schools", json={"name": "Nobody's School"}).status_code in {404, 405}


def test_fixed_demo_student_login_no_longer_opens_any_school() -> None:
    owner = account()
    base = f"/api/v1/schools/{owner['school_id']}"
    student = {"id": "s1", "name": "Dev", "email": "dev@school.test", "className": "Class 6 A", "accessCode": "9031"}
    online = {**SETUP, "deliveryMode": "online", "students": [student]}
    client.put(f"{base}/setup", json={"setup": online}, headers=owner["headers"])
    client.post(f"{base}/generate", headers=owner["headers"])
    client.post(f"{base}/timetable/save-draft", headers=owner["headers"])

    # This school never registered the old sample student, so the fixed code must fail.
    backdoor = client.post(
        "/api/v1/auth/student-login",
        json={"email": "riya@schedulo.school", "access_code": "2468"},
    )
    real = client.post(
        "/api/v1/auth/student-login",
        json={"email": "dev@school.test", "access_code": "9031"},
    )

    assert backdoor.status_code == 401
    assert real.status_code == 200
    assert real.json()["student"]["className"] == "Class 6 A"


def test_preflight_returns_the_blocking_issue() -> None:
    owner = account()
    base = f"/api/v1/schools/{owner['school_id']}"
    overloaded = {**SETUP, "assignments": [{"teacher": "Asha", "subject": "Maths", "className": "Class 6 A", "periods": 30}]}
    client.put(f"{base}/setup", json={"setup": overloaded}, headers=owner["headers"])

    report = client.post(f"{base}/preflight", headers=owner["headers"]).json()

    assert report["ok"] is False
    assert report["issues"][0]["code"] == "class_overload"

    failed = client.post(f"{base}/generate", headers=owner["headers"]).json()
    assert failed["status"] == "INFEASIBLE"
    assert failed["issues"][0]["code"] == "class_overload"


def test_browser_save_cannot_overwrite_server_owned_fields() -> None:
    school = school_with_timetable()

    # A stale tab saves the setup again with no draft and a made-up publication.
    stale = {**SETUP, "draftTimetable": None, "onlinePublication": {"status": "published"}}
    client.put(f"{school['base']}/setup", json={"setup": stale}, headers=school["headers"])

    saved = client.get(school["base"], headers=school["headers"]).json()
    assert saved["draft_timetable"]["entries"], "the draft must survive a stale browser save"
    assert saved["draft_timetable"]["savedAsCurrent"] is True
    assert saved["online_publication"] is None
    assert saved["setup"]["savedTimetableMeta"]["entries"] == 30


def test_a_busy_teacher_cannot_be_saved_as_substitute() -> None:
    school = school_with_timetable()
    absence = {"date": "2026-11-30", "absences": [{"teacher": "Asha", "reason": "Leave"}]}
    plan = client.post(f"{school['base']}/absences/preview", json=absence, headers=school["headers"]).json()
    assert plan["items"], "Asha teaches on Monday, so there is something to cover"
    item = plan["items"][0]

    # Bina teaches 6 A or 6 B in every period, so she is never free. Chitra may be.
    clash = client.post(
        f"{school['base']}/absences",
        json={**absence, "substitutions": [{**item, "substitute": "Bina"}]},
        headers=school["headers"],
    )
    timetable = client.get(f"{school['base']}/timetable", headers=school["headers"]).json()["entries"]
    bina_busy = any(
        entry["teacher"] == "Bina" and entry["day"] == "Monday" and entry["period"] == item["period"]
        for entry in timetable
    )
    if bina_busy:
        assert clash.status_code == 409
        assert "already teaching" in clash.json()["detail"][0]
    else:
        assert clash.status_code == 200

    absent_cover = client.post(
        f"{school['base']}/absences",
        json={**absence, "substitutions": [{**item, "substitute": "Asha"}]},
        headers=school["headers"],
    )
    assert absent_cover.status_code == 409
    assert "marked absent" in absent_cover.json()["detail"][0]

    automatic = client.post(f"{school['base']}/absences", json=absence, headers=school["headers"])
    assert automatic.status_code == 200
    assert automatic.json()["saved"] is True


def test_google_return_uses_first_site_when_several_are_allowed(monkeypatch):
    from app.api.routes import frontend_home

    monkeypatch.setenv("FRONTEND_ORIGIN", "https://www.schedulo.in, https://schedulo.in")
    assert frontend_home() == "https://www.schedulo.in"
    monkeypatch.setenv("FRONTEND_ORIGIN", "https://schedulo.in/")
    assert frontend_home() == "https://schedulo.in"


def test_brief_save_and_single_draft_copy() -> None:
    owner = account()
    base = f"/api/v1/schools/{owner['school_id']}"
    reply = client.put(f"{base}/setup?brief=1", json={"setup": SETUP}, headers=owner["headers"])
    assert reply.status_code == 200 and reply.json() == {"id": owner["school_id"], "saved": True}
    assert client.get(base, headers=owner["headers"]).json()["setup"]["classes"] == SETUP["classes"]
    assert client.post(f"{base}/generate", headers=owner["headers"]).status_code == 200
    school = client.get(base, headers=owner["headers"]).json()
    assert school["draft_timetable"]["entries"], "the draft still comes back once"
    assert "draftTimetable" not in school["setup"], "and is not repeated inside setup"
    # a normal save still returns the full setup, as before
    assert "setup" in client.put(f"{base}/setup", json={"setup": SETUP}, headers=owner["headers"]).json()

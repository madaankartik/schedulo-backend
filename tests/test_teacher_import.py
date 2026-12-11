import uuid

from fastapi.testclient import TestClient

from app.main import app
from app.teacher_import import (
    apply_teacher_import_plan,
    build_teacher_import_plan,
)

client = TestClient(app)


def _create_owned_school(setup: dict) -> tuple[int, dict[str, str]]:
    email = f"{uuid.uuid4().hex[:10]}@example.test"
    signup = client.post(
        "/api/v1/auth/signup",
        json={"email": email, "password": "secret12", "full_name": "CSV Coordinator"},
    ).json()
    headers = {"Authorization": f"Bearer {signup['access_token']}"}
    org = client.post(
        "/api/v1/organizations",
        json={"name": "Test Academy", "academic_year": "2026-27"},
        headers=headers,
    ).json()
    school_id = org["school_id"]
    assert client.put(
        f"/api/v1/schools/{school_id}/setup",
        json={"setup": setup},
        headers=headers,
    ).status_code == 200
    return school_id, headers


def test_plan_handles_bom_quoted_commas_aliases_and_grouping() -> None:
    csv_text = (
        "\ufeffTeacher Name,Email Address,Course,Grade,Sec,Weekly Periods\r\n"
        '"Sharma, Aarav",AARAV@school.edu,english,Class 10,A,5\r\n'
        '"Sharma, Aarav",,English,Class 9,A,4\r\n'
        "Priya Rao,priya@school.edu,Mathematics,Class 10A,,5\r\n"
        "Kabir Singh,kabir@school.edu,,,,\r\n"
    )
    setup = {
        "days": 5,
        "periods": 6,
        "classes": ["Class 9", "Class 10"],
        "sections": {"Class 9": ["A"], "Class 10": ["A"]},
        "subjects": ["English", "Mathematics"],
        "teachers": [],
        "assignments": [],
    }

    plan = build_teacher_import_plan(csv_text, setup)

    assert plan["errors"] == []
    assert plan["missing_subjects"] == []
    assert plan["missing_classes"] == {}
    assert [t["name"] for t in plan["teachers"]] == [
        "Sharma, Aarav",
        "Priya Rao",
        "Kabir Singh",
    ]
    assert plan["teachers"][0]["email"] == "aarav@school.edu"
    assert plan["teachers"][0]["assignments"] == 2
    assert plan["teachers"][2]["assignments"] == 0
    assert len(plan["assignments"]) == 3
    assert plan["assignments"][2] == {
        "teacher": "Priya Rao",
        "subject": "Mathematics",
        "className": "Class 10 A",
        "periods": 5,
    }


def test_plan_reports_validation_errors_and_conflicts() -> None:
    csv_text = (
        "name,email,subject,class,section,periods\n"
        ",no-name@school.edu,English,Class 9,A,3\n"
        "Bad Email,not-an-email,English,Class 9,A,3\n"
        "Aarav,aarav1@school.edu,English,Class 9,A,3\n"
        "Aarav,aarav2@school.edu,English,Class 10,A,3\n"
        "Aarav Duplicate Email,aarav1@school.edu,English,Class 10,A,3\n"
        "Meera,meera@school.edu,,Class 9,A,3\n"
        "Rohan,rohan@school.edu,Science,Class 9,A,99\n"
    )
    plan = build_teacher_import_plan(csv_text, {"days": 5})

    messages = [item["message"] for item in plan["errors"]]
    assert len(messages) == 6
    assert any("Teacher name is required" in msg for msg in messages)
    assert any("Invalid email" in msg for msg in messages)
    assert any("conflicting emails" in msg for msg in messages)
    assert any("two different names" in msg for msg in messages)
    assert any("Missing subject" in msg for msg in messages)
    assert any("between 1 and 10" in msg for msg in messages)


def test_apply_merge_and_replace_and_auto_add_missing() -> None:
    base_setup = {
        "days": 5,
        "periods": 6,
        "classes": ["Class 9"],
        "sections": {"Class 9": ["A"]},
        "classPeriods": {"Class 9": 6},
        "subjects": ["English"],
        "teachers": [
            {"name": "Existing Teacher", "email": "existing@school.edu", "initials": "ET", "assignments": 1},
            {"name": "Aarav Sharma", "email": "aarav@school.edu", "initials": "AS", "assignments": 1},
        ],
        "assignments": [
            {"teacher": "Existing Teacher", "subject": "English", "className": "Class 9 A", "periods": 2},
            {"teacher": "Aarav Sharma", "subject": "English", "className": "Class 9 A", "periods": 3},
        ],
    }
    csv_text = (
        "name,email,subject,class,section,periods\n"
        "Aarav Sharma,aarav@school.edu,English,Class 9,A,5\n"
        "Priya Rao,priya@school.edu,Physics,Class 10,B,4\n"
    )
    plan = build_teacher_import_plan(csv_text, base_setup)
    assert plan["missing_subjects"] == ["Physics"]
    assert plan["missing_classes"] == {"Class 10": ["B"]}

    merged = apply_teacher_import_plan(base_setup, plan, mode="merge", auto_add_missing=True)
    assert len(merged["teachers"]) == 3
    assert "Physics" in merged["subjects"]
    assert "Class 10" in merged["classes"]
    assert merged["sections"]["Class 10"] == ["B"]
    assert merged["classPeriods"]["Class 10"] == 6
    aarav_assignment = next(
        item for item in merged["assignments"] if item["teacher"] == "Aarav Sharma"
    )
    assert aarav_assignment["periods"] == 5

    replaced = apply_teacher_import_plan(base_setup, plan, mode="replace", auto_add_missing=False)
    assert [t["name"] for t in replaced["teachers"]] == ["Aarav Sharma", "Priya Rao"]
    assert len(replaced["assignments"]) == 2
    assert replaced["subjects"] == ["English"]


def test_teacher_import_endpoints_and_solver_integration() -> None:
    school_id, headers = _create_owned_school(
        {
            "days": 5,
            "periods": 6,
            "classes": ["Class 9", "Class 10"],
            "sections": {"Class 9": ["A"], "Class 10": ["A"]},
            "classPeriods": {"Class 9": 6, "Class 10": 6},
            "subjects": ["English", "Mathematics"],
            "teachers": [],
            "assignments": [],
        }
    )

    assert client.get(f"/api/v1/schools/{school_id}/teachers/import-template").status_code == 401

    template_res = client.get(
        f"/api/v1/schools/{school_id}/teachers/import-template",
        headers=headers,
    )
    assert template_res.status_code == 200
    assert "text/csv" in template_res.headers["content-type"]
    assert "name,email,subject,class,section,periods" in template_res.text

    # Round-tripping the generated template should produce zero errors or duplicate warnings.
    template_preview = client.post(
        f"/api/v1/schools/{school_id}/teachers/import-csv/preview",
        json={"csv_text": template_res.text},
        headers=headers,
    )
    assert template_preview.status_code == 200
    assert template_preview.json()["errors"] == []
    assert template_preview.json()["warnings"] == []

    bad_csv = "name,email,subject,class,section,periods\nAarav,bad-email,English,Class 9,A,5\n"
    preview_res = client.post(
        f"/api/v1/schools/{school_id}/teachers/import-csv/preview",
        json={"csv_text": bad_csv},
        headers=headers,
    )
    assert preview_res.status_code == 200
    assert preview_res.json()["stats"]["error_count"] == 1

    blocked_commit = client.post(
        f"/api/v1/schools/{school_id}/teachers/import-csv",
        json={"csv_text": bad_csv},
        headers=headers,
    )
    assert blocked_commit.status_code == 422

    valid_csv = (
        "name,email,subject,class,section,periods\n"
        "Aarav Sharma,aarav@school.edu,English,Class 9,A,4\n"
        "Priya Rao,priya@school.edu,Mathematics,Class 9,A,4\n"
        "Kabir Singh,kabir@school.edu,Science,Class 10,A,4\n"
    )
    commit_res = client.post(
        f"/api/v1/schools/{school_id}/teachers/import-csv",
        json={"csv_text": valid_csv, "mode": "merge", "auto_add_missing": True},
        headers=headers,
    )
    assert commit_res.status_code == 200
    body = commit_res.json()
    assert body["status"] == "imported"
    assert body["stats"]["teacher_count"] == 3
    assert body["stats"]["assignment_count"] == 3
    assert "Science" in body["setup"]["subjects"]

    gen_res = client.post(f"/api/v1/schools/{school_id}/generate", headers=headers)
    assert gen_res.status_code == 200
    gen_data = gen_res.json()
    assert gen_data["status"] in {"OPTIMAL", "FEASIBLE"}
    assert len(gen_data["entries"]) == 12

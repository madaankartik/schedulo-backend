import uuid

from fastapi.testclient import TestClient

from app.main import app
from app.subject_import import (
    apply_subject_import_plan,
    build_subject_import_plan,
)

client = TestClient(app)


def _create_owned_school(setup: dict) -> tuple[int, dict[str, str]]:
    email = f"{uuid.uuid4().hex[:10]}@example.test"
    signup = client.post(
        "/api/v1/auth/signup",
        json={"email": email, "password": "secret12", "full_name": "Subject Coordinator"},
    ).json()
    headers = {"Authorization": f"Bearer {signup['access_token']}"}
    org = client.post(
        "/api/v1/organizations",
        json={"name": "Subject Test School", "academic_year": "2026-27"},
        headers=headers,
    ).json()
    school_id = org["school_id"]
    assert client.put(
        f"/api/v1/schools/{school_id}/setup",
        json={"setup": setup},
        headers=headers,
    ).status_code == 200
    return school_id, headers


def test_subject_plan_parses_aliases_all_classes_and_library_only() -> None:
    csv_text = (
        "\ufeffCourse,Grade,Weekly Periods\r\n"
        "english,Class 9,6\r\n"
        "Mathematics,All classes,7\r\n"
        "Robotics,,\r\n"
    )
    setup = {
        "days": 5,
        "periods": 7,
        "classes": ["Class 9", "Class 10"],
        "classPeriods": {"Class 9": 7, "Class 10": 7},
        "subjects": ["English"],
        "frequencies": {},
    }

    plan = build_subject_import_plan(csv_text, setup)

    assert plan["errors"] == []
    assert plan["missing_classes"] == []
    assert plan["subjects"] == ["English", "Mathematics", "Robotics"]
    assert plan["frequencies"] == {
        "Class 9": {"English": 6, "Mathematics": 7},
        "Class 10": {"Mathematics": 7},
    }
    assert plan["stats"]["new_subjects"] == 2
    assert plan["stats"]["allocation_count"] == 3


def test_subject_plan_reports_validation_errors_and_capacity_warnings() -> None:
    csv_text = (
        "subject,class,periods\n"
        ",Class 9,5\n"
        "English,,5\n"
        "Science,Class 9,\n"
        "Hindi,Class 9,abc\n"
        "Computer,Class 9,45\n"
        "English,Class 9 A,20\n"
        "Mathematics,Class 9,20\n"
    )
    setup = {
        "days": 5,
        "periods": 6,
        "classes": ["Class 9"],
        "classPeriods": {"Class 9": 6},
        "subjects": ["English", "Mathematics"],
        "frequencies": {},
    }

    plan = build_subject_import_plan(csv_text, setup)

    error_msgs = [item["message"] for item in plan["errors"]]
    warning_msgs = [item["message"] for item in plan["warnings"]]
    assert len(error_msgs) == 5
    assert any("Subject name is required" in msg for msg in error_msgs)
    assert any("Class is required" in msg for msg in error_msgs)
    assert any("Periods per week is required" in msg for msg in error_msgs)
    assert any("whole number" in msg for msg in error_msgs)
    assert any("exceeds Class 9 weekly capacity (30)" in msg for msg in error_msgs)
    assert any('Mapped "Class 9 A" to grade "Class 9"' in msg for msg in warning_msgs)
    assert any("exceeds its weekly capacity (30)" in msg for msg in warning_msgs)


def test_apply_subject_import_merge_replace_and_auto_add_missing() -> None:
    base_setup = {
        "days": 5,
        "periods": 6,
        "classes": ["Class 9"],
        "sections": {"Class 9": ["A"]},
        "classPeriods": {"Class 9": 6},
        "subjects": ["English"],
        "frequencies": {"Class 9": {"English": 4}},
    }
    csv_text = (
        "subject,class,periods\n"
        "English,Class 9,6\n"
        "Physics,Class 10,5\n"
    )
    plan = build_subject_import_plan(csv_text, base_setup)
    assert plan["missing_classes"] == ["Class 10"]

    merged = apply_subject_import_plan(base_setup, plan, mode="merge", auto_add_missing=True)
    assert merged["subjects"] == ["English", "Physics"]
    assert "Class 10" in merged["classes"]
    assert merged["sections"]["Class 10"] == ["A"]
    assert merged["classPeriods"]["Class 10"] == 6
    assert merged["frequencies"]["Class 9"]["English"] == 6
    assert merged["frequencies"]["Class 10"]["Physics"] == 5

    replaced = apply_subject_import_plan(base_setup, plan, mode="replace", auto_add_missing=False)
    assert replaced["subjects"] == ["English", "Physics"]
    assert replaced["classes"] == ["Class 9"]
    assert replaced["frequencies"] == {"Class 9": {"English": 6}}


def test_subject_import_endpoints_roundtrip() -> None:
    school_id, headers = _create_owned_school(
        {
            "days": 6,
            "periods": 8,
            "classes": ["Class 9"],
            "sections": {"Class 9": ["A", "B", "C"]},
            "classPeriods": {"Class 9": 8},
            "subjects": ["English"],
            "frequencies": {},
        }
    )

    assert client.get(f"/api/v1/schools/{school_id}/subjects/import-template").status_code == 401

    template_res = client.get(
        f"/api/v1/schools/{school_id}/subjects/import-template",
        headers=headers,
    )
    assert template_res.status_code == 200
    assert "text/csv" in template_res.headers["content-type"]
    assert "subject,class,periods" in template_res.text

    template_preview = client.post(
        f"/api/v1/schools/{school_id}/subjects/import-csv/preview",
        json={"csv_text": template_res.text},
        headers=headers,
    )
    assert template_preview.status_code == 200
    assert template_preview.json()["errors"] == []

    bad_csv = "subject,class,periods\nPhysics,Class 9,-2\n"
    bad_commit = client.post(
        f"/api/v1/schools/{school_id}/subjects/import-csv",
        json={"csv_text": bad_csv},
        headers=headers,
    )
    assert bad_commit.status_code == 422

    valid_csv = (
        "subject,class,periods\n"
        "English,Class 9,8\n"
        "Mathematics,Class 9,10\n"
        "Robotics,Class 10,4\n"
    )
    commit_res = client.post(
        f"/api/v1/schools/{school_id}/subjects/import-csv",
        json={"csv_text": valid_csv, "mode": "merge", "auto_add_missing": True},
        headers=headers,
    )
    assert commit_res.status_code == 200
    body = commit_res.json()
    assert body["status"] == "imported"
    assert body["setup"]["subjects"] == ["English", "Mathematics", "Robotics"]
    assert body["setup"]["frequencies"]["Class 9"]["Mathematics"] == 10
    assert body["setup"]["frequencies"]["Class 10"]["Robotics"] == 4
    assert "Class 10" in body["setup"]["classes"]

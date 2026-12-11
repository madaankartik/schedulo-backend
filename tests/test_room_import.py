import uuid

from fastapi.testclient import TestClient

from app.main import app
from app.room_import.importer import build_home_room_import_plan, build_room_import_plan
from app.services.csv_utils import parse_csv_text
from app.teacher_import.importer import apply_teacher_import_plan, build_teacher_import_plan

client = TestClient(app)
SETUP = {
    "days": 5,
    "periods": 6,
    "classes": ["Class 6"],
    "sections": {"Class 6": ["A", "B"]},
    "rooms": [
        {"name": "Room 1", "type": "classroom", "capacity": 40},
        {"name": "Room 2", "type": "classroom", "capacity": 30},
        {"name": "Science Lab", "type": "science_lab", "capacity": 35},
    ],
}


def test_semicolon_and_tab_files_are_read() -> None:
    headers, rows = parse_csv_text('﻿"name";"type";"seats"\r\n"Room 1";"classroom";"40"\r\n')
    assert headers == ["name", "type", "seats"] and rows == [["Room 1", "classroom", "40"]]
    headers, rows = parse_csv_text("name\ttype\nLab\tscience lab\n")
    assert rows == [["Lab", "science lab"]]
    headers, rows = parse_csv_text('name,type\n"Hall, Main",activity\n')
    assert rows == [["Hall, Main", "activity"]]


def test_rooms_file_is_validated_row_by_row() -> None:
    plan = build_room_import_plan(
        "Room Name,Room Type,Capacity\nRoom 9,Classroom,42\nChem Lab,Laboratory,30\nField,Playground,\n,classroom,40\nPool,swimming,20\nRoom 10,classroom,many\n",
        SETUP,
    )
    assert [(room["name"], room["type"], room["capacity"]) for room in plan["rooms"]] == [
        ("Room 9", "classroom", 42),
        ("Chem Lab", "science_lab", 30),
        ("Field", "ground", 0),
    ]
    assert [error["row"] for error in plan["errors"]] == [5, 6, 7]
    assert plan["stats"]["special_rooms"] == 2 and plan["stats"]["new_rooms"] == 3


def test_home_rooms_file_catches_unknown_and_shared_rooms() -> None:
    plan = build_home_room_import_plan(
        "class,section,home_room,students\nClass 6,A,Room 1,38\nClass 6,B,Room 1,36\nClass 6,B,Room 99,36\nClass 9,A,Room 2,30\nClass 6,B,Room 2,45\n",
        SETUP,
    )
    messages = [error["message"] for error in plan["errors"]]
    assert any("already the home room of Class 6 A" in text for text in messages)
    assert any('Room "Room 99" is not in the room list' in text for text in messages)
    assert any('"Class 9 A" is not a section' in text for text in messages)
    assert {row["section"]: (row["homeRoom"], row["students"]) for row in plan["sections"]} == {
        "Class 6 A": ("Room 1", 38),
        "Class 6 B": ("Room 2", 45),
    }
    assert any("45 students but Room 2 seats 30" in warning["message"] for warning in plan["warnings"])


def test_rooms_and_home_rooms_import_through_the_api() -> None:
    email = f"{uuid.uuid4().hex[:10]}@example.test"
    token = client.post("/api/v1/auth/signup", json={"email": email, "password": "secret12", "full_name": "Coordinator"}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    school_id = client.post("/api/v1/organizations", json={"name": "Room School"}, headers=headers).json()["school_id"]
    base = f"/api/v1/schools/{school_id}"
    client.put(f"{base}/setup", json={"setup": {**SETUP, "rooms": [], "limits": {"teacherMaxPerDay": 5}}}, headers=headers)

    assert client.post(f"{base}/rooms/import-csv", json={"csv_text": "name,type,seats\nRoom 1,classroom,40\n"}).status_code == 401
    template = client.get(f"{base}/rooms/import-template", headers=headers)
    assert template.status_code == 200 and template.text.startswith("name,type,seats")

    rooms = client.post(f"{base}/rooms/import-csv", json={"csv_text": template.text}, headers=headers).json()
    assert rooms["stats"]["room_count"] == 5
    assert rooms["setup"]["limits"] == {"teacherMaxPerDay": 5}

    bad = client.post(f"{base}/home-rooms/import-csv", json={"csv_text": "class,section,home_room,students\nClass 6,A,Nowhere,40\n"}, headers=headers)
    assert bad.status_code == 422 and "Nowhere" in bad.json()["detail"]

    sample = client.get(f"{base}/home-rooms/import-template", headers=headers).text
    saved = client.post(f"{base}/home-rooms/import-csv", json={"csv_text": sample}, headers=headers).json()
    assert saved["setup"]["sectionInfo"] == {
        "Class 6 A": {"homeRoom": "Room 1", "students": 40},
        "Class 6 B": {"homeRoom": "Room 2", "students": 40},
    }
    assert client.get(f"{base}/timetable-rooms/import-template", headers=headers).status_code == 404


def test_teacher_whose_every_row_failed_is_not_imported() -> None:
    plan = build_teacher_import_plan(
        "name,email,subject,class,section,periods\nMeena,m@s.edu,Maths,Class 6,A,abc\nRavi,r@s.edu,Maths,Class 6,A,5\nRavi,r@s.edu,Maths,Class 6,B,xyz\n",
        SETUP,
    )
    assert [teacher["name"] for teacher in plan["teachers"]] == ["Ravi"]
    assert len(plan["errors"]) == 2


def test_changed_email_is_warned_and_imported_subjects_get_a_weekly_plan() -> None:
    setup = {**SETUP, "teachers": [{"name": "Ravi", "email": "old@s.edu"}], "subjects": [], "frequencies": {}}
    plan = build_teacher_import_plan("name,email,subject,class,section,periods\nRavi,new@s.edu,Maths,Class 6,A,6\n", setup)
    assert any("email will change from old@s.edu to new@s.edu" in warning["message"] for warning in plan["warnings"])
    after = apply_teacher_import_plan(setup, plan)
    assert after["frequencies"] == {"Class 6": {"Maths": 6}}

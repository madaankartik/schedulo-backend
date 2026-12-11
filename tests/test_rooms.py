from app.solver.diagnostics import diagnose_setup
from app.solver.scheduler import generate_timetable, validate_timetable_entries


def school(**overrides) -> dict:
    sections = ["Class 8 A", "Class 8 B", "Class 8 C"]
    setup = {
        "days": 5,
        "periods": 6,
        "classPeriods": {"Class 8": 6},
        "classes": ["Class 8"],
        "sections": {"Class 8": ["A", "B", "C"]},
        "timing": {"messAfter": 3, "lunchAfter": 4},
        "timeRules": [],
        "rooms": [
            {"name": "Room 1", "type": "classroom", "capacity": 45},
            {"name": "Room 2", "type": "classroom", "capacity": 45},
            {"name": "Room 3", "type": "classroom", "capacity": 45},
            {"name": "Science Lab", "type": "science_lab", "capacity": 40},
        ],
        "sectionInfo": {
            section: {"homeRoom": f"Room {index + 1}", "students": 38}
            for index, section in enumerate(sections)
        },
        "subjectRooms": {"Science": {"type": "science_lab", "periods": 2}},
        "assignments": [
            item
            for index, section in enumerate(sections)
            for item in (
                {"teacher": f"Sci{index}", "subject": "Science", "className": section, "periods": 6},
                {"teacher": f"Mat{index}", "subject": "Maths", "className": section, "periods": 6},
                {"teacher": f"Eng{index}", "subject": "English", "className": section, "periods": 6},
            )
        ],
    }
    setup.update(overrides)
    return setup


def test_lab_periods_get_the_lab_and_everything_else_the_home_room(monkeypatch) -> None:
    monkeypatch.setenv("SCHEDULO_POLISH_SECONDS", "3")
    setup = school()

    result = generate_timetable(setup)

    assert result["status"] in {"OPTIMAL", "FEASIBLE"}
    entries = result["entries"]
    assert validate_timetable_entries(entries, setup)["ok"]
    for section, home in (("Class 8 A", "Room 1"), ("Class 8 B", "Room 2"), ("Class 8 C", "Room 3")):
        own = [entry for entry in entries if entry["className"] == section]
        in_lab = [entry for entry in own if entry["room"] == "Science Lab"]
        assert len(in_lab) == 2
        assert all(entry["subject"] == "Science" and entry["specialRoom"] for entry in in_lab)
        assert all(entry["room"] == home for entry in own if entry not in in_lab)
    lab_slots = [(entry["day"], entry["period"]) for entry in entries if entry["room"] == "Science Lab"]
    assert len(lab_slots) == len(set(lab_slots)) == 6


def test_a_school_without_rooms_still_generates() -> None:
    setup = school(rooms=[], sectionInfo={}, subjectRooms={})

    result = generate_timetable(setup, optimize=False)

    assert len(result["entries"]) == 54
    assert {entry["room"] for entry in result["entries"]} == {"—"}


def test_missing_room_type_is_explained() -> None:
    setup = school(subjectRooms={"Science": {"type": "computer_lab", "periods": 2}})

    result = generate_timetable(setup)

    assert result["status"] == "INFEASIBLE"
    assert result["issues"][0]["code"] == "room_type_missing"
    assert result["issues"][0]["step"] == "rooms"
    assert "computer lab" in result["issues"][0]["detail"]


def test_section_too_big_for_the_lab_is_explained() -> None:
    setup = school()
    setup["sectionInfo"]["Class 8 B"]["students"] = 52

    issues = diagnose_setup(setup)

    assert [issue["code"] for issue in issues] == ["room_too_small"]
    assert "52" in issues[0]["detail"] and "40" in issues[0]["detail"]


def test_lab_needed_more_than_it_exists_is_explained() -> None:
    setup = school(subjectRooms={"Science": {"type": "science_lab", "periods": 6}, "Maths": {"type": "science_lab", "periods": 6}})

    issues = diagnose_setup(setup)

    overload = [issue for issue in issues if issue["code"] == "room_overload"]
    assert overload and "36" in overload[0]["detail"] and "30" in overload[0]["detail"]


def test_shared_home_room_is_explained() -> None:
    setup = school()
    setup["sectionInfo"]["Class 8 C"]["homeRoom"] = "Room 1"

    assert "home_room_shared" in [issue["code"] for issue in diagnose_setup(setup)]


def test_moving_a_lesson_into_an_occupied_room_is_rejected() -> None:
    setup = school()
    entries = [
        {"entryId": "a", "day": "Monday", "dayIndex": 0, "period": 1, "className": "Class 8 A", "subject": "Science", "teacher": "Sci0", "room": "Science Lab"},
        {"entryId": "b", "day": "Monday", "dayIndex": 0, "period": 1, "className": "Class 8 B", "subject": "Science", "teacher": "Sci1", "room": "Science Lab"},
    ]

    check = validate_timetable_entries(entries, setup)

    assert not check["ok"]
    assert any("Science Lab is needed by Class 8 A and Class 8 B" in error for error in check["errors"])

from app.solver.diagnostics import diagnose_setup
from app.solver.scheduler import generate_timetable, timetable_quality, validate_timetable_entries


def school(**overrides) -> dict:
    setup = {
        "days": 5,
        "periods": 7,
        "classPeriods": {"Class 6": 7},
        "classes": ["Class 6"],
        "sections": {"Class 6": ["A", "B", "C"]},
        "timing": {"messAfter": 3, "lunchAfter": 5},
        "timeRules": [],
        "assignments": [],
    }
    setup.update(overrides)
    return setup


def test_rule_window_overflow_is_explained_with_numbers() -> None:
    # One PE teacher, 12 lessons that must all be after lunch (P6-P7): only 10 slots.
    setup = school(
        sections={"Class 6": ["A", "B", "C", "D", "E", "F"]},
        timeRules=[
            {
                "subject": "Physical Education",
                "className": "All classes",
                "relation": "afterLunch",
                "hard": True,
            }
        ],
        assignments=[
            {
                "teacher": "Harpreet",
                "subject": "Physical Education",
                "className": f"Class 6 {section}",
                "periods": 2,
            }
            for section in "ABCDEF"
        ],
    )

    result = generate_timetable(setup)

    assert result["status"] == "INFEASIBLE"
    assert result["entries"] == []
    issue = result["issues"][0]
    assert issue["code"] == "teacher_window"
    assert "12" in issue["detail"] and "10" in issue["detail"]
    assert "after lunch" in issue["detail"]
    assert issue["suggestion"]


def test_teacher_overload_is_reported() -> None:
    setup = school(
        assignments=[
            {"teacher": "Rahul", "subject": "Maths", "className": "Class 6 A", "periods": 18},
            {"teacher": "Rahul", "subject": "Science", "className": "Class 6 B", "periods": 18},
        ]
    )

    issues = diagnose_setup(setup)

    assert [issue["code"] for issue in issues] == ["teacher_overload"]
    assert "36" in issues[0]["detail"] and "35" in issues[0]["detail"]


def test_class_overload_is_reported() -> None:
    setup = school(
        assignments=[
            {"teacher": "A", "subject": "Maths", "className": "Class 6 A", "periods": 20},
            {"teacher": "B", "subject": "Science", "className": "Class 6 A", "periods": 20},
        ]
    )

    assert "class_overload" in [issue["code"] for issue in diagnose_setup(setup)]


def test_hidden_conflict_is_found_by_relaxing_one_thing_at_a_time() -> None:
    # Every teacher and class fits on paper. But Asha's Maths in 6 A must be P1, and
    # 6 B's Hindi must be P2, which pushes Asha's Science in 6 B into P1 as well.
    setup = school(
        periods=2,
        classPeriods={"Class 6": 2},
        sections={"Class 6": ["A", "B"]},
        timing={"messAfter": 1, "lunchAfter": 2},
        timeRules=[
            {"subject": "Maths", "className": "Class 6 A", "relation": "beforeMess", "hard": True},
            {"subject": "Hindi", "className": "Class 6 B", "relation": "afterMess", "hard": True},
        ],
        assignments=[
            {"teacher": "Asha", "subject": "Maths", "className": "Class 6 A", "periods": 5},
            {"teacher": "Asha", "subject": "Science", "className": "Class 6 B", "periods": 5},
            {"teacher": "Bina", "subject": "Hindi", "className": "Class 6 B", "periods": 5},
        ],
    )
    assert diagnose_setup(setup) == []

    result = generate_timetable(setup)

    assert result["status"] == "INFEASIBLE"
    codes = [issue["code"] for issue in result["issues"]]
    assert "rule_blocks" in codes
    assert any("Maths before mess" in issue["detail"] for issue in result["issues"])
    assert all(issue["detail"] and issue["suggestion"] for issue in result["issues"])


def test_unassigned_teachers_do_not_block_each_other() -> None:
    setup = school(
        periods=6,
        classPeriods={"Class 6": 6},
        sections={"Class 6": ["A", "B"]},
        assignments=[
            {"subject": "Maths", "className": "Class 6 A", "periods": 20},
            {"teacher": "Unassigned", "subject": "Maths", "className": "Class 6 B", "periods": 20},
        ],
    )

    result = generate_timetable(setup)

    assert result["status"] in {"OPTIMAL", "FEASIBLE"}
    assert len(result["entries"]) == 40


def test_zero_period_assignments_are_skipped() -> None:
    setup = school(
        assignments=[
            {"teacher": "A", "subject": "Maths", "className": "Class 6 A", "periods": 6},
            {"teacher": "A", "subject": "Art", "className": "Class 6 A", "periods": 0},
        ]
    )

    result = generate_timetable(setup)

    assert len(result["entries"]) == 6
    assert {entry["subject"] for entry in result["entries"]} == {"Maths"}


def test_more_than_six_days_is_reported_instead_of_crashing() -> None:
    setup = school(
        days=7,
        assignments=[{"teacher": "A", "subject": "Maths", "className": "Class 6 A", "periods": 6}],
    )

    result = generate_timetable(setup)

    assert result["status"] == "INFEASIBLE"
    assert result["issues"][0]["code"] == "too_many_days"


def _packed_school() -> dict:
    load = {"English": 6, "Maths": 6, "Science": 6, "Social": 5, "Hindi": 5, "Computer": 3, "Art": 2, "Games": 2}
    teachers = {
        "English": ["E1", "E2"], "Maths": ["M1", "M2"], "Science": ["S1", "S2"], "Social": ["SS1", "SS2"],
        "Hindi": ["H1", "H2"], "Computer": ["C1"], "Art": ["A1"], "Games": ["G1"],
    }
    sections = ["Class 6 A", "Class 6 B", "Class 6 C", "Class 6 D"]
    assignments = [
        {
            "teacher": teachers[subject][(index * len(teachers[subject])) // len(sections)],
            "subject": subject,
            "className": section,
            "periods": periods,
        }
        for index, section in enumerate(sections)
        for subject, periods in load.items()
    ]
    return school(sections={"Class 6": ["A", "B", "C", "D"]}, assignments=assignments)


def test_quality_goals_keep_double_periods_together(monkeypatch) -> None:
    monkeypatch.setenv("SCHEDULO_POLISH_SECONDS", "4")
    setup = _packed_school()

    plain = generate_timetable(setup, optimize=False)
    polished = generate_timetable(setup)

    assert len(polished["entries"]) == len(plain["entries"]) == 140
    assert validate_timetable_entries(polished["entries"], setup)["ok"]
    assert polished["quality"]["splitSubjects"] <= plain["quality"]["splitSubjects"]
    assert polished["quality"]["longRuns"] <= plain["quality"]["longRuns"]
    assert polished["quality"] == timetable_quality(polished["entries"])


def test_teacher_limits_are_hard_when_set(monkeypatch) -> None:
    monkeypatch.setenv("SCHEDULO_POLISH_SECONDS", "2")
    setup = _packed_school()
    setup["limits"] = {"teacherMaxPerDay": 5, "teacherMaxConsecutive": 3}

    result = generate_timetable(setup)

    assert result["status"] in {"OPTIMAL", "FEASIBLE"}
    assert result["quality"]["longestRun"] <= 3
    assert result["quality"]["busiestDay"] <= 5

    # A manual move that breaks the limit is rejected by the same validator.
    entries = [dict(entry) for entry in result["entries"]]
    teacher = entries[0]["teacher"]
    crowded = [dict(entry, day="Monday", dayIndex=0, period=index + 1, teacher=teacher, className=f"X{index}")
               for index, entry in enumerate(entries[:6])]
    check = validate_timetable_entries(crowded, setup)
    assert not check["ok"]
    assert any("limit" in error for error in check["errors"])

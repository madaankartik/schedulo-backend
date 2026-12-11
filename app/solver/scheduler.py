import math
import os
import threading
import time
from collections import defaultdict
from copy import deepcopy

from ortools.sat.python import cp_model

DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
TIME_RULE_LABELS = {
    "beforeMess": "before mess",
    "afterMess": "after mess",
    "beforeLunch": "before lunch",
    "afterLunch": "after lunch",
}


def _class_names(setup: dict) -> list[str]:
    classes = setup.get("classes", [])
    sections = setup.get("sections", {})
    names = []
    for class_name in classes:
        for section in sections.get(class_name, ["A"]):
            names.append(f"{class_name} {section}")
    return names or ["Demo Class A"]


def _base_class_name(class_name: str, classes: list[str]) -> str:
    for name in sorted(classes, key=len, reverse=True):
        if class_name == name or class_name.startswith(f"{name} "):
            return name
    return class_name


def _class_daily_periods(class_name: str, classes: list[str], class_periods: dict, default_periods: int) -> int:
    base_name = _base_class_name(class_name, classes)
    return max(1, int(class_periods.get(base_name) or default_periods))


def _entry_identifier(activity: dict, index: int) -> str:
    parts = [
        activity.get("className", "Class"),
        activity.get("subject", "Subject"),
        activity.get("teacher", "Teacher"),
        str(activity.get("unit", 1)),
        str(index + 1),
    ]
    return "|".join(part.replace("|", "/") for part in parts)


def _rule_applies(rule: dict, activity: dict) -> bool:
    subject = rule.get("subject")
    if subject and subject != activity.get("subject"):
        return False
    target_class = rule.get("className") or ""
    if not target_class or target_class == "All classes":
        return True
    class_name = activity.get("className", "")
    return class_name == target_class or class_name.startswith(f"{target_class} ")


def _rule_limit(rule: dict, setup: dict) -> int | None:
    timing = setup.get("timing") or {}
    relation = rule.get("relation")
    if relation in {"beforeMess", "afterMess"}:
        value = timing.get("messAfter")
    elif relation in {"beforeLunch", "afterLunch"}:
        value = timing.get("lunchAfter")
    else:
        value = None
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _period_allowed_by_rule(rule: dict, activity: dict, period: int, setup: dict) -> bool:
    if not _rule_applies(rule, activity):
        return True
    limit = _rule_limit(rule, setup)
    relation = rule.get("relation")
    if not limit:
        return True
    if relation in {"beforeMess", "beforeLunch"}:
        return period <= limit
    if relation in {"afterMess", "afterLunch"}:
        return period > limit
    return True


def _period_allowed_by_rules(
    activity: dict,
    period: int,
    setup: dict,
    skip_rules: set[int] | None = None,
) -> bool:
    for index, rule in enumerate(setup.get("timeRules") or []):
        if skip_rules and index in skip_rules:
            continue
        if rule.get("hard", True) and not _period_allowed_by_rule(rule, activity, period, setup):
            return False
    return True


def _time_rule_errors(entry: dict, setup: dict) -> list[str]:
    errors = []
    period = int(entry.get("period", 0) or 0)
    for rule in setup.get("timeRules") or []:
        if not rule.get("hard", True):
            continue
        if _period_allowed_by_rule(rule, entry, period, setup):
            continue
        label = TIME_RULE_LABELS.get(rule.get("relation"), "at the configured time")
        scope = rule.get("className") or "all classes"
        errors.append(f"{entry.get('subject', 'Subject')} for {scope} must be {label}.")
    return errors


def _coerce_day_index(day: str | int | None, fallback_index: int | None = None) -> int:
    if fallback_index is not None:
        return max(0, min(len(DAY_NAMES) - 1, int(fallback_index)))
    if isinstance(day, int):
        return max(0, min(len(DAY_NAMES) - 1, day))
    if isinstance(day, str):
        if day in DAY_NAMES:
            return DAY_NAMES.index(day)
        title_day = day.strip().title()
        if title_day in DAY_NAMES:
            return DAY_NAMES.index(title_day)
    return 0


def _entry_day_index(entry: dict) -> int:
    return _coerce_day_index(entry.get("day"), entry.get("dayIndex"))


def _entry_key(entry: dict, index: int) -> str:
    return entry.get("entryId") or entry.get("id") or f"legacy:{index}"


def _find_entry_index(entries: list[dict], entry_id: str | None = None, index: int | None = None) -> int | None:
    if entry_id:
        for row_index, entry in enumerate(entries):
            if _entry_key(entry, row_index) == entry_id:
                return row_index
    if index is not None:
        try:
            row_index = int(index)
        except (TypeError, ValueError):
            return None
        if 0 <= row_index < len(entries):
            return row_index
    return None


def validate_timetable_entries(entries: list[dict], setup: dict | None = None) -> dict:
    setup = setup or {}
    classes = setup.get("classes", [])
    class_periods = setup.get("classPeriods", {}) or {}
    default_periods = max(1, int(setup.get("periods") or 8))
    errors = []
    by_class_slot = defaultdict(list)
    by_teacher_slot = defaultdict(list)
    by_room_slot = defaultdict(set)

    for index, entry in enumerate(entries):
        day_index = _entry_day_index(entry)
        period = int(entry.get("period", 0) or 0)
        class_name = entry.get("className", "Class")
        teacher = entry.get("teacher", "")
        allowed_periods = _class_daily_periods(class_name, classes, class_periods, default_periods)
        if period < 1:
            errors.append(f"{class_name} has an invalid period number.")
        if period > allowed_periods:
            errors.append(f"{class_name} only has {allowed_periods} periods, but one entry is in P{period}.")
        errors.extend(_time_rule_errors(entry, setup))
        by_class_slot[(class_name, day_index, period)].append(index)
        if entry.get("room") not in NO_ROOM:
            by_room_slot[(entry["room"], day_index, period)].add(class_name)
        if teacher and teacher != "Unassigned":
            by_teacher_slot[(teacher, day_index, period)].append(index)

    for (class_name, day_index, period), indexes in by_class_slot.items():
        if len(indexes) > 1:
            errors.append(f"{class_name} has {len(indexes)} classes in {DAY_NAMES[day_index]} P{period}.")
    for (teacher, day_index, period), indexes in by_teacher_slot.items():
        if len(indexes) > 1:
            errors.append(f"{teacher} is double-booked in {DAY_NAMES[day_index]} P{period}.")

    for (room, day_index, period), users in by_room_slot.items():
        if len(users) > 1:
            errors.append(
                f"{room} is needed by {' and '.join(sorted(users))} in {DAY_NAMES[day_index]} P{period}."
            )

    limits = teacher_limits(setup)
    if limits["maxPerDay"] or limits["maxConsecutive"]:
        periods_by_teacher_day = defaultdict(set)
        for teacher, day_index, period in by_teacher_slot:
            periods_by_teacher_day[(teacher, day_index)].add(period)
        for (teacher, day_index), taught in periods_by_teacher_day.items():
            if limits["maxPerDay"] and len(taught) > limits["maxPerDay"]:
                errors.append(
                    f"{teacher} would teach {len(taught)} periods on {DAY_NAMES[day_index]}, "
                    f"above the limit of {limits['maxPerDay']}."
                )
            if limits["maxConsecutive"] and longest_run(taught) > limits["maxConsecutive"]:
                errors.append(
                    f"{teacher} would teach {longest_run(taught)} periods in a row on "
                    f"{DAY_NAMES[day_index]}, above the limit of {limits['maxConsecutive']}."
                )

    return {"ok": not errors, "errors": errors}


def move_timetable_entry(entries: list[dict], setup: dict, payload: dict) -> dict:
    next_entries = deepcopy(entries or [])
    source_index = _find_entry_index(
        next_entries,
        payload.get("entryId"),
        payload.get("entryIndex"),
    )
    if source_index is None:
        return {"ok": False, "entries": entries, "errors": ["Could not find the period you tried to move."]}

    target_day_index = _coerce_day_index(payload.get("targetDay"), payload.get("targetDayIndex"))
    target_period = int(payload.get("targetPeriod") or 0)
    if target_period < 1:
        return {"ok": False, "entries": entries, "errors": ["Choose a valid target period."]}

    source = next_entries[source_index]
    source_slot = {
        "day": source.get("day"),
        "dayIndex": source.get("dayIndex"),
        "period": source.get("period"),
    }
    target_index = _find_entry_index(next_entries, payload.get("targetEntryId"), payload.get("targetEntryIndex"))
    if target_index is not None and target_index != source_index and payload.get("swap", True):
        target = next_entries[target_index]
        target_slot = {
            "day": target.get("day"),
            "dayIndex": target.get("dayIndex"),
            "period": target.get("period"),
        }
        target.update({
            "day": DAY_NAMES[_coerce_day_index(source_slot["day"], source_slot["dayIndex"])],
            "dayIndex": _coerce_day_index(source_slot["day"], source_slot["dayIndex"]),
            "period": int(source_slot["period"]),
            "manual": True,
            "locked": True,
        })
        source.update({
            "day": DAY_NAMES[_coerce_day_index(target_slot["day"], target_slot["dayIndex"])],
            "dayIndex": _coerce_day_index(target_slot["day"], target_slot["dayIndex"]),
            "period": int(target_slot["period"]),
            "manual": True,
            "locked": True,
        })
    else:
        source.update({
            "day": DAY_NAMES[target_day_index],
            "dayIndex": target_day_index,
            "period": target_period,
            "manual": True,
            "locked": True,
        })

    validation = validate_timetable_entries(next_entries, setup)
    if not validation["ok"]:
        return {"ok": False, "entries": entries, "errors": validation["errors"]}
    return {"ok": True, "entries": next_entries, "errors": []}


# Quality goals. A higher weight means the solver works harder to avoid it.
SOFT_MAX_CONSECUTIVE = 3  # a 4th lesson in a row is discouraged unless a hard limit is set
WEIGHT_SPLIT_SUBJECT = 6  # the same subject twice in a day, but not back to back
WEIGHT_LONG_RUN = 5  # a teacher teaching too many periods in a row
WEIGHT_UNEVEN_DAY = 2  # a teacher's day far heavier than their average
WEIGHT_PRACTICAL_DAYS = 3  # practical periods scattered over more days than needed
STALL_SECONDS = 2.5  # stop polishing once nothing has improved for this long


def polish_seconds() -> float:
    """How long to spend improving a valid timetable. Override with SCHEDULO_POLISH_SECONDS."""
    try:
        return max(0.5, float(os.getenv("SCHEDULO_POLISH_SECONDS", "6")))
    except ValueError:
        return 6.0


def clean_teacher(value) -> str:
    """Return the teacher's name, or '' when the lesson has no teacher yet."""
    name = str(value or "").strip()
    return "" if name.casefold() == "unassigned" else name


def teacher_limits(setup: dict | None) -> dict:
    raw = (setup or {}).get("limits") or {}

    def pick(key: str) -> int | None:
        try:
            value = int(raw.get(key) or 0)
        except (TypeError, ValueError):
            value = 0
        return value if value > 0 else None

    return {
        "maxPerDay": pick("teacherMaxPerDay"),
        "maxConsecutive": pick("teacherMaxConsecutive"),
    }


def longest_run(periods) -> int:
    best = run = 0
    previous = None
    for period in sorted(set(periods)):
        run = run + 1 if previous is not None and period == previous + 1 else 1
        best = max(best, run)
        previous = period
    return best


ROOM_TYPE_LABELS = {
    "classroom": "classroom",
    "science_lab": "science lab",
    "computer_lab": "computer lab",
    "ground": "ground",
    "activity": "activity room",
}
NO_ROOM = {"", "—", "-", None}


def school_rooms(setup: dict) -> list[dict]:
    rooms = []
    seen = set()
    for room in setup.get("rooms") or []:
        name = str(room.get("name") or "").strip()
        if not name or name.casefold() in seen:
            continue
        seen.add(name.casefold())
        try:
            capacity = max(0, int(room.get("capacity") or 0))
        except (TypeError, ValueError):
            capacity = 0
        rooms.append({"name": name, "type": room.get("type") or "classroom", "capacity": capacity})
    return rooms


def _whole_number(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def working_days(setup: dict) -> int:
    try:
        days = int(setup.get("days") or 5)
    except (TypeError, ValueError):
        days = 5
    return max(1, min(len(DAY_NAMES), days))


def build_problem(setup: dict, skip_rules: set[int] | None = None) -> dict:
    """Normalise the saved setup into the shape the solver and diagnostics share."""
    classes = setup.get("classes", [])
    class_periods = setup.get("classPeriods", {}) or {}
    periods = max(1, int(setup.get("periods") or 8))
    max_periods = max([periods, *[max(1, int(value or 1)) for value in class_periods.values()]])
    rooms = school_rooms(setup)
    section_info = setup.get("sectionInfo") or {}
    subject_rooms = setup.get("subjectRooms") or {}
    special_left: dict[tuple, int] = {}
    lessons = []
    for index, assignment in enumerate(setup.get("assignments") or []):
        try:
            count = int(assignment.get("periods") or 0)
        except (TypeError, ValueError):
            count = 0
        if count <= 0:
            continue
        class_name = assignment.get("className") or "Demo Class A"
        subject = assignment.get("subject") or "Subject"
        daily = _class_daily_periods(class_name, classes, class_periods, periods)
        activity = {"className": class_name, "subject": subject}
        info = section_info.get(class_name) or {}
        students = _whole_number(info.get("students"))
        need = subject_rooms.get(subject) or {}
        room_type = need.get("type") or ""
        special = 0
        if room_type and room_type != "classroom":
            # A subject needs its special room for only some of its weekly periods.
            key = (class_name, subject)
            left = special_left.setdefault(key, _whole_number(need.get("periods")))
            special = min(count, left)
            special_left[key] = left - special
        lessons.append(
            {
                "index": index,
                "className": class_name,
                "subject": subject,
                "teacher": clean_teacher(assignment.get("teacher")),
                "room": assignment.get("room", "—"),
                "homeRoom": str(info.get("homeRoom") or "").strip(),
                "students": students,
                "special": special,
                "roomType": room_type if special else "",
                "rooms": [
                    room["name"]
                    for room in rooms
                    if special
                    and room["type"] == room_type
                    and (not room["capacity"] or not students or room["capacity"] >= students)
                ],
                "count": count,
                "classPeriods": daily,
                "allowed": [
                    period
                    for period in range(1, daily + 1)
                    if _period_allowed_by_rules(activity, period, setup, skip_rules)
                ],
            }
        )
    return {
        "days": working_days(setup),
        "maxPeriods": max_periods,
        "lessons": lessons,
        "limits": teacher_limits(setup),
        "rooms": rooms,
    }


class _Progress(cp_model.CpSolverSolutionCallback):
    def __init__(self) -> None:
        super().__init__()
        self.solutions = 0
        self.last_improvement = time.monotonic()

    def on_solution_callback(self) -> None:
        self.solutions += 1
        self.last_improvement = time.monotonic()


def _solve(problem: dict, relax: dict, time_limit: float, optimize: bool):
    days = problem["days"]
    max_periods = problem["maxPeriods"]
    lessons = problem["lessons"]
    limits = problem["limits"]
    relaxed_teachers = set(relax.get("teachers") or [])

    if any(not lesson["allowed"] for lesson in lessons):
        return cp_model.INFEASIBLE, {}, 0.0

    model = cp_model.CpModel()
    x = {}
    by_class_slot = defaultdict(list)
    by_teacher_slot = defaultdict(list)
    for li, lesson in enumerate(lessons):
        own = []
        for day in range(days):
            for period in lesson["allowed"]:
                variable = model.NewBoolVar(f"x_{li}_{day}_{period}")
                x[(li, day, period)] = variable
                own.append(variable)
                by_class_slot[(lesson["className"], day, period)].append(variable)
                if lesson["teacher"]:
                    by_teacher_slot[(lesson["teacher"], day, period)].append(variable)
        model.Add(sum(own) == lesson["count"])

    for variables in by_class_slot.values():
        if len(variables) > 1:
            model.AddAtMostOne(variables)

    # Special rooms (labs, ground): only lessons that need one get room variables.
    # Every other lesson simply happens in the section's home room.
    z = {}
    by_room_slot = defaultdict(list)
    if not relax.get("rooms"):
        for li, lesson in enumerate(lessons):
            if not lesson["special"]:
                continue
            if not lesson["rooms"]:
                return cp_model.INFEASIBLE, {}, 0.0
            in_special_room = []
            for day in range(days):
                for period in lesson["allowed"]:
                    here = []
                    for room in lesson["rooms"]:
                        variable = model.NewBoolVar(f"z_{li}_{day}_{period}_{len(z)}")
                        z[(li, day, period, room)] = variable
                        here.append(variable)
                        by_room_slot[(room, day, period)].append(variable)
                    model.Add(sum(here) <= x[(li, day, period)])
                    in_special_room.extend(here)
            model.Add(sum(in_special_room) == lesson["special"])
        for variables in by_room_slot.values():
            if len(variables) > 1:
                model.AddAtMostOne(variables)
    for (teacher, _day, _period), variables in by_teacher_slot.items():
        if len(variables) > 1 and teacher not in relaxed_teachers:
            model.AddAtMostOne(variables)

    # A subject is spread over the week: at most ceil(weekly / days) times a day.
    subject_totals = defaultdict(int)
    subject_slot = defaultdict(list)
    for li, lesson in enumerate(lessons):
        key = (lesson["className"], lesson["subject"])
        subject_totals[key] += lesson["count"]
        for day in range(days):
            for period in lesson["allowed"]:
                subject_slot[(key, day, period)].append(x[(li, day, period)])
    if not relax.get("spread"):
        for key, total in subject_totals.items():
            cap = math.ceil(total / days)
            for day in range(days):
                today = [v for period in range(1, max_periods + 1) for v in subject_slot.get((key, day, period), [])]
                if today:
                    model.Add(sum(today) <= cap)

    teacher_load = defaultdict(int)
    for lesson in lessons:
        if lesson["teacher"]:
            teacher_load[lesson["teacher"]] += lesson["count"]

    def busy(teacher: str, day: int, period: int):
        return sum(by_teacher_slot.get((teacher, day, period), []))

    hard_run = None if relax.get("limits") else limits["maxConsecutive"]
    hard_day = None if relax.get("limits") else limits["maxPerDay"]
    for teacher in teacher_load:
        if teacher in relaxed_teachers:
            continue
        for day in range(days):
            if hard_day:
                model.Add(sum(busy(teacher, day, p) for p in range(1, max_periods + 1)) <= hard_day)
            if hard_run and hard_run < max_periods:
                for start in range(1, max_periods - hard_run + 1):
                    model.Add(sum(busy(teacher, day, p) for p in range(start, start + hard_run + 1)) <= hard_run)

    penalties = []
    if optimize:

        def blocks_beyond_first(values: list, label: str):
            """Number of separate blocks minus one, for a row of 0/1 expressions."""
            starts = []
            previous = 0
            for position, value in enumerate(values):
                start = model.NewBoolVar(f"{label}_s{position}")
                model.Add(start >= value - previous)
                starts.append(start)
                previous = value
            present = model.NewBoolVar(f"{label}_any")
            model.Add(present <= sum(values))
            return sum(starts) - present

        # 1. Keep a subject's lessons on the same day back to back.
        for key, total in subject_totals.items():
            if math.ceil(total / days) < 2:
                continue
            for day in range(days):
                row = [sum(subject_slot.get((key, day, p), [])) for p in range(1, max_periods + 1)]
                penalties.append(WEIGHT_SPLIT_SUBJECT * blocks_beyond_first(row, f"sub_{len(penalties)}"))

        # 4. Practical periods of a subject sit back to back on as few days as possible.
        for li, lesson in enumerate(lessons):
            if lesson["special"] < 2 or not z:
                continue
            per_day = min(lesson["special"], math.ceil(subject_totals[(lesson["className"], lesson["subject"])] / days))
            if per_day < 2:
                continue
            used_days = []
            for day in range(days):
                row = [
                    sum(z.get((li, day, p, room), 0) for room in lesson["rooms"])
                    for p in range(1, max_periods + 1)
                ]
                penalties.append(WEIGHT_SPLIT_SUBJECT * blocks_beyond_first(row, f"lab_{len(penalties)}"))
                used = model.NewBoolVar(f"labday_{len(penalties)}")
                for value in row:
                    model.Add(used >= value)
                used_days.append(used)
            spare = model.NewIntVar(0, days, f"labdays_{len(penalties)}")
            model.Add(spare >= sum(used_days) - math.ceil(lesson["special"] / per_day))
            penalties.append(WEIGHT_PRACTICAL_DAYS * spare)

        for teacher, load in teacher_load.items():
            target = math.ceil(load / days)
            for day in range(days):
                row = [busy(teacher, day, p) for p in range(1, max_periods + 1)]
                # 2. Avoid long runs without a break (only when no hard limit is set).
                if not hard_run and load > SOFT_MAX_CONSECUTIVE:
                    for start in range(0, max_periods - SOFT_MAX_CONSECUTIVE):
                        over = model.NewBoolVar(f"run_{len(penalties)}")
                        window = row[start : start + SOFT_MAX_CONSECUTIVE + 1]
                        model.Add(over >= sum(window) - SOFT_MAX_CONSECUTIVE)
                        penalties.append(WEIGHT_LONG_RUN * over)
                # 3. Keep each day close to the teacher's weekly average.
                heavy = model.NewIntVar(0, max_periods, f"heavy_{len(penalties)}")
                model.Add(heavy >= sum(row) - target)
                penalties.append(WEIGHT_UNEVEN_DAY * heavy)

    def run(limit: float, progress: "_Progress | None" = None):
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = float(limit)
        solver.parameters.num_search_workers = 8
        solver.parameters.random_seed = 7
        if progress is None:
            return solver.Solve(model), solver
        finished = threading.Event()

        def watchdog() -> None:
            while not finished.wait(0.2):
                if progress.solutions and time.monotonic() - progress.last_improvement > STALL_SECONDS:
                    solver.StopSearch()
                    return

        watcher = threading.Thread(target=watchdog, daemon=True)
        watcher.start()
        try:
            return solver.Solve(model, progress), solver
        finally:
            finished.set()
            watcher.join(timeout=1)

    # Stage 1: find any valid timetable. This is quick and also proves "impossible" quickly.
    status, solver = run(time_limit)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return status, {}, solver.WallTime()
    values = {key: bool(solver.Value(variable)) for key, variable in {**x, **z}.items()}
    seconds = solver.WallTime()
    if not optimize or not penalties:
        return cp_model.FEASIBLE, values, seconds

    # Stage 2: improve it against the quality goals. If this finds nothing in time,
    # the valid timetable from stage 1 is returned unchanged.
    model.Minimize(sum(penalties))
    polished_status, polished = run(polish_seconds(), _Progress())
    seconds += polished.WallTime()
    if polished_status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        values = {key: bool(polished.Value(variable)) for key, variable in {**x, **z}.items()}
        return polished_status, values, seconds
    return cp_model.FEASIBLE, values, seconds


def timetable_quality(entries: list[dict]) -> dict:
    """Plain counts a coordinator can check by eye."""
    class_subject_day = defaultdict(list)
    teacher_day = defaultdict(list)
    for entry in entries:
        day = _entry_day_index(entry)
        period = int(entry.get("period") or 0)
        class_subject_day[(entry.get("className"), entry.get("subject"), day)].append(period)
        teacher = clean_teacher(entry.get("teacher"))
        if teacher:
            teacher_day[(teacher, day)].append(period)
    split = sum(
        1
        for periods in class_subject_day.values()
        if len(periods) > 1 and max(periods) - min(periods) + 1 > len(periods)
    )
    return {
        "splitSubjects": split,
        "longestRun": max((longest_run(periods) for periods in teacher_day.values()), default=0),
        "longRuns": sum(1 for periods in teacher_day.values() if longest_run(periods) > SOFT_MAX_CONSECUTIVE),
        "teacherGapPeriods": sum(max(p) - min(p) + 1 - len(set(p)) for p in teacher_day.values()),
        "busiestDay": max((len(set(periods)) for periods in teacher_day.values()), default=0),
    }


def generate_timetable(
    setup: dict,
    *,
    relax: dict | None = None,
    time_limit: float = 10.0,
    optimize: bool = True,
    explain: bool = True,
) -> dict:
    relax = relax or {}
    problem = build_problem(setup, skip_rules=set(relax.get("timeRules") or []))
    if not problem["lessons"]:
        message = "Add at least one teaching assignment before generating."
        return {
            "status": "INFEASIBLE",
            "entries": [],
            "diagnostics": [message],
            "issues": [
                {
                    "code": "no_assignments",
                    "title": "No teaching assignments yet",
                    "detail": message,
                    "suggestion": "Give each class its subjects and a teacher in the Teachers step.",
                    "step": 4,
                }
            ],
        }

    if explain:
        from app.solver.diagnostics import diagnose_setup

        issues = diagnose_setup(setup)
        if issues:
            return {
                "status": "INFEASIBLE",
                "entries": [],
                "diagnostics": [issue["detail"] for issue in issues],
                "issues": issues,
            }

    status, values, seconds = _solve(problem, relax, time_limit, optimize)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        if status != cp_model.INFEASIBLE:
            message = (
                f"Schedulo could not finish within {int(time_limit)} seconds. "
                "This does not mean the timetable is impossible."
            )
            return {
                "status": "TIMEOUT",
                "entries": [],
                "diagnostics": [message],
                "issues": [
                    {
                        "code": "timeout",
                        "title": "Ran out of time",
                        "detail": message,
                        "suggestion": "Try again, or loosen a timing rule so there are more ways to fit the lessons.",
                        "step": 5,
                    }
                ],
            }
        issues = []
        if explain:
            from app.solver.diagnostics import explain_infeasible

            issues = explain_infeasible(setup)
        diagnostics = [issue["detail"] for issue in issues] or [
            "The current assignments cannot fit into the available teacher, class, and period slots."
        ]
        return {"status": "INFEASIBLE", "entries": [], "diagnostics": diagnostics, "issues": issues}

    entries = []
    day_names = DAY_NAMES[: problem["days"]]
    for li, lesson in enumerate(problem["lessons"]):
        unit = 0
        for day in range(problem["days"]):
            for period in lesson["allowed"]:
                if not values[(li, day, period)]:
                    continue
                unit += 1
                special_room = next(
                    (room for room in lesson["rooms"] if values.get((li, day, period, room))),
                    "",
                )
                activity = {
                    "className": lesson["className"],
                    "subject": lesson["subject"],
                    "teacher": lesson["teacher"] or "Unassigned",
                    "unit": unit,
                }
                entries.append(
                    {
                        "entryId": _entry_identifier(activity, len(entries)),
                        "day": day_names[day],
                        "dayIndex": day,
                        "period": period,
                        "className": lesson["className"],
                        "subject": lesson["subject"],
                        "teacher": lesson["teacher"] or "Unassigned",
                        "room": special_room or lesson["homeRoom"] or lesson["room"],
                        "specialRoom": bool(special_room),
                        "unit": unit,
                    }
                )
    return {
        "status": "OPTIMAL" if status == cp_model.OPTIMAL else "FEASIBLE",
        "proven": status == cp_model.OPTIMAL and optimize,
        "entries": entries,
        "diagnostics": [],
        "issues": [],
        "quality": timetable_quality(entries),
        "solveSeconds": round(seconds, 3),
    }

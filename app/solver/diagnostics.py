"""Plain-language explanations for why a timetable cannot be built."""

import time
from collections import defaultdict

from app.solver.scheduler import (
    DAY_NAMES,
    ROOM_TYPE_LABELS,
    TIME_RULE_LABELS,
    _rule_applies,
    build_problem,
    generate_timetable,
)

STEP_CLASSES, STEP_PERIODS, STEP_SUBJECTS, STEP_TEACHERS = 1, 2, 3, 4
STEP_ROOMS = "rooms"
EXPLAIN_BUDGET_SECONDS = 12.0
EXPLAIN_TRY_SECONDS = 2.0
MAX_FINDINGS = 3


def _issue(code: str, title: str, detail: str, suggestion: str, step: int) -> dict:
    return {"code": code, "title": title, "detail": detail, "suggestion": suggestion, "step": step}


def _period_range(periods) -> str:
    ordered = sorted(periods)
    if not ordered:
        return "no period"
    if len(ordered) == 1:
        return f"P{ordered[0]}"
    if ordered[-1] - ordered[0] + 1 == len(ordered):
        return f"P{ordered[0]}–P{ordered[-1]}"
    return ", ".join(f"P{period}" for period in ordered)


def _rule_text(rule: dict) -> str:
    label = TIME_RULE_LABELS.get(rule.get("relation"), "at a set time")
    scope = rule.get("className") or "All classes"
    scope_text = "all classes" if scope == "All classes" else scope
    return f"{rule.get('subject', 'Subject')} {label} for {scope_text}"


def _rules_for(lessons: list[dict], setup: dict) -> list[str]:
    texts = []
    for rule in setup.get("timeRules") or []:
        if not rule.get("hard", True):
            continue
        if any(_rule_applies(rule, lesson) for lesson in lessons):
            texts.append(_rule_text(rule))
    return list(dict.fromkeys(texts))


def _join(items: list[str]) -> str:
    items = list(dict.fromkeys(items))
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _tightest_window(lessons: list[dict], days: int):
    """Find the set of periods whose lessons overflow it by the most."""
    worst = None
    for window in {frozenset(lesson["allowed"]) for lesson in lessons}:
        inside = [lesson for lesson in lessons if set(lesson["allowed"]) <= window]
        need = sum(lesson["count"] for lesson in inside)
        have = days * len(window)
        if need > have and (worst is None or need - have > worst["need"] - worst["have"]):
            worst = {"window": window, "inside": inside, "need": need, "have": have}
    return worst


def _room_issues(problem: dict, setup: dict) -> list[dict]:
    issues: list[dict] = []
    days = problem["days"]
    rooms = problem["rooms"]
    lessons = problem["lessons"]

    homes = defaultdict(set)
    for lesson in lessons:
        if lesson["homeRoom"]:
            homes[lesson["homeRoom"]].add(lesson["className"])
    for room, sections in homes.items():
        if len(sections) > 1:
            issues.append(
                _issue(
                    "home_room_shared",
                    f"{room} is the home room of {len(sections)} sections",
                    f"{_join(sorted(sections))} are all set to sit in {room}, so they would be there at the same time.",
                    "Give each section its own home room.",
                    STEP_ROOMS,
                )
            )

    demand = defaultdict(int)
    for lesson in lessons:
        if not lesson["special"]:
            continue
        label = ROOM_TYPE_LABELS.get(lesson["roomType"], lesson["roomType"])
        of_type = [room for room in rooms if room["type"] == lesson["roomType"]]
        if not of_type:
            issues.append(
                _issue(
                    "room_type_missing",
                    f"No {label} has been added",
                    f"{lesson['subject']} for {lesson['className']} needs a {label} for "
                    f"{lesson['special']} period{'s' if lesson['special'] != 1 else ''} a week, "
                    f"but the school has no {label} in its room list.",
                    f"Add a {label} on the Rooms page, or remove the room requirement from {lesson['subject']}.",
                    STEP_ROOMS,
                )
            )
        elif not lesson["rooms"]:
            biggest = max(room["capacity"] for room in of_type)
            issues.append(
                _issue(
                    "room_too_small",
                    f"{lesson['className']} does not fit in any {label}",
                    f"{lesson['className']} has {lesson['students']} students, but the largest "
                    f"{label} holds {biggest}.",
                    f"Raise the {label}'s capacity if it is wrong, or split the section for {lesson['subject']}.",
                    STEP_ROOMS,
                )
            )
        else:
            demand[lesson["roomType"]] += lesson["special"]

    seen = set()
    unique = []
    for issue in issues:
        if issue["title"] not in seen:
            seen.add(issue["title"])
            unique.append(issue)

    for room_type, needed in demand.items():
        of_type = [room for room in rooms if room["type"] == room_type]
        slots = days * problem["maxPeriods"] * len(of_type)
        if needed > slots:
            label = ROOM_TYPE_LABELS.get(room_type, room_type)
            names = _join([room["name"] for room in of_type])
            unique.append(
                _issue(
                    "room_overload",
                    f"The {label} is needed more than it is available",
                    f"Lessons need a {label} for {needed} periods a week, but {names} "
                    f"offer{'s' if len(of_type) == 1 else ''} only {slots} "
                    f"({days} days × {problem['maxPeriods']} periods × {len(of_type)} room{'s' if len(of_type) != 1 else ''}).",
                    f"Add another {label}, or reduce how many periods need it by {needed - slots}.",
                    STEP_ROOMS,
                )
            )
    return unique


def diagnose_setup(setup: dict) -> list[dict]:
    """Fast arithmetic checks. Each finding is certain to block generation."""
    issues: list[dict] = []
    try:
        raw_days = int(setup.get("days") or 5)
    except (TypeError, ValueError):
        raw_days = 5
    if raw_days > len(DAY_NAMES):
        issues.append(
            _issue(
                "too_many_days",
                "Too many working days",
                f"The week is set to {raw_days} working days, but Schedulo plans Monday to Saturday.",
                "Set the working days to 6 or fewer.",
                STEP_PERIODS,
            )
        )

    problem = build_problem(setup)
    lessons = problem["lessons"]
    days = problem["days"]
    limits = problem["limits"]
    if not lessons:
        return issues

    blocked = [lesson for lesson in lessons if not lesson["allowed"]]
    for lesson in blocked:
        rules = _rules_for([lesson], setup)
        issues.append(
            _issue(
                "no_allowed_period",
                f"{lesson['subject']} has no period it is allowed in",
                f"{lesson['subject']} for {lesson['className']} cannot be placed in any period. "
                f"{lesson['className']} has {lesson['classPeriods']} periods a day and the timing "
                f"rule{'s' if len(rules) != 1 else ''} “{_join(rules)}” rule{'s' if len(rules) == 1 else ''} out all of them.",
                "Remove or change the timing rule, or give the class more periods in a day.",
                STEP_PERIODS,
            )
        )
    lessons = [lesson for lesson in lessons if lesson["allowed"]]

    issues.extend(_room_issues(problem, setup))

    by_class = defaultdict(list)
    by_teacher = defaultdict(list)
    for lesson in lessons:
        by_class[lesson["className"]].append(lesson)
        if lesson["teacher"]:
            by_teacher[lesson["teacher"]].append(lesson)

    for class_name, group in by_class.items():
        total = sum(lesson["count"] for lesson in group)
        slots = days * group[0]["classPeriods"]
        if total > slots:
            issues.append(
                _issue(
                    "class_overload",
                    f"{class_name} has too many lessons",
                    f"{class_name} needs {total} lessons a week, but {days} days × "
                    f"{group[0]['classPeriods']} periods gives only {slots} slots.",
                    f"Remove {total - slots} weekly period{'s' if total - slots != 1 else ''} from "
                    f"{class_name}'s subjects, or add a period to its day.",
                    STEP_SUBJECTS,
                )
            )
            continue
        worst = _tightest_window(group, days)
        if worst:
            subjects = _join([lesson["subject"] for lesson in worst["inside"]])
            rules = _rules_for(worst["inside"], setup)
            issues.append(
                _issue(
                    "class_window",
                    f"{class_name} cannot fit {subjects} into {_period_range(worst['window'])}",
                    f"{class_name} needs {worst['need']} lessons of {subjects} in "
                    f"{_period_range(worst['window'])}, but that part of the day has only "
                    f"{worst['have']} slots a week. The cause is the rule “{_join(rules)}”.",
                    "Loosen that timing rule or reduce the weekly periods of those subjects.",
                    STEP_PERIODS,
                )
            )

    for teacher, group in by_teacher.items():
        total = sum(lesson["count"] for lesson in group)
        longest_day = max(lesson["classPeriods"] for lesson in group)
        per_day = min(longest_day, limits["maxPerDay"] or longest_day)
        slots = days * per_day
        if total > slots:
            because = (
                f"the limit of {limits['maxPerDay']} lessons a day"
                if limits["maxPerDay"] and limits["maxPerDay"] < longest_day
                else f"{days} days × {per_day} periods"
            )
            issues.append(
                _issue(
                    "teacher_overload",
                    f"{teacher} has too many lessons",
                    f"{teacher} is assigned {total} lessons a week, but {because} allows only {slots}.",
                    f"Move at least {total - slots} of {teacher}'s weekly lessons to another teacher.",
                    STEP_TEACHERS,
                )
            )
            continue
        worst = _tightest_window(group, days)
        if worst:
            subjects = _join([lesson["subject"] for lesson in worst["inside"]])
            rules = _rules_for(worst["inside"], setup)
            cause = f" because of the rule “{_join(rules)}”" if rules else ""
            issues.append(
                _issue(
                    "teacher_window",
                    f"{teacher} cannot fit {subjects} into {_period_range(worst['window'])}",
                    f"{teacher} teaches {worst['need']} {subjects} lessons a week that must fall in "
                    f"{_period_range(worst['window'])}{cause}, but one teacher has only "
                    f"{worst['have']} such slots ({days} days × {len(worst['window'])} periods).",
                    f"Add a second {subjects} teacher, cut {worst['need'] - worst['have']} of those "
                    "lessons, or loosen the timing rule.",
                    STEP_TEACHERS,
                )
            )
    return issues


def _works(setup: dict, relax: dict) -> bool:
    result = generate_timetable(
        setup,
        relax=relax,
        time_limit=EXPLAIN_TRY_SECONDS,
        optimize=False,
        explain=False,
    )
    return bool(result["entries"])


def explain_infeasible(setup: dict) -> list[dict]:
    """The arithmetic looked fine but the solver still failed: find what unblocks it."""
    started = time.monotonic()
    findings: list[dict] = []

    def out_of_time() -> bool:
        return time.monotonic() - started > EXPLAIN_BUDGET_SECONDS or len(findings) >= MAX_FINDINGS

    problem = build_problem(setup)
    for index, rule in enumerate(setup.get("timeRules") or []):
        if out_of_time():
            break
        if not rule.get("hard", True):
            continue
        if _works(setup, {"timeRules": [index]}):
            findings.append(
                _issue(
                    "rule_blocks",
                    "A timing rule makes this impossible",
                    f"The timetable works without the rule “{_rule_text(rule)}”. With it, the "
                    "teachers involved are needed in too many classes in that part of the day.",
                    f"Remove or loosen that rule, or add another {rule.get('subject', 'subject')} teacher.",
                    STEP_PERIODS,
                )
            )

    if not out_of_time() and (problem["limits"]["maxPerDay"] or problem["limits"]["maxConsecutive"]):
        if _works(setup, {"limits": True}):
            findings.append(
                _issue(
                    "limits_block",
                    "The teacher limits are too tight",
                    "The timetable works without the limits on lessons per day and lessons in a row.",
                    "Raise those limits, or spread the load over more teachers.",
                    STEP_PERIODS,
                )
            )

    if not out_of_time() and any(lesson["special"] for lesson in problem["lessons"]):
        if _works(setup, {"rooms": True}):
            types = _join(
                sorted(
                    {
                        ROOM_TYPE_LABELS.get(lesson["roomType"], lesson["roomType"])
                        for lesson in problem["lessons"]
                        if lesson["special"]
                    }
                )
            )
            findings.append(
                _issue(
                    "rooms_block",
                    "A special room is the bottleneck",
                    f"The timetable works when lessons do not have to share the {types}. The "
                    "classes that need it are only free at the same times.",
                    "Add another room of that type, or reduce the periods that need it.",
                    STEP_ROOMS,
                )
            )

    loads = defaultdict(int)
    for lesson in problem["lessons"]:
        if lesson["teacher"]:
            loads[lesson["teacher"]] += lesson["count"]
    for teacher, load in sorted(loads.items(), key=lambda item: -item[1])[:8]:
        if out_of_time():
            break
        if _works(setup, {"teachers": [teacher]}):
            findings.append(
                _issue(
                    "teacher_collides",
                    f"{teacher}'s lessons collide",
                    f"The timetable only works if {teacher} ({load} lessons a week) could be in two "
                    "classes at once. Their classes leave too few common free slots.",
                    f"Move some of {teacher}'s lessons to another teacher.",
                    STEP_TEACHERS,
                )
            )

    if not findings and not out_of_time() and _works(setup, {"spread": True}):
        findings.append(
            _issue(
                "spread_blocks",
                "Subjects cannot be spread across the week",
                "The timetable only works if a subject may appear more often on the same day.",
                "Reduce the weekly periods of the heaviest subject or add a working day.",
                STEP_SUBJECTS,
            )
        )

    if findings:
        return findings

    slots = problem["days"] * problem["maxPeriods"]
    busiest = [f"{name} ({load} of {slots})" for name, load in sorted(loads.items(), key=lambda item: -item[1])[:3]]
    return [
        _issue(
            "unknown",
            "The lessons do not fit together",
            "No single rule or teacher explains it. The busiest teachers are "
            f"{_join(busiest) or 'not set'}; their classes compete for the same slots.",
            "Lighten the busiest teacher's load or remove a timing rule, then generate again.",
            STEP_TEACHERS,
        )
    ]

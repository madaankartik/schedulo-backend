import csv
import io
import re
from copy import deepcopy

from app.services.csv_utils import (
    cell_value as _cell,
    parse_csv_text as _shared_parse_csv_text,
    resolve_columns,
)

EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")

HEADER_ALIASES = {
    "name": "name",
    "teacher": "name",
    "teachername": "name",
    "fullname": "name",
    "staffname": "name",
    "email": "email",
    "emailaddress": "email",
    "mail": "email",
    "subject": "subject",
    "subjectname": "subject",
    "course": "subject",
    "classname": "className",
    "classsection": "className",
    "class": "class",
    "grade": "class",
    "standard": "class",
    "std": "class",
    "section": "section",
    "sec": "section",
    "division": "section",
    "periods": "periods",
    "periodsperweek": "periods",
    "weeklyperiods": "periods",
    "load": "periods",
}

DEFAULT_PERIODS_PER_WEEK = 3


def _make_initials(name: str) -> str:
    parts = [part for part in name.split() if part]
    return "".join(part[0] for part in parts)[:2].upper()


def _split_class_and_section(
    raw_class_name: str,
    existing_classes: list[str],
) -> tuple[str, str]:
    cleaned = " ".join(raw_class_name.split())
    for base in sorted(existing_classes, key=len, reverse=True):
        if cleaned.lower() == base.lower():
            return base, "A"
        prefix = f"{base.lower()} "
        if cleaned.lower().startswith(prefix):
            section = cleaned[len(base) :].strip() or "A"
            return base, section

    parts = cleaned.split(" ")
    if len(parts) > 1:
        return " ".join(parts[:-1]), parts[-1]
    return cleaned, "A"


def parse_csv_text(csv_text: str) -> tuple[list[str], list[list[str]]]:
    """Parse raw CSV text into header columns and non-empty data rows."""
    return _shared_parse_csv_text(csv_text, empty_row_noun="teacher")


def _resolve_columns(headers: list[str]) -> dict[str, int]:
    return resolve_columns(
        headers,
        HEADER_ALIASES,
        required_key="name",
        missing_message="Missing required 'name' column in the CSV header.",
    )


def _build_lookups(setup: dict) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    subjects = setup.get("subjects") or []
    classes = setup.get("classes") or []
    sections = setup.get("sections") or {}

    subject_lookup = {s.strip().lower(): s for s in subjects if isinstance(s, str) and s.strip()}
    class_lookup = {c.strip().lower(): c for c in classes if isinstance(c, str) and c.strip()}
    section_lookup: dict[str, str] = {}
    for cls in classes:
        for sec in sections.get(cls) or ["A"]:
            full = f"{cls} {sec}"
            section_lookup[" ".join(full.lower().split())] = full
            section_lookup[re.sub(r"\s+", "", full.lower())] = full
    return subject_lookup, class_lookup, section_lookup


def _resolve_assignment_target(
    raw_class: str,
    raw_section: str,
    raw_class_name: str,
    existing_classes: list[str],
    class_lookup: dict[str, str],
    section_lookup: dict[str, str],
) -> tuple[str, str | None, str | None]:
    """Return (resolved_class_name, missing_base_class, missing_section)."""
    if raw_class:
        cleaned_class = " ".join(raw_class.split())
        if not raw_section:
            spaced = cleaned_class.lower()
            compact = re.sub(r"\s+", "", spaced)
            if spaced in section_lookup:
                return section_lookup[spaced], None, None
            if compact in section_lookup:
                return section_lookup[compact], None, None
        base = class_lookup.get(cleaned_class.lower(), cleaned_class)
        sec = raw_section.strip() or "A"
        candidate_key = " ".join(f"{base} {sec}".lower().split())
        if candidate_key in section_lookup:
            return section_lookup[candidate_key], None, None
        return f"{base} {sec}", base, sec

    cleaned_full = " ".join(raw_class_name.split())
    spaced = cleaned_full.lower()
    compact = re.sub(r"\s+", "", spaced)
    if spaced in section_lookup:
        return section_lookup[spaced], None, None
    if compact in section_lookup:
        return section_lookup[compact], None, None

    base, sec = _split_class_and_section(cleaned_full, existing_classes)
    base = class_lookup.get(base.lower(), base)
    return f"{base} {sec}", base, sec


def build_teacher_import_plan(csv_text: str, setup: dict | None = None) -> dict:
    """Validate and group CSV rows into teachers, assignments, and diagnostics."""
    setup = setup or {}
    headers, data_rows = parse_csv_text(csv_text)
    col_index = _resolve_columns(headers)

    existing_teachers = setup.get("teachers") or []
    existing_assignments = setup.get("assignments") or []
    existing_classes = setup.get("classes") or []
    days = max(1, int(setup.get("days") or 5))
    max_periods = days * 2

    subject_lookup, class_lookup, section_lookup = _build_lookups(setup)

    teacher_map: dict[str, dict] = {}
    name_to_email: dict[str, str] = {}
    email_to_name: dict[str, str] = {}
    assignment_map: dict[tuple[str, str, str], dict] = {}
    missing_subjects: dict[str, str] = {}
    missing_classes: dict[str, list[str]] = {}
    errors: list[dict] = []
    warnings: list[dict] = []
    valid_rows = 0
    rows_seen: dict[str, int] = {}
    rows_ok: dict[str, int] = {}

    for offset, row in enumerate(data_rows):
        line_no = offset + 2
        name = " ".join(_cell(row, col_index, "name").split())
        email = _cell(row, col_index, "email").lower()

        if not name:
            errors.append({"row": line_no, "message": f"Row {line_no}: Teacher name is required."})
            continue
        if email and not EMAIL_PATTERN.match(email):
            errors.append({"row": line_no, "message": f'Row {line_no}: Invalid email address "{email}".'})
            continue

        name_key = name.lower()
        prev_email = name_to_email.get(name_key)
        if not email and prev_email:
            email = prev_email
        if email and prev_email and prev_email != email:
            errors.append({
                "row": line_no,
                "message": f'Row {line_no}: "{name}" has conflicting emails ({prev_email} vs {email}).',
            })
            continue
        if email:
            prev_name = email_to_name.get(email)
            if prev_name and prev_name.lower() != name_key:
                errors.append({
                    "row": line_no,
                    "message": f'Row {line_no}: Email "{email}" is used by two different names ({prev_name} vs {name}).',
                })
                continue
            name_to_email[name_key] = email
            email_to_name[email] = name

        t_key = f"email:{email}" if email else f"name:{name_key}"
        legacy_name_key = f"name:{name_key}"
        if email and legacy_name_key in teacher_map and t_key not in teacher_map:
            teacher_map[t_key] = teacher_map.pop(legacy_name_key)
            teacher_map[t_key]["email"] = email

        if t_key not in teacher_map:
            teacher_map[t_key] = {
                "name": name,
                "email": email,
                "initials": _make_initials(name),
                "assignments": 0,
            }
        elif email and not teacher_map[t_key]["email"]:
            teacher_map[t_key]["email"] = email
        rows_seen[t_key] = rows_seen.get(t_key, 0) + 1

        raw_subject = _cell(row, col_index, "subject")
        raw_class_name = _cell(row, col_index, "className")
        raw_class = _cell(row, col_index, "class")
        raw_section = _cell(row, col_index, "section")
        raw_periods = _cell(row, col_index, "periods")

        has_assignment = any([raw_subject, raw_class_name, raw_class, raw_section, raw_periods])
        if not has_assignment:
            valid_rows += 1
            rows_ok[t_key] = rows_ok.get(t_key, 0) + 1
            continue

        if not raw_subject:
            errors.append({
                "row": line_no,
                "message": f"Row {line_no}: Missing subject for {name}'s assignment.",
            })
            continue
        if not raw_class and not raw_class_name:
            errors.append({
                "row": line_no,
                "message": f"Row {line_no}: Missing class for {name}'s {raw_subject} assignment.",
            })
            continue

        if raw_periods:
            try:
                periods = int(raw_periods)
            except ValueError:
                errors.append({
                    "row": line_no,
                    "message": f'Row {line_no}: Periods must be a whole number (got "{raw_periods}").',
                })
                continue
            if periods < 1 or periods > max_periods:
                errors.append({
                    "row": line_no,
                    "message": f"Row {line_no}: Periods must be between 1 and {max_periods} (got {periods}).",
                })
                continue
        else:
            periods = DEFAULT_PERIODS_PER_WEEK

        resolved_subject = subject_lookup.get(raw_subject.lower(), raw_subject)
        if raw_subject.lower() not in subject_lookup:
            missing_subjects.setdefault(resolved_subject.lower(), resolved_subject)

        resolved_class_name, missing_base, missing_sec = _resolve_assignment_target(
            raw_class,
            raw_section,
            raw_class_name,
            existing_classes,
            class_lookup,
            section_lookup,
        )
        if missing_base and missing_sec:
            sec_list = missing_classes.setdefault(missing_base, [])
            if missing_sec not in sec_list:
                sec_list.append(missing_sec)

        teacher_name = teacher_map[t_key]["name"]
        a_key = (teacher_name.lower(), resolved_subject.lower(), resolved_class_name.lower())
        if a_key in assignment_map:
            warnings.append({
                "row": line_no,
                "message": f"Row {line_no}: Duplicate assignment for {teacher_name} ({resolved_subject} · {resolved_class_name}); updated to {periods}/wk.",
            })
        assignment_map[a_key] = {
            "teacher": teacher_name,
            "subject": resolved_subject,
            "className": resolved_class_name,
            "periods": periods,
        }
        valid_rows += 1
        rows_ok[t_key] = rows_ok.get(t_key, 0) + 1

    # A teacher whose every row had an error is not imported at all.
    for t_key in [key for key in teacher_map if not rows_ok.get(key)]:
        del teacher_map[t_key]

    current_email = {
        (t.get("name") or "").strip().lower(): (t.get("email") or "").strip().lower()
        for t in existing_teachers
    }
    for teacher in teacher_map.values():
        before = current_email.get(teacher["name"].lower())
        if before and teacher["email"] and before != teacher["email"]:
            warnings.append({
                "row": None,
                "message": f"{teacher['name']}'s email will change from {before} to {teacher['email']}.",
            })

    existing_by_email = {
        (t.get("email") or "").strip().lower()
        for t in existing_teachers
        if (t.get("email") or "").strip()
    }
    existing_by_name = {
        (t.get("name") or "").strip().lower()
        for t in existing_teachers
        if (t.get("name") or "").strip()
    }

    parsed_teachers = list(teacher_map.values())
    parsed_assignments = list(assignment_map.values())
    for teacher in parsed_teachers:
        teacher["assignments"] = sum(
            1 for item in parsed_assignments if item["teacher"] == teacher["name"]
        )

    new_teachers = sum(
        1
        for teacher in parsed_teachers
        if (not teacher["email"] or teacher["email"] not in existing_by_email)
        and teacher["name"].lower() not in existing_by_name
    )

    return {
        "teachers": parsed_teachers,
        "assignments": parsed_assignments,
        "missing_subjects": list(missing_subjects.values()),
        "missing_classes": missing_classes,
        "errors": errors,
        "warnings": warnings,
        "stats": {
            "total_rows": len(data_rows),
            "valid_rows": valid_rows,
            "teacher_count": len(parsed_teachers),
            "new_teachers": new_teachers,
            "updated_teachers": len(parsed_teachers) - new_teachers,
            "assignment_count": len(parsed_assignments),
            "error_count": len(errors),
            "warning_count": len(warnings),
            "existing_teachers": len(existing_teachers),
            "existing_assignments": len(existing_assignments),
        },
    }


def apply_teacher_import_plan(
    setup: dict | None,
    plan: dict,
    *,
    mode: str = "merge",
    auto_add_missing: bool = True,
) -> dict:
    """Apply a validated import plan onto a school's setup dict and return the updated copy."""
    next_setup = deepcopy(setup or {})
    imported_teachers = deepcopy(plan.get("teachers") or [])
    imported_assignments = deepcopy(plan.get("assignments") or [])

    if mode == "replace":
        next_teachers = imported_teachers
        next_assignments = imported_assignments
    else:
        next_teachers = deepcopy(next_setup.get("teachers") or [])
        next_assignments = deepcopy(next_setup.get("assignments") or [])

        by_email: dict[str, int] = {}
        by_name: dict[str, int] = {}
        for idx, existing in enumerate(next_teachers):
            email = (existing.get("email") or "").strip().lower()
            name = (existing.get("name") or "").strip().lower()
            if email:
                by_email[email] = idx
            if name:
                by_name[name] = idx

        rename_map: dict[str, str] = {}
        for incoming in imported_teachers:
            email = (incoming.get("email") or "").strip().lower()
            name = incoming["name"].strip()
            name_key = name.lower()

            match_idx = by_email.get(email) if email else None
            if match_idx is None:
                match_idx = by_name.get(name_key)

            if match_idx is None:
                new_idx = len(next_teachers)
                next_teachers.append(incoming)
                if email:
                    by_email[email] = new_idx
                by_name[name_key] = new_idx
            else:
                current = next_teachers[match_idx]
                old_name = (current.get("name") or "").strip()
                if old_name and old_name != name:
                    rename_map[old_name.lower()] = name
                merged_email = email or (current.get("email") or "").strip().lower()
                next_teachers[match_idx] = {
                    **current,
                    "name": name,
                    "email": merged_email,
                    "initials": _make_initials(name),
                }
                if merged_email:
                    by_email[merged_email] = match_idx
                by_name[name_key] = match_idx

        if rename_map:
            for item in next_assignments:
                teacher_name = (item.get("teacher") or "").strip()
                if teacher_name.lower() in rename_map:
                    item["teacher"] = rename_map[teacher_name.lower()]

        assignment_index: dict[tuple[str, str, str], int] = {}
        for idx, item in enumerate(next_assignments):
            key = (
                (item.get("teacher") or "").strip().lower(),
                (item.get("subject") or "").strip().lower(),
                (item.get("className") or "").strip().lower(),
            )
            assignment_index[key] = idx

        for incoming in imported_assignments:
            key = (
                incoming["teacher"].strip().lower(),
                incoming["subject"].strip().lower(),
                incoming["className"].strip().lower(),
            )
            if key in assignment_index:
                next_assignments[assignment_index[key]] = incoming
            else:
                assignment_index[key] = len(next_assignments)
                next_assignments.append(incoming)

    for teacher in next_teachers:
        teacher_name = teacher.get("name", "")
        teacher["assignments"] = sum(
            1 for item in next_assignments if item.get("teacher") == teacher_name
        )

    next_setup["teachers"] = next_teachers
    next_setup["assignments"] = next_assignments

    # Give imported subjects a weekly plan where none was set, so the Review
    # step does not report every imported lesson as "extra".
    known_classes = sorted(
        list(next_setup.get("classes") or []) + list((plan.get("missing_classes") or {}).keys()),
        key=len,
        reverse=True,
    )
    frequencies = deepcopy(next_setup.get("frequencies") or {})
    for item in next_assignments:
        section = str(item.get("className") or "")
        base = next((name for name in known_classes if section == name or section.startswith(f"{name} ")), None)
        if not base:
            continue
        row = frequencies.setdefault(base, {})
        if not row.get(item.get("subject")):
            row[item["subject"]] = int(item.get("periods") or 0)
    next_setup["frequencies"] = frequencies

    if auto_add_missing:
        existing_subjects = list(next_setup.get("subjects") or [])
        existing_subject_keys = {s.strip().lower() for s in existing_subjects if isinstance(s, str)}
        for subject in plan.get("missing_subjects") or []:
            if subject.strip().lower() not in existing_subject_keys:
                existing_subjects.append(subject)
                existing_subject_keys.add(subject.strip().lower())
        next_setup["subjects"] = existing_subjects

        existing_classes = list(next_setup.get("classes") or [])
        existing_class_lookup = {c.strip().lower(): c for c in existing_classes if isinstance(c, str)}
        sections = deepcopy(next_setup.get("sections") or {})
        class_periods = deepcopy(next_setup.get("classPeriods") or {})
        default_periods = max(1, int(next_setup.get("periods") or 6))

        for base_class, new_sections in (plan.get("missing_classes") or {}).items():
            canonical_class = existing_class_lookup.get(base_class.lower())
            if not canonical_class:
                canonical_class = base_class
                existing_classes.append(canonical_class)
                existing_class_lookup[base_class.lower()] = canonical_class
            current_sections = list(sections.get(canonical_class) or [])
            current_sec_keys = {s.strip().lower() for s in current_sections}
            for sec in new_sections or ["A"]:
                if sec.strip().lower() not in current_sec_keys:
                    current_sections.append(sec)
                    current_sec_keys.add(sec.strip().lower())
            sections[canonical_class] = current_sections or ["A"]
            if canonical_class not in class_periods:
                class_periods[canonical_class] = default_periods

        next_setup["classes"] = existing_classes
        next_setup["sections"] = sections
        next_setup["classPeriods"] = class_periods

    return next_setup


def generate_sample_csv(setup: dict | None = None) -> str:
    """Build a sample CSV template seeded with the school's classes and subjects."""
    setup = setup or {}
    classes = setup.get("classes") or ["Class 9", "Class 10"]
    sections = setup.get("sections") or {}
    subjects = setup.get("subjects") or ["English", "Mathematics", "Science"]

    first_class = classes[0]
    second_class = classes[1] if len(classes) > 1 else first_class
    first_class_sections = sections.get(first_class) or ["A"]
    first_sec = first_class_sections[0]
    second_sec = (
        first_class_sections[1]
        if second_class == first_class and len(first_class_sections) > 1
        else (sections.get(second_class) or ["A"])[0]
    )

    sub1 = subjects[0]
    sub2 = subjects[1] if len(subjects) > 1 else sub1
    sub3 = subjects[2] if len(subjects) > 2 else sub1

    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["name", "email", "subject", "class", "section", "periods"])
    writer.writerow(["Aarav Sharma", "aarav@school.edu", sub1, first_class, first_sec, 5])
    if (second_class, second_sec) != (first_class, first_sec):
        writer.writerow(["Aarav Sharma", "aarav@school.edu", sub1, second_class, second_sec, 4])
    writer.writerow(["Priya Rao", "priya@school.edu", sub2, first_class, first_sec, 5])
    writer.writerow(["Kabir Singh", "kabir@school.edu", sub3, second_class, second_sec, 4])
    return buf.getvalue()

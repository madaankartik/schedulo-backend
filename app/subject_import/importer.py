import csv
import io
import re
from copy import deepcopy

from app.services.csv_utils import cell_value, parse_csv_text, resolve_columns

HEADER_ALIASES = {
    "subject": "subject",
    "subjectname": "subject",
    "course": "subject",
    "name": "subject",
    "class": "class",
    "classname": "class",
    "grade": "class",
    "standard": "class",
    "std": "class",
    "periods": "periods",
    "periodsperweek": "periods",
    "weeklyperiods": "periods",
    "frequency": "periods",
    "count": "periods",
    "load": "periods",
}


def _class_capacity(
    class_name: str,
    *,
    days: int,
    default_periods: int,
    class_periods: dict,
) -> int:
    daily = max(1, int(class_periods.get(class_name) or default_periods))
    return days * daily


def _resolve_base_class(
    raw_class: str,
    existing_classes: list[str],
    class_lookup: dict[str, str],
) -> tuple[str, bool, bool]:
    """Return (resolved_class_name, is_missing, matched_from_section)."""
    cleaned = " ".join(raw_class.split())
    lowered = cleaned.lower()
    if lowered in class_lookup:
        return class_lookup[lowered], False, False

    compact = re.sub(r"\s+", "", lowered)
    for key, canonical in class_lookup.items():
        if re.sub(r"\s+", "", key) == compact:
            return canonical, False, False

    for canonical in sorted(existing_classes, key=len, reverse=True):
        if lowered.startswith(f"{canonical.lower()} "):
            return canonical, False, True

    return cleaned, True, False


def build_subject_import_plan(csv_text: str, setup: dict | None = None) -> dict:
    """Validate and group CSV rows into subjects and per-class weekly frequencies."""
    setup = setup or {}
    headers, data_rows = parse_csv_text(csv_text, empty_row_noun="subject")
    col_index = resolve_columns(
        headers,
        HEADER_ALIASES,
        required_key="subject",
        missing_message="Missing required 'subject' column in the CSV header.",
    )

    existing_subjects = list(setup.get("subjects") or [])
    existing_classes = list(setup.get("classes") or [])
    class_periods = setup.get("classPeriods") or {}
    days = max(1, int(setup.get("days") or 5))
    default_periods = max(1, int(setup.get("periods") or 6))

    existing_subject_lookup = {
        s.strip().lower(): s for s in existing_subjects if isinstance(s, str) and s.strip()
    }
    class_lookup = {
        c.strip().lower(): c for c in existing_classes if isinstance(c, str) and c.strip()
    }

    subject_map: dict[str, str] = {}
    frequencies: dict[str, dict[str, int]] = {}
    missing_classes: dict[str, str] = {}
    seen_pairs: set[tuple[str, str]] = set()
    errors: list[dict] = []
    warnings: list[dict] = []
    valid_rows = 0

    for offset, row in enumerate(data_rows):
        line_no = offset + 2
        raw_subject = " ".join(cell_value(row, col_index, "subject").split())
        raw_class = " ".join(cell_value(row, col_index, "class").split())
        raw_periods = cell_value(row, col_index, "periods")

        if not raw_subject:
            errors.append({"row": line_no, "message": f"Row {line_no}: Subject name is required."})
            continue

        subj_key = raw_subject.lower()
        canonical_subject = subject_map.get(subj_key) or existing_subject_lookup.get(subj_key) or raw_subject
        subject_map.setdefault(subj_key, canonical_subject)

        has_freq_fields = bool(raw_class or raw_periods)
        if not has_freq_fields:
            valid_rows += 1
            continue

        if not raw_class:
            errors.append({
                "row": line_no,
                "message": f'Row {line_no}: Class is required when periods per week is given for "{canonical_subject}".',
            })
            continue

        if not raw_periods:
            errors.append({
                "row": line_no,
                "message": f'Row {line_no}: Periods per week is required for "{canonical_subject}" in "{raw_class}".',
            })
            continue

        try:
            period_count = int(raw_periods)
        except ValueError:
            errors.append({
                "row": line_no,
                "message": f'Row {line_no}: Periods must be a whole number (got "{raw_periods}").',
            })
            continue

        if period_count < 0:
            errors.append({
                "row": line_no,
                "message": f"Row {line_no}: Periods cannot be negative (got {period_count}).",
            })
            continue

        if raw_class.lower() in {"all", "all classes"}:
            if not existing_classes:
                errors.append({
                    "row": line_no,
                    "message": f'Row {line_no}: Add at least one class before using "{raw_class}".',
                })
                continue
            target_classes = [(cls, False, False) for cls in existing_classes]
        else:
            target_classes = [_resolve_base_class(raw_class, existing_classes, class_lookup)]

        row_failed = False
        for target_class, is_missing, matched_section in target_classes:
            capacity = _class_capacity(
                target_class,
                days=days,
                default_periods=default_periods,
                class_periods=class_periods,
            )
            if period_count > capacity:
                errors.append({
                    "row": line_no,
                    "message": f"Row {line_no}: {period_count} periods exceeds {target_class} weekly capacity ({capacity}).",
                })
                row_failed = True
                break

            if matched_section:
                warnings.append({
                    "row": line_no,
                    "message": f'Row {line_no}: Mapped "{raw_class}" to grade "{target_class}" (subject frequency applies per grade).',
                })
            if is_missing:
                missing_classes.setdefault(target_class.lower(), target_class)

            pair_key = (target_class.lower(), subj_key)
            if pair_key in seen_pairs:
                warnings.append({
                    "row": line_no,
                    "message": f"Row {line_no}: Duplicate frequency for {canonical_subject} in {target_class}; updated to {period_count}/wk.",
                })
            seen_pairs.add(pair_key)
            frequencies.setdefault(target_class, {})[canonical_subject] = period_count

        if not row_failed:
            valid_rows += 1

    for class_name, subj_counts in frequencies.items():
        total = sum(subj_counts.values())
        capacity = _class_capacity(
            class_name,
            days=days,
            default_periods=default_periods,
            class_periods=class_periods,
        )
        if total > capacity:
            warnings.append({
                "row": 0,
                "message": f"{class_name} imported total ({total} periods/week) exceeds its weekly capacity ({capacity}).",
            })

    parsed_subjects = list(subject_map.values())
    new_subjects = sum(1 for key in subject_map if key not in existing_subject_lookup)
    allocation_count = sum(len(subj_map) for subj_map in frequencies.values())

    preview_items = []
    for subj in parsed_subjects:
        allocations = [
            {"className": cls, "periods": subj_map[subj]}
            for cls, subj_map in frequencies.items()
            if subj in subj_map
        ]
        preview_items.append({"subject": subj, "allocations": allocations})

    return {
        "subjects": parsed_subjects,
        "frequencies": frequencies,
        "preview_items": preview_items,
        "missing_classes": list(missing_classes.values()),
        "errors": errors,
        "warnings": warnings,
        "stats": {
            "total_rows": len(data_rows),
            "valid_rows": valid_rows,
            "subject_count": len(parsed_subjects),
            "new_subjects": new_subjects,
            "updated_subjects": len(parsed_subjects) - new_subjects,
            "allocation_count": allocation_count,
            "error_count": len(errors),
            "warning_count": len(warnings),
            "existing_subjects": len(existing_subjects),
        },
    }


def apply_subject_import_plan(
    setup: dict | None,
    plan: dict,
    *,
    mode: str = "merge",
    auto_add_missing: bool = True,
) -> dict:
    """Apply a validated subject import plan onto a school's setup dict."""
    next_setup = deepcopy(setup or {})
    imported_subjects = list(plan.get("subjects") or [])
    imported_frequencies = deepcopy(plan.get("frequencies") or {})

    if auto_add_missing:
        existing_classes = list(next_setup.get("classes") or [])
        class_lookup = {c.strip().lower(): c for c in existing_classes if isinstance(c, str)}
        sections = deepcopy(next_setup.get("sections") or {})
        class_periods = deepcopy(next_setup.get("classPeriods") or {})
        default_periods = max(1, int(next_setup.get("periods") or 6))

        for missing_cls in plan.get("missing_classes") or []:
            if missing_cls.strip().lower() not in class_lookup:
                existing_classes.append(missing_cls)
                class_lookup[missing_cls.strip().lower()] = missing_cls
                sections.setdefault(missing_cls, ["A"])
                class_periods.setdefault(missing_cls, default_periods)

        next_setup["classes"] = existing_classes
        next_setup["sections"] = sections
        next_setup["classPeriods"] = class_periods

    active_classes = set(next_setup.get("classes") or [])
    filtered_frequencies = {
        cls: subj_map
        for cls, subj_map in imported_frequencies.items()
        if auto_add_missing or cls in active_classes
    }

    if mode == "replace":
        next_subjects = imported_subjects
        next_frequencies = filtered_frequencies
    else:
        next_subjects = list(next_setup.get("subjects") or [])
        seen_subjects = {s.strip().lower() for s in next_subjects if isinstance(s, str)}
        for subj in imported_subjects:
            if subj.strip().lower() not in seen_subjects:
                next_subjects.append(subj)
                seen_subjects.add(subj.strip().lower())

        next_frequencies = deepcopy(next_setup.get("frequencies") or {})
        for cls, subj_map in filtered_frequencies.items():
            class_row = next_frequencies.setdefault(cls, {})
            for subj, count in subj_map.items():
                class_row[subj] = count

    next_setup["subjects"] = next_subjects
    next_setup["frequencies"] = next_frequencies
    return next_setup


def generate_sample_subjects_csv(setup: dict | None = None) -> str:
    """Build a sample subjects CSV template seeded with configured classes/subjects."""
    setup = setup or {}
    classes = list(setup.get("classes") or ["Class 9", "Class 10"])
    subjects = list(setup.get("subjects") or ["English", "Mathematics", "Science"])

    first_class = classes[0]
    second_class = classes[1] if len(classes) > 1 else None
    sub1 = subjects[0]
    sub2 = subjects[1] if len(subjects) > 1 else "Mathematics"
    sub3 = subjects[2] if len(subjects) > 2 else "Science"

    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["subject", "class", "periods"])
    writer.writerow([sub1, first_class, 5])
    writer.writerow([sub2, first_class, 6])
    writer.writerow([sub3, first_class, 5])
    if second_class and second_class != first_class:
        writer.writerow([sub1, second_class, 5])
        writer.writerow([sub2, second_class, 6])
    return buf.getvalue()

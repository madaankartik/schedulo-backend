import csv
import io
from copy import deepcopy

from app.services.csv_utils import cell_value, parse_csv_text, resolve_columns
from app.solver.scheduler import ROOM_TYPE_LABELS

ROOM_HEADERS = {
    "name": "name", "room": "name", "roomname": "name", "roomno": "name", "roomnumber": "name",
    "type": "type", "roomtype": "type", "kind": "type",
    "seats": "seats", "capacity": "seats", "strength": "seats", "seating": "seats",
}
SECTION_HEADERS = {
    "class": "class", "grade": "class", "standard": "class",
    "section": "section", "division": "section",
    "homeroom": "homeRoom", "room": "homeRoom", "classroom": "homeRoom", "roomname": "homeRoom",
    "students": "students", "strength": "students", "studentcount": "students", "noofstudents": "students",
}
TYPE_WORDS = {
    "classroom": "classroom", "class": "classroom", "room": "classroom", "class room": "classroom", "": "classroom",
    "science lab": "science_lab", "sciencelab": "science_lab", "lab": "science_lab", "laboratory": "science_lab",
    "science_lab": "science_lab", "physics lab": "science_lab", "chemistry lab": "science_lab", "biology lab": "science_lab",
    "computer lab": "computer_lab", "computerlab": "computer_lab", "computer_lab": "computer_lab", "ict lab": "computer_lab", "it lab": "computer_lab",
    "ground": "ground", "playground": "ground", "sports ground": "ground", "field": "ground", "court": "ground",
    "activity": "activity", "activity room": "activity", "music room": "activity", "art room": "activity",
    "library": "activity", "hall": "activity", "auditorium": "activity",
}


def _error(row: int, text: str) -> dict:
    return {"row": row, "message": f"Row {row}: {text}"}


def _number(raw: str):
    """Whole number from a cell, None when empty, and False when it is not a number."""
    if not raw:
        return None
    try:
        value = int(float(raw))
    except ValueError:
        return False
    return value if value >= 0 else False


def build_room_import_plan(csv_text: str, setup: dict | None = None) -> dict:
    setup = setup or {}
    headers, rows = parse_csv_text(csv_text, empty_row_noun="room")
    columns = resolve_columns(
        headers,
        ROOM_HEADERS,
        required_key="name",
        missing_message="Missing required 'name' column in the CSV header.",
    )
    existing = {str(room.get("name") or "").strip().lower() for room in setup.get("rooms") or []}
    rooms: dict[str, dict] = {}
    errors, warnings = [], []
    for offset, row in enumerate(rows):
        line = offset + 2
        name = " ".join(cell_value(row, columns, "name").split())
        if not name:
            errors.append(_error(line, "Room name is required."))
            continue
        raw_type = " ".join(cell_value(row, columns, "type").lower().split())
        room_type = TYPE_WORDS.get(raw_type)
        if room_type is None:
            errors.append(
                _error(line, f'Room type "{raw_type}" is not recognised. Use classroom, science lab, computer lab, ground or activity room.')
            )
            continue
        seats = _number(cell_value(row, columns, "seats"))
        if seats is False:
            errors.append(_error(line, f'Seats must be a whole number (got "{cell_value(row, columns, "seats")}").'))
            continue
        if name.lower() in rooms:
            warnings.append({"row": line, "message": f"Row {line}: {name} appears twice; the later row is used."})
        rooms[name.lower()] = {"name": name, "type": room_type, "capacity": seats or 0}

    new = sum(1 for key in rooms if key not in existing)
    return {
        "rooms": list(rooms.values()),
        "errors": errors,
        "warnings": warnings,
        "stats": {
            "total_rows": len(rows),
            "valid_rows": len(rows) - len(errors),
            "room_count": len(rooms),
            "new_rooms": new,
            "updated_rooms": len(rooms) - new,
            "special_rooms": sum(1 for room in rooms.values() if room["type"] != "classroom"),
            "error_count": len(errors),
            "warning_count": len(warnings),
            "existing_rooms": len(existing),
        },
    }


def apply_room_import_plan(setup: dict | None, plan: dict, *, mode: str = "merge") -> dict:
    next_setup = deepcopy(setup or {})
    incoming = deepcopy(plan.get("rooms") or [])
    if mode == "replace":
        rooms = incoming
    else:
        rooms = deepcopy(next_setup.get("rooms") or [])
        position = {str(room.get("name") or "").strip().lower(): index for index, room in enumerate(rooms)}
        for room in incoming:
            key = room["name"].lower()
            if key in position:
                rooms[position[key]] = room
            else:
                position[key] = len(rooms)
                rooms.append(room)
    next_setup["rooms"] = rooms
    # A home room that no longer exists is cleared so two sections never point at nothing.
    names = {room["name"] for room in rooms}
    info = deepcopy(next_setup.get("sectionInfo") or {})
    for section, details in info.items():
        if details.get("homeRoom") and details["homeRoom"] not in names:
            details["homeRoom"] = ""
    next_setup["sectionInfo"] = info
    return next_setup


def sample_rooms_csv(setup: dict | None = None) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["name", "type", "seats"])
    for row in (
        ["Room 1", "classroom", 40],
        ["Room 2", "classroom", 40],
        ["Science Lab", "science lab", 35],
        ["Computer Lab", "computer lab", 30],
        ["Sports Ground", "ground", ""],
    ):
        writer.writerow(row)
    return buffer.getvalue()


def _section_names(setup: dict) -> dict[str, str]:
    names = {}
    for class_name in setup.get("classes") or []:
        for section in (setup.get("sections") or {}).get(class_name) or ["A"]:
            full = f"{class_name} {section}"
            names[full.lower()] = full
    return names


def build_home_room_import_plan(csv_text: str, setup: dict | None = None) -> dict:
    setup = setup or {}
    headers, rows = parse_csv_text(csv_text, empty_row_noun="section")
    columns = resolve_columns(
        headers,
        SECTION_HEADERS,
        required_key="class",
        missing_message="Missing required 'class' column in the CSV header.",
    )
    known_sections = _section_names(setup)
    room_names = {str(room.get("name") or "").strip().lower(): room for room in setup.get("rooms") or []}
    current = setup.get("sectionInfo") or {}
    sections: dict[str, dict] = {}
    used_rooms: dict[str, str] = {}
    errors, warnings = [], []
    for offset, row in enumerate(rows):
        line = offset + 2
        class_name = " ".join(cell_value(row, columns, "class").split())
        section = " ".join(cell_value(row, columns, "section").split())
        if not class_name:
            errors.append(_error(line, "Class is required."))
            continue
        full = known_sections.get(f"{class_name} {section}".strip().lower()) or known_sections.get(class_name.lower())
        if not full and not section:
            full = known_sections.get(f"{class_name} a".lower())
        if not full:
            label = f"{class_name} {section}".strip()
            errors.append(_error(line, f'"{label}" is not a section of this school. Add it in the Classes step first.'))
            continue
        students = _number(cell_value(row, columns, "students"))
        if students is False:
            errors.append(_error(line, f'Students must be a whole number (got "{cell_value(row, columns, "students")}").'))
            continue
        raw_room = " ".join(cell_value(row, columns, "homeRoom").split())
        room = room_names.get(raw_room.lower()) if raw_room else None
        if raw_room and not room:
            errors.append(_error(line, f'Room "{raw_room}" is not in the room list. Import or add the room first.'))
            continue
        if room:
            if room.get("type", "classroom") != "classroom":
                warnings.append({"row": line, "message": f"Row {line}: {room['name']} is a {ROOM_TYPE_LABELS.get(room['type'], 'special room')}, not a classroom."})
            holder = used_rooms.get(room["name"])
            if holder and holder != full:
                errors.append(_error(line, f"{room['name']} is already the home room of {holder} in this file."))
                continue
            used_rooms[room["name"]] = full
            if students and room.get("capacity") and students > room["capacity"]:
                warnings.append({"row": line, "message": f"Row {line}: {full} has {students} students but {room['name']} seats {room['capacity']}."})
        entry = dict(current.get(full) or {})
        if room:
            entry["homeRoom"] = room["name"]
        if students is not None:
            entry["students"] = students
        sections[full] = entry

    # A room already used by a section that is not in this file is still a clash.
    for other, details in current.items():
        room_name = details.get("homeRoom")
        if room_name and other not in sections and used_rooms.get(room_name):
            warnings.append({"row": None, "message": f"{room_name} is also the home room of {other}; that section will be left without one."})

    return {
        "sections": [{"section": name, **details} for name, details in sections.items()],
        "errors": errors,
        "warnings": warnings,
        "stats": {
            "total_rows": len(rows),
            "valid_rows": len(rows) - len(errors),
            "section_count": len(sections),
            "with_room": sum(1 for details in sections.values() if details.get("homeRoom")),
            "with_students": sum(1 for details in sections.values() if details.get("students")),
            "missing_sections": len([name for name in known_sections.values() if name not in sections]),
            "error_count": len(errors),
            "warning_count": len(warnings),
        },
    }


def apply_home_room_import_plan(setup: dict | None, plan: dict, *, mode: str = "merge") -> dict:
    next_setup = deepcopy(setup or {})
    info = {} if mode == "replace" else deepcopy(next_setup.get("sectionInfo") or {})
    incoming = {row["section"]: {key: value for key, value in row.items() if key != "section"} for row in plan.get("sections") or []}
    taken = {details["homeRoom"] for details in incoming.values() if details.get("homeRoom")}
    for section, details in info.items():
        if section not in incoming and details.get("homeRoom") in taken:
            details["homeRoom"] = ""
    info.update(incoming)
    next_setup["sectionInfo"] = info
    return next_setup


def sample_home_rooms_csv(setup: dict | None = None) -> str:
    setup = setup or {}
    classrooms = [room["name"] for room in setup.get("rooms") or [] if room.get("type", "classroom") == "classroom"]
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["class", "section", "home_room", "students"])
    pairs = [
        (class_name, section)
        for class_name in setup.get("classes") or ["Class 6", "Class 7"]
        for section in (setup.get("sections") or {}).get(class_name) or ["A"]
    ]
    for index, (class_name, section) in enumerate(pairs):
        writer.writerow([class_name, section, classrooms[index] if index < len(classrooms) else f"Room {index + 1}", 40])
    return buffer.getvalue()

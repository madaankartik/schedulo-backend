import csv
import io
import re


def normalize_header_key(header: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (header or "").strip().lower())


def _guess_delimiter(text: str) -> str:
    """Excel saves "CSV" with semicolons in many regions, and some tools use tabs."""
    first_line = text.lstrip().splitlines()[0] if text.strip() else ""
    counts = {mark: 0 for mark in (",", ";", "\t")}
    in_quotes = False
    for char in first_line:
        if char == '"':
            in_quotes = not in_quotes
        elif char in counts and not in_quotes:
            counts[char] += 1
    best = max(counts, key=lambda mark: counts[mark])
    return best if counts[best] else ","


def parse_csv_text(csv_text: str, *, empty_row_noun: str = "data") -> tuple[list[str], list[list[str]]]:
    """Parse raw CSV text into header columns and non-empty data rows."""
    cleaned = (csv_text or "").lstrip("\ufeff")
    if not cleaned.strip():
        raise ValueError("The uploaded CSV file is empty.")

    reader = csv.reader(io.StringIO(cleaned, newline=""), delimiter=_guess_delimiter(cleaned))
    rows = [
        [cell.strip() for cell in row]
        for row in reader
        if any(cell.strip() for cell in row)
    ]
    if len(rows) < 2:
        raise ValueError(f"CSV must contain a header row and at least one {empty_row_noun} row.")
    return rows[0], rows[1:]


def resolve_columns(
    headers: list[str],
    aliases: dict[str, str],
    *,
    required_key: str,
    missing_message: str,
) -> dict[str, int]:
    col_index: dict[str, int] = {}
    for idx, header in enumerate(headers):
        canonical = aliases.get(normalize_header_key(header))
        if canonical and canonical not in col_index:
            col_index[canonical] = idx
    if required_key not in col_index:
        raise ValueError(missing_message)
    return col_index


def cell_value(row: list[str], col_index: dict[str, int], key: str) -> str:
    idx = col_index.get(key)
    if idx is None or idx >= len(row):
        return ""
    return row[idx].strip()

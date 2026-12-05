import csv
import io
from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from kahiye.callee.attributes import coerce_attributes
from kahiye.contracts.contacts import ContactAttributeDef, ContactUpsert, RowIssue
from kahiye.core.phone import normalise_phone

MAX_BYTES = 10 * 1024 * 1024
MAX_ROWS = 50_000
FIELDS = ("phone", "external_id", "name", "language", "timezone")
DUPLICATE = "This external_id already appears on an earlier row."
PHONE_HELP = "Not a phone number: use 10 digits or +91 followed by 10 digits."


class CsvInvalid(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def _records(data: bytes) -> list[list[str]]:
    if len(data) > MAX_BYTES:
        raise CsvInvalid("file_too_large", "The file is larger than 10 MB.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise CsvInvalid("csv_invalid", "The file is not UTF-8 text.") from None
    try:
        return list(csv.reader(io.StringIO(text, newline="")))
    except csv.Error as exc:
        raise CsvInvalid("csv_invalid", f"The file is not valid CSV: {exc}.") from None


def _columns(header: list[str], defs: Mapping[str, ContactAttributeDef]) -> tuple[dict[str, int], list[str]]:
    columns: dict[str, int] = {}
    ignored: list[str] = []
    for index, raw in enumerate(header):
        name = raw.strip().lower()
        if not name:
            continue
        if name in FIELDS or name in defs:
            if name in columns:
                raise CsvInvalid("csv_invalid", f"Column {name} appears more than once.")
            columns[name] = index
        elif name not in ignored:
            ignored.append(name)
    if "phone" not in columns:
        raise CsvInvalid("csv_invalid", "The header row needs a phone column.")
    return columns, ignored


def _parse_row(
    line: int, cells: dict[str, str], defs: Mapping[str, ContactAttributeDef]
) -> tuple[ContactUpsert | None, list[RowIssue]]:
    phone = normalise_phone(cells["phone"])
    if phone is None:
        return None, [RowIssue(row=line, code="phone_invalid", message=PHONE_HELP, field="phone")]
    payload: dict[str, Any] = {"phone": phone}
    payload |= {key: value or None for key, value in cells.items() if key in FIELDS and key != "phone"}
    dropped: list[str] = []
    attributes = {key: value for key, value in cells.items() if key in defs}
    if attributes:
        coerced = coerce_attributes({key: value for key, value in attributes.items() if value}, defs)
        dropped = coerced.dropped
        payload["attributes"] = {
            key: coerced.declared[key] if value else None
            for key, value in attributes.items()
            if not value or key in coerced.declared
        }
    try:
        row = ContactUpsert.model_validate(payload)
    except ValidationError as exc:
        fields = dict.fromkeys(str(error["loc"][0]) for error in exc.errors())
        return None, [
            RowIssue(row=line, code=f"{field}_invalid", message=f"The {field} value is not valid.", field=field)
            for field in fields
        ]
    return row, [
        RowIssue(row=line, code="attribute_dropped", message=f"{key} does not fit its declared type.", field=key)
        for key in dropped
    ]


def parse_csv(
    data: bytes, defs: Mapping[str, ContactAttributeDef]
) -> tuple[list[tuple[int, ContactUpsert]], list[RowIssue], list[str]]:
    records = _records(data)
    if not records:
        raise CsvInvalid("csv_invalid", "The file is empty.")
    columns, ignored = _columns(records[0], defs)
    data_rows = [(line, record) for line, record in enumerate(records[1:], 2) if any(cell.strip() for cell in record)]
    if len(data_rows) > MAX_ROWS:
        raise CsvInvalid("csv_invalid", f"The file has more than {MAX_ROWS} rows.")
    rows: list[tuple[int, ContactUpsert]] = []
    issues: list[RowIssue] = []
    external_ids: set[str] = set()
    for line, record in data_rows:
        cells = {name: record[index].strip() for name, index in columns.items() if index < len(record)}
        cells.setdefault("phone", "")
        row, row_issues = _parse_row(line, cells, defs)
        if row is not None and row.external_id is not None and row.external_id in external_ids:
            issue = RowIssue(row=line, code="duplicate_external_id", message=DUPLICATE, field="external_id")
            row, row_issues = None, [issue]
        issues += row_issues
        if row is not None:
            rows.append((line, row))
            if row.external_id is not None:
                external_ids.add(row.external_id)
    return rows, issues, ignored

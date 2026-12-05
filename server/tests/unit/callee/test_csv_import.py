import pytest

from kahiye.callee.csv_import import MAX_BYTES, MAX_ROWS, CsvInvalid, parse_csv
from kahiye.contracts.contacts import ContactAttributeDef

DEFS = {
    "plan": ContactAttributeDef(key="plan", type="enum", enum_values=["basic", "plus"], label="Plan"),
    "visits": ContactAttributeDef(key="visits", type="number", label="Visits"),
    "joined": ContactAttributeDef(key="joined", type="date", label="Joined"),
}


def codes(issues) -> list[tuple[int, str]]:
    return [(issue.row, issue.code) for issue in issues]


def test_spreadsheet_quirks_import_or_report():
    data = (
        "﻿phone,external_id,name,plan,visits,joined\r\n"
        "90000 00001,c-1,Asha Rao,plus,3,2026-01-31\r\n"
        "09000000012,c-2,Ravi,basic,,\r\n"
        "9.19E+11,c-3,Sci Note,basic,1,2026-01-01\r\n"
        "9000000013,c-4,Bad Visits,gold,many,31/01/2026\r\n"
        "\r\n"
    ).encode()
    rows, issues, ignored = parse_csv(data, DEFS)

    assert [(line, row.phone, row.external_id) for line, row in rows] == [
        (2, "+919000000001", "c-1"),
        (3, "+919000000012", "c-2"),
        (5, "+919000000013", "c-4"),
    ]
    first, second, fourth = (row for _, row in rows)
    assert first.name == "Asha Rao"
    assert first.attributes == {"plan": "plus", "visits": 3, "joined": "2026-01-31"}
    assert second.attributes == {"plan": "basic", "visits": None, "joined": None}
    assert fourth.attributes == {}
    assert codes(issues) == [
        (4, "phone_invalid"),
        (5, "attribute_dropped"),
        (5, "attribute_dropped"),
        (5, "attribute_dropped"),
    ]
    assert [issue.field for issue in issues] == ["phone", "plan", "visits", "joined"]
    assert ignored == []


def test_empty_cells_clear_and_missing_columns_keep():
    rows, issues, _ = parse_csv(b"phone,name,language\n9000000001,,hi-IN\n", DEFS)
    [(_, row)] = rows
    assert row.name is None and "name" in row.model_fields_set
    assert row.language == "hi-IN"
    assert "timezone" not in row.model_fields_set and "external_id" not in row.model_fields_set
    assert "attributes" not in row.model_fields_set
    assert issues == []


def test_bad_language_and_timezone_reject_the_row():
    data = b"phone,language,timezone\n9000000001,hindi,\n9000000002,,Mars/Base\n9000000003,hi-IN,Asia/Kolkata\n"
    rows, issues, _ = parse_csv(data, DEFS)
    assert [line for line, _ in rows] == [4]
    assert codes(issues) == [(2, "language_invalid"), (3, "timezone_invalid")]


def test_missing_phone_header_is_csv_invalid():
    with pytest.raises(CsvInvalid) as caught:
        parse_csv(b"mobile,name\n9000000001,Asha\n", DEFS)
    assert caught.value.code == "csv_invalid"
    with pytest.raises(CsvInvalid) as caught:
        parse_csv(b"", DEFS)
    assert caught.value.code == "csv_invalid"
    with pytest.raises(CsvInvalid) as caught:
        parse_csv(b"phone,name\n\xff\xfe\n", DEFS)
    assert caught.value.code == "csv_invalid"


def test_undeclared_columns_are_listed_once():
    data = b"phone,branch,plan,notes,branch\n9000000001,north,plus,x,y\n9000000002,south,basic,z,w\n"
    rows, issues, ignored = parse_csv(data, DEFS)
    assert ignored == ["branch", "notes"]
    assert [row.attributes for _, row in rows] == [{"plan": "plus"}, {"plan": "basic"}]
    assert issues == []


def test_duplicate_external_id_rejects_the_later_row():
    data = b"phone,external_id\n9000000001,c-1\n9000000002,c-1\n9000000003,\n9000000004,\n"
    rows, issues, _ = parse_csv(data, DEFS)
    assert [line for line, _ in rows] == [2, 4, 5]
    assert codes(issues) == [(3, "duplicate_external_id")]
    assert issues[0].field == "external_id"


def test_fifty_thousand_and_one_rows_is_refused():
    body = "phone\n" + "9000000001\n" * MAX_ROWS
    rows, _, _ = parse_csv(body.encode(), DEFS)
    assert len(rows) == MAX_ROWS
    with pytest.raises(CsvInvalid) as caught:
        parse_csv((body + "9000000002\n").encode(), DEFS)
    assert caught.value.code == "csv_invalid"


def test_oversize_file_is_refused():
    with pytest.raises(CsvInvalid) as caught:
        parse_csv(b"phone\n" + b"9" * MAX_BYTES, DEFS)
    assert caught.value.code == "file_too_large"


def test_control_characters_reject_only_their_row():
    data = b"phone,name,plan\n9000000001,Asha,plus\n9000000002,Nul\x00Name,basic\n9000000003,Ravi,basic\n"
    rows, issues, _ = parse_csv(data, DEFS)
    assert [line for line, _ in rows] == [2, 4]
    assert codes(issues) == [(3, "name_invalid")]


def test_quoted_multi_line_note_imports():
    notes = {"notes": ContactAttributeDef(key="notes", type="string", label="Notes")}
    data = b'phone,notes\r\n9000000001,"first line\r\nsecond line"\r\n'
    rows, issues, _ = parse_csv(data, notes)
    assert issues == [] and rows[0][1].attributes == {"notes": "first line\r\nsecond line"}

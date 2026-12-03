"""Path-free, offline internal footing-exception XLSX register.

The engine receives only an explicit allowlisted register plan. It never reads
or writes a binder or destination path, and no recipient PDF is changed.
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import re
from xml.etree import ElementTree
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.writer.excel import ExcelWriter


MAX_EXCEPTIONS = 1_000
MAX_FOLLOWUPS = 5_000
MAX_INPUT_BYTES = 512 * 1024
MAX_WORKBOOK_BYTES = 2 * 1024 * 1024
MAX_CELL_UNITS = 32_767
POLICY = "ledgerpdf-exception-register-v3-literal-text-fit-to-width"
HEADER_COLOR = "243B53"
EXCEPTION_WIDTHS = (24, 12, 18, 15, 18, 22, 65, 26, 24, 12, 18)
FOLLOWUP_WIDTHS = (24, 18, 26, 24, 12, 75)
FREEZE_PANE = "A2"
DATE_RE = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z\Z")
AMBIGUOUS_OOXML_ESCAPE = re.compile(r"_x[0-9a-fA-F]{4}_", re.IGNORECASE)
XML_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

EXCEPTION_HEADERS = (
    "Exception ID", "Status", "Source location", "Physical page", "Page label state",
    "Page label", "Recorded finding", "Recorded at (UTC)", "Recorded by", "Actor", "Follow-up count",
)
FOLLOWUP_HEADERS = (
    "Exception ID", "Follow-up number", "Recorded at (UTC)", "Recorded by", "Actor", "Follow-up",
)


def _keys(value, required: set[str], where: str) -> None:
    if not isinstance(value, dict) or set(value) != required:
        raise ValueError(f"{where} has missing or unsupported fields.")


def _literal(value, where: str, *, nullable: bool = False, nonblank: bool = False) -> str | None:
    if nullable and value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{where} must be literal text.")
    if nonblank and not value.strip():
        raise ValueError(f"{where} must contain text.")
    if len(value.encode("utf-16-le", errors="surrogatepass")) // 2 > MAX_CELL_UNITS:
        raise ValueError(f"{where} exceeds Excel's 32,767 UTF-16-unit cell limit.")
    if AMBIGUOUS_OOXML_ESCAPE.search(value):
        raise ValueError(f"{where} contains an ambiguous Excel _xHHHH_ escape sequence.")
    for char in value:
        code = ord(char)
        if (code < 32 and code not in (9, 10, 13)) or 0xD800 <= code <= 0xDFFF or \
                code > 0x10FFFF or code & 0xFFFF in (0xFFFE, 0xFFFF):
            raise ValueError(f"{where} contains a character XML/XLSX cannot preserve.")
    return value


def _timestamp(value, where: str) -> str:
    text = _literal(value, where)
    if not DATE_RE.fullmatch(text):
        raise ValueError(f"{where} must be a recorded UTC ISO timestamp ending Z.")
    try:
        parsed = datetime.fromisoformat(text[:-1] + "+00:00")
    except ValueError as exc:
        raise ValueError(f"{where} is not a valid UTC date and time.") from exc
    if parsed.utcoffset() != timezone.utc.utcoffset(parsed):
        raise ValueError(f"{where} must be UTC.")
    return text


def _plan(command: dict, *, workbook: bool) -> tuple[dict, bytes, int]:
    allowed = {"cmd", "register", "previewId"} if workbook else {"cmd", "register"}
    if set(command) != allowed:
        raise ValueError("The register command has missing or unsupported fields.")
    _keys(command.get("register"), {"exceptions"}, "Register")
    exceptions = command["register"]["exceptions"]
    if not isinstance(exceptions, list) or not 1 <= len(exceptions) <= MAX_EXCEPTIONS:
        raise ValueError("Register requires 1–1,000 saved exceptions.")
    # Reject oversized plans before checking characters or building worksheets.
    encoded = bytearray()
    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    try:
        for chunk in encoder.iterencode(command["register"]):
            remaining = MAX_INPUT_BYTES - len(encoded)
            if len(chunk) > remaining:
                raise ValueError("Register exceeds the 512 KiB complete-input limit.")
            fragment = chunk.encode("utf-8")
            if len(fragment) > remaining:
                raise ValueError("Register exceeds the 512 KiB complete-input limit.")
            encoded.extend(fragment)
    except UnicodeEncodeError as exc:
        raise ValueError("The register contains a character XML/XLSX cannot preserve.") from exc
    except (TypeError, RecursionError) as exc:
        raise ValueError("The register contains unsupported fields.") from exc
    seen = set()
    followup_count = 0
    for number, item in enumerate(exceptions, 1):
        where = f"Exception {number}"
        _keys(item, {"id", "location", "pageNumber", "pageLabel", "detail",
                     "created", "actor", "author", "followUps"}, where)
        identifier = _literal(item["id"], where + " ID", nonblank=True)
        if identifier in seen:
            raise ValueError("Register has duplicate stable exception IDs.")
        seen.add(identifier)
        location = item["location"]
        if location not in ("current", "removed", "unavailable"):
            raise ValueError(f"{where} has an unsupported source location.")
        page = item["pageNumber"]
        label = _literal(item["pageLabel"], where + " page label", nullable=True)
        if location == "unavailable":
            if page is not None or label is not None:
                raise ValueError(f"{where} cannot attach a page to an unavailable source.")
        elif type(page) is not int or not 1 <= page <= 999_999_999_999_999:
            raise ValueError(f"{where} requires a recorded physical page number.")
        _literal(item["detail"], where + " finding", nonblank=True)
        _timestamp(item["created"], where + " timestamp")
        if item["actor"] not in ("human", "agent"):
            raise ValueError(f"{where} has unsupported attribution.")
        _literal(item["author"], where + " recorded by", nullable=True)
        followups = item["followUps"]
        if not isinstance(followups, list):
            raise ValueError(f"{where} follow-ups must be a list.")
        followup_count += len(followups)
        if followup_count > MAX_FOLLOWUPS:
            raise ValueError("Register supports at most 5,000 saved follow-ups.")
        for followup_number, followup in enumerate(followups, 1):
            place = f"{where} follow-up {followup_number}"
            _keys(followup, {"reason", "by", "at", "actor"}, place)
            _literal(followup["reason"], place + " reason", nonblank=True)
            _literal(followup["by"], place + " recorded by", nonblank=True)
            _timestamp(followup["at"], place + " timestamp")
            if followup["actor"] not in ("human", "agent"):
                raise ValueError(f"{place} has unsupported attribution.")
    return command["register"], bytes(encoded), followup_count


def _token(encoded: bytes) -> str:
    policy = json.dumps([POLICY, openpyxl.__version__, EXCEPTION_HEADERS,
                         FOLLOWUP_HEADERS, EXCEPTION_WIDTHS, FOLLOWUP_WIDTHS,
                         HEADER_COLOR, FREEZE_PANE, "Aptos 11 bold white",
                         "landscape;filter;wrap;print-title-row;zip-1980"],
                        separators=(",", ":")).encode("utf-8")
    return sha256(policy + b"\x00" + encoded).hexdigest()


def _table_rows(register: dict) -> tuple[list[tuple], list[tuple]]:
    exceptions: list[tuple] = [EXCEPTION_HEADERS]
    followups: list[tuple] = [FOLLOWUP_HEADERS]
    for item in register["exceptions"]:
        label = item["pageLabel"]
        label_state = "Unavailable" if label is None else "Blank" if label == "" else "Saved"
        exceptions.append((item["id"], "Open", item["location"].capitalize(),
            item["pageNumber"], label_state, label, item["detail"], item["created"],
            item["author"], item["actor"].capitalize(), len(item["followUps"])))
        for number, followup in enumerate(item["followUps"], 1):
            followups.append((item["id"], number, followup["at"], followup["by"],
                              followup["actor"].capitalize(), followup["reason"]))
    return exceptions, followups


def _write_sheet(workbook, name: str, rows: list[tuple], widths: tuple[int, ...]) -> None:
    sheet = workbook.create_sheet(name)
    for number, row in enumerate(rows, 1):
        for index, value in enumerate(row, 1):
            cell = sheet.cell(number, index)
            if isinstance(value, str):
                # openpyxl otherwise promotes leading '=' to a live formula.
                cell.value = value
                cell.data_type = "s"
                if value.lstrip().startswith(("=", "+", "-", "@")):
                    cell.quotePrefix = True
            elif value is not None:
                cell.value = value
            cell.hyperlink = None
            cell.alignment = Alignment(vertical="top", wrap_text=True)
        if number == 1:
            for cell in sheet[number]:
                cell.font = Font(name="Aptos", size=11, bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor=HEADER_COLOR)
            sheet.row_dimensions[1].height = 30
    sheet.freeze_panes = FREEZE_PANE
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(rows[0]))}{len(rows)}"
    sheet.print_title_rows = "1:1"
    sheet.sheet_view.showGridLines = False
    sheet.page_setup.orientation = "landscape"
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    for index, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(index)].width = width


def _deterministic_zip(raw: bytes) -> bytes:
    output = BytesIO()
    with ZipFile(BytesIO(raw)) as source, ZipFile(output, "w", compression=ZIP_DEFLATED,
                                               compresslevel=6) as target:
        for name in source.namelist():
            info = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            info.create_system = 0
            target.writestr(info, source.read(name), compress_type=ZIP_DEFLATED, compresslevel=6)
    return output.getvalue()


def _read_xml_rows(document: bytes, sheet_name: str) -> list[tuple]:
    with ZipFile(BytesIO(document)) as archive:
        root = ElementTree.fromstring(archive.read(sheet_name))
    found = []
    for row in root.findall(f"{XML_NS}sheetData/{XML_NS}row"):
        values = []
        for cell in row.findall(f"{XML_NS}c"):
            address = cell.attrib.get("r", "")
            match = re.fullmatch(r"([A-Z]+)[1-9][0-9]*", address)
            if not match:
                raise ValueError("The register workbook has an invalid cell address.")
            column = 0
            for letter in match.group(1):
                column = column * 26 + ord(letter) - 64
            while len(values) < column:
                values.append(None)
            kind = cell.attrib.get("t")
            if kind == "inlineStr":
                text = cell.find(f"{XML_NS}is/{XML_NS}t")
                values[column - 1] = "" if text is None else text.text or ""
            elif kind in (None, "n"):
                number = cell.find(f"{XML_NS}v")
                values[column - 1] = None if number is None else int(number.text)
            else:
                raise ValueError("The register workbook contains a nonliteral cell.")
        found.append(tuple(values))
    return found


def _verify(document: bytes, expected: tuple[list[tuple], list[tuple]]) -> None:
    if len(document) > MAX_WORKBOOK_BYTES:
        raise ValueError("Register workbook exceeds the 2 MiB export limit.")
    with ZipFile(BytesIO(document)) as archive:
        names = archive.namelist()
        core = ElementTree.fromstring(archive.read("docProps/core.xml"))
        for field in ("created", "modified"):
            stamp = core.find("{http://purl.org/dc/terms/}" + field)
            if stamp is None or stamp.text != "1980-01-01T00:00:00Z":
                raise ValueError("The internal workbook metadata changed during serialization.")
        if (len(names) != len(set(names)) or any(
            "externallink" in name.lower() or "vba" in name.lower() or
            "embeddings" in name.lower() or name.endswith(".bin") for name in names)):
            raise ValueError("The register workbook contains unsupported active content.")
        for name in names:
            if name.endswith(".rels"):
                relation = archive.read(name)
                if b'TargetMode="External"' in relation or b"TargetMode='External'" in relation:
                    raise ValueError("The register workbook has an external relationship.")
        for name in ("xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml"):
            if b"<f" in archive.read(name) or b"<hyperlink" in archive.read(name):
                raise ValueError("The register workbook contains a formula or hyperlink.")
    for index, table in enumerate(expected, 1):
        actual = _read_xml_rows(document, f"xl/worksheets/sheet{index}.xml")
        if actual != table:
            raise ValueError("The register workbook did not preserve every literal cell.")
    reopened = openpyxl.load_workbook(BytesIO(document), read_only=True, data_only=False,
                                      keep_links=False)
    try:
        if reopened.sheetnames != ["Open exceptions", "Follow-ups"]:
            raise ValueError("The register workbook has unexpected worksheets.")
        for sheet, rows in zip(reopened.worksheets, expected):
            # openpyxl's reader normalizes an empty inline string to None;
            # the independent raw-XML comparison above preserves its exact
            # empty-string type and the explicit Blank label-state cell.
            normalized = [tuple(None if value == "" else value for value in row)
                          for row in rows]
            if list(sheet.values) != normalized:
                raise ValueError("The register workbook changed when reopened.")
    finally:
        reopened.close()


def exception_register_preview(command: dict) -> dict:
    register, encoded, followup_count = _plan(command, workbook=False)
    return {"previewId": _token(encoded), "exceptionCount": len(register["exceptions"]),
            "followUpCount": followup_count}


def exception_register_workbook(command: dict) -> dict:
    register, encoded, followup_count = _plan(command, workbook=True)
    token = _token(encoded)
    if command["previewId"] != token:
        raise ValueError("The register changed. Preview this exact register again.")
    workbook = openpyxl.Workbook()
    workbook.remove(workbook.active)
    workbook.properties.creator = "LedgerPDF"
    workbook.properties.title = "Internal footing exception register"
    workbook.properties.created = datetime(1980, 1, 1, tzinfo=timezone.utc)
    workbook.properties.modified = datetime(1980, 1, 1, tzinfo=timezone.utc)
    expected = _table_rows(register)
    _write_sheet(workbook, "Open exceptions", expected[0], EXCEPTION_WIDTHS)
    _write_sheet(workbook, "Follow-ups", expected[1], FOLLOWUP_WIDTHS)
    stream = BytesIO()
    # Workbook.save() replaces the modification time with the process clock.
    # The writer preserves the document properties selected above.
    with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
        ExcelWriter(workbook, archive).write_data()
    document = _deterministic_zip(stream.getvalue())
    _verify(document, expected)
    return {"previewId": token, "exceptionCount": len(register["exceptions"]),
            "followUpCount": followup_count,
            "workbookBase64": base64.b64encode(document).decode("ascii"),
            "workbookSha256": sha256(document).hexdigest()}

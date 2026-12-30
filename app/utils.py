"""Core utilities: Bangladesh phone validation, Bengali Unicode SMS segmentation,
timezone formatting (Asia/Dhaka), CSV/XLSX parsing, and safe sanitization."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import io
import json
import re
from typing import Any
from zoneinfo import ZoneInfo

DHAKA_TZ = ZoneInfo("Asia/Dhaka")

# Standard GSM-7 basic character set (each counts as 1 septet)
_GSM7_BASIC = set(
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞ\x1bÆæßÉ !\"#¤%&'()*+,-./"
    "0123456789:;<=>?¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿"
    "abcdefghijklmnopqrstuvwxyzäöñüà"
)
# GSM-7 extension table characters (each counts as 2 septets via escape 0x1B)
_GSM7_EXTENDED = set("^{}\\[~]|€\f")

# Valid Bangladesh mobile operator prefixes: 013, 014, 015, 016, 017, 018, 019
_BD_MOBILE_RE = re.compile(r"^8801[3-9]\d{8}$")

# Bengali digit translation table
_BN_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")

# Sensitive keys to strip before logging or storing provider responses
_SENSITIVE_KEYS = {"api_key", "apikey", "password", "secret", "token", "authorization", "cron_secret"}


def normalize_bd_mobile(raw: str | None) -> str | None:
    """Validate and normalize a Bangladesh mobile number to canonical `8801XXXXXXXXX`.

    Supported input formats:
    - 01XXXXXXXXX
    - 8801XXXXXXXXX
    - +8801XXXXXXXXX
    - Handles spaces, dashes, parentheses, and Bengali digits (০-৯).
    Returns None if invalid.
    """
    if not raw:
        return None
    cleaned = str(raw).strip().translate(_BN_DIGITS)
    # Remove formatting characters (spaces, hyphens, parentheses, dots)
    cleaned = re.sub(r"[\s\-().]+", "", cleaned)
    if cleaned.startswith("+"):
        cleaned = cleaned[1:]
    if cleaned.startswith("00880"):
        cleaned = cleaned[2:]

    if len(cleaned) == 11 and cleaned.startswith("01"):
        cleaned = "88" + cleaned
    elif len(cleaned) == 10 and cleaned.startswith("1"):
        # Sometimes Excel strips the leading zero from 01XXXXXXXXX!
        cleaned = "880" + cleaned

    if _BD_MOBILE_RE.match(cleaned):
        return cleaned
    return None


def format_bd_mobile_display(normalized: str | None) -> str:
    """Display `8801712345678` as `+880 1712-345678` for clean readability."""
    if not normalized:
        return ""
    if len(normalized) == 13 and normalized.startswith("8801"):
        return f"+{normalized[:3]} {normalized[3:7]}-{normalized[7:]}"
    return normalized


@dataclass
class SmsSegmentInfo:
    encoding: str  # "GSM-7" or "UNICODE"
    character_count: int  # User-facing Python character count
    unit_count: int  # Septets (GSM-7) or UTF-16 code units (UCS-2/Unicode)
    segments: int
    single_limit: int
    multipart_limit: int
    remaining_in_segment: int


def calculate_sms_segments(text: str) -> SmsSegmentInfo:
    """Accurately compute SMS encoding and segment count for Bengali/Unicode & GSM-7.

    Follows standard GSM 03.38 / UCS-2 telecom rules used by Bangladesh SMS gateways
    including Alpha SMS (sms.net.bd):
    - Pure GSM-7: 160 septets for 1 segment, 153 septets per part for multi-part.
    - Unicode (any Bengali/non-GSM char or emoji): 70 UTF-16 code units for 1 segment,
      67 UTF-16 code units per part for multi-part.
    """
    if not text:
        return SmsSegmentInfo(
            encoding="GSM-7",
            character_count=0,
            unit_count=0,
            segments=0,
            single_limit=160,
            multipart_limit=153,
            remaining_in_segment=160,
        )

    # Normalize CRLF -> LF for consistent counting
    normalized = text.replace("\r\n", "\n")
    char_count = len(normalized)

    is_unicode = False
    septets = 0
    for ch in normalized:
        if ch in _GSM7_BASIC:
            septets += 1
        elif ch in _GSM7_EXTENDED:
            septets += 2
        else:
            is_unicode = True
            break

    if is_unicode:
        # UCS-2 / UTF-16 code units (surrogate pairs count as 2 units)
        utf16_units = len(normalized.encode("utf-16-le")) // 2
        single_limit = 70
        multipart_limit = 67
        if utf16_units <= single_limit:
            segments = 1
            remaining = single_limit - utf16_units
        else:
            segments = (utf16_units + multipart_limit - 1) // multipart_limit
            remaining = (segments * multipart_limit) - utf16_units
        return SmsSegmentInfo(
            encoding="UNICODE",
            character_count=char_count,
            unit_count=utf16_units,
            segments=segments,
            single_limit=single_limit,
            multipart_limit=multipart_limit,
            remaining_in_segment=remaining,
        )

    single_limit = 160
    multipart_limit = 153
    if septets <= single_limit:
        segments = 1
        remaining = single_limit - septets
    else:
        segments = (septets + multipart_limit - 1) // multipart_limit
        remaining = (segments * multipart_limit) - septets
    return SmsSegmentInfo(
        encoding="GSM-7",
        character_count=char_count,
        unit_count=septets,
        segments=segments,
        single_limit=single_limit,
        multipart_limit=multipart_limit,
        remaining_in_segment=remaining,
    )


def utc_to_dhaka(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(DHAKA_TZ)


def format_dhaka(dt: datetime | None, fmt: str = "%d %b %Y, %I:%M %p") -> str:
    local = utc_to_dhaka(dt)
    if local is None:
        return "—"
    return local.strftime(fmt)


def parse_dhaka_local_to_utc(value: str | None) -> datetime | None:
    """Parse an HTML datetime-local string (`YYYY-MM-DDTHH:MM` or with seconds)
    interpreted in Asia/Dhaka into a UTC timezone-aware datetime."""
    if not value or not value.strip():
        return None
    raw = value.strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            naive = datetime.strptime(raw, fmt)
            return naive.replace(tzinfo=DHAKA_TZ).astimezone(timezone.utc)
        except ValueError:
            continue
    raise ValueError("Invalid date/time format. Use YYYY-MM-DD HH:MM (Asia/Dhaka).")


def sanitize_for_log(data: Any) -> Any:
    """Recursively redact sensitive fields before storing or logging API responses."""
    if isinstance(data, dict):
        cleaned = {}
        for k, v in data.items():
            if str(k).lower() in _SENSITIVE_KEYS:
                cleaned[k] = "[REDACTED]"
            else:
                cleaned[k] = sanitize_for_log(v)
        return cleaned
    if isinstance(data, list):
        return [sanitize_for_log(item) for item in data]
    if isinstance(data, str) and len(data) > 4000:
        return data[:4000] + "...[truncated]"
    return data


def safe_json_dumps(data: Any) -> str:
    return json.dumps(sanitize_for_log(data), ensure_ascii=False, default=str)


def csv_safe_cell(value: Any) -> str:
    """Prevent CSV formula injection in Excel/Sheets."""
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def parse_tabular_upload(filename: str, content: bytes) -> tuple[list[str], list[dict[str, str]]]:
    """Parse CSV or XLSX file bytes into (headers, list of row dicts)."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext == "csv":
        return _parse_csv(content)
    if ext == "xlsx":
        return _parse_xlsx(content)
    raise ValueError("Unsupported file format. Please upload a .csv or .xlsx file.")


def _parse_csv(content: bytes) -> tuple[list[str], list[dict[str, str]]]:
    text: str | None = None
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = content.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("Unable to decode CSV file encoding. Save as UTF-8 CSV.")

    reader = csv.reader(io.StringIO(text))
    rows = [r for r in reader if any(cell.strip() for cell in r)]
    if not rows:
        raise ValueError("The uploaded CSV file is empty.")

    raw_headers = [h.strip() or f"Column_{i + 1}" for i, h in enumerate(rows[0])]
    headers = _dedupe_headers(raw_headers)
    records: list[dict[str, str]] = []
    for row in rows[1:]:
        record = {
            headers[i]: (row[i].strip() if i < len(row) and row[i] is not None else "")
            for i in range(len(headers))
        }
        if any(record.values()):
            records.append(record)
    return headers, records


def _parse_xlsx(content: bytes) -> tuple[list[str], list[dict[str, str]]]:
    try:
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        try:
            ws = wb.active
            all_rows = list(ws.iter_rows(values_only=True))
        finally:
            wb.close()
    except ImportError:
        all_rows = _parse_xlsx_stdlib(content)

    non_empty = [
        [("" if cell is None else _format_excel_cell(cell)) for cell in row]
        for row in all_rows
        if row and any(cell is not None and str(cell).strip() != "" for cell in row)
    ]
    if not non_empty:
        raise ValueError("The uploaded Excel file is empty.")

    raw_headers = [h.strip() or f"Column_{i + 1}" for i, h in enumerate(non_empty[0])]
    headers = _dedupe_headers(raw_headers)
    records: list[dict[str, str]] = []
    for row in non_empty[1:]:
        record = {
            headers[i]: (row[i].strip() if i < len(row) else "")
            for i in range(len(headers))
        }
        if any(record.values()):
            records.append(record)
    return headers, records


def _parse_xlsx_stdlib(content: bytes) -> list[list[str]]:
    """Lightweight stdlib .xlsx reader fallback using zipfile + ElementTree."""
    import xml.etree.ElementTree as ET
    import zipfile

    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            shared_strings: list[str] = []
            if "xl/sharedStrings.xml" in zf.namelist():
                ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in ss_root.findall("m:si", ns):
                    text_parts = [t.text or "" for t in si.findall(".//m:t", ns)]
                    shared_strings.append("".join(text_parts))

            sheet_name = "xl/worksheets/sheet1.xml"
            if sheet_name not in zf.namelist():
                sheets = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
                if not sheets:
                    raise ValueError("No worksheet found inside .xlsx file.")
                sheet_name = sheets[0]

            root = ET.fromstring(zf.read(sheet_name))
            rows: list[list[str]] = []
            for row_el in root.findall(".//m:sheetData/m:row", ns):
                row_vals: dict[int, str] = {}
                max_col = -1
                for c in row_el.findall("m:c", ns):
                    ref = c.attrib.get("r", "")
                    col_letters = "".join(ch for ch in ref if ch.isalpha()).upper()
                    col_idx = 0
                    for ch in col_letters:
                        col_idx = col_idx * 26 + (ord(ch) - ord("A") + 1)
                    col_idx = max(0, col_idx - 1) if col_letters else (max_col + 1)
                    max_col = max(max_col, col_idx)

                    cell_type = c.attrib.get("t", "")
                    val_el = c.find("m:v", ns)
                    is_el = c.find("m:is", ns)
                    if cell_type == "s" and val_el is not None and val_el.text is not None:
                        idx = int(val_el.text)
                        row_vals[col_idx] = shared_strings[idx] if 0 <= idx < len(shared_strings) else ""
                    elif cell_type == "inlineStr" and is_el is not None:
                        row_vals[col_idx] = "".join(t.text or "" for t in is_el.findall(".//m:t", ns))
                    elif val_el is not None and val_el.text is not None:
                        row_vals[col_idx] = val_el.text
                    else:
                        row_vals[col_idx] = ""
                if max_col >= 0:
                    rows.append([row_vals.get(i, "") for i in range(max_col + 1)])
            return rows
    except zipfile.BadZipFile as exc:
        raise ValueError("Invalid .xlsx file. Please upload a valid Excel workbook.") from exc


def _format_excel_cell(cell: Any) -> str:
    # Avoid scientific notation or `.0` suffix on phone numbers stored as numbers in Excel
    if isinstance(cell, float):
        if cell.is_integer():
            return str(int(cell))
        return str(cell).strip()
    if isinstance(cell, int):
        return str(cell)
    return str(cell).strip()


def _dedupe_headers(headers: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    out: list[str] = []
    for h in headers:
        count = seen.get(h, 0)
        if count == 0:
            out.append(h)
        else:
            out.append(f"{h}_{count + 1}")
        seen[h] = count + 1
    return out


def guess_column_mapping(headers: list[str]) -> dict[str, str]:
    """Heuristically guess column mapping for CSV/Excel student uploads."""
    mapping = {"name": "", "mobile_number": "", "student_id": "", "group": ""}
    for h in headers:
        low = h.lower().replace("_", " ").replace("-", " ").strip()
        if not mapping["mobile_number"] and any(
            k in low for k in ("mobile", "phone", "cell", "number", "contact", "মোবাইল", "নম্বর")
        ):
            mapping["mobile_number"] = h
        elif not mapping["student_id"] and any(
            k in low for k in ("student id", "roll", "reg", "matric", "id")
        ):
            mapping["student_id"] = h
        elif not mapping["name"] and any(k in low for k in ("name", "student", "নাম")):
            mapping["name"] = h
        elif not mapping["group"] and any(
            k in low for k in ("group", "batch", "dept", "department", "class", "section", "গ্রুপ")
        ):
            mapping["group"] = h
    return mapping

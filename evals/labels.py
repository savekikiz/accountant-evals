"""The answer sheet: data-output/เฉลย.xlsx, one row per document, filled in by people."""

import hashlib
import os
import tempfile
import threading
from datetime import date, datetime
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from agent.schema import DOC_TYPES, FIELDS, NUMBERS, THAI

ROOT = Path(__file__).resolve().parent.parent
INPUT = ROOT / "data-input"
SHEET = ROOT / "data-output" / "เฉลย.xlsx"
SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".pdf"}
TYPE_THAI = {"tax_invoice": "ใบกำกับภาษี", "receipt": "ใบเสร็จ", "unknown": "อื่นๆ"}
SETS = {"dev": "ปรับปรุง", "test": "สอบปลายทาง"}
HEAD = ["ไฟล์", "สถานะ"] + [THAI[f] for f in FIELDS] + ["ช่องที่ยังไม่ยืนยัน", "ชุด", "กลุ่มเอกสารซ้ำ", "หมายเหตุ"]
DONE, TODO = "ยืนยันแล้ว", "รอกรอก"
LOCK = threading.RLock()


class LabelError(ValueError):
    pass


def documents():
    """{name: path}, named by the path below data-input so sub-folders work too."""
    return {p.relative_to(INPUT).as_posix(): p for p in sorted(INPUT.rglob("*"))
            if p.is_file() and p.suffix.lower() in SUFFIXES and not p.name.startswith(".")}


def blank():
    return {"confirmed": False, "values": {f: None for f in FIELDS}, "unconfirmed": [],
            "set": "dev", "group": "", "note": ""}


def parse(field, value):
    """A cell or form value as the scorer expects it. Raises LabelError in Thai."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    name = THAI[field]
    if field in NUMBERS:
        try:
            return round(float(str(value).replace(",", "")), 2)
        except ValueError:
            raise LabelError(f"ช่อง {name} ต้องเป็นตัวเลข") from None
    if field == "is_complete":
        if isinstance(value, bool):
            return value
        text = str(value).strip()
        if text in ("ใช่", "ไม่ใช่"):
            return text == "ใช่"
        raise LabelError(f"ช่อง {name} ต้องเป็น ใช่ หรือ ไม่ใช่")
    if field == "doc_type":
        text = str(value).strip()
        found = {**{v: k for k, v in TYPE_THAI.items()}, **{k: k for k in DOC_TYPES}}.get(text)
        if not found:
            raise LabelError(f"ช่อง {name} ต้องเป็น {', '.join(TYPE_THAI.values())}")
        return found
    if field == "doc_date":
        if isinstance(value, datetime):
            value = value.date()
        if isinstance(value, date):
            value = value.isoformat()
        try:
            d = date.fromisoformat(str(value).strip())
        except ValueError:
            raise LabelError(f"ช่อง {name} ต้องเป็นรูปแบบ 2025-12-31") from None
        if d.year > 2400:
            raise LabelError(f"ช่อง {name} ต้องเป็นปี ค.ศ.")
        return d.isoformat()
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    if field.endswith("tax_id"):
        text = "".join(c for c in text if c.isdigit())
        if len(text) != 13:
            raise LabelError(f"ช่อง {name} ต้องมี 13 หลัก")
    return text


def read():
    """({file: label}, [problems]). A bad row is reported and left out of scoring."""
    labels, problems = {}, []
    if not SHEET.exists():
        return labels, problems
    with LOCK:
        try:
            book = load_workbook(SHEET, data_only=True, read_only=True)
        except Exception as exc:
            raise LabelError("เปิดไฟล์ เฉลย.xlsx ไม่ได้ ไฟล์อาจเสีย") from exc
        rows = list(book.worksheets[0].iter_rows(values_only=True))
        book.close()
    if not rows or list(rows[0][:len(HEAD)]) != HEAD:
        raise LabelError("หัวตารางใน เฉลย.xlsx ถูกแก้ไข ให้ใช้หัวตารางเดิม")
    back = {THAI[f]: f for f in FIELDS}
    for number, row in enumerate(rows[1:], 2):
        cells = dict(zip(HEAD, row))
        name = cells["ไฟล์"]
        if not name:
            continue
        label = blank()
        label["confirmed"] = cells["สถานะ"] == DONE
        errors = []
        for f in FIELDS:
            try:
                label["values"][f] = parse(f, cells[THAI[f]])
            except LabelError as exc:
                errors.append(str(exc))
        if label["confirmed"]:
            errors += [f"ช่อง {THAI[f]} ยังว่าง" for f in ("doc_type", "is_complete")
                       if label["values"][f] is None]
        names = [x.strip() for x in str(cells["ช่องที่ยังไม่ยืนยัน"] or "").split(",") if x.strip()]
        errors += [f"ไม่รู้จักช่อง {x}" for x in names if x not in back]
        label["unconfirmed"] = [back[x] for x in names if x in back]
        label["set"] = "test" if cells["ชุด"] == SETS["test"] else "dev"
        label["group"] = str(cells["กลุ่มเอกสารซ้ำ"] or "")
        label["note"] = str(cells["หมายเหตุ"] or "")
        if name in labels:
            errors.append("มีชื่อไฟล์นี้ซ้ำหลายแถว")
        if errors:
            label["confirmed"] = False
            problems += [f"แถว {number} ({name}): {e}" for e in errors]
        labels[str(name)] = label
    return labels, problems


def write(labels):
    lock_file = SHEET.with_name("~$" + SHEET.name)
    if lock_file.exists():
        raise LabelError("เฉลย.xlsx เปิดอยู่ใน Excel ให้ปิดไฟล์ก่อนแล้วลองใหม่")
    book = Workbook()
    ws = book.active
    ws.title = "เฉลย"
    ws.append(HEAD)
    for name, x in sorted(labels.items()):
        v = dict(x["values"])
        v["doc_type"] = TYPE_THAI.get(v["doc_type"])
        v["is_complete"] = {True: "ใช่", False: "ไม่ใช่"}.get(v["is_complete"])
        ws.append([name, DONE if x["confirmed"] else TODO] + [v[f] for f in FIELDS]
                  + [", ".join(THAI[f] for f in x["unconfirmed"]), SETS[x["set"]], x["group"], x["note"]])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E5F")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    for i, title in enumerate(HEAD, 1):
        letter = ws.cell(1, i).column_letter
        ws.column_dimensions[letter].width = 30 if "ชื่อ" in title or title in ("ไฟล์", "หมายเหตุ") else 17
        field = FIELDS[i - 3] if 3 <= i < 3 + len(FIELDS) else None
        for row in range(2, ws.max_row + 201):
            cell = ws.cell(row, i)
            cell.number_format = "#,##0.00" if field in NUMBERS else "@"
            if isinstance(cell.value, str):
                cell.data_type = "s"            # text from a document must never run as a formula
    ws.freeze_panes = "B2"
    for title, options in (("สถานะ", [DONE, TODO]), (THAI["doc_type"], TYPE_THAI.values()),
                           (THAI["is_complete"], ["ใช่", "ไม่ใช่"]), ("ชุด", SETS.values())):
        rule = DataValidation(type="list", formula1='"' + ",".join(options) + '"', allow_blank=True)
        ws.add_data_validation(rule)
        letter = ws.cell(1, HEAD.index(title) + 1).column_letter
        rule.add(f"{letter}2:{letter}1000")
    SHEET.parent.mkdir(exist_ok=True)
    with LOCK:
        handle, temp = tempfile.mkstemp(suffix=".xlsx", dir=SHEET.parent)
        os.close(handle)
        try:
            book.save(temp)
            os.replace(temp, SHEET)
        finally:
            Path(temp).unlink(missing_ok=True)


def sync():
    """Adds a blank row for each new document. Existing rows are never changed or removed."""
    with LOCK:
        labels, problems = read()
        new = [n for n in documents() if n not in labels]
        if new and not problems:
            for n in new:
                labels[n] = blank()
            write(labels)
        else:
            for n in new:
                labels[n] = blank()
        return labels, problems


def save(name, values, unconfirmed, note, confirmed=True):
    with LOCK:
        labels, problems = read()
        others = [p for p in problems if f"({name})" not in p]
        if others:
            raise LabelError("เฉลย.xlsx มีแถวที่ต้องแก้ก่อน: " + others[0])
        label = labels.get(name) or blank()
        label["values"] = {f: parse(f, values.get(f)) for f in FIELDS}
        if confirmed:
            for f in ("doc_type", "is_complete"):
                if label["values"][f] is None:
                    raise LabelError(f"กรุณาเลือกช่อง {THAI[f]}")
        label.update(confirmed=confirmed, note=str(note or ""),
                     unconfirmed=[f for f in unconfirmed if f in FIELDS])
        labels[name] = label
        write(labels)


def version():
    return hashlib.sha256(SHEET.read_bytes()).hexdigest()[:8] if SHEET.exists() else "-"

"""Builds the result people read: a summary for the web page, report.md and report.xlsx."""

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from agent.schema import THAI

from . import labels as sheet
from . import run as runner
from .score import score, verdict

VERDICT = {
    "incomplete": ("ยังรันไม่ครบ", "ยังสรุปผลไม่ได้ กดรันต่อให้ครบก่อน"),
    "trial": ("ผลลอง", "ใช้ดูว่าระบบทำงานและรู้ค่าใช้จ่าย ยังไม่ใช้ตัดสินคุณภาพ"),
    "fail": ("ไม่ผ่าน", "ยังไม่ควรใช้งานจริง ดูจุดที่ผิดในตาราง"),
    "provisional": ("ผ่านเบื้องต้น", "ใช้งานได้โดยมีคนตรวจทุกใบ จำนวนเอกสารยังไม่พอรับรอง 98%"),
    "certified": ("ผ่านแบบรับรองได้", "ผ่านทุกข้อ และจำนวนเอกสารพอรับรอง 98%"),
}
OUTCOME = {"wrong": "ค่าผิด", "missed": "เว้นว่าง ทั้งที่มีข้อมูล", "fabricated": "ใส่ค่า ทั้งที่ไม่มีข้อมูล",
           "failed": "อ่านเอกสารไม่สำเร็จ"}
LEVEL = {"high": "สูง", "medium": "กลาง", "low": "ต่ำ", None: "-"}


def _graded(run_id):
    """Scores with today's answer sheet, so correcting an answer costs no model calls."""
    m = runner.meta(run_id)
    labels, _ = sheet.read()
    cases = [c for c in m["cases"] if labels.get(c, {}).get("confirmed")]
    rows = [r for r in runner.results(run_id) if r["case"] in cases]
    return m, labels, cases, rows


def _previous(run_id, m, cases, labels):
    """The last finished run of the same kind, scored on the documents both runs share."""
    for other in runner.listing():
        if other >= run_id:
            continue
        old = runner.meta(other)
        if old["kind"] != m["kind"] or old["status"] != "done":
            continue
        shared = set(cases) & set(old["cases"])
        if not shared:
            continue
        def rate(which):
            return score([r for r in runner.results(which) if r["case"] in shared], labels)["overall"]["rate"]
        return {"id": other, "documents": len(shared), "before": rate(other), "now": rate(run_id),
                "same_agent": (old["prompt"], old["model"]) == (m["prompt"], m["model"])}
    return None


def build(run_id):
    m, labels, cases, rows = _graded(run_id)
    s = score(rows, labels)
    expected = len(m["cases"]) * m["rounds"]
    done = len(runner.results(run_id))
    status = verdict(s, m["kind"], done >= expected and m["status"] == "done" and bool(rows))
    # Mistakes on the held-back set are counted but not shown, so nobody tunes the agent to them.
    shown = [i for i in s["misses"] if i["set"] != "test"]
    grouped = {}
    for i in shown:
        x = grouped.setdefault((i["case"], i["field"], i["outcome"], str(i["got"])), {
            "case": i["case"], "field": THAI[i["field"]], "outcome": OUTCOME[i["outcome"]],
            "got": i["got"], "want": i["want"], "level": LEVEL[i["level"]], "rounds": 0})
        x["rounds"] += 1
    s["misses"] = list(grouped.values())
    s["hidden_misses"] = sum(1 for i in score(rows, labels)["misses"] if i["set"] == "test")
    s["fields"] = {THAI[f]: v for f, v in s["fields"].items()}
    s["sets"] = {sheet.SETS[k]: v for k, v in s["sets"].items()}
    errors = [{"case": r["case"], "error": r["error"]} for r in rows if not r.get("doc")]
    return {
        "meta": m, "done": done, "expected": expected, "active": runner.is_active(run_id),
        "can_resume": bool(runner.todo(run_id)) and not runner.is_active(),
        "cost": sum(r.get("cost") or 0 for r in runner.attempts(run_id)),
        "documents": len(cases), "verdict": status, "title": VERDICT[status][0],
        "meaning": VERDICT[status][1], "score": s, "errors": errors,
        "previous": _previous(run_id, m, cases, labels) if m["kind"] == "full" and status != "incomplete" else None,
        "next": _next(status, s, m),
    }


def _next(status, s, m):
    tips = []
    if status == "incomplete":
        return ["กด \"รันต่อ\" ระบบจะทำเฉพาะใบที่ยังไม่สำเร็จ"]
    if s["confident_wrong"]:
        tips.append("เทียบยอดเงินและเลขภาษีที่ผิดทั้งที่มั่นใจ \"สูง\" กับเอกสารก่อน อาจผิดที่ agent หรือที่เฉลย")
    elif s["misses"]:
        tips.append("เปิดเอกสารของจุดที่ผิดในตาราง เทียบกับเฉลย ถ้าเฉลยผิดให้แก้ แล้วคะแนนจะคิดใหม่เองโดยไม่เสียเงิน")
    if m["kind"] == "trial":
        tips.append("ถ้าผลดูปกติ กด \"รันครบทุกใบ\"")
    elif s["documents"]["n"] < 149:
        tips.append(f"เพิ่มเอกสารทดสอบ ตอนนี้มี {s['documents']['n']} ใบที่ไม่ซ้ำ การรับรอง 98% ต้องใช้อย่างน้อย 149 ใบ")
    return tips


def pct(x):
    return "-" if x is None else f"{x * 100:.1f}%"


def write_files(run_id):
    r = build(run_id)
    s, m, path = r["score"], r["meta"], runner.folder(run_id)
    d = s["documents"]
    lines = [f"# ผลประเมิน: {r['title']}", "", r["meaning"], "",
             f"รอบ {m['id']} · {r['documents']} ใบ × {m['rounds']} รอบ · {m['model']} · prompt {m['prompt']} · ${r['cost']:.2f}", "",
             "## Confidence 3 ค่า",
             f"- ความแม่นยำ: ช่องที่ถูก {pct(s['overall']['rate'])} ({s['overall']['right']}/{s['overall']['n']}), เอกสารที่ถูกครบ {d['right']}/{d['n']} ใบ",
             f"- ความเชื่อถือได้ของคะแนน: เอกสารที่ถูกครบอย่างน้อย {pct(d['lower'])} ที่ความเชื่อมั่น 95%",
             f"- ความมั่นใจของ agent: เมื่อบอกว่า \"สูง\" ถูกจริง {pct(s['levels']['high']['rate'])}", "", "## เกณฑ์ผ่าน"]
    lines += [f"- {'ผ่าน' if g['ok'] else 'ไม่ผ่าน'}: {g['name']} (ได้ {pct(g['value']) if g['percent'] else g['value']})" for g in s["gates"]]
    lines += ["", "## จุดที่ผิดหนักสุด"]
    lines += [f"- {x['case']} {x['field']}: {x['outcome']} (agent {x['got']}, เฉลย {x['want']}, มั่นใจ {x['level']})" for x in s["misses"][:3]] or ["- ไม่มี"]
    lines += ["", "## ควรทำต่อ"] + [f"- {t}" for t in r["next"]]
    (path / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    book = Workbook()
    first = book.active
    first.title = "สรุป"
    rows = [["ผล", r["title"]], ["ความหมาย", r["meaning"]], ["รอบ", m["id"]], ["โมเดล", m["model"]],
            ["เอกสาร", r["documents"]], ["ค่าใช้จ่าย (USD)", round(r["cost"], 4)],
            ["ช่องที่ถูก", pct(s["overall"]["rate"])], ["เอกสารที่ถูกครบ", f"{d['right']}/{d['n']}"],
            ["ขอบล่างที่ความเชื่อมั่น 95%", pct(d["lower"])],
            ["มั่นใจ \"สูง\" แล้วถูกจริง", pct(s["levels"]["high"]["rate"])],
            ["ช่องที่ต้องให้คนตรวจ", pct(s["review_rate"])]]
    rows += [[("ผ่าน: " if g["ok"] else "ไม่ผ่าน: ") + g["name"], pct(g["value"]) if g["percent"] else g["value"]] for g in s["gates"]]
    _table(first, ["รายการ", "ค่า"], rows)
    _table(book.create_sheet("รายช่อง"), ["ช่อง", "ถูก", "นับทั้งหมด", "%"],
           [[f, v["right"], v["n"], pct(v["rate"])] for f, v in s["fields"].items()])
    _table(book.create_sheet("จุดที่ผิด"), ["เอกสาร", "ช่อง", "ผิดแบบ", "agent ตอบ", "เฉลย", "ความมั่นใจ", "จำนวนรอบ"],
           [[x["case"], x["field"], x["outcome"], x["got"], x["want"], x["level"], x["rounds"]] for x in s["misses"]])
    _table(book.create_sheet("ระดับความมั่นใจ"), ["ระดับ", "ถูก", "ทั้งหมด", "%"],
           [[LEVEL[k], v["right"], v["n"], pct(v["rate"])] for k, v in s["levels"].items()])
    book.save(path / "report.xlsx")
    return path / "report.xlsx"


def _table(ws, head, rows):
    ws.append(head)
    for row in rows:
        ws.append(row)
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E5F")
    for column in ws.columns:
        ws.column_dimensions[column[0].column_letter].width = min(48, max(len(str(c.value or "")) for c in column) + 4)
        for cell in column:
            if isinstance(cell.value, str):
                cell.data_type = "s"
    ws.freeze_panes = "A2"

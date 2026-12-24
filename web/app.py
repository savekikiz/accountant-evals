"""The local web page. It listens on this computer only."""

import re
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agent import extract as agent                              # noqa: E402
from agent.schema import CRITICAL, FIELDS, NUMBERS, THAI        # noqa: E402
from evals import labels as sheet, report, run as runner        # noqa: E402

PORT = 8765
MAX_FILE = 20 * 1024 * 1024
SIGNATURES = {".jpg": b"\xff\xd8\xff", ".jpeg": b"\xff\xd8\xff", ".png": b"\x89PNG", ".pdf": b"%PDF", ".webp": b"RIFF"}
app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024


@app.before_request
def only_this_page():
    # Stops other websites open in the same browser from reaching customer documents.
    if request.host.split(":")[0] not in ("127.0.0.1", "localhost"):
        abort(403)
    if request.method != "GET" and request.headers.get("X-Evals") != "1":
        abort(403)


@app.after_request
def private(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    return response


@app.errorhandler(sheet.LabelError)
@app.errorhandler(runner.RunError)
def explain(error):
    return jsonify(error=str(error)), 400


@app.errorhandler(413)
def too_big(_):
    return jsonify(error="ไฟล์รวมกันใหญ่เกิน 200 MB ให้แบ่งส่ง"), 413


@app.get("/")
def home():
    return send_file(Path(__file__).with_name("index.html"))


@app.get("/api/state")
def state():
    labels, problems = sheet.sync()
    files = sheet.documents()
    docs = [{"name": n, "confirmed": labels[n]["confirmed"], "set": sheet.SETS[labels[n]["set"]],
             "pdf": n.lower().endswith(".pdf"), "values": labels[n]["values"],
             "unconfirmed": labels[n]["unconfirmed"], "note": labels[n]["note"]} for n in files]
    runs = [runner.meta(r) for r in runner.listing()[:20]]
    return jsonify(
        engine={"api": "Claude API", "cli": "บัญชี Claude ในเครื่องนี้"}.get(agent.engine()), model=agent.MODEL,
        documents=docs, problems=problems, missing=[n for n in labels if n not in files],
        fields=[{"key": f, "name": THAI[f], "number": f in NUMBERS, "critical": f in CRITICAL} for f in FIELDS],
        types=sheet.TYPE_THAI, runs=[{"id": m["id"], "kind": runner.KINDS[m["kind"]], "status": m["status"]} for m in runs],
        active=next((m["id"] for m in runs if runner.is_active(m["id"])), None))


@app.post("/api/upload")
def upload():
    added, rejected = [], []
    sheet.INPUT.mkdir(exist_ok=True)
    for item in request.files.getlist("files"):
        original = re.split(r"[/\\]", item.filename or "")[-1]
        stem, suffix = Path(original).stem, Path(original).suffix.lower()
        data = item.read(MAX_FILE + 1)
        if suffix not in SIGNATURES:
            rejected.append(f"{original}: รองรับเฉพาะ JPG, PNG, WEBP, PDF")
        elif len(data) > MAX_FILE:
            rejected.append(f"{original}: ไฟล์ใหญ่เกิน 20 MB")
        elif not data.startswith(SIGNATURES[suffix]):
            rejected.append(f"{original}: ไฟล์เสีย หรือนามสกุลไม่ตรงกับชนิดไฟล์")
        elif same := next((n for n, p in sheet.documents().items()
                           if p.stat().st_size == len(data) and p.read_bytes() == data), None):
            rejected.append(f"{original}: มีไฟล์นี้แล้วในชื่อ {same}")
        else:
            stem = re.sub(r"[^\w\u0e00-\u0e7f .()-]", "_", stem).strip(" .") or "document"
            target, n = sheet.INPUT / f"{stem}{suffix}", 2
            while target.exists():
                target, n = sheet.INPUT / f"{stem}-{n}{suffix}", n + 1
            target.write_bytes(data)
            added.append(target.name)
    sheet.sync()
    return jsonify(added=added, rejected=rejected)


@app.get("/api/document")
def document():
    path = sheet.documents().get(request.args.get("name", ""))     # listed files only, never a raw path
    return send_file(path) if path else abort(404)


@app.post("/api/label")
def label():
    body = request.get_json()
    if body.get("name") not in sheet.documents():
        raise sheet.LabelError("ไม่พบเอกสารนี้")
    sheet.save(body["name"], body.get("values") or {}, body.get("unconfirmed") or [], body.get("note"))
    return jsonify(ok=True)


@app.get("/api/estimate")
def estimate():
    return jsonify(runner.estimate(request.args.get("kind")))


@app.post("/api/run")
def run():
    body = request.get_json()
    current = runner.estimate(body.get("kind"))
    if body.get("limit") != current["limit"]:
        raise runner.RunError("จำนวนเอกสารเปลี่ยนไป กรุณากดใหม่เพื่อดูค่าใช้จ่ายล่าสุด")
    return jsonify(id=runner.start(body["kind"], current["limit"]))


@app.post("/api/run/<run_id>/<action>")
def control(run_id, action):
    {"stop": runner.stop, "resume": runner.resume}.get(action, lambda _: abort(404))(run_id)
    return jsonify(ok=True)


@app.get("/api/run/<run_id>")
def result(run_id):
    return jsonify(report.build(run_id))


@app.get("/api/run/<run_id>/report.xlsx")
def excel(run_id):
    return send_file(report.write_files(run_id), as_attachment=True, download_name=f"ผลประเมิน-{run_id}.xlsx")


@app.post("/api/open-sheet")
def open_sheet():
    sheet.sync()
    opener = {"darwin": ["open"], "win32": ["cmd", "/c", "start", ""]}.get(sys.platform, ["xdg-open"])
    subprocess.Popen([*opener, str(sheet.SHEET)])
    return jsonify(ok=True)


if __name__ == "__main__":
    runner.recover()
    if "--no-browser" not in sys.argv:
        threading.Timer(1, webbrowser.open, [f"http://127.0.0.1:{PORT}"]).start()
    print(f"เปิดใช้งานแล้วที่ http://127.0.0.1:{PORT}  ปิดหน้าต่างนี้เมื่อเลิกใช้")
    app.run("127.0.0.1", PORT, threaded=True)

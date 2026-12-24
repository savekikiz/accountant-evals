"""Runs the agent over the documents and keeps every reply in runs/<time>/results.jsonl."""

import json
import re
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime

from agent import extract as agent

from . import labels as sheet

RUNS = sheet.ROOT / "runs"
WORKERS = 3
ROUNDS = 3
KINDS = {"trial": "ลอง 3 ใบ", "full": "รันครบทุกใบ"}
_lock = threading.Lock()
_active = {}                    # run id -> threading.Event that asks it to stop


class RunError(RuntimeError):
    pass


def folder(run_id):
    if not re.fullmatch(r"\d{8}-\d{6}", run_id or ""):
        raise RunError("ไม่พบรอบทดสอบนี้")
    path = RUNS / run_id
    if not (path / "meta.json").exists():
        raise RunError("ไม่พบรอบทดสอบนี้")
    return path


def meta(run_id):
    return json.loads((folder(run_id) / "meta.json").read_text(encoding="utf-8"))


def _save_meta(path, data):
    temp = path / "meta.tmp"
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    temp.replace(path / "meta.json")


def attempts(run_id):
    path = folder(run_id) / "results.jsonl"
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue                    # half-written line after a power cut; that call is run again
    return rows


def results(run_id):
    """The latest attempt for each document and round."""
    return list({(r["case"], r["rep"]): r for r in attempts(run_id)}.values())


def listing():
    return sorted((p.name for p in RUNS.iterdir() if (p / "meta.json").exists()), reverse=True) \
        if RUNS.exists() else []


def ready_cases():
    labels, _ = sheet.sync()
    files = sheet.documents()
    return {n: x for n, x in labels.items() if x["confirmed"] and n in files}


def plan(kind):
    cases = ready_cases()
    if not cases:
        raise RunError("ยังไม่มีเอกสารที่ยืนยันเฉลยแล้ว")
    if kind == "trial":
        dev = [n for n, x in sorted(cases.items()) if x["set"] == "dev"]
        if not dev:
            raise RunError("ยังไม่มีเอกสารในชุดปรับปรุงสำหรับการลอง")
        return dev[:3], 1
    if kind == "full":
        return sorted(cases), ROUNDS
    raise RunError("ไม่รู้จักชนิดการรัน")


def cost_per_call():
    """Average of the latest calls made with today's model, engine and prompt."""
    now = (agent.MODEL, agent.engine(), agent.prompt_version())
    costs = []
    for run_id in listing()[:10]:
        m = meta(run_id)
        if (m["model"], m["engine"], m["prompt"]) == now:
            costs += [r["cost"] for r in attempts(run_id) if r.get("doc") and r.get("cost")]
    return sum(costs) / len(costs) if costs else None


def estimate(kind):
    cases, rounds = plan(kind)
    each = cost_per_call()
    calls = len(cases) * rounds
    return {"kind": kind, "documents": len(cases), "rounds": rounds, "calls": calls,
            "usd": each * calls if each else None,
            "limit": round(max(each * calls * 1.5, 0.5), 2) if each else calls * agent.MAX_USD_PER_DOC}


def start(kind, limit):
    if agent.engine() is None:
        raise RunError("ยังไม่ได้เชื่อมต่อ Claude ดูวิธีตั้งค่าใน README.md")
    cases, rounds = plan(kind)
    if kind == "full" and cost_per_call() is None:
        raise RunError("ให้กด \"ลอง 3 ใบ\" ก่อน เพื่อให้รู้ค่าใช้จ่ายจริง")
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    with _lock:
        if _active:
            raise RunError("มีรอบที่กำลังรันอยู่")
        path = RUNS / run_id
        path.mkdir(parents=True)
        _save_meta(path, {"id": run_id, "kind": kind, "cases": cases, "rounds": rounds,
                          "model": agent.MODEL, "engine": agent.engine(),
                          "prompt": agent.prompt_version(), "labels": sheet.version(),
                          "limit": limit, "status": "running", "message": ""})
        (path / "prompt.md").write_text(agent.PROMPT_FILE.read_text(encoding="utf-8"), encoding="utf-8")
        _launch(run_id)
    return run_id


def resume(run_id):
    m = meta(run_id)
    if (m["prompt"], m["model"]) != (agent.prompt_version(), agent.MODEL):
        raise RunError("agent เปลี่ยนไปแล้วตั้งแต่รอบนั้น ให้เริ่มรอบใหม่")
    if not todo(run_id):
        raise RunError("รอบนี้รันครบแล้ว")
    with _lock:
        if _active:
            raise RunError("มีรอบที่กำลังรันอยู่")
        # The old limit is already used up in part, so allow for what is left.
        spent = sum(r.get("cost") or 0 for r in attempts(run_id))
        m["limit"] = max(m["limit"], round(spent + len(todo(run_id)) * agent.MAX_USD_PER_DOC, 2))
        m.update(status="running", message="", engine=agent.engine())
        _save_meta(folder(run_id), m)
        _launch(run_id)


def _launch(run_id):
    _active[run_id] = threading.Event()
    threading.Thread(target=_work, args=(run_id,), daemon=True).start()


def stop(run_id):
    if run_id in _active:
        _active[run_id].set()


def is_active(run_id=None):
    return run_id in _active if run_id else bool(_active)


def todo(run_id):
    m = meta(run_id)
    done = {(r["case"], r["rep"]) for r in results(run_id) if r.get("doc")}
    return [(c, rep) for rep in range(1, m["rounds"] + 1) for c in m["cases"] if (c, rep) not in done]


def _call(case, rep):
    row = {"case": case, "rep": rep, "at": datetime.now().isoformat(timespec="seconds")}
    try:
        path = sheet.documents().get(case)
        if path is None:
            raise agent.ExtractError("ไม่พบไฟล์เอกสารแล้ว")
        return {**row, **agent.extract(path)}, False
    except agent.ExtractError as exc:
        return {**row, "doc": None, "cost": exc.cost, "error": str(exc)}, exc.fatal
    except Exception as exc:                    # one bad file must not end the run
        return {**row, "doc": None, "cost": 0, "error": f"อ่านไฟล์ไม่ได้ ({type(exc).__name__})"}, False


def _work(run_id):
    path, stop_event, message = folder(run_id), _active[run_id], ""
    try:
        m = meta(run_id)
        queue = todo(run_id)
        spent = sum(r.get("cost") or 0 for r in attempts(run_id))
        with ThreadPoolExecutor(WORKERS) as pool, open(path / "results.jsonl", "a", encoding="utf-8") as out:
            running = set()
            while queue or running:
                if stop_event.is_set() and not message:
                    message = "หยุดโดยผู้ใช้"
                if spent >= m["limit"] and queue and not message:
                    message = f"หยุดเพราะถึงเพดานค่าใช้จ่าย ${m['limit']:.2f}"
                if message:
                    queue = []
                while queue and len(running) < WORKERS:
                    running.add(pool.submit(_call, *queue.pop(0)))
                if not running:
                    break
                finished, running = wait(running, return_when=FIRST_COMPLETED)
                for future in finished:
                    row, fatal = future.result()
                    spent += row.get("cost") or 0
                    out.write(json.dumps(row, ensure_ascii=False) + "\n")
                    out.flush()
                    if fatal and not message:
                        message = row["error"]
        left = len(todo(run_id))
        m.update(status="stopped" if message else "done",
                 message=message or (f"อ่านไม่สำเร็จ {left} ครั้ง กดรันต่อเพื่อลองใหม่ได้" if left else ""))
        _save_meta(path, m)
        from . import report
        report.write_files(run_id)
    except Exception as exc:
        m = meta(run_id)
        m.update(status="stopped", message=f"ระบบขัดข้อง: {type(exc).__name__}: {exc}")
        _save_meta(path, m)
    finally:
        _active.pop(run_id, None)


def recover():
    """After the program was closed mid-run, mark that run as stopped so it can be resumed."""
    for run_id in listing():
        m = meta(run_id)
        if m["status"] == "running" and run_id not in _active:
            m.update(status="stopped", message="โปรแกรมถูกปิดระหว่างรัน กดรันต่อได้")
            _save_meta(folder(run_id), m)

"""Uses made-up documents only. No model is called and no customer file is opened."""


import json
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from agent import extract as agent
from agent.confidence import rate, tax_id_ok
from agent.schema import CRITICAL, FIELDS
from evals import labels as sheet, report, run as runner
from evals.score import compare, lower_bound, normalise_name, score, verdict
from web.app import app

ID_A = "1234567890121"


def tax_id(first12):
    return next(first12 + str(d) for d in range(10) if tax_id_ok(first12 + str(d)))


GOOD = {"doc_type": "tax_invoice", "doc_no": "IV-001", "doc_date": "2025-07-01",
        "vendor_name": "บริษัท ตัวอย่างการค้า จำกัด", "vendor_tax_id": tax_id("123456789012"),
        "buyer_name": "บริษัท ทดสอบ จำกัด", "buyer_tax_id": tax_id("010550000000"),
        "subtotal": 1200.0, "vatable_base": 1000.0, "vat_amount": 70.0, "total": 1270.0,
        "wht_amount": None, "is_complete": True}


def answer(**changes):
    return {**GOOD, "certainty": {f: "clear" for f in FIELDS}, "review_note": "", **changes}


def label(**kw):
    return {**sheet.blank(), "confirmed": True, "values": dict(GOOD), **kw}


def grade(*docs, labels=None):
    rows = [{"case": "a", "rep": i + 1, "doc": d} for i, d in enumerate(docs)]
    return score(rows, labels or {"a": label()})


def test_a_perfect_answer_passes_every_gate():
    s = grade(answer())
    assert s["overall"]["rate"] == 1 and all(g["ok"] for g in s["gates"]) and not s["misses"]


@pytest.mark.parametrize("field,bad,outcome", [
    ("total", 1270.02, "wrong"), ("total", None, "missed"), ("vat_amount", 0, "wrong"),
    ("vendor_tax_id", tax_id("999999999999"), "wrong"), ("doc_no", "IV-01", "wrong"),
    ("doc_date", "2568-07-01", "wrong"), ("vendor_name", "บริษัท อื่น จำกัด", "wrong"),
    ("is_complete", False, "wrong"), ("doc_type", "receipt", "wrong")])
def test_each_planted_mistake_is_caught(field, bad, outcome):
    s = grade(answer(**{field: bad}))
    assert [(m["field"], m["outcome"]) for m in s["misses"]] == [(field, outcome)]
    assert s["documents"]["right"] == 0


def test_blank_and_zero_are_different_and_blanks_do_not_raise_accuracy():
    assert compare("vat_amount", 0, None) == "fabricated"
    assert compare("vat_amount", None, 0) == "missed"
    assert compare("vat_amount", 0, 0) == "right"
    empty = label(values={**GOOD, "buyer_name": None})
    s = grade(answer(buyer_name=None), labels={"a": empty})
    assert s["blank_ok"] == 1 and s["fields"]["buyer_name"]["n"] == 0


def test_names_ignore_legal_form_but_not_different_companies():
    assert normalise_name("บริษัท สมมติ ค้าปลีก จำกัด (มหาชน) สาขา 12") == normalise_name("สมมติ ค้าปลีก")
    assert normalise_name("ABC Co., Ltd.") == normalise_name("abc")
    assert normalise_name("นำชัย") != normalise_name("นาชัย")
    assert compare("vendor_name", "สมมติ", "สมมติ ค้าปลีก") == "wrong"


def test_confidence_needs_the_arithmetic_to_agree():
    assert {rate(answer())[f] for f in CRITICAL} == {"high"}
    assert rate(answer(total=1720.0))["total"] == "low"
    assert rate(answer(vatable_base=None))["total"] == "medium"
    assert rate(answer(vendor_tax_id=ID_A[:-1] + "0"))["vendor_tax_id"] == "low"
    assert rate(answer(buyer_tax_id=GOOD["vendor_tax_id"]))["vendor_tax_id"] == "low"
    assert rate(answer(doc_date="2568-07-01"))["doc_date"] == "low"
    unsure = answer()
    unsure["certainty"]["doc_no"] = "partial"
    assert rate(unsure)["doc_no"] == "medium"


def test_a_confident_wrong_amount_fails_the_run():
    # Consistent but wrong everywhere, so the arithmetic cannot notice.
    s = grade(answer(subtotal=2200.0, vatable_base=2000.0, vat_amount=140.0, total=2340.0))
    assert s["confident_wrong"] == 4 and not s["gates"][3]["ok"]
    assert verdict(s, "full", True) == "fail"


def test_failed_calls_count_as_wrong():
    s = score([{"case": "a", "rep": 1, "doc": None}], {"a": label()})
    assert s["overall"]["rate"] == 0 and s["failed"] == 1


def test_unconfirmed_answers_are_left_out():
    assert not grade(answer(doc_no="x"), labels={"a": label(unconfirmed=["doc_no"])})["misses"]
    assert grade(answer(), labels={"a": label(confirmed=False)})["overall"]["n"] == 0


def test_a_document_is_right_only_when_every_round_is_right():
    s = grade(answer(), answer(total=1.0), answer())
    assert s["documents"]["right"] == 0 and s["unstable"]["n"] == 1


def test_duplicates_count_once():
    rows = [{"case": c, "rep": 1, "doc": answer()} for c in "ab"]
    s = score(rows, {c: label(group="x") for c in "ab"})
    assert s["documents"]["n"] == 1


def test_lower_bound_matches_the_figures_in_evals_md():
    assert [round(lower_bound(n, n) * 100, 1) for n in (15, 19, 59, 149)] == [81.9, 85.4, 95.0, 98.0]
    assert lower_bound(0, 5) == 0 and lower_bound(18, 19) < lower_bound(19, 19)


def test_verdict_levels():
    s = grade(answer())
    assert verdict(s, "full", True) == "provisional"
    assert verdict(s, "full", False) == "incomplete" and verdict(s, "trial", True) == "trial"
    s["documents_critical"]["lower"] = 0.981
    assert verdict(s, "full", True) == "certified"


# ---- answer sheet, runner and web page, all in a temporary folder ----

@pytest.fixture
def place(tmp_path, monkeypatch):
    monkeypatch.setattr(sheet, "INPUT", tmp_path / "data-input")
    monkeypatch.setattr(sheet, "SHEET", tmp_path / "data-output" / "เฉลย.xlsx")
    monkeypatch.setattr(runner, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(agent, "engine", lambda: "cli")
    sheet.INPUT.mkdir()
    return tmp_path


def add(name, colour, **kw):
    Image.new("RGB", (20, 20), colour).save(sheet.INPUT / name)
    labels, _ = sheet.sync()
    labels[name] = label(**kw)
    sheet.write(labels)


def finish(run_id):
    for _ in range(200):
        if not runner.is_active(run_id):
            return report.build(run_id)
        time.sleep(0.02)
    raise AssertionError("run did not finish")


def test_sheet_round_trip_keeps_values_and_blocks_formulas(place):
    values = {**GOOD, "vendor_name": "=1+1", "doc_no": "0012"}
    add("ก.jpg", "red", values=values, unconfirmed=["doc_no"], note="x")
    labels, problems = sheet.read()
    assert not problems and labels["ก.jpg"]["values"] == values
    assert labels["ก.jpg"]["unconfirmed"] == ["doc_no"]


def test_bad_rows_are_reported_not_scored(place):
    from openpyxl import load_workbook
    add("a.jpg", "red")
    book = load_workbook(sheet.SHEET)
    book.active.cell(2, sheet.HEAD.index("ยอดรวม") + 1).value = "พันสอง"
    book.save(sheet.SHEET)
    labels, problems = sheet.read()
    assert "ยอดรวม" in problems[0] and not labels["a.jpg"]["confirmed"]


def test_run_survives_a_bad_file_and_resumes_only_what_failed(place, monkeypatch):
    for n, c in (("a.jpg", "red"), ("b.jpg", "blue")):
        add(n, c)
    calls, broken = [], {"b.jpg"}

    def fake(path):
        calls.append(path.name)
        if path.name in broken:
            raise agent.ExtractError("ภาพเสีย", cost=0.01)
        return {"doc": answer(), "cost": 0.02, "model": "m"}
    monkeypatch.setattr(agent, "extract", fake)
    run_id = runner.start("trial", 1)
    r = finish(run_id)
    assert r["done"] == 2 and r["errors"][0]["error"] == "ภาพเสีย" and r["can_resume"]
    broken.clear()
    calls.clear()
    runner.resume(run_id)
    r = finish(run_id)
    assert calls == ["b.jpg"] and r["score"]["overall"]["rate"] == 1 and not r["errors"]
    assert r["cost"] == pytest.approx(0.05)
    assert (runner.RUNS / run_id / "report.xlsx").exists()


def test_a_fatal_error_stops_the_run(place, monkeypatch):
    for i in range(3):
        add(f"{i}.jpg", (i * 50, 0, 0))
    monkeypatch.setattr(runner, "WORKERS", 1)
    calls = []

    def fake(path):
        calls.append(1)
        raise agent.ExtractError("API key ใช้ไม่ได้", fatal=True)
    monkeypatch.setattr(agent, "extract", fake)
    r = finish(runner.start("trial", 1))
    assert len(calls) == 1 and r["verdict"] == "incomplete" and "API key" in r["meta"]["message"]


def test_cost_limit_stops_new_calls_and_full_run_needs_a_trial(place, monkeypatch):
    for i in range(3):
        add(f"{i}.jpg", (i * 50, 0, 0))
    monkeypatch.setattr(runner, "WORKERS", 1)
    monkeypatch.setattr(agent, "extract", lambda p: {"doc": answer(), "cost": 0.6, "model": "m"})
    with pytest.raises(runner.RunError, match="ลอง"):
        runner.start("full", 1)
    r = finish(runner.start("trial", 1))
    assert r["done"] == 2 and r["verdict"] == "incomplete"
    assert runner.estimate("full")["usd"] == pytest.approx(0.6 * 9)


def test_held_back_mistakes_are_counted_but_not_shown(place, monkeypatch):
    add("a.jpg", "red")
    add("t.jpg", "blue", set="test")
    assert runner.plan("trial")[0] == ["a.jpg"]
    monkeypatch.setattr(agent, "extract", lambda p: {"doc": answer(), "cost": 0.01, "model": "m"})
    finish(runner.start("trial", 1))
    time.sleep(1.1)                                             # run ids are per second
    monkeypatch.setattr(agent, "extract", lambda p: {
        "doc": answer(doc_no="ผิด") if p.name == "t.jpg" else answer(), "cost": 0.01, "model": "m"})
    r = finish(runner.start("full", 1))
    assert r["score"]["misses"] == [] and r["score"]["hidden_misses"] == 3


def test_cli_agent_sees_one_document_and_no_answers(place, monkeypatch):
    add("acme.jpg", "red")
    seen = {}

    def fake(command, cwd, **kw):
        import os
        seen.update(files=os.listdir(cwd), command=command)
        return SimpleNamespace(stderr="", stdout=json.dumps(
            {"structured_output": answer(), "total_cost_usd": 0.03, "is_error": False}))
    monkeypatch.setattr(agent.subprocess, "run", fake)
    out = agent.extract(sheet.INPUT / "acme.jpg", "cli")
    text = " ".join(seen["command"])
    assert seen["files"] == ["document.jpg"] and out["cost"] == 0.03
    assert "data-output" not in text and "acme" not in text and "--add-dir" not in text
    assert seen["command"][seen["command"].index("--allowedTools") + 1] == "Read(./**)"


def test_api_agent_builds_a_valid_request(place):
    sent = {}

    class Stream:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self):
            return SimpleNamespace(stop_reason="end_turn", model=agent.MODEL,
                                   usage=SimpleNamespace(input_tokens=1000, output_tokens=100),
                                   content=[SimpleNamespace(type="text", text=json.dumps(answer()))])
    client = SimpleNamespace(messages=SimpleNamespace(stream=lambda **kw: sent.update(kw) or Stream()))
    out = agent._api(b"%PDF", ".pdf", client)
    assert out["doc"]["total"] == 1270.0 and out["cost"] == pytest.approx(0.006)
    assert sent["messages"][0]["content"][0]["type"] == "document"


def test_incomplete_replies_are_rejected():
    raw = answer()
    raw.pop("total")
    with pytest.raises(agent.ExtractError):
        agent.clean(raw)
    with pytest.raises(agent.ExtractError):
        agent.clean(answer(total="1270"))


def test_web_page_guards_customer_files(place):
    add("a.jpg", "red")
    web, ok = app.test_client(), {"X-Evals": "1"}
    assert web.get("/api/document?name=a.jpg").status_code == 200
    assert web.get("/api/document?name=../data-output/เฉลย.xlsx").status_code == 404
    assert web.get("/api/state", headers={"Host": "evil.example"}).status_code == 403
    assert web.post("/api/run", json={"kind": "trial"}).status_code == 403
    import io
    r = web.post("/api/upload", headers=ok, data={"files": [
        (io.BytesIO(b"\x89PNG new"), "../../x.png"), (io.BytesIO(b"hello"), "bad.jpg"),
        (io.BytesIO((sheet.INPUT / "a.jpg").read_bytes()), "copy.jpg")]}).get_json()
    assert r["added"] == ["x.png"] and len(r["rejected"]) == 2
    assert (sheet.INPUT / "x.png").exists()
    values = {k: ("ใช่" if v is True else v) for k, v in GOOD.items()}
    assert web.post("/api/label", headers=ok, json={"name": "x.png", "values": values}).status_code == 200
    assert sheet.read()[0]["x.png"]["values"] == GOOD
    bad = web.post("/api/label", headers=ok, json={"name": "x.png", "values": {**values, "vendor_tax_id": "12"}})
    assert bad.status_code == 400 and "13 หลัก" in bad.get_json()["error"]

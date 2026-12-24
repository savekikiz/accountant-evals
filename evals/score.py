"""Scores a run against the answer sheet, following EVALS.md. Plain code, no AI judge."""

import math
import re
import unicodedata

from agent.confidence import rate
from agent.schema import CRITICAL, FIELDS, GENERAL, NAMES, NUMBERS, SCORED, TAX_IDS

CENT = 0.01
GATES = {"critical": 0.98, "general": 0.95, "high": 0.99}
WRONG = ("wrong", "missed", "fabricated", "failed")
LEGAL = r"บริษัท|บมจ\.?|บจก\.?|บจ\.|หจก\.?|ห้างหุ้นส่วนจำกัด|จำกัด|มหาชน|company|public|limited|co\.|ltd\.?|plc\.?"


def normalise_name(value):
    text = unicodedata.normalize("NFKC", str(value or "")).lower().replace("\u0e4d\u0e32", "\u0e33")
    text = re.split(r"\(?\s*(?:สาขา|สำนักงานใหญ่|branch|head office)", text)[0]
    text = re.sub(LEGAL, " ", text)
    return "".join(c for c in text if unicodedata.category(c)[0] not in "PSZC")


def compare(field, got, want):
    """right, blank_ok, wrong, missed (left blank) or fabricated (invented a value)."""
    if want is None:
        return "blank_ok" if got is None else "fabricated"
    if got is None:
        return "missed"
    if field in NUMBERS:
        same = abs(float(got) - float(want)) <= CENT + 1e-9
    elif field in NAMES:
        same = normalise_name(got) == normalise_name(want) != ""
    elif field == "is_complete":
        same = bool(got) == bool(want)
    else:
        same = str(got).strip() == str(want).strip()
    return "right" if same else "wrong"


def lower_bound(hits, n, alpha=0.05):
    """One-sided exact 95% lower limit for hits out of n."""
    if n == 0 or hits == 0:
        return 0.0
    lo, hi = 0.0, 1.0
    for _ in range(60):
        p = (lo + hi) / 2
        tail = sum(math.comb(n, k) * p**k * (1 - p)**(n - k) for k in range(hits, n + 1))
        lo, hi = (p, hi) if tail < alpha else (lo, p)
    return lo


def _share(outcomes):
    counted = [o for o in outcomes if o != "blank_ok"]
    return {"right": counted.count("right"), "n": len(counted),
            "rate": counted.count("right") / len(counted) if counted else None}


def score(results, labels):
    """`results` = rows from results.jsonl, `labels` = {case: label} from the answer sheet."""
    items, by_doc = [], {}
    for row in results:
        label = labels.get(row["case"])
        if not label or not label["confirmed"]:
            continue
        doc = row.get("doc")
        levels = rate(doc) if doc else {}
        by_doc.setdefault(row["case"], [])
        for f in FIELDS:
            if f in label["unconfirmed"]:
                continue
            want = label["values"][f]
            got = doc.get(f) if doc else None
            outcome = compare(f, got, want) if doc else "failed"
            item = {"case": row["case"], "rep": row["rep"], "field": f, "outcome": outcome,
                    "got": got, "want": want, "level": levels.get(f), "set": label["set"]}
            items.append(item)
            by_doc[row["case"]].append(item)

    scored = [i for i in items if i["field"] in SCORED]

    def outcomes(fields, rows=scored):
        return [i["outcome"] for i in rows if i["field"] in fields]

    levels = {}
    for level in ("high", "medium", "low"):
        rows = [i for i in scored if i["level"] == level]
        good = sum(i["outcome"] in ("right", "blank_ok") for i in rows)
        levels[level] = {"right": good, "n": len(rows), "rate": good / len(rows) if rows else None}
    checked = [i for i in scored if i["level"] == "high" and i["field"] in CRITICAL]
    stated = [i for i in scored if i["level"] == "high" and i["field"] in GENERAL]

    def documents(fields):
        """Copies of one document count once, and it is right only if every round was right."""
        groups = {}
        for case, rows in by_doc.items():
            ok = not any(i["outcome"] in WRONG for i in rows if i["field"] in fields)
            key = labels[case]["group"] or case
            groups[key] = groups.get(key, True) and ok
        good, n = sum(groups.values()), len(groups)
        return {"right": good, "n": n, "rate": good / n if n else None,
                "lower": lower_bound(good, n)}

    seen = {}
    for i in scored:
        if i["outcome"] != "failed":
            value = normalise_name(i["got"]) if i["field"] in NAMES else i["got"]
            seen.setdefault((i["case"], i["field"]), []).append(value)
    repeated = [v for v in seen.values() if len(v) > 1]
    unstable = sum(any(x != v[0] for x in v) for v in repeated)

    out = {
        "critical": _share(outcomes(CRITICAL)), "general": _share(outcomes(GENERAL)),
        "overall": _share(outcomes(SCORED)),
        "blank_ok": outcomes(SCORED).count("blank_ok"),
        "fields": {f: _share([i["outcome"] for i in items if i["field"] == f]) for f in FIELDS},
        "documents": documents(SCORED), "documents_critical": documents(CRITICAL),
        "levels": levels,
        "high_checked": _share([i["outcome"] for i in checked]),
        "high_stated": _share([i["outcome"] for i in stated]),
        "confident_wrong": sum(i["outcome"] in WRONG for i in checked),
        "review_rate": (sum(i["level"] != "high" for i in scored) / len(scored)) if scored else None,
        "unstable": {"n": unstable, "of": len(repeated)},
        "failed": sum(1 for r in results if not r.get("doc")),
        "misses": sorted((i for i in items if i["outcome"] in WRONG and i["field"] in SCORED), key=_severity),
    }
    out["sets"] = {}
    for name in sorted({i["set"] for i in scored}):
        out["sets"][name] = _share([i["outcome"] for i in scored if i["set"] == name])
    out["gates"] = [
        gate("ช่องสำคัญถูก ≥ 98%", out["critical"]["rate"], GATES["critical"]),
        gate("ช่องทั่วไปถูก ≥ 95%", out["general"]["rate"], GATES["general"]),
        gate("ช่องที่มั่นใจ \"สูง\" ถูก ≥ 99%", levels["high"]["rate"], GATES["high"]),
        {"name": "ช่องสำคัญที่ผิดทั้งที่มั่นใจ \"สูง\" = 0", "value": out["confident_wrong"],
         "ok": bool(checked) and out["confident_wrong"] == 0, "percent": False},
    ]
    return out


def gate(name, value, need):
    return {"name": name, "value": value, "ok": value is not None and value >= need, "percent": True}


def _severity(i):
    """Worst first: a confident wrong amount, then other wrong values, then blanks."""
    return (not (i["field"] in CRITICAL and i["level"] == "high"), i["field"] not in CRITICAL,
            ["fabricated", "wrong", "failed", "missed"].index(i["outcome"]), i["case"], i["rep"])


def verdict(result, kind, complete):
    if not complete:
        return "incomplete"
    if kind == "trial":
        return "trial"
    if not all(g["ok"] for g in result["gates"]):
        return "fail"
    return "certified" if result["documents_critical"]["lower"] >= GATES["critical"] else "provisional"

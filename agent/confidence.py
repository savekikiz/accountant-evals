"""Turns the agent's own certainty into high / medium / low, using checks the model cannot talk its way past."""

import re
from datetime import date, timedelta

from .schema import FIELDS, MONEY, TAX_IDS

TOLERANCE = 0.02      # VAT rounding per document


def tax_id_ok(value):
    s = str(value or "")
    if not re.fullmatch(r"[0-9]{13}", s):
        return False
    return (11 - sum(int(c) * (13 - i) for i, c in enumerate(s[:12])) % 11) % 10 == int(s[12])


def near(a, b):
    return abs(a - b) <= TOLERANCE + 1e-9


def money_check(doc):
    """True = the amounts agree, False = they contradict each other, None = not enough to tell."""
    sub, base, vat, total = (doc.get(k) for k in MONEY)
    if sub is None or total is None:
        return None
    if not near(sub + (vat or 0), total):
        return False
    if not vat and not base:
        return True                     # no VAT on this document
    if vat is None or base is None:
        return None
    return near(base * 0.07, vat)


def date_ok(value):
    try:
        d = date.fromisoformat(value)
    except (TypeError, ValueError):
        return False
    return date(2000, 1, 1) <= d <= date.today() + timedelta(days=1)


def rate(doc):
    """{field: "high" | "medium" | "low"} for one extracted document."""
    certainty = doc.get("certainty") or {}
    money = money_check(doc)
    same_id = doc.get("vendor_tax_id") and doc.get("vendor_tax_id") == doc.get("buyer_tax_id")
    out = {}
    for f in FIELDS:
        value, sure = doc.get(f), certainty.get(f, "partial")
        if sure == "unreadable":
            out[f] = "low"
        elif value is None:
            out[f] = "medium" if sure == "clear" else "low"
        elif f in MONEY and money is False:
            out[f] = "low"
        elif f in TAX_IDS and (same_id or not tax_id_ok(value)):
            out[f] = "low"
        elif f == "doc_date" and not date_ok(value):
            out[f] = "low"
        elif sure != "clear" or (f in MONEY and money is None) or f == "wht_amount":
            out[f] = "medium"
        else:
            out[f] = "high"
    return out

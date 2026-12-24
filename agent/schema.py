"""Fields the agent returns. The scorer, the answer sheet and the web page all use this list."""

MONEY = ["subtotal", "vatable_base", "vat_amount", "total"]
TAX_IDS = ["vendor_tax_id", "buyer_tax_id"]
NAMES = ["vendor_name", "buyer_name"]
CRITICAL = MONEY + TAX_IDS
GENERAL = ["doc_no", "doc_date"] + NAMES + ["doc_type", "is_complete"]
REPORT_ONLY = ["wht_amount"]          # no labelled example yet, so it cannot pass or fail a run
SCORED = CRITICAL + GENERAL
FIELDS = ["doc_type", "doc_no", "doc_date", "vendor_name", "vendor_tax_id", "buyer_name",
          "buyer_tax_id", "subtotal", "vatable_base", "vat_amount", "total", "wht_amount",
          "is_complete"]
NUMBERS = MONEY + REPORT_ONLY
DOC_TYPES = ["tax_invoice", "receipt", "unknown"]

THAI = {
    "doc_type": "ชนิดเอกสาร", "doc_no": "เลขที่เอกสาร", "doc_date": "วันที่ (ค.ศ.)",
    "vendor_name": "ชื่อผู้ขาย", "vendor_tax_id": "เลขภาษีผู้ขาย",
    "buyer_name": "ชื่อผู้ซื้อ", "buyer_tax_id": "เลขภาษีผู้ซื้อ",
    "subtotal": "ยอดก่อน VAT", "vatable_base": "ฐานภาษี", "vat_amount": "VAT",
    "total": "ยอดรวม", "wht_amount": "หัก ณ ที่จ่าย", "is_complete": "เอกสารครบหน้า",
}


def _type(field):
    if field in NUMBERS:
        return {"type": ["number", "null"]}
    if field == "is_complete":
        return {"type": "boolean"}
    if field == "doc_type":
        return {"type": "string", "enum": DOC_TYPES}
    return {"type": ["string", "null"]}


JSON_SCHEMA = {
    "type": "object",
    "properties": {
        **{f: _type(f) for f in FIELDS},
        "certainty": {
            "type": "object",
            "properties": {f: {"type": "string", "enum": ["clear", "partial", "unreadable"]}
                           for f in FIELDS},
            "required": FIELDS,
            "additionalProperties": False,
        },
        "review_note": {"type": "string"},
    },
    "required": FIELDS + ["certainty", "review_note"],
    "additionalProperties": False,
}

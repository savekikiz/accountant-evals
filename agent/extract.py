"""Reads one document with Claude. Two engines return the same dict:

cli  the Claude login already on this computer (`claude -p`)
api  an Anthropic API key, for computers that have no Claude Code
"""

import base64
import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .schema import FIELDS, JSON_SCHEMA, NUMBERS, TAX_IDS

MODEL = os.environ.get("EVALS_MODEL", "claude-opus-5-6")
EFFORT = "medium"
TIMEOUT = 240
MAX_USD_PER_DOC = 0.50
PRICES = {"claude-opus-5-6": (4.0, 20.0)}          # USD per million tokens, input / output
PROMPT_FILE = Path(__file__).with_name("prompt.md")
MEDIA = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
         ".webp": "image/webp", ".pdf": "application/pdf"}
BIG_IMAGE = 3_500_000


class ExtractError(RuntimeError):
    """`fatal` means every other document would fail the same way, so the run should stop."""

    def __init__(self, message, fatal=False, cost=0.0):
        super().__init__(message)
        self.fatal = fatal
        self.cost = cost


def engine():
    chosen = os.environ.get("EVALS_ENGINE")
    if chosen in ("api", "cli"):
        return chosen
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "api"
    return "cli" if shutil.which("claude") else None


def prompt_version():
    blob = PROMPT_FILE.read_bytes() + json.dumps(JSON_SCHEMA, sort_keys=True).encode()
    return hashlib.sha256(blob).hexdigest()[:8]


def load_document(path):
    """(bytes, suffix). Very large photos are shrunk so both engines accept them."""
    path = Path(path)
    data, suffix = path.read_bytes(), path.suffix.lower()
    if suffix not in MEDIA:
        raise ExtractError(f"ไม่รองรับไฟล์ชนิด {suffix}")
    if suffix != ".pdf" and len(data) > BIG_IMAGE:
        from PIL import Image, ImageOps
        image = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
        image.thumbnail((3000, 3000))
        buffer = io.BytesIO()
        image.save(buffer, "JPEG", quality=88)
        data, suffix = buffer.getvalue(), ".jpg"
    return data, suffix


def clean(raw):
    """Checks the shape of the reply and tidies formatting. It never fills in a value."""
    if not isinstance(raw, dict) or any(f not in raw for f in FIELDS):
        raise ExtractError("agent ตอบไม่ครบทุกช่อง")
    doc = {k: raw.get(k) for k in FIELDS + ["certainty", "review_note"]}
    for f in FIELDS:
        if isinstance(doc[f], str):
            doc[f] = doc[f].strip() or None
    for f in TAX_IDS:
        if doc[f]:
            doc[f] = "".join(c for c in str(doc[f]) if c.isdigit()) or None
    for f in NUMBERS:
        if doc[f] is not None and (isinstance(doc[f], bool) or not isinstance(doc[f], (int, float))):
            raise ExtractError(f"ช่อง {f} ไม่ใช่ตัวเลข")
    return doc


def extract(path, engine_name=None):
    """{"doc": {...}, "cost": float | None, "model": str}"""
    name = engine_name or engine()
    if name is None:
        raise ExtractError("ยังไม่ได้เชื่อมต่อ Claude ดูวิธีตั้งค่าใน README.md", fatal=True)
    data, suffix = load_document(path)
    return (_api if name == "api" else _cli)(data, suffix)


def _cli(data, suffix):
    # The agent works in an empty folder holding only this document, under a neutral name.
    with tempfile.TemporaryDirectory(prefix="evals-") as folder:
        document = Path(folder) / f"document{suffix}"
        document.write_bytes(data)
        command = ["claude", "-p",
                   f"อ่านไฟล์ ./{document.name} ด้วยเครื่องมือ Read แล้วสกัดข้อมูลตามสคีมา",
                   "--output-format", "json", "--model", MODEL, "--effort", EFFORT,
                   "--tools", "Read", "--allowedTools", "Read(./**)",
                   "--strict-mcp-config", "--setting-sources", "", "--no-session-persistence",
                   "--max-budget-usd", str(MAX_USD_PER_DOC),
                   "--system-prompt", PROMPT_FILE.read_text(encoding="utf-8"),
                   "--json-schema", json.dumps(JSON_SCHEMA)]
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDECODE", "CLAUDE_CODE_"))}
        try:
            done = subprocess.run(command, capture_output=True, text=True, timeout=TIMEOUT,
                                  cwd=folder, env=env, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as exc:
            raise ExtractError(f"ใช้เวลาเกิน {TIMEOUT} วินาที") from exc
        except FileNotFoundError as exc:
            raise ExtractError("ไม่พบโปรแกรม Claude ในเครื่อง", fatal=True) from exc
    try:
        reply = json.loads(done.stdout)
    except json.JSONDecodeError as exc:
        raise ExtractError(f"Claude ไม่ตอบกลับ: {(done.stderr or done.stdout)[:200]}") from exc
    cost = float(reply.get("total_cost_usd") or 0)
    if reply.get("is_error") or reply.get("structured_output") is None:
        text = str(reply.get("result") or reply.get("subtype") or "")[:200]
        fatal = any(w in text.lower() for w in ("login", "api key", "authenticat", "limit"))
        raise ExtractError(f"อ่านไม่สำเร็จ: {text}", fatal=fatal, cost=cost)
    try:
        doc = clean(reply["structured_output"])
    except ExtractError as exc:
        exc.cost = cost
        raise
    used = reply.get("modelUsage") or {}
    return {"doc": doc, "cost": cost, "model": MODEL if MODEL in used or not used else ", ".join(used)}


def _api(data, suffix, client=None):
    import anthropic
    kind = "document" if suffix == ".pdf" else "image"
    content = [
        {"type": kind, "source": {"type": "base64", "media_type": MEDIA[suffix],
                                  "data": base64.standard_b64encode(data).decode()}},
        {"type": "text", "text": "สกัดข้อมูลจากเอกสารนี้ตามสคีมา"},
    ]
    try:
        client = client or anthropic.Anthropic(timeout=TIMEOUT)
        # No fallback model on purpose: an eval must score the model it names.
        with client.messages.stream(
            model=MODEL, max_tokens=16000, system=PROMPT_FILE.read_text(encoding="utf-8"),
            output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": JSON_SCHEMA}},
            messages=[{"role": "user", "content": content}],
        ) as stream:
            reply = stream.get_final_message()
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
        raise ExtractError("API key ใช้ไม่ได้", fatal=True) from exc
    except anthropic.RateLimitError as exc:
        raise ExtractError("ใช้งานเกินโควตา รอสักครู่แล้วกดรันต่อ", fatal=True) from exc
    except anthropic.APIStatusError as exc:
        raise ExtractError(f"Claude API แจ้งข้อผิดพลาด {exc.status_code}",
                           fatal="credit" in str(exc).lower()) from exc
    except anthropic.APIConnectionError as exc:
        raise ExtractError("เชื่อมต่ออินเทอร์เน็ตไม่ได้", fatal=True) from exc
    except (anthropic.AnthropicError, TypeError) as exc:
        raise ExtractError("ยังไม่ได้ตั้งค่า API key", fatal=True) from exc

    price = PRICES.get(MODEL)
    usage = reply.usage
    cost = (usage.input_tokens * price[0] + usage.output_tokens * price[1]) / 1e6 if price else None
    if reply.stop_reason != "end_turn":
        raise ExtractError(f"Claude หยุดก่อนตอบครบ ({reply.stop_reason})", cost=cost or 0)
    text = "".join(b.text for b in reply.content if b.type == "text")
    try:
        doc = clean(json.loads(text))
    except json.JSONDecodeError as exc:
        raise ExtractError("agent ตอบผิดรูปแบบ", cost=cost or 0) from exc
    except ExtractError as exc:
        exc.cost = cost or 0
        raise
    return {"doc": doc, "cost": cost, "model": reply.model}

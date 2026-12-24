#!/bin/bash
# ดับเบิลคลิกเพื่อเปิดหน้าเว็บตรวจคุณภาพ agent
cd "$(dirname "$0")" || exit 1
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
[ -f .env ] && set -a && . ./.env && set +a
if curl -s -o /dev/null --max-time 2 http://127.0.0.1:8765/; then open http://127.0.0.1:8765; exit 0; fi
if ! command -v python3 >/dev/null; then echo "ไม่พบ Python 3 ติดตั้งจาก https://www.python.org/downloads/ ก่อน"; read -r -p "กด Enter เพื่อปิด"; exit 1; fi
if ! .venv/bin/python -c "import flask, openpyxl, anthropic, PIL" 2>/dev/null; then
  echo "กำลังเตรียมโปรแกรมครั้งแรก..."
  python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt || { read -r -p "ติดตั้งไม่สำเร็จ ตรวจอินเทอร์เน็ตแล้วลองใหม่ กด Enter เพื่อปิด"; exit 1; }
fi
.venv/bin/python web/app.py || read -r -p "โปรแกรมหยุดทำงาน กด Enter เพื่อปิด"

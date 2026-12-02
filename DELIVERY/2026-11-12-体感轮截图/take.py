# -*- coding: utf-8 -*-
"""一次性交付证据脚本（2026-11-12 体感轮）：起隔离实例，真浏览器截总览/详情两张图。
只读截图，不写一个字节；console error / pageerror 出现即失败退出。
"""
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app.service import free_port  # noqa: E402

OUT = Path(__file__).resolve().parent
PORT = free_port()
os.environ["KANBAN_DATA_DIR"] = tempfile.mkdtemp(prefix="kanban_shot_")
os.environ["KANBAN_NO_WINDOW"] = "1"

import subprocess  # noqa: E402

proc = subprocess.Popen(
    [str(ROOT / ".venv" / "Scripts" / "python.exe"), "-m", "uvicorn",
     "app.main:app", "--host", "127.0.0.1", "--port", str(PORT)],
    cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

import urllib.request  # noqa: E402

base = f"http://127.0.0.1:{PORT}"
ok = False
for _ in range(60):
    try:
        with urllib.request.urlopen(base + "/api/health", timeout=2) as r:
            r.read()
        ok = True
        break
    except Exception:
        time.sleep(0.5)
if not ok:
    proc.kill()
    sys.exit("实例 30 秒内没起来")

from playwright.sync_api import sync_playwright  # noqa: E402

errors = []
with sync_playwright() as pw:
    browser = pw.chromium.launch(channel="msedge", headless=True)
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    page.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}") if m.type == "error" else None)
    page.goto(base, wait_until="networkidle")
    page.wait_for_selector(".pcard", timeout=15000)
    time.sleep(1.5)  # 让横幅/统计卡动画到位
    page.screenshot(path=str(OUT / "overview-dark.png"))
    page.click(".pcard")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    page.wait_for_selector(".tcard", timeout=15000)
    time.sleep(1.0)
    page.screenshot(path=str(OUT / "detail-dark.png"))
    browser.close()

proc.kill()
if errors:
    print("\n".join(errors[:10]))
    sys.exit("浏览器报错，截图无效")
print("OK:", OUT / "overview-dark.png", "|", OUT / "detail-dark.png")

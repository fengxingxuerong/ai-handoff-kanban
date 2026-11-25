# -*- coding: utf-8 -*-
"""冻结版 exe 的真实浏览器写入 E2E：隔离启动、真点击、留截图，并验证进程清场。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from app.service import free_port  # noqa: E402
from frozen_smoke import sweep_stale  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

DEFAULT_EXE = ROOT / "dist" / "AI交接看板.exe"
DEFAULT_OUTPUT = ROOT / "dist" / "frozen-ui-evidence"
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
rows: list[dict] = []


class FlowAborted(Exception):
    pass


def check(name: str, cond: bool, extra: str = "") -> None:
    rows.append({"name": name, "ok": bool(cond), "detail": "" if cond else extra})
    print(("  [OK] " if cond else "  [FAIL] ") + name + ("" if cond else "  " + extra), flush=True)


def require(name: str, cond: bool, extra: str = "") -> None:
    check(name, cond, extra)
    if not cond:
        raise FlowAborted(name)


def wait(page, selector: str, state: str = "visible", timeout: int = 15000) -> None:
    page.wait_for_selector(selector, state=state, timeout=timeout)


def api_get(base: str, path: str):
    with opener.open(base + path, timeout=10) as response:
        return json.loads(response.read().decode("utf-8"))


def owns_instance(health: dict | None, data_dir: Path) -> bool:
    reported = health.get("data_file") if isinstance(health, dict) else None
    if not reported:
        return False
    try:
        return os.path.normcase(str(Path(reported).resolve().parent)) == os.path.normcase(str(data_dir.resolve()))
    except OSError:
        return False


def local_assets(html: str) -> list[str]:
    return list(dict.fromkeys(re.findall(r'(?:src|href)="(web/[^"?#]+)"', html)))


def launch_browser(playwright):
    for channel in ("msedge", "chrome", None):
        try:
            browser = playwright.chromium.launch(channel=channel, headless=True)
            return browser, channel
        except Exception:  # noqa: BLE001
            continue
    raise RuntimeError("Edge / Chrome / Playwright 自带 chromium 都不可用；请先安装浏览器，不许跳过")


def port_listening(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def stop_exe(proc: subprocess.Popen, exe: Path, port: int) -> bool:
    for _ in range(3):
        if proc.poll() is None:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        time.sleep(1.0)
        remain = sweep_stale(exe)
        if not port_listening(port) and not remain:
            return True
    remain = sweep_stale(exe)
    return not port_listening(port) and not remain


def screenshot(page, output: Path, name: str) -> None:
    path = output / "screenshots" / f"{name}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(path), full_page=True)
    print(f"  截图：{path}", flush=True)


def browser_flow(page, base: str, output: Path) -> None:
    page.goto(base + "/", wait_until="domcontentloaded")
    require("冻结版首页可交互", page.locator("header [data-act='openProjectModal']").is_visible())
    page.wait_for_function("() => (document.getElementById('dash')?.innerText || '').trim().length > 10",
                           timeout=15000)
    check("仪表盘真渲染出内容", len(page.locator("#dash").inner_text().strip()) > 10)
    screenshot(page, output, "01-overview")

    project_name = "冻结版浏览器项目·验收✓"
    page.click("header [data-act='openProjectModal']")
    wait(page, "#proj-modal.show")
    page.fill("#f-name", project_name)
    page.select_option("#f-status", "进行中")
    page.fill("#f-progress", "35")
    page.fill("#f-bg", "验证 PyInstaller 产物里的前端、后端与持久化链路。")
    page.fill("#f-next", "在三种任务视图中检查新建任务。")
    page.click("#proj-modal [data-act='saveProject']")
    wait(page, "#proj-modal", "hidden")
    wait(page, f".pcard:has-text('{project_name}')")
    require("浏览器创建项目并更新总览", page.locator(f".pcard:has-text('{project_name}')").count() == 1)

    projects = api_get(base, "/api/projects")["projects"]
    project = next((item for item in projects if item["name"] == project_name), None)
    require("创建回执能从接口读回", project is not None, f"projects={projects}")
    detail = api_get(base, f"/api/projects/{project['id']}")
    check("项目字段真入库", detail["progress"] == 35 and detail["status"] == "进行中"
          and detail["next_action"] == "在三种任务视图中检查新建任务。", json.dumps(detail, ensure_ascii=False)[:300])
    screenshot(page, output, "02-project-created")

    page.locator(f".pcard:has-text('{project_name}') button[data-open-card='1']").click()
    wait(page, "#view-detail.active")
    page.wait_for_function("(name) => document.getElementById('view-detail').innerText.includes(name)",
                           arg=project_name, timeout=15000)
    task_name = "冻结版新建任务·三视图"
    page.click("[data-act='openTaskModal']")
    wait(page, "#task-modal.show")
    page.fill("#t-title", task_name)
    page.fill("#t-desc", "这个任务只存在于本轮临时数据目录。")
    page.select_option("#t-priority", "高")
    page.fill("#t-agent", "codex")
    page.fill("#t-due", (date.today() + timedelta(days=5)).isoformat())
    page.fill("#t-acceptance", "看板、表格与甘特都能看到")
    page.click("#task-modal [data-act='saveTask']")
    wait(page, "#task-modal", "hidden")
    wait(page, f"#col-todo:has-text('{task_name}')")
    require("浏览器创建任务并更新看板", page.locator(f"#col-todo:has-text('{task_name}')").count() == 1)

    detail = api_get(base, f"/api/projects/{project['id']}")
    task = next((item for item in detail["tasks"] if item["title"] == task_name), None)
    require("任务回执能从接口读回", task is not None, f"tasks={detail['tasks']}")
    check("任务字段真入库", task["priority"] == "高" and task["agent"] == "codex"
          and task["acceptance"] == ["看板、表格与甘特都能看到"], json.dumps(task, ensure_ascii=False)[:300])
    screenshot(page, output, "03-task-board")

    page.click("[data-act='setTaskView'][data-arg='table']")
    wait(page, "#task-view-table")
    require("表格视图显示新建任务", task_name in page.locator("#task-table-body").inner_text())
    check("表格状态徽章有样式", page.locator("#task-table-body .badge").first.evaluate(
        "el => getComputedStyle(el).backgroundColor") not in ("rgba(0, 0, 0, 0)", "transparent"))
    check("表格视图隐藏看板与甘特", page.locator("#task-view-board").is_hidden()
          and page.locator("#task-view-gantt").is_hidden())
    screenshot(page, output, "04-task-table")

    page.click("[data-act='setTaskView'][data-arg='gantt']")
    wait(page, "#task-view-gantt")
    wait(page, ".gantt-bar")
    require("甘特视图显示新建任务", task_name in page.locator("#task-view-gantt").inner_text())
    check("甘特视图隐藏看板与表格", page.locator("#task-view-board").is_hidden()
          and page.locator("#task-view-table").is_hidden())
    screenshot(page, output, "05-task-gantt")

    page.set_viewport_size({"width": 390, "height": 844})
    wait(page, "#task-view-tab-gantt")
    require("移动端仍停在当前项目甘特", page.locator("#view-detail").evaluate(
        "el => el.classList.contains('active')") and page.locator("#task-view-gantt").is_visible()
        and task_name in page.locator("#task-view-gantt").inner_text(),
        f"detail_active={page.locator('#view-detail').get_attribute('class')} "
        f"gantt_visible={page.locator('#task-view-gantt').is_visible()}")
    check("移动端甘特不横向溢出页面", page.evaluate(
        "() => document.documentElement.scrollWidth <= window.innerWidth + 1"),
        f"scrollWidth={page.evaluate('document.documentElement.scrollWidth')}")
    screenshot(page, output, "06-task-gantt-mobile")


def write_report(output: Path, report: dict) -> None:
    output.mkdir(parents=True, exist_ok=True)
    path = output / "results.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  报告：{path}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="冻结版 exe 真实浏览器写入 E2E")
    parser.add_argument("exe", nargs="?", type=Path, default=DEFAULT_EXE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="截图与 results.json 的目录")
    args = parser.parse_args()
    exe = args.exe.resolve()
    output = args.output.resolve()
    if not exe.exists():
        print(f"找不到 {exe}，先运行 build.bat", file=sys.stderr)
        return 1

    stale = sweep_stale(exe)
    check("同路径残留进程已清场", not stale, f"清不掉的 PID={stale}")
    if stale:
        write_report(output, {"checks": rows, "passed": 0, "failed": 1})
        return 1

    data_dir = Path(tempfile.mkdtemp(prefix="kanban-frozen-ui-"))
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    env = dict(os.environ, KANBAN_DATA_DIR=str(data_dir), KANBAN_PORT=str(port),
               KANBAN_NO_WINDOW="1", KANBAN_NO_SCHEDULER="1", PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    env.pop("KANBAN_TOKEN", None)
    report = {"exe": str(exe), "sha256": hashlib.sha256(exe.read_bytes()).hexdigest(),
              "base_url": base, "data_dir": str(data_dir), "output": str(output), "checks": rows}
    proc = None
    browser = None
    context = None
    page = None
    playwright = None
    errors: list[str] = []
    cleaned = False
    print(f"冻结版浏览器 E2E：{exe}\n隔离数据目录：{data_dir}\n实例端口：{port}\n", flush=True)
    try:
        proc = subprocess.Popen([str(exe)], env=env)
        health = None
        last_error = ""
        deadline = time.time() + 45
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            try:
                health = api_get(base, "/api/health")
                break
            except Exception as exc:  # noqa: BLE001
                last_error = f"{type(exc).__name__}: {exc}"
                time.sleep(0.5)
        require("后端就绪且数据目录自证是本轮实例", owns_instance(health, data_dir),
                f"health={health} last_error={last_error}")
        report["health"] = health

        with opener.open(base + "/", timeout=10) as response:
            html = response.read().decode("utf-8")
        assets = local_assets(html)
        require("首页引用内嵌 JS/CSS", bool(assets), "没有找到 web/ 资产引用")
        mismatched = []
        for asset in assets:
            source = ROOT / asset
            with opener.open(base + "/" + asset, timeout=10) as response:
                served = response.read()
            if not source.exists() or served != source.read_bytes():
                mismatched.append(asset)
        check(f"内嵌 {len(assets)} 个 JS/CSS 与仓库逐字节一致", not mismatched,
              f"不一致={mismatched}")

        from playwright.sync_api import sync_playwright
        playwright = sync_playwright().start()
        browser, channel = launch_browser(playwright)
        report["browser_channel"] = channel or "bundled-chromium"
        print(f"  浏览器：{report['browser_channel']}", flush=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()

        def on_response(response):
            if response.status >= 400 and "favicon" not in response.url:
                errors.append(f"HTTP {response.status}: {response.url}")

        page.on("response", on_response)
        page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
        page.on("console", lambda msg: errors.append(f"console.error: {msg.text}")
                if msg.type == "error" and "Failed to load resource" not in msg.text else None)
        try:
            browser_flow(page, base, output)
        except FlowAborted:
            raise
        except Exception as exc:  # noqa: BLE001
            check("浏览器写入链路完成", False, f"{type(exc).__name__}: {exc}")
            try:
                screenshot(page, output, "99-failure")
            except Exception:  # noqa: BLE001
                pass
        report["browser_errors"] = errors
        check("全程无 JS 错误 / 非预期请求失败", not errors, " | ".join(errors[:5]))
    except FlowAborted:
        if page is not None:
            try:
                screenshot(page, output, "99-failure")
            except Exception:  # noqa: BLE001
                pass
    except Exception as exc:  # noqa: BLE001
        check("冻结版浏览器 E2E 可执行", False, f"{type(exc).__name__}: {exc}")
        startup = data_dir / "startup.log"
        if startup.exists():
            print(startup.read_text(encoding="utf-8", errors="replace"), file=sys.stderr)
    finally:
        cleanup_errors = []
        for label, closer in (("context", context), ("browser", browser), ("playwright", playwright)):
            if closer is None:
                continue
            try:
                closer.close() if label != "playwright" else closer.stop()
            except Exception as exc:  # noqa: BLE001
                cleanup_errors.append(f"{label}: {type(exc).__name__}: {exc}")
        if proc is not None:
            try:
                cleaned = stop_exe(proc, exe, port)
            except Exception as exc:  # noqa: BLE001
                cleaned = False
                cleanup_errors.append(f"exe: {type(exc).__name__}: {exc}")
            check("exe 进程树已关闭且端口已释放", cleaned,
                  f"端口 {port} 仍有监听或同路径进程残留；{' | '.join(cleanup_errors)}")
        if cleanup_errors:
            check("浏览器与 exe 清理无异常", False, " | ".join(cleanup_errors))
        if cleaned:
            shutil.rmtree(data_dir, ignore_errors=True)
        report["browser_errors"] = errors
        report["cleanup_errors"] = cleanup_errors
        report["cleaned"] = cleaned
        report["data_dir_removed"] = cleaned and not data_dir.exists()
        report["passed"] = sum(item["ok"] for item in rows)
        report["failed"] = sum(not item["ok"] for item in rows)
        write_report(output, report)

    print(f"\n结果：{report['passed']} 通过 / {report['failed']} 失败", flush=True)
    for item in rows:
        if not item["ok"]:
            print(f"  ✗ {item['name']}：{item['detail']}", flush=True)
    return 1 if report["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

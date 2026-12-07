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


def diagnose(page, selector: str) -> str:
    """失败现场的一行 JSON。证据目录在 ci_local 里是临时目录、收尾就删，CI 也不上传它，
    所以现场必须打进 stdout（CI 日志）才留得下来 —— 只报一句 Timeout 30s 无从排查。"""
    try:
        state = page.evaluate(
            """(sel) => {
              const el = document.querySelector(sel);
              const mask = el && el.closest('.modal-mask');
              const cs = el ? getComputedStyle(el) : null;
              const r = el ? el.getBoundingClientRect() : null;
              return {
                selector: sel, exists: !!el,
                tag: el && el.tagName, type: el && el.type,
                disabled: !!(el && el.disabled), readOnly: !!(el && el.readOnly),
                display: cs && cs.display, visibility: cs && cs.visibility,
                opacity: cs && cs.opacity,
                rect: r && [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
                modalClass: mask && mask.className,
                activeElement: document.activeElement && document.activeElement.id,
                readyState: document.readyState, visibilityState: document.visibilityState,
                runningAnimations: document.getAnimations().filter(a => a.playState === 'running').length,
              };
            }""", selector)
        return json.dumps(state, ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001
        return f"诊断也失败了：{type(exc).__name__}: {exc}"


def fill(page, selector: str, value: str) -> None:
    """带明确就绪条件的 fill，至多两轮。

    背景：CI（push 与 PR 两组、master 存量）在此步报 `Page.fill: Timeout 30000ms`，
    而同一套前端在源码态 E2E 里填同样的框是绿的 —— 更像慢 runner 上主线程/渲染
    卡顿让 Playwright 的 actionable（可见+稳定+可编辑）判定迟迟不过，而不是选择器
    失效或弹窗没开（弹窗 .show 已先等到）。所以这里不盲目 sleep、也不放宽总预算：
    每轮先等两个明确的就绪条件（元素可见、非 disabled/readOnly），再 fill 15s；
    第一轮不成把现场打进日志并重等一轮（fill 是整值赋值，重填同值幂等）。
    确定性坏法（元素真不可见/不可编辑）两轮都会红，不会被重试掩盖。
    """
    last: Exception | None = None
    for attempt in (1, 2):
        try:
            wait(page, selector, timeout=10000)
            page.wait_for_function(
                "(sel) => { const el = document.querySelector(sel);"
                " return !!el && !el.disabled && !el.readOnly; }",
                arg=selector, timeout=5000)
            page.fill(selector, value, timeout=15000)
            return
        except Exception as exc:  # noqa: BLE001
            last = exc
            print(f"  fill {selector} 第 {attempt} 轮没成：{type(exc).__name__}；"
                  f"现场：{diagnose(page, selector)}", flush=True)
    assert last is not None
    raise last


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
    # domcontentloaded 不等于首屏渲染完：慢 runner 上立刻 is_visible() 是在赌渲染速度。
    # 先等按钮真的可见（明确就绪条件），再 require —— 按钮真不出现照样红。
    wait(page, "header [data-act='openProjectModal']")
    require("冻结版首页可交互", page.locator("header [data-act='openProjectModal']").is_visible())
    page.wait_for_function("() => (document.getElementById('dash')?.innerText || '').trim().length > 10",
                           timeout=15000)
    check("仪表盘真渲染出内容", len(page.locator("#dash").inner_text().strip()) > 10)
    screenshot(page, output, "01-overview")

    project_name = "冻结版浏览器项目·验收✓"
    page.click("header [data-act='openProjectModal']")
    wait(page, "#proj-modal.show")
    fill(page, "#f-name", project_name)
    page.select_option("#f-status", "进行中")
    fill(page, "#f-progress", "35")
    fill(page, "#f-bg", "验证 PyInstaller 产物里的前端、后端与持久化链路。")
    fill(page, "#f-next", "在三种任务视图中检查新建任务。")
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
    fill(page, "#t-title", task_name)
    fill(page, "#t-desc", "这个任务只存在于本轮临时数据目录。")
    page.select_option("#t-priority", "高")
    fill(page, "#t-agent", "codex")
    fill(page, "#t-due", (date.today() + timedelta(days=5)).isoformat())
    # 验收标准在「高级选项」折叠区（<details id="t-adv">）里：新建任务四项全空，
    # openTaskModal 只在编辑带高级字段的老任务时才自动展开（js-edit.js 的 adv.open
    # 判定），新建时折叠区是关的、#t-acceptance 确定性 hidden —— 不是时序问题，
    # 等多久都不会自己可见。源码态 E2E 只在编辑已有验收的任务时填它（自动展开），
    # 所以那边从没撞上；这里照真人路径先点开折叠区再填。
    page.click("#t-adv summary")
    wait(page, "#t-acceptance")
    fill(page, "#t-acceptance", "看板、表格与甘特都能看到")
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
        # reduced_motion：本步验的是功能与持久化链路，不是动效。前端 CSS 对
        # prefers-reduced-motion 有全局降级（弹窗 pop、骨架屏无限扫光、spin 全砍到
        # .01ms，style.css 明说 JS 不监听 animationend、砍时长安全）；CI 的软件渲染
        # + 全屏 backdrop-filter blur 下，Playwright 的「稳定」判定（连续两帧 bbox
        # 不变）要陪着这些动画跑，慢 runner 上正是 fill 超时的可疑来源之一。
        context = browser.new_context(viewport={"width": 1440, "height": 900},
                                      reduced_motion="reduce")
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
            # 截图与 results.json 在 ci_local 的临时目录里、收尾即删，CI 也不上传；
            # 现场打进 stdout 才是 CI 日志里留得下来的那份。
            print(f"  失败现场：url={page.url} browser_errors={errors[:5]}", flush=True)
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

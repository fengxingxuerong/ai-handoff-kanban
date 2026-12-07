# -*- coding: utf-8 -*-
"""真实浏览器点击测试：前端此前只有静态契约检查（内联事件归零 / data-act 已注册），
渲染与真实交互零覆盖 —— 这里点真页面、断言真 DOM。

用 Playwright 驱动浏览器，三级降级：**系统 Edge → 系统 Chrome → Playwright 自带的 chromium**
（`channel=None`；CI 的 runner 上没有系统浏览器，走的就是这级）。没装 playwright 时整份跳过。

⚠️ **第三级不是可选项**（2026-10-25 补）：此前只有 `["msedge", "chrome"]` 两级，
而 `.github/workflows/ci.yml` 自己就写着「Windows runner 上没有系统 Edge/Chrome」——
于是这 75 条真浏览器用例在**唯一自动化环境里整份静默跳过**（退出码照样 0，
只有 conftest 结尾那句「跳过 N 条」拦着），而隔壁 `live_ui_check.py` 早就有这级降级、
CI 也真装了 chromium。**同一个环境里两套探测不均等 = 最强的一层覆盖从未在 CI 跑过。**

常见断言：卡片渲染、弹窗保存流程、任务落到看板列、全局搜索、特殊字符不炸按钮、
删除确认、任何 console error / pageerror 直接判失败。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="未安装 playwright（pip install playwright）")

from playwright.sync_api import sync_playwright  # noqa: E402

# 顺序即优先级：先用户真实在用的浏览器，最后才是自带 chromium（体积大、但与系统无关，
# 也是 CI 上唯一能用的那级）。**最后一级必须保留**，钉子见
# tests/test_suite_hygiene.py::test_e2e_keeps_the_bundled_chromium_fallback
CHANNELS = ["msedge", "chrome", None]
AXE_CORE = Path(__file__).resolve().parents[1] / "tests/assets/axe-core-4.10.2.min.js"


def open_header_menu(page, act: str):
    """从顶栏「✨ AI」下拉里选一项（AI 指令 / AI 监管 / 会话捕获）。

    2026-10-17 顶栏分组后，这三个操作不再平铺在顶栏上，而是收进下拉菜单 ——
    直接 open_header_menu(page, "openAICmd") 会因为菜单项 hidden 而超时。
    先点开「✨ AI」再点菜单项，走的也正是用户真实的那条路径。
    """
    page.click("[data-act='toggleHeaderMenu']")
    page.click(f".hmenu-item[data-act='{act}']")


def confirm_in_app(page):
    """站内确认弹窗（2026-11-30 体验轮起全站原生 confirm 已清零）出现后点「确认」。

    原生对话框时代这里靠 page.on("dialog") 自动接受；换成 confirm-modal 后，
    「确认」是页面里的真按钮 —— 等它出现再点，顺带断言确认门真的弹了。
    """
    page.wait_for_selector("#confirm-modal.show", timeout=10000)
    page.click("#confirm-ok")


@pytest.fixture(scope="module")
def browser():
    pw = sync_playwright().start()
    b = None
    err = ""
    for ch in CHANNELS:
        try:
            b = pw.chromium.launch(channel=ch, headless=True)
            break
        except Exception as e:                                  # noqa: BLE001
            err = str(e)[:200]
            b = None
    if b is None:
        pw.stop()
        # 说清三级都试过什么，并给出可行动的那一步 —— 只报"没有 Edge/Chrome"会让
        # 人以为环境本来就该有浏览器（CI 上就没有，它的正解是自带 chromium 那级）
        pytest.skip("三级浏览器都不可用（系统 Edge / 系统 Chrome / 自带 chromium）："
                    f"{err}；试 `python -m playwright install chromium`")
    yield b
    b.close()
    pw.stop()


@pytest.fixture
def ui(fresh_server, browser):
    """打开首页并收集 JS 报错；任何 console.error / pageerror 都会在收尾时判失败"""
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    page.on("console", lambda m: errors.append(f"console.error: {m.text}") if m.type == "error" else None)
    page.goto(fresh_server.base + "/", wait_until="domcontentloaded")
    page.wait_for_selector("[data-act='openProjectModal']", timeout=20000)
    yield page, fresh_server, errors
    ctx.close()
    assert not errors, "前端出现 JS 报错：\n" + "\n".join(errors)


@pytest.fixture
def ui_lenient(fresh_server, browser):
    """与 ui 同款，但只放过 "Failed to load resource" 这一条 console.error。
    验证失败态时要故意 abort 请求 / 打一个不存在的项目，浏览器必然记一条资源错误；
    pageerror 仍然一律判失败 —— 放松的只是网络噪声，不是 JS 异常。"""
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    page.on("console", lambda m: errors.append(f"console.error: {m.text}")
            if m.type == "error" and "Failed to load resource" not in m.text else None)
    page.goto(fresh_server.base + "/", wait_until="domcontentloaded")
    yield page, fresh_server, errors
    ctx.close()
    assert not errors, "前端出现 JS 报错：" + " ｜ ".join(errors)


def make_project(api, name, **kw):
    body = {"name": name, "status": "进行中", "progress": 10, "priority": "高"}
    body.update(kw)
    return api.post("/api/projects", body)[1]


# ---------------- 渲染 ----------------

def test_overview_renders_cards_and_stats(ui):
    page, api, _ = ui
    make_project(api, "渲染检查项目甲", progress=42, next_action="先做甲的下一个动作")
    make_project(api, "渲染检查项目乙", status="已完成", progress=100)
    page.reload(wait_until="domcontentloaded")

    page.wait_for_selector(".pcard", timeout=15000)
    assert page.locator(".pcard").count() == 2, "卡片数不对"
    # 卡片按更新时间倒序，别用 .first 猜顺序
    card_a = page.locator(".pcard:has-text('渲染检查项目甲')")
    card_b = page.locator(".pcard:has-text('渲染检查项目乙')")
    assert card_a.count() == 1 and card_b.count() == 1
    text_a = card_a.inner_text()
    assert "42%" in text_a, "进度没渲染出来"
    assert "先做甲的下一个动作" in text_a, "下一步没渲染出来"
    assert "100%" in card_b.inner_text()


def test_special_chars_in_name_do_not_break_buttons(ui):
    """历史事故：卡片按钮把项目名拼进内联事件，名字带撇号直接 JS 语法错误"""
    page, api, _ = ui
    weird = "张三's <b>项目</b>｜竖线\\反斜杠"
    make_project(api, weird)
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)

    card = page.locator(".pcard:has-text('张三')").first
    assert weird in card.inner_text(), "名字被 HTML 转义破坏了"
    # 卡片自己有加粗标签，所以判据是：注入的 <b>项目</b> 不能变成元素
    assert page.locator(".pcard b", has_text="项目").count() == 0, "<b> 被当成标签渲染了（应原样显示）"

    card.click()                                        # 能点进详情 = 事件绑定正常
    page.wait_for_selector("#view-detail.active", timeout=10000)
    assert weird in page.locator("#view-detail").inner_text()


# ---------------- 交互流程 ----------------

def test_create_project_through_modal(ui):
    page, api, _ = ui
    page.click("[data-act='openProjectModal']")
    page.wait_for_selector("#f-name", timeout=10000)
    page.fill("#f-name", "界面新建的项目")
    page.select_option("#f-status", "进行中")
    page.fill("#f-progress", "35")
    page.fill("#f-next", "界面填写的下一步")
    page.click("[data-act='saveProject']")

    page.wait_for_selector(".pcard:has-text('界面新建的项目')", timeout=15000)
    _, data = api.get("/api/projects")
    created = next(p for p in data["projects"] if p["name"] == "界面新建的项目")
    assert created["progress"] == 35 and created["next_action"] == "界面填写的下一步"


def test_add_task_through_detail_page(ui):
    page, api, _ = ui
    make_project(api, "有任务的项目")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    page.locator(".pcard").first.click()
    page.wait_for_selector("#view-detail.active", timeout=10000)

    page.click("[data-act='openTaskModal']")
    page.wait_for_selector("#t-title", timeout=10000)
    page.fill("#t-title", "界面加的活")
    page.fill("#t-desc", "验收：列里能看到")
    page.click("[data-act='saveTask']")

    page.wait_for_selector("#col-todo:has-text('界面加的活')", timeout=15000)
    _, data = api.get("/api/projects")
    pid = data["projects"][0]["id"]
    tasks = api.get(f"/api/projects/{pid}")[1]["tasks"]
    assert [t["title"] for t in tasks] == ["界面加的活"]


def test_export_repo_snapshot_is_two_step_and_reports_the_truth(ui_lenient, tmp_path):
    """「导出快照到仓库」必须是**两步**（先预览、再确认写入），并且真的落盘。

    为什么钉这个（2026-10-26）：这一步会把文件写进**用户的仓库**，而仓库通常会被 push ——
    不该是"点错就落了"的动作。所以第一下只报计划（不写盘），按钮变成「确认写入」，第二下才写。

    两个实现细节值得记（都是实测出来的）：
    · 「更多」是 `<details>`，不展开时里面按钮不可见 → 必须先点 summary；
    · 点击用 `el.click()` 而不是 Playwright 的 actionability 点击 —— 诊断实测这个按钮
      **可见、rect 正常、elementFromPoint 打得中、点击后 toast 与 data-armed 都对**，
      而 `locator.click()` 在 `position:absolute` 的下拉里坚持报 not visible。
      这条用例要验的是产品行为，不是 Playwright 的命中判定。
    · 用 ui_lenient：详情页会自动读 git，而这里的"仓库"是个普通临时目录（不是 git 仓库），
      后端**故意**回 400 让面板说清读不到的原因 —— 那条 Failed to load resource
      是既有行为，不是本用例的 JS 异常（pageerror 仍一律判失败）。
    """
    page, api, _ = ui_lenient
    repo = tmp_path / "前端仓库"
    repo.mkdir()
    make_project(api, "快照入口项目", repo_path=str(repo))
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    page.locator(".pcard").first.click()
    page.wait_for_selector("#view-detail.active", timeout=10000)

    page.locator(".d-more").locator("summary").click()
    page.wait_for_selector(".d-more-pop", state="visible", timeout=10000)
    btn = page.locator("[data-act='exportRepoSnapshot']")
    board = repo / "docs" / "kanban" / "board.json"

    # ① 第一下：只预览，**一个字节都不写**
    btn.evaluate("el => el.click()")
    page.wait_for_function(
        "() => { const b = document.querySelector(\"[data-act='exportRepoSnapshot']\");"
        " return b && b.dataset.armed === '1'; }", timeout=15000)
    assert not board.exists(), "预览居然写了盘"
    assert "确认写入" in btn.text_content(), btn.text_content()
    assert "预览" in page.locator("#toast").text_content()

    # ② 第二下：真写
    btn.evaluate("el => el.click()")
    page.wait_for_function(
        "() => { const b = document.querySelector(\"[data-act='exportRepoSnapshot']\");"
        " return b && !b.dataset.armed; }", timeout=20000)
    assert board.exists(), "确认之后仍然没写盘"
    text = board.read_text(encoding="utf-8")
    assert "快照入口项目" in text and "handoff_note" in text, text[:300]
    # 约定 14：结果必须再走一次 toast，不能只有界面状态变了
    assert "写入" in page.locator("#toast").text_content()


def test_global_search_jumps_to_project(ui):
    page, api, _ = ui
    pid = make_project(api, "搜索目标项目")["id"]
    api.post(f"/api/projects/{pid}/tasks", {"title": "独一无二的任务标题", "status": "进行中"})
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)

    page.click("[data-act='openGlobalSearch']")
    page.wait_for_selector("#gs-input", timeout=10000)
    page.fill("#gs-input", "独一无二")
    page.wait_for_selector(".gs-item", timeout=10000)
    assert "独一无二的任务标题" in page.locator("#gs-results").inner_text()

    page.locator(".gs-item").first.click()
    page.wait_for_selector("#view-detail.active", timeout=10000)


def test_palette_shows_commands_and_runs_new_project(ui):
    """Ctrl+K 现在是命令面板：空输入展示命令，点「新建项目」能真的开出项目弹窗"""
    page, api, _ = ui
    make_project(api, "面板项目")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)

    page.click("[data-act='openGlobalSearch']")
    page.wait_for_selector("#palette-commands", timeout=10000)
    assert "新建项目" in page.locator("#palette-commands").inner_text()
    assert "今日待办" in page.locator("#palette-commands").inner_text()

    # 命令面板关闭后 project-modal 应正常弹出（面板不能挡在后面）
    page.locator("[data-act='paletteRun'][data-arg='new-project']").click()
    page.wait_for_selector("#proj-modal.show", timeout=10000)
    assert not page.locator("#global-search-modal").is_visible(), "执行命令后面板应该已关闭"


def test_palette_filters_commands_with_gt_prefix(ui):
    """输入 `>` 后只留匹配的命令；普通关键词则走任务搜索"""
    page, api, _ = ui
    make_project(api, "过滤项目")
    api.post(f"/api/projects/{make_project(api, '过滤项目2')['id']}/tasks",
             {"title": "过滤关键词任务", "status": "待办"})
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)

    page.click("[data-act='openGlobalSearch']")
    page.wait_for_selector("#palette-commands", timeout=10000)
    page.fill("#gs-input", ">导出")
    # 带 `>` 前缀 → 命令过滤；「导出交接包」在列表里，"新建项目"被滤掉
    page.wait_for_selector("#palette-commands .palette-item", timeout=10000)
    text = page.locator("#palette-commands").inner_text()
    assert "导出交接包" in text and "新建项目" not in text, f"过滤结果不对：{text}"
    assert page.locator("#gs-results").inner_text() == "", "命令模式下不该渲染搜索结果"

    page.fill("#gs-input", "过滤关键词任务")
    page.wait_for_selector(".gs-item", timeout=10000)
    assert "过滤关键词任务" in page.locator("#gs-results").inner_text()


def test_delete_project_asks_confirmation(ui):
    page, api, _ = ui
    make_project(api, "待删项目")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    page.locator(".pcard").first.click()
    page.wait_for_selector("#view-detail.active", timeout=10000)

    # 删除现在收在详情页「更多」菜单里；先展开再点，验证的是菜单可发现性 + 原确认门。
    page.click(".d-more > summary")
    page.wait_for_selector(".d-more-pop")
    page.click("[data-act='deleteProject']")
    # 确认门现在弹的是站内模态：必须点名要删的项目（原生对话框时代靠自动接受拿不到这句断言）
    page.wait_for_selector("#confirm-modal.show", timeout=10000)
    assert "待删项目" in page.locator("#confirm-text").text_content(), \
        "确认弹窗没说清要删的是哪个项目"
    page.click("#confirm-ok")
    page.wait_for_selector(".pcard", state="detached", timeout=15000)
    assert api.get("/api/projects")[1]["projects"] == []


def test_detail_more_menu_closes_on_outside_click_escape_and_pick(ui):
    """详情页「更多」是原生 <details>：只有"再点标题"一条收起路径。

    实测最别扭的一幕：点「🗑 删除」走完二次确认、项目都没了，菜单还开着。
    这里钉住补齐的三条路 —— 点别处 / Esc / 选完菜单项都要收。
    """
    page, api, _ = ui
    make_project(api, "菜单收起项目")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    page.locator(".pcard").first.click()
    page.wait_for_selector("#view-detail.active", timeout=10000)

    def menu_open() -> bool:
        return page.evaluate("() => document.querySelector('details.d-more').open === true")

    # 点标题能展开（原生行为不能被我们的收起逻辑打断）
    page.click(".d-more > summary")
    page.wait_for_function("() => document.querySelector('details.d-more').open === true")
    assert menu_open()

    # ① 点别处收起
    page.click("#d-name")
    page.wait_for_function("() => document.querySelector('details.d-more').open === false")

    # ② Esc 收起
    page.click(".d-more > summary")
    page.wait_for_function("() => document.querySelector('details.d-more').open === true")
    page.keyboard.press("Escape")
    page.wait_for_function("() => document.querySelector('details.d-more').open === false")

    # ③ 选完菜单项收起（以前它会挂在原地，看着像刚才那一下没生效）
    page.click(".d-more > summary")
    page.wait_for_selector(".d-more-pop", timeout=10000)
    page.click("[data-act='openAssignModal']")
    page.wait_for_function("() => document.querySelector('details.d-more').open === false")
    page.wait_for_selector("#assign-modal.show", timeout=10000)
    page.keyboard.press("Escape")
    page.wait_for_function("() => !document.querySelector('#assign-modal.show')")


# 读屏用户按 Tab 时听到的东西：可交互元素至少得有一个能读出来的名字。
# 轻量可访问名探针：每次核心流程都能跑；完整 WCAG A/AA 规则由下面的 axe-core 用例覆盖。
# 没有名字的按钮/输入框在读屏里只会念成"按钮"，用户根本不知道它会干什么。
_NAMES_PROBE = """
() => {
  const SEL = 'a[href],button,input,select,textarea,summary,[role=button],[role=menuitem],'
            + '[tabindex]:not([tabindex="-1"])';
  const out = [];
  for (const el of document.querySelectorAll(SEL)) {
    // 折叠（closed <details>）里的控件用户 Tab 不到 —— 但 Chrome 给它们的 offsetParent
    // 不是 null、innerText 又是空串，只靠下面那条过滤会把「更多」菜单里那些
    // 明明写着字的按钮报成"没有名字"（实测踩到）。
    if (el.closest('details:not([open])')) continue;
    if (el.offsetParent === null) continue;                  // 隐藏的不算：用户也 Tab 不到
    if (el.getAttribute('aria-hidden') === 'true') continue;  // 显式声明是装饰
    const label = el.getAttribute('aria-label')
      || (el.getAttribute('aria-labelledby')
            ? (document.getElementById(el.getAttribute('aria-labelledby')) || {}).textContent
            : '')
      || el.getAttribute('title')
      || el.textContent                                       // 不用 innerText：它按渲染取字
      || el.value
      || '';
    if (!String(label).trim()) {
      out.push(el.tagName + (el.id ? '#' + el.id : '') + (el.className ? '.' + el.className : '')
               + ' :: ' + el.outerHTML.replace(/\\s+/g, ' ').slice(0, 90));
    }
  }
  return out;
}
"""


def axe_wcag_aa(page, selector=None):
    page.wait_for_function("""() => {
      const modal = document.querySelector('.modal-mask.show .modal');
      if (!modal) return true;
      const style = getComputedStyle(modal);
      return style.opacity === '1' && style.transform === 'none';
    }""")
    if page.evaluate("() => typeof axe === 'undefined'"):
        page.add_script_tag(path=str(AXE_CORE))
    return page.evaluate("""async selector => {
      const context = selector ? document.querySelector(selector) : document;
      if (!context) throw new Error('axe context not found: ' + selector);
      const result = await axe.run(context, {
        runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22a', 'wcag22aa']}
      });
      return {
        violations: result.violations.map(v => ({
          id: v.id, impact: v.impact, help: v.help,
          nodes: v.nodes.map(n => ({target: n.target, summary: n.failureSummary}))
        })),
        incomplete: result.incomplete.map(v => ({id: v.id, impact: v.impact, nodes: v.nodes.length}))
      };
    }""", selector)


def assert_no_axe_violations(result, state):
    assert result["violations"] == [], (
        f"{state} 存在 WCAG A/AA 违规：{result['violations']}；"
        f"需人工复核项：{result['incomplete']}")


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_wcag_aa_core_views_and_modals(ui, theme):
    page, api, _ = ui
    page.evaluate("theme => localStorage.setItem('kanban-theme', theme)", theme)
    project = make_project(api, "无障碍扫描项目", next_action="把可访问性补齐")
    api.post(f"/api/projects/{project['id']}/tasks", {"title": "无障碍扫描任务"})
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    pin_box = page.locator(".pcard .pin").first.bounding_box()
    assert pin_box and pin_box["width"] >= 24 and pin_box["height"] >= 24, pin_box

    assert_no_axe_violations(axe_wcag_aa(page), "总览")
    page.locator(".pcard:has-text('无障碍扫描项目') [data-open-card]").click()
    page.wait_for_selector("#view-detail.active", timeout=10000)
    assert_no_axe_violations(axe_wcag_aa(page), "详情")

    page.click("[data-act='openProjectModal']")
    page.wait_for_selector("#proj-modal.show", timeout=10000)
    assert_no_axe_violations(axe_wcag_aa(page, "#proj-modal"), "新建项目弹窗")
    page.keyboard.press("Escape")
    page.wait_for_function("() => !document.querySelector('#proj-modal.show')")

    page.click("[data-act='openTaskModal']")
    page.wait_for_selector("#task-modal.show", timeout=10000)
    assert_no_axe_violations(axe_wcag_aa(page, "#task-modal"), "新建任务弹窗")


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_ai_settings_inputs_have_accessible_labels(ai_ui, theme):
    page, _, _, _ = ai_ui
    page.evaluate("theme => localStorage.setItem('kanban-theme', theme)", theme)
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector("[data-act='openAISettings']", timeout=20000)
    page.click("[data-act='openAISettings']")
    page.wait_for_selector("#ai-settings-modal.show", timeout=10000)
    assert_no_axe_violations(axe_wcag_aa(page, "#ai-settings-modal"), "AI 设置弹窗")


@pytest.mark.parametrize("key", ["Enter", " "])
def test_project_card_title_is_keyboard_operable(ui, key):
    page, api, _ = ui
    make_project(api, "键盘打开项目")
    page.reload(wait_until="domcontentloaded")
    title = page.locator(".pcard:has-text('键盘打开项目') [data-open-card]")
    title.focus()
    page.keyboard.press(key)
    page.wait_for_selector("#view-detail.active", timeout=10000)
    assert "键盘打开项目" in page.locator("#view-detail").inner_text()


def test_panel_title_button_collapses_without_nested_actions(ui):
    page, api, _ = ui
    project = make_project(api, "面板折叠项目")
    page.reload(wait_until="domcontentloaded")
    page.locator(f".pcard[data-pid='{project['id']}'] [data-open-card]").click()
    page.wait_for_selector("#view-detail.active", timeout=10000)
    trigger = page.locator("#kanban-panel > h3 > .panel-collapse-btn")
    trigger.click()
    page.wait_for_function("() => document.querySelector('#kanban-panel').classList.contains('collapsed')")
    assert trigger.get_attribute("aria-expanded") == "false"
    trigger.click()
    page.wait_for_function("() => !document.querySelector('#kanban-panel').classList.contains('collapsed')")
    assert trigger.get_attribute("aria-expanded") == "true"


def test_visible_controls_have_accessible_names(ui):
    """总览 + 详情两屏里每个可见控件的可访问名都不能为空。

    这一类缺陷用眼睛看不出来（图标按钮看着挺清楚），只有读屏用户会撞上 ——
    而它一旦漏，就是"这个按钮没法用"，不是"不好用"。
    """
    page, api, _ = ui
    pid = make_project(api, "可访问性项目", next_action="把可访问性补齐")["id"]
    api.post(f"/api/projects/{pid}/tasks", {"title": "可访问性任务", "status": "待办"})
    api.post(f"/api/projects/{pid}/tasks", {"title": "已完成任务", "status": "已完成"})
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)

    assert page.evaluate(_NAMES_PROBE) == [], \
        "总览上有可见控件没有可访问名：" + str(page.evaluate(_NAMES_PROBE))

    page.locator(".pcard").first.click()
    page.wait_for_selector("#view-detail.active", timeout=10000)
    assert page.evaluate(_NAMES_PROBE) == [], \
        "详情页上有可见控件没有可访问名：" + str(page.evaluate(_NAMES_PROBE))


def test_theme_toggle_switches_and_persists(ui):
    page, api, _ = ui
    before = page.evaluate("document.documentElement.dataset.theme || document.body.className")
    page.click("[data-act='toggleTheme']")
    page.wait_for_timeout(200)
    after = page.evaluate("document.documentElement.dataset.theme || document.body.className")
    assert after != before, "主题没切换"
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector("[data-act='openProjectModal']", timeout=15000)
    again = page.evaluate("document.documentElement.dataset.theme || document.body.className")
    assert again == after, "刷新后主题没保持"


# ---------------- 面板与容错 ----------------

def test_settings_and_recover_panel_open(ui):
    page, _, _ = ui
    page.click("[data-act='openAISettings']")
    page.wait_for_selector("[data-act='showRecoverable']", timeout=10000)
    page.click("[data-act='showRecoverable']")
    page.wait_for_selector("#recover-list", timeout=10000)
    # 面板是异步填充的：点击后先显示「加载中…」，等一次 /api/recoverable 回来才换成正文。
    # 以前这里"可见后立刻读 inner_text"，等于赌"本机 fetch 比断言快" —— 2026-10-18 的 CI run
    # （push 882c8cf）就这么红的：本地全绿、runner 上读到「加载中…」（复现：把 fetch 推迟 1.5s）。
    # 判据改成"等到正文真的出现"，与机器快慢无关；没等到就让下面那条断言给出读到的东西。
    try:
        page.wait_for_function(
            "() => /当前：\\d+ 个项目/.test(document.getElementById('recover-list').textContent)",
            timeout=15000)
    except Exception:                                          # noqa: BLE001
        pass
    text = page.locator("#recover-list").inner_text()
    assert re.search(r"当前：\d+ 个项目", text), f"恢复面板没等到正文：{text!r}"


# ---------------- AI 交互（起一个配了假端点的真服务） ----------------

@pytest.fixture(scope="module")
def ai_stub():
    from llm_stub import StubLLM

    stub = StubLLM().start()
    yield stub
    stub.stop()


@pytest.fixture
def ai_ui(tmp_path_factory, browser, ai_stub):
    """带假 LLM 端点的服务：AI 相关的交互（报告/指令/提炼/测连接）才能进浏览器层。

    桩跑在 pytest 进程里，服务在子进程里通过 127.0.0.1 调它 —— 走的是真 HTTP，
    既不消耗配额，也不改被测代码。
    """
    from conftest import _server_ctx

    ai_stub.reset()
    data_dir = tmp_path_factory.mktemp("kanban-e2e-ai")
    (data_dir / "config.json").write_text(json.dumps({"ai": {
        "endpoints": [ai_stub.endpoint("桩端点")],
        "active_model": "stub-model",
        "schedule": {"enabled": False, "frequency": "daily", "time": "09:00", "last_run": ""},
    }}, ensure_ascii=False), encoding="utf-8")

    with _server_ctx(data_dir, {"KANBAN_NO_SCHEDULER": "1"}) as (api, _proc):
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        page = ctx.new_page()
        errors: list[str] = []

        def on_console(m):
            # favicon 的 404 是浏览器自发的，与应用无关，别当失败
            if m.type == "error" and "favicon" not in m.text:
                errors.append(f"console.error: {m.text}")

        def on_response(r):
            if r.status >= 400 and "favicon" not in r.url:
                errors.append(f"HTTP {r.status}: {r.url}")

        page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        page.on("console", on_console)
        page.on("response", on_response)
        page.goto(api.base + "/", wait_until="domcontentloaded")
        page.wait_for_selector("[data-act='openProjectModal']", timeout=20000)
        try:
            yield page, api, ai_stub, errors
        finally:
            ctx.close()
        assert not errors, "前端出现 JS 报错或请求失败：\n" + "\n".join(errors)


def test_ai_report_renders_into_panel(ai_ui):
    page, api, stub, _ = ai_ui
    pid = make_project(api, "报告里的项目")["id"]
    stub.push_json({
        "summary": "整体节奏正常，注意补文档",
        "insights": [{"id": pid, "name": "报告里的项目", "health": 88, "reason": "推进稳定",
                      "risks": ["文档滞后"], "suggestions": [{"text": "补交接文档", "apply_to": "next_action"}]}],
        "global_suggestions": ["统一收口"],
    })
    open_header_menu(page, "openReport")
    page.wait_for_selector("#report-panel.show", timeout=15000)

    body = page.locator("#report-body")
    body.locator("text=整体节奏正常，注意补文档").first.wait_for(timeout=15000)
    assert "88" in body.inner_text(), "健康分没渲染出来"
    assert "文档滞后" in body.inner_text(), "风险项没渲染出来"


def test_ai_command_needs_confirmation_before_writing(ai_ui):
    """人工闸门：AI 解析出操作后**不能自动落库**，必须等用户点确认"""
    page, api, stub, _ = ai_ui
    pid = make_project(api, "指令目标项目")["id"]
    stub.push_json({"actions": [{"type": "create_task", "project_id": pid,
                                 "title": "指令加的任务", "desc": "来自自然语言"}],
                    "reply": "好的"})

    open_header_menu(page, "openAICmd")
    page.wait_for_selector("#cmd-input", timeout=10000)
    page.fill("#cmd-input", "给指令目标项目加个任务：指令加的任务")
    page.click("#cmd-send-btn")
    page.wait_for_selector("#cmd-exec-row:visible", timeout=15000)

    tasks = api.get(f"/api/projects/{pid}")[1]["tasks"]
    assert tasks == [], "还没确认就把任务写进去了 —— 人工闸门失效"

    page.click("[data-act='executeActions']")
    page.wait_for_selector("#cmd-chat:has-text('指令加的任务')", timeout=15000)
    tasks = api.get(f"/api/projects/{pid}")[1]["tasks"]
    assert [t["title"] for t in tasks] == ["指令加的任务"], "确认后应该真的落库"


def test_executing_the_same_ai_command_twice_creates_once(ai_ui):
    """「▶ 执行」连点两次不能把那批操作做两遍。

    AI 指令的创建类动作以前不带幂等键：一次解析结果点两下执行，项目/任务就成对出现，
    而重复项会跟着进交接包与拓扑序，事后只能靠"标题一样"手工分辨。
    现在同一次解析共享一个 batch_ref（第 i 条 = `ref:i`），第二次只是重放。
    """
    page, api, stub, _ = ai_ui
    pid = make_project(api, "指令重复执行的项目")["id"]
    stub.push_json({"actions": [
        {"type": "create_task", "project_id": pid, "title": "指令建的一条"},
        {"type": "create_project", "name": "指令建的项目"},
    ], "reply": "好"})
    open_header_menu(page, "openAICmd")
    page.wait_for_selector("#cmd-input", timeout=10000)
    page.fill("#cmd-input", "建一条任务，再顺手开一个叫「指令建的项目」的项目")
    page.click("#cmd-send-btn")
    page.wait_for_selector("#cmd-exec-row:visible", timeout=15000)

    page.eval_on_selector("[data-act='executeActions']", "el => { el.click(); el.click(); }")
    page.wait_for_timeout(1800)
    names = [p["name"] for p in api.get("/api/projects")[1]["projects"]]
    assert names.count("指令建的项目") == 1, f"项目被建了两遍：{names}"
    tasks = api.get(f"/api/projects/{pid}")[1]["tasks"]
    assert [t["title"] for t in tasks].count("指令建的一条") == 1, tasks


def test_ai_command_update_sends_a_patch_not_a_read_modify_put(ai_ui):
    """AI 指令改一个字段，不能再"读整份 → 改一处 → PUT 整份"。

    那次读发生在临界区外：期间智能体或桌面端写进这个项目的其它字段，会被这次
    带回来的旧值反向抹掉（约定 1 的形状）。现在只 PATCH 点名的那一个字段。
    """
    page, api, stub, _ = ai_ui
    pid = make_project(api, "指令只改进度的项目", handoff_note="这一句不该被牵连")["id"]
    stub.push_json({"actions": [{"type": "update_project", "project_id": pid,
                                 "field": "progress", "value": 66}], "reply": "好"})
    open_header_menu(page, "openAICmd")
    page.wait_for_selector("#cmd-input", timeout=10000)
    page.fill("#cmd-input", "把「指令只改进度的项目」进度改成 66%")
    page.click("#cmd-send-btn")
    page.wait_for_selector("#cmd-exec-row:visible", timeout=15000)

    put_seen = []
    page.on("request", lambda r: put_seen.append(r.method + " " + r.url)
            if r.method == "PUT" else None)
    page.click("[data-act='executeActions']")
    page.wait_for_selector("#cmd-chat:has-text('执行完成')", timeout=15000)
    p = api.get(f"/api/projects/{pid}")[1]
    assert p["progress"] == 66, p["progress"]
    assert p["handoff_note"] == "这一句不该被牵连", f"改进度牵连了别的字段：{p['handoff_note']}"
    assert not [u for u in put_seen if f"/api/projects/{pid}" in u], \
        f"单字段改动却发了整份 PUT：{put_seen}"


def test_ai_summarize_then_apply(ai_ui):
    """会话粘贴提炼：提炼结果要能一键落到项目上"""
    page, api, stub, _ = ai_ui
    pid = make_project(api, "提炼目标项目")["id"]
    page.reload(wait_until="domcontentloaded")            # fixture 先开了页面，新数据要刷新才可见
    page.wait_for_selector(".pcard", timeout=15000)
    stub.push_json({
        "summary": "聊了部署与回滚",
        "new_tasks": [{"title": "写部署文档", "desc": "含回滚步骤", "priority": "高", "status": "待办"}],
        "next_action": "先补部署文档",
        "handoff_note_updates": "部署走 CI",
    })

    page.locator(".pcard").first.click()
    page.wait_for_selector("#view-detail.active", timeout=10000)
    page.click("[data-act='openSummarize']")
    page.wait_for_selector("#summarize-text", timeout=10000)
    page.fill("#summarize-text", "我们决定用 CI 部署，回滚步骤要写进文档，下周一交付。" * 2)
    page.click("#summarize-btn")
    page.wait_for_selector("#summarize-result:visible", timeout=20000)
    assert "写部署文档" in page.locator("#summarize-result").inner_text()

    # 落地前有确认门（人工闸门）：现在弹的是站内模态，点「应用」才落库
    page.click("#summarize-apply-btn")
    confirm_in_app(page)
    page.wait_for_selector("#col-todo:has-text('写部署文档')", timeout=15000)
    detail = api.get(f"/api/projects/{pid}")[1]
    assert [t["title"] for t in detail["tasks"]] == ["写部署文档"]
    assert detail["next_action"] == "先补部署文档"


def test_applying_a_summary_twice_builds_the_tasks_once(ai_ui):
    """连点两次「✅ 应用到项目」不能把那批任务建两遍。

    2026-09-23 实盘查到的形状：`applySummarize` 结尾写死 `closeModal("summarize-modal")`，
    而会话捕获那个按钮在 **session-modal** 里 —— 弹窗不关、按钮还在，再点一次就是第二遍，
    交接说明也被追加两遍；而这条链建任务时不带幂等键。两层一起修：
    关的是发起那次应用的弹窗，任务键 = 本次提炼的 batch_ref + 序号。
    """
    page, api, stub, _ = ai_ui
    pid = make_project(api, "双击会建两遍的项目")["id"]
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    stub.push_json({
        "summary": "两件事", "new_tasks": [{"title": "接入回调", "priority": "高"},
                                           {"title": "补迁移脚本", "priority": "中"}],
        "next_action": "先接回调", "memories": [], "handoff_note_updates": "",
    })
    page.locator(".pcard").first.click()
    page.wait_for_selector("#view-detail.active", timeout=10000)
    page.click("[data-act='openSummarize']")
    page.wait_for_selector("#summarize-text", timeout=10000)
    page.fill("#summarize-text", "决定用事件驱动补回调，迁移脚本单独一轮交付，下周一验收。" * 2)
    page.click("#summarize-btn")
    page.wait_for_selector("#summarize-result:visible", timeout=20000)
    # 同一次事件循环里连发两次点击 = 手抖双击的真实形状（第一次还在 await 里）
    page.eval_on_selector("#summarize-apply-btn", "el => { el.click(); el.click(); }")
    confirm_in_app(page)
    page.wait_for_selector("#col-todo:has-text('接入回调')", timeout=15000)
    page.wait_for_timeout(1200)                     # 给第二次点击落盘的机会：它不该建出东西
    titles = [t["title"] for t in api.get(f"/api/projects/{pid}")[1]["tasks"]]
    assert sorted(titles) == ["接入回调", "补迁移脚本"], f"建出了重复任务：{titles}"
    # 而且应用完必须把弹窗关掉：按钮一直留在屏幕上，下一次误点只是时间问题
    assert page.locator("#summarize-modal").get_attribute("class").find("show") < 0, "弹窗没关"
    """设置面板的「测试连接」要走通（端点挂了很常见，这个按钮是排查入口）"""
    page, _, _, _ = ai_ui
    page.click("[data-act='openAISettings']")
    page.wait_for_selector("#ai-test-btn", timeout=10000)
    page.click("#ai-test-btn")
    page.wait_for_selector("#toast:has-text('连接成功')", timeout=15000)


# ---------------- 导出 / 导入（此前是死按钮） ----------------

def test_export_button_really_downloads(ui, tmp_path):
    """历史事故：导出按钮注册了 ACTIONS，但 exportData() 从未定义 —— 点了只有 ReferenceError。
    这条用例点真按钮、等真下载、再验文件内容（含"不能带密钥"）。"""
    page, api, _ = ui
    make_project(api, "要导出的项目")
    page.reload(wait_until="domcontentloaded")
    page.click("[data-act='openAISettings']")
    page.wait_for_selector("[data-act='exportData']", timeout=10000)

    with page.expect_download(timeout=15000) as dl:
        page.click("[data-act='exportData']")
    download = dl.value
    assert download.suggested_filename.startswith("kanban-data_")
    assert download.suggested_filename.endswith(".json")

    path = tmp_path / "downloaded.json"
    download.save_as(str(path))
    data = json.loads(path.read_text(encoding="utf-8"))
    assert [p["name"] for p in data["projects"]] == ["要导出的项目"]
    assert "api_keys" not in path.read_text(encoding="utf-8"), "导出文件里带了密钥字段"


def test_import_button_really_replaces_data(ui, tmp_path):
    """导入同样是死按钮：这个用例走完"选文件 → 确认 → 数据真的被替换"全流程"""
    page, api, _ = ui
    make_project(api, "导入前的项目")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)

    payload = {"app": "ai-kanban", "version": "1.0.0", "exported_at": "2026-09-15 10:00",
               "projects": [{"id": "imp1", "name": "导入进来的项目", "status": "进行中",
                             "priority": "高", "progress": 20, "tasks": []}]}
    file = tmp_path / "kanban-data.json"
    file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    page.click("[data-act='openAISettings']")
    page.wait_for_selector("[data-act='importData']", timeout=10000)
    page.click("[data-act='importData']")             # 触发隐藏的文件选择框
    page.set_input_files("#import-file", str(file))
    confirm_in_app(page)                              # 覆盖前有确认门（站内模态）

    page.wait_for_selector(".pcard:has-text('导入进来的项目')", timeout=15000)
    assert api.get("/api/projects")[1]["projects"][0]["name"] == "导入进来的项目"


# ---------------- 拖拽改状态 ----------------

def test_dragging_a_card_does_not_wipe_what_an_agent_wrote_in_between(ui):
    """详情页开着 → 智能体经 MCP 给这条任务补 refs/desc → 用户拖一列。

    以前拖拽发的是"从页面缓存里挑出的整条任务"做 PUT（`current` 只在打开详情时取过，
    页面也不轮询），于是对方刚写进去的 refs / depends_on / desc 被手里这份旧快照
    整体抹掉，界面只提示"已移至进行中 ✓"，journal 里也只看得到一次状态变化。
    实盘复现过（refs=[a.py] + desc → 拖一次 → refs=[] desc=''），修法是改发 PATCH。
    """
    page, api, _ = ui
    pid = make_project(api, "拖拽会牵连别人的项目")["id"]
    tid = api.post(f"/api/projects/{pid}/tasks", {"title": "被拖的这条"})[1]["id"]
    page.reload(wait_until="domcontentloaded")
    page.locator(".pcard").first.click()
    page.wait_for_selector("#view-detail.active", timeout=10000)
    page.wait_for_selector(".kcol.k-todo .tcard", timeout=10000)

    # 页面快照取过之后，另一个写入方（智能体走的就是这条 PATCH/patch_task 路径）补了内容
    api.patch(f"/api/tasks/{tid}", {"refs": ["app/main.py:42"], "desc": "智能体补的上下文"})
    page.drag_and_drop(".kcol.k-todo .tcard", ".kcol.k-doing")
    page.wait_for_selector(".kcol.k-doing:has-text('被拖的这条')", timeout=15000)

    after = api.get("/api/tasks/" + tid)[1]["task"]
    assert after["status"] == "进行中", f"拖拽没生效：{after['status']}"
    assert after["refs"] == ["app/main.py:42"], f"拖一次卡片把别人写的 refs 抹了：{after['refs']}"
    assert after["desc"] == "智能体补的上下文", after["desc"]


def test_drag_task_between_columns(ui):
    """四列看板拖拽：把任务从「待办」拖到「进行中」，状态要真的落到服务端"""
    page, api, _ = ui
    pid = make_project(api, "拖拽项目")["id"]
    api.post(f"/api/projects/{pid}/tasks", {"title": "拖我一把", "status": "待办"})
    page.reload(wait_until="domcontentloaded")
    page.locator(".pcard").first.click()
    page.wait_for_selector("#view-detail.active", timeout=10000)
    page.wait_for_selector(".kcol.k-todo .tcard", timeout=10000)

    # 列是 class 不是 id：k-todo / k-doing 挂在 .kcol 上
    page.drag_and_drop(".kcol.k-todo .tcard", ".kcol.k-doing")
    page.wait_for_selector(".kcol.k-doing:has-text('拖我一把')", timeout=15000)
    tasks = api.get(f"/api/projects/{pid}")[1]["tasks"]
    assert tasks[0]["status"] == "进行中", f"拖拽没落库：{tasks[0]['status']}"


# ---------------- 触屏拖拽（2026-11-30 体验轮二批） ----------------
# HTML5 DnD 在触摸设备上根本不触发，bindTouchDnD 补的触屏路径用合成 pointer 事件验：
# 判定逻辑全挂在 pointer 事件上（pointerType === "touch"），合成序列验的就是它本身。

_TOUCH_BASE = ("{bubbles: true, cancelable: true, pointerId: 7, "
               "pointerType: 'touch', isPrimary: true}")


def _touch_down(page, x, y):
    page.evaluate("([x, y]) => { const el = document.elementFromPoint(x, y) || document.body;"
                  f"  el.dispatchEvent(new PointerEvent('pointerdown', {{...{_TOUCH_BASE}, clientX: x, clientY: y}})); }}",
                  [x, y])


def _touch_move(page, x, y):
    page.evaluate("([x, y]) => { const el = document.elementFromPoint(x, y) || document.body;"
                  f"  el.dispatchEvent(new PointerEvent('pointermove', {{...{_TOUCH_BASE}, clientX: x, clientY: y}})); }}",
                  [x, y])


def _touch_up(page, x, y):
    page.evaluate("([x, y]) => { const el = document.elementFromPoint(x, y) || document.body;"
                  f"  el.dispatchEvent(new PointerEvent('pointerup', {{...{_TOUCH_BASE}, clientX: x, clientY: y}})); }}",
                  [x, y])


def test_touch_long_press_drag_moves_the_card_and_swallows_the_click(ui):
    """触屏长按拖拽全链路：长按 350ms 起拖 → 跟手幽灵卡 → 移到目标列 → 松手落库。

    两个硬判据：
    ① 状态真的落到服务端（落点与鼠标拖拽是同一个 moveTaskTo，不许有第二套答案）；
    ② 拖完合成的 click 必须被吃掉 —— 否则拖完一张卡就弹出它的编辑窗，触屏用户
       每拖一次都被弹一次。suppressClick 是这条路径存在的主要理由之一。
    """
    page, api, _ = ui
    pid = make_project(api, "触屏拖拽项目")["id"]
    api.post(f"/api/projects/{pid}/tasks", {"title": "长按拖我", "status": "待办"})
    page.reload(wait_until="domcontentloaded")
    page.locator(".pcard").first.click()
    page.wait_for_selector("#view-detail.active", timeout=10000)
    page.wait_for_selector(".kcol.k-todo .tcard", timeout=10000)

    card = page.locator(".kcol.k-todo .tcard").first
    card.scroll_into_view_if_needed()
    c = card.bounding_box()
    t = page.locator(".kcol.k-doing").bounding_box()
    x0, y0 = c["x"] + c["width"] / 2, c["y"] + min(c["height"] / 2, 20)   # 点在卡上半部，别落在内部按钮上
    x1, y1 = t["x"] + t["width"] / 2, t["y"] + t["height"] / 2

    _touch_down(page, x0, y0)
    page.wait_for_timeout(120)                       # 不足长按阈值：还不许起拖
    assert page.evaluate("() => !document.querySelector('.touch-ghost')"), "长按未到就起了拖（阈值失效）"
    page.wait_for_timeout(450)                       # 越过 350ms 阈值
    _touch_move(page, x0 + (x1 - x0) * 0.5, y0 + (y1 - y0) * 0.5)
    assert page.evaluate("() => !!document.querySelector('.touch-ghost')"), "长按后没出现跟手幽灵卡"
    assert page.evaluate("() => !!document.querySelector('.tcard.touch-dragging')"), "原卡没有进入拖拽视觉态"
    _touch_move(page, x1, y1)
    _touch_up(page, x1, y1)

    # 浏览器会在 pointerup 后 ~10ms 内合成 click（远在 120ms 抑制窗之内）——
    # 测试在同一窗口里手工派发，验的就是抑制逻辑本身。卡可能还挂在待办列
    # （PATCH 在路上）也可能已被重画进目标列，两处都试；都没有 = 用例时序失效，响亮地红。
    page.wait_for_timeout(30)
    dispatched = page.evaluate(
        "() => { const el = document.querySelector('.kcol.k-todo .tcard, .kcol.k-doing .tcard');"
        "  if (!el) return false;"
        "  el.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true}));"
        "  return true; }")
    assert dispatched, "派发 click 时两列都没有卡——用例时序失效（重画赶在了派发前），请调大上面的等待"
    page.wait_for_timeout(300)
    assert page.locator("#task-modal.show").count() == 0, "拖完合成的 click 打开了任务弹窗（suppressClick 失效）"

    page.wait_for_selector("#col-doing:has-text('长按拖我')", timeout=15000)
    assert page.evaluate("() => !document.querySelector('.touch-ghost')"), "松手后幽灵卡没收走"
    tasks = api.get(f"/api/projects/{pid}")[1]["tasks"]
    assert tasks[0]["status"] == "进行中", f"触屏拖拽没落库：{tasks[0]['status']}"


def test_touch_short_tap_still_opens_the_task_modal(ui):
    """短按（不足长按阈值）不许起拖，而且点按要照常打开任务弹窗——

    长按路径不得干扰既有点按行为：suppressClick 只在真拖过之后置位。
    （合成 pointer 序列不会自动产生 click，所以这里显式派发一次，
    验的是「短按序列之后 suppress 没被误置位」这半边。）
    """
    page, api, _ = ui
    pid = make_project(api, "触屏点按项目")["id"]
    api.post(f"/api/projects/{pid}/tasks", {"title": "点我开编辑", "status": "待办"})
    page.reload(wait_until="domcontentloaded")
    page.locator(".pcard").first.click()
    page.wait_for_selector("#view-detail.active", timeout=10000)
    page.wait_for_selector(".kcol.k-todo .tcard", timeout=10000)

    card = page.locator(".kcol.k-todo .tcard").first
    card.scroll_into_view_if_needed()
    c = card.bounding_box()
    x0, y0 = c["x"] + c["width"] / 2, c["y"] + min(c["height"] / 2, 20)
    _touch_down(page, x0, y0)
    page.wait_for_timeout(120)                       # 不足 350ms：普通点按
    _touch_up(page, x0, y0)
    assert page.evaluate("() => !document.querySelector('.touch-ghost')"), "短按起了拖"
    assert page.evaluate("() => !document.querySelector('.tcard.touch-dragging')"), "短按把原卡标成了拖拽态"

    page.evaluate("() => document.querySelector('.kcol.k-todo .tcard')"
                  ".dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true}))")
    page.wait_for_selector("#task-modal.show", timeout=10000)
    assert "点我开编辑" in page.locator("#t-title").input_value(), "点按打开的弹窗不是这条任务"


def test_pages_handle_empty_board(ui):
    """空看板（用户把示例删光）不能让界面报错或白屏"""
    page, api, _ = ui
    for p in api.get("/api/projects")[1]["projects"]:
        api.delete(f"/api/projects/{p['id']}")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector("[data-act='openProjectModal']", timeout=15000)
    page.wait_for_timeout(500)
    assert "还没有项目" in page.locator("body").inner_text() or page.locator(".pcard").count() == 0


def test_search_with_no_match_does_not_claim_the_board_is_empty(ui):
    """手里有项目、搜索打了个不匹配的词，界面以前大字宣布「还没有项目，点右上角新建」
    —— 看着就像数据被谁清空了。三种"屏幕上没卡片"（真没项目 / 筛选空 / 搜索不匹配）
    必须分开说。
    """
    page, api, _ = ui
    make_project(api, "对账用甲项目")
    make_project(api, "对账用乙项目")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    page.fill("#search", "zzz这个词不可能匹配zzz")
    page.wait_for_timeout(900)                      # 搜索是防抖的
    body = page.locator("body").inner_text()
    assert page.locator(".pcard").count() == 0
    assert "还没有项目" not in body, "搜不到却宣布用户没有项目：" + body[:200]
    assert "没有匹配" in body, "没说出「是没有匹配」这件事：" + body[:200]


def test_progress_vs_tasks_verdict_shows_without_a_repo_path(ui):
    """「进度写 90% 却一条任务没完成」这条判据一个 git 字段都不碰。

    以前 `realityVerdicts` 开头就是 `if (!p.repo_path) return [...]`，把这条与 git
    无关的判据一起挡掉了 —— 而"没填代码路径"恰恰是多数项目的常态，
    最需要有人指出进度对不上的那些项目反而永远听不到。
    """
    page, api, _ = ui
    p = make_project(api, "没填仓库路径却写了90", progress=90)
    for title in ("还没动的任务一", "还没动的任务二", "还没动的任务三"):
        api.post(f"/api/projects/{p['id']}/tasks",
                 {"title": title, "status": "待办", "priority": "中"})
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    page.locator(".pcard").first.click()
    page.wait_for_selector("#view-detail.active", timeout=10000)
    page.wait_for_function(
        "() => { const v = document.querySelectorAll('#reality-verdicts .verdict');"
        "  return v.length >= 1 && !/正在核对|读取中/.test(v[0].innerText); }", timeout=15000)
    txt = page.locator("#reality-verdicts").inner_text()
    assert "进度条写 90%" in txt, f"与 git 无关的那句判据没出现：{txt[:200]}"
    assert "没填代码路径" in txt, f"没交代清楚这一条只对着看板自己核：{txt[:200]}"


def test_task_sort_reorders_cards(ui):
    """切换排序后卡片顺序要真的变（默认顺序是新建在前）"""
    page, api, _ = ui
    p = make_project(api, "排序检查项目")
    api.post(f"/api/projects/{p['id']}/tasks", {"title": "高优先任务", "status": "待办", "priority": "高"})
    api.post(f"/api/projects/{p['id']}/tasks", {"title": "低优先任务", "status": "待办", "priority": "低"})
    page.reload(wait_until="domcontentloaded")

    page.click(".pcard:has-text('排序检查项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    page.wait_for_selector("#col-todo .tcard", timeout=10000)

    first_before = page.locator("#col-todo .tcard .tt").first.inner_text()
    assert "低优先" in first_before, f"默认应是新建在前，实际首张：{first_before}"

    page.select_option("#task-sort", "priority")
    first_after = page.locator("#col-todo .tcard .tt").first.inner_text()
    assert "高优先" in first_after, f"按优先级排序后高优先应在前，实际首张：{first_after}"


def test_task_table_view_filters_sorts_and_opens_task(ui):
    page, api, _ = ui
    p = make_project(api, "表格视图项目")
    api.post(f"/api/projects/{p['id']}/tasks", {"title": "高优先表格任务", "priority": "高", "agent": "claude"})
    api.post(f"/api/projects/{p['id']}/tasks", {"title": "低优先表格任务", "priority": "低", "agent": "codex"})
    page.reload(wait_until="domcontentloaded")
    page.click(".pcard:has-text('表格视图项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)

    page.click("[data-act='setTaskView'][data-arg='table']")
    page.wait_for_selector("#task-view-table", state="visible", timeout=10000)
    assert page.locator("#task-table-body tr").count() == 2
    badge_bg = page.locator("#task-table-body .badge").first.evaluate("e => getComputedStyle(e).backgroundColor")
    assert badge_bg not in ("rgba(0, 0, 0, 0)", "transparent"), "任务状态徽章没有样式"
    assert page.locator("#task-view-tab-table").get_attribute("aria-selected") == "true"
    assert not page.locator("#kanban-board").is_visible()
    assert page.locator("#task-view-board").is_hidden()
    assert page.locator("#task-view-gantt").is_hidden()

    page.fill("#task-search", "低优先")
    page.wait_for_function("() => document.querySelectorAll('#task-table-body tr').length === 1")
    assert "低优先表格任务" in page.locator("#task-table-body").inner_text()
    page.click("#task-table-body [data-act='openTask']")
    page.wait_for_selector("#task-modal.show", timeout=10000)
    assert page.input_value("#t-title") == "低优先表格任务"
    page.keyboard.press("Escape")
    page.wait_for_selector("#task-modal", state="hidden", timeout=10000)

    page.click("#task-clear-filters")
    page.wait_for_function("() => document.querySelectorAll('#task-table-body tr').length === 2")
    page.select_option("#task-sort", "priority")
    assert "高优先表格任务" in page.locator("#task-table-body tr").first.inner_text()
    assert_no_axe_violations(axe_wcag_aa(page, "#task-view-table"), "任务表格")


def test_task_gantt_view_shows_dependencies_and_unscheduled_tasks(ui):
    from datetime import date, timedelta

    page, api, _ = ui
    p = make_project(api, "甘特视图项目")
    today = date.today()
    _, first = api.post(f"/api/projects/{p['id']}/tasks", {
        "title": "前置任务", "due_date": (today + timedelta(days=4)).isoformat()})
    _, second = api.post(f"/api/projects/{p['id']}/tasks", {
        "title": "后续任务", "due_date": (today + timedelta(days=9)).isoformat(),
        "depends_on": [first["id"]]})
    _, unscheduled = api.post(f"/api/projects/{p['id']}/tasks", {"title": "待排期任务"})
    page.reload(wait_until="domcontentloaded")
    page.click(".pcard:has-text('甘特视图项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)

    page.click("[data-act='setTaskView'][data-arg='gantt']")
    page.wait_for_selector("#task-view-gantt", state="visible", timeout=10000)
    page.wait_for_selector(".gantt-bar", state="visible", timeout=10000)
    assert page.locator(".gantt-bar").count() == 2
    assert "待排期任务" in page.locator("#gantt-unscheduled").inner_text()
    assert unscheduled["title"] in page.locator("#gantt-unscheduled").inner_text()
    link = page.locator(".gantt-dep-link")
    assert link.count() == 1
    assert link.get_attribute("data-from") == first["id"]
    assert link.get_attribute("data-to") == second["id"]
    page.fill("#task-search", "后续任务")
    page.wait_for_function("() => document.querySelectorAll('.gantt-bar').length === 1")
    missing = page.locator(".gantt-dep-link.is-missing")
    assert missing.count() == 1
    assert missing.get_attribute("data-from") == first["id"]
    page.click("#task-clear-filters")
    page.wait_for_function("() => document.querySelectorAll('.gantt-bar').length === 2")
    page.click(f".gantt-bar[data-arg='{second['id']}']")
    page.wait_for_selector("#task-modal.show", timeout=10000)
    assert page.input_value("#t-title") == "后续任务"
    page.keyboard.press("Escape")
    page.wait_for_selector("#task-modal", state="hidden", timeout=10000)
    assert_no_axe_violations(axe_wcag_aa(page, "#task-view-gantt"), "甘特视图")


def test_gantt_keeps_short_bars_proportional_and_ticks_inside_axis(ui):
    from datetime import date, timedelta

    page, api, _ = ui
    p = make_project(api, "甘特刻度项目")
    today = date.today()
    _, far = api.post(f"/api/projects/{p['id']}/tasks", {
        "title": "十年任务", "due_date": (today + timedelta(days=3650)).isoformat()})
    _, one_day = api.post(f"/api/projects/{p['id']}/tasks", {
        "title": "一天任务", "due_date": today.isoformat()})
    _, overdue = api.post(f"/api/projects/{p['id']}/tasks", {
        "title": "昨天到期", "due_date": (today - timedelta(days=1)).isoformat()})
    page.reload(wait_until="domcontentloaded")
    page.click(".pcard:has-text('甘特刻度项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    page.click("[data-act='setTaskView'][data-arg='gantt']")
    page.wait_for_function("() => document.querySelectorAll('.gantt-bar').length === 3")

    metrics = page.evaluate("""ids => {
      const box = id => document.querySelector(`.gantt-bar[data-arg="${id}"]`).getBoundingClientRect();
      const axis = document.querySelector('.gantt-axis').getBoundingClientRect();
      const ticks = [...document.querySelectorAll('.gantt-tick')].map(el => el.getBoundingClientRect());
      const one = document.querySelector(`.gantt-bar[data-arg="${ids.one}"]`);
      const oneStyle = getComputedStyle(one);
      return {
        oneDayWidth: box(ids.one).width,
        oneStyleWidth: one.style.width,
        oneComputedWidth: oneStyle.width,
        oneMinWidth: oneStyle.minWidth,
        onePadding: oneStyle.padding,
        oneLeft: one.style.left,
        trackWidth: one.parentElement.getBoundingClientRect().width,
        trackLeft: one.parentElement.getBoundingClientRect().left,
        trackRight: one.parentElement.getBoundingClientRect().right,
        firstTickAligned: Math.abs(ticks[0].left - one.parentElement.getBoundingClientRect().left) <= 1,
        lastTickAligned: Math.abs(ticks[ticks.length - 1].right - one.parentElement.getBoundingClientRect().right) <= 1,
        todayInsideTrack: (() => {
          const line = document.querySelector('.gantt-today-line');
          if (!line) return true;
          const x = line.getBoundingClientRect().left;
          return x >= one.parentElement.getBoundingClientRect().left && x <= one.parentElement.getBoundingClientRect().right;
        })(),
        todayOverdue: document.querySelector(`.gantt-bar[data-arg="${ids.one}"]`).classList.contains('is-overdue'),
        overdue: document.querySelector(`.gantt-bar[data-arg="${ids.overdue}"]`).classList.contains('is-overdue'),
        firstTickInside: ticks[0].left >= axis.left - 0.5,
        lastTickInside: ticks[ticks.length - 1].right <= axis.right + 0.5
      };
    }""", {"one": one_day["id"], "overdue": overdue["id"]})
    assert metrics["oneDayWidth"] <= 3, metrics
    assert metrics["todayOverdue"] is False, metrics
    assert metrics["overdue"] is True, metrics
    assert metrics["firstTickInside"] and metrics["lastTickInside"], metrics
    assert metrics["firstTickAligned"] and metrics["lastTickAligned"], metrics
    assert metrics["todayInsideTrack"], metrics


def test_task_view_tabs_support_arrow_keys_and_persist(ui):
    page, api, _ = ui
    make_project(api, "视图键盘项目")
    page.reload(wait_until="domcontentloaded")
    page.click(".pcard:has-text('视图键盘项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    board_tab = page.locator("#task-view-tab-board")
    board_tab.focus()
    page.keyboard.press("ArrowRight")
    assert page.locator("#task-view-tab-table").get_attribute("aria-selected") == "true"
    page.keyboard.press("ArrowRight")
    assert page.locator("#task-view-tab-gantt").get_attribute("aria-selected") == "true"
    page.reload(wait_until="domcontentloaded")
    page.click(".pcard:has-text('视图键盘项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    assert page.locator("#task-view-tab-gantt").get_attribute("aria-selected") == "true"
    assert page.locator("#task-view-gantt").is_visible()


def test_task_views_do_not_overflow_the_mobile_page(ui):
    from datetime import date, timedelta

    page, api, _ = ui
    p = make_project(api, "移动视图项目")
    api.post(f"/api/projects/{p['id']}/tasks", {
        "title": "移动端任务", "due_date": (date.today() + timedelta(days=2)).isoformat()})
    page.set_viewport_size({"width": 390, "height": 844})
    page.reload(wait_until="domcontentloaded")
    page.click(".pcard:has-text('移动视图项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    for view in ("table", "gantt"):
        page.click(f"[data-act='setTaskView'][data-arg='{view}']")
        page.wait_for_selector(f"#task-view-{view}", state="visible", timeout=10000)
        overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        assert overflow <= 1, f"{view} 视图在 390px 下把整页撑宽了 {overflow}px"
        if view == "gantt":
            aligned = page.evaluate("""() => {
              const tick = document.querySelector('.gantt-tick').getBoundingClientRect();
              const track = document.querySelector('.gantt-track').getBoundingClientRect();
              return Math.abs(tick.left - track.left) <= 1;
            }""")
            assert aligned, "移动端甘特刻度没有对齐右侧时间轴"


def test_saved_view_roundtrip_save_apply_delete(ui):
    """保存筛选为视图 → 切换筛选 → 应用视图恢复 → 删除视图。
    视图菜单是总览卡片的过滤条件快照，保存/应用/删除三条路径都要真的能用。"""
    page, api, _ = ui
    make_project(api, "视图检查甲", status="进行中")
    make_project(api, "视图检查乙", status="已完成")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)

    # 1) 保存当前筛选（已完成）+ 搜索词为命名视图
    page.click(".filter-bar .chip:has-text('已完成')")
    page.fill("#search", "视图检查")
    page.wait_for_function("() => document.querySelectorAll('.pcard').length === 1", timeout=10000)
    page.click("[data-act='toggleViewForm']")
    page.fill("#view-name", "只看已完成")
    page.click("[data-act='saveView']")
    page.wait_for_function("() => document.querySelector('#toast .toast-item.show') "
                           "&& document.getElementById('toast').textContent.includes('已保存')", timeout=10000)
    assert page.locator("#view-sel option").count() == 2, "下拉里应有「视图」占位 + 新视图"

    # 记录该视图的 option value，后面应用与删除都靠它
    vid = page.locator("#view-sel option").nth(1).get_attribute("value")
    assert vid

    # 2) 换一个筛选（全部——甲乙两张卡都回来）并清空搜索，再从视图下拉切回
    #    → chip、搜索词、卡片数都该回到已保存的快照（q 维度也要恢复）
    page.click(".filter-bar .chip:has-text('全部')")
    page.fill("#search", "")
    page.wait_for_function("() => document.querySelectorAll('.pcard').length === 2", timeout=10000)

    page.select_option("#view-sel", vid)
    page.wait_for_function("() => document.querySelector('.filter-bar .chip.active').textContent === '已完成'",
                           timeout=10000)
    page.wait_for_function("() => document.getElementById('search').value === '视图检查'", timeout=10000)
    page.wait_for_function("() => document.querySelectorAll('.pcard').length === 1", timeout=10000)

    page.click("[data-act='toggleViewForm']")        # 删除按钮在折叠的表单里
    page.click("[data-act='deleteView']")
    confirm_in_app(page)                             # deleteView 前有确认门（站内模态）
    page.wait_for_function("() => document.querySelectorAll('#view-sel option').length === 1", timeout=10000)
    assert "只看已完成" not in page.locator("#view-sel").inner_html(), "视图删除后选项仍在"
    page.wait_for_function("() => document.querySelector('#toast .toast-item.show') "
                           "&& document.getElementById('toast').textContent.includes('视图已删除')", timeout=10000)


def test_today_panel_lists_tasks_and_jumps_to_project(ui):
    """跨项目待办：点开能看到任务，点一条直接跳到它的项目"""
    page, api, _ = ui
    p = make_project(api, "今日面板项目")
    api.post(f"/api/projects/{p['id']}/tasks", {"title": "今日可做任务", "status": "待办", "priority": "高"})
    page.reload(wait_until="domcontentloaded")

    page.click("[data-act='openToday']")
    page.wait_for_selector("#today-modal.show", timeout=10000)
    # 正文是 openToday 异步拉回来的：模态先 .show、内容后到 —— 等内容再断言，
    # 别赌本机 fetch 比断言快（本仓库 E2E 假红的头号形状，修法见 AGENTS.md CI 教训）
    page.wait_for_function(
        "() => document.getElementById('today-body').innerText.includes('今日可做任务')", timeout=10000)

    page.click("[data-act='gotoTask']")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    assert "今日面板项目" in page.locator("#view-detail").inner_text()


def test_task_statuses_land_in_their_own_column(ui):
    """五列各归各位。

    曾经 renderDetail 拿「项目」状态白名单（规划中/进行中/已暂停/已完成）去筛「任务」状态，
    于是「阻塞」不在集合里 → 被兜底塞进待办列，阻塞列永远是空的；
    而套件里此前没有任何用例看过 #col-blocked，所以每次回归都全绿。
    2026-10-01 加第五列「待审查」：Agent 干完活到人验收之间的中间态，应与其余状态一样落在自己的列。
    """
    page, api, _ = ui
    p = make_project(api, "五列归位项目")
    for title, st in [("待办的", "待办"), ("在做的", "进行中"),
                      ("等验收的", "待审查"), ("做完的", "已完成"), ("卡住的", "阻塞")]:
        api.post(f"/api/projects/{p['id']}/tasks", {"title": title, "status": st})
    page.reload(wait_until="domcontentloaded")

    page.click(".pcard:has-text('五列归位项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    for col, title in (("col-todo", "待办的"), ("col-doing", "在做的"),
                       ("col-review", "等验收的"), ("col-done", "做完的"), ("col-blocked", "卡住的")):
        page.wait_for_selector("#" + col + " .tcard", timeout=10000)
        text = page.locator("#" + col).inner_text()
        assert title in text, f"「{title}」应落在 #{col}，该列实际内容：{text[:80]}"


def test_delete_task_from_task_modal(ui):
    """任务只有编辑入口、没有删除入口 —— 后端 DELETE /api/tasks/{tid} 早就有了，UI 却点不到"""
    page, api, _ = ui
    p = make_project(api, "可删任务项目")
    tid = api.post(f"/api/projects/{p['id']}/tasks", {"title": "多余的任务"})[1]["id"]
    page.reload(wait_until="domcontentloaded")
    page.click(".pcard:has-text('可删任务项目')")
    page.wait_for_selector("#col-todo .tcard", timeout=10000)

    page.click("#col-todo .tcard")
    page.wait_for_selector("#task-modal.show", timeout=10000)
    page.wait_for_selector("#t-delete:visible", timeout=10000)

    # 新建态不给删除入口（没有可删的对象，也容易误点）
    page.click("#task-modal [data-act='closeModal']")
    page.click("[data-act='openTaskModal']")
    page.wait_for_selector("#task-modal.show", timeout=10000)
    assert not page.locator("#t-delete").is_visible(), "新建任务时不该出现删除按钮"
    page.click("#task-modal [data-act='closeModal']")

    page.click("#col-todo .tcard")
    page.wait_for_selector("#task-modal.show", timeout=10000)
    page.click("[data-act='deleteTask']")
    page.wait_for_selector("#confirm-modal.show", timeout=10000)
    assert "删除任务「" in page.locator("#confirm-text").text_content(), \
        "确认弹窗没说清要删的是哪条任务"
    page.click("#confirm-ok")
    page.wait_for_selector("#col-todo .tcard", state="detached", timeout=15000)
    assert api.get(f"/api/projects/{p['id']}")[1]["tasks"] == []


def test_deleted_task_can_be_undone_from_the_toast(ui):
    """误删的救星（2026-11-30 二批）：删除后 toast 里有「撤销」按钮，
    点它任务原样回板 —— 60 秒撤销窗口的界面链路真浏览器走通。"""
    page, api, _ = ui
    p = make_project(api, "可撤销删除项目")
    tid = api.post(f"/api/projects/{p['id']}/tasks", {"title": "误删的任务"})[1]["id"]
    api.post(f"/api/tasks/{tid}/journal", {"text": "这条日志撤销后必须也回来"})
    page.reload(wait_until="domcontentloaded")
    page.click(".pcard:has-text('可撤销删除项目')")
    page.wait_for_selector("#col-todo .tcard", timeout=10000)

    page.click("#col-todo .tcard")
    page.wait_for_selector("#task-modal.show", timeout=10000)
    page.click("[data-act='deleteTask']")
    page.wait_for_selector("#confirm-modal.show", timeout=10000)
    page.click("#confirm-ok")
    page.wait_for_selector("#col-todo .tcard", state="detached", timeout=15000)

    # 删除 toast 上长着「撤销」按钮：点它
    undo = page.locator("#toast .toast-item").filter(has_text="已删除任务").locator(".toast-act")
    page.wait_for_selector("#toast .toast-act:visible", timeout=10000)
    undo.first.click()

    page.wait_for_selector("#col-todo:has-text('误删的任务')", timeout=15000)
    _, proj = api.get(f"/api/projects/{p['id']}")
    back = [t for t in proj["tasks"] if t["id"] == tid]
    assert back and back[0]["journal"], "撤销后任务回了但过程记录丢了（假恢复）"
    assert "这条日志撤销后必须也回来" in json.dumps(back[0]["journal"], ensure_ascii=False)
    # 恢复成功也要播报到 aria-live 区域（约定 14：结果必须出得了一个弹窗/气泡的当下）
    assert "已恢复" in page.locator("#toast").text_content()


def test_ai_action_type_cannot_inject_markup(ai_ui):
    """AI 返回的 op type 会被拼进弹窗标签：不在白名单里也必须只是文字，不能变成节点"""
    page, api, stub, _ = ai_ui
    pid = make_project(api, "指令注入靶")["id"]
    stub.push_json({"actions": [{"type": '"><img id=tag-probe src=x>',
                                 "project_id": pid, "title": "注入探针"}], "reply": "r"})
    open_header_menu(page, "openAICmd")
    page.wait_for_selector("#cmd-input", timeout=10000)
    page.fill("#cmd-input", "随便下个指令")
    page.click("#cmd-send-btn")
    page.wait_for_selector("#cmd-exec-row:visible", timeout=15000)
    assert page.locator("#tag-probe").count() == 0, "模型返回的 type 被当 HTML 渲染了"
    text = page.locator("#cmd-chat").inner_text()
    assert "未知操作" in text, f"没走到未知 type 的渲染分支，用例是空转：{text[:150]}"
    assert "注入探针" in text, "确认列表里没有这条操作，用例同样是空转"


def test_ai_suggested_priority_cannot_inject_markup(ai_ui):
    """提炼建议里的优先级会拼进 class 名（pri-高）：过白名单后只能是 高/中/低"""
    page, api, stub, _ = ai_ui
    make_project(api, "提炼注入靶")
    stub.push_json({
        "summary": "s", "next_action": "n",
        "new_tasks": [{"title": "带毒优先级的任务",
                       "priority": '"><img id=pri-probe src=x>'}],
    })
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    page.locator(".pcard").first.click()
    page.wait_for_selector("#view-detail.active", timeout=10000)
    page.click("[data-act='openSummarize']")
    page.wait_for_selector("#summarize-text", timeout=10000)
    page.fill("#summarize-text", "决定用 CI 部署，回滚步骤写进文档，下周一交付。" * 2)
    page.click("#summarize-btn")
    page.wait_for_selector("#summarize-result:visible", timeout=20000)
    assert page.locator("#pri-probe").count() == 0, "AI 给的优先级被当 HTML 渲染了"
    assert "带毒优先级的任务" in page.locator("#summarize-result").inner_text()


def test_package_modal_shows_context_budget(ui):
    """交接包弹窗要报"约 N 行 / X KB"，超阈值变红：模型读不完的东西不该越长越负责"""
    page, api, _ = ui
    p = make_project(api, "预算条项目", background="背景说明一行\n" * 400)
    page.reload(wait_until="domcontentloaded")
    page.click(f".pcard:has-text('预算条项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)

    page.click("[data-act='openHandoffPackage']")
    page.wait_for_selector("#package-modal.show", timeout=15000)
    text = page.locator("#package-budget").inner_text()
    assert "行" in text and "KB" in text, text
    assert page.locator("#package-content").input_value().count("\n") > 300
    # 过载档要变红（inline style 上就是 var(--red)，不依赖计算样式的写法差异）
    page.wait_for_function(
        "() => document.getElementById('package-budget').style.color === 'var(--red)'",
        timeout=5000)


def test_package_budget_stays_quiet_for_short_package(ui):
    """正常长度不该在弹窗里堆一句废话"""
    page, api, _ = ui
    make_project(api, "短包项目", background="就一行背景。")
    page.reload(wait_until="domcontentloaded")
    page.click(".pcard:has-text('短包项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    page.click("[data-act='openHandoffPackage']")
    page.wait_for_selector("#package-modal.show", timeout=15000)
    text = page.locator("#package-budget").inner_text()
    assert "行" in text and "KB" in text, text
    assert "过长" not in text and "偏长" not in text, text
    assert page.locator("#package-budget").evaluate("e => e.style.color") == "var(--text-faint)"


def test_reminder_banner_does_not_break_viewport_height(ui):
    """横幅出现时页面应当仍然恰好占满视口：以前两个视图按 calc(100vh - 定值) 算高度，
    横幅一出现就多出一条页面级滚动条，看板最底下一排被裁到看不见。"""
    from datetime import date, timedelta

    page, api, _ = ui
    past = (date.today() - timedelta(days=3)).isoformat()
    p = make_project(api, "逾期布局项目")
    api.post(f"/api/projects/{p['id']}/tasks", {"title": "早该做完的", "due_date": past})
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector("#remind-banner:visible", timeout=15000)

    var = page.evaluate("getComputedStyle(document.documentElement)"
                        ".getPropertyValue('--banner-h')").strip()
    assert var.endswith("px") and float(var[:-2]) > 20, f"横幅高度没写回变量：{var!r}"
    overflow = page.evaluate("document.documentElement.scrollHeight - window.innerHeight")
    assert overflow <= 1, f"横幅出现后整页溢出 {overflow}px（第二条滚动条）"

    page.click("[data-act='dismissReminder']")
    page.wait_for_selector("#remind-banner", state="hidden", timeout=10000)
    assert page.evaluate("getComputedStyle(document.documentElement)"
                         ".getPropertyValue('--banner-h')").strip() == "0px"
    assert page.evaluate("document.documentElement.scrollHeight - window.innerHeight") <= 1


def test_detail_view_skips_rebuilding_the_hidden_overview(ui):
    """详情页里每次保存任务/改状态都会调 loadOverview()。
    以前它无条件把 N 张项目卡全删全建 —— 那正是隐藏中的视图，纯白干。"""
    page, api, _ = ui
    make_project(api, "延迟渲染项目")
    page.reload(wait_until="domcontentloaded")
    page.click(".pcard:has-text('延迟渲染项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    card = page.locator(".pcard:has-text('延迟渲染项目')")
    before = card.text_content()

    page.click("[data-act='openTaskModal']")
    page.fill("#t-title", "在详情里加的任务")
    page.click("[data-act='saveTask']")
    page.wait_for_selector("#col-todo .tcard:has-text('在详情里加的任务')", timeout=15000)
    # 隐藏元素取文本要用 text_content()，inner_text() 会返回空
    assert card.text_content() == before, "总览还藏着，项目卡却被重建了一遍"

    page.click("[data-act='showOverview']")
    page.wait_for_selector("#view-detail", state="hidden", timeout=10000)
    # 补渲染是**异步**的：showOverview 里 loadOverview() 要等一次 /api/projects 回来才重建卡片。
    # 以前这里点完立刻读文本，等于赌"本机 fetch 比断言快" —— 2026-10-18 的 CI run
    # （push fa9bfac）就是这么红的：本地全绿、runner 上慢一拍读到旧数据。
    # 判据改成"等到它真的补渲染了"，与机器快慢无关；没等到就让下面那条断言给出人话的错误。
    try:
        page.wait_for_function(
            """(before) => {
                 const el = [...document.querySelectorAll('.pcard')]
                   .find(c => c.textContent.includes('延迟渲染项目'));
                 return !!el && el.textContent !== before;
               }""",
            arg=before, timeout=15000)
    except Exception:                                          # noqa: BLE001
        pass
    after = page.locator(".pcard:has-text('延迟渲染项目')").text_content()
    assert after != before, "切回总览时没有补渲染，看到的是旧数据"
    assert "在详情里加的任务" not in (after or "")   # 卡片只显示统计不显示标题，顺手确认没渲染串


def test_offline_changes_appear_when_the_window_is_shown_again(ui):
    """MCP 服务是另一个进程，桌面端也可能开着第二个窗口：
    别人改了看板，切回来得看得见，而不是非要手点刷新。"""
    page, api, _ = ui
    p = make_project(api, "外部改动项目")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard:has-text('外部改动项目')", timeout=15000)

    api.put(f"/api/projects/{p['id']}", {"name": "外部改动项目", "status": "进行中",
                                         "progress": 66, "priority": "高"})
    assert "66%" not in page.locator(".pcard:has-text('外部改动项目')").text_content(), \
        "界面已经自己变了，这条用例就没意义了"

    page.evaluate("""() => {
      Object.defineProperty(document, 'hidden', { value: false, configurable: true });
      document.dispatchEvent(new Event('visibilitychange'));
    }""")
    page.wait_for_selector(".pcard:has-text('66%')", timeout=15000)


def test_modal_reopens_with_animation_and_esc_closes_it(ui):
    page, api, _ = ui
    make_project(api, "关闭路径项目")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)

    page.click("[data-act='openProjectModal']")
    page.wait_for_selector("#proj-modal.show", timeout=10000)
    box = page.locator("#proj-modal .modal")
    assert box.evaluate("e => e.style.animation") == "", "打开时被留下了 animation:none"
    page.keyboard.press("Escape")
    page.wait_for_selector("#proj-modal", state="hidden", timeout=10000)

    page.click("[data-act='openProjectModal']")
    page.wait_for_selector("#proj-modal.show", timeout=10000)
    assert page.locator("#proj-modal").is_visible()

    # 点遮罩空白处关闭（点在弹窗本体上不该关）
    page.locator("#proj-modal .modal").click(position={"x": 5, "y": 5})
    assert page.locator("#proj-modal").is_visible(), "点弹窗内部不该关掉"
    page.locator("#proj-modal").click(position={"x": 5, "y": 5})
    page.wait_for_selector("#proj-modal", state="hidden", timeout=10000)


def test_enter_key_opens_the_focused_card(ui):
    page, api, _ = ui
    p = make_project(api, "键盘打开项目")
    api.post(f"/api/projects/{p['id']}/tasks", {"title": "键盘打开任务"})
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard:has-text('键盘打开项目')", timeout=15000)

    page.locator(".pcard:has-text('键盘打开项目') [data-open-card]").focus()
    page.keyboard.press("Enter")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    page.wait_for_selector("#col-todo .tcard", timeout=10000)

    page.locator("#col-todo .tcard").focus()
    page.keyboard.press("Enter")
    page.wait_for_selector("#task-modal.show", timeout=10000)
    assert page.input_value("#t-title") == "键盘打开任务"


def test_closing_command_modal_abandons_pending_actions(ai_ui):
    """关掉指令窗口=放弃这一批操作。以前 Esc 直接摘 .show，
    pendingActions 还留着，重开窗口点「确认执行」就会执行上一次的解析结果。"""
    page, api, stub, _ = ai_ui
    make_project(api, "放弃操作项目")
    stub.push_json({"actions": [{"type": "create_project", "name": "不该被建出来"}], "reply": "r"})
    open_header_menu(page, "openAICmd")
    page.wait_for_selector("#cmd-input", timeout=10000)
    page.fill("#cmd-input", "随便建个项目")
    page.click("#cmd-send-btn")
    page.wait_for_selector("#cmd-exec-row:visible", timeout=15000)

    page.keyboard.press("Escape")
    page.wait_for_selector("#ai-cmd-modal", state="hidden", timeout=10000)

    open_header_menu(page, "openAICmd")
    page.wait_for_selector("#ai-cmd-modal.show", timeout=10000)
    assert not page.locator("#cmd-exec-row").is_visible(), "重开还挂着上一次的确认按钮"
    names = [x["name"] for x in api.get("/api/projects")[1]["projects"]]
    assert "不该被建出来" not in names


def test_custom_tags_are_visible_and_reset_between_projects(ui):
    """项目自带的自定义标签以前可能"在 selTags 里但界面上没有 chip"，用户看不见也取消不掉；
    切到另一个项目时上一次的自定义 chip 又留在原地可被点。"""
    page, api, _ = ui
    a = make_project(api, "标签甲项目", tags=["自定义甲"])
    make_project(api, "标签乙项目")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard:has-text('标签甲项目')", timeout=15000)

    page.click(".pcard:has-text('标签甲项目') [data-act='edit']")
    page.wait_for_selector("#proj-modal.show", timeout=10000)
    active = page.locator("#f-tag-chips .chip-tag.active")
    assert active.count() == 1 and "自定义甲" in active.first.inner_text(),         f"项目自带的自定义标签必须看得见：{active.all_inner_texts()}"
    assert page.locator("#f-tag-chips .chip-tag", has_text="自定义甲").count() == 1, "同名 chip 重复了"

    page.click("#proj-modal [data-act='closeModal']")
    page.click(".pcard:has-text('标签乙项目') [data-act='edit']")
    page.wait_for_selector("#proj-modal.show", timeout=10000)
    assert page.locator("#f-tag-chips .chip-tag.active").count() == 0, "上个项目的标签还高着"

    # 在乙上加一个自定义标签并保存：看得见的就必须是会被存的
    page.fill("#f-tag-input", "自定义乙")
    page.press("#f-tag-input", "Enter")
    assert page.locator("#f-tag-chips .chip-tag.active").all_inner_texts() == ["自定义乙"]
    page.fill("#f-name", "标签乙项目")
    page.click("[data-act='saveProject']")
    page.wait_for_selector("#proj-modal", state="hidden", timeout=10000)
    page.wait_for_selector(".pcard:has-text('标签乙项目')", timeout=15000)

    tags_a = api.get(f"/api/projects/{a['id']}")[1]["tags"]
    assert tags_a == ["自定义甲"], f"编辑乙却动了甲的标签：{tags_a}"


def test_session_scan_button_clears_loading_state(ui):
    """扫描到 0 条会话时以前直接 return，跳过收尾 → 按钮永久停在转圈态"""
    page, api, _ = ui
    open_header_menu(page, "openSessionCapture")
    page.wait_for_selector("#session-modal.show", timeout=10000)
    page.click("[data-act='scanSessions']")
    # 空结果那条分支以前直接 return、跳过收尾；无论扫到几条，收尾都必须执行
    page.wait_for_selector("#scan-btn:not(.ai-loading-btn)", timeout=30000)
    assert page.locator("#session-list").inner_text().strip() != ""


def test_enter_key_submits_the_two_forms(ui):
    page, api, _ = ui
    page.click("[data-act='openProjectModal']")
    page.wait_for_selector("#proj-modal.show", timeout=10000)
    page.fill("#f-name", "回车建的项目")
    page.press("#f-name", "Enter")
    page.wait_for_selector("#proj-modal", state="hidden", timeout=15000)
    names = [p["name"] for p in api.get("/api/projects")[1]["projects"]]
    assert "回车建的项目" in names

    page.click(".pcard:has-text('回车建的项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    page.click("[data-act='openTaskModal']")
    page.fill("#t-title", "回车加的任务")
    page.press("#t-title", "Enter")
    page.wait_for_selector("#task-modal", state="hidden", timeout=15000)
    page.wait_for_selector("#col-todo .tcard:has-text('回车加的任务')", timeout=15000)


def test_memory_inline_form_replaces_prompt(ui):
    page, api, _ = ui
    p = make_project(api, "记忆表单项目")
    page.reload(wait_until="domcontentloaded")
    page.click(".pcard:has-text('记忆表单项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)

    page.click("[data-act='toggleMemoryForm']")
    page.wait_for_selector("#memory-form", state="visible", timeout=10000)
    page.select_option("#memory-type", "坑")
    page.fill("#memory-text", "大文件导出必须流式写")
    page.press("#memory-text", "Enter")            # Enter 直接存（复用 data-enter 机制）
    page.wait_for_selector(".memory-item:has-text('大文件导出必须流式写')", timeout=15000)
    mems = api.get("/api/memories?pid=" + p["id"])[1]["memories"]
    assert [m["type"] for m in mems] == ["坑"] and mems[0]["source"] == "手动"

    page.click("[data-act='saveMemory']")          # 空内容不该发请求
    assert "先写一条内容" in page.locator("#toast").text_content()


def test_ctrl_k_steps_back_instead_of_stacking(ui):
    page, api, _ = ui
    make_project(api, "CtrlK 项目")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)

    page.click("[data-act='openProjectModal']")
    page.wait_for_selector("#proj-modal.show", timeout=10000)
    page.keyboard.press("Control+k")
    page.wait_for_selector("#proj-modal", state="hidden", timeout=10000)
    assert not page.locator("#global-search-modal").is_visible(), "搜索浮层被架在弹窗之上"

    page.keyboard.press("Control+k")
    page.wait_for_selector("#global-search-modal.show", timeout=10000)


def test_detail_error_state_offers_retry(ui_lenient):
    page, api, _ = ui_lenient
    make_project(api, "失败重试项目")
    page.reload(wait_until="domcontentloaded")
    page.evaluate("() => openDetail('不存在的项目id')")
    page.wait_for_selector("#detail-state", state="visible", timeout=10000)
    assert "打开失败" in page.locator("#detail-state").inner_text()
    assert page.locator("#detail-state [data-act='retryDetail']").count() == 1

    page.evaluate("() => setDetailState(null)")     # 成功路径要把遮罩收掉
    page.wait_for_selector("#detail-state", state="hidden", timeout=10000)


def test_overview_failure_shows_retry_not_a_blank_grid(ui_lenient):
    page, api, _ = ui_lenient
    page.route("**/api/projects", lambda r: r.abort())
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector("#grid [data-act='loadOverview']", timeout=15000)
    assert "加载失败" in page.locator("#grid").inner_text()
    page.unroute("**/api/projects")


def test_modal_focus_trap_and_return(ui):
    page, api, _ = ui
    make_project(api, "焦点项目")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)

    opener = page.locator("header [data-act='openProjectModal']")
    opener.click()
    page.wait_for_selector("#proj-modal.show", timeout=10000)
    # 打开后焦点在弹窗内（优先第一个输入框）
    assert page.evaluate("() => document.getElementById('proj-modal').contains(document.activeElement)")
    assert page.evaluate("() => document.activeElement.id") == "f-name"

    # Tab 一整圈不许跑出弹窗
    for _ in range(25):
        page.keyboard.press("Tab")
    assert page.evaluate("() => document.getElementById('proj-modal').contains(document.activeElement)"), \
        "焦点从最后一个控件跑出去了"
    page.keyboard.press("Shift+Tab")
    assert page.evaluate("() => document.getElementById('proj-modal').contains(document.activeElement)")

    page.keyboard.press("Escape")
    page.wait_for_selector("#proj-modal", state="hidden", timeout=10000)
    # 用参数传元素：别在 evaluate 的字符串里再套引号，转义极易写坏
    assert page.evaluate("(el) => document.activeElement === el", opener.element_handle()), "关闭后焦点没还给触发它的按钮"


def test_long_modal_reopens_at_its_previous_scroll(ui):
    page, api, _ = ui
    page.click("header [data-act='openAISettings']")
    page.wait_for_selector("#ai-settings-modal.show", timeout=10000)
    mask = page.locator("#ai-settings-modal")
    # 2026-10-18 起滚动容器是 .mbody（弹窗框定高、内容在框内滚）。此前遮罩上滚，
    # sticky 页脚会被钉在遮罩内容盒底（视口底部再往上 50px），正文从按钮条下面透出来。
    body = page.locator("#ai-settings-modal .mbody")
    page.evaluate("() => { const b = document.querySelector('#ai-settings-modal .mbody');"
                  "b.scrollTop = b.scrollHeight; }")
    scrolled = body.evaluate("e => e.scrollTop")
    assert scrolled > 40, f"这个弹窗不够长，测不出滚动记忆（scrollTop={scrolled}）"

    page.keyboard.press("Escape")
    page.wait_for_selector("#ai-settings-modal", state="hidden", timeout=10000)
    page.click("header [data-act='openAISettings']")
    page.wait_for_selector("#ai-settings-modal.show", timeout=10000)
    assert body.evaluate("e => e.scrollTop") >= scrolled - 5, "重开回到了顶部，滚动位置没记住"

    # 钉住的标题在滚到底时仍然在视口里，且按钮条贴在弹窗框底部、整框不出视口
    # 先等 pop 动画收场：动画的 scale/translate 会让这一刻的包围盒偏 4px 左右（竞态）
    page.wait_for_function(
        "() => { const m = document.querySelector('#ai-settings-modal .modal');"
        " return m && m.getAnimations().length === 0; }",
        timeout=5000)
    mask_box = mask.bounding_box()
    modal_box = page.locator("#ai-settings-modal .modal").bounding_box()
    head_top = page.locator("#ai-settings-modal .mhead").bounding_box()["y"]
    foot_box = page.locator("#ai-settings-modal .mfoot").bounding_box()
    assert head_top >= mask_box["y"] - 1 and head_top <= mask_box["y"] + 60, \
        f"标题滚出视野了（head y={head_top}, mask y={mask_box['y']}）"
    vh = page.evaluate("window.innerHeight")
    assert modal_box["y"] + modal_box["height"] <= vh + 1, \
        f"弹窗整框超出视口（bottom={modal_box['y'] + modal_box['height']}, vh={vh}）"
    assert abs(foot_box["y"] + foot_box["height"] - (modal_box["y"] + modal_box["height"])) <= 2, \
        "按钮条没贴在弹窗框底部（页脚又在半空飘了）"


# ---------------- 2026-10-06 竞品吸取轮：验收标准 / 待拍板 / 记忆时效 / journal 折叠 ----------------

def test_acceptance_roundtrip_card_badge_and_modal_fill(ui):
    """验收标准：卡片上有计数徽章、任务弹窗按行回填、加一条保存后徽章跟着涨"""
    page, api, _ = ui
    p = make_project(api, "验收流转项目")
    api.post(f"/api/projects/{p['id']}/tasks",
             {"title": "带验收的任务", "acceptance": ["全部用例通过", "README 补全"]})
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    page.click(".pcard:has-text('验收流转项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)

    card = page.locator(".tcard:has-text('带验收的任务')")
    assert "☑ 2" in card.inner_text(), "卡片上没有验收计数徽章"

    card.click()
    page.wait_for_selector("#task-modal.show", timeout=10000)
    assert page.locator("#t-acceptance").input_value() == "全部用例通过\nREADME 补全", \
        "编辑时没有按行回填验收标准"

    page.fill("#t-acceptance", "全部用例通过\nREADME 补全\n界面人工核对")
    page.click("[data-act='saveTask']")
    page.wait_for_function(
        "() => document.getElementById('toast').textContent.includes('已更新')", timeout=10000)
    page.wait_for_selector("#task-modal", state="hidden", timeout=10000)
    assert "☑ 3" in page.locator(".tcard:has-text('带验收的任务')").inner_text()


def test_blocked_reason_roundtrip_and_copy_id(ui):
    """第六轮吸取的界面闭环：状态改为阻塞才出现原因输入框 → 保存后卡片上看得见、
    重开弹窗按原值回填；改回进行中原因随之清掉。任务号一键复制（12 位十六进制手抄不现实，
    代理对齐又全靠它）。"""
    page, api, _ = ui
    p = make_project(api, "阻塞原因项目")
    tid = api.post(f"/api/projects/{p['id']}/tasks", {"title": "卡住的活"})[1]["id"]
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    page.click(".pcard:has-text('阻塞原因项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)

    page.locator(".tcard:has-text('卡住的活')").click()
    page.wait_for_selector("#task-modal.show", timeout=10000)
    assert not page.locator("#t-blocked-row").is_visible(), "非阻塞状态不该占着原因输入框"

    page.select_option("#t-status", "阻塞")
    page.wait_for_selector("#t-blocked-row", state="visible", timeout=5000)
    page.fill("#t-blocked", "在等上游接口文档")
    page.click("[data-act='saveTask']")
    page.wait_for_selector("#task-modal", state="hidden", timeout=10000)
    page.wait_for_function(
        "() => document.querySelector('.tcard').textContent.includes('在等上游接口文档')",
        timeout=10000)

    # 重开：回填 + 行可见；顺手复制编号（toast 里要带真 id）
    page.locator(".tcard:has-text('卡住的活')").click()
    page.wait_for_selector("#task-modal.show", timeout=10000)
    assert page.locator("#t-blocked").input_value() == "在等上游接口文档", "原因没回填"
    page.click("#t-copy-id")
    page.wait_for_function(
        "() => document.getElementById('toast').textContent.includes('已复制任务编号')",
        timeout=10000)
    toast = page.locator("#toast").inner_text()
    assert tid in toast, f"复制的不是这条任务的编号：{toast}"

    # 改回进行中：输入行收起、盘上原因清掉、卡片不再显示
    page.select_option("#t-status", "进行中")
    page.wait_for_selector("#t-blocked-row", state="hidden", timeout=5000)
    page.click("[data-act='saveTask']")
    page.wait_for_selector("#task-modal", state="hidden", timeout=10000)
    page.wait_for_function(
        "() => !document.querySelector('.tcard').textContent.includes('在等上游接口文档')",
        timeout=10000)
    _, data = api.get(f"/api/projects/{p['id']}")
    assert data["tasks"][0].get("blocked_reason", "") == "", "离开阻塞后原因必须清掉"


def test_stale_done_verdict_hinted_in_reality_panel(ui):
    """「验收后代码又变了」的界面落点：git 数据里有 stale_done 就要在复核建议里说话。
    打桩 git 端点（真造出"完成之后又有提交"的仓库要控 git 时间戳，对这条**界面**判据
    不必要 —— 判定口径本身在 repo_watch 有纯函数用例与探针钉着）。"""
    page, api, _ = ui
    p = make_project(api, "验收后变化项目", repo_path="D:\\fake\\repo")
    tid = api.post(f"/api/projects/{p['id']}/tasks",
                   {"title": "早就验过的活", "status": "已完成"})[1]["id"]

    payload = {
        "ok": True, "branch": "main", "days_since_commit": 0, "dirty_count": 0,
        "head": {"hash": "abc1234", "subject": "later commit", "date": "2026-10-19 10:00"},
        "commits": [], "dirty_files": [],
        "refs": {"ok": True, "total": 0, "missing": [], "checked_tasks": 0},
        "stale_done": {"count": 1, "items": [
            {"id": tid, "title": "早就验过的活", "done_at": "2026-01-01 09:00",
             "commit_at": "2026-10-19 10:00"}]},
    }
    page.route("**/api/projects/*/git*", lambda r: r.fulfill(
        status=200, content_type="application/json", body=json.dumps(payload, ensure_ascii=False)))
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    page.click(".pcard:has-text('验收后变化项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    page.wait_for_function(
        "() => { const v = document.querySelectorAll('#reality-verdicts .verdict');"
        "  return v.length >= 1 && !/正在核对|读取中/.test(v[0].innerText); }", timeout=15000)
    txt = page.locator("#reality-verdicts").inner_text()
    assert "验收结论可能已经过时" in txt, f"没提示复核：{txt[:300]}"
    assert "早就验过的活" in txt and "2026-01-01 09:00" in txt, txt
    # 只提示、不改状态
    _, data = api.get(f"/api/projects/{p['id']}")
    assert data["tasks"][0]["status"] == "已完成"


def test_inbox_badge_modal_and_jump(ui):
    """待拍板：徽标计数、弹窗分组列出、点一条跳到项目"""
    from datetime import datetime, timedelta
    page, api, _ = ui
    p = make_project(api, "拍板面板项目")
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    api.post(f"/api/projects/{p['id']}/tasks", {"title": "逾期任务", "due_date": yesterday})
    api.post(f"/api/projects/{p['id']}/tasks", {"title": "验收任务", "status": "待审查"})
    page.reload(wait_until="domcontentloaded")

    page.wait_for_function(
        "() => document.getElementById('inbox-badge') "
        "&& document.getElementById('inbox-badge').style.display !== 'none'", timeout=15000)
    assert page.locator("#inbox-badge").inner_text() == "2"

    page.click("[data-act='openInbox']")
    page.wait_for_selector("#inbox-modal.show", timeout=10000)
    # 等正文真的到达：打开弹窗先渲染占位「加载中…」，再用异步 fetch 补内容。点完立刻
    # inner_text() 赌的是"本机 fetch 比断言快"—— 并行跑批时实测读到「加载中…」假红
    # （2026-11-26），单跑则绿。判据改条件等待，失败时把当时的正文带出来（门禁要自带现场）。
    try:
        page.wait_for_function(
            "() => {const b = document.getElementById('inbox-body');"
            "return b && b.innerText.includes('逾期任务') && b.innerText.includes('验收任务');}",
            timeout=10000)
    except Exception:
        raise AssertionError(
            f"待拍板面板没渲染出正文：{page.locator('#inbox-body').inner_text()!r}")
    body = page.locator("#inbox-body").inner_text()
    assert "逾期任务" in body and "验收任务" in body, body

    page.click("#inbox-body .tcard:has-text('验收任务')")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    # 同上的时序：详情视图也是先「加载中…」再异步补内容，等正文出现再断言。
    try:
        page.wait_for_function(
            "() => {const v = document.getElementById('view-detail');"
            "return v && v.innerText.includes('拍板面板项目');}", timeout=10000)
    except Exception:
        raise AssertionError(
            f"跳转后详情没渲染出项目名：{page.locator('#view-detail').inner_text()!r}")
    assert "拍板面板项目" in page.locator("#view-detail").inner_text()


def test_expired_memory_is_marked_in_the_panel(ui):
    """过期记忆：面板里划线 + ⚠️ 标注，没设时效的不受影响"""
    from datetime import datetime, timedelta
    page, api, _ = ui
    p = make_project(api, "时效记忆面板项目")
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    api.post("/api/memories", {"pid": p["id"], "type": "事实",
                               "text": "已经过期的方案", "expires": yesterday})
    api.post("/api/memories", {"pid": p["id"], "type": "约定", "text": "长期有效的约定"})
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    page.click(".pcard:has-text('时效记忆面板项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    page.wait_for_selector(".memory-item", timeout=10000)

    expired = page.locator(".memory-item.expired:has-text('已经过期的方案')")
    assert expired.count() == 1, "过期记忆没有拿到 .expired 样式"
    assert "⚠️ 已过期" in expired.inner_text()
    fresh = page.locator(".memory-item:has-text('长期有效的约定')")
    assert "expired" not in (fresh.get_attribute("class") or ""), "未设时效的记忆不该被标过期"

    # 条目级尺寸徽章（2026-10-11 对标 claude-mem 渐进式披露的最小落地）：
    # 面板上要看得到"这一条读进上下文占多少"，且数字必须与后端 text_size 同口径（按正文长度）
    badge = expired.locator(".m-size")
    assert badge.count() == 1, "记忆行里没有尺寸徽章"
    assert badge.inner_text() == "≈7 字", f"「已经过期的方案」应为 7 字：{badge.inner_text()}"
    assert "tok" in (badge.get_attribute("title") or ""), "token 估算应放在 title 里（近似值，不喧哗）"
    _, mrows = api.get(f"/api/memories?pid={p['id']}")
    row = next(m for m in mrows["memories"] if m["text"] == "已经过期的方案")
    assert row["chars"] == len("已经过期的方案"), "接口给的 chars 应与正文长度一致"


def test_journal_overflow_folds_in_task_modal(ui):
    """过程记录超上限后，任务弹窗里能看到折叠摘要行（不是无声消失）"""
    page, api, _ = ui
    p = make_project(api, "折叠面板项目")
    t = api.post(f"/api/projects/{p['id']}/tasks", {"title": "高频流转任务"})[1]
    for i in range(55):                      # 默认 MAX_JOURNAL=50，55 次状态流转必然溢出
        api.put(f"/api/tasks/{t['id']}",
                {"title": "高频流转任务", "status": "进行中" if i % 2 == 0 else "待办"})
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    page.click(".pcard:has-text('折叠面板项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    page.click(".tcard:has-text('高频流转任务')")
    page.wait_for_selector("#task-modal.show", timeout=10000)

    folded = page.locator("#t-journal-list .j-folded")
    assert folded.count() == 1, "折叠摘要没有渲染"
    assert "已折叠" in folded.inner_text() and "状态：" in folded.inner_text()
    # 折叠摘要的 time 是日期区间（2026-XX-XX~2026-XX-XX），不能按普通条目 slice(5,16)
    # 截成 [09-01~2026-] 这样的乱码（2026-10-06 审查发现）
    assert "[2026-" in folded.inner_text() and "~2026-" in folded.inner_text(), folded.inner_text()
    rows = page.locator("#t-journal-list .j-row")
    assert rows.count() <= 50, "折叠后总条数必须压回上限内"


# ---------------- 路线图 #3：入口文件写盘 / 备份恢复动作 / 健康趋势图 ----------------

def test_agentsmd_preview_then_write_nine_entries(ui, tmp_path):
    """入口文件：预览不落盘 → 写盘真的落 9 个（含第 9 个 .claude/skills SKILL.md）。
    ui 夹具没配 LLM，生成走本地模板兜底 —— 这条链路本身就该断网可用。"""
    page, api, _ = ui
    make_project(api, "入口文件落盘项目")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    page.click(".pcard:has-text('入口文件落盘项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)

    page.click("[data-act='openAgentsMD']")
    page.wait_for_selector("#agentsmd-modal.show", timeout=10000)
    repo = tmp_path / "entry-repo"
    repo.mkdir()

    # ① 纯预览：dir 留空 = 只预览不写盘（后端语义：填了 dir 连预览都会落盘，带覆盖保护）
    page.click("[data-act='previewAgentFiles']")
    page.wait_for_function(
        "() => document.getElementById('agentsmd-files').style.display === 'block'", timeout=15000)
    files_box = page.locator("#agentsmd-files").inner_text()
    assert "预览（未写盘）" in files_box, files_box
    assert ".claude/skills/ai-kanban/SKILL.md" in files_box, "第 9 个投影没出现在预览里"
    assert not (repo / "AGENTS.md").exists(), "纯预览不该落盘"

    # ② 写盘：9 个入口全部落到位
    page.fill("#agentsmd-dir", str(repo))
    page.click("[data-act='writeAgentFiles']")
    page.wait_for_function(
        "() => document.getElementById('toast').textContent.includes('已写入 9 个文件')",
        timeout=15000)
    assert (repo / "AGENTS.md").exists()
    assert "@AGENTS.md" in (repo / "CLAUDE.md").read_text(encoding="utf-8"), "CLAUDE.md 必须是桥接"
    skill = repo / ".claude" / "skills" / "ai-kanban" / "SKILL.md"
    assert skill.exists(), "嵌套目录的 Skill 入口没有写出"
    assert skill.read_text(encoding="utf-8").startswith("---\n"), "SKILL.md 缺 frontmatter"


def test_backup_then_restore_roundtrip(ui):
    """备份与恢复面板的实际动作：拍快照 → 快照之后再造一个项目 → 恢复 → 它消失"""
    page, api, _ = ui
    make_project(api, "恢复前项目甲")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)

    page.click("header [data-act='openAISettings']")
    page.wait_for_selector("#ai-settings-modal.show", timeout=10000)
    page.click("[data-act='backupNow']")
    page.wait_for_function(
        "() => document.getElementById('toast').textContent.includes('备份成功')", timeout=15000)
    page.click("[data-act='showRecoverable']")
    page.wait_for_function(
        "() => document.getElementById('recover-list').textContent.includes('恢复前项目甲')",
        timeout=15000)

    # 快照之后才建的项目乙：恢复后应该消失
    make_project(api, "恢复后才建的项目乙")
    page.click("#ai-settings-modal .mhead [data-act='closeModal']")   # 关掉再重开，让面板拿到新数据
    page.click("header [data-act='openAISettings']")
    page.wait_for_selector("#ai-settings-modal.show", timeout=10000)
    page.click("[data-act='showRecoverable']")
    page.wait_for_function(
        "() => document.getElementById('recover-list').textContent.includes('2 个项目')",
        timeout=15000)

    # 恢复来源有多个（last-good / 手动快照…），必须点「手动快照」那一个 ——
    # 点第一个恢复的是 last-good（当前数据的别名），那就不是"回滚到快照"了
    page.click("#recover-list [data-arg^='backup_']")
    confirm_in_app(page)                             # 恢复前有确认门（站内模态）
    page.wait_for_function(
        "() => document.getElementById('toast').textContent.includes('已恢复 1 个项目')",
        timeout=15000)

    page.click("#ai-settings-modal .mhead [data-act='closeModal']")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    assert page.locator(".pcard:has-text('恢复前项目甲')").count() == 1
    assert page.locator(".pcard:has-text('恢复后才建的项目乙')").count() == 0, \
        "恢复没有回滚：快照之后建的项目还在"


def test_trends_modal_renders_chart_after_a_report(ai_ui):
    """健康趋势：有过一次监管报告后，仪表盘的趋势按钮能画出 SVG 折线"""
    page, api, stub, _ = ai_ui
    pid = make_project(api, "趋势项目")["id"]
    stub.push_json({
        "summary": "节奏正常",
        "insights": [{"id": pid, "name": "趋势项目", "health": 76, "reason": "推进稳定",
                      "risks": [], "suggestions": []}],
        "global_suggestions": [],
    })
    open_header_menu(page, "openReport")
    page.wait_for_selector("#report-panel.show", timeout=15000)
    page.locator("#report-body").locator("text=节奏正常").first.wait_for(timeout=15000)
    # 遮罩与返回按钮都是 closeReport，必须点面板里那个 —— 点遮罩会被面板挡住点不到
    page.click("#report-panel .r-head [data-act='closeReport']")
    page.wait_for_selector("#report-panel", state="hidden", timeout=10000)

    page.click("#dash [data-act='openTrends']")
    page.wait_for_selector("#trend-modal.show", timeout=10000)
    page.wait_for_function(
        "() => !document.querySelector('#trend-body .spinner')", timeout=15000)
    assert page.locator("#trend-body .trend-wrap svg").count() >= 1, "趋势图没有画出来"
    assert "趋势项目" in page.locator("#trend-body").inner_text()


def test_handoff_page_download_is_self_contained(ui, tmp_path):
    """接手页下载：拿到的文件含依赖图与任务清单，且不引任何第三方资源（离线可用）"""
    page, api, _ = ui
    p = make_project(api, "接手页下载项目", handoff_note="先读交接说明再动手")
    t1 = api.post(f"/api/projects/{p['id']}/tasks", {"title": "前置任务"})[1]
    api.post(f"/api/projects/{p['id']}/tasks",
             {"title": "后置任务", "depends_on": [t1["id"]], "acceptance": ["用例全绿"]})
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    page.click(".pcard:has-text('接手页下载项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)

    target = tmp_path / "handoff.html"
    with page.expect_download(timeout=15000) as dl:
        page.click("[data-act='downloadHandoffPage']")
    dl.value.save_as(str(target))

    html = target.read_text(encoding="utf-8")
    assert html.startswith("<!DOCTYPE html>"), "拿到的不是完整 HTML 文件"
    assert "接手页下载项目" in html and "先读交接说明再动手" in html
    assert "<svg" in html, "依赖图没有内联渲染"
    assert "☐ 用例全绿" in html, "验收标准没进接手页"
    # 自包含硬约定：不引任何第三方资源（数据不出本机）
    third_party = [ln for ln in html.splitlines()
                   if re.search(r'(src|href)="https?://', ln)
                   and "127.0.0.1" not in ln]
    assert not third_party, f"接手页里有第三方外链：{third_party[:3]}"


def test_session_capture_full_flow_to_project(ai_ui, tmp_path):
    """会话捕获全流程：扫描发现本机会话 → 预览 → AI 提炼 → 人工确认入库（任务/下一步/记忆）"""
    page, api, stub, _ = ai_ui
    src = tmp_path / "captured_sessions"
    src.mkdir()
    (src / "chat.json").write_text(json.dumps([
        {"say": "user", "text": "我们决定登录方案换成 JWT"},
        {"say": "assistant", "text": "好的，先改签发端再改校验端"},
    ], ensure_ascii=False), encoding="utf-8")
    _, cfg = api.put("/api/ai/config", {"session_sources": [
        {"name": "测试源", "path": str(src), "type": "text"}]})
    pid = make_project(api, "会话入库项目")["id"]
    stub.push_json({
        "summary": "决定换 JWT 方案",
        "new_tasks": [{"title": "迁移登录到 JWT", "priority": "高"}],
        "next_action": "先改签发端",
        "handoff_note_updates": "登录方案已定为 JWT",
        "memories": [{"type": "决策", "text": "登录用 JWT"}],
    })
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector("[data-act='openProjectModal']", timeout=20000)

    open_header_menu(page, "openSessionCapture")
    page.wait_for_selector("#session-modal.show", timeout=10000)
    page.wait_for_selector(".sess-item", timeout=15000)
    # 本机真实的 Claude Code 会话也会被扫进来，必须点名自己的那个文件
    page.click(".sess-item:has-text('chat.json')")
    page.wait_for_function(
        "() => document.getElementById('session-preview').value.includes('JWT')", timeout=15000)
    page.select_option("#session-pid", pid)
    page.click("[data-act='ingestSession']")
    page.wait_for_function(
        "() => document.getElementById('session-result').textContent.includes('迁移登录到 JWT')",
        timeout=20000)

    page.click("[data-act='applySummarize'][data-arg='session-modal']")
    confirm_in_app(page)                         # 应用前有确认门（站内模态）
    page.wait_for_function(
        "() => document.getElementById('toast').textContent.includes('应用完成')", timeout=15000)

    _, proj = api.get(f"/api/projects/{pid}")
    titles = [t["title"] for t in proj["tasks"]]
    assert "迁移登录到 JWT" in titles, "提炼任务没入库"
    assert proj["next_action"] == "先改签发端", "下一步行动没更新"
    _, mems = api.get(f"/api/memories?pid={pid}")
    assert any(m["text"] == "登录用 JWT" for m in mems["memories"]), "决策记忆没沉淀"


def test_stats_panel_counts_review_only_project(ui):
    """P1 回归：项目只有「待审查」任务时，统计面板必须报 1 个任务而不是"还没有任务"
    （面板求和曾漏第五列，2026-10-06 审查发现）"""
    page, api, _ = ui
    p = make_project(api, "纯待审查项目")
    api.post(f"/api/projects/{p['id']}/tasks", {"title": "待验收的任务", "status": "待审查"})
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    page.click(".pcard:has-text('纯待审查项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    page.wait_for_function(
        "() => document.getElementById('stats-panel').style.display === 'block' "
        "&& !document.getElementById('stats-body').textContent.includes('统计读取中')",
        timeout=15000)
    # 「共 N 个任务」在 note 里，分布与图例在 body 里 —— 两处都要对
    assert page.locator("#stats-note").inner_text() == "共 1 个任务",         page.locator("#stats-note").inner_text()
    body = page.locator("#stats-body").inner_text()
    assert "待审查1" in body, body


def test_milestone_row_delete_works_after_earlier_deletion(ui):
    """P2 回归：删过一行后剩余行的 data-arg 与 DOM 下标错位，第二个 ✕ 必须仍删它自己
    （按下标删会删错行，2026-10-06 审查发现）"""
    page, api, _ = ui
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector("[data-act='openProjectModal']", timeout=20000)
    page.click("[data-act='openProjectModal']")
    page.wait_for_selector("#proj-modal.show", timeout=10000)
    page.click("[data-act='addMilestoneRow']")
    page.click("[data-act='addMilestoneRow']")
    rows = page.locator("#f-milestones .ms-row")
    rows.nth(0).locator(".ms-name").fill("里程碑甲")
    rows.nth(1).locator(".ms-name").fill("里程碑乙")
    rows.nth(0).locator("[data-act='removeMilestoneRow']").click()      # 删掉甲
    assert rows.count() == 1 and rows.nth(0).locator(".ms-name").input_value() == "里程碑乙"
    rows.nth(0).locator("[data-act='removeMilestoneRow']").click()      # 乙的 data-arg 仍是 1
    assert page.locator("#f-milestones .ms-row").count() == 0, \
        "第二个 ✕ 没删掉自己的行（按下标删的错位又回来了）"


def test_project_names_are_not_visually_truncated(fresh_server, browser):
    """文字在 DOM 里不等于用户看得见：CSS ellipsis 不改 innerText。"""
    names = [
        "示例项目 A · 后台系统",
        "示例项目 B · 内容流水线",
        "示例项目 C · 文本润色工具",
        "示例项目 D · 扫描器",
    ]
    for name in names:
        make_project(fresh_server, name)

    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    try:
        page.goto(fresh_server.base + "/", wait_until="domcontentloaded")
        page.wait_for_selector(".pcard", timeout=15000)
        for width in (1280, 1440, 1920):
            page.set_viewport_size({"width": width, "height": 900})
            page.wait_for_timeout(150)
            bad = page.eval_on_selector_all(
                ".pcard .name",
                "els => els.filter(e => e.scrollWidth > e.clientWidth + 1).length",
            )
            assert bad == 0, f"{width}px 下有 {bad} 个项目名被视觉截断"
    finally:
        ctx.close()


def test_token_mode_desktop_ui_can_write(token_server, browser):
    """开 KANBAN_TOKEN 后，桌面 UI 也必须能写；否则安全加固等于把界面变只读。"""
    ctx = browser.new_context(viewport={"width": 1280, "height": 820})
    page = ctx.new_page()
    try:
        page.goto(token_server.base + "/", wait_until="domcontentloaded")
        page.wait_for_selector("[data-act='openProjectModal']", timeout=15000)
        page.click("[data-act='openProjectModal']")
        page.fill("#f-name", "Token 模式项目")
        page.click("[data-act='saveProject']")
        page.wait_for_selector(".pcard:has-text('Token 模式项目')", timeout=15000)
        status, data = token_server.get("/api/projects")
        assert status == 200
        assert any(p["name"] == "Token 模式项目" for p in data["projects"])
    finally:
        ctx.close()


# ---------------- 2026-10-22 用户视角收口 ----------------

def test_task_modal_opens_with_status_priority_and_due_in_view(ui):
    """点开任务第一眼要能看到状态/优先级/截止/负责 AI。

    以前这些字段排在「验收标准 + 相关代码 + 前置任务」之后，1440×900 的窗口里
    y≈870、弹窗可视区底部只有 ≈785 —— 想改个状态先得滚一段，而这恰好是最常改的字段。
    """
    page, api, _ = ui
    p = make_project(api, "任务弹窗首屏")
    api.post(f"/api/projects/{p['id']}/tasks", {"title": "要改状态的任务"})
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    page.click(".pcard:has-text('任务弹窗首屏')")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    page.locator(".tcard:has-text('要改状态的任务')").click()
    page.wait_for_selector("#task-modal.show", timeout=10000)
    page.eval_on_selector("#task-modal .mbody", "el => { el.scrollTop = 0; }")

    body = page.locator("#task-modal .mbody").bounding_box()
    assert body, "任务弹窗主体没渲染出来"
    for sel, label in (("#t-status", "状态"), ("#t-priority", "优先级"),
                       ("#t-due", "截止日期"), ("#t-agent", "负责 AI")):
        box = page.locator(sel).bounding_box()
        assert box, f"{label} 字段没渲染出来"
        assert box["y"] >= body["y"] - 1 and box["y"] + box["height"] <= body["y"] + body["height"] + 1, \
            f"{label} 在首屏之外（field y={box['y']:.0f}, modal body bottom={body['y'] + body['height']:.0f}）"


def test_readiness_updates_in_place_after_task_create_and_status_change(ui):
    """详情页里建任务 / 改状态后，左侧就绪度要立即更新，不用重新进项目。

    旧实现只从 /api/stats 的全局快照算就绪度，而保存任务只重取单项目 ——
    任务已经在看板上了，面板还写着「已有任务清单 ✗」。
    """
    page, api, _ = ui
    p = make_project(api, "就绪度即时刷新", background="背景", handoff_note="交接说明",
                     next_action="下一步")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    page.click(".pcard:has-text('就绪度即时刷新')")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    assert page.locator("#readiness-body .rd-ring").inner_text().strip() == "75"

    page.click("[data-act='openTaskModal']")
    page.wait_for_selector("#task-modal.show", timeout=10000)
    page.fill("#t-title", "新任务")
    page.select_option("#t-status", "进行中")
    page.click("[data-act='saveTask']")
    page.wait_for_selector("#task-modal", state="hidden", timeout=10000)
    page.wait_for_function(
        "() => document.querySelector('#readiness-body .rd-ring')?.textContent.trim() === '100'",
        timeout=10000)

    page.locator(".tcard:has-text('新任务')").click()
    page.wait_for_selector("#task-modal.show", timeout=10000)
    page.select_option("#t-status", "待办")
    page.click("[data-act='saveTask']")
    page.wait_for_selector("#task-modal", state="hidden", timeout=10000)
    page.wait_for_function(
        "() => document.querySelector('#readiness-body .rd-ring')?.textContent.trim() === '90'",
        timeout=10000)


def test_today_shows_task_status_blocked_reason_and_is_keyboard_usable(ui):
    """今日面板：显示任务状态（而不是项目状态），阻塞带原因，卡片可键盘打开。"""
    page, api, _ = ui
    p = make_project(api, "今日状态项目", status="进行中")
    api.post(f"/api/projects/{p['id']}/tasks",
             {"title": "今天要做的事", "status": "待办", "priority": "高"})
    api.post(f"/api/projects/{p['id']}/tasks",
             {"title": "今天卡住的事", "status": "阻塞", "priority": "高",
              "blocked_reason": "在等接口文档"})
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)

    page.click("[data-act='openToday']")
    page.wait_for_selector("#today-modal.show", timeout=10000)
    todo_row = page.locator("#today-body .tcard:has-text('今天要做的事')")
    text = todo_row.inner_text()
    assert "· 待办" in text, f"今日列表没显示任务状态：{text}"
    assert "· 进行中" not in text, f"把项目状态当任务状态显示了：{text}"

    blocked_row = page.locator("#today-body .tcard:has-text('今天卡住的事')")
    assert "⛔ 在等接口文档" in blocked_row.inner_text(), "阻塞任务没带原因"

    # 键盘可达：旧模板的 div 没有 tabindex/data-keyact，focus() 之后 Enter 什么也不会发生
    todo_row.focus()
    page.keyboard.press("Enter")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    assert "今日状态项目" in page.locator("#view-detail").inner_text()


# ---------------- 2026-10-22 全方面用户体验轮 ----------------

def test_detail_puts_the_task_board_first_on_narrow_screens(ui):
    """768/390 下任务板必须先于侧栏面板出现，且不产生横向溢出。

    旧布局在 980px 以下把左栏十来个面板排在最前，任务板要滚 2000px 以上才出现；
    390px 下右栏还有 508px 的 min-content 宽度，整块内容被裁到视口外。
    """
    page, api, _ = ui
    p = make_project(api, "窄屏任务板优先项目", background="背景" * 20,
                     handoff_note="接手说明 " * 20, next_action="下一步")
    api.post(f"/api/projects/{p['id']}/tasks", {"title": "窄屏里要先看到的任务"})

    for width in (768, 390):
        page.set_viewport_size({"width": width, "height": 844})
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector(".pcard", timeout=15000)
        page.locator(".pcard:has-text('窄屏任务板优先项目')").click()
        page.wait_for_selector("#view-detail.active", timeout=10000)
        page.wait_for_selector(".kanban", timeout=10000)
        box = page.evaluate("""() => {
          const sc = document.querySelector('.detail-scroll');
          const kb = document.querySelector('.kanban').getBoundingClientRect();
          const hb = document.querySelector('.handoff-box').getBoundingClientRect();
          const sr = sc.getBoundingClientRect();
          return {kanbanTop: Math.round(kb.top - sr.top), handoffTop: Math.round(hb.top - sr.top),
                  scrollW: sc.scrollWidth, clientW: sc.clientWidth};
        }""")
        assert box["scrollW"] <= box["clientW"], f"{width}px 下详情横向溢出：{box}"
        assert box["kanbanTop"] < box["handoffTop"], f"{width}px 下任务板仍被侧栏压到后面：{box}"
        assert box["kanbanTop"] < 700, f"{width}px 下任务板首屏看不到：{box}"
        page.click("[data-act='showOverview']")
        page.wait_for_selector("#view-overview", state="visible", timeout=5000)


def test_detail_keeps_actions_and_task_board_visible_while_scrolling(ui):
    """长详情滚动时：头栏常驻在滚动区之外，宽屏任务板停在视野里。

    旧实现把 `.d-head` 放进滚动区再用 sticky 钉住，滚动后它会浮到内容上并挡住按钮；
    现在是「常驻头栏 + 独立滚动区」两行，滚动只发生在第二行。
    """
    page, api, _ = ui
    p = make_project(api, "滚动吸顶项目", background="背景段落。" * 40,
                     handoff_note="交接说明。" * 40, next_action="下一步")
    api.post(f"/api/projects/{p['id']}/tasks", {"title": "滚动时也要看见的任务"})
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    page.locator(".pcard:has-text('滚动吸顶项目')").click()
    page.wait_for_selector("#view-detail.active", timeout=10000)
    page.evaluate("document.querySelector('.detail-scroll').scrollTop = 1200")
    page.wait_for_timeout(300)
    box = page.evaluate("""() => {
      const sc = document.querySelector('.detail-scroll').getBoundingClientRect();
      const head = document.querySelector('.d-head').getBoundingClientRect();
      const kb = document.querySelector('#kanban-panel').getBoundingClientRect();
      return {headTop: Math.round(head.top), headBottom: Math.round(head.bottom),
              kanbanTop: Math.round(kb.top), scrollTop: Math.round(sc.top),
              scrollBottom: Math.round(sc.bottom),
              headNested: !!document.querySelector('.detail-scroll .d-head')};
    }""")
    assert not box["headNested"], "头栏又回到滚动区里了：滚动后它会跟着内容跑或盖住按钮"
    assert 0 <= box["headTop"] < box["scrollTop"], f"头栏没有常驻在滚动区上方：{box}"
    assert box["headBottom"] <= box["scrollTop"], f"头栏与滚动区重叠：{box}"
    assert box["scrollTop"] < box["kanbanTop"] < box["scrollBottom"], \
        f"宽屏滚动时任务板没留在视野里：{box}"
    assert box["kanbanTop"] >= box["headBottom"], f"任务板压住了头栏：{box}"


def test_attention_kpi_opens_inbox_and_is_keyboard_activatable(ui):
    """「需要关注」不是只能看的数字：点它 / 键盘 Enter 直接进拍板列表。"""
    page, api, _ = ui
    p = make_project(api, "关注入口项目")
    api.post(f"/api/projects/{p['id']}/tasks",
             {"title": "卡住等拍板", "status": "阻塞", "blocked_reason": "在等接口文档"})
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".kpi[data-act='openInbox']", timeout=15000)
    kpi = page.locator(".kpi[data-act='openInbox']")
    assert "查看" in kpi.inner_text()
    kpi.focus()
    page.keyboard.press("Enter")
    page.wait_for_selector("#inbox-modal.show", timeout=5000)
    # 与 test_inbox_badge_modal_and_jump 同款时序（那条 2026-11-26 已修，这条漏了）：
    # openInbox 先开弹窗渲染占位「加载中…」，再异步 fetch 补正文 —— 只等 .show 就
    # inner_text() 赌的是 fetch 比断言快，慢 runner 上读到占位文案假红（PR 组 CI
    # 实测中招、push 组同一步通过）。等正文真的到达再断言；真渲染不出来照样红，
    # 且失败时把当时的正文带出来。
    try:
        page.wait_for_function(
            "() => {const b = document.getElementById('inbox-body');"
            "return b && b.innerText.includes('在等接口文档');}",
            timeout=10000)
    except Exception:
        raise AssertionError(
            f"待拍板面板没渲染出正文：{page.locator('#inbox-body').inner_text()!r}")
    assert "在等接口文档" in page.locator("#inbox-body").inner_text()


def test_search_clear_button_restores_the_full_board(ui):
    """清空按钮：有输入才露头，点一下回到全量列表并把焦点留在搜索框。

    以前退出一段搜索只能全选删除 —— 在窄窗口里连全选都容易点歪。
    """
    page, api, _ = ui
    make_project(api, "清空搜索甲项目")
    make_project(api, "清空搜索乙项目")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    total = page.locator(".pcard").count()
    assert page.locator("#search-clear").is_hidden(), "空搜索框旁边不该挂着清空按钮"

    page.fill("#search", "甲")
    page.wait_for_timeout(900)                       # 搜索是 120ms 防抖 + 渲染
    assert page.locator("#search-clear").is_visible(), "输入了内容却没出现清空按钮"
    assert page.locator(".pcard").count() < total

    page.click("#search-clear")
    page.wait_for_timeout(400)
    assert page.input_value("#search") == ""
    assert page.locator("#search-clear").is_hidden(), "清空之后按钮自己该收起来"
    assert page.locator(".pcard").count() == total, "清空搜索没有回到全量列表"
    assert page.evaluate("document.activeElement && document.activeElement.id") == "search", \
        "清空后焦点跑了，想接着搜还得再点一次输入框"

    # 键盘 Esc 也能退出搜索（标准交互）：输入后按 Esc，列表回来、焦点留在框里
    page.fill("#search", "乙")
    page.wait_for_timeout(300)
    page.press("#search", "Escape")
    page.wait_for_timeout(400)
    assert page.input_value("#search") == "", "Esc 没有清空搜索词"
    assert page.locator(".pcard").count() == total, "Esc 清空后没有回到全量列表"
    assert page.evaluate("document.activeElement && document.activeElement.id") == "search"


def test_empty_filter_and_search_offer_a_way_back(ui):
    """筛选为空 / 搜索无结果时，除了提示还要有一个就地按钮回到全部。

    以前提示写着「点全部」或「清空搜索」，但用户得自己回头找 chip 和清空按钮；
    这里把两步合成一个动作。
    """
    page, api, _ = ui
    make_project(api, "空结果甲项目")
    make_project(api, "空结果乙项目")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_function("() => document.querySelectorAll('.pcard').length === 2", timeout=15000)

    page.click(".filter-bar .chip:has-text('已完成')")
    page.wait_for_selector("#empty-action", state="visible", timeout=5000)
    assert "查看全部项目" in page.locator("#empty-action").inner_text()
    page.click("#empty-action")
    page.wait_for_function("() => document.querySelectorAll('.pcard').length === 2", timeout=10000)
    assert page.locator(".filter-bar .chip.active").inner_text().strip() == "全部", \
        "回到全部后 chip 高亮没同步"

    page.fill("#search", "zzz不可能匹配zzz")
    page.wait_for_selector("#empty-action", state="visible", timeout=5000)
    assert "清空搜索" in page.locator("#empty-action").inner_text()
    page.click("#empty-action")
    page.wait_for_function("() => document.querySelectorAll('.pcard').length === 2", timeout=10000)
    assert page.input_value("#search") == ""


def test_project_without_tasks_shows_a_single_empty_board(ui):
    """零任务项目不要摊开五个空列：给一个明确的空态和「新建第一个任务」。"""
    page, api, _ = ui
    make_project(api, "零任务空态项目")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    page.click(".pcard:has-text('零任务空态项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    assert page.locator("#kanban-empty").is_visible(), "零任务项目没给空态"
    assert not page.locator("#kanban-board").is_visible(), "零任务还摊开五个空列"

    page.click("#kanban-empty [data-act='openTaskModal']")
    page.wait_for_selector("#task-modal.show", timeout=10000)
    page.fill("#t-title", "第一条任务")
    page.click("[data-act='saveTask']")
    page.wait_for_selector("#task-modal", state="hidden", timeout=10000)
    page.wait_for_selector("#kanban-board", state="visible", timeout=10000)
    assert not page.locator("#kanban-empty").is_visible(), "有任务后空态还在"
    assert "第一条任务" in page.locator("#col-todo").inner_text()


def test_empty_board_offers_a_three_step_onboarding(ui):
    """真一个项目都没有时给三步引导；有项目时这块必须收起来。

    引导只在 `!projects.length` 分支出现 —— 搜不到、筛不到都不该冒出"新建第一个项目"。
    """
    page, api, _ = ui
    make_project(api, "占位项目让引导先藏着")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".pcard", timeout=15000)
    assert not page.locator("#empty-onboard").is_visible(), "还有项目却冒出了新手引导"

    for p in api.get("/api/projects")[1]["projects"]:
        api.delete(f"/api/projects/{p['id']}")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector("#empty", state="visible", timeout=15000)
    onb = page.locator("#empty-onboard")
    assert onb.is_visible(), "空看板没给新手引导"
    assert page.locator(".empty-steps span").count() == 3, "三步引导不完整"
    assert not page.locator("#list-head").is_visible(), "真空看板还挂着「项目 / 按最近更新排序」表头"
    txt = onb.inner_text()
    for must in ("新建项目", "交接说明", "复制"):
        assert must in txt, f"三步引导缺了「{must}」：{txt}"

    onb.locator("button[data-act='openProjectModal']").click()
    page.wait_for_selector("#proj-modal.show", timeout=10000)


def test_first_real_create_tells_the_user_the_samples_stood_down(ui):
    """第一笔真实创建时，示例数据会被整体丢弃（后端「首次落盘」分支：内置示例只用于
    引导、不跟着真实数据落盘）。toast 必须把这件事说透 —— 否则新用户会以为自己的
    示例数据被误删（2026-10-25 走查实测：toast 只说「项目已创建」，4 个示例无声消失）。"""
    page, api, _ = ui
    seeded = api.get("/api/projects")[1]["projects"]
    assert seeded and all(p["id"].startswith("sample-") for p in seeded),         "前置：ui 夹具初始应为纯示例数据"
    page.wait_for_selector(".pcard", timeout=15000)
    page.click("[data-act='openProjectModal']")
    page.wait_for_selector("#proj-modal.show", timeout=10000)
    page.fill("#f-name", "首个真实项目")
    page.click("#proj-modal [data-act='saveProject']")
    page.wait_for_selector("#toast .toast-item.show", timeout=10000)
    toast = page.locator("#toast").inner_text()
    assert "示例数据" in toast and "让位" in toast, f"toast 没把示例让位说透：{toast}"
    page.wait_for_selector(".pcard", timeout=15000)
    cards = api.get("/api/projects")[1]["projects"]
    assert [p["name"] for p in cards] == ["首个真实项目"], "示例应退场、只留首笔真实项目"


def test_memory_form_button_does_not_overflow_the_sidebar(ui):
    """记忆表单的按钮必须留在侧栏面板里。

    2026-10-22 实测溢出 88px：「存」按钮跑到隔壁列的地盘上，鼠标点上去命中的是
    隔壁列（Playwright 报 intercepts pointer events）。这条直接量几何，不再靠点击碰运气。
    """
    page, api, _ = ui
    make_project(api, "记忆表单几何项目")
    page.reload(wait_until="domcontentloaded")
    page.click(".pcard:has-text('记忆表单几何项目')")
    page.wait_for_selector("#view-detail.active", timeout=10000)
    page.click("[data-act='toggleMemoryForm']")
    page.wait_for_selector("#memory-form", state="visible", timeout=10000)

    geo = page.evaluate("""() => {
      const form = document.querySelector('#memory-form');
      const panel = form.closest('.panel');
      const btn = form.querySelector("[data-act='saveMemory']");
      const f = form.getBoundingClientRect(), p = panel.getBoundingClientRect();
      const b = btn.getBoundingClientRect();
      return {formRight: f.right, panelRight: p.right, btnRight: b.right, btnLeft: b.left};
    }""")
    assert geo["formRight"] <= geo["panelRight"] + 0.5, f"表单比面板还宽：{geo}"
    assert geo["btnRight"] <= geo["panelRight"] + 0.5, f"按钮溢出面板右侧：{geo}"



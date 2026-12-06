/* 详情视图：打开与重绘 / 面板折叠 / 刷新时机 / 列内排序。*/
// ============ 详情页面板折叠 ============
// 详情页左列十来块面板全展开要滚很久，而「项目背景 / 看板说的 vs 代码 / 项目记忆」是
// 接手时才细看的参考信息，日常更关心任务与时间轴。这里让每块面板的**标题本身**成为开关
// （h3 加 role=button + data-keyact，点击与 Enter/空格走同一条路），低频的默认收起,
// 折叠态记在 localStorage，下次打开保持一致。
// 默认只收起真正"接手时才细看"的那一块（项目背景）。另外两块**不折**：
// · 项目记忆：记决策/坑/约定是持续动作，不是接手时才看；它自己的列表也有滚动区
// · 看板说的 vs 代码：它是**告警出口**（进度对不上、refs 失效、代码停了都从这里说），
//   默认收起等于把要动手的信号藏起来 —— 2026-10-17 加 refs 失效检测时实测到这点
const PANEL_DEFAULT_COLLAPSED = ["项目背景"];

function _panelKey(panel, h3) {
  return "kanban-panel-" + (panel.id || (h3.textContent || "").trim().slice(0, 14));
}

function _applyPanelCollapse(panel, collapsed) {
  panel.classList.toggle("collapsed", collapsed);
  const h3 = panel.querySelector(":scope > h3");
  const trigger = h3 && (h3.querySelector(".panel-collapse-btn") || h3);
  if (trigger) trigger.setAttribute("aria-expanded", String(!collapsed));
}

function initPanelCollapse() {
  document.querySelectorAll(".panel").forEach(panel => {
    const h3 = panel.querySelector(":scope > h3");
    if (!h3 || h3.dataset.collapsible) return;
    h3.dataset.collapsible = "1";
    const trigger = h3.querySelector(".panel-collapse-btn") || h3;
    trigger.dataset.act = "togglePanel";     // 复用全局 click 委托
    trigger.classList.add("panel-head-toggle");
    if (trigger === h3) {
      trigger.dataset.keyact = "1";          // h3 不是原生按钮，才需要补键盘激活
      trigger.tabIndex = 0;
      trigger.setAttribute("role", "button");
    }
    const text = (h3.textContent || "").trim();
    let collapsed = false;
    try { collapsed = localStorage.getItem(_panelKey(panel, h3)) === "1"; } catch (e) { collapsed = false; }
    if (!collapsed && PANEL_DEFAULT_COLLAPSED.some(k => text.includes(k))) collapsed = true;
    _applyPanelCollapse(panel, collapsed);
  });
}

function togglePanel(el) {
  const panel = el.closest(".panel");
  if (!panel) return;
  const collapsed = !panel.classList.contains("collapsed");
  _applyPanelCollapse(panel, collapsed);
  try { localStorage.setItem(_panelKey(panel, panel.querySelector(":scope > h3")), collapsed ? "1" : "0"); } catch (e) {}
}

// ============ 详情 ============
function setDetailState(mode, err, pid) {
  const box = document.getElementById("detail-state");
  if (!mode) { box.style.display = "none"; box.innerHTML = ""; return; }
  box.innerHTML = mode === "loading"
    ? "加载中…"
    : "<div>打开失败：" + esc(err || "未知错误") + "</div>"
      + '<button class="btn" data-act="retryDetail" data-arg="' + esc(pid || "") + '">重试</button>';
  box.style.display = "flex";
}

async function openDetail(pid) {
  pushRecent(pid);
  currentPid = pid;
  // 换项目看一眼就要一份现值：清掉上一份 git 缓存（同一次停留期间仍复用，
  // 免得每存一个任务就去跑一次 git log）
  gitCache = { pid: null, data: null, failed: null };
  document.getElementById("view-overview").style.display = "none";
  document.getElementById("view-detail").classList.add("active");
  setDetailState("loading");
  try {
    current = await api("/api/projects/" + pid);
    setDetailState(null);
    renderDetail();
    startRepoWatch(pid);
  } catch (e) {
    setDetailState("error", e.message, pid);   // 停在原地让人能重试，而不是闪一条 toast
  }
}

function showOverview() {
  stopRepoWatch();
  document.getElementById("view-overview").style.display = "block";
  document.getElementById("view-detail").classList.remove("active");
  loadOverview();
}

// 看板的数据会被"别人"改掉：MCP 服务是另一个进程，桌面端也可能开着第二个窗口，
// 或者刚被某个智能体用 kanban_update_task 写过。以前切回窗口看到的还是离开时的样子，
// 得手动点刷新才知道变了 —— 这里在窗口重新可见/重新获得焦点时补一次拉取。
(function bindRefreshOnReturn() {
  let lastAt = 0;
  const refresh = () => {
    if (document.hidden) return;
    const now = Date.now();
    if (now - lastAt < 4000) return;     // 防抖：最小化恢复/反复切窗不该连打接口
    lastAt = now;
    const detail = document.getElementById("view-detail");
    if (detail.classList.contains("active") && currentPid) {
      api("/api/projects/" + currentPid)
        .then(p => { current = p; renderDetail(); })
        .catch(e => toast("刷新当前项目失败：" + e.message));
    }
    loadOverview();
  };
  document.addEventListener("visibilitychange", refresh);
  window.addEventListener("focus", refresh);
})();

// 列内排序（只影响显示，不动数据顺序 —— 数据顺序由新建/更新的时间决定）
let taskSortMode = "default";
try { taskSortMode = localStorage.getItem("kanban-task-sort") || "default"; } catch (e) {}
let taskViewMode = "board";
try {
  const savedView = localStorage.getItem("kanban-task-view") || "board";
  if (["board", "table", "gantt"].includes(savedView)) taskViewMode = savedView;
} catch (e) {}
let ganttState = null;

function setTaskView(mode) {
  if (!["board", "table", "gantt"].includes(mode)) return;
  taskViewMode = mode;
  try { localStorage.setItem("kanban-task-view", mode); } catch (e) {}
  applyTaskView();
  if (current) renderDetail();
}

function applyTaskView() {
  ["board", "table", "gantt"].forEach(mode => {
    const tab = document.getElementById("task-view-tab-" + mode);
    const panel = document.getElementById("task-view-" + mode);
    if (tab) {
      tab.setAttribute("aria-selected", String(mode === taskViewMode));
      tab.tabIndex = mode === taskViewMode ? 0 : -1;
    }
    if (panel) panel.hidden = mode !== taskViewMode;
  });
}

function clearTaskFilters() {
  taskQuery = "";
  taskAgentFilter = "";
  colPageSize = TASK_PAGE_STEP;
  const q = document.getElementById("task-search");
  const af = document.getElementById("task-agent-filter");
  if (q) q.value = "";
  if (af) af.value = "";
  if (current) renderDetail();
}

function taskDependencySummary(task) {
  const deps = task.depends_on || [];
  let waiting = 0;
  deps.forEach(id => {
    const dep = (current.tasks || []).find(t => t.id === id);
    if (!dep || dep.status !== "已完成") waiting += 1;
  });
  return { total: deps.length, waiting };
}

function renderTaskListMore(containerId, total) {
  const box = document.getElementById(containerId);
  if (!box) return;
  box.innerHTML = "";
  if (total <= colPageSize) return;
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "btn small more-tasks";
  btn.textContent = `还有 ${total - colPageSize} 条，点此加载更多`;
  btn.setAttribute("data-act", "loadMoreTasks");
  box.appendChild(btn);
}

function renderTaskTable(tasks) {
  const body = document.getElementById("task-table-body");
  if (!body) return;
  body.innerHTML = "";
  tasks.slice(0, colPageSize).forEach(t => {
    const dep = taskDependencySummary(t);
    const tr = document.createElement("tr");
    tr.dataset.taskId = t.id;
    tr.innerHTML = `
      <td><button type="button" class="task-title-button" data-act="openTask" data-arg="${esc(t.id)}">${esc(t.title)}</button></td>
      <td><span class="badge st-${taskStCls(t.status)}">${esc(t.status)}</span></td>
      <td><span class="tag2 pri-${priCls(t.priority)}">${esc(t.priority)}</span></td>
      <td>${esc(t.agent || "—")}</td>
      <td>${esc(t.due_date || "—")}</td>
      <td>${esc(t.milestone || "—")}</td>
      <td>${dep.total ? `${dep.total} 条${dep.waiting ? ` · 等 ${dep.waiting}` : " · 已就绪"}` : "—"}</td>
      <td>${esc(t.updated_at || "—")}</td>`;
    body.appendChild(tr);
  });
  renderTaskListMore("task-table-more", tasks.length);
}

function parseTaskDate(value) {
  if (!value) return null;
  const text = String(value).trim();
  let d;
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) {
    const [y, m, day] = text.split("-").map(Number);
    d = new Date(y, m - 1, day, 12, 0, 0, 0);
  } else {
    d = new Date(text.replace(" ", "T"));
  }
  return Number.isNaN(d.getTime()) ? null : d;
}

function startOfDay(d) {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate(), 12, 0, 0, 0);
}

function addDays(d, days) {
  const out = new Date(d);
  out.setDate(out.getDate() + days);
  return out;
}

function taskSchedule(task) {
  const due = parseTaskDate(task.due_date);
  if (!due) return null;
  const created = parseTaskDate(task.created_at);
  const dueDay = startOfDay(due);
  const createdDay = created ? startOfDay(created) : null;
  const start = createdDay && createdDay < dueDay ? createdDay : dueDay;
  const lastDay = createdDay && createdDay > dueDay ? createdDay : dueDay;
  const end = addDays(lastDay, 1);
  return { start, end, dueDay };
}

function shortDate(d) {
  return `${String(d.getMonth() + 1).padStart(2, "0")}/${String(d.getDate()).padStart(2, "0")}`;
}

function ganttTimelineLeft(plot, ratio) {
  const labelWidth = parseFloat(getComputedStyle(plot).getPropertyValue("--gantt-label-width")) || 0;
  return labelWidth + (plot.clientWidth - labelWidth) * ratio;
}

function renderTaskGantt(tasks) {
  const rowsBox = document.getElementById("gantt-rows");
  const axis = document.getElementById("gantt-axis");
  const plot = document.getElementById("gantt-plot");
  const unscheduledBox = document.getElementById("gantt-unscheduled");
  if (!rowsBox || !axis || !plot || !unscheduledBox) return;
  rowsBox.innerHTML = "";
  axis.innerHTML = "";
  unscheduledBox.innerHTML = "";
  ganttState = null;
  const visible = tasks.slice(0, colPageSize);
  const scheduled = [];
  const unscheduled = [];
  visible.forEach(t => {
    const range = taskSchedule(t);
    if (range) scheduled.push({ task: t, ...range });
    else unscheduled.push(t);
  });
  document.getElementById("gantt-summary").textContent =
    `已排期 ${scheduled.length} · 待排期 ${unscheduled.length} · 显示 ${visible.length}/${tasks.length}`;

  if (scheduled.length) {
    plot.hidden = false;
    let min = new Date(Math.min(...scheduled.map(x => x.start.getTime())));
    let max = new Date(Math.max(...scheduled.map(x => x.end.getTime())));
    min = addDays(min, -1);
    max = addDays(max, 1);
    const totalDays = Math.max(1, Math.round((max - min) / 86400000));
    const width = Math.max(720, Math.min(2600, 160 + totalDays * 16));
    plot.style.width = width + "px";
    const tickCount = Math.min(6, totalDays + 1);
    for (let i = 0; i < tickCount; i++) {
      const ratio = tickCount === 1 ? 0 : i / (tickCount - 1);
      const tick = document.createElement("span");
      tick.className = "gantt-tick";
      tick.style.left = (ratio * 100) + "%";
      tick.style.transform = i === 0 ? "translateX(0)" : i === tickCount - 1 ? "translateX(-100%)" : "translateX(-50%)";
      tick.textContent = shortDate(new Date(min.getTime() + ratio * (max - min)));
      axis.appendChild(tick);
    }
    scheduled.forEach(({ task, start, end, dueDay }) => {
      const row = document.createElement("div");
      row.className = "gantt-row";
      row.dataset.taskId = task.id;
      const left = ((start - min) / (max - min)) * 100;
      const right = ((end - min) / (max - min)) * 100;
      const barWidth = Math.max(0.04, right - left);
      const dep = taskDependencySummary(task);
      // 逾期只由 due_date 决定：created 晚于 due（补录/拖期任务）只影响条宽，不代表逾期。
      // 且「今天到期」不算逾期，判据必须是今天严格晚于到期日。
      const isOverdue = task.status !== "已完成" && startOfDay(new Date()) > dueDay;
      row.innerHTML = `
        <div class="gantt-label"><span>${esc(task.title)}</span><small>${esc(task.status)}${dep.total ? ` · 前置 ${dep.total}` : ""}</small></div>
        <div class="gantt-track">
          <button type="button" class="gantt-bar st-${taskStCls(task.status)}${isOverdue ? " is-overdue" : ""}"
            data-act="openTask" data-arg="${esc(task.id)}" style="left:${left}%;width:${barWidth}%"
            aria-label="${esc(task.title)}，${esc(shortDate(start))} 至 ${esc(shortDate(addDays(end, -1)))}">${esc(shortDate(start))}</button>
        </div>`;
      rowsBox.appendChild(row);
    });
    const today = startOfDay(new Date());
    const todayRatio = today >= min && today <= max ? (today - min) / (max - min) : null;
    if (todayRatio !== null) {
      const line = document.createElement("div");
      line.className = "gantt-today-line";
      line.style.left = ganttTimelineLeft(plot, todayRatio) + "px";
      plot.appendChild(line);
    }
    ganttState = { scheduled, min, max, todayRatio };
    requestAnimationFrame(drawGanttLinks);
  } else {
    plot.hidden = true;
  }

  if (unscheduled.length) {
    const title = document.createElement("div");
    title.className = "gantt-unscheduled-title";
    title.textContent = `待排期 · ${unscheduled.length} 条（没有截止日期）`;
    unscheduledBox.appendChild(title);
    const list = document.createElement("div");
    list.className = "gantt-unscheduled-list";
    unscheduled.forEach(t => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "task-title-button";
      btn.dataset.act = "openTask";
      btn.dataset.arg = t.id;
      btn.textContent = t.title;
      list.appendChild(btn);
    });
    unscheduledBox.appendChild(list);
  }
  renderTaskListMore("gantt-more", tasks.length);
}

function drawGanttLinks() {
  const svg = document.getElementById("gantt-links");
  const plot = document.getElementById("gantt-plot");
  const rowsBox = document.getElementById("gantt-rows");
  if (!svg || !plot || !rowsBox || !ganttState || plot.hidden) return;
  const plotRect = plot.getBoundingClientRect();
  const positions = {};
  ganttState.scheduled.forEach(({ task }) => {
    const row = [...rowsBox.children].find(el => el.dataset.taskId === task.id);
    const track = row && row.querySelector(".gantt-track");
    const bar = row && row.querySelector(".gantt-bar");
    if (!track || !bar) return;
    const trackRect = track.getBoundingClientRect();
    const barRect = bar.getBoundingClientRect();
    positions[task.id] = {
      x1: barRect.left - plotRect.left,
      x2: barRect.right - plotRect.left,
      y: barRect.top - plotRect.top + barRect.height / 2,
      trackX: trackRect.left - plotRect.left,
    };
  });
  svg.setAttribute("width", String(plotRect.width));
  svg.setAttribute("height", String(plotRect.height));
  svg.innerHTML = '<defs><marker id="gantt-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" fill="var(--text-faint)"></path></marker></defs>';
  const todayLine = plot.querySelector(".gantt-today-line");
  if (todayLine && ganttState.todayRatio !== null) {
    todayLine.style.left = ganttTimelineLeft(plot, ganttState.todayRatio) + "px";
  }
  ganttState.scheduled.forEach(({ task }) => {
    const target = positions[task.id];
    if (!target) return;
    (task.depends_on || []).forEach(depId => {
      const source = positions[depId];
      const x1 = source ? source.x2 : target.trackX + 4;
      const y1 = source ? source.y : target.y - 10;
      const mid = x1 + (target.x1 - x1) / 2;
      const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("d", `M ${x1} ${y1} H ${mid} V ${target.y} H ${target.x1 - 3}`);
      path.setAttribute("class", source ? "gantt-dep-link" : "gantt-dep-link is-missing");
      path.setAttribute("marker-end", "url(#gantt-arrow)");
      path.dataset.from = depId;
      path.dataset.to = task.id;
      svg.appendChild(path);
    });
  });
}

window.addEventListener("resize", () => {
  if (taskViewMode === "gantt") requestAnimationFrame(drawGanttLinks);
});

// ============ 任务搜索 / 负责人筛选 / 列内分页（2026-11-03） ============
// 实测有 1500 条任务的看板：五个列一次全渲染，滚动卡、切项目慢。
// 这里做三件事：关键字搜索（标题/描述/负责人/阻塞原因/涉及文件）、按负责人筛选、
// 每列先渲染 50 张卡，其余折叠成"还有 N 条 · 加载更多"。
let taskQuery = "";
let taskAgentFilter = "";
let colPageSize = 50;
const TASK_PAGE_STEP = 50;

(function bindTaskFilters() {
  applyTaskView();
  const q = document.getElementById("task-search");
  const af = document.getElementById("task-agent-filter");
  if (q) q.addEventListener("input", () => {
    taskQuery = q.value.trim();
    colPageSize = TASK_PAGE_STEP;
    if (current) renderDetail();
  });
  if (af) af.addEventListener("change", () => {
    taskAgentFilter = af.value;
    colPageSize = TASK_PAGE_STEP;
    if (current) renderDetail();
  });
  const tabs = [...document.querySelectorAll('[role="tab"][data-act="setTaskView"]')];
  tabs.forEach((tab, index) => {
    tab.addEventListener("keydown", e => {
      let next = index;
      if (e.key === "ArrowRight") next = (index + 1) % tabs.length;
      else if (e.key === "ArrowLeft") next = (index - 1 + tabs.length) % tabs.length;
      else if (e.key === "Home") next = 0;
      else if (e.key === "End") next = tabs.length - 1;
      else return;
      e.preventDefault();
      tabs[next].focus();
      setTaskView(tabs[next].dataset.arg);
    });
  });
})();

function filterTasks(all) {
  const q = taskQuery.toLowerCase();
  return (all || []).filter(t => {
    const agent = String(t.agent || "").trim();
    if (taskAgentFilter) {
      if (taskAgentFilter === "__none" ? agent !== "" : agent !== taskAgentFilter) return false;
    }
    if (!q) return true;
    const hay = [t.title, t.desc, agent, t.blocked_reason, (t.refs || []).join(" ")]
      .map(x => String(x || "")).join(" ").toLowerCase();
    return hay.includes(q);
  });
}

function refreshAgentFilterOptions(all) {
  const sel = document.getElementById("task-agent-filter");
  if (!sel) return;
  const agents = [...new Set((all || []).map(t => String(t.agent || "").trim()).filter(Boolean))].sort();
  const cur = taskAgentFilter;
  sel.innerHTML = '<option value="">全部负责人</option>'
    + agents.map(a => `<option value="${esc(a)}">${esc(a)}</option>`).join("")
    + ((all || []).some(t => !String(t.agent || "").trim())
      ? '<option value="__none">（未指派）</option>' : "");
  sel.value = (cur === "__none" || agents.includes(cur)) ? cur : "";
  if (sel.value !== cur) taskAgentFilter = sel.value;   // 选中的人已不在列表里 → 自动回"全部"
}

function renderTaskColumnMore(colId, hiddenCount) {
  const col = document.getElementById(colId);
  if (!col || !hiddenCount) return;
  const btn = document.createElement("button");
  btn.className = "btn small more-tasks";
  btn.type = "button";
  btn.style.cssText = "width:100%;margin-top:6px";
  btn.textContent = `还有 ${hiddenCount} 条，点此加载更多`;
  // 交互一律走 data-act 委托（约定 3），不挂内联 onclick —— 动态建的按钮也一样
  btn.setAttribute("data-act", "loadMoreTasks");
  col.appendChild(btn);
}

function sortTasks(tasks, mode) {
  const arr = (tasks || []).slice();
  const pri = { "高": 0, "中": 1, "低": 2 };
  if (mode === "priority") {
    arr.sort((a, b) => (pri[a.priority] ?? 1) - (pri[b.priority] ?? 1)
      || String(b.updated_at || "").localeCompare(String(a.updated_at || "")));
  } else if (mode === "due") {
    // 已完成的往后排；没设截止的排在有截止的后面
    const key = t => (t.status === "已完成" ? "9" : "0") + (t.due_date || "9999-12-31");
    arr.sort((a, b) => key(a).localeCompare(key(b)));
  } else if (mode === "updated") {
    arr.sort((a, b) => String(b.updated_at || "").localeCompare(String(a.updated_at || "")));
  }
  return arr;
}

function renderDetail() {
  const p = current;
  const stName = STATUS_SET.has(p.status) ? p.status : "规划中";
  const prName = PRIORITY_SET.has(p.priority) ? p.priority : "中";
  const prog = Math.max(0, Math.min(100, Number(p.progress) || 0));
  document.getElementById("d-name").textContent = p.name;
  const st = document.getElementById("d-status");
  st.className = "badge st-" + stName;
  st.textContent = stName;
  const pr = document.getElementById("d-priority");
  pr.className = "badge pr-" + prName;
  pr.textContent = "优先级 " + prName;
  document.getElementById("d-progress-val").textContent = prog + "%";
  document.getElementById("d-progress-num").textContent = prog + "%";
  document.getElementById("d-progress-bar").style.width = prog + "%";
  document.getElementById("d-repo").textContent = p.repo_path || "—";
  document.getElementById("d-tags").textContent = (p.tags || []).join("、") || "—";
  document.getElementById("d-updated").textContent = p.updated_at || "—";
  document.getElementById("d-background").innerHTML = renderMarkdown(p.background || "（未填写）");
  document.getElementById("d-handoff").innerHTML = renderMarkdown(p.handoff_note || "（未填写，建议补充给智能体的交接说明）");
  document.getElementById("d-next").innerHTML = renderMarkdown(p.next_action || "（未填写）");
  renderReadiness(p.id);
  renderMemories(p.id);
  renderMilestones();
  renderTimeline();
  const allTasks = p.tasks || [];
  const tasks = sortTasks(filterTasks(allTasks), taskSortMode);
  refreshAgentFilterOptions(allTasks);
  const board = document.getElementById("kanban-board");
  const boardEmpty = document.getElementById("kanban-empty");
  const filterEmpty = document.getElementById("task-filter-empty");
  if (board) board.style.display = allTasks.length && taskViewMode === "board" ? "" : "none";
  if (boardEmpty) boardEmpty.hidden = allTasks.length > 0;
  if (filterEmpty) filterEmpty.hidden = allTasks.length === 0 || tasks.length > 0;
  const clearFilters = document.getElementById("task-clear-filters");
  if (clearFilters) clearFilters.hidden = !taskQuery && !taskAgentFilter;
  document.getElementById("d-task-total").textContent =
    "共 " + allTasks.length + " 个任务"
    + (tasks.length !== allTasks.length ? " · 筛选后 " + tasks.length : "")
    + (tasks.length ? (taskViewMode === "board"
      ? "（每列显示前 " + colPageSize + " 条）"
      : "（显示前 " + colPageSize + " 条）") : "");
  if (taskViewMode === "board") {
    const cols = { "待办": "col-todo", "进行中": "col-doing", "待审查": "col-review", "已完成": "col-done", "阻塞": "col-blocked" };
  const counts = { "待办": 0, "进行中": 0, "待审查": 0, "已完成": 0, "阻塞": 0 };
  const shown = { "待办": 0, "进行中": 0, "待审查": 0, "已完成": 0, "阻塞": 0 };
  const hidden = { "待办": 0, "进行中": 0, "待审查": 0, "已完成": 0, "阻塞": 0 };
  for (const k of Object.keys(cols)) document.getElementById(cols[k]).innerHTML = "";
  tasks.forEach(t => {
    const tst = taskStCls(t.status);
    const tpri = priCls(t.priority);
    counts[tst] = (counts[tst] || 0) + 1;
    // 分页：前 colPageSize 条正常渲染，其余只计数不建 DOM（1500 条时这是主要收益）
    if (shown[tst] >= colPageSize) { hidden[tst] += 1; return; }
    shown[tst] += 1;
    const el = document.createElement("div");
    el.className = "tcard";
    el.draggable = true;
    el.tabIndex = 0;
    el.dataset.keyact = "1";            // 键盘 Enter/空格 也能打开（见全局 keydown）
    el.dataset.tid = t.id;               // 触屏长按拖拽靠它认任务（HTML5 路径走 dataTransfer）
    el.onclick = () => openTaskModal(t.id);
    el.ondragstart = (e) => {
      e.dataTransfer.setData("text/plain", t.id);
      e.dataTransfer.effectAllowed = "move";
      el.classList.add("dragging");
    };
    el.ondragend = () => el.classList.remove("dragging");
    const refHtml = (t.refs && t.refs.length)
      ? `<div class="td" style="font-family:Consolas,monospace;font-size:11px">📍 ${t.refs.map(r => esc(r)).join("、")}</div>`
      : "";
    const accCnt = (t.acceptance && t.acceptance.length) || 0;
    const accHtml = accCnt ? `<span class="acc-chip" title="验收标准 ${accCnt} 条（编辑任务可查看）">☑ ${accCnt}</span>` : "";
    const depHtml = (t.depends_on && t.depends_on.length && t.status !== "已完成")
      ? (() => {
          // 光列「前置：A、B」没回答那个真正的问题：**这条现在能不能动手**。
          // 后端在 /api/context 与 /api/projects/{pid}/next 里都算了 waiting_for，
          // 界面上一直没有 —— 用户判断"下一步做哪条"只能自己对着四列看。
          const pend = [], sat = [];
          t.depends_on.forEach(d => {
            const x = (current.tasks || []).find(y => y.id === d);
            (x && x.status === "已完成" ? sat : pend).push(x ? x.title : d);
          });
          if (!pend.length) {
            return `<div class="td dep-line free" style="font-size:11px">✓ ${sat.length} 条前置已完成，可以动手</div>`;
          }
          return `<div class="td dep-line wait" style="font-size:11px">在等 ${pend.length} 条前置：${pend.map(esc).join("、")}</div>`;
        })()
      : "";
    // 「这条多久没动静了」：journal 是后端每次状态流转自动记一条的，天然就是活动时间线。
    // 以前 journal 只在任务编辑弹窗里出现，卡片上看不出"这条今天还在动"还是"三周没人碰"。
    const lastBeat = (t.journal && t.journal.length)
      ? (t.journal[t.journal.length - 1].time || t.updated_at || "") : (t.updated_at || "");
    const idleD = daysSince(lastBeat);
    const idleHtml = (t.status !== "已完成" && idleD !== null && idleD >= 7)
      ? `<span class="idle-chip long">⏱ ${idleD} 天没记录</span>` : "";
    const reviewHtml = (t.status === "待审查" && current && current.repo_path)
      ? `<span class="review-chip" title="验收时去详情页「代码现实」对照最近提交">🛂 待审查</span>` : "";
    const di = dueInfo(t);
    const dueHtml = di ? `<span class="due-badge ${di.cls}">📅 ${esc(di.text)}</span>` : "";
    // 阻塞原因放正文（不只藏在编辑弹窗里）：它是"这条为什么停着"的答案，
    // 也是用户决定"去解决还是放弃"的材料（第六轮吸取：阻塞必带原因）。
    const blockHtml = (t.status === "阻塞" && t.blocked_reason)
      ? `<div class="td blocked-reason" title="${esc(t.blocked_reason)}">⛔ ${esc(t.blocked_reason)}</div>` : "";
    el.innerHTML = `
      <div class="tt">${esc(t.title)}${dueHtml}</div>
      ${t.desc ? `<div class="td">${esc(t.desc)}</div>` : ""}
      ${blockHtml}
      ${refHtml}
      ${depHtml}
      <div class="tfoot">
        <span class="tag2 pri-${tpri}">${esc(tpri)}</span>
        ${t.agent ? `<span class="agent">🤖 ${esc(t.agent)}</span>` : ""}
        ${accHtml}
        ${reviewHtml ? `<span style="margin-left:auto">${reviewHtml}</span>` : idleHtml ? `<span style="margin-left:auto">${idleHtml}</span>` : ""}
      </div>`;
    document.getElementById(cols[tst] || "col-todo").appendChild(el);
  });
  for (const [k, v] of Object.entries(counts)) {
    document.getElementById("c-" + ({ "待办": "todo", "进行中": "doing", "待审查": "review", "已完成": "done", "阻塞": "blocked" }[k])).textContent = v;
  }
  // 每列折叠入口（只在该列被截断时出现）
  for (const k of Object.keys(cols)) renderTaskColumnMore(cols[k], hidden[k]);
  } else if (taskViewMode === "table") {
    renderTaskTable(tasks);
  } else {
    renderTaskGantt(tasks);
  }
  renderReality();
  renderGraph();
  renderStats();
}



// ============ 仓库变化雷达 ============
// 只在详情页停留时轮询当前仓库；检测到变化才提示，不自动写 progress。
let _repoWatchTimer = null;
let _repoWatchEvent = null;

function stopRepoWatch() {
  if (_repoWatchTimer) {
    clearInterval(_repoWatchTimer);
    _repoWatchTimer = null;
  }
  _repoWatchEvent = null;
  const el = document.getElementById("repo-watch");
  if (el) { el.hidden = true; el.innerHTML = ""; }
}

function _repoWatchHtml(e) {
  const head = (e.head && e.head.hash) ? e.head.hash : "—";
  const dirty = Number(e.dirty_count || 0);
  const files = (e.dirty_files || []).slice(0, 4).map(esc).join("、");
  const suggestion = (e.suggested_progress !== null && e.suggested_progress !== undefined)
    ? `建议进度 ${e.current_progress}% → ${e.suggested_progress}%`
    : "代码已变化，请确认下一步";
  return `
    <div class="rw-mark"></div>
    <div class="rw-body">
      <div class="rw-title">代码有变化 <span class="rw-head">${esc(head)}</span></div>
      <div class="rw-meta">${dirty ? `${dirty} 个未提交文件${files ? "：" + files : ""}` : "有新提交"} · ${esc(suggestion)}</div>
      ${e.reason ? `<div class="rw-reason">${esc(e.reason)}</div>` : ""}
    </div>
    <div class="rw-actions">
      <button class="btn primary small" data-act="repoAck">${e.suggested_progress !== null && e.suggested_progress !== undefined ? "确认并同步" : "标记已读"}</button>
      <button class="btn small" data-act="repoLater">稍后</button>
    </div>`;
}

async function loadRepoWatch(pid) {
  const el = document.getElementById("repo-watch");
  if (!el) return;
  try {
    // 点名扫描会建立/刷新基线（有副作用），走 POST；总览巡检仍走 GET（js-overview.js）。
    const r = await api("/api/repo-watch?pid=" + encodeURIComponent(pid),
      { method: "POST", body: "{}" });
    const e = (r.changes || [])[0];
    _repoWatchEvent = e || null;
    if (!e || !e.changed) { el.hidden = true; el.innerHTML = ""; return; }
    el.innerHTML = _repoWatchHtml(e);
    el.hidden = false;
  } catch (e) {
    // 仓库不可读/网络失败时不要把详情页搞成错误页；下次轮询再试。
    el.hidden = true;
  }
}

function startRepoWatch(pid) {
  stopRepoWatch();
  if (!pid) return;
  loadRepoWatch(pid);
  _repoWatchTimer = setInterval(() => {
    if (document.hidden) return;                 // 窗口不可见时不跑 git 扫描
    if (document.getElementById("view-detail").classList.contains("active") && currentPid === pid) {
      loadRepoWatch(pid);
    }
  }, 15000);
}

async function ackRepoWatch() {
  if (!_repoWatchEvent || !currentPid) return;
  const progress = _repoWatchEvent.suggested_progress;
  try {
    const r = await api("/api/projects/" + encodeURIComponent(currentPid) + "/repo-ack", {
      method: "POST",
      body: JSON.stringify({ progress: progress == null ? null : progress, note: "代码变化雷达" }),
    });
    toast(progress == null ? "已标记代码变化" : `已同步进度：${r.before}% → ${r.after}%`);
    stopRepoWatch();
    await openDetail(currentPid);
  } catch (e) {
    toast("同步失败：" + e.message);
  }
}

function dismissRepoWatch() {
  const el = document.getElementById("repo-watch");
  if (el) { el.hidden = true; el.innerHTML = ""; }
  stopRepoWatch();
  toast("已稍后处理；下次打开详情会再提醒");
}

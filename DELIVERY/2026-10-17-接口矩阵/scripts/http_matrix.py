# -*- coding: utf-8 -*-
"""HTTP API surface matrix. Runs against an isolated server with real config.

Every entry is keyed by the OpenAPI path template so the final report can prove
all 60 routes were exercised. Destructive operations are isolated to temp data.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

BASE = "http://127.0.0.1:18400"
OUT = Path(__file__).resolve().parent
TMP = Path(os.environ["TEMP"]) / ("kanban_api_fixtures_" + uuid.uuid4().hex[:8])
TMP.mkdir(parents=True, exist_ok=True)
REPO = TMP / "repo"
REPO.mkdir()
SESSION_DIR = TMP / "sessions"
SESSION_DIR.mkdir()
EXPORT_DIR = TMP / "exports"
EXPORT_DIR.mkdir()
AGENT_DIR = TMP / "agent-files"
AGENT_DIR.mkdir()

results = []
started = time.time()


def call(method, path, body=None, headers=None, timeout=180):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            ct = resp.headers.get("content-type", "")
            payload = None
            if "json" in ct:
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except Exception:
                    payload = raw.decode("utf-8", "replace")
            else:
                payload = raw.decode("utf-8", "replace")
            return resp.status, payload, ct, round((time.time() - t0) * 1000, 1)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            payload = raw.decode("utf-8", "replace")
        return e.code, payload, e.headers.get("content-type", ""), round((time.time() - t0) * 1000, 1)


def record(route_key, method, path, status, expected, payload=None, note="", ms=None):
    ok = status in expected if isinstance(expected, (set, tuple, list)) else status == expected
    detail = ""
    if isinstance(payload, dict):
        for k in ("ok", "error", "detail", "id", "count", "total"):
            if k in payload:
                detail = f"{k}={str(payload[k])[:80]}"
                break
    elif isinstance(payload, str):
        detail = f"chars={len(payload)}"
    results.append({
        "route": route_key, "method": method, "path": path,
        "status": status, "expected": list(expected) if isinstance(expected, (set, tuple, list)) else [expected],
        "ok": ok, "ms": ms, "note": note, "detail": detail,
    })
    print(("PASS" if ok else "FAIL"), f"{status:3}", f"{method:6}", path, f"{ms}ms", note, detail)
    return ok


def expect(route_key, method, path, expected, body=None, headers=None, note="", timeout=180):
    st, payload, ct, ms = call(method, path, body, headers, timeout)
    return record(route_key, method, path, st, expected, payload, note, ms), payload


def git_repo():
    subprocess.run(["git", "init", "-q"], cwd=REPO, check=False)
    (REPO / "README.md").write_text("# api matrix repo\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=REPO, check=False)
    subprocess.run(["git", "-c", "user.name=API Matrix", "-c", "user.email=api@example.test",
                    "commit", "-qm", "init"], cwd=REPO, check=False)


git_repo()
(SESSION_DIR / "sample-session.txt").write_text(
    "刚才和执行器对齐了：导出模块改用流式写入，避免大文件内存溢出；本周五前补齐并发测试。"
    "下一步先完成接口矩阵，再回归全量测试。",
    encoding="utf-8",
)

# ---- 0. homepage / health / openapi ----
expect("GET /", "GET", "/", 200, note="首页")
expect("GET /api/health", "GET", "/api/health", 200, note="健康检查")
st, spec, _, ms = call("GET", "/openapi.json")
record("GET /openapi.json", "GET", "/openapi.json", st, 200, spec, "OpenAPI 文档", ms)

# ---- 1. create project ----
project_body = {
    "name": "API 矩阵项目",
    "status": "进行中",
    "progress": 35,
    "priority": "高",
    "tags": ["API", "矩阵"],
    "repo_path": str(REPO),
    "background": "API 全接口矩阵测试项目，覆盖所有核心接口与边界。",
    "handoff_note": "接口矩阵项目，交接时先看验证报告。",
    "next_action": "完成全接口矩阵",
    "milestones": [{"name": "接口矩阵", "done": False}],
}
st, project, _, ms = call("POST", "/api/projects", project_body)
record("POST /api/projects", "POST", "/api/projects", st, 201, project, "创建主项目", ms)
if st not in (200, 201):
    raise SystemExit(f"cannot create project: {st} {project}")
pid = project["id"]

# ---- 2. task / memory / view ----
task1_body = {
    "title": "接口矩阵任务 A",
    "desc": "验证所有 HTTP 接口的正常路径",
    "status": "进行中",
    "priority": "高",
    "agent": "cline",
    "due_date": "2026-10-20",
    "refs": ["app/main.py:1"],
    "acceptance": ["每个接口返回预期状态码", "报告可复核"],
    "milestone": "接口矩阵",
}
st, task1, _, ms = call("POST", f"/api/projects/{pid}/tasks", task1_body)
record("POST /api/projects/{pid}/tasks", "POST", f"/api/projects/{pid}/tasks", st, 201, task1, "创建任务 A", ms)
if st not in (200, 201):
    raise SystemExit(f"cannot create task: {st} {task1}")
tid1 = task1["id"]

st, task2, _, ms = call("POST", f"/api/projects/{pid}/tasks", {
    "title": "接口矩阵任务 B", "status": "待办", "priority": "中",
    "depends_on": [tid1], "acceptance": ["依赖 A 完成"],
})
record("POST /api/projects/{pid}/tasks (B)", "POST", f"/api/projects/{pid}/tasks", st, 201, task2, "创建任务 B", ms)
tid2 = task2["id"]

st, mem, _, ms = call("POST", "/api/memories", {
    "pid": pid, "type": "约定", "text": "API 矩阵记忆：所有接口都要有状态码证据。",
    "source": "接口测试", "expires": "2026-12-31",
})
record("POST /api/memories", "POST", "/api/memories", st, 201, mem, "创建记忆", ms)
mid = (mem.get("memory") or {}).get("id") if isinstance(mem, dict) else None

st, view, _, ms = call("POST", "/api/views", {"name": "API 矩阵视图", "filter": "进行中", "q": "接口"})
record("POST /api/views", "POST", "/api/views", st, 201, view, "创建视图", ms)
vid = view.get("id") if isinstance(view, dict) else None

# session source in temp config (does not touch real data)
st, cfg, _, ms = call("GET", "/api/ai/config")
record("GET /api/ai/config", "GET", "/api/ai/config", st, 200, cfg, "读取 AI 配置", ms)
st, _, _, ms = call("PUT", "/api/ai/config", {
    "session_sources": [{"name": "API Matrix", "path": str(SESSION_DIR), "type": "text"}],
})
record("PUT /api/ai/config", "PUT", "/api/ai/config", st, 200, None, "写入临时会话源", ms)

# ---- 3. reads ----
reads = [
    ("GET /api/projects", "GET", "/api/projects", 200, None, "项目列表"),
    (f"GET /api/projects/{{pid}}", "GET", f"/api/projects/{pid}", 200, None, "项目详情"),
    ("GET /api/projects/{pid}/stats", "GET", f"/api/projects/{pid}/stats", 200, None, "项目统计"),
    ("GET /api/projects/{pid}/next", "GET", f"/api/projects/{pid}/next", 200, None, "可执行任务"),
    ("GET /api/projects/{pid}/git", "GET", f"/api/projects/{pid}/git", 200, None, "git 快照"),
    ("GET /api/projects/{pid}/graph", "GET", f"/api/projects/{pid}/graph", 200, None, "依赖图"),
    ("GET /api/context/{pid}", "GET", f"/api/context/{pid}", 200, None, "代理上下文"),
    ("GET /api/stats", "GET", "/api/stats", 200, None, "全局统计"),
    ("GET /api/today", "GET", "/api/today", 200, None, "今日任务"),
    ("GET /api/inbox", "GET", "/api/inbox", 200, None, "收件箱"),
    ("GET /api/search/tasks", "GET", "/api/search/tasks?q=%E6%8E%A5%E5%8F%A3&limit=10", 200, None, "搜索任务"),
    ("GET /api/tasks/{tid}", "GET", f"/api/tasks/{tid1}", 200, None, "任务详情"),
    ("GET /api/usage", "GET", "/api/usage", 200, None, "用量"),
    ("GET /api/memories", "GET", f"/api/memories?pid={pid}", 200, None, "记忆列表"),
    ("GET /api/views", "GET", "/api/views", 200, None, "视图列表"),
]
for key, method, path, expected, body, note in reads:
    expect(key, method, path, expected, body, note=note)

# ---- 4. partial/full updates ----
expect("PATCH /api/projects/{pid}", "PATCH", f"/api/projects/{pid}", 200, {"progress": 55}, note="部分更新项目")
expect("PUT /api/projects/{pid}", "PUT", f"/api/projects/{pid}", 200, {**project, "progress": 56}, note="整体更新项目")
expect("PATCH /api/tasks/{tid}", "PATCH", f"/api/tasks/{tid1}", 200, {"status": "待审查"}, note="部分更新任务")
expect("PUT /api/tasks/{tid}", "PUT", f"/api/tasks/{tid1}", 200, {
    **task1_body, "status": "进行中", "desc": task1_body["desc"] + "（PUT 复核）",
}, note="整体更新任务")
expect("POST /api/tasks/{tid}/journal", "POST", f"/api/tasks/{tid1}/journal", 201,
       {"text": "API 矩阵：任务 journal 写入验证"}, note="任务日志")
expect("POST /api/projects/{pid}/assign", "POST", f"/api/projects/{pid}/assign", 200,
       {"agent": "cline", "priority": "高", "overwrite": False}, note="自动分配")

# ---- 5. exports ----
expect("GET /api/export/{pid}", "GET", f"/api/export/{pid}?redact=0", 200, note="交接 markdown")
expect("GET /api/export-all", "GET", "/api/export-all?redact=1", 200, note="全项目导出")
expect("GET /api/export/page/{pid}", "GET", f"/api/export/page/{pid}?redact=1", 200, note="接手页 HTML")
expect("POST /api/export/agentsmd/{pid}", "POST", f"/api/export/agentsmd/{pid}?redact=1", 200, note="AGENTS.md")
expect("POST /api/export/agent-files/{pid}", "POST", f"/api/export/agent-files/{pid}", 200, {
    "dir": str(AGENT_DIR), "targets": ["AGENTS.md", "CLAUDE.md"],
    "content": "# API Matrix\n\n这是接口矩阵生成的入口文件。", "overwrite": True,
}, note="多入口文件写入")
save_path = EXPORT_DIR / "matrix-export.md"
expect("POST /api/export/save", "POST", "/api/export/save", 200, {
    "filename": "matrix-export.md", "content": "# API Matrix Export\n", "path": str(save_path), "overwrite": True,
}, note="保存交接包")
expect("POST /api/export/save (409)", "POST", "/api/export/save", 409, {
    "filename": "matrix-export.md", "content": "# again\n", "path": str(save_path), "overwrite": False,
}, note="不覆盖已有文件")

# ---- 6. backup / export / import / restore ----
expect("POST /api/backup", "POST", "/api/backup", 200, note="创建快照")
st, backups, _, ms = call("GET", "/api/backups")
record("GET /api/backups", "GET", "/api/backups", st, 200, backups, "快照列表", ms)
st, exported, _, ms = call("GET", "/api/data/export")
record("GET /api/data/export", "GET", "/api/data/export", st, 200, exported, "全量数据导出", ms)
import_content = json.dumps(exported, ensure_ascii=False)
expect("POST /api/data/import", "POST", "/api/data/import", 200, {"content": import_content}, note="全量数据导入")
st, rec, _, ms = call("GET", "/api/recoverable")
record("GET /api/recoverable", "GET", "/api/recoverable", st, 200, rec, "可恢复来源", ms)
source = ""
if isinstance(rec, dict):
    for key in ("recoverable", "backups", "sources", "items"):
        rows = rec.get(key)
        if isinstance(rows, list) and rows:
            for row in rows:
                if row.get("usable", True) and row.get("source"):
                    source = row["source"]
                    break
            if source:
                break
if not source and isinstance(backups, dict):
    rows = backups.get("backups") or backups.get("items") or []
    if rows:
        source = rows[0].get("source") or rows[0].get("id") or rows[0].get("name") or ""
expect("POST /api/restore", "POST", "/api/restore", 200, {"source": source or "before-restore"}, note="恢复数据")

# ---- 7. AI endpoints (real config) ----
st, analyze, _, ms = call("POST", "/api/ai/analyze", timeout=300)
record("POST /api/ai/analyze", "POST", "/api/ai/analyze", st, 200, analyze, "监管分析（真实模型）", ms)
rid = analyze.get("id") if isinstance(analyze, dict) else None
st, reports, _, ms = call("GET", "/api/ai/reports")
record("GET /api/ai/reports", "GET", "/api/ai/reports", st, 200, reports, "报告列表", ms)
if rid:
    expect("GET /api/ai/reports/{rid}", "GET", f"/api/ai/reports/{rid}", 200, note="报告详情")
expect("GET /api/ai/trends", "GET", "/api/ai/trends", 200, note="健康趋势")
expect("POST /api/ai/apply-suggestions", "POST", "/api/ai/apply-suggestions?dry_run=1", 200,
       [{"project_id": pid, "field": "next_action", "value": "完成 API 矩阵验收"}], note="建议 dry-run")
expect("POST /api/ai/apply-suggestions", "POST", "/api/ai/apply-suggestions", 200,
       [{"project_id": pid, "field": "next_action", "value": "完成 API 矩阵验收"}], note="建议落地")
expect("POST /api/ai/handoff/{pid}", "POST", f"/api/ai/handoff/{pid}", 200, {"mode": "generate"}, note="AI 交接说明")
expect("POST /api/ai/command", "POST", "/api/ai/command", 200,
       {"text": "把 API 矩阵项目的下一步改成完成接口验收"}, note="自然语言指令")
expect("POST /api/ai/summarize", "POST", "/api/ai/summarize", 200,
       {"pid": pid, "text": "刚才对齐了：接口矩阵要覆盖正常与异常路径；本周五前补并发测试。下一步：先跑全接口矩阵。"},
       note="会话提炼")
expect("POST /api/ai/test", "POST", "/api/ai/test", 200, timeout=120, note="AI 连通测试")

# ---- 8. sessions ----
st, scan, _, ms = call("GET", "/api/sessions/scan")
record("GET /api/sessions/scan", "GET", "/api/sessions/scan", st, 200, scan, "会话扫描", ms)
session_path = None
if isinstance(scan, dict):
    rows = scan.get("sessions") or []
    if rows:
        session_path = rows[0].get("path")
if session_path:
    expect("GET /api/sessions/preview", "GET", "/api/sessions/preview?path=" + urllib.parse.quote(session_path, safe=""),
           200, note="会话预览")
    expect("POST /api/sessions/ingest", "POST", "/api/sessions/ingest", 200,
           {"pid": pid, "path": session_path}, note="会话入库（真实模型）")
else:
    record("GET /api/sessions/preview", "GET", "/api/sessions/preview", 0, 200, None, "未找到会话文件")
    record("POST /api/sessions/ingest", "POST", "/api/sessions/ingest", 0, 200, None, "未找到会话文件")

# ---- 9. delete lifecycle ----
expect("DELETE /api/tasks/{tid}", "DELETE", f"/api/tasks/{tid2}", 200, note="删除任务 B")
expect("DELETE /api/memories/{mid}", "DELETE", f"/api/memories/{mid}", 200, note="删除记忆")
expect("PATCH /api/views/{vid}", "PATCH", f"/api/views/{vid}", 200,
       {"name": "API 矩阵视图改", "filter": "全部", "q": ""}, note="重命名视图")
expect("DELETE /api/views/{vid}", "DELETE", f"/api/views/{vid}", 200, note="删除视图")
# bulk delete a throwaway project
st, throw, _, _ = call("POST", "/api/projects", {"name": "API 矩阵待批量删除", "status": "规划中"})
throw_id = throw["id"] if isinstance(throw, dict) else ""
expect("POST /api/projects/bulk-delete", "POST", "/api/projects/bulk-delete", 200,
       {"ids": [throw_id], "confirm": True}, note="批量删除")
# delete a throwaway project via single delete
st, throw2, _, _ = call("POST", "/api/projects", {"name": "API 矩阵待删除", "status": "规划中"})
throw2_id = throw2["id"] if isinstance(throw2, dict) else ""
expect("DELETE /api/projects/{pid}", "DELETE", f"/api/projects/{throw2_id}", 200, note="删除项目")

# ---- 10. explicit error paths ----
expect("GET /api/projects/{pid} (404)", "GET", "/api/projects/does-not-exist", 404, note="项目不存在")
expect("GET /api/tasks/{tid} (404)", "GET", "/api/tasks/does-not-exist", 404, note="任务不存在")
expect("GET /api/ai/reports/{rid} (404)", "GET", "/api/ai/reports/00000000_000000", 404, note="报告不存在")
expect("POST /api/projects (422)", "POST", "/api/projects", 422, {}, note="缺必填字段")
expect("PATCH /api/projects/{pid} (400)", "PATCH", f"/api/projects/{pid}", 400, {}, note="空 PATCH")
expect("POST /api/projects/bulk-delete (400)", "POST", "/api/projects/bulk-delete", 400,
       {"ids": ["x"], "confirm": False}, note="未确认")
expect("POST /api/export/save (400)", "POST", "/api/export/save", 400,
       {"filename": "x.md", "content": "x", "path": "relative.md"}, note="相对路径")
expect("GET /api/export/page/{pid} (404)", "GET", "/api/export/page/nope", 404, note="项目不存在")
expect("POST /api/data/import (400)", "POST", "/api/data/import", 400, {"content": "not json"}, note="非法 JSON")
expect("GET /api/sessions/preview (400)", "GET", "/api/sessions/preview?path=C%3A%5CWindows%5Cwin.ini", 400, note="非会话源")
expect("GET /api/projects (Origin)", "GET", "/api/projects", 403, headers={"Origin": "http://evil.example"}, note="跨站 Origin")
expect("POST /api/projects (Host)", "POST", "/api/projects", 403, {"name": "x"}, headers={"Host": "evil.example"}, note="异常 Host")

# ---- coverage summary ----
inv = json.loads((OUT / "inventory.json").read_text(encoding="utf-8"))
route_keys = set()
for row in inv:
    methods = row["methods"]
    if row["path"] == "/openapi.json":
        route_keys.add("GET /openapi.json")
        continue
    for m in methods:
        if m in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            route_keys.add(f"{m} {row['path']}")
seen = {r["route"] for r in results}
missing = sorted(k for k in route_keys if k not in seen)
extra = sorted(k for k in seen if k not in route_keys)
summary = {
    "base": BASE,
    "routes": len(route_keys),
    "checked": len(seen & route_keys),
    "results": len(results),
    "passed": sum(1 for r in results if r["ok"]),
    "failed": sum(1 for r in results if not r["ok"]),
    "missing_routes": missing,
    "extra_keys": extra,
    "elapsed_s": round(time.time() - started, 1),
    "detail": results,
}
(OUT / "http-matrix.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
print("\n=== HTTP MATRIX ===")
print(json.dumps({k: v for k, v in summary.items() if k != "detail"}, ensure_ascii=False, indent=2))
if summary["failed"]:
    raise SystemExit(1)

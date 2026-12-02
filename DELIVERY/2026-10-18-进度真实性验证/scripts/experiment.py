# -*- coding: utf-8 -*-
"""Verify whether file changes update project progress automatically, and whether AI does."""
from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

BASE = "http://127.0.0.1:18406"
WORK = Path(r"C:\Users\Admin（无密码）\.openclaw-autoclaw\agents\auto-designer\workspace\.cluster\progress-truth")
REPO = Path(os.environ["TEMP"]) / ("progress_repo_" + uuid.uuid4().hex[:8])
REPO.mkdir(parents=True)


def req(method, path, body=None, timeout=180):
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method,
                               headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if "json" in resp.headers.get("content-type", "") else raw
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


# target repo
(REPO / "src").mkdir()
(REPO / "README.md").write_text("# progress truth drill\n\n```bat\npytest -q\n```\n", encoding="utf-8")
(REPO / "src" / "app.py").write_text("def main():\n    return 1\n", encoding="utf-8")
subprocess.run(["git", "init", "-q"], cwd=REPO, check=False)
subprocess.run(["git", "add", "."], cwd=REPO, check=False)
subprocess.run(["git", "-c", "user.name=ProgressTruth", "-c", "user.email=pt@example.test",
                "commit", "-qm", "initial"], cwd=REPO, check=False)

st, project = req("POST", "/api/projects", {
    "name": "进度真实性验证",
    "status": "进行中",
    "progress": 35,
    "priority": "高",
    "repo_path": str(REPO),
    "background": "验证文件改动是否会自动改变项目 progress。",
    "next_action": "先完成当前功能，再观察进度是否自动同步。",
})
assert st == 201, (st, project)
pid = project["id"]


def project_now():
    st, p = req("GET", f"/api/projects/{pid}")
    assert st == 200, (st, p)
    return p.get("project", p)


def git_now():
    st, g = req("GET", f"/api/projects/{pid}/git")
    assert st == 200, (st, g)
    return g


before = project_now()
git_before = git_now()

# modify a file + commit, no HTTP write to the project
(REPO / "src" / "app.py").write_text("def main():\n    return 2\n\n\ndef feature():\n    return 'new'\n", encoding="utf-8")
subprocess.run(["git", "add", "."], cwd=REPO, check=False)
subprocess.run(["git", "-c", "user.name=ProgressTruth", "-c", "user.email=pt@example.test",
                "commit", "-qm", "add feature"], cwd=REPO, check=False)
time.sleep(0.6)

after_file = project_now()
git_after = git_now()

# trigger AI analysis; it may read git but must not mutate progress
st, analysis = req("POST", "/api/ai/analyze", timeout=300)
after_ai = project_now()
st_reports, reports = req("GET", "/api/ai/reports")

out = {
    "repo": str(REPO),
    "project_id": pid,
    "before_progress": before.get("progress"),
    "after_file_progress": after_file.get("progress"),
    "after_ai_progress": after_ai.get("progress"),
    "progress_unchanged_after_file": before.get("progress") == after_file.get("progress"),
    "progress_unchanged_after_ai": before.get("progress") == after_ai.get("progress"),
    "git_before": {k: git_before.get(k) for k in ("branch", "commits", "dirty", "ok", "error")},
    "git_after": {k: git_after.get(k) for k in ("branch", "commits", "dirty", "ok", "error")},
    "ai_status": st,
    "ai_report_count": len(reports.get("reports", [])) if isinstance(reports, dict) else None,
    "ai_keys": list(analysis.keys()) if isinstance(analysis, dict) else type(analysis).__name__,
    "ai_returns_project_patch": any(k in (analysis or {}) for k in ("progress", "project", "patch")),
}
(WORK / "progress-truth.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(out, ensure_ascii=False, indent=2))

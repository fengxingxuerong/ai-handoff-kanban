# -*- coding: utf-8 -*-
"""仓库变化雷达：只读 git，发现变化后给建议，不静默改进度。

设计边界：
- git 只能证明“代码变了”，不能证明“完成了多少”；
- progress 是人工承诺值，必须由用户/代理显式确认后才写入；
- 基线持久化在 data_dir/repo_watch.json（项目删除时用 forget() 清对应条目），
  确认事件追加到 repo_audit.jsonl —— 追加型存储，行数有上限
  （超 MAX_AUDIT_LINES 裁到 KEEP_AUDIT_ON_TRIM，硬性约定 11）。
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from .filelock import blocking_lock
from .gitinfo import git_snapshot
from .paths import data_dir

_LOCK = threading.RLock()
_LOCK_DEPTH = threading.local()   # _state_guard 的同线程重入计数（体例同 main._cross_process_lock）

# 确认审计（repo_audit.jsonl）是追加型存储：用户每点一次「确认并同步/标记已读」落一行，
# 不设上限就会一直涨，而 `recent_audit` 在每次巡检时都**整读**它（硬性约定 11）。
# 一行约几百字节，2000 行 ≈ 1MB 以内；触及上限前需要用户确认 2000 次。
# 语义说明：裁剪丢的是最老的确认记录 —— 这是"最近发生了什么"的窗口，不是不可删的账本。
MAX_AUDIT_LINES = 2000
KEEP_AUDIT_ON_TRIM = 1000


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _state_file() -> Path:
    return data_dir() / "repo_watch.json"


def _audit_file() -> Path:
    return data_dir() / "repo_audit.jsonl"


def _load_state() -> dict:
    f = _state_file()
    if not f.exists():
        return {}
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_state(state: dict) -> None:
    f = _state_file()
    tmp = f.with_suffix(".json.tmp")
    with _LOCK:
        with open(tmp, "w", encoding="utf-8") as fp:
            json.dump(state, fp, ensure_ascii=False, indent=2)
        os.replace(tmp, f)


@contextmanager
def _state_guard():
    """基线 `repo_watch.json` 的**读-改-写**临界区：线程锁 + 跨进程文件锁。

    为什么基线也要跨进程锁（2026-10-25）：这份文件由服务进程写入（总览巡检回写、
    **点开单个项目要现值时也会回写**、ack、删项目清理），而同一个数据目录**可以同时被
    第二个服务进程打开** —— 残留实例 + 新实例换端口起、或手工 `uvicorn app.main:app`
    调试时（"残留进程握着文件"在本项目是实测过的坑）。那时"A 读 → B 读 → A 写 → B 写"
    会让 A 的改动静默消失。**同一模块里 `repo_audit.jsonl` 的追加+裁减早就用了
    `blocking_lock`（跨进程），基线这份却只有线程锁** —— 同一条纪律只做了一半的形状。

    锁序固定：先线程锁、后文件锁。代价是可能等到 10 秒（另一进程正在写），
    这与 `main._cross_process_lock` 对 projects.json 的取舍一致：宁可慢，不可丢。
    锁加在侧车文件（`repo_watch.lock`）上而不是数据文件本身 —— 写入是"临时文件 +
    `os.replace`"，Windows 下替换不掉一个还被别的进程开着的文件（同 `filelock` 的说明）。

    同线程可重入：`blocking_lock` 按**句柄**生效、不可重入（见 `app/filelock.py`），
    所以这里照 `main._cross_process_lock` 的体例记深度 —— 今天没有嵌套的改写点，
    但这是搬过来的既有体例，不自己发明一套。
    """
    depth = getattr(_LOCK_DEPTH, "n", 0)
    with _LOCK:
        if depth:                      # 已在同一线程的临界区里：只加深计数，不再抢文件锁
            _LOCK_DEPTH.n = depth + 1
            try:
                yield
            finally:
                _LOCK_DEPTH.n = depth
            return
        _LOCK_DEPTH.n = 1
        try:
            with blocking_lock(_state_file().with_suffix(".lock"), timeout=10.0,
                               what="仓库雷达基线"):
                yield
        finally:
            _LOCK_DEPTH.n = 0


def _trim_audit(f: Path) -> None:
    """滚动裁剪 repo_audit.jsonl，只保留最近 KEEP_AUDIT_ON_TRIM 条。

    只在**超过**上限时才改写文件：常态是纯追加，白读一遍 + replace 是写放大。
    """
    try:
        lines = f.read_text(encoding="utf-8").splitlines()
    except Exception:
        return
    if len(lines) <= MAX_AUDIT_LINES:
        return
    tmp = f.with_suffix(".jsonl.tmp")
    tmp.write_text("\n".join(lines[-KEEP_AUDIT_ON_TRIM:]) + "\n", encoding="utf-8")
    os.replace(tmp, f)


def _signature(snap: dict) -> str:
    dirty = "|".join(sorted(str(x) for x in (snap.get("dirty_files") or [])))
    raw = f"{snap.get('branch', '')}|{(snap.get('head') or {}).get('hash', '')}|{snap.get('dirty_count', 0)}|{dirty}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def task_completion(project: dict) -> int | None:
    tasks = [t for t in (project.get("tasks") or []) if isinstance(t, dict)]
    if not tasks:
        return None
    done = sum(1 for t in tasks if t.get("status") == "已完成")
    return round(done * 100 / len(tasks))


STALE_DONE_LIMIT = 10


def _as_dt(s: str):
    """按分钟精度解析时间戳（now_str 与 git log 的日期格式都认）。"""
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def stale_done_tasks(tasks: list[dict], head: dict, limit: int = STALE_DONE_LIMIT) -> dict:
    """已完成的任务，完成之后仓库又有新提交 → 建议复核（第六轮吸取：riqor 的"证据撤销"最小切片）。

    为什么值得做：任务标完成时是有人**当场验过的**（acceptance 清单就是干这个的），
    之后仓库每多一次提交，这个结论就旧一分，而界面上完全看不出来 ——
    "什么时候能信任一次完成"正是 riqor 整条产品线在卖的判定。

    三条纪律（宁可不报，不猜）：
    - 只认提交时间，不认未提交改动 —— 工作区里的脏文件没有时间戳，无法证明"晚于验收"；
    - 没有 `done_at` 的老任务直接跳过（本字段 2026-10-19 才落，历史任务无从判定）；
    - **只提示，绝不自动改任何状态** —— 复核结论只能由人/代理显式写回。
    返回 `{count, items}`：count 是全部条数，items 截断到 limit（截断必须留痕，硬性约定 24）。
    """
    head_date = str((head or {}).get("date") or "")
    hd = _as_dt(head_date)
    if hd is None:
        return {"count": 0, "items": []}
    stale = []
    for t in tasks or []:
        if not isinstance(t, dict) or t.get("status") != "已完成":
            continue
        dd = _as_dt(str(t.get("done_at") or ""))
        if dd is None or dd >= hd:
            continue
        stale.append({"id": t.get("id"), "title": t.get("title", ""),
                      "done_at": t.get("done_at"), "commit_at": head_date})
    stale.sort(key=lambda x: (x["done_at"] or "", str(x["id"] or "")))
    return {"count": len(stale), "items": stale[:limit]}


def scan_project(project: dict, state: dict | None = None, use_cache: bool = False) -> dict:
    """扫描一个项目；返回变化事件。不写进度。"""
    pid = str(project.get("id") or "")
    name = str(project.get("name") or "")
    snap = git_snapshot(str(project.get("repo_path") or ""), limit=1, use_cache=use_cache)
    if not snap.get("ok"):
        return {"project_id": pid, "project_name": name, "ok": False,
                "changed": False, "error": snap.get("error") or "无法读取仓库"}

    sig = _signature(snap)
    prev = (state or {}).get(pid) or {}
    first = not prev.get("last_seen_signature")
    # 第一次见到仓库时，若已有未提交文件，也提醒一次；提交历史只建立基线。
    changed = bool(prev.get("last_seen_signature") and prev["last_seen_signature"] != sig) or (first and snap.get("dirty_count", 0) > 0)
    detected_at = (prev.get("detected_at") if prev.get("last_seen_signature") and changed else None) or (_now() if changed else None)
    completion = task_completion(project)
    current = int(project.get("progress") or 0)
    suggested = completion if (completion is not None and completion > current) else None
    reason = ""
    if changed:
        if suggested is not None:
            reason = f"代码有变化；任务完成度 {completion}%，当前进度 {current}%"
        else:
            reason = "代码有变化；请确认下一步或进度"
    return {
        "project_id": pid, "project_name": name, "ok": True,
        "changed": changed, "signature": sig,
        "branch": snap.get("branch", ""), "head": snap.get("head") or {},
        "dirty_count": snap.get("dirty_count", 0),
        "dirty_files": (snap.get("dirty_files") or [])[:10],
        "task_completion": completion, "current_progress": current,
        "suggested_progress": suggested,
        "reason": reason,
        "detected_at": detected_at,
        "last_seen_at": prev.get("last_seen_at"),
        # 「验收后代码又变了」的复核提示：与 changed 正交（提交后又被已读也照报，
        # 因为它答的是另一个问题：那几条已完成任务的验收结论还新不新）
        "stale_done": stale_done_tasks([t for t in (project.get("tasks") or [])
                                        if isinstance(t, dict)],
                                       snap.get("head") or {}),
    }


def scan_projects(projects: list[dict], use_cache: bool = False) -> list[dict]:
    """扫描项目并更新基线状态；返回事件列表。"""
    with _state_guard():
        state = _load_state()
        out = []
        now = _now()
        for p in projects:
            if not isinstance(p, dict) or not p.get("repo_path"):
                continue
            entry = scan_project(p, state, use_cache=use_cache)
            pid = entry["project_id"]
            st = state.setdefault(pid, {})
            if not st.get("last_seen_signature"):
                st["last_seen_signature"] = entry.get("signature")
                st["last_seen_at"] = now
            st["current_signature"] = entry.get("signature")
            st["current_at"] = now
            if entry.get("changed"):
                st.setdefault("detected_at", now)
            else:
                st.pop("detected_at", None)
            out.append(entry)
        _save_state(state)
    return out


def ack(pid: str, evidence: dict, before: int | None, after: int | None, note: str = "", actor: str = "human") -> dict:
    """确认当前仓库状态为已读；若 after 提供，写一条进度审计。"""
    with _state_guard():
        state = _load_state()
        now = _now()
        st = state.setdefault(str(pid), {})
        st["last_seen_signature"] = evidence.get("signature") or st.get("current_signature")
        st["last_seen_at"] = now
        st["current_signature"] = evidence.get("signature") or st.get("current_signature")
        st["current_at"] = now
        st.pop("detected_at", None)
        _save_state(state)
        audit = {
            "ts": now, "project_id": str(pid), "actor": actor,
            "before_progress": before, "after_progress": after,
            "signature": evidence.get("signature"),
            "head": (evidence.get("head") or {}).get("hash"),
            "dirty_count": evidence.get("dirty_count"),
            "dirty_files": evidence.get("dirty_files") or [],
            "task_completion": evidence.get("task_completion"),
            "note": note,
        }
        # 与 usage.jsonl 同一套：线程锁挡同进程，侧车文件锁挡第二条进程写同一份账。
        # 追加与裁剪必须在同一把锁里 —— 不然裁剪的「整读→重写」会吞掉并发追加的行。
        f = _audit_file()
        with blocking_lock(f.with_suffix(".lock"), timeout=10.0, what="仓库审计"):
            with open(f, "a", encoding="utf-8") as fp:
                fp.write(json.dumps(audit, ensure_ascii=False) + "\n")
            _trim_audit(f)
        return audit


def forget(pids: str | list[str]) -> int:
    """清掉这些项目的基线条目（删除项目时调用），返回清掉的条数。

    与记忆层同一条纪律：孤儿条目既不显示，又会永久留在 repo_watch.json 里。
    **审计历史保留** —— repo_audit.jsonl 记的是"当时确认过什么"，属于历史事实，
    不随项目消失（它自带行数上限，不会无界增长）。
    """
    ids = {pids} if isinstance(pids, str) else {str(p) for p in pids}
    with _state_guard():
        state = _load_state()
        removed = sum(1 for p in ids if state.pop(p, None) is not None)
        if removed:
            _save_state(state)
        return removed


def replace_state(state: dict) -> int:
    """整份替换基线文件（恢复备份时调用），返回写入的条目数。

    备份是"项目数据 + 雷达基线"同一时刻的对子，恢复要一起回滚才对得上；
    非字典条目直接丢弃（读路径按 `prev.get(...)` 取值，坏形状留着没有意义）。
    调用方保证**只在来源里真有这份文件时**才调 —— 老备份没有这份文件时保持现状，
    与记忆层"来源里没有 memories.json = 不动现有记忆"同一语义。
    """
    clean = {str(k): v for k, v in state.items() if isinstance(v, dict)}
    # 整份替换也要进临界区：否则「恢复备份」与并发的扫描回写会互相盖掉（谁后写谁赢，
    # 而恢复方以为基线已经回到备份那一刻了）
    with _state_guard():
        _save_state(clean)
    return len(clean)


def recent_audit(limit: int = 20) -> list[dict]:
    f = _audit_file()
    if not f.exists():
        return []
    rows = []
    try:
        for line in f.read_text(encoding="utf-8").splitlines()[-limit:]:
            if line.strip():
                rows.append(json.loads(line))
    except Exception:
        return []
    return rows

# ---------------- 按目录找项目（「我在这个仓库里，这是哪个项目？」2026-10-26）----------------
# 为什么放这里：这一层本来就是 `repo_path` 的域（本模块按它扫 git、按它算完成度），
# **按同一个字段反查项目**是同一个口径的另一面 —— 放到别处迟早出现"两边归一化不一样"
# （本项目反复出问题的形状：两条路给不同答案）。
# 纯函数：不读盘、不跑 git、不查存在性；目录归一化一律字符串运算。


def norm_repo_path(path: str) -> str:
    """把目录归一成可比较的形式：去引号 → 绝对化 → normpath → normcase。

    四个动作都是**字符串/环境运算，不碰文件系统**（不 resolve 符号链接、不测存在性）——
    路径不存在时也必须能匹配上项目：用户可能还没 clone，而"这个目录属于哪块板"
    不是"这个目录在不在"能回答的问题。

    `abspath` 会把相对路径按**当前进程的 cwd** 展开。这是有意的：MCP 服务通常是客户端
    在项目目录里拉起来的，所以 cwd 往往正是智能体所在的那个仓库（见 `t_project_for_path`）。

    反斜杠先统一成 `/` 再归一：登记的 repo_path 可能来自 Windows 客户端
    （`D:\\work\\repo` 或混写 `repo\\.\\..\\repo`），而 Linux 的 normpath 不认
    `\\` 是分隔符，不统一的话同一目录在 Linux 上永远匹配不上自己。
    Windows 上 normpath 会把 `/` 折回 `\\`，两边结果一致；代价是 Linux
    文件名里真带反斜杠的目录会被拆开看 —— 仓库路径里这比 Windows 写法
    罕见得多，且登记与查询走同一份归一，不会一边拆一边不拆。
    """
    raw = str(path or "").strip().strip('"').strip("'")
    if not raw:
        return ""
    raw = raw.replace("\\", "/")
    return os.path.normcase(os.path.normpath(os.path.abspath(raw)))


def _with_sep(root: str) -> str:
    r"""给根加一个分隔符（已有就不双写）。盘根（如 `D:\`）的 normpath 自带分隔符 ——
    直接拼 `root + os.sep` 会拼出 `D:\\`，于是盘根下的项目永远匹配不上。"""
    return root if root.endswith(os.sep) else root + os.sep


def _brief(project: dict) -> dict:
    """回执里只带"接手要用到的那几个字段" —— 与 list_projects 的口径一致，别塞整份。"""
    return {"id": project.get("id", ""), "name": project.get("name", ""),
            "status": project.get("status", ""),
            "progress": int(project.get("progress") or 0),
            "priority": project.get("priority", ""),
            "next_action": project.get("next_action", ""),
            "repo_path": project.get("repo_path", "")}


def match_project(projects: list[dict], path: str) -> dict:
    """`path` 是哪个项目？返回 dict（ok/path/match/project/candidates/reason）。

    匹配规则（**取最长的那条**，不是第一条）：
      ① 与项目的 `repo_path` 完全相同 → `exact`
      ② 落在项目的 `repo_path` **里面**（含任意层子目录）→ `inside`
      ③ 都不匹配 → `none`，并在 reason 里说清是哪种"没匹配上"

    为什么要"最长"：仓库套仓库是常态（主仓库里还挂着子模块/另一个项目），
    最短的那条会把用户所在的那个项目吃掉。**同样长（即同一个目录登记给了两个项目）
    则判 `ambiguous` 并列候选**，不猜 —— 与 `kanban_find_project` 重名时的口径一致。
    """
    projects = projects or []
    blank = [p for p in projects if not str(p.get("repo_path") or "").strip()]
    want = norm_repo_path(path)
    if not want:
        return {"ok": False, "path": "", "match": "none", "candidates": [],
                "reason": "没给目录 —— 传一个仓库/子目录的路径",
                "projects_without_repo_path": len(blank)}
    hits: list[tuple[int, dict]] = []
    for p in projects:
        root = norm_repo_path(p.get("repo_path") or "")
        if not root:
            continue                      # 没填 repo_path 的项目不参与匹配（但计入上面的计数）
        if want == root or want.startswith(_with_sep(root)):
            hits.append((len(root), p))
    if not hits:
        reason = f"看板上没有项目登记这个目录：{want}"
        if blank:
            reason += f"（另有 {len(blank)} 个项目压根没填 repo_path —— 若它就在其中，补上即可认出来）"
        return {"ok": False, "path": want, "match": "none", "candidates": [],
                "reason": reason, "projects_without_repo_path": len(blank)}
    longest = max(n for n, _ in hits)
    winners = [p for n, p in hits if n == longest]
    if len(winners) > 1:
        return {"ok": False, "path": want, "match": "ambiguous",
                "candidates": [_brief(p) for p in winners],
                "reason": f"有 {len(winners)} 个项目登记了这个目录，不替你猜 —— 用 id 明确指定",
                "projects_without_repo_path": len(blank)}
    hit = winners[0]
    root = norm_repo_path(hit.get("repo_path") or "")
    return {"ok": True, "path": want, "match": "exact" if want == root else "inside",
            "project": _brief(hit), "candidates": [], "reason": "",
            "projects_without_repo_path": len(blank)}

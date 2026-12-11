# -*- coding: utf-8 -*-
"""本地访问防护与落盘路径白名单（纯函数，2026-10-14 从 `app/main.py` 拆出）。

威胁模型：单机单用户，不做用户鉴权（任何本机进程与用户同权限）。
这里只挡两类真实可被触发的攻击：恶意网页跨站打洞、DNS rebinding。

为什么值得单独成模块：这些判定原先埋在 main.py 里，只能靠 TestClient 端到端间接验证 ——
"哪些 Host 放行""Token 覆盖哪些方法""哪些路径禁写"是个**矩阵**，穷举起来才看得清边界。
搬出来的都是纯函数（读 env、不碰文件、不读全局状态），可以直接按矩阵测。

`app/main.py` 用 `from .security import ... as ...` 保住既有名字
（`_host_of` / `_forbidden_roots` / `_is_forbidden_target` / `EXPORT_SUFFIXES` 仍可从 main 取），
所以测试与 monkeypatch 路径不变。**改动被探针盯着的这几段时，记得同步
`scripts/mutation_probe.py` 里 `guard_host_ipv6` / `guard_token_methods` /
`guard_origin_reversed` / `forbidden_roots_drops_appdata` 的 `file` 与 `old` 串。**
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import urlparse

# 导出落盘允许的扩展名。前端 `saveAgentsMD` 里那条正则必须与这份一字不差
# （以前前端少一条 `.markdown`，后端明明允许却被前端挡在门外），
# 对账由 tests/test_frontend.py 钉住。
EXPORT_SUFFIXES = (".md", ".txt", ".markdown", ".agentsmd")

# 允许的 Host / Origin 主机名
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}


def host_of(raw: str) -> str:
    """Host 头里只取主机名，端口丢掉。

    原来写的是 `raw.split(":")[0]` —— 碰到 IPv6 的 `[::1]:18320` 只切出一个 `[`，
    再 strip("[]") 就成了空串，于是 `if host` 短路，任何带方括号的 Host 都放行。
    """
    raw = (raw or "").strip()
    try:
        host = urlparse("//" + raw).hostname
    except ValueError:
        # 方括号里塞的不是 IPv6（`[evil.example.com]`）—— hostname 会当场抛，
        # 但这恰恰是最该挡的形式，不能因为解析失败就当成"没有 Host"放过。
        host = raw[1:].split("]")[0] if raw.startswith("[") else raw.split(":")[0]
    return (host or "").strip().lower()


def origin_allowed(origin: str | None) -> bool:
    """Origin 头是否来自本机。

    没有 Origin 时这里返回 `(空串 in 白名单) = False`，**但调用方只在有 Origin 时才看它**
    —— 非浏览器客户端（curl / MCP / 桌面壳）本来就不发这个头，不该被当成跨站。
    """
    return (urlparse(origin or "").hostname or "").lower() in ALLOWED_HOSTS


def request_verdict(*, host: str = "", origin: str | None = None, method: str = "GET",
                    token_header: str | None = None,
                    token_expected: str | None = None) -> tuple[int, str]:
    """把中间件的判定收成一个纯函数：返回 `(状态码, 原因)`，**状态码 0 = 放行**。

    顺序即优先级（Host → Origin → Token）：Host 都不对的请求不必再做跨站判定。
    Token **只挡写方法**（GET 等只读请求不受影响，这是对外的契约）。
    """
    h = host_of(host)
    if h and h not in ALLOWED_HOSTS:
        return 403, "拒绝非本机 Host 访问"
    if origin and not origin_allowed(origin):
        return 403, "拒绝跨站请求"
    if token_expected and method in ("POST", "PUT", "DELETE", "PATCH"):
        if token_header != token_expected:
            return 401, "缺少或错误的 X-Kanban-Token"
    return 0, ""


# 允许"用户填路径保存"，但不允许落到系统目录 —— 防止被诱导覆盖系统/程序文件
def forbidden_roots() -> list[Path]:
    roots = []
    for key in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        v = os.environ.get(key)
        if v:
            roots.append(Path(v))
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    if home:
        roots.append(Path(home) / "AppData")
    roots += [Path("/etc"), Path("/usr"), Path("/bin"), Path("/sbin"), Path("/System")]
    return roots


# Windows 系统目录的**字符串形态**（盘符/UNC + 系统目录名），与运行 OS 无关。
# 为什么不能只靠 forbidden_roots()：那份名单读 SystemRoot/ProgramFiles 等 env，
# 在 Linux 上这些 env 不存在，于是 `C:\Windows\System32` 被 Path 当成一个带
# 反斜杠的相对目录名、resolve 到 cwd 下面，黑名单一条都命中不了 —— 实测真在
# 仓库根建出了字面名为 `C:\Windows\System32` 的目录并写入成功。防护口径必须
# 按路径**长什么样**判，不能按"当前机器是不是 Windows"判：同一串输入在任何
# OS 上都该得到同一个拒绝。普通盘符路径（D:\work\demo）不在此列，照旧放行。
_WINDOWS_SYSTEM_RE = re.compile(
    r"^(?:[a-z]:|//[^/]+/[^/]+)/"
    r"(?:windows|program files(?: \(x86\))?|programdata)(?:/|$)"
    r"|^[a-z]:/users/[^/]+/appdata(?:/|$)"
)


def _norm_win(raw: str) -> str:
    """Windows 式路径的比较形态：分隔符统一成 /、大小写折叠、去尾斜杠。"""
    return raw.strip().replace("\\", "/").casefold().rstrip("/")


def _is_windows_system_path(target: Path) -> bool:
    norm = _norm_win(str(target))
    if not _WINDOWS_SYSTEM_RE.match(norm):
        return False
    # TEMP/TMP 放行优先（与下面 resolve 口径同一条规则）：临时目录在
    # AppData 下是唯一允许位置，Windows 形态的 TEMP 也要认。
    for env in ("TEMP", "TMP"):
        tmp = os.environ.get(env)
        if tmp:
            t = _norm_win(tmp)
            if t and (norm == t or norm.startswith(t + "/")):
                return False
    return True


def is_forbidden_target(target: Path) -> bool:
    """这个路径能不能写（黑名单口径）。

    **两条边界都必须 fail-closed**（2026-10-14 收紧）：
    - `target` 自己解析不出来 → 拒绝（算不出真实路径，就更没理由放行）；
    - 某条黑名单 root 解析不出来 → 也拒绝 —— 无法证明目标不在它下面。

    注意与**放行名单**（TEMP/TMP）的不对称，这是有意的：
    - 放行名单里某条算不出来 → 跳过它 = 少给一个许可（更严），安全方向；
    - 黑名单里某条算不出来 → 跳过它 = 少拦一条黑名单（更松），**不安全**方向，
      所以这里从 `continue` 改成 `return True`。以前那是个 fail-open 窗口：
      黑名单边界一旦算不出来，那条 root 就等于不存在。
    """
    try:
        resolved = target.resolve()
    except Exception:
        return True
    # 临时目录放行（AppData 下唯一允许的位置）
    for env in ("TEMP", "TMP"):
        tmp = os.environ.get(env)
        if tmp:
            try:
                t = Path(tmp).resolve()
            except Exception:
                continue
            if resolved == t or t in resolved.parents:
                return False
    # 豁免必须排在形态拦截之前，且两边都 resolve：TEMP 可能是 8.3 短名
    # （RUNNER~1），target 可能是长名（runneradmin），只按原始字符串比
    # 形态会把 Temp 误判成 AppData 系统路径（CI 上 400 的根因）。
    # 形态判定仍看原始 target：按字符串形态拦 Windows 系统目录（理由见 _WINDOWS_SYSTEM_RE）：
    # resolve() 在 Linux 上会把 C:\Windows\... 折成 cwd 下的相对目录，
    # 等 resolve 完再判就什么都看不出来了。
    if _is_windows_system_path(target):
        return True
    for root in forbidden_roots():
        try:
            r = root.resolve()
        except Exception:
            return True
        if resolved == r or r in resolved.parents:
            return True
    return False

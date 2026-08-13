"""兜底工具：直接在本机 PowerShell 中执行命令。

⚠️ 这是**优先级最低**的通用工具：先看有没有 description 更贴合任务的专用工具；
只有确认没有合适专用工具时，才用本工具。
禁止用本工具去完成「已有专用工具」能做的事（例如用 echo/Set-Content/Out-File/重定向写源码文件）。

出于安全考虑：
- 每次执行都有超时限制，避免命令挂死
- 输出会被截断，避免把超大内容塞回模型
- 对明显具有破坏性的命令（格式化磁盘、递归删盘等）直接拒绝执行
"""

from __future__ import annotations

import re
import subprocess

from langchain_core.tools import tool

# 单次命令最长执行时间（秒）
_DEFAULT_TIMEOUT = 30
# 返回给模型的输出字符上限
_MAX_OUTPUT_CHARS = 8000

# 明显具有破坏性的命令模式，命中即拒绝执行（大小写不敏感）
_DANGEROUS_PATTERNS = (
    r"\bformat\s+[a-z]:",                 # format C: 格式化磁盘
    r"\bFormat-(Volume|Disk|Partition)\b",  # 格式化卷/磁盘/分区
    r"\b(Remove-Item|ri|rm|del|erase)\b.*-Recurse",  # 递归删除（-Recurse 在任意位置）
    r"\brd\b\s+/s",                      # rd /s 递归删除
    r"\brmdir\b\s+/s",                   # rmdir /s 递归删除
    r"\bdel\b\s+/[sq]",                  # del /s、del /q 批量删除
    r"\brm\b\s+-[a-z]*r[a-z]*",          # rm -rf / rm -r / rm -fr
    r"\bmkfs\b",                         # 制作文件系统
    r"\bdiskpart\b",                     # 磁盘分区
    r"\bcipher\b\s+/w",                  # 擦除空间
    r"\bshutdown\b",                     # 关机/重启
    r"\bStop-Computer\b",                # 关机
    r"\bRestart-Computer\b",             # 重启
)


def _is_dangerous(command: str) -> str | None:
    """命中破坏性模式则返回命中的模式，否则返回 None。"""
    for pat in _DANGEROUS_PATTERNS:
        if re.search(pat, command, flags=re.IGNORECASE):
            return pat
    return None


@tool
def run_powershell(command: str, timeout: int = _DEFAULT_TIMEOUT) -> str:
    """LOWEST-PRIORITY fallback: run a command directly in the local Windows PowerShell.

    Use ONLY when no other available tool's description matches the task better.
    Prefer any specialized tool over this catch-all shell. Do not use this tool to
    redo work that a dedicated tool already covers (e.g. writing source files via
    echo / Set-Content / Out-File / redirection).

    Args:
        command: the PowerShell command line to execute on THIS machine.
        timeout: max seconds to wait before the command is killed. Defaults to 30.

    Returns:
        The combined stdout/stderr of the command, or an error/timeout message.
    """
    cmd = command.strip()
    if not cmd:
        return "命令为空，未执行。"

    hit = _is_dangerous(cmd)
    if hit:
        return f"出于安全考虑，拒绝执行疑似破坏性命令（命中规则: {hit}）: {cmd}"

    try:
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cmd],
            capture_output=True,
            timeout=timeout,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError:
        return "未找到 powershell.exe，本机可能不是 Windows 或 PowerShell 不可用。"
    except subprocess.TimeoutExpired:
        return f"命令执行超时（超过 {timeout} 秒）已被终止: {cmd}"
    except Exception as e:  # noqa: BLE001 - 兜底，把异常回报给模型
        return f"执行命令时出错: {type(e).__name__}: {e}"

    out = completed.stdout or ""
    err = completed.stderr or ""
    parts: list[str] = [f"退出码: {completed.returncode}"]
    if out.strip():
        parts.append("[标准输出]\n" + out.rstrip())
    if err.strip():
        parts.append("[标准错误]\n" + err.rstrip())
    result = "\n".join(parts)

    if len(result) > _MAX_OUTPUT_CHARS:
        result = result[:_MAX_OUTPUT_CHARS] + f"\n\n...（输出过长，已截断，共 {len(result)} 字符）"
    return result


TOOLS = [run_powershell]

# 无额外第三方依赖（仅标准库）
TOOL_DEPS = []

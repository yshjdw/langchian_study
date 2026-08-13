"""专门把代码写入本地 .py / .cpp（及相关头文件）的工具。

给 agent 用：
- write_python_file：写入 / 覆盖本地 Python 源文件（.py）
- write_cpp_file：写入 / 覆盖本地 C/C++ 源文件或头文件（.cpp/.cc/.cxx/.c/.h/.hpp）

⚠️ 写这些文件必须用本模块工具，禁止用 run_powershell / echo / Set-Content / Out-File 等方式落盘。
"""

from __future__ import annotations

import os
from pathlib import Path

from langchain_core.tools import tool

_SPECIAL_DIRS = {
    "desktop": Path.home() / "Desktop",
    "桌面": Path.home() / "Desktop",
    "home": Path.home(),
    "家目录": Path.home(),
    "~": Path.home(),
    "downloads": Path.home() / "Downloads",
    "下载": Path.home() / "Downloads",
    "documents": Path.home() / "Documents",
    "文档": Path.home() / "Documents",
}

_PY_SUFFIXES = {".py"}
_CPP_SUFFIXES = {".cpp", ".cc", ".cxx", ".c", ".h", ".hpp", ".hh"}
# 单次写入上限，避免模型把超大内容一次写爆磁盘/上下文
_MAX_CONTENT_CHARS = 200_000


def _resolve_path(path: str) -> Path:
    """解析路径：支持桌面等别名、~、环境变量；单层文件名则落到 cwd。"""
    raw = (path or "").strip().strip('"').strip("'")
    if not raw:
        raise ValueError("路径为空")

    # 形如 "desktop/foo.py"：先解析特殊目录前缀
    parts = Path(raw.replace("\\", "/")).parts
    if parts and parts[0].lower() in _SPECIAL_DIRS:
        base = _SPECIAL_DIRS[parts[0].lower()]
        return (base.joinpath(*parts[1:]) if len(parts) > 1 else base).resolve()

    key = raw.strip("/\\").lower()
    if key in _SPECIAL_DIRS:
        return _SPECIAL_DIRS[key].resolve()

    p = Path(os.path.expandvars(raw)).expanduser()
    if not p.is_absolute() and len(p.parts) == 1:
        p = Path.cwd() / p
    return p.resolve()


def _write_source(
    path: str,
    content: str,
    *,
    allowed_suffixes: set[str],
    default_suffix: str,
    kind: str,
    overwrite: bool = True,
) -> str:
    if content is None:
        return "内容为空，未写入。"
    if len(content) > _MAX_CONTENT_CHARS:
        return (
            f"内容过长（{len(content)} 字符，上限 {_MAX_CONTENT_CHARS}），已拒绝写入。"
            "请拆成更小的文件或缩短内容后再试。"
        )

    try:
        target = _resolve_path(path)
    except Exception as e:  # noqa: BLE001
        return f"路径无效: {path!r} ({type(e).__name__}: {e})"

    suffix = target.suffix.lower()
    if not suffix:
        target = target.with_suffix(default_suffix)
        suffix = default_suffix
    if suffix not in allowed_suffixes:
        allowed = ", ".join(sorted(allowed_suffixes))
        return (
            f"拒绝写入：{kind} 工具只允许扩展名 {allowed}，"
            f"当前为 {suffix or '(无)'}。路径: {target}"
        )

    existed = target.is_file()
    if existed and not overwrite:
        return f"文件已存在且 overwrite=False，未覆盖: {target}"

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        # newline='\n'：跨平台源码统一 LF，避免 Windows 默认 CRLF 搞乱部分工具链
        target.write_text(content, encoding="utf-8", newline="\n")
    except OSError as e:
        return f"写入失败: {target} ({type(e).__name__}: {e})"

    action = "已覆盖" if existed else "已新建"
    lines = content.count("\n") + (0 if content.endswith("\n") or not content else 1)
    return (
        f"【已真实写入本地文件】{action} {kind} 文件: {target}\n"
        f"大小: {len(content.encode('utf-8'))} 字节, 约 {lines} 行, 编码: utf-8"
    )


@tool
def write_python_file(
    path: str,
    content: str,
    overwrite: bool = True,
) -> str:
    """Write (create or overwrite) a local Python source file (.py) on THIS machine.

    CRITICAL: To create or save a .py file you MUST call this tool. Do NOT use
    run_powershell / echo / Set-Content / Out-File / redirection to write Python files.

    Args:
        path: destination path. Absolute, relative to cwd, or prefixed with aliases
            like "desktop"/"桌面"/"downloads"/"documents"/"home"/"~"
            (e.g. "desktop/hello.py" or "E:/proj/main.py"). If no .py suffix, .py is appended.
        content: full Python source code to write (UTF-8).
        overwrite: if False and the file already exists, refuse to overwrite.
    """
    return _write_source(
        path,
        content,
        allowed_suffixes=_PY_SUFFIXES,
        default_suffix=".py",
        kind="Python",
        overwrite=overwrite,
    )


@tool
def write_cpp_file(
    path: str,
    content: str,
    overwrite: bool = True,
) -> str:
    """Write (create or overwrite) a local C/C++ source or header file on THIS machine.

    Allowed extensions: .cpp .cc .cxx .c .h .hpp .hh
    CRITICAL: To create or save these files you MUST call this tool. Do NOT use
    run_powershell / echo / Set-Content / Out-File / redirection to write C/C++ files.

    Args:
        path: destination path. Absolute, relative to cwd, or prefixed with aliases
            like "desktop"/"桌面"/"downloads"/"documents"/"home"/"~"
            (e.g. "desktop/main.cpp"). If no suffix, .cpp is appended.
        content: full C/C++ source or header text to write (UTF-8, LF newlines).
        overwrite: if False and the file already exists, refuse to overwrite.
    """
    return _write_source(
        path,
        content,
        allowed_suffixes=_CPP_SUFFIXES,
        default_suffix=".cpp",
        kind="C/C++",
        overwrite=overwrite,
    )


TOOLS = [write_python_file, write_cpp_file]

# 无额外第三方依赖（仅标准库）
TOOL_DEPS = []

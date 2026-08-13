"""实验性工具：在本地电脑上查找文件、搜索文件内容并读取文件。

设计给 AI agent 调用：
- find_files：按文件名关键词/通配符找到文件路径
- search_in_files：在文件内容里按关键词搜索，返回命中的文件与所在行
- read_file：读取指定文件的文本内容

出于安全与性能考虑：
- 自动跳过体积过大的文件和常见的无关目录（.venv、node_modules、.git 等）
- 只处理可解码为文本的文件，二进制文件会被忽略
- 每个工具都有结果数量 / 字符数上限，避免把超大内容塞回模型
"""

from __future__ import annotations

import os
from pathlib import Path

from langchain_core.tools import tool

# 特殊位置别名 -> 实际目录，跨平台解析（桌面/家目录/下载/文档等）
# 模型只要传 "desktop" / "桌面" 这类词，工具就能自动定位到本机真实路径。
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


def _resolve_dir(search_dir: str) -> Path:
    """把用户/模型给的目录字符串解析成真实路径。

    支持：特殊别名（desktop/桌面/home...）、~ 展开、环境变量展开。
    """
    key = search_dir.strip().strip("/\\").lower()
    if key in _SPECIAL_DIRS:
        return _SPECIAL_DIRS[key]
    return Path(os.path.expandvars(search_dir)).expanduser()

# 遍历时跳过的目录名（无关或体积巨大）
_EXCLUDE_DIRS = {
    ".venv", ".venv_old_bak", "venv", "__pycache__", ".git",
    "node_modules", ".idea", ".vscode", "dist", "build", "site-packages",
}
# 单个文件读取上限（字节），超过则认为过大而跳过内容读取
_MAX_FILE_BYTES = 2_000_000
# 判定为文本文件时尝试的编码
_TEXT_ENCODINGS = ("utf-8", "gbk", "latin-1")
# 单次遍历最多扫描的文件数，防止在超大目录（如整盘）上无限卡住
_MAX_SCAN_FILES = 20_000


def _iter_files(root: Path):
    """遍历 root 下所有文件，跳过排除目录；扫描量超过上限即停止。"""
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _EXCLUDE_DIRS]
        for name in filenames:
            scanned += 1
            if scanned > _MAX_SCAN_FILES:
                return
            yield Path(dirpath) / name


def _read_text(path: Path, max_bytes: int = _MAX_FILE_BYTES) -> str | None:
    """尝试把文件读成文本；二进制或过大返回 None。"""
    try:
        if path.stat().st_size > max_bytes:
            return None
    except OSError:
        return None
    raw = None
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw:  # 含空字节，基本可判定为二进制
        return None
    for enc in _TEXT_ENCODINGS:
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return None


@tool
def find_files(
    filename_keyword: str,
    search_dir: str = ".",
    max_results: int = 50,
) -> str:
    """Find files on the local computer whose name matches a keyword or wildcard.

    Use this first when you know (part of) the file name but not its location.

    Args:
        filename_keyword: part of the file name, or a wildcard like "*.py" / "report*.txt".
            Matching is case-insensitive.
        search_dir: directory to search under. You can pass a full path, "~", or a
            special name like "desktop"/"桌面"/"home"/"downloads"/"documents" and it
            will be resolved to the real path on THIS machine automatically.
            Defaults to the current working directory ".".
        max_results: maximum number of file paths to return.
    """
    root = _resolve_dir(search_dir)
    if not root.exists():
        return f"目录不存在: {search_dir} (解析为 {root})"

    keyword = filename_keyword.strip().lower()
    use_glob = any(ch in keyword for ch in "*?[")
    results: list[str] = []
    for path in _iter_files(root):
        name = path.name.lower()
        matched = path.match(keyword) if use_glob else (keyword in name)
        if matched:
            results.append(str(path))
            if len(results) >= max_results:
                break

    if not results:
        return f"未找到匹配 '{filename_keyword}' 的文件（搜索目录: {root}）"
    header = f"在 {root} 下找到 {len(results)} 个文件:"
    return header + "\n" + "\n".join(results)


@tool
def search_in_files(
    keyword: str,
    search_dir: str = ".",
    file_ext: str = "",
    max_results: int = 30,
) -> str:
    """Search the CONTENT of local text files for a keyword and return matching lines.

    Use this when you don't know which file contains the information, only what it says.

    Args:
        keyword: the text to search for inside files. Matching is case-insensitive.
        search_dir: directory to search under. You can pass a full path, "~", or a
            special name like "desktop"/"桌面"/"home"/"downloads"/"documents" and it
            will be resolved to the real path on THIS machine automatically.
            Defaults to the current working directory ".".
        file_ext: optional file extension filter such as ".py" or ".txt". Empty means all text files.
        max_results: maximum number of matching lines to return.
    """
    root = _resolve_dir(search_dir)
    if not root.exists():
        return f"目录不存在: {search_dir} (解析为 {root})"

    needle = keyword.lower()
    ext = file_ext.strip().lower()
    hits: list[str] = []
    for path in _iter_files(root):
        if ext and path.suffix.lower() != ext:
            continue
        text = _read_text(path)
        if text is None:
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            if needle in line.lower():
                snippet = line.strip()[:200]
                hits.append(f"{path}:{lineno}: {snippet}")
                if len(hits) >= max_results:
                    return _format_hits(keyword, root, hits, truncated=True)
    if not hits:
        return f"未在 {root} 下的文件内容中找到 '{keyword}'"
    return _format_hits(keyword, root, hits, truncated=False)


def _format_hits(keyword: str, root: Path, hits: list[str], truncated: bool) -> str:
    header = f"在 {root} 下找到 {len(hits)} 处包含 '{keyword}' 的内容"
    if truncated:
        header += "（已达到上限，可能还有更多）"
    return header + ":\n" + "\n".join(hits)


@tool
def read_file(file_path: str, max_chars: int = 5000) -> str:
    """Read the text content of a specific local file.

    Use this after locating a file with find_files or search_in_files, to read what's inside.

    Args:
        file_path: the full path to the file to read.
        max_chars: maximum number of characters to return; content beyond this is truncated.
    """
    path = Path(file_path).expanduser()
    if not path.exists():
        return f"文件不存在: {file_path}"
    if not path.is_file():
        return f"不是文件: {file_path}"
    text = _read_text(path)
    if text is None:
        return f"无法以文本方式读取（可能是二进制或过大）: {file_path}"
    if len(text) > max_chars:
        return text[:max_chars] + f"\n\n...（内容过长，已截断，共 {len(text)} 字符）"
    return text


TOOLS = [find_files, search_in_files, read_file]

# 无额外第三方依赖（仅标准库）
TOOL_DEPS = []

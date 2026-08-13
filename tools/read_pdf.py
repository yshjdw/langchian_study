"""本地 PDF 读取工具（基于 PyMuPDF / fitz）。

给 agent 用：
- pdf_info：查看页数、标题、作者等元信息
- read_pdf：按页抽取正文（可指定起止页）

安全与体积限制：
- 只读本地已存在的 .pdf 文件
- 输出有字符上限，避免超大 PDF 塞爆上下文
- 路径支持桌面/家目录等别名（与 local_file_search 一致）
"""

from __future__ import annotations

import os
from pathlib import Path

from langchain_core.tools import tool

try:
    import fitz  # PyMuPDF
except ImportError:  # pragma: no cover
    fitz = None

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

# 单次返回给模型的最大字符数
_MAX_OUTPUT_CHARS = 12000
# 单文件体积上限（约 50MB），超过则拒绝打开
_MAX_FILE_BYTES = 50 * 1024 * 1024


def _check_fitz() -> str | None:
    if fitz is None:
        return "未安装 PyMuPDF。请执行: uv add pymupdf 或 pip install pymupdf"
    return None


def _resolve_path(path: str) -> Path:
    """解析路径：支持别名、~、环境变量；若只给文件名，依次在桌面/下载/文档/家目录找。"""
    raw = (path or "").strip().strip('"').strip("'")
    if not raw:
        raise ValueError("路径为空")

    # 纯文件名（无目录分隔符）→ 在常见目录里找
    p = Path(raw)
    if len(p.parts) == 1 and not raw.startswith(("~", ".", "/")):
        name = raw
        for base in (
            _SPECIAL_DIRS["desktop"],
            _SPECIAL_DIRS["downloads"],
            _SPECIAL_DIRS["documents"],
            Path.home(),
            Path.cwd(),
        ):
            candidate = base / name
            if candidate.is_file():
                return candidate.resolve()

    # 别名开头：桌面/xxx.pdf
    lower = raw.replace("\\", "/").lower()
    for alias, base in _SPECIAL_DIRS.items():
        prefix = alias.lower() + "/"
        if lower.startswith(prefix):
            rest = raw[len(alias) + 1 :].lstrip("/\\")
            return (base / rest).expanduser().resolve()
        if lower == alias.lower():
            return base.resolve()

    return Path(os.path.expandvars(raw)).expanduser().resolve()


def _open_pdf(path: str):
    """校验并打开 PDF，失败返回 (None, error_message)。"""
    err = _check_fitz()
    if err:
        return None, err
    try:
        p = _resolve_path(path)
    except Exception as e:  # noqa: BLE001
        return None, f"路径解析失败: {e}"
    if not p.exists():
        return None, f"文件不存在: {p}"
    if not p.is_file():
        return None, f"不是文件: {p}"
    if p.suffix.lower() != ".pdf":
        return None, f"不是 PDF 文件（扩展名: {p.suffix or '无'}）: {p}"
    try:
        size = p.stat().st_size
    except OSError as e:
        return None, f"无法读取文件信息: {e}"
    if size > _MAX_FILE_BYTES:
        return None, f"文件过大（{size // (1024 * 1024)}MB），上限 {_MAX_FILE_BYTES // (1024 * 1024)}MB"
    try:
        doc = fitz.open(p)
    except Exception as e:  # noqa: BLE001
        return None, f"打开 PDF 失败: {type(e).__name__}: {e}"
    return doc, str(p)


def _truncate(text: str, limit: int = _MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n\n...[已截断，共 {len(text)} 字符，仅返回前 {limit} 字符]"


@tool
def pdf_info(path: str) -> str:
    """Get metadata and page count of a local PDF file.

    Use this before read_pdf when you need to know how many pages a PDF has,
    or to confirm title/author. Prefer this over guessing page ranges.

    Args:
        path: local PDF path. Supports absolute paths, ~, and aliases like
            "desktop/报告.pdf", "下载/a.pdf", or just a filename found on Desktop/Downloads.

    Returns:
        Page count, file size, title, author, and other available metadata.
    """
    doc, info = _open_pdf(path)
    if doc is None:
        return info
    try:
        meta = doc.metadata or {}
        size = Path(info).stat().st_size
        lines = [
            f"路径: {info}",
            f"页数: {doc.page_count}",
            f"大小: {size} 字节 ({size / 1024:.1f} KB)",
            f"标题: {meta.get('title') or '(无)'}",
            f"作者: {meta.get('author') or '(无)'}",
            f"主题: {meta.get('subject') or '(无)'}",
            f"创建工具: {meta.get('creator') or '(无)'}",
            f"加密: {'是' if doc.is_encrypted else '否'}",
        ]
        return "\n".join(lines)
    finally:
        doc.close()


@tool
def read_pdf(
    path: str,
    start_page: int = 1,
    end_page: int = 0,
) -> str:
    """Extract text content from a local PDF file (by page range).

    Use this whenever the user asks you to read, summarize, or answer questions
    about a PDF on this computer. Prefer calling pdf_info first if you need the
    total page count. Page numbers are 1-based (first page = 1).

    Args:
        path: local PDF path. Supports absolute paths, ~, and aliases like
            "desktop/报告.pdf", "下载/a.pdf", or a bare filename on Desktop/Downloads.
        start_page: first page to read (1-based, default 1).
        end_page: last page to read (1-based, inclusive). 0 or omitted = last page.

    Returns:
        Extracted text with page markers, or a clear error message.
    """
    doc, info = _open_pdf(path)
    if doc is None:
        return info
    try:
        n = doc.page_count
        if n <= 0:
            return f"PDF 无页面: {info}"
        if doc.is_encrypted:
            # PyMuPDF 对空密码加密有时仍可 open；若仍无法读页则报错
            if not doc.is_encrypted or doc.authenticate(""):
                pass
            else:
                return f"PDF 已加密且无法用空密码打开: {info}"

        start = max(1, int(start_page or 1))
        end = int(end_page or 0)
        if end <= 0:
            end = n
        end = min(end, n)
        if start > end:
            return f"页码范围无效: start_page={start}, end_page={end}（总页数 {n}）"
        if start > n:
            return f"起始页 {start} 超出总页数 {n}"

        parts: list[str] = [
            f"文件: {info}",
            f"总页数: {n}，本次读取: 第 {start}–{end} 页",
            "",
        ]
        empty_pages = 0
        for i in range(start - 1, end):
            page = doc.load_page(i)
            text = (page.get_text("text") or "").strip()
            if not text:
                empty_pages += 1
                parts.append(f"===== 第 {i + 1} 页（无可提取文本，可能是扫描件）=====")
            else:
                parts.append(f"===== 第 {i + 1} 页 =====\n{text}")
            parts.append("")

        if empty_pages == (end - start + 1):
            parts.append(
                "提示: 所选页均无文字层。若是扫描版 PDF，需要 OCR，当前工具只提取已有文字。"
            )
        return _truncate("\n".join(parts))
    except Exception as e:  # noqa: BLE001
        return f"读取 PDF 出错: {type(e).__name__}: {e}"
    finally:
        doc.close()


TOOLS = [pdf_info, read_pdf]

# load_tools 据此自动 uv add：(import 名, uv 包名)；可放文件末尾
TOOL_DEPS = [
    ("fitz", "pymupdf"),
]

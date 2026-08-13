"""本地 Word 文档读取工具（.docx 基于 python-docx；.doc 在 Windows 上可经 Word COM 转读）。

给 agent 用：
- doc_info：页/段/表数量与基本元信息
- read_doc：抽取正文（可限制最大字符）

安全与体积限制：
- 只读本地已存在的 .docx / .doc
- 输出有字符上限，避免超大文档塞爆上下文
- 路径支持桌面/家目录等别名（与 read_pdf 一致）
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from langchain_core.tools import tool

try:
    from docx import Document
    from docx.opc.exceptions import PackageNotFoundError
except ImportError:  # pragma: no cover
    Document = None
    PackageNotFoundError = Exception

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

_MAX_OUTPUT_CHARS = 12000
_MAX_FILE_BYTES = 50 * 1024 * 1024
_DOC_SUFFIXES = {".docx", ".doc"}


def _check_docx() -> str | None:
    if Document is None:
        return "未安装 python-docx。请执行: uv add python-docx（或重启后由 load_tools 自动安装）"
    return None


def _resolve_path(path: str) -> Path:
    raw = (path or "").strip().strip('"').strip("'")
    if not raw:
        raise ValueError("路径为空")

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

    lower = raw.replace("\\", "/").lower()
    for alias, base in _SPECIAL_DIRS.items():
        prefix = alias.lower() + "/"
        if lower.startswith(prefix):
            rest = raw[len(alias) + 1 :].lstrip("/\\")
            return (base / rest).expanduser().resolve()
        if lower == alias.lower():
            return base.resolve()

    return Path(os.path.expandvars(raw)).expanduser().resolve()


def _doc_to_docx_via_word(src: Path) -> tuple[Path | None, str | None]:
    """把旧版 .doc 经本机 Word COM 另存为临时 .docx。失败返回 (None, err)。"""
    try:
        import win32com.client  # type: ignore
    except ImportError:
        return None, (
            "旧版 .doc 需要本机安装 Microsoft Word，并可选安装 pywin32 "
            "(uv add pywin32)。也可先把文件另存为 .docx 再读。"
        )
    tmp = Path(tempfile.mkdtemp(prefix="doc2docx_")) / (src.stem + ".docx")
    word = None
    try:
        word = win32com.client.Dispatch("Word.Application")
        word.Visible = False
        doc = word.Documents.Open(str(src.resolve()))
        # 16 = wdFormatXMLDocument (.docx)
        doc.SaveAs(str(tmp), FileFormat=16)
        doc.Close(False)
        return tmp, None
    except Exception as e:  # noqa: BLE001
        return None, f"Word 转换 .doc→.docx 失败: {type(e).__name__}: {e}"
    finally:
        if word is not None:
            try:
                word.Quit()
            except Exception:  # noqa: BLE001
                pass


def _open_document(path: str):
    """打开 Word 文档，返回 (Document, resolved_path, cleanup_path|None) 或 (None, err, None)。"""
    err = _check_docx()
    if err:
        return None, err, None
    try:
        p = _resolve_path(path)
    except Exception as e:  # noqa: BLE001
        return None, f"路径解析失败: {e}", None
    if not p.exists():
        return None, f"文件不存在: {p}", None
    if not p.is_file():
        return None, f"不是文件: {p}", None
    suffix = p.suffix.lower()
    if suffix not in _DOC_SUFFIXES:
        return None, f"不是 Word 文件（扩展名: {suffix or '无'}）: {p}", None
    try:
        size = p.stat().st_size
    except OSError as e:
        return None, f"无法读取文件信息: {e}", None
    if size > _MAX_FILE_BYTES:
        return None, (
            f"文件过大（{size // (1024 * 1024)}MB），"
            f"上限 {_MAX_FILE_BYTES // (1024 * 1024)}MB"
        ), None

    cleanup = None
    open_path = p
    if suffix == ".doc":
        converted, cerr = _doc_to_docx_via_word(p)
        if converted is None:
            return None, cerr or "无法打开 .doc", None
        open_path = converted
        cleanup = converted

    try:
        doc = Document(str(open_path))
    except PackageNotFoundError:
        return None, f"无法打开（可能不是有效的 Word 文件）: {p}", cleanup
    except Exception as e:  # noqa: BLE001
        return None, f"打开失败: {type(e).__name__}: {e}", cleanup
    return doc, str(p), cleanup


def _cleanup_temp(cleanup: Path | None) -> None:
    if cleanup is None:
        return
    try:
        cleanup.unlink(missing_ok=True)
        cleanup.parent.rmdir()
    except OSError:
        pass


def _truncate(text: str, limit: int = _MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n\n...[已截断，共 {len(text)} 字符，仅返回前 {limit} 字符]"


def _iter_paragraph_texts(doc) -> list[str]:
    return [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]


def _iter_table_texts(doc) -> list[str]:
    blocks: list[str] = []
    for ti, table in enumerate(doc.tables, start=1):
        rows: list[str] = []
        for row in table.rows:
            cells = [" ".join(c.text.split()) for c in row.cells]
            rows.append(" | ".join(cells))
        blocks.append(f"[表 {ti}]\n" + "\n".join(rows))
    return blocks


@tool
def doc_info(path: str) -> str:
    """Get basic metadata of a local Word document (.docx or .doc).

    Use before read_doc when you need paragraph/table counts or file size.
    Prefer this over guessing document structure.

    Args:
        path: local Word path. Absolute, ~, aliases like "desktop/报告.docx",
            or a bare filename on Desktop/Downloads/Documents.
    """
    doc, info, cleanup = _open_document(path)
    if doc is None:
        _cleanup_temp(cleanup)
        return info
    try:
        size = Path(info).stat().st_size
        paras = _iter_paragraph_texts(doc)
        tables = doc.tables
        core = getattr(doc, "core_properties", None)
        title = getattr(core, "title", None) if core else None
        author = getattr(core, "author", None) if core else None
        lines = [
            f"路径: {info}",
            f"大小: {size} 字节 ({size / 1024:.1f} KB)",
            f"非空段落数: {len(paras)}",
            f"表格数: {len(tables)}",
            f"标题: {title or '(无)'}",
            f"作者: {author or '(无)'}",
        ]
        return "\n".join(lines)
    finally:
        _cleanup_temp(cleanup)


@tool
def read_doc(path: str, include_tables: bool = True) -> str:
    """Extract text from a local Word document (.docx or legacy .doc).

    Use whenever the user asks to read, summarize, or answer questions about a
    Word file on this computer. Prefer doc_info first if you only need counts.
    Old .doc may require Microsoft Word installed on Windows.

    Args:
        path: local Word path (aliases / bare filename supported like read_pdf).
        include_tables: if True, also dump tables as plain text grids.
    """
    doc, info, cleanup = _open_document(path)
    if doc is None:
        _cleanup_temp(cleanup)
        return info
    try:
        parts: list[str] = [f"文件: {info}", ""]
        paras = _iter_paragraph_texts(doc)
        if paras:
            parts.append("===== 正文 =====")
            parts.append("\n\n".join(paras))
        else:
            parts.append("（无非空段落）")
        if include_tables:
            tables = _iter_table_texts(doc)
            if tables:
                parts.append("")
                parts.append("===== 表格 =====")
                parts.extend(tables)
        return _truncate("\n".join(parts))
    except Exception as e:  # noqa: BLE001
        return f"读取 Word 出错: {type(e).__name__}: {e}"
    finally:
        _cleanup_temp(cleanup)


TOOLS = [doc_info, read_doc]

# load_tools 据此自动 uv add：(import 名, uv 包名)；可放文件末尾
TOOL_DEPS = [
    ("docx", "python-docx"),
]

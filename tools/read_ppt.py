"""本地 PPT/PPTX 读取工具（基于 python-pptx）。

给 agent 用：
- ppt_info：查看幻灯片数量、标题、作者等元信息
- read_ppt：按页抽取正文（可指定起止页）

安全与体积限制：
- 只读本地已存在的 .pptx / .ppt 文件（.ppt 旧格式可能无法打开）
- 输出有字符上限，避免超大 PPT 塞爆上下文
- 路径支持桌面/家目录等别名（与 local_file_search / read_pdf 一致）
"""

from __future__ import annotations

import os
from pathlib import Path

from langchain_core.tools import tool

try:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
except ImportError:  # pragma: no cover
    Presentation = None
    MSO_SHAPE_TYPE = None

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
_PPT_SUFFIXES = {".pptx", ".ppt"}


def _check_pptx() -> str | None:
    if Presentation is None:
        return "未安装 python-pptx。请执行: uv add python-pptx 或 pip install python-pptx"
    return None


def _resolve_path(path: str) -> Path:
    """解析路径：支持别名、~、环境变量；若只给文件名，依次在桌面/下载/文档/家目录找。"""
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


def _shape_texts(shape) -> list[str]:
    """递归提取形状中的文字（含组合形状、表格）。"""
    texts: list[str] = []
    # 组合形状
    if MSO_SHAPE_TYPE is not None and shape.shape_type == MSO_SHAPE_TYPE.GROUP:
        for child in shape.shapes:
            texts.extend(_shape_texts(child))
        return texts
    # 表格
    if shape.has_table:
        rows = []
        for row in shape.table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text and cell.text.strip()]
            if cells:
                rows.append(" | ".join(cells))
        if rows:
            texts.append("\n".join(rows))
        return texts
    # 普通文本框 / 占位符
    if shape.has_text_frame:
        t = (shape.text_frame.text or "").strip()
        if t:
            texts.append(t)
    return texts


def _slide_text(slide) -> str:
    parts: list[str] = []
    for shape in slide.shapes:
        parts.extend(_shape_texts(shape))
    # 备注
    try:
        if slide.has_notes_slide:
            notes = (slide.notes_slide.notes_text_frame.text or "").strip()
            if notes:
                parts.append(f"[备注] {notes}")
    except Exception:  # noqa: BLE001
        pass
    return "\n".join(parts).strip()


def _open_ppt(path: str):
    """校验并打开 PPT，失败返回 (None, error_message)。成功返回 (prs, resolved_path)。"""
    err = _check_pptx()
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
    if p.suffix.lower() not in _PPT_SUFFIXES:
        return None, f"不是 PPT 文件（扩展名: {p.suffix or '无'}）: {p}"
    if p.suffix.lower() == ".ppt":
        return (
            None,
            f"旧版 .ppt 格式暂不支持（python-pptx 只支持 .pptx）。"
            f"请先用 PowerPoint 另存为 .pptx: {p}",
        )
    try:
        size = p.stat().st_size
    except OSError as e:
        return None, f"无法读取文件信息: {e}"
    if size > _MAX_FILE_BYTES:
        return None, f"文件过大（{size // (1024 * 1024)}MB），上限 {_MAX_FILE_BYTES // (1024 * 1024)}MB"
    try:
        prs = Presentation(str(p))
    except Exception as e:  # noqa: BLE001
        return None, f"打开 PPT 失败: {type(e).__name__}: {e}"
    return prs, str(p)


def _truncate(text: str, limit: int = _MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n\n...[已截断，共 {len(text)} 字符，仅返回前 {limit} 字符]"


@tool
def ppt_info(path: str) -> str:
    """Get metadata and slide count of a local PowerPoint (.pptx) file.

    Use this before read_ppt when you need to know how many slides a PPT has,
    or to confirm title/author. Prefer this over guessing slide ranges.

    Args:
        path: local PPTX path. Supports absolute paths, ~, and aliases like
            "desktop/汇报.pptx", "下载/a.pptx", or just a filename found on Desktop/Downloads.

    Returns:
        Slide count, file size, title, author, and other available metadata.
    """
    prs, info = _open_ppt(path)
    if prs is None:
        return info
    try:
        props = prs.core_properties
        size = Path(info).stat().st_size
        n = len(prs.slides)
        lines = [
            f"路径: {info}",
            f"幻灯片数: {n}",
            f"大小: {size} 字节 ({size / 1024:.1f} KB)",
            f"标题: {props.title or '(无)'}",
            f"作者: {props.author or '(无)'}",
            f"主题: {props.subject or '(无)'}",
            f"关键词: {props.keywords or '(无)'}",
            f"最后修改者: {props.last_modified_by or '(无)'}",
        ]
        return "\n".join(lines)
    except Exception as e:  # noqa: BLE001
        return f"读取 PPT 元信息出错: {type(e).__name__}: {e}"


@tool
def read_ppt(
    path: str,
    start_slide: int = 1,
    end_slide: int = 0,
) -> str:
    """Extract text content from a local PowerPoint (.pptx) file (by slide range).

    Use this whenever the user asks you to read, summarize, or answer questions
    about a PPT on this computer. Prefer calling ppt_info first if you need the
    total slide count. Slide numbers are 1-based (first slide = 1).
    Supports text boxes, tables, grouped shapes, and speaker notes.
    Does not OCR images on slides.

    Args:
        path: local PPTX path. Supports absolute paths, ~, and aliases like
            "desktop/汇报.pptx", "下载/a.pptx", or a bare filename on Desktop/Downloads.
        start_slide: first slide to read (1-based, default 1).
        end_slide: last slide to read (1-based, inclusive). 0 or omitted = last slide.

    Returns:
        Extracted text with slide markers, or a clear error message.
    """
    prs, info = _open_ppt(path)
    if prs is None:
        return info
    try:
        n = len(prs.slides)
        if n <= 0:
            return f"PPT 无幻灯片: {info}"

        start = max(1, int(start_slide or 1))
        end = int(end_slide or 0)
        if end <= 0:
            end = n
        end = min(end, n)
        if start > end:
            return f"页码范围无效: start_slide={start}, end_slide={end}（总页数 {n}）"
        if start > n:
            return f"起始页 {start} 超出总页数 {n}"

        parts: list[str] = [
            f"文件: {info}",
            f"总幻灯片数: {n}，本次读取: 第 {start}–{end} 页",
            "",
        ]
        empty = 0
        for i in range(start - 1, end):
            text = _slide_text(prs.slides[i])
            if not text:
                empty += 1
                parts.append(f"===== 第 {i + 1} 页（无可提取文本，可能只有图片）=====")
            else:
                parts.append(f"===== 第 {i + 1} 页 =====\n{text}")
            parts.append("")

        if empty == (end - start + 1):
            parts.append(
                "提示: 所选页均无可提取文字。若幻灯片主要是图片/扫描件，当前工具不做 OCR。"
            )
        return _truncate("\n".join(parts))
    except Exception as e:  # noqa: BLE001
        return f"读取 PPT 出错: {type(e).__name__}: {e}"


TOOLS = [ppt_info, read_ppt]

# load_tools 据此自动 uv add：(import 名, uv 包名)；可放文件末尾
TOOL_DEPS = [
    ("pptx", "python-pptx"),
]

"""专门撰写本地 Word 文档（.docx）的工具。

给 agent 用：
- write_docx：创建 / 覆盖 .docx（基于 python-docx）

说明：
- 只写现代 .docx；旧版 .doc 不支持写入（可写完再让用户另存为 .doc）。
- 写 Word 文件必须用本工具，禁止用 run_powershell / echo / Set-Content 等方式拼二进制。
"""

from __future__ import annotations

import os
from pathlib import Path

from langchain_core.tools import tool

try:
    from docx import Document
except ImportError:  # pragma: no cover
    Document = None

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

_MAX_CONTENT_CHARS = 200_000
_ALLOWED_SUFFIXES = {".docx"}


def _check_docx() -> str | None:
    if Document is None:
        return "未安装 python-docx。请执行: uv add python-docx（或重启后由 load_tools 自动安装）"
    return None


def _resolve_path(path: str) -> Path:
    raw = (path or "").strip().strip('"').strip("'")
    if not raw:
        raise ValueError("路径为空")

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


def _paragraphs_from_content(content: str) -> list[str]:
    """正文拆段：优先按空行分段；若无空行则按单行分段。"""
    text = (content or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []
    if "\n\n" in text:
        parts = [p.strip() for p in text.split("\n\n")]
        return [p for p in parts if p]
    return [line.rstrip() for line in text.split("\n") if line.strip()]


@tool
def write_docx(
    path: str,
    content: str,
    title: str = "",
    overwrite: bool = True,
) -> str:
    """Create or overwrite a local Word .docx file on THIS machine.

    CRITICAL: To create/save a Word document you MUST call this tool. Do NOT use
    run_powershell / echo / Set-Content / Out-File to write .docx/.doc files.
    Only .docx is supported for writing (legacy .doc is read-only elsewhere).

    Content rules:
    - Blank-line separated blocks become paragraphs; if there are no blank lines,
      each non-empty line is one paragraph.
    - Optional title is written as the document Heading 1 at the top.

    Args:
        path: destination path. Absolute, relative, or aliases like
            "desktop/报告.docx", "文档/notes.docx". If no suffix, .docx is appended.
            If the path ends with .doc, it will be changed to .docx (write-only format).
        content: plain text body to write into the document.
        title: optional document title (Heading 1). Empty = no heading.
        overwrite: if False and the file already exists, refuse to overwrite.
    """
    err = _check_docx()
    if err:
        return err
    if content is None:
        content = ""
    if len(content) > _MAX_CONTENT_CHARS:
        return (
            f"内容过长（{len(content)} 字符，上限 {_MAX_CONTENT_CHARS}），已拒绝写入。"
            "请拆成更短的文档后再试。"
        )

    note = ""
    try:
        target = _resolve_path(path)
    except Exception as e:  # noqa: BLE001
        return f"路径无效: {path!r} ({type(e).__name__}: {e})"

    suffix = target.suffix.lower()
    if not suffix:
        target = target.with_suffix(".docx")
        suffix = ".docx"
    elif suffix == ".doc":
        target = target.with_suffix(".docx")
        suffix = ".docx"
        note = "（已将 .doc 改为可写入的 .docx）"
    if suffix not in _ALLOWED_SUFFIXES:
        return (
            f"拒绝写入：本工具只写 .docx，当前扩展名 {suffix}。"
            f"路径: {target}"
        )

    existed = target.is_file()
    if existed and not overwrite:
        return f"文件已存在且 overwrite=False，未覆盖: {target}"

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        doc = Document()
        title_text = (title or "").strip()
        if title_text:
            doc.add_heading(title_text, level=1)
        paras = _paragraphs_from_content(content)
        if not paras and not title_text:
            doc.add_paragraph("")
        for p in paras:
            doc.add_paragraph(p)
        doc.save(str(target))
    except OSError as e:
        return f"写入失败: {target} ({type(e).__name__}: {e})"
    except Exception as e:  # noqa: BLE001
        return f"生成 docx 失败: {type(e).__name__}: {e}"

    action = "已覆盖" if existed else "已新建"
    size = target.stat().st_size
    return (
        f"【已真实写入本地文件】{action} Word 文档: {target}{note}\n"
        f"大小: {size} 字节, 标题: {title_text or '(无)'}, "
        f"段落数: {len(paras)}, 编码容器: docx/UTF-8"
    )


TOOLS = [write_docx]

# load_tools 据此自动 uv add：(import 名, uv 包名)；可放文件末尾
TOOL_DEPS = [
    ("docx", "python-docx"),
]

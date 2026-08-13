"""本地表格文件读取工具（CSV / Excel）。

给 agent 用：
- table_info：行列数、列名、文件类型等摘要
- read_table：预览表格内容（可限制行数/列数）

依赖：
- .csv：标准库即可；有 pandas 时优先用 pandas 更稳妥地处理编码
- .xlsx / .xlsm：openpyxl（经 pandas）
- .xls：xlrd（经 pandas）

安全与体积限制：
- 只读本地已存在的表格文件
- 输出有字符/行数上限，避免超大表塞爆上下文
"""

from __future__ import annotations

import csv
import os
from pathlib import Path

from langchain_core.tools import tool

try:
    import pandas as pd
except ImportError:  # pragma: no cover
    pd = None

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
_MAX_FILE_BYTES = 80 * 1024 * 1024
_TABLE_SUFFIXES = {".csv", ".xls", ".xlsx", ".xlsm"}
_DEFAULT_MAX_ROWS = 50
_HARD_MAX_ROWS = 500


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


def _truncate(text: str, limit: int = _MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n\n...[已截断，共 {len(text)} 字符，仅返回前 {limit} 字符]"


def _validate_path(path: str) -> tuple[Path | None, str | None]:
    try:
        p = _resolve_path(path)
    except Exception as e:  # noqa: BLE001
        return None, f"路径解析失败: {e}"
    if not p.exists():
        return None, f"文件不存在: {p}"
    if not p.is_file():
        return None, f"不是文件: {p}"
    suffix = p.suffix.lower()
    if suffix not in _TABLE_SUFFIXES:
        return None, (
            f"不支持的表格类型（扩展名: {suffix or '无'}）。"
            f"支持: {', '.join(sorted(_TABLE_SUFFIXES))}"
        )
    try:
        size = p.stat().st_size
    except OSError as e:
        return None, f"无法读取文件信息: {e}"
    if size > _MAX_FILE_BYTES:
        return None, (
            f"文件过大（{size // (1024 * 1024)}MB），"
            f"上限 {_MAX_FILE_BYTES // (1024 * 1024)}MB"
        )
    return p, None


def _excel_engine(suffix: str) -> str | None:
    if suffix in {".xlsx", ".xlsm"}:
        return "openpyxl"
    if suffix == ".xls":
        return "xlrd"
    return None


def _read_csv_stdlib(path: Path, max_rows: int) -> tuple[list[str], list[list[str]], str]:
    """无 pandas 时的 CSV 回退。返回 (header, rows, note)。"""
    last_err = None
    for enc in ("utf-8-sig", "utf-8", "gbk", "latin-1"):
        try:
            with path.open("r", encoding=enc, newline="") as f:
                sample = f.read(4096)
                f.seek(0)
                try:
                    dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
                except csv.Error:
                    dialect = csv.excel
                reader = csv.reader(f, dialect)
                rows = []
                for i, row in enumerate(reader):
                    rows.append(row)
                    if i >= max_rows:  # header + max_rows data attempts
                        break
            if not rows:
                return [], [], f"编码={enc}"
            header = rows[0]
            data = rows[1 : 1 + max_rows]
            return header, data, f"编码={enc}（stdlib csv）"
        except Exception as e:  # noqa: BLE001
            last_err = e
            continue
    raise RuntimeError(f"CSV 读取失败: {last_err}")


def _load_frame(path: Path, sheet: str, max_rows: int):
    """返回 (df_or_none, header, rows, meta_str, err)。"""
    suffix = path.suffix.lower()
    if suffix == ".csv":
        if pd is None:
            try:
                header, rows, note = _read_csv_stdlib(path, max_rows)
                return None, header, rows, note, None
            except Exception as e:  # noqa: BLE001
                return None, None, None, None, f"读取 CSV 失败: {type(e).__name__}: {e}"
        last_err = None
        for enc in ("utf-8-sig", "utf-8", "gbk", "latin-1"):
            try:
                df = pd.read_csv(path, encoding=enc, nrows=max_rows)
                return df, None, None, f"编码={enc}", None
            except Exception as e:  # noqa: BLE001
                last_err = e
                continue
        return None, None, None, None, f"读取 CSV 失败: {last_err}"

    if pd is None:
        return None, None, None, None, (
            "读取 Excel 需要 pandas。请执行: uv add pandas openpyxl xlrd"
            "（或重启后由 load_tools 自动安装）"
        )
    engine = _excel_engine(suffix)
    try:
        # 先探测依赖
        if engine == "openpyxl":
            import openpyxl  # noqa: F401
        elif engine == "xlrd":
            import xlrd  # noqa: F401
    except ImportError as e:
        pkg = "openpyxl" if engine == "openpyxl" else "xlrd"
        return None, None, None, None, (
            f"缺少依赖 {pkg}（{e}）。请执行: uv add {pkg}"
            "（或重启后由 load_tools 自动安装）"
        )

    kwargs = {"nrows": max_rows, "engine": engine}
    sheet_name: str | int = 0
    if sheet and sheet.strip():
        sheet_name = sheet.strip()
        # 纯数字当作 sheet 下标
        if sheet_name.isdigit():
            sheet_name = int(sheet_name)
    try:
        df = pd.read_excel(path, sheet_name=sheet_name, **kwargs)
    except Exception as e:  # noqa: BLE001
        return None, None, None, None, f"读取 Excel 失败: {type(e).__name__}: {e}"
    meta = f"engine={engine}, sheet={sheet_name!r}"
    return df, None, None, meta, None


def _frame_to_text(df, max_cols: int) -> str:
    if max_cols > 0 and df.shape[1] > max_cols:
        df = df.iloc[:, :max_cols]
    return df.to_string(index=False, max_cols=max_cols if max_cols > 0 else None)


def _grid_to_text(header: list[str], rows: list[list[str]], max_cols: int) -> str:
    if max_cols > 0:
        header = header[:max_cols]
        rows = [r[:max_cols] for r in rows]
    lines = [" | ".join(str(c) for c in header)]
    lines.append("-+-".join("-" * max(3, len(str(c))) for c in header))
    for r in rows:
        # 对齐列数
        padded = list(r) + [""] * max(0, len(header) - len(r))
        lines.append(" | ".join(str(c) for c in padded[: len(header)]))
    return "\n".join(lines)


def _list_excel_sheets(path: Path) -> list[str]:
    if pd is None:
        return []
    suffix = path.suffix.lower()
    engine = _excel_engine(suffix)
    if not engine:
        return []
    try:
        xl = pd.ExcelFile(path, engine=engine)
        return list(xl.sheet_names)
    except Exception:  # noqa: BLE001
        return []


@tool
def table_info(path: str, sheet: str = "") -> str:
    """Get shape / column names / sheet list of a local CSV or Excel file.

    Use before read_table to learn columns and size. Supports .csv .xls .xlsx .xlsm.

    Args:
        path: local table path (aliases / bare filename like other file tools).
        sheet: Excel sheet name or 0-based index as string. Ignored for CSV.
            Empty = first sheet.
    """
    p, err = _validate_path(path)
    if p is None:
        return err or "无效路径"
    size = p.stat().st_size
    suffix = p.suffix.lower()
    lines = [
        f"路径: {p}",
        f"类型: {suffix}",
        f"大小: {size} 字节 ({size / 1024:.1f} KB)",
    ]
    if suffix != ".csv":
        sheets = _list_excel_sheets(p)
        if sheets:
            lines.append(f"工作表: {', '.join(sheets)}")

    df, header, rows, meta, load_err = _load_frame(p, sheet, max_rows=5)
    if load_err:
        lines.append(f"预览失败: {load_err}")
        return "\n".join(lines)
    if meta:
        lines.append(f"读取: {meta}")
    if df is not None:
        # 再读一次不限 nrows 会很慢；用完整读取只取 shape 对大文件危险。
        # info 只基于小样本 + 另读全部列名：对 csv/excel 用 nrows=0 取列
        try:
            if suffix == ".csv":
                cols = list(pd.read_csv(p, nrows=0).columns) if pd is not None else list(df.columns)
                # 行数：大文件不精确统计，给样本说明
                lines.append(f"列数: {len(cols)}")
                lines.append(f"列名: {', '.join(map(str, cols))}")
                lines.append(f"预览行数(样本): {len(df)}")
            else:
                engine = _excel_engine(suffix)
                sheet_name: str | int = 0
                if sheet and sheet.strip():
                    sheet_name = int(sheet) if sheet.strip().isdigit() else sheet.strip()
                full_cols = list(
                    pd.read_excel(p, sheet_name=sheet_name, nrows=0, engine=engine).columns
                )
                lines.append(f"列数: {len(full_cols)}")
                lines.append(f"列名: {', '.join(map(str, full_cols))}")
                lines.append(f"预览行数(样本): {len(df)}")
        except Exception as e:  # noqa: BLE001
            lines.append(f"列信息: {list(df.columns)}（详查失败: {e}）")
    else:
        lines.append(f"列数: {len(header or [])}")
        lines.append(f"列名: {', '.join(header or [])}")
        lines.append(f"预览行数(样本): {len(rows or [])}")
    return "\n".join(lines)


@tool
def read_table(
    path: str,
    sheet: str = "",
    max_rows: int = _DEFAULT_MAX_ROWS,
    max_cols: int = 20,
) -> str:
    """Preview rows from a local CSV or Excel table (.csv / .xls / .xlsx / .xlsm).

    Use when the user asks to read, summarize, or query a spreadsheet on this PC.
    Prefer table_info first for columns/sheets. Output is truncated for safety.

    Args:
        path: local table path (aliases / bare filename supported).
        sheet: Excel sheet name or 0-based index string; ignored for CSV. Empty = first.
        max_rows: max data rows to return (default 50, hard cap 500).
        max_cols: max columns to show (default 20; 0 = no column cap).
    """
    p, err = _validate_path(path)
    if p is None:
        return err or "无效路径"
    n = int(max_rows or _DEFAULT_MAX_ROWS)
    n = max(1, min(n, _HARD_MAX_ROWS))
    mc = int(max_cols or 0)

    df, header, rows, meta, load_err = _load_frame(p, sheet, max_rows=n)
    if load_err:
        return load_err

    parts = [f"文件: {p}", f"类型: {p.suffix.lower()}"]
    if meta:
        parts.append(f"读取: {meta}")
    parts.append(f"返回最多 {n} 行" + (f"、{mc} 列" if mc > 0 else ""))
    parts.append("")

    if df is not None:
        parts.append(_frame_to_text(df, mc))
        parts.append("")
        parts.append(f"（实际返回 {len(df)} 行 × {df.shape[1]} 列）")
    else:
        parts.append(_grid_to_text(header or [], rows or [], mc))
        parts.append("")
        parts.append(f"（实际返回 {len(rows or [])} 行 × {len(header or [])} 列）")
    return _truncate("\n".join(parts))


TOOLS = [table_info, read_table]

# load_tools 据此自动 uv add：(import 名, uv 包名)；可放文件末尾
TOOL_DEPS = [
    ("pandas", "pandas"),
    ("openpyxl", "openpyxl"),
    ("xlrd", "xlrd"),
]

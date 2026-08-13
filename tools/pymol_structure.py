"""借助本机 PyMOL 观察/处理 CIF、PDB 结构文件。

给 agent 用：
- structure_info：加载结构，返回原子数、链、残基数等摘要
- pymol_render：用指定表示方式渲染成 PNG（便于“看”结构）
- pymol_open：启动本地 PyMOL GUI 打开文件，供人工交互观察
- pymol_process：执行一小段安全的 PyMOL 命令脚本（加载结构后）

依赖：本机已安装 PyMOL。路径优先级：
1. 环境变量 PYMOL_EXE
2. tools_config.pymol_config.pymol_exe
3. PATH 中的 pymol / pymol.exe / PyMOLWin.exe
4. 若干常见 Windows 安装位置

批处理用 `pymol -cq script.pml`（无界面）；打开 GUI 用非阻塞启动。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from langchain_core.tools import tool

try:
    from tools_config import pymol_config as app_config
except ImportError:  # pragma: no cover
    app_config = None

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

_STRUCTURE_SUFFIXES = {".pdb", ".cif", ".mmcif", ".ent", ".pdbqt"}
_MAX_FILE_BYTES = 100 * 1024 * 1024
_MAX_OUTPUT_CHARS = 12000
_DEFAULT_TIMEOUT = 90

# 允许 pymol_process 传入的命令关键词（防止任意系统命令）
_ALLOWED_CMD_RE = re.compile(
    r"^(load|fetch|as|show|hide|color|spectrum|util\.|select|zoom|orient|"
    r"center|png|ray|save|write|bg_color|set |unset |cartoon|sticks|"
    r"lines|spheres|surface|mesh|ribbon|label|distance|align|super|"
    r"remove|delete|create|alter|iterate|print|python|python end|"
    r"quit|reinitialize|refresh|clip|turn|move|origin|viewport|"
    r"#|$).*",
    re.IGNORECASE,
)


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


def _find_pymol() -> str | None:
    """定位本机 PyMOL 可执行文件。"""
    env = (os.getenv("PYMOL_EXE") or "").strip().strip('"')
    if env and Path(env).is_file():
        return str(Path(env).resolve())

    cfg = ""
    if app_config is not None:
        cfg = str(getattr(app_config, "pymol_exe", "") or "").strip().strip('"')
    if cfg and Path(cfg).is_file():
        return str(Path(cfg).resolve())

    for name in ("pymol", "pymol.exe", "PyMOLWin.exe", "PyMOL.exe"):
        hit = shutil.which(name)
        if hit:
            return hit

    home = Path.home()
    candidates = [
        Path(r"C:\Program Files\PyMOL\PyMOLWin.exe"),
        Path(r"C:\Program Files\PyMOL\PyMOL.exe"),
        Path(r"C:\Program Files (x86)\PyMOL\PyMOLWin.exe"),
        home / "AppData" / "Local" / "Programs" / "PyMOL" / "PyMOLWin.exe",
        home / "miniconda3" / "Scripts" / "pymol.exe",
        home / "anaconda3" / "Scripts" / "pymol.exe",
        home / "miniconda3" / "Library" / "bin" / "pymol.exe",
        home / "anaconda3" / "Library" / "bin" / "pymol.exe",
        Path(r"C:\ProgramData\miniconda3\Scripts\pymol.exe"),
        Path(r"C:\ProgramData\anaconda3\Scripts\pymol.exe"),
        Path("/usr/bin/pymol"),
        Path("/usr/local/bin/pymol"),
    ]
    for c in candidates:
        if c.is_file():
            return str(c.resolve())
    return None


def _pymol_missing_msg() -> str:
    return (
        "未找到本地 PyMOL。请安装后任选其一配置：\n"
        "1) 环境变量 PYMOL_EXE=完整路径（推荐）\n"
        "2) tools_config/pymol_config.py 里设置 pymol_exe = r\"C:\\...\\PyMOLWin.exe\"\n"
        "3) 把 pymol.exe 加入系统 PATH\n"
        "Windows 开源版常见安装名: PyMOLWin.exe；conda 可用: conda install -c conda-forge pymol-open-source"
    )


def _check_structure_file(path: str) -> tuple[Path | None, str]:
    try:
        p = _resolve_path(path)
    except Exception as e:  # noqa: BLE001
        return None, f"路径解析失败: {e}"
    if not p.exists():
        return None, f"文件不存在: {p}"
    if not p.is_file():
        return None, f"不是文件: {p}"
    if p.suffix.lower() not in _STRUCTURE_SUFFIXES:
        return (
            None,
            f"不支持的结构文件扩展名 {p.suffix or '(无)'}，支持: "
            + ", ".join(sorted(_STRUCTURE_SUFFIXES)),
        )
    try:
        size = p.stat().st_size
    except OSError as e:
        return None, f"无法读取文件信息: {e}"
    if size > _MAX_FILE_BYTES:
        return None, f"文件过大（{size // (1024 * 1024)}MB），上限 {_MAX_FILE_BYTES // (1024 * 1024)}MB"
    if size == 0:
        return None, f"文件为空: {p}"
    return p, ""


def _pml_escape(path: Path) -> str:
    """把路径写成 PML 里安全的 load 参数（正斜杠）。"""
    return str(path.resolve()).replace("\\", "/")


def _run_pml(script: str, timeout: int = _DEFAULT_TIMEOUT) -> tuple[bool, str]:
    exe = _find_pymol()
    if not exe:
        return False, _pymol_missing_msg()

    # PyMOLWin 有时用 -c -q；开源 pymol 用 -cq
    name = Path(exe).name.lower()
    if "pymolwin" in name:
        args_variants = [[exe, "-c", "-q"], [exe, "-cq"], [exe, "-c"]]
    else:
        args_variants = [[exe, "-cq"], [exe, "-c", "-q"], [exe, "-c"]]

    with tempfile.TemporaryDirectory(prefix="pymol_tool_") as td:
        script_path = Path(td) / "job.pml"
        script_path.write_text(script, encoding="utf-8")
        last_err = ""
        for base_args in args_variants:
            try:
                completed = subprocess.run(
                    [*base_args, str(script_path)],
                    capture_output=True,
                    timeout=timeout,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    cwd=td,
                )
            except FileNotFoundError:
                return False, _pymol_missing_msg()
            except subprocess.TimeoutExpired:
                return False, f"PyMOL 执行超时（>{timeout}s）"
            except Exception as e:  # noqa: BLE001
                last_err = f"{type(e).__name__}: {e}"
                continue

            out = (completed.stdout or "") + ("\n" + completed.stderr if completed.stderr else "")
            out = out.strip()
            if completed.returncode == 0 or "===PYMOL_RESULT===" in out:
                return True, out or f"（PyMOL 退出码 {completed.returncode}，无输出）"
            last_err = out or f"退出码 {completed.returncode}"
        return False, f"PyMOL 执行失败: {last_err}"


def _truncate(text: str, limit: int = _MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n\n...[已截断，共 {len(text)} 字符]"


def _extract_marked(output: str) -> str:
    """优先抽取 ===PYMOL_RESULT=== ... ===END=== 段落。"""
    m = re.search(
        r"===PYMOL_RESULT===\s*(.*?)\s*===END===",
        output,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if m:
        return m.group(1).strip()
    return output.strip()


@tool
def structure_info(path: str) -> str:
    """Summarize a local macromolecular structure file (PDB / mmCIF) via PyMOL.

    Use this when the user asks what's in a .pdb / .cif file: atom count, chains,
    residue count, polymer vs solvent. Prefer this before rendering.

    Args:
        path: local structure path. Supports absolute paths, ~, aliases like
            "desktop/1abc.cif", "下载/a.pdb", or a bare filename on Desktop/Downloads.

    Returns:
        Text summary from PyMOL, or an error if PyMOL / file is missing.
    """
    p, err = _check_structure_file(path)
    if p is None:
        return err
    load_path = _pml_escape(p)
    script = f"""
reinitialize
load {load_path}, mol
python
from pymol import cmd
lines = []
lines.append(f"文件: {load_path}")
lines.append(f"对象: {{', '.join(cmd.get_object_list())}}")
lines.append(f"原子数: {{cmd.count_atoms('mol')}}")
chains = cmd.get_chains('mol') or []
lines.append(f"链: {{', '.join(chains) if chains else '(无)'}} (共 {{len(chains)}} 条)")
n_res = cmd.count_atoms('mol and name CA')
lines.append(f"残基数(按 CA 估计): {{n_res}}")
n_prot = cmd.count_atoms('mol and polymer.protein')
n_nuc = cmd.count_atoms('mol and polymer.nucleic')
n_sol = cmd.count_atoms('mol and solvent')
n_het = cmd.count_atoms('mol and organic')
lines.append(f"蛋白质原子: {{n_prot}}")
lines.append(f"核酸原子: {{n_nuc}}")
lines.append(f"溶剂原子: {{n_sol}}")
lines.append(f"有机小分子原子: {{n_het}}")
print('===PYMOL_RESULT===')
print('\\n'.join(lines))
print('===END===')
python end
quit
"""
    ok, out = _run_pml(script)
    if not ok:
        return out
    return _truncate(_extract_marked(out))


@tool
def pymol_render(
    path: str,
    output_png: str = "",
    representation: str = "cartoon",
    ray: bool = False,
) -> str:
    """Render a local PDB/CIF structure to a PNG image using local PyMOL.

    Use this when the user wants to "see" / visualize a structure. The PNG is
    saved next to the structure (or to output_png if given).

    Args:
        path: local .pdb / .cif path (same path rules as structure_info).
        output_png: optional output PNG path. Empty = same folder as structure,
            name like structure_pymol.png.
        representation: one of cartoon, sticks, lines, spheres, surface, ribbon.
        ray: if True, use ray tracing (slower, prettier).

    Returns:
        Path of the PNG and a short status, or an error message.
    """
    p, err = _check_structure_file(path)
    if p is None:
        return err

    allowed = {"cartoon", "sticks", "lines", "spheres", "surface", "ribbon"}
    rep = (representation or "cartoon").strip().lower()
    if rep not in allowed:
        return f"不支持的表示方式 '{representation}'，可选: {', '.join(sorted(allowed))}"

    if output_png.strip():
        try:
            out = _resolve_path(output_png.strip())
        except Exception as e:  # noqa: BLE001
            return f"输出路径解析失败: {e}"
    else:
        out = p.with_name(p.stem + "_pymol.png")
    out.parent.mkdir(parents=True, exist_ok=True)

    load_path = _pml_escape(p)
    png_path = _pml_escape(out)
    ray_flag = 1 if ray else 0
    script = f"""
reinitialize
load {load_path}, mol
hide everything
show {rep}, mol
util.cbc mol
bg_color white
orient mol
zoom mol, complete=1
png {png_path}, dpi=150, ray={ray_flag}
print('===PYMOL_RESULT===')
print('rendered')
print('===END===')
quit
"""
    ok, msg = _run_pml(script, timeout=180 if ray else _DEFAULT_TIMEOUT)
    if not ok:
        return msg
    if not out.is_file():
        return f"PyMOL 已运行但未生成图片。原始输出:\n{_truncate(msg)}"
    size = out.stat().st_size
    return f"已渲染: {out}\n大小: {size} 字节 ({size / 1024:.1f} KB)\n表示: {rep}\n文件: {p}"


@tool
def pymol_open(path: str) -> str:
    """Open a local PDB/CIF file in the PyMOL GUI for interactive viewing.

    Use when the user wants to visually inspect / rotate the structure themselves.
    This launches PyMOL non-blocking and returns immediately.

    Args:
        path: local .pdb / .cif path (same path rules as structure_info).

    Returns:
        Confirmation that PyMOL was started, or an error.
    """
    p, err = _check_structure_file(path)
    if p is None:
        return err
    exe = _find_pymol()
    if not exe:
        return _pymol_missing_msg()
    try:
        subprocess.Popen(
            [exe, str(p)],
            cwd=str(p.parent),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as e:  # noqa: BLE001
        return f"启动 PyMOL GUI 失败: {type(e).__name__}: {e}"
    return f"已用 PyMOL 打开: {p}\n可执行文件: {exe}"


@tool
def pymol_process(path: str, commands: str, save_as: str = "") -> str:
    """Run a short list of PyMOL commands on a local PDB/CIF, optionally save result.

    Use for simple processing: change representation, remove solvent, align-ready
    cleanup, or export. The structure is loaded first as object `mol`.
    Only common PyMOL commands are allowed (no shell / system calls).

    Args:
        path: local .pdb / .cif to load.
        commands: newline- or semicolon-separated PyMOL commands after load.
            Examples: "remove solvent; as cartoon; color blue, chain A"
        save_as: optional output path (.pdb / .cif / .png). Empty = do not save.

    Returns:
        PyMOL stdout summary and save path if any.
    """
    p, err = _check_structure_file(path)
    if p is None:
        return err

    raw_cmds = (commands or "").replace(";", "\n").splitlines()
    cleaned: list[str] = []
    for line in raw_cmds:
        line = line.strip()
        if not line:
            continue
        if not _ALLOWED_CMD_RE.match(line):
            return (
                f"拒绝执行可疑/不支持的命令: {line}\n"
                "仅允许常见 PyMOL 可视化/选择/保存类命令。"
            )
        low = line.lower()
        if any(x in low for x in ("system ", "spawn", "cd ", "pwd", "import os", "subprocess")):
            return f"拒绝执行: {line}"
        cleaned.append(line)
    if not cleaned:
        return "commands 为空"

    save_line = ""
    save_resolved = ""
    if save_as.strip():
        try:
            sp = _resolve_path(save_as.strip())
        except Exception as e:  # noqa: BLE001
            return f"save_as 路径解析失败: {e}"
        sp.parent.mkdir(parents=True, exist_ok=True)
        save_resolved = str(sp)
        ext = sp.suffix.lower()
        sp_esc = _pml_escape(sp)
        if ext == ".png":
            save_line = f"png {sp_esc}, dpi=150, ray=0"
        elif ext in {".pdb", ".cif", ".mmcif", ".mol2"}:
            save_line = f"save {sp_esc}, mol"
        else:
            return f"save_as 扩展名不支持: {ext}（可用 .pdb/.cif/.png）"

    body = "\n".join(cleaned)
    load_path = _pml_escape(p)
    script = f"""
reinitialize
load {load_path}, mol
{body}
{save_line}
print('===PYMOL_RESULT===')
print('done')
print('===END===')
quit
"""
    ok, out = _run_pml(script)
    if not ok:
        return out
    parts = [_extract_marked(out) or "完成"]
    parts.append(f"源文件: {p}")
    if save_resolved:
        if Path(save_resolved).is_file():
            parts.append(f"已保存: {save_resolved}")
        else:
            parts.append(f"警告: 未找到输出文件 {save_resolved}")
            parts.append(_truncate(out))
    return _truncate("\n".join(parts))


TOOLS = [structure_info, pymol_render, pymol_open, pymol_process]

# PyMOL 为外部可执行文件（tools_config/pymol_config.py），无 pip 包需自动安装
TOOL_DEPS = []

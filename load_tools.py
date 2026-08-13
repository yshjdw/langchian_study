"""扫描 tools/ 下各模块，加载 TOOLS；若模块声明了 TOOL_DEPS 且缺失，则自动 uv add。

约定：每个 tools/*.py 在文件末尾声明：
    TOOLS = [...]
    TOOL_DEPS = [("import名", "uv包名"), ...]  # 无额外依赖则 []
TOOL_DEPS 写在文件哪里都行（加载后 getattr），推荐放在 TOOLS 后面。
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import pkgutil
import subprocess
import sys

import config

tools_dir = config.tools_dir


def _normalize_deps(raw) -> list[tuple[str, str]]:
    """把 TOOL_DEPS 统一成 [(import_name, uv_package), ...]。"""
    if not raw:
        return []
    out: list[tuple[str, str]] = []
    for item in raw:
        if isinstance(item, str):
            out.append((item.replace("-", "_"), item))
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            out.append((str(item[0]), str(item[1])))
        elif isinstance(item, dict):
            imp = item.get("import") or item.get("import_name")
            pkg = item.get("package") or item.get("uv") or item.get("pip")
            if imp and pkg:
                out.append((str(imp), str(pkg)))
    return out


def _missing_packages(deps: list[tuple[str, str]]) -> list[str]:
    missing: list[str] = []
    seen: set[str] = set()
    for import_name, package in deps:
        if importlib.util.find_spec(import_name) is not None:
            continue
        if package not in seen:
            missing.append(package)
            seen.add(package)
    return missing


def _uv_add(packages: list[str]) -> tuple[bool, str]:
    """在项目根目录执行 uv add。返回 (ok, log)。"""
    if not packages:
        return True, ""
    cmd = ["uv", "add", *packages]
    try:
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=os.path.dirname(os.path.abspath(__file__)) or None,
        )
    except FileNotFoundError:
        return False, "未找到 uv 命令，请先安装 uv 或手动 pip/uv 安装缺失依赖。"
    except Exception as e:  # noqa: BLE001
        return False, f"执行 uv add 失败: {type(e).__name__}: {e}"

    log = (completed.stdout or "") + (completed.stderr or "")
    if completed.returncode != 0:
        return False, f"uv add {' '.join(packages)} 失败 (code={completed.returncode}):\n{log}"
    return True, log


def _ensure_tool_deps(module) -> bool:
    """若有缺失依赖则 uv add；成功安装返回 True（调用方应 reload 模块）。"""
    deps = _normalize_deps(getattr(module, "TOOL_DEPS", None))
    missing = _missing_packages(deps)
    if not missing:
        return False

    print(f"[load_tools] 模块 {module.__name__} 缺少依赖 {missing}，正在 uv add …", flush=True)
    ok, log = _uv_add(missing)
    if log.strip():
        print(log.strip(), flush=True)
    if not ok:
        print(f"[load_tools] 自动安装失败，将继续加载（工具可能不可用）: {log}", flush=True)
        return False

    # 让新装的包能被当前解释器看见
    importlib.invalidate_caches()
    still = _missing_packages(deps)
    if still:
        # 偶发：uv 装到别的环境；提示当前解释器路径
        print(
            f"[load_tools] uv add 后仍缺 {still}。"
            f"当前 Python: {sys.executable}",
            flush=True,
        )
        return False
    print(f"[load_tools] 已安装: {', '.join(missing)}", flush=True)
    return True


def load_tools():
    loaded_tools = []
    assert os.path.exists(tools_dir), "tools dir not exists"
    tools_pkg = importlib.import_module(tools_dir)

    for _, module_name, _ in pkgutil.iter_modules(tools_pkg.__path__):
        full_name = f"{tools_dir}.{module_name}"
        module = importlib.import_module(full_name)

        # 先看 TOOL_DEPS；装完后 reload，使 try/except 里的 import 重新生效
        if _ensure_tool_deps(module):
            module = importlib.reload(module)

        if hasattr(module, "TOOLS"):
            loaded_tools.extend(module.TOOLS)

    return loaded_tools

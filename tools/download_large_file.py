"""从远程 Linux 服务器下载大文件到本机的专用工具。

与 linux_ssh.download_from_server 的区别：
- 面向大文件：加长传输超时、保活、预取；不以「命令 30 秒超时」限制传输
- 先 stat 远程文件，下载后校验本地大小
- remote_path 为必填参数；local_path 可空（默认落到本机「下载」目录 + 原文件名）
- 参数面更窄：优先用 server 名（见 tools_config/ssh_config.py），不鼓励把密码塞给模型
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from langchain_core.tools import tool

from tools.linux_ssh import _check_paramiko, _close_all, _connect, _resolve_profile
from tools_config import ssh_config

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

# 大文件传输：连接仍用 ssh_config 的短超时；传输本身放宽
_TRANSFER_SOCKET_TIMEOUT = 60 * 60  # 单次 SFTP 读写等待上限（秒）
_KEEPALIVE_SECONDS = 30


def _fmt_size(n: int | float) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.2f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.2f} TB"


def _resolve_local_path(remote_path: str, local_path: str) -> Path:
    """解析本机保存路径：空则 Downloads/文件名；支持桌面/下载等别名作目录前缀。"""
    remote_name = Path(remote_path.rstrip("/\\")).name or "downloaded_file"
    raw = (local_path or "").strip()
    if not raw:
        return _SPECIAL_DIRS["downloads"] / remote_name

    # 仅别名 → 别名目录下的远程文件名
    key = raw.strip("/\\").lower()
    if key in _SPECIAL_DIRS:
        return _SPECIAL_DIRS[key] / remote_name

    p = Path(os.path.expandvars(raw)).expanduser()
    # 以分隔符结尾或已有目录 → 当作目录
    if raw.endswith(("/", "\\")) or (p.exists() and p.is_dir()):
        return p / remote_name
    return p


@tool
def download_large_file_from_server(
    remote_path: str,
    local_path: str = "",
    server: str = "",
) -> str:
    """Download a LARGE file from a remote Linux server to this PC via SFTP.

    Prefer this tool over download_from_server whenever the file may be big
    (hundreds of MB / GB) or the transfer may take longer than a short command timeout.
    Calling this tool is the ONLY way to actually download; never claim success without
    its return value.

    Args:
        remote_path: absolute path of the file on the remote server (required),
            e.g. /home/user/data/big.tar.gz
        local_path: where to save on THIS machine. Empty = Downloads/<remote filename>.
            May be a full file path, a directory, or an alias like "downloads"/"桌面"/"desktop".
        server: server name from tools_config/ssh_config.py (e.g. Extranet-S3).
            Empty = default server. Call list_ssh_servers if unsure.

    Returns:
        Success message with remote/local paths and sizes, or an error string.
    """
    err = _check_paramiko()
    if err:
        return err

    remote = (remote_path or "").strip()
    if not remote:
        return "remote_path 为空：请提供服务器上的绝对文件路径。"
    if remote.endswith("/") or remote.endswith("\\"):
        return f"remote_path 看起来是目录，本工具只下载单个文件: {remote}"

    dest = _resolve_local_path(remote, local_path)
    profile, perr = _resolve_profile(server=server)
    if profile is None:
        return perr

    target = f"{profile.get('username')}@{profile['host']}:{profile.get('port', 22)}"
    client = None
    hops: list = []
    started = time.monotonic()
    remote_size = -1
    last_report = {"pct": -1}

    try:
        client, hops = _connect(profile)
        transport = client.get_transport()
        if transport is not None:
            transport.set_keepalive(_KEEPALIVE_SECONDS)

        sftp = client.open_sftp()
        try:
            channel = sftp.get_channel()
            if channel is not None:
                channel.settimeout(_TRANSFER_SOCKET_TIMEOUT)

            try:
                st = sftp.stat(remote)
            except FileNotFoundError:
                return f"远程文件不存在: {target}:{remote}"
            except OSError as e:
                return f"无法读取远程文件信息 ({target}:{remote}): {e}"

            remote_size = int(getattr(st, "st_size", 0) or 0)
            dest.parent.mkdir(parents=True, exist_ok=True)

            def _callback(transferred: int, total: int) -> None:
                # 仅作传输保活副作用；大文件时偶尔刷新比例（不打印，避免刷屏）
                if total <= 0:
                    return
                pct = int(transferred * 100 / total)
                if pct >= last_report["pct"] + 10:
                    last_report["pct"] = pct

            sftp.get(remote, str(dest), callback=_callback, prefetch=True)
        finally:
            try:
                sftp.close()
            except Exception:  # noqa: BLE001
                pass
    except Exception as e:  # noqa: BLE001
        return f"大文件下载失败 ({target}:{remote} -> {dest}): {type(e).__name__}: {e}"
    finally:
        _close_all(client, hops)

    if not dest.is_file():
        return f"下载结束但本地文件不存在: {dest}"

    local_size = dest.stat().st_size
    elapsed = time.monotonic() - started
    speed = local_size / elapsed if elapsed > 0 else 0

    if remote_size >= 0 and local_size != remote_size:
        return (
            f"下载完成但大小不一致，请勿当作成功。"
            f" 远程 { _fmt_size(remote_size) }，本地 { _fmt_size(local_size) }。"
            f"\n远程: {target}:{remote}\n本地: {dest}"
        )

    return (
        "【已在服务器真实执行】大文件下载完成\n"
        f"远程: {target}:{remote}\n"
        f"本地: {dest}\n"
        f"大小: {_fmt_size(local_size)}\n"
        f"耗时: {elapsed:.1f}s，约 {_fmt_size(speed)}/s"
    )


TOOLS = [download_large_file_from_server]

TOOL_DEPS = [
    ("paramiko", "paramiko"),
]

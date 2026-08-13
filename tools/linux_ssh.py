"""通过 Paramiko(SSH) 在远程 Linux 服务器上执行操作的工具。

专门用于「远程 Linux 服务器」场景，区别于只能操作本机的 run_powershell：
- run_ssh_command : 在指定服务器上执行 shell 命令并返回输出
- list_ssh_servers: 列出配置文件中可用的服务器
- upload_to_server: 把本机文件上传到远程服务器（SFTP）
- download_from_server: 从远程服务器下载文件到本机（SFTP）

服务器连接信息、超时/输出上限、破坏性命令黑名单等全部集中在
tools_config/ssh_config.py 中维护，本文件只负责逻辑。

安全设计（与 run_powershell 一致的思路）：
- 连接与命令都有超时，避免挂死
- 输出会截断，避免超长内容塞回模型
- 对明显破坏性的命令（删根、格式化、关机/重启、fork 炸弹等）直接拒绝执行
"""

from __future__ import annotations

import re
import socket

from langchain_core.tools import tool

try:
    import paramiko
except ImportError:  # pragma: no cover - 依赖缺失时给出清晰提示
    paramiko = None

from tools_config import ssh_config


def _check_paramiko() -> str | None:
    if paramiko is None:
        return "未安装 paramiko，无法进行 SSH 操作。请运行: uv add paramiko"
    return None


def _is_dangerous(command: str) -> str | None:
    """命中破坏性模式则返回命中的模式，否则返回 None。"""
    for pat in ssh_config.SSH_DANGEROUS_PATTERNS:
        if re.search(pat, command, flags=re.IGNORECASE):
            return pat
    return None


def _resolve_profile(
    server: str = "",
    host: str = "",
    port: int = 22,
    username: str = "",
    password: str = "",
    key_filename: str = "",
    passphrase: str = "",
    proxy_jump: str = "",
) -> tuple[dict | None, str]:
    """解析出最终使用的连接配置。返回 (配置, 错误信息)。

    两种来源，优先级如下：
    1) 若 AI 显式提供了 host（内联参数），则完全用内联参数构造临时配置，忽略 config。
    2) 否则按 server 名（空则用 DEFAULT_SERVER）从 ssh_config.SSH_SERVERS 取配置。
    这样默认走 config，同时允许 AI 自带一套配置全自动连接。
    """
    host = (host or "").strip()
    if host:
        profile = {
            "host": host,
            "port": int(port or 22),
            "username": (username or "").strip(),
            "password": password or "",
            "key_filename": (key_filename or "").strip(),
            "passphrase": passphrase or "",
            "description": "（AI 内联提供的临时配置）",
        }
        pj = (proxy_jump or "").strip()
        if pj:
            profile["proxy_jump"] = pj
        if not profile["username"]:
            return None, "内联连接缺少 username（用户名）。"
        if not profile["password"] and not profile["key_filename"]:
            return None, "内联连接缺少认证信息：请提供 password 或 key_filename。"
        return profile, ""

    name = (server or "").strip() or ssh_config.DEFAULT_SERVER
    profile = ssh_config.SSH_SERVERS.get(name)
    if profile is None:
        available = ", ".join(ssh_config.SSH_SERVERS.keys()) or "(空)"
        return None, (
            f"未找到名为 '{name}' 的服务器配置。可用服务器: {available}。"
            f"或直接提供 host/username/password 等参数进行内联连接。"
        )
    return profile, ""


def _proxy_jump_names(profile: dict) -> list[str]:
    """把 proxy_jump 配置规整成有序的跳板机名字列表（支持单个字符串或列表）。"""
    pj = profile.get("proxy_jump")
    if not pj:
        return []
    if isinstance(pj, str):
        return [pj.strip()] if pj.strip() else []
    return [str(n).strip() for n in pj if str(n).strip()]


def _connect(profile: dict, _seen: tuple[str, ...] = ()):
    """根据配置建立并返回一个已连接的 SSHClient。

    若配置了 proxy_jump（单个或多个跳板机名），会先逐级连上跳板机，再从最后一级
    跳板机开一个 direct-tcpip 通道打到目标机，实现中转登录（等价于 ssh -J）。
    返回值为 (client, hop_clients)：hop_clients 是需要一并关闭的跳板机连接列表。
    """
    hop_clients: list = []
    sock = None

    jumps = _proxy_jump_names(profile)
    if jumps:
        prev_client = None
        for name in jumps:
            if name in _seen:
                raise paramiko.SSHException(f"检测到 proxy_jump 循环引用: {name}")
            jump_profile = ssh_config.SSH_SERVERS.get(name)
            if jump_profile is None:
                raise paramiko.SSHException(f"proxy_jump 指向的跳板机未配置: {name}")
            # 连接（或复用上一跳）到当前跳板机
            jclient, jhops = _connect(jump_profile, _seen + (name,))
            hop_clients.extend(jhops)
            hop_clients.append(jclient)
            prev_client = jclient

        # 从最后一级跳板机开一个到目标机的通道，作为目标连接的底层 socket
        transport = prev_client.get_transport()
        dest = (profile["host"], int(profile.get("port", 22)))
        src = ("127.0.0.1", 0)
        sock = transport.open_channel("direct-tcpip", dest, src)

    client = paramiko.SSHClient()
    client.load_system_host_keys()
    if ssh_config.SSH_AUTO_ADD_HOST_KEY:
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    else:
        client.set_missing_host_key_policy(paramiko.RejectPolicy())

    password = ssh_config.resolve_secret(profile.get("password"))
    key_filename = (profile.get("key_filename") or "").strip() or None
    passphrase = ssh_config.resolve_secret(profile.get("passphrase"))

    try:
        client.connect(
            hostname=profile["host"],
            port=int(profile.get("port", 22)),
            username=profile.get("username"),
            password=password,
            key_filename=key_filename,
            passphrase=passphrase,
            timeout=ssh_config.SSH_CONNECT_TIMEOUT,
            allow_agent=True,
            look_for_keys=bool(key_filename) or password is None,
            sock=sock,
        )
    except Exception:
        # 目标机连接失败时，把已建立的跳板机连接一并关掉，避免泄漏
        for c in reversed(hop_clients):
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass
        raise
    return client, hop_clients


def _truncate(text: str) -> str:
    limit = ssh_config.SSH_MAX_OUTPUT_CHARS
    if len(text) > limit:
        return text[:limit] + f"\n\n...（输出过长，已截断，共 {len(text)} 字符）"
    return text


def _close_all(client, hops: list) -> None:
    """关闭目标连接及其所有跳板机连接（先目标后跳板机，逆序释放）。"""
    for c in [client, *reversed(hops or [])]:
        if c is None:
            continue
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass


@tool
def list_ssh_servers() -> str:
    """List the remote Linux servers configured for SSH operations.

    Use this first to discover which server names you can target with run_ssh_command,
    upload_to_server or download_from_server. Server connection details are defined in
    tools_config/ssh_config.py; this tool never exposes passwords or keys.
    """
    if not ssh_config.SSH_SERVERS:
        return "尚未配置任何服务器，请在 tools_config/ssh_config.py 的 SSH_SERVERS 中添加。"
    lines = [f"共 {len(ssh_config.SSH_SERVERS)} 台服务器（默认: {ssh_config.DEFAULT_SERVER}）:"]
    for name, p in ssh_config.SSH_SERVERS.items():
        auth = "私钥" if (p.get("key_filename") or "").strip() else "密码"
        desc = p.get("description", "")
        jumps = _proxy_jump_names(p)
        via = f" [经 {' -> '.join(jumps)} 中转]" if jumps else ""
        lines.append(
            f"- {name}: {p.get('username')}@{p.get('host')}:{p.get('port', 22)} "
            f"[{auth}认证]{via} {desc}".rstrip()
        )
    return "\n".join(lines)


@tool
def run_ssh_command(
    command: str,
    server: str = "",
    host: str = "",
    port: int = 22,
    username: str = "",
    password: str = "",
    key_filename: str = "",
    passphrase: str = "",
    proxy_jump: str = "",
) -> str:
    """Run a shell command on a remote Linux server over SSH (Paramiko).

    CRITICAL: Calling this tool is the ONLY way to actually change or inspect a remote
    server. Never tell the user a remote command succeeded unless you called this tool
    and read its return value. After mutating commands (mkdir, write, install, systemctl…),
    call this tool AGAIN with a verification command (ls/cat/test/systemctl status).

    Use this for ANY operation on a REMOTE Linux server (not the local machine):
    checking status, reading logs, managing services, inspecting files, etc.
    Prefer this over run_powershell whenever the target is a remote Linux host.

    There are TWO ways to choose the target, and you may decide which to use:
    - Config mode (default): pass only `server` (a name from tools_config/ssh_config.py) or leave it
      empty to use the default server. Connection details come from the config file.
    - Inline mode (fully autonomous): pass `host` yourself, together with `username` and
      an auth method (`password` OR `key_filename`). When `host` is provided, the config
      is ignored entirely and these inline parameters are used directly.

    Args:
        command: the Linux shell command to run on the remote server.
        server: server name defined in tools_config/ssh_config.py. Empty = default server. Ignored if
            `host` is provided. Call list_ssh_servers if unsure of available names.
        host: remote host/IP for inline mode. If set, config is bypassed.
        port: SSH port for inline mode (default 22).
        username: login user for inline mode.
        password: login password for inline mode (use this OR key_filename).
        key_filename: path to a private key file for inline mode.
        passphrase: passphrase for the private key, if any.
        proxy_jump: optional jump/bastion host to route through. In config mode this is a
            server name from tools_config/ssh_config.py; in inline mode it may also be a server name.

    Returns:
        A string starting with 【已在服务器真实执行】 plus stdout/stderr and exit status.
        An error string if the command was not executed.
    """
    err = _check_paramiko()
    if err:
        return err
    cmd = (command or "").strip()
    if not cmd:
        return "命令为空，未执行。"

    hit = _is_dangerous(cmd)
    if hit:
        return f"出于安全考虑，拒绝执行疑似破坏性命令（命中规则: {hit}）: {cmd}"

    profile, perr = _resolve_profile(
        server, host, port, username, password, key_filename, passphrase, proxy_jump
    )
    if profile is None:
        return perr

    target = f"{profile.get('username')}@{profile['host']}:{profile.get('port', 22)}"
    client = None
    hops: list = []
    try:
        client, hops = _connect(profile)
        _stdin, stdout, stderr = client.exec_command(
            cmd, timeout=ssh_config.SSH_COMMAND_TIMEOUT
        )
        out = stdout.read().decode("utf-8", errors="replace")
        errout = stderr.read().decode("utf-8", errors="replace")
        exit_code = stdout.channel.recv_exit_status()
    except paramiko.AuthenticationException:
        return f"认证失败（账号/密码/私钥错误）: {target}"
    except (paramiko.SSHException, socket.timeout, socket.error, OSError) as e:
        return f"连接或执行出错 ({target}): {type(e).__name__}: {e}"
    except Exception as e:  # noqa: BLE001 - 兜底把异常回报给模型
        return f"执行命令时出错 ({target}): {type(e).__name__}: {e}"
    finally:
        _close_all(client, hops)

    parts = [
        "【已在服务器真实执行】",
        f"服务器: {target}",
        f"命令: {cmd}",
        f"退出码: {exit_code}",
    ]
    if out.strip():
        parts.append("[标准输出]\n" + out.rstrip())
    if errout.strip():
        parts.append("[标准错误]\n" + errout.rstrip())
    if exit_code != 0:
        parts.append("注意: 退出码非 0，不要向用户宣称操作成功，应如实说明失败原因或再验证。")
    return _truncate("\n".join(parts))


@tool
def upload_to_server(
    local_path: str,
    remote_path: str,
    server: str = "",
    host: str = "",
    port: int = 22,
    username: str = "",
    password: str = "",
    key_filename: str = "",
    passphrase: str = "",
    proxy_jump: str = "",
) -> str:
    """Upload a local file to a remote Linux server via SFTP.

    CRITICAL: You must call this tool to actually upload; do not claim upload success
    without its return value. Prefer verifying with run_ssh_command (e.g. ls/stat) after.

    Target selection works exactly like run_ssh_command: use config mode (pass `server`
    or leave empty for the default) OR inline mode (pass `host`/`username`/`password` or
    `key_filename` yourself, which bypasses the config).

    Args:
        local_path: path of the file on THIS machine to upload.
        remote_path: destination absolute path on the remote server.
        server: server name from tools_config/ssh_config.py; empty = default server. Ignored if `host` set.
        host: remote host/IP for inline mode (bypasses config when set).
        port: SSH port for inline mode (default 22).
        username: login user for inline mode.
        password: password for inline mode (use this OR key_filename).
        key_filename: private key path for inline mode.
        passphrase: passphrase for the private key, if any.
        proxy_jump: optional jump/bastion server name to route through.
    """
    err = _check_paramiko()
    if err:
        return err
    profile, perr = _resolve_profile(
        server, host, port, username, password, key_filename, passphrase, proxy_jump
    )
    if profile is None:
        return perr
    target = f"{profile.get('username')}@{profile['host']}"
    client = None
    hops: list = []
    try:
        client, hops = _connect(profile)
        sftp = client.open_sftp()
        sftp.put(local_path, remote_path)
        sftp.close()
    except FileNotFoundError:
        return f"本地文件不存在: {local_path}"
    except Exception as e:  # noqa: BLE001
        return f"上传失败 ({target}): {type(e).__name__}: {e}"
    finally:
        _close_all(client, hops)
    return f"【已在服务器真实执行】已上传 {local_path} -> {target}:{remote_path}"


@tool
def download_from_server(
    remote_path: str,
    local_path: str,
    server: str = "",
    host: str = "",
    port: int = 22,
    username: str = "",
    password: str = "",
    key_filename: str = "",
    passphrase: str = "",
    proxy_jump: str = "",
) -> str:
    """Download a file from a remote Linux server to this machine via SFTP.

    Target selection works exactly like run_ssh_command: use config mode (pass `server`
    or leave empty for the default) OR inline mode (pass `host`/`username`/`password` or
    `key_filename` yourself, which bypasses the config).

    Args:
        remote_path: absolute path of the file on the remote server.
        local_path: destination path on THIS machine.
        server: server name from tools_config/ssh_config.py; empty = default server. Ignored if `host` set.
        host: remote host/IP for inline mode (bypasses config when set).
        port: SSH port for inline mode (default 22).
        username: login user for inline mode.
        password: password for inline mode (use this OR key_filename).
        key_filename: private key path for inline mode.
        passphrase: passphrase for the private key, if any.
        proxy_jump: optional jump/bastion server name to route through.
    """
    err = _check_paramiko()
    if err:
        return err
    profile, perr = _resolve_profile(
        server, host, port, username, password, key_filename, passphrase, proxy_jump
    )
    if profile is None:
        return perr
    target = f"{profile.get('username')}@{profile['host']}"
    client = None
    hops: list = []
    try:
        client, hops = _connect(profile)
        sftp = client.open_sftp()
        sftp.get(remote_path, local_path)
        sftp.close()
    except Exception as e:  # noqa: BLE001
        return f"下载失败 ({target}): {type(e).__name__}: {e}"
    finally:
        _close_all(client, hops)
    return f"【已在服务器真实执行】已下载 {target}:{remote_path} -> {local_path}"


TOOLS = [list_ssh_servers, run_ssh_command, upload_to_server, download_from_server]

# load_tools 据此自动 uv add：(import 名, uv 包名)；可放文件末尾
TOOL_DEPS = [
    ("paramiko", "paramiko"),
]

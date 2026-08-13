"""Linux 服务器 SSH 操作工具（tools/linux_ssh.py）的专用配置。

路径：tools_config/ssh_config.py

这里集中管理：
1. 可连接的服务器清单（SSH_SERVERS）—— 主机、端口、账号、认证方式
2. 默认服务器（DEFAULT_SERVER）
3. 安全与性能限制（超时、输出上限、破坏性命令黑名单、主机密钥策略）

认证方式支持两种，二选一（同时填则优先用私钥）：
- 密码认证：填 "password"
- 私钥认证：填 "key_filename"（私钥文件路径），有口令再填 "passphrase"

⚠️ 安全建议：不要把明文密码/私钥口令直接写死在本文件里。
推荐把敏感值放到环境变量或 .env，然后在下面用 "env:变量名" 的写法引用，
运行时会自动从环境变量解析。例如：
    "password": "env:PROD_SSH_PASSWORD"
    "passphrase": "env:PROD_KEY_PASSPHRASE"

跳板机 / 堡垒机中转（ProxyJump）：
如果某台服务器必须先登录另一台服务器才能访问，就在它的配置里加上
    "proxy_jump": "跳板机的服务器名"
其中 "跳板机的服务器名" 也必须是 SSH_SERVERS 里的一个 key（先把跳板机本身配好）。
支持多级中转，写成列表按顺序跳，例如 "proxy_jump": ["gateway", "bastion"]。
"""

from __future__ import annotations

import os

from dotenv import load_dotenv

load_dotenv()


def resolve_secret(value: str | None) -> str | None:
    """解析配置值：以 "env:" 开头的从环境变量读取，否则原样返回。"""
    if not value:
        return None
    if value.startswith("env:"):
        return os.getenv(value[4:].strip())
    return value


# ---------------------------------------------------------------------------
# 服务器清单（示例，请改成你自己的机器；不要提交真实 IP / 账号 / 密钥）
# ---------------------------------------------------------------------------
_DEFAULT_KEY = os.path.expanduser(r"~/.ssh/id_ed25519")

SSH_SERVERS: dict[str, dict] = {
    # 示例 1：密码认证（建议用 env: 引用 .env，不要写明文）
    "example": {
        "host": "127.0.0.1",
        "port": 22,
        "username": "user",
        "password": "env:EXAMPLE_SSH_PASSWORD",
        "key_filename": "",
        "passphrase": "",
        "description": "示例服务器（请替换为真实配置）",
    },
    # 示例 2：私钥认证
    # "prod": {
    #     "host": "10.0.0.5",
    #     "port": 22,
    #     "username": "ubuntu",
    #     "password": "",
    #     "key_filename": r"C:\Users\me\.ssh\id_rsa",
    #     "passphrase": "env:PROD_KEY_PASSPHRASE",
    #     "description": "生产环境 Web 服务器",
    # },
    # 示例 3：经跳板机访问内网
    # "bastion": {
    #     "host": "1.2.3.4",
    #     "port": 22,
    #     "username": "jump",
    #     "password": "env:BASTION_SSH_PASSWORD",
    #     "key_filename": "",
    #     "passphrase": "",
    #     "description": "对外跳板机",
    # },
    # "inner": {
    #     "host": "10.0.0.9",
    #     "port": 22,
    #     "username": "root",
    #     "password": "env:INNER_SSH_PASSWORD",
    #     "key_filename": "",
    #     "passphrase": "",
    #     "proxy_jump": "bastion",
    #     "description": "内网服务器（经 bastion 中转）",
    # },
}

# 未显式指定服务器名时使用的默认服务器（需是 SSH_SERVERS 中的 key）
DEFAULT_SERVER = "example"

# ---------------------------------------------------------------------------
# 安全 / 性能限制
# ---------------------------------------------------------------------------
SSH_CONNECT_TIMEOUT = 15
SSH_COMMAND_TIMEOUT = 30
SSH_MAX_OUTPUT_CHARS = 8000

# True = AutoAddPolicy（方便）；False = 只信任 known_hosts（更安全）
SSH_AUTO_ADD_HOST_KEY = True

SSH_DANGEROUS_PATTERNS = (
    r"\brm\s+-[a-z]*r[a-z]*\s+/(?:\s|$)",
    r"\brm\s+-[a-z]*r[a-z]*\s+/\*",
    r"\bmkfs(\.\w+)?\b",
    r"\bdd\b.*\bof=/dev/",
    r">\s*/dev/sd[a-z]",
    r"\bshutdown\b",
    r"\breboot\b",
    r"\bhalt\b",
    r"\bpoweroff\b",
    r"\binit\s+0\b",
    r":\(\)\s*\{\s*:\|:&\s*\}\s*;",
    r"\bchmod\s+-R\s+000\s+/",
    r"\b>\s*/etc/passwd\b",
)

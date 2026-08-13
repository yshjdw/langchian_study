# LangChain Study — Desktop LLM Agent

Storing my programs about langchain. I'm just a beginner.

基于 **LangChain / LangGraph 风格工具调用**、**PySide6 桌面 UI** 的个人 Agent 练习项目：多模型切换、可热重载的 `tools/`、SQLite 会话存档。

---

## 目录

1. [快速开始](#快速开始)
2. [项目结构](#项目结构)
3. [配置 `.env`（密钥与模型名）](#1-配置-env密钥与模型名)
4. [配置 `config.py`（平台 / 能力开关）](#2-配置-configpy平台--能力开关)
5. [写一个 Tool](#3-写一个-tool)
6. [工具专用配置 `tools_config/`](#4-工具专用配置-tools_config)
7. [已有工具一览](#已有工具一览)
8. [安全说明](#安全说明)

---

## 快速开始

前提：**Python ≥ 3.13**，已安装 [uv](https://github.com/astral-sh/uv)。

```bash
cp .env.example .env   # Windows: copy .env.example .env
# 编辑 .env，填入至少一个平台的 API Key 与模型名

uv sync
uv run python main.py
```

改完 `tools/*.py` 后，可在 UI 点 **Reload Tools**，无需重启整个程序。

---

## 项目结构

```text
main.py                 # 入口：启动 PySide6 窗口
ui_mainwindow.py        # 主窗口逻辑（模型下拉、联网/思考勾选、流式输出）
mainwindow.ui           # Qt Designer 界面
llm_agent.py            # AI_class / Agent_class：建模型、挂工具、invoke/stream
load_tools.py           # 扫描 tools/，读 TOOLS / TOOL_DEPS，缺依赖时 uv add
config.py               # 平台列表、能力开关、思考/联网参数（不含密钥）
context_db.py           # 历史对话 & 存档（SQLite，默认 data/llm_agent_ctx.db）
tools/                  # 每个 .py 一个（或一组）@tool
tools_config/           # SSH / PyMOL / Android 等工具侧配置
.env.example            # 环境变量模板（复制为 .env）
```

密钥只放 `.env`；`config.py` 只写「用哪个 ENV 名、哪些能力开关」。

---

## 1. 配置 `.env`（密钥与模型名）

复制模板后按需填写（不必四个平台都配齐）：

| 前缀 / 变量 | 对应平台（`config.enable_ai` 里的 key） |
|-------------|----------------------------------------|
| `DEEPSEEK_API_KEY` / `DEEPSEEK_BURL` / `DEEPSEEK_MODEL*` | `deepseek` |
| `OPENAI_API_KEY` / `OPENAI_BURL` / `OPENAI_MODEL_*` | `openai` |
| `API_KEY` / `BURL` / `MODEL` / `KIMI_MODEL*` | `bailian_platform`（阿里云百炼兼容接口） |
| `KIMI_OFFICIAL_*` | `kimi`（Moonshot 官方） |

规则：

- **Key / Base URL / 模型 ID** 都从 `.env` 读，不要写进 `config.py` 或提交到 Git。
- `config.ai_env_relation` 里的 `BMODEL` 列表顺序，必须与 `ai_model_count`、以及 UI 下拉框顺序一致；改模型数量时三处一起改。
- DeepSeek 调用名一般是 `deepseek-v4-pro` / `deepseek-v4-flash`（不要写成带日期的 snapshot id）。

示例片段见仓库根目录 `.env.example`。

---

## 2. 配置 `config.py`（平台 / 能力开关）

`config.py` 控制「界面上有哪些平台、每个平台几个模型、联网/思考/传图能不能开、请求体怎么拼」。下面按块说明。

### 2.1 平台与模型列表

```python
enable_ai = ["deepseek", "openai", "bailian_platform", "kimi"]
enable_ai_text = ["deepseek", "ChatGPT", "百炼平台", "Kimi官方"]  # UI 显示名，与上一行一一对应

ai_model_count = {
    "deepseek": 2,
    "openai": 3,
    # ...
}

ai_env_relation = {
    "deepseek": {
        "BAPI_KEY": "DEEPSEEK_API_KEY",   # → os.getenv(...)
        "BURL": "DEEPSEEK_BURL",
        "BMODEL": ["DEEPSEEK_MODEL", "DEEPSEEK_MODEL_FLASH"],  # 下标 0..n-1
    },
    # ...
}
```

新增一个平台时需要：

1. 在 `.env` / `.env.example` 增加 Key、URL、模型变量；
2. 在 `enable_ai` / `enable_ai_text` / `ai_model_count` / `ai_env_relation` 各加一项；
3. 视情况补 `thinking_keyword`、`web_search_on_keyword`、`ban_web` 等。

### 2.2 匹配写法（平台 / 平台-模型 / 模型名）

很多列表用同一套「命中规则」，例如 `ban_web`、`ban_thinking`、`vision_models`、`default_website`、`default_vision`：

| 写法 | 含义 | 例子 |
|------|------|------|
| `"openai"` | 整个平台 | 该平台下所有模型 |
| `"openai-gpt-5.5"` | 平台 + 模型 | 仅该组合 |
| `"gpt-5.5"` | 仅模型名 | 与下拉框里的**实际模型值**一致（即 `.env` 里的值） |
| `"bailian_platform-KIMI_MODEL"` | 平台 + **ENV 名** | 会解析成该 ENV 对应的模型值 |

### 2.3 联网与思考：禁用 / 平替 / 请求参数

```python
ban_web = ["deepseek", "kimi"]          # 这些平台 UI 禁用「联网」勾选
ban_thinking = ["kimi-k2.7-code", ...]  # 这些模型禁用「关思考」（官方不允许关）

# 当前模型不能联网时，工具侧用 build_web_search_ai() 会从这里随机挑一个平替
default_website = ["bailian_platform-KIMI_MODEL"]

vision_models = ["openai", "bailian_platform-qwen3.7-plus", "kimi-k2.6", "kimi-k3"]
default_vision = ["bailian_platform-qwen3.7-plus", "kimi-k2.6"]
```

思考 / 联网开启与关闭时真正发给 API 的参数在：

- `thinking_keyword` / `thinking_off_keyword`
- `web_search_on_keyword` / `web_search_off_keyword`

结构统一为：

```python
"某平台": {
    "divide_by_model": False,   # True 时按模型名分子配置，未命中用 default
    "mode": "extra_body",       # 仅联网：extra_body | tool（见下）
    "extra_body": {...},        # 进 ChatOpenAI 的 extra_body
    "chat_kwargs": {...},       # 进 ChatOpenAI 构造参数
}
```

联网 `mode`：

- `"extra_body"`：兼容接口里加 `enable_search`（百炼等）。
- `"tool"`：把托管工具（如 OpenAI `web_search`）挂到 Responses API 的 tools 上。

改某一家的思考力度，通常只改对应平台下的 `reasoning_effort` 或 `extra_body`，不必动 `llm_agent.py`。

### 2.4 其它路径

```python
tools_dir = "tools"
context_db_path = "data/llm_agent_ctx.db"   # 本地会话库，已 gitignore
```

---

## 3. 写一个 Tool

### 3.1 约定（必须遵守）

把文件放在 `tools/` 下（例如 `tools/my_tool.py`）。`load_tools.py` 会：

1. `import tools.<模块名>`；
2. 若声明了 `TOOL_DEPS` 且缺包，自动执行 `uv add`，然后 `reload` 模块；
3. 收集模块末尾的 `TOOLS` 列表，交给 Agent。

每个模块**至少**导出：

```python
TOOLS = [your_tool, ...]      # list[@tool 装饰过的函数]
TOOL_DEPS = []                # 或见下文依赖声明
```

### 3.2 最小示例

```python
# tools/hello_tool.py
from langchain_core.tools import tool


@tool
def say_hello(name: str) -> str:
    """向某人打招呼。

    Args:
        name: 要打招呼的名字
    """
    return f"Hello, {name}!"


TOOLS = [say_hello]
TOOL_DEPS = []
```

要点：

- 用 `@tool`（`langchain_core.tools.tool`）。
- **函数 docstring 会进模型的 tool schema**，写清楚做什么、每个参数什么意思；模型靠这段决定何时调用。
- 参数尽量用明确类型（`str` / `int` / `bool`）；可选参数给默认值。
- 返回值建议是 **字符串**（或能被清晰转成字符串的结果），方便 Agent 继续推理。

保存后点 UI 的 **Reload Tools**，或重启 `main.py`。

### 3.3 声明额外依赖 `TOOL_DEPS`

若工具需要项目里还没有的第三方库：

```python
TOOL_DEPS = [
    ("paramiko", "paramiko"),   # (import 名, uv/pip 包名)
]
# 也支持简写: TOOL_DEPS = ["paramiko"]
# 或 dict: {"import": "docx", "package": "python-docx"}
```

首次加载时若 `importlib` 找不到对应 import，会自动 `uv add <包名>`。失败时仍会继续加载，但该工具可能不可用——看终端里的 `[load_tools]` 日志。

### 3.4 在工具里再调 AI（联网 / 视觉）

不要自己手写「当前平台能不能联网」的分支，用公共工厂：

```python
from llm_agent import build_web_search_ai, build_vision_ai, AI_class

@tool
def my_search(query: str) -> str:
    """用带联网能力的子 Agent 查资料。"""
    ai = build_web_search_ai(show_result=False)
    # 当前模型在 ban_web 里时，会自动换 default_website 里的平替
    return ai.user_chat(query, mode="stream")
```

- `build_web_search_ai()`：需要搜索时用（见 `tools/online_search.py`）。
- `build_vision_ai()`：需要把图片交给模型时用。
- 直接 `AI_class(...)` 也可以，但要自己处理平台差异。

### 3.5 读取工具专用配置

SSH 等复杂工具把主机清单放在 `tools_config/`，在 tool 里 `import tools_config.ssh_config as ssh_config`，用 `ssh_config.SSH_SERVERS` / `resolve_secret(...)`。敏感值用 `"env:VAR_NAME"`，不要写死密码。

### 3.6 禁用某个工具

从该模块的 `TOOLS` 列表里拿掉，或把整个 `.py` 移出 `tools/`（或改名非 `.py`），再 Reload。

---

## 4. 工具专用配置 `tools_config/`

| 文件 | 用途 |
|------|------|
| `ssh_config.py` | `linux_ssh` / 大文件下载：服务器列表、超时、危险命令黑名单、ProxyJump |
| `pymol_config.py` | PyMOL 可执行路径等 |
| `android/` | 安卓 APK 构建相关 env / 配置 |

### SSH 配置要点

仓库里的 `ssh_config.py` 只有 **占位示例**（`127.0.0.1` 等）。请改成自己的机器，且：

```python
SSH_SERVERS = {
    "myserver": {
        "host": "10.0.0.5",
        "port": 22,
        "username": "ubuntu",
        "password": "env:MY_SSH_PASSWORD",   # 推荐：值放 .env
        "key_filename": "",                  # 或私钥路径；与 password 二选一，优先 key
        "passphrase": "env:MY_KEY_PASSPHRASE",
        "description": "说明文字，给 list_ssh_servers 用",
        # "proxy_jump": "bastion",           # 可选：跳板机名（也必须在 SSH_SERVERS 里）
    },
}
DEFAULT_SERVER = "myserver"
```

不要把真实 IP / 账号 / 密码提交到 Git（本仓库 `.gitignore` 已忽略 `.env`、`*.bak` 等）。

---

## 已有工具一览

| 模块 | 大致能力 |
|------|----------|
| `math_tools` | 加减乘 |
| `weather` / `online_search` | 经子 AI 查天气 / 联网检索 |
| `local_file_search` | 本地找文件、搜内容、读文件 |
| `linux_ssh` | 列服务器、远程命令、上传下载 |
| `download_large_file` | 大文件 SFTP 下载 |
| `run_powershell` | 本机 PowerShell |
| `read_pdf` / `read_doc` / `read_ppt` / `read_table` | 读文档与表格 |
| `write_doc` / `write_code_files` | 写 docx / 代码文件 |
| `coding` / `command_generator` | 编译辅助、生成 bash |
| `pymol_structure` | PyMOL 结构处理 |
| `android_apk` | Android APK 构建相关 |
| `split` | 简单文本切分 |

具体参数以各文件里 `@tool` 的 docstring 为准。

---

## 安全说明

- **不要提交** `.env`、`data/` 聊天库、真实 `ssh_config` 主机清单。
- Agent 可以执行本机 / 远程命令：远程侧有简单危险命令黑名单，仍请人工复核。
- 传图前确认模型在 `vision_models` 白名单内，否则 UI 会禁用加图，避免接口 400。

---

## License / status

Learning project. Docs and APIs may change as I experiment.

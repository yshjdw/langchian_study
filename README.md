# LangChain Study — Desktop LLM Agent

Storing my programs about langchain. I'm just a beginner.

A personal desktop agent built with **LangChain / LangGraph-style tooling**, **PySide6 UI**, and a set of local/remote tools (files, SSH, docs, search, etc.).

## Features

- Multi-provider chat: DeepSeek / OpenAI / DashScope (百炼) / Kimi
- Tool-calling agent (`create_agent`) with reloadable tools under `tools/`
- Conversation history + saved context archives (SQLite)
- Optional streaming, thinking mode, web search (provider-dependent)
- SSH / SFTP helpers, document readers, local file search, PowerShell fallback, and more

## Project layout

```text
main.py                 # App entry (PySide6)
ui_mainwindow.py        # Main window logic
mainwindow.ui           # Qt Designer UI
llm_agent.py            # Agent / model wiring
load_tools.py           # Auto-discover tools + optional uv deps
config.py               # Provider / feature switches (no secrets)
context_db.py           # History & store contexts (SQLite)
tools/                  # @tool modules
tools_config/           # Tool-specific configs (SSH, PyMOL, …)
.env.example            # Copy to .env and fill your keys
```

## Quick start

1. **Python** ≥ 3.13, install [uv](https://github.com/astral-sh/uv).
2. Copy env template and fill keys:

```bash
cp .env.example .env
```

3. Install & run:

```bash
uv sync
uv run python main.py
```

4. (Optional) Edit `tools_config/ssh_config.py` with **your own** hosts. The repo only ships placeholder examples — do not commit real IPs, usernames, or passwords.

## Configuration notes

| File | Purpose |
|------|---------|
| `.env` | API keys & model names (gitignored) |
| `config.py` | Which providers/models appear in the UI, thinking/web/vision flags |
| `tools_config/ssh_config.py` | SSH server list for remote tools |

## Safety

- Never commit `.env`, chat databases under `data/`, or personal SSH inventories.
- Destructive remote/local shell patterns are blocked by simple denylist patterns in the tools — still review commands before trusting an agent.

## License / status

Learning project. Expect incomplete docs and frequent experiments.

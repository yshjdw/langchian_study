# 仍被业务代码使用
tools_dir = "tools"
context_db_path = "data/llm_agent_ctx.db"

# UI / Agent 可选的平台关键字（需与 ai_model、ai_env_relation 的 key 一致）
enable_ai = ["deepseek", "openai", "bailian_platform","kimi"]
enable_ai_text = ["deepseek", "ChatGPT", "百炼平台", "Kimi官方"]

# 各平台可选模型（展示名；实际值优先从 ENV 读取）
ai_model_count = {
    "deepseek": 2,
    "openai": 3,
    "bailian_platform": 3,
    "kimi": 4,
}

# 平台 → ENV 变量名：BAPI_KEY / BURL / BMODEL（与 ai_model 列表下标对应）
ai_env_relation = {
    "deepseek": {
        "BAPI_KEY": "DEEPSEEK_API_KEY",
        "BURL": "DEEPSEEK_BURL",
        # Pro + Flash。官网后台已升到 Pro-0813 / Flash-0731，调用名仍是：
        # deepseek-v4-pro / deepseek-v4-flash（不要写成带日期的 snapshot id）
        "BMODEL": ["DEEPSEEK_MODEL", "DEEPSEEK_MODEL_FLASH"],
    },
    "openai": {
        "BAPI_KEY": "OPENAI_API_KEY",
        "BURL": "OPENAI_BURL",
        "BMODEL": ["OPENAI_MODEL_1", "OPENAI_MODEL_2", "OPENAI_MODEL_3"],
    },
    "bailian_platform": {
        "BAPI_KEY": "API_KEY",
        "BURL": "BURL",
        "BMODEL": ["MODEL", "KIMI_MODEL_V2_6", "KIMI_MODEL"],
    },
    "kimi": {
        "BAPI_KEY": "KIMI_OFFICIAL_API_KEY",
        "BURL": "KIMI_OFFICIAL_BURL",
        # 顺序：旗舰通用 → 多模态通用 → 编程 → 编程高速（与 .env 变量名对应）
        "BMODEL": [
            "KIMI_OFFICIAL_MODEL_k3",
            "KIMI_OFFICIAL_MODEL_k2_6",
            "KIMI_OFFICIAL_MODEL_k2_7_CODING",
            "KIMI_OFFICIAL_MODEL_k2_7_CODING_HIGHSPEED",
        ],
    },
}

# 不支持联网：可写平台 / 平台-模型 / 模型名。例: "openai" 或 "openai-gpt-5.5" 或 "gpt-5.5"
# 说明：openai 走 Responses API 的原生 web_search 工具（见 web_search_on_keyword），
# 故不再禁用；deepseek 官方接口不支持兼容态 enable_search，保持禁用。
# kimi 联网需 Formula API（moonshot/web-search:latest），尚未接入 agent，暂禁用 UI 联网勾选
ban_web = ["deepseek", "kimi"]
# 不支持深度思考：写法同上；留空表示各平台按 thinking_keyword 走
# kimi-k2.7 系列始终开启思考，无法关闭（官方不允许传 thinking.disabled）
ban_thinking = ["kimi-k2.7-code", "kimi-k2.7-code-highspeed"]
# 当前 AI 不支持联网时的「联网平替」候选池（多个则随机挑一个）。
# 写法：单独平台 "bailian_platform"，或指定平台+模型 "bailian_platform-KIMI_MODEL"
# （模型名可写 BMODEL 的 ENV 名，或该 ENV 对应的实际模型值）
default_website = ["bailian_platform-KIMI_MODEL"]

# 支持传图（多模态视觉输入）的「白名单」：只有列在这里的平台/模型才允许把图片发给模型。
# 写法同 default_website —— 平台 "openai" / 平台-模型 "bailian_platform-qwen3.7-plus" /
# 模型名 "gpt-5.5"（模型名要与下拉框里显示的实际模型值一致，即 .env 里的值）。
# 未列出的（如 deepseek 纯文本模型）会被判定为不支持传图，UI 会禁用加图按钮/拖拽，
# 避免出现 400 unknown variant image_url。
# ⚠️ 请按你的真实情况增删：确认支持视觉的才放进来，否则发图仍会 400。
vision_models = ["openai", "bailian_platform-qwen3.7-plus", "kimi-k2.6", "kimi-k3"]
# 当前模型不支持传图时的「视觉平替」候选池（多个则随机挑一个），供需要传图的工具
# 通过 build_vision_ai() 使用。写法同上；留空则不做平替。
default_vision = ["bailian_platform-qwen3.7-plus", "kimi-k2.6"]

# 开启深度思考时参数（三级：平台 → divide_by_model → 配置）
# divide_by_model=False：该平台共用 extra_body / chat_kwargs
# divide_by_model=True：按模型名分别配置，未命中时用 default
# OpenAI + Agent 工具调用在 llm_agent 内会改为 Responses API（见 uses_agent_tools）
thinking_keyword = {
    "deepseek": {
        "divide_by_model": False,
        "extra_body": {"thinking": {"type": "enabled"}},
        "chat_kwargs": {"reasoning_effort": "medium"},
    },
    "openai": {
        "divide_by_model": True,
        "default": {
            "extra_body": {},
            "chat_kwargs": {"reasoning_effort": "medium"},
        },
        # 按 ENV 里实际模型名填写，例如：
        # "gpt-5.5": {
        #     "extra_body": {},
        #     "chat_kwargs": {"reasoning_effort": "high"},
        # },
    },
    "bailian_platform": {
        "divide_by_model": False,
        "extra_body": {"enable_thinking": True},
        "chat_kwargs": {},
    },
    "kimi": {
        "divide_by_model": True,
        "default": {
            "extra_body": {},
            "chat_kwargs": {"reasoning_effort": "high"},
        },
        # K3：始终思考，用 reasoning_effort 调力度（low/high/max），不可彻底关闭
        "kimi-k3": {
            "extra_body": {},
            "chat_kwargs": {"reasoning_effort": "high"},
        },
        # K2.6：默认已开启思考；显式 enabled + keep 便于多轮保留 reasoning_content
        "kimi-k2.6": {
            "extra_body": {"thinking": {"type": "enabled", "keep": "all"}},
            "chat_kwargs": {},
        },
        # K2.7 Code：始终思考，勿传 thinking 参数（见 ban_thinking）
        "kimi-k2.7-code": {
            "extra_body": {},
            "chat_kwargs": {},
        },
        "kimi-k2.7-code-highspeed": {
            "extra_body": {},
            "chat_kwargs": {},
        },
    },
}

# 关闭思考时显式下发（结构同上）
thinking_off_keyword = {
    "deepseek": {
        "divide_by_model": False,
        "extra_body": {"thinking": {"type": "disabled"}},
        "chat_kwargs": {},
    },
    "openai": {
        "divide_by_model": False,
        "extra_body": {},
        "chat_kwargs": {"reasoning_effort": "none"},
    },
    "bailian_platform": {
        "divide_by_model": False,
        "extra_body": {"enable_thinking": False},
        "chat_kwargs": {},
    },
    "kimi": {
        "divide_by_model": True,
        "default": {
            "extra_body": {"thinking": {"type": "disabled"}},
            "chat_kwargs": {"reasoning_effort": "low"},
        },
        # K3 无法关思考：关闭勾选时降为最低 reasoning_effort
        "kimi-k3": {
            "extra_body": {},
            "chat_kwargs": {"reasoning_effort": "low"},
        },
        "kimi-k2.6": {
            "extra_body": {"thinking": {"type": "disabled"}},
            "chat_kwargs": {},
        },
    },
}

# 开启联网时参数（结构同 thinking_keyword：平台 → divide_by_model → extra_body/chat_kwargs）
# 每个平台用 "mode" 声明联网机制，llm_agent 据此决定如何生效，无需在代码里判断平台：
#   - "extra_body"：兼容态联网（deepseek / 百炼），只需在请求体加 enable_search 参数
#   - "tool"      ：托管工具联网（openai Responses API），需 use_responses_api，并把
#                   "tool" 里声明的托管工具挂到请求的 tools 数组（agent 与工具侧通用）
web_search_on_keyword = {
    "deepseek": {
        "divide_by_model": False,
        "mode": "extra_body",
        "extra_body": {"enable_search": True},
        "chat_kwargs": {},
    },
    "openai": {
        "divide_by_model": False,
        "mode": "tool",
        "tool": {"type": "web_search"},
        "extra_body": {},
        "chat_kwargs": {"use_responses_api": True},
    },
    "bailian_platform": {
        "divide_by_model": False,
        "mode": "extra_body",
        "extra_body": {"enable_search": True},
        "chat_kwargs": {},
    },
    # Kimi 联网走 Formula（moonshot/web-search:latest），需自定义工具拉 tools + 调 fibers；
    # 当前 llm_agent 未接入，见 ban_web 中 kimi。接入后可改为 mode="formula" 并实现对应工具。
    # "kimi": {
    #     "divide_by_model": False,
    #     "mode": "formula",
    #     "formula_uri": "moonshot/web-search:latest",
    #     "extra_body": {},
    #     "chat_kwargs": {},
    # },
}

# 关闭联网时显式下发（结构同上）
web_search_off_keyword = {
    "deepseek": {
        "divide_by_model": False,
        "extra_body": {"enable_search": False},
        "chat_kwargs": {},
    },
    "openai": {
        "divide_by_model": False,
        "extra_body": {},
        "chat_kwargs": {},
    },
    "bailian_platform": {
        "divide_by_model": False,
        "extra_body": {"enable_search": False},
        "chat_kwargs": {},
    },
    "kimi": {
        "divide_by_model": False,
        "extra_body": {},
        "chat_kwargs": {},
    },
}

# 仅 migrate_json_to_sqlite.py 用（导入旧 JSON 的源目录）
temp_context_dir = "temp_context_json"
store_context_dir = "store_context"

# 工具专用配置（SSH / PyMOL 等）见 tools_config/

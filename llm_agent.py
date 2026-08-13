from dotenv import load_dotenv
import os
from langchain_openai import ChatOpenAI
from langchain_core.load import dumps, loads
from langchain_core.messages import SystemMessage, HumanMessage, AIMessage
from langchain.agents import create_agent
from load_tools import load_tools
import base64, mimetypes
from context_db import (
    context_id_from_path,
    get_db_path,
    load_store_context as db_load_store_context,
    load_temp_context,
    save_store_context as db_save_store_context,
    save_temp_context,
)
import random
import uuid
from datetime import datetime
import config as app_config


# Agent 系统提示：真实调工具 + 专用优先；不罗列具体 tool 名（新工具靠自身 description 自说明）
AGENT_SYSTEM_PROMPT = """You are a helpful agent assistant with tools.

Critical rules about tools (MUST follow):
1. Tool selection: always pick the most specific tool whose description matches the task.
   Only use a generic / catch-all tool (e.g. a raw shell) when no specialized tool fits.
   Do not reinvent with a generic tool what a specialized tool already covers.
2. For ANY real-world side effect — remote servers, local files, shell, rendering, uploads/downloads,
   installs, edits, service changes — you MUST call a tool. Never claim you already did it without a tool result.
3. Saying "已完成 / done / I have created the file" without a prior tool return is FORBIDDEN.
   If you have not received tool output, the action did NOT happen.
4. After a mutating action (create/edit/delete/install/restart/upload/…), verify with an appropriate
   tool when possible, then report success only by citing that verification — do not invent output.
5. If a tool fails or returns an error, report the error honestly; do not pretend success.
6. Prefer calling tools early; do not write long plans that replace actual tool use.
"""

# 「Tools 优先」开启时追加到 system prompt（不改 tool_choice：thinking 模式会 400）
TOOLS_PREFER_ADDENDUM = """

TOOLS-FIRST MODE (enabled by user) — MUST follow:
- For this turn, you MUST call at least one relevant tool BEFORE any final answer.
- Never answer from imagination when a tool can verify, fetch, or execute.
- After tool results arrive, write the final answer based only on those results.
- If unsure which tool, pick the closest one and call it first; do not skip tools.
"""

# 拼进本轮用户消息（仅发给模型的临时副本，不写入历史）的短提醒
TOOLS_PREFER_USER_NUDGE = (
    "\n\n[Tools-first] Please call at least one relevant tool before answering."
)

# 是否启用 Tools 优先（UI 勾选）
_tools_prefer = {"enabled": False}


def set_tools_prefer(enabled: bool) -> None:
    _tools_prefer["enabled"] = bool(enabled)


def get_tools_prefer() -> bool:
    return bool(_tools_prefer["enabled"])


def _append_text_to_content(content, extra: str):
    """给 HumanMessage.content（str 或多模态 list）追加一段纯文本。"""
    if not extra:
        return content
    if isinstance(content, str):
        return content + extra
    if isinstance(content, list):
        blocks = list(content)
        blocks.append({"type": "text", "text": extra.lstrip("\n")})
        return blocks
    return content


def _with_tools_prefer_nudge(messages):
    """Tools 优先时：复制消息列表，仅给最后一条 human 追加提醒（不污染已保存历史）。"""
    if not get_tools_prefer() or not messages:
        return messages
    out = list(messages)
    last = out[-1]
    if getattr(last, "type", None) != "human":
        return messages
    out[-1] = HumanMessage(content=_append_text_to_content(last.content, TOOLS_PREFER_USER_NUDGE))
    return out


class ToolStatusEvent:
    """流式过程中的工具状态（仅给 UI 展示，不写入最终 AIMessage 正文）。"""

    __slots__ = ("text",)

    def __init__(self, text: str):
        self.text = text


def list_ai_providers():
    """UI：可用平台关键字。"""
    return [p for p in app_config.enable_ai if p in app_config.ai_env_relation]


def _model_env_names(provider):
    """按 ai_model_count 截取该平台的 BMODEL ENV 名列表。"""
    relation = app_config.ai_env_relation[provider]
    names = relation["BMODEL"]
    count = app_config.ai_model_count.get(provider, len(names))
    return names[:count]


def list_ai_models(provider):
    """UI：从 ENV 读取某平台可选模型实际值。"""
    load_dotenv()
    result = []
    for env_name in _model_env_names(provider):
        value = os.getenv(env_name)
        if value:
            result.append(value.strip().strip('"').strip("'"))
    return result


# 记录「当前正在使用的 agent」选中的平台/模型，供工具（如 online_search）读取，
# 以便工具默认复用当前 AI，而不是硬编码某个平台。
_active_selection = {"provider": None, "model": None}


def set_active_selection(provider, model):
    _active_selection["provider"] = provider
    _active_selection["model"] = model


def get_active_selection():
    """返回当前 agent 选中的 (provider, model)，未设置时为 (None, None)。"""
    return _active_selection["provider"], _active_selection["model"]


# 记录「当前正在运行的 agent」的上下文 id（rand_id），供工具直接读取来定位历史，
# 这样工具不必再让模型传 context_information_id 参数（模型可能忘传/传错）。
_active_context_id = {"id": None}


def set_active_context_id(context_id):
    _active_context_id["id"] = context_id


def get_active_context_id():
    """返回当前 agent 的上下文 id，未设置时为 None。"""
    return _active_context_id["id"]


def supports_web_search(provider=None, model=None):
    """当前平台/模型是否允许走兼容态联网(enable_search)。"""
    return _not_in_ban("ban_web", provider, model)


def supports_vision(provider=None, model=None):
    """当前平台/模型是否支持传图（多模态视觉输入）。

    走白名单 config.vision_models：匹配「平台」/「平台-模型」/「模型名」任一即算支持。
    未配置或未命中一律视为不支持（避免把图片发给纯文本模型导致 400）。
    """
    allow = getattr(app_config, "vision_models", None) or []
    provider = (str(provider).strip() or None) if provider else None
    model = (str(model).strip() or None) if model else None
    if provider and provider in allow:
        return True
    if provider and model and f"{provider}-{model}" in allow:
        return True
    if model and model in allow:
        return True
    return False


def supports_thinking(provider=None, model=None):
    """当前平台/模型是否配置了深度思考参数、且不在 ban_thinking。"""
    if not _not_in_ban("ban_thinking", provider, model):
        return False
    if provider is None:
        return True
    table = getattr(app_config, "thinking_keyword", None) or {}
    return _lookup_provider_model(table, provider, model) is not None


_THINKING_META_KEYS = frozenset({"divide_by_model", "default"})


def _normalize_thinking_entry(raw):
    """从一项配置解析 extra_body / chat_kwargs（跳过 divide_by_model 等元字段）。"""
    if not isinstance(raw, dict):
        return None
    extra = dict(raw.get("extra_body") or {})
    chat_kwargs = dict(raw.get("chat_kwargs") or {})
    # 仅当条目里完全没写 extra_body / chat_kwargs 时，才把其余键当作 extra_body 的简写；
    # 若显式写了（哪怕是空 {}），就尊重原意，不再把 extra_body/chat_kwargs 本身当键塞进去。
    has_explicit = ("extra_body" in raw) or ("chat_kwargs" in raw)
    if not extra and not chat_kwargs and not has_explicit:
        for key, value in raw.items():
            if key in _THINKING_META_KEYS:
                continue
            extra[key] = value
    if not extra and not chat_kwargs:
        return None
    return {"extra_body": extra, "chat_kwargs": chat_kwargs}


def _lookup_provider_model(table, provider=None, model=None):
    """三级查找：平台 → divide_by_model → 模型/default。"""
    if not isinstance(table, dict) or not provider:
        return None
    entry = table.get(provider)
    if not isinstance(entry, dict):
        return None

    if not entry.get("divide_by_model"):
        return _normalize_thinking_entry(entry)

    model = (str(model).strip() if model else "") or None
    if model and model in entry and model not in _THINKING_META_KEYS:
        hit = _normalize_thinking_entry(entry[model])
        if hit is not None:
            return hit

    if "default" in entry:
        return _normalize_thinking_entry(entry["default"])
    return None


def _not_in_ban(ban_attr, provider=None, model=None):
    ban = getattr(app_config, ban_attr, None) or []
    provider = (str(provider).strip() if provider else "") or None
    model = (str(model).strip() if model else "") or None
    if provider and provider in ban:
        return False
    if provider and model and f"{provider}-{model}" in ban:
        return False
    if model and model in ban:
        return False
    return True


def _thinking_config_for(provider, model=None, *, enabled: bool):
    """返回 (extra_body_updates, chat_kwargs)。"""
    table = getattr(app_config, "thinking_keyword" if enabled else "thinking_off_keyword", None) or {}
    raw = _lookup_provider_model(table, provider, model)
    if enabled and raw is None and provider is None:
        return ({"enable_thinking": True} if enabled else {}), {}
    if not raw:
        return {}, {}
    return dict(raw.get("extra_body") or {}), dict(raw.get("chat_kwargs") or {})


def _web_config_for(provider, model=None, *, enabled: bool):
    """从 web_search_on/off_keyword 解析联网参数。返回 (extra_body_updates, chat_kwargs)。"""
    table_name = "web_search_on_keyword" if enabled else "web_search_off_keyword"
    table = getattr(app_config, table_name, None) or {}
    raw = _lookup_provider_model(table, provider, model)
    if not raw:
        return {}, {}
    return dict(raw.get("extra_body") or {}), dict(raw.get("chat_kwargs") or {})


def _web_raw_entry(provider, model=None):
    """取 web_search_on_keyword 中该平台/模型的原始条目（含 mode/tool），三级查找。"""
    table = getattr(app_config, "web_search_on_keyword", None) or {}
    if not isinstance(table, dict) or not provider:
        return None
    entry = table.get(provider)
    if not isinstance(entry, dict):
        return None
    if not entry.get("divide_by_model"):
        return entry
    m = (str(model).strip() if model else "") or None
    if m and m in entry and m not in _THINKING_META_KEYS:
        sub = entry[m]
        if isinstance(sub, dict):
            return sub
    default = entry.get("default")
    return default if isinstance(default, dict) else None


def _web_search_mode(provider, model=None) -> str:
    """该平台联网机制：'tool' / 'extra_body'（默认）。"""
    entry = _web_raw_entry(provider, model)
    if entry and entry.get("mode"):
        return str(entry["mode"])
    return "extra_body"


def _web_tool_for(provider, model=None):
    """联网机制为 'tool' 时返回需挂载的托管工具 dict；否则返回 None。"""
    if _web_search_mode(provider, model) != "tool":
        return None
    entry = _web_raw_entry(provider, model)
    return entry.get("tool") if entry else None


def _openai_reasoning_effort(enabled: bool, model=None) -> str:
    table_name = "thinking_keyword" if enabled else "thinking_off_keyword"
    table = getattr(app_config, table_name, None) or {}
    raw = _lookup_provider_model(table, "openai", model) or {}
    ck = raw.get("chat_kwargs") or {}
    effort = ck.get("reasoning_effort") or (ck.get("reasoning") or {}).get("effort")
    if effort:
        return effort
    return "medium" if enabled else "none"


def _resolve_thinking_params(provider, enabled, *, model=None, uses_agent_tools=False):
    """按平台/平台-模型解析思考参数；OpenAI Agent 带工具时走 Responses API。"""
    if provider == "openai" and uses_agent_tools:
        effort = _openai_reasoning_effort(enabled, model)
        if enabled:
            return {}, {
                "use_responses_api": True,
                "reasoning": {"effort": effort},
            }
        return {}, {"reasoning_effort": effort}
    return _thinking_config_for(provider, model, enabled=enabled) 


def _message_text(content) -> str:
    """把 message.content（str 或 Responses API 的 block list）规范成纯文本。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                text = block.get("text")
                if text:
                    parts.append(str(text))
                elif block.get("type") in ("text", "output_text") and block.get("text") is None:
                    continue
            else:
                text = getattr(block, "text", None)
                if text:
                    parts.append(str(text))
        return "".join(parts)
    return str(content)


def _image_to_block(image):
    """把一张图片转成模型可识别的 image_url 块（base64 data URL）。

    image 支持两种形态：
    - 本地文件路径字符串，如 "C:/a.png"
    - (原始字节, MIME) 元组，如 (b"...", "image/png")，用于粘贴/截图等无落盘场景
    """
    if isinstance(image, (tuple, list)): #其中任意一个类型即可
        data, mime = image #data 原始2进制字节 mine 什么格式的图
    else:  # 本地路径
        mime = mimetypes.guess_type(image)[0] or "image/png" #如果mime为空，则默认为image/png
        with open(image, "rb") as f:
            data = f.read() #读取图片数据
    b64 = base64.b64encode(data).decode() #将图片数据编码为base64
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}


def _build_user_content(text, images):
    """构造用户消息内容：无图返回纯字符串；有图返回「文本块 + 图片块」列表。"""
    if not images:  # 无图 → 保持纯字符串（向后兼容、存档更小）
        return text or ""
    parts = []
    if text:
        parts.append({"type": "text", "text": text})
    parts.extend(_image_to_block(img) for img in images)
    return parts


_IMAGE_BLOCK_TYPES = frozenset({"image_url", "image", "input_image"})
_TEXT_BLOCK_TYPES = frozenset({"text", "input_text", "output_text"})


def _strip_images_from_messages(messages):
    """返回「去掉所有图片块」的消息副本，供不支持传图的模型使用。

    只处理 content 为块列表的消息：滤掉 image_url/image 块，仅保留文本并合成纯字符串；
    其余消息（content 本就是字符串）原样保留。返回的是新列表 + 新消息对象，
    不会改动原 message_content（原历史仍保留图片，用于存档 / 切回视觉模型）。
    """
    cleaned = []
    for msg in messages:
        content = getattr(msg, "content", None)
        if not isinstance(content, list):  # 纯文本消息，原样保留
            cleaned.append(msg)
            continue
        texts = []
        for block in content:
            if isinstance(block, dict):
                btype = block.get("type")
                if btype in _IMAGE_BLOCK_TYPES:  # 丢弃图片块
                    continue
                if btype in _TEXT_BLOCK_TYPES:
                    texts.append(block.get("text") or "")
                # 其余未知块一律跳过，避免把图片相关数据漏发过去
            else:
                texts.append(str(block))
        new_content = "".join(texts)
        try:  # pydantic v2：保留原消息其余字段，只改 content
            cleaned.append(msg.model_copy(update={"content": new_content}))
        except Exception:
            cleaned.append(msg.__class__(content=new_content))
    return cleaned


class AI_class():
    def __init__(
        self,
        API_ENV='API_KEY',
        BURL_ENV='BURL',
        MODEL_ENV='MODEL',
        *,
        message_content=None,
        key=None,
        burl=None,
        model=None,
        website=False,
        thinking=False,
        show_result=True,
        uses_agent_tools=False,
    ):
        self.API_ENV = API_ENV
        self.BURL_ENV = BURL_ENV
        self.MODEL_ENV = MODEL_ENV
        self.website = website
        self.thinking = thinking
        self.show_result = show_result
        self.uses_agent_tools = uses_agent_tools
        self.provider = None
        load_dotenv()

        if key is None:
            key = os.getenv(self.API_ENV)
        if burl is None:
            burl = os.getenv(self.BURL_ENV)
        if model is None:
            model = os.getenv(self.MODEL_ENV)

        assert key is not None and burl is not None and model is not None

        self.key = key.strip() if isinstance(key, str) else key
        self.burl = burl.strip() if isinstance(burl, str) else burl
        self.model = model.strip() if isinstance(model, str) else model
        self.extra_body = {}
        self.chat_kwargs = {}
        self.update_extra_body()
        self.rebuild_ai()

        self.ai_role = SystemMessage(content="You are a helpful assistant")
        self.message_content = None
        if message_content is not None:
            self.message_content = list(message_content)
        else:
            self.message_content = []
            self.ai_init()

    def clear_all(self):
        self.message_content = []

    def ai_init(self):
        self.clear_all()
        self.message_content.append(self.ai_role)

    def rebuild_ai(self):
        kwargs = dict(self.chat_kwargs or {})
        self.AI = ChatOpenAI(
            api_key=self.key,
            base_url=self.burl,
            model=self.model,
            extra_body=self.extra_body or None,
            **kwargs,
        )

    def ai_model(self, model_input):
        self.model = model_input
        self.rebuild_ai()

    def update_ai_base(self, provider, model=None):
        """
        UI 预留：按 config 关键字从 ENV 取 key/burl/model，并重建客户端。
        provider: 'openai' / 'deepseek' / 'bailian_platform'
        model: 可选，支持
          - None：该平台第 1 个模型
          - int：下标（0 起）
          - str：ENV 中的模型值，或 BMODEL 环境变量名
        """
        if provider not in list_ai_providers():
            raise ValueError(f"未知或不启用平台: {provider}")

        relation = app_config.ai_env_relation[provider]
        model_envs = _model_env_names(provider) # 获取平台对应的模型环境变量名列表

        key = os.getenv(relation["BAPI_KEY"])
        burl = os.getenv(relation["BURL"])
        if key:
            key = key.strip().strip('"').strip("'")
        if burl:
            burl = burl.strip().strip('"').strip("'")

        if model is None:
            model_env = model_envs[0] #如果model为None，则使用平台对应的第一个模型环境变量名
        elif isinstance(model, int): #如果model为int，则使用模型下标
            if model < 0 or model >= len(model_envs):
                raise ValueError(f"模型下标越界: {model}，范围 0~{len(model_envs)-1}")
            model_env = model_envs[model]
        else: #
            model = str(model).strip() #如果model为str，则使用模型环境变量名
            model_env = None
            for env_name in model_envs:
                if env_name == model: #如果模型环境变量名与model相等，则使用模型环境变量名
                    model_env = env_name
                    break
                env_val = os.getenv(env_name) 
                if env_val and env_val.strip().strip('"').strip("'") == model: #如果模型环境变量名对应值与model相等，则使用模型环境变量名对应值
                    model_env = env_name
                    break
            if model_env is None:
                raise ValueError(
                    f"平台 {provider} 找不到模型: {model}，可选: {list_ai_models(provider)}"
                )

        model_value = os.getenv(model_env) 
        if model_value:
            model_value = model_value.strip().strip('"').strip("'")

        assert key and burl and model_value, f"平台 {provider} ENV 不完整"

        self.provider = provider
        self.API_ENV = relation["BAPI_KEY"] #API_ENV为API_KEY
        self.BURL_ENV = relation["BURL"] #BURL_ENV为BURL
        self.MODEL_ENV = model_env #MODEL_ENV为模型环境变量名
        self.key = key #key为API_KEY
        self.burl = burl #burl为BURL
        self.model = model_value #model为模型环境变量名对应值
        self.update_extra_body()
        self.rebuild_ai() #重新构建AI
        return {"provider": provider, "model": model_value, "burl": burl}

    def _web_search_enabled(self):
        """用户开启联网，且当前平台/模型不在 ban_web。"""
        if not self.website:
            return False
        return supports_web_search(self.provider, self.model)

    def _thinking_enabled(self):
        """用户开启思考，且当前平台/模型支持。"""
        if not self.thinking:
            return False
        return supports_thinking(self.provider, self.model)

    def update_extra_body(self):
        temp_eb = {}
        chat_kwargs = {}

        if self._thinking_enabled():
            add_eb, add_kw = _resolve_thinking_params(
                self.provider,
                True,
                model=self.model,
                uses_agent_tools=self.uses_agent_tools,
            )
            temp_eb.update(add_eb)
            chat_kwargs.update(add_kw)
        else:
            add_eb, add_kw = _resolve_thinking_params(
                self.provider,
                False,
                model=self.model,
                uses_agent_tools=self.uses_agent_tools,
            )
            temp_eb.update(add_eb)
            chat_kwargs.update(add_kw)

        if self._web_search_enabled():
            add_eb, add_kw = _web_config_for(self.provider, self.model, enabled=True)
            temp_eb.update(add_eb)
            chat_kwargs.update(add_kw)
        else:
            add_eb, add_kw = _web_config_for(self.provider, self.model, enabled=False)
            temp_eb.update(add_eb)
            chat_kwargs.update(add_kw)

        self.extra_body = temp_eb
        self.chat_kwargs = chat_kwargs
    def enable_thinking(self):
        self.thinking = True
        self.update_extra_body()
        self.rebuild_ai()
        return self._thinking_enabled()

    def disable_thinking(self):
        self.thinking = False
        self.update_extra_body()
        self.rebuild_ai()
        return True

    def enable_website(self):
        self.website = True
        self.update_extra_body()
        self.rebuild_ai()
        return self._web_search_enabled()

    def disable_website(self):
        self.website = False
        self.update_extra_body()
        self.rebuild_ai()
        return True

    def ai_content_extend(self, message=None):
        if message is None:
            message = input("输入信息:")
        self.message_content.append(HumanMessage(content=message))

    def _strip_images_if_needed(self, message_input, model):
        """目标模型不支持传图时，把消息列表里的图片块去掉，避免 400。
        message_input 为字符串（无图）时原样返回。"""
        if isinstance(message_input, list) and not supports_vision(self.provider, model):
            return _strip_images_from_messages(message_input)
        return message_input

    def ai_chat_invoke(self, message_input=None, model=None):
        if message_input is None:
            message_input = self.message_content

        if model is None:
            model = self.model

        assert model is not None

        message_input = self._strip_images_if_needed(message_input, model)

        temp_ai = self.AI
        if model != self.model: # 如果模型参数与当前模型不一致，则重新创建模型
            temp_ai = ChatOpenAI(
                api_key=self.key,
                base_url=self.burl,
                model=model,
                extra_body=self.extra_body or None,
                **dict(self.chat_kwargs or {}),
            )
        response = temp_ai.invoke(message_input)
        return response

    def ai_chat_stream(self, message_input=None, model=None):
        if message_input is None:
            message_input = self.message_content

        if model is None:
            model = self.model

        assert model is not None

        message_input = self._strip_images_if_needed(message_input, model)

        temp_ai = self.AI
        if model != self.model:
            temp_ai = ChatOpenAI(
                api_key=self.key,
                base_url=self.burl,
                model=model,
                extra_body=self.extra_body or None,
                **dict(self.chat_kwargs or {}),
            )
        return temp_ai.stream(message_input)

    def ai_chat_text(self, message_input=None, model=None, *,mode='invoke'):
        if mode == 'invoke':
            args = (message_input, model)
            response = self.ai_chat_invoke(*args)
            return _message_text(response.content)

        elif mode == 'stream':
            chunks = []
            args = (message_input, model)
            for chunk in self.ai_chat_stream(*args):
                text = _message_text(getattr(chunk, "content", None))
                if text and self.show_result:
                    print(text, end='', flush=True)
                if text:
                    chunks.append(text)
            print()
            return ''.join(chunks)

        else:
            raise ValueError("mode 只能是 'invoke' 或 'stream'")

    def user_chat(self, user_input=None, *, mode='invoke'):
        self.ai_content_extend(user_input)
        response_text = self.ai_chat_text(mode=mode)
        if mode == 'invoke' and self.show_result:
            print(response_text)
        self.message_content.append(AIMessage(content=response_text))
        return response_text

    def parameter_test(self):
        print(self.message_content)

    def save_context(self, context_id_or_path):
        context_id = context_id_from_path(context_id_or_path)
        save_temp_context(context_id, dumps(self.message_content))

    @staticmethod
    def load_context(context_id_or_path):
        context_id = context_id_from_path(context_id_or_path)
        content = load_temp_context(context_id)
        if content is None:
            return []
        return loads(content, allowed_objects="messages")

    def save_store_context(
        self,
        store_name: str | None = None,
        description: str = 'description',
        content_name: str | None = None,
    ):
        """将对话快照写入 store_contexts。返回 (db_path, store_name)。"""
        if store_name is None:
            store_name = datetime.now().strftime("%Y%m%d%H%M%S")

        if content_name:
            content = load_temp_context(content_name)
            if content is None:
                raise FileNotFoundError(f"temp context not found: {content_name}")
        else:
            content = dumps(self.message_content)

        db_save_store_context(store_name, description, content)
        return get_db_path(), store_name

    def load_store_context(self, store_name: str):
        row = db_load_store_context(store_name)
        if row is None:
            raise FileNotFoundError(f"store context not found: {store_name}")
        description, content = row
        print('description: ' + description)
        self.message_content = loads(content, allowed_objects="messages")


class Agent_class(AI_class):
    def __init__(self, API_ENV='API_KEY', BURL_ENV='BURL', MODEL_ENV='MODEL', *, key=None, burl=None, model=None,website=False,thinking=False,show_result=True, rand_id=None):
        super().__init__(
            API_ENV=API_ENV,
            BURL_ENV=BURL_ENV,
            MODEL_ENV=MODEL_ENV,
            key=key,
            burl=burl,
            model=model,
            website=website,
            thinking=thinking,
            show_result=show_result,
            uses_agent_tools=True,
        )
        self.tools = []
        self.agent = None
        # ReAct 循环最大步数（每次工具调用约占 2 步），复杂任务需要更高上限
        self.recursion_limit = 200
        # 新会话用 uuid 生成上下文 id；传入 rand_id 则复用旧的（含旧数字格式），
        # 并尝试读回该 id 对应的历史对话
        if rand_id:
            self.rand_id = str(rand_id)
            history = self.load_context(self.rand_id)
            if history:
                self.message_content = history
        else:
            self.rand_id = uuid.uuid4().hex
        set_active_context_id(self.rand_id)
        self.reload_tools()


    def show_tools(self):
        for tool in self.tools:
            print(tool.name)

    def build_agent(self):
        # 上下文 id 改由工具通过 get_active_context_id() 自行获取，无需再在提示里告知模型
        tools = list(self.tools)
        # 联网机制由 config 声明：mode=tool 的平台（如 openai Responses API）需把 config
        # 里的托管工具挂到 agent 上（use_responses_api 已由该平台的 chat_kwargs 开启）；
        # mode=extra_body 的平台无需挂工具。代码不再针对具体平台判断。
        if self._web_search_enabled():
            web_tool = _web_tool_for(self.provider, self.model)
            if web_tool:
                tools.append(web_tool)
        # Tools 优先只靠提示词引导，不设 tool_choice（thinking 模式不支持会 400）
        prompt = AGENT_SYSTEM_PROMPT
        if get_tools_prefer():
            prompt = AGENT_SYSTEM_PROMPT + TOOLS_PREFER_ADDENDUM
        self.agent = create_agent(
            model=self.AI,
            tools=tools,
            system_prompt=prompt,
        )

    def reload_tools(self):
        self.tools = load_tools()
        self.build_agent()

    def update_ai_base(self, provider, model=None):
        info = super().update_ai_base(provider, model)
        set_active_selection(self.provider, self.model)
        self.build_agent()
        return info

    def enable_thinking(self):
        ok = super().enable_thinking()
        self.build_agent()
        return ok

    def disable_thinking(self):
        ok = super().disable_thinking()
        self.build_agent()
        return ok

    def enable_website(self):
        ok = super().enable_website()
        self.build_agent()
        return ok

    def disable_website(self):
        ok = super().disable_website()
        self.build_agent()
        return ok

    def invoke(self, user_input=None, images=None):
        if user_input is None:
            user_input = input("输入信息:")
        content = _build_user_content(user_input, images)
        self.message_content.append(HumanMessage(content=content))
        self.save_context(self.rand_id)
        set_active_context_id(self.rand_id)  # 工具运行前登记当前上下文 id
        # 当前模型不支持传图时，先复制到 temp 并去掉历史里所有图片，避免 400
        messages_to_send = self.message_content
        if not supports_vision(self.provider, self.model):
            messages_to_send = _strip_images_from_messages(self.message_content)
        messages_to_send = _with_tools_prefer_nudge(messages_to_send)
        result = self.agent.invoke(
            {"messages": messages_to_send},
            {"recursion_limit": self.recursion_limit},
        )

        final_message = result["messages"][-1]
        final_text = _message_text(final_message.content)
        if self.show_result:
            print(final_text)
        self.message_content.append(AIMessage(content=final_text))
        self.save_context(self.rand_id)  # 落库含本轮完整 AI 回复
        return final_text

    def stream(self, user_input=None, images=None):
        if user_input is None:
            user_input = input("输入信息:")
        content = _build_user_content(user_input, images)
        self.message_content.append(HumanMessage(content=content))
        self.save_context(self.rand_id)
        set_active_context_id(self.rand_id)  # 工具运行前登记当前上下文 id
        # 当前模型不支持传图时，先复制到 temp 并去掉历史里所有图片，避免 400
        messages_to_send = self.message_content
        if not supports_vision(self.provider, self.model):
            messages_to_send = _strip_images_from_messages(self.message_content)
        messages_to_send = _with_tools_prefer_nudge(messages_to_send)
        chunks = []
        stream_result = self.agent.stream(
            {"messages": messages_to_send},
            {"recursion_limit": self.recursion_limit},
            stream_mode="messages",
        )

        for token, _metadata in stream_result:
            msg_type = getattr(token, "type", None)

            # 工具返回：给 UI 看一眼摘要，但不拼进最终 AI 回复（避免污染历史）
            if msg_type == "tool":
                name = getattr(token, "name", None) or "tool"
                preview = _message_text(getattr(token, "content", None)).replace("\n", " ")
                if len(preview) > 160:
                    preview = preview[:160] + "…"
                event = ToolStatusEvent(f"[工具:{name}] {preview or '(无文本输出)'}")
                if self.show_result:
                    print(f"\n{event.text}\n", flush=True)
                yield event
                continue

            # 模型发起工具调用（content 常为空，但有 tool_calls）
            tool_calls = getattr(token, "tool_calls", None) or []
            if tool_calls:
                names = []
                for tc in tool_calls:
                    if isinstance(tc, dict):
                        names.append(str(tc.get("name") or "tool"))
                    else:
                        names.append(str(getattr(tc, "name", None) or "tool"))
                event = ToolStatusEvent(f"[正在调用工具] {', '.join(names)}")
                if self.show_result:
                    print(f"\n{event.text}\n", flush=True)
                yield event

            text = _message_text(getattr(token, "content", None))
            if not text:
                continue
            chunks.append(text)
            if self.show_result:
                print(text, end="", flush=True)
            yield text

        if self.show_result:
            print()
        final_text = "".join(chunks)
        self.message_content.append(AIMessage(content=final_text))
        self.save_context(self.rand_id)  # 落库含本轮完整 AI 回复
        return final_text


def _parse_ai_target(entry: str):
    """把 "provider" 或 "provider-model" 解析成 (provider, model)。

    平台名不含 '-'，按第一个 '-' 切分即可（模型名里的 '-' 会保留）。
    """
    entry = str(entry).strip()
    if "-" in entry:
        provider, model = entry.split("-", 1)
        return provider.strip(), (model.strip() or None)
    return entry, None


def build_current_ai(
    *,
    show_result: bool = False,
    thinking: bool = False,
    website: bool = False,
    message_content=None,
) -> "AI_class":
    """给工具用的公共入口：返回一个「复用当前正在使用的 AI」的 AI_class。

    - 默认用 get_active_selection() 记录的当前平台/模型；
    - 可选按需开启深度思考 / 联网（不支持的会被优雅忽略）；
    - message_content 可传入历史上下文（如 load_context 的结果）。

    任何想「用当前 AI 干活」的工具（coding、command_generator 等）直接调本函数即可，
    无需再硬编码某个平台。
    """
    provider, model = get_active_selection()
    ai = AI_class(show_result=show_result, message_content=message_content)
    if provider:
        ai.update_ai_base(provider, model)
    if thinking:
        ai.enable_thinking()
    if website:
        ai.enable_website()
    return ai


def _attach_native_web_search(ai: "AI_class") -> "AI_class":
    """按 config 声明的联网机制，给「托管工具式(mode=tool)」平台绑定联网工具。

    extra_body 式（deepseek / 百炼）无需绑定工具；tool 式（如 openai）会把 config 里
    声明的托管工具挂上，单次 invoke 即由服务端执行搜索。是否 tool 式完全由 config 决定，
    代码不再针对具体平台做判断。
    """
    if not getattr(ai, "website", False):
        return ai
    tool = _web_tool_for(getattr(ai, "provider", None), getattr(ai, "model", None))
    if tool:
        try:
            ai.AI = ai.AI.bind_tools([tool])
        except Exception:  # noqa: BLE001 - 绑定失败则退回普通调用，不阻断工具
            pass
    return ai


def build_web_search_ai(show_result: bool = False) -> "AI_class":
    """给「需要联网的工具」用的公共入口：返回一个已开启联网的 AI_class。

    规则：
    - 默认复用当前正在使用的 AI（get_active_selection）；
    - 当前 AI 本身不支持联网（在 config.ban_web 里）时，
      从 config.default_website 里随机挑一个「平台」或「平台-模型」作平替。
    - openai 会额外绑定原生 web_search 托管工具（见 _attach_native_web_search）。

    任何联网工具（online_search、weather 等）直接调用本函数即可，
    无需各自重复解析/回退逻辑。
    """
    provider, model = get_active_selection()

    # 当前 AI 自身就能联网 → 直接复用
    if supports_web_search(provider, model):
        ai = build_current_ai(show_result=show_result, website=True)
        return _attach_native_web_search(ai)

    # 当前 AI 不支持联网 → 从 default_website 随机挑一个平替
    candidates = list(getattr(app_config, "default_website", []) or [])
    ai = AI_class(show_result=show_result)
    if candidates:
        alt_provider, alt_model = _parse_ai_target(random.choice(candidates))
        ai.update_ai_base(alt_provider, alt_model)
    elif provider:
        ai.update_ai_base(provider, model)
    ai.enable_website()
    return _attach_native_web_search(ai)


def build_vision_ai(show_result: bool = False, message_content=None) -> "AI_class":
    """给「需要传图的工具」用的公共入口：返回一个支持视觉的 AI_class。

    规则（与 build_web_search_ai 对称）：
    - 默认复用当前正在使用的 AI（get_active_selection）；
    - 当前 AI 不支持传图（不在 config.vision_models 白名单）时，
      从 config.default_vision 里随机挑一个「平台」或「平台-模型」作视觉平替。

    任何需要把图片交给模型处理的工具直接调本函数即可，无需各自重复回退逻辑。
    """
    provider, model = get_active_selection()

    # 当前 AI 自身就支持传图 → 直接复用
    if supports_vision(provider, model):
        return build_current_ai(show_result=show_result, message_content=message_content)

    # 当前 AI 不支持传图 → 从 default_vision 随机挑一个平替
    candidates = list(getattr(app_config, "default_vision", []) or [])
    ai = AI_class(show_result=show_result, message_content=message_content)
    if candidates:
        alt_provider, alt_model = _parse_ai_target(random.choice(candidates))
        ai.update_ai_base(alt_provider, alt_model)
    elif provider:
        ai.update_ai_base(provider, model)
    return ai


if __name__ == '__main__':
  agent = Agent_class(thinking=True)
  print("当前工具：")
  agent.show_tools()
  agent.invoke("2*3=?")
  agent.invoke("刚刚的结果再乘2是多少?")
  _db_path, store_name = agent.save_store_context()
  agent.invoke("刚刚的结果再+2是多少?")
  #agent.stream("2025年6月4号成都的天气如何?")
  agent.load_store_context(store_name)
  agent.invoke("请你用C++写一段程序，循环x次输出hello,x为之前计算出的结果再乘5")

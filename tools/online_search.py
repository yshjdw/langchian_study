from langchain_core.tools import tool
from dotenv import load_dotenv

from llm_agent import build_web_search_ai


@tool
def online_search(place: str, time: str, requirements: str, show_raw_output: bool = False) -> str:
    """
    with the help of ai,you should help me search some information i need./
    Args:
        place: the certain place where i want to search.If i don't tell you the certain place, the value is 'Ignore'.
        time: the certain time or time ranges i need to search.If i don't tell you the certain time, the value is 'Ignore'
        requirements: the requirements except time and geography information that the search needs.
        show_raw_output: Default is False, if i have asked you to show me the raw output of the ai this tool uses, the value becomes True
    """
    load_dotenv()
    search_ai = build_web_search_ai(show_result=show_raw_output)
    input_m = f'帮我找一些符合以下要求的信息:{requirements},'
    if place != 'Ignore':
        input_m = input_m + f'位置位于:{place},'
    if time != 'Ignore':
        input_m = input_m + f'时间是在:{time}。'
    input_m = input_m + '请用中文回答。'
    result = search_ai.user_chat(input_m, mode='stream')
    return result


TOOLS = [online_search]

# 依赖项目核心包（llm_agent / dotenv），无额外 tool 专用第三方库
TOOL_DEPS = []

from langchain_core.tools import tool
from llm_agent import AI_class

@tool
def check_weather(place:str,time:str) -> str:
    """
    under the help of ai,you should tell me the weather of the city/
    Args:
        place: the certain city whose weather i need to know.
        time: the date of weather i need to know.
    """
    model = AI_class(website=True,thinking=True,show_result=True)
    result = model.user_chat(f'{time}这一天{place}的天气如何?',mode='stream')
    return result
TOOLS = [check_weather]

# 依赖项目核心包（llm_agent），无额外 tool 专用第三方库
TOOL_DEPS = []

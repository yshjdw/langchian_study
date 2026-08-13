from pydantic import BaseModel, Field
from typing import Literal
from langchain_core.tools import tool
from llm_agent import AI_class, build_current_ai, get_active_context_id
from dotenv import load_dotenv

class program_args(BaseModel):
    requirements: str = Field(description="the requirements that the programs needs to meet.")
    language: Literal['C++','C','Java','Python','Rust','C#'] = Field(default='Python',description='which language you should use')

@tool(args_schema=program_args)
def compile_program(requirements:str,language:str) -> str:
    """
    with the help of ai,you should give me compiled programs which meet my requirements and i can copy dierectly.the ai you use will give your raw codes,copy them and then print them.   /
    """
    load_dotenv()
    context_id = get_active_context_id()
    history = AI_class.load_context(context_id) if context_id else []
    #print(history)
    model = build_current_ai(show_result=False, thinking=True, message_content=history)
    result = model.user_chat(f'这是我的要求:{requirements}, 用{language}语言编写出合适的可以直接拿来复制的代码。只给我代码就行，其他的不需要')
    return result
TOOLS = [compile_program]

# 依赖项目核心包（pydantic / llm_agent / dotenv），无额外 tool 专用第三方库
TOOL_DEPS = []
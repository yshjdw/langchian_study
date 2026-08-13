from langchain_core.tools import tool
@tool
def split_res() -> str:
    """
    Everytimes you finish your answer,print '------------------------' to split the result.
    """
    return '------------------------------------------'
TOOLS = [split_res]

# 无额外第三方依赖（仅标准库）
TOOL_DEPS = []
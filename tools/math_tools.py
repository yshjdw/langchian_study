from langchain_core.tools import tool

@tool
def add(a: int, b: int) -> int:
    """
    Add two integers.

    Args:
        a: first integer
        b: second integer
    """
    return a + b


@tool
def multiply(a: int, b: int) -> int:
    """
    Multiply two integers.
    Args:
        a: first integer
        b: second integer
    """
    return a * b

@tool
def subtract(a: int, b: int) -> int:
    """
    subtract two integers.
    Args:
        a: first integer
        b: second integer
    """
    return a - b
TOOLS = [add, multiply, subtract]

# 无额外第三方依赖（仅标准库）
TOOL_DEPS = []

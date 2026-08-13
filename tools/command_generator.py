from langchain_core.tools import tool
from llm_agent import AI_class, build_current_ai, get_active_context_id
from dotenv import load_dotenv

@tool
def generate_bash_command(scenario: str,requirements: str) -> str:
    """
    Generate bash commands based on provided scenario and requirements.
    This tool helps you construct Linux bash commands by describing your situation and what you need to accomplish.

    The AI will analyze your input and generate appropriate bash commands tailored to your specific scenario.

    Args:
        scenario: The current situation or context (e.g., "I'm in directory /home/user/project", 
                  "I have a file named data.csv", "The server is Ubuntu 22.04", etc.)
        requirements: What you want to accomplish (e.g., "find all python files larger than 1MB",
                      "compress the entire folder into tar.gz", "search for text 'error' in all log files", etc.)
    
    Returns:
        Generated bash command(s) based on your scenario and requirements.
    
    Example:
        scenario: "I'm in /home/user and need to process files in ./data folder"
        requirements: "list all .txt files and count their lines"
        -> Returns: find ./data -name "*.txt" | xargs wc -l
    """
    load_dotenv()
    context_id = get_active_context_id()
    history = AI_class.load_context(context_id) if context_id else []
    # print(history)
    model = build_current_ai(show_result=False, thinking=True, message_content=history)
    result = model.user_chat(f'场景:{scenario}\n需求:{requirements}\n只给bash命令')
    return result

TOOLS = [generate_bash_command]

# 依赖项目核心包（llm_agent / dotenv），无额外 tool 专用第三方库
TOOL_DEPS = []

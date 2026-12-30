"""Web-to-DSH adapter prototypes for ChatGPT/Gemini Web production wiring."""

from .chatgpt_web_dsh_adapter import (  # noqa: F401
    ChatGPTWebDshAdapter,
    execute_chatgpt_web_tools_via_gateway,
    parse_chatgpt_web_tools,
)
from .text_chunking import (  # noqa: F401
    OverflowPlan,
    StageRef,
    format_tool_reinjection,
    page_file,
    page_lines,
    plan_overflow,
    stage_overflow,
)

"""Small Web-to-DSH protocol seam used by the first integration probe."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any


_FENCE = re.compile(r"```\s*(?:tool)?\s*\n(.*?)```", re.IGNORECASE | re.DOTALL)
_ALLOWED = {"READ", "LIST"}
_BLOCKED = {"RUN", "WRITE", "REPLACE", "GREP", "FIND"}


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: dict[str, Any]

    def as_dsh_event(self, call_id: str) -> dict[str, Any]:
        return {
            "type": "tool_call",
            "id": call_id,
            "name": self.name,
            "arguments": self.arguments,
        }


def _line_to_call(line: str) -> ToolCall | None:
    parts = line.strip().split(maxsplit=1)
    if not parts:
        return None
    command = parts[0].upper()
    argument = parts[1].strip() if len(parts) == 2 else ""
    if command in _BLOCKED:
        raise ValueError(f"unsafe tool command rejected: {command}")
    if command not in _ALLOWED:
        raise ValueError(f"unsupported tool command: {command or '<empty>'}")
    if not argument:
        raise ValueError(f"{command} requires a path")
    if command == "READ":
        return ToolCall("read_file", {"path": argument})
    return ToolCall("list_directory", {"path": argument})


def parse_provider_text(text: str) -> list[ToolCall]:
    """Parse the relay's fenced tool text into DSH-shaped calls."""
    matches = _FENCE.findall(text or "")
    if not matches:
        raise ValueError("provider response contains no tool fence")
    calls: list[ToolCall] = []
    for body in matches:
        for line in body.splitlines():
            if line.strip() and line.strip().lower() not in {"tool", "```"}:
                call = _line_to_call(line)
                if call:
                    calls.append(call)
    if not calls:
        raise ValueError("tool fence contains no calls")
    return calls


def result_message(call_id: str, result: Any, *, error: str | None = None) -> dict[str, Any]:
    """Create the result event a DSH adapter injects into the next turn."""
    payload: dict[str, Any] = {"type": "tool_result", "tool_call_id": call_id}
    if error is None:
        payload["result"] = result
    else:
        payload["error"] = error
    return payload


def _demo() -> None:
    provider_text = "先读取文件。\n```tool\nREAD workspace/DSH_REUSE_RESEARCH_1794750384.md\n```"
    calls = parse_provider_text(provider_text)
    events = [call.as_dsh_event(f"call-{index}") for index, call in enumerate(calls, 1)]
    events.append(result_message("call-1", {"ok": True, "bytes": 4019}))
    print(json.dumps(events, ensure_ascii=False, indent=2))
    try:
        parse_provider_text("```tool\nRUN echo unsafe\n```")
    except ValueError as exc:
        print(f"blocked: {exc}")
    else:
        raise AssertionError("RUN must be rejected")


if __name__ == "__main__":
    _demo()

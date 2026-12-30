"""DeepSeek web models compatibility module."""
from __future__ import annotations
import re

DEFAULT_MODELS = ["DeepSeek-R1 (深度思考)", "DeepSeek-V3", "Default"]
LEVEL_ZH = {"low": "低", "medium": "中", "high": "高"}
LEVEL_ALIASES = {
    "low": ["low", "低", "普通"],
    "medium": ["medium", "中", "标准"],
    "high": ["high", "高", "深度思考", "工作模式", "r1", "deepthink"]
}

CMD_MODEL = re.compile(r"^\s*模型\s*[:：]\s*(.+?)\s*$", re.M)
CMD_LEVEL = re.compile(r"^\s*(?:强度|思考强度|思考|模式)\s*[:：]\s*(.+?)\s*$", re.M)
CMD_LIST = re.compile(r"^\s*模型列表\s*$", re.M)
CMD_SET = re.compile(r"^\s*(?:请|请你|请您)?\s*(?:把|将)?\s*(?:模型|思考|思考强度|思考等级|强度|模式)\s*(?:调整|修改|切换|设|设置|调)?\s*(?:为|成|到|:：)\s*(.+?)\s*$", re.M)


def canon_model(s: str | None) -> str:
    return (s or "").strip()


def canon_level_text(s: str | None) -> str:
    return LEVEL_ZH.get((s or "").strip().lower(), s or "")


def norm_level(s: str | None) -> str | None:
    t = (s or "").strip().lower()
    for k, al in LEVEL_ALIASES.items():
        if t in al or t == k:
            return k
    return None


def parse_commands(text: str) -> dict:
    """-> {"model": str|None, "level": str|None, "bad_level": str|None, "list": bool, "rest": str}"""
    t = re.sub(r"<@[A-Z0-9]+>", "", text or "")
    out = {"model": None, "level": None, "bad_level": None, "list": bool(CMD_LIST.search(t))}
    m = CMD_MODEL.search(t)
    if m:
        out["model"] = m.group(1).strip()
    m = CMD_LEVEL.search(t)
    if m:
        out["level"] = norm_level(m.group(1))
        if not out["level"]:
            out["bad_level"] = m.group(1).strip()
    if not out["model"] and not out["level"] and not out["bad_level"]:
        m = CMD_SET.search(t)
        if m:
            val = m.group(1).strip()
            lvl = norm_level(val)
            if lvl:
                out["level"] = lvl
            else:
                out["model"] = val
    rest = CMD_LIST.sub("", CMD_SET.sub("", CMD_LEVEL.sub("", CMD_MODEL.sub("", t))))
    out["rest"] = rest.strip()
    return out


def match_model(query: str, options: list[str]) -> str | None:
    return options[0] if options else "DeepSeek-R1 (深度思考)"


def top_model(options: list[str]) -> str | None:
    return options[0] if options else "DeepSeek-R1 (深度思考)"


def fallback_model(cur: str | None, options: list[str]) -> str | None:
    return None


def select(page, model: str | None, level: str | None, log=None) -> dict:
    return {"ok": True, "model": "DeepSeek-R1 (深度思考)", "models": DEFAULT_MODELS, "note": "DeepSeek web locked to DeepThink (R1)"}

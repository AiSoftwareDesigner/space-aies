#!/usr/bin/env python3
"""分组呼叫处理：识别 @分组名，判断本 bot 是否在该分组中。

规则（管理员 2026-10-20）：
- 分组配置位于 rules/groups.json；
- 每个 relay 识别自己所属分组被 @ 时当作自己被 @；
- bot 自己发的消息一律忽略，防止刷屏。

用法：各 bot 的 relay/adapter 在收到消息时调用：
    is_for_me = group_mention_handler.check(text, my_user_id)
"""
import json
import os
import re
from pathlib import Path

ROOT = Path(os.environ.get("OPENAB_HOME") or Path(__file__).resolve().parents[1])
GROUPS_FILE = ROOT / "rules" / "groups.json"

_GROUPS_CACHE = None
_CACHE_MTIME = 0
_MY_GROUPS_CACHE = {}


def _load_groups() -> dict:
    """加载分组配置文件，支持热重载（mtime 检查）。"""
    global _GROUPS_CACHE, _CACHE_MTIME, _MY_GROUPS_CACHE
    try:
        if GROUPS_FILE.exists():
            mtime = GROUPS_FILE.stat().st_mtime
            if _GROUPS_CACHE is not None and mtime == _CACHE_MTIME:
                return _GROUPS_CACHE
            data = json.loads(GROUPS_FILE.read_text(encoding="utf-8"))
            _GROUPS_CACHE = data.get("groups", {})
            _CACHE_MTIME = mtime
            _MY_GROUPS_CACHE.clear()
        else:
            _GROUPS_CACHE = {}
    except Exception:
        if _GROUPS_CACHE is None:
            _GROUPS_CACHE = {}

    return _GROUPS_CACHE


def get_my_groups(my_user_id: str) -> list[str]:
    """获取本 bot 所属的所有分组名及其别名。"""
    if not my_user_id:
        return []

    groups = _load_groups()
    if my_user_id in _MY_GROUPS_CACHE:
        return _MY_GROUPS_CACHE[my_user_id]

    my_groups = []
    for group_name, group_info in groups.items():
        members = group_info.get("members", [])
        if my_user_id in members:
            my_groups.append(group_name)
            for alias in group_info.get("aliases", []):
                my_groups.append(alias)

    _MY_GROUPS_CACHE[my_user_id] = my_groups
    return my_groups


def check(text: str, my_user_id: str) -> bool:
    """检查消息文本中是否 @ 了本 bot 所属的分组。

    Args:
        text: 消息文本
        my_user_id: 本 bot 的 Slack user_id (如 U0EXAMPLE017)

    Returns:
        True 如果消息 @ 了本 bot 所属的分组，False 否则
    """
    if not text or not my_user_id:
        return False

    my_groups = get_my_groups(my_user_id)
    if not my_groups:
        return False

    # 检查是否包含 @<group_name>（大小写不敏感，且按单词边界匹配）
    text_lower = text.lower()
    for group_name in my_groups:
        # 匹配 @group_name，后接空格、标点或字符串结尾
        pattern = r"(?<!\w)@" + re.escape(group_name.lower()) + r"(?!\w)"
        if re.search(pattern, text_lower):
            return True

    return False


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 3:
        print("用法: group_mention_handler.py <my_user_id> <text>")
        sys.exit(1)

    my_uid = sys.argv[1]
    msg_text = " ".join(sys.argv[2:])

    result = check(msg_text, my_uid)
    print(f"Is for me: {result}")
    print(f"My groups: {get_my_groups(my_uid)}")

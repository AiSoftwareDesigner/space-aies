#!/usr/bin/env python3
"""Check on the live workspace that what bin/slack_format.py emits really renders.

Posts each sample through `acp_common.post_markdown` into one thread in #bot-backchannel
(no mentions, so no bot is triggered), reads the messages back, and compares the blocks
Slack produced with what the sample must look like (bold run, header, table, divider,
link). Probe messages are deleted afterwards unless --keep is given.

    python3 bin/format_selfcheck.py            # exit 0 = every sample rendered as expected
    python3 bin/format_selfcheck.py --keep     # leave the thread so a human can look at it
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import acp_common as ac  # noqa: E402
import slack_format  # noqa: E402

# name, raw text as a model might write it, facts that must hold for the rendered blocks
SAMPLES = [
    ("标准粗体", "**结论：**通过", ["bold:结论："]),
    ("单星号粗体（旧写法）", "这是 *重点* 内容", ["bold:重点", "!italic"]),
    ("粗体内侧英文标点", "前文**(括号)**后文，**结论:**后文，**90%**后文", ["bold:(括号)", "bold:结论:", "bold:90%", "!literal:**"]),
    ("粗体包代码", "前文**`code`**后文", ["code:code", "!literal:**"]),
    ("标题", "# 一级标题\n正文\n## **二、证据**\n正文", ["header:一级标题", "header:二、证据"]),
    ("表格紧贴上一行", "紧贴上一行\n| 需求 | 现状 |\n|---|---|\n| 64 并发 | 16 |\n| 签字 | **无校验** |", ["table:3x2"]),
    ("长单元格表格", "| 项 | 说明 |\n| --- | --- |\n| A | " + "很长的说明" * 20 + " |\n| B | 第一行<br>第二行 |", ["table:3x2"]),
    ("两张表", "第一张\n| a | b |\n|---|---|\n| 1 | 2 |\n第二张\n| c | d |\n|---|---|\n| 3 | 4 |", ["table:2x2", "tables:2"]),
    ("分隔线紧贴文字", "上一段\n---\n下一段", ["divider", "!header:上一段"]),
    ("链接两种写法", "见 [文档](https://docs.slack.dev/) 和 <https://slack.com|官网>", ["link:文档", "link:官网"]),
    ("列表", "清单：\n• 第一条\n• 第二条\n1. 有序一\n2. 有序二", ["list:bullet", "list:ordered"]),
    ("代码块", "说明\n```python\nx = a * b * c  # **不加粗**\n```\n结束", ["pre:x = a * b * c  # **不加粗**"]),
    ("超长回复不截断", "\n\n".join(f"第 {i} 段：" + "内容各不相同" * 60 + str(i) for i in range(60)), ["parts>1", "all:第 59 段："]),
]


def facts(messages: list[dict]) -> dict:
    out = {"bold": [], "italic": [], "code": [], "link": [], "header": [], "table": [],
           "list": [], "pre": [], "literal": [], "divider": 0, "text": ""}

    def walk(el):
        t = el.get("type")
        if t == "text":
            style = el.get("style") or {}
            txt = el.get("text") or ""
            out["text"] += txt
            if style.get("bold"):
                out["bold"].append(txt.strip())
            if style.get("italic"):
                out["italic"].append(txt.strip())
            if style.get("code"):
                out["code"].append(txt.strip())
            if not style and "**" in txt:
                out["literal"].append("**")
        elif t == "link":
            out["link"].append(el.get("text") or el.get("url") or "")
            out["text"] += el.get("text") or ""
        elif t == "rich_text_list":
            out["list"].append(el.get("style") or "")
        elif t == "rich_text_preformatted":
            out["pre"].append("".join(x.get("text") or "" for x in el.get("elements") or []).strip())
        for child in el.get("elements") or []:
            walk(child)

    for msg in messages:
        for block in msg.get("blocks") or []:
            t = block.get("type")
            if t == "header":
                title = (block.get("text") or {}).get("text") or ""
                out["header"].append(title)
                out["text"] += title
            elif t == "table":
                rows = block.get("rows") or []
                out["table"].append(f"{len(rows)}x{len(rows[0]) if rows else 0}")
            elif t == "divider":
                out["divider"] += 1
            else:
                walk(block)
    return out


def check(want: str, got: dict, parts: int) -> bool:
    neg = want.startswith("!")
    want = want.lstrip("!")
    key, _, val = want.partition(":")
    if want == "parts>1":
        ok = parts > 1
    elif key == "tables":
        ok = len(got["table"]) == int(val)
    elif key == "divider":
        ok = got["divider"] >= 1
    elif key == "all":
        ok = val in got["text"]
    elif key in ("italic", "literal") and not val:
        ok = bool(got[key])
    else:
        ok = val in got.get(key, [])
    return ok != neg


def main() -> int:
    keep = "--keep" in sys.argv
    bot = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--bot=")), "agy")
    home = Path(os.environ.get("OPENAB_HOME") or ac.ROOT)
    token = (home / f"{bot}-bot.token").read_text().strip()
    channel = json.loads((home / "state" / "backchannel.json").read_text())["channel_id"]
    root = ac.slack_api(token, "chat.postMessage",
                        {"channel": channel, "text": "排版渲染自检（程序自动发的，不用回复）"})
    if not root.get("ok"):
        print("发不出自检消息：", root.get("error"))
        return 2
    rts = root["ts"]
    failed = 0
    for name, raw, wants in SAMPLES:
        before = time.time()
        first = ac.post_markdown(token, channel, rts, raw)
        time.sleep(1.5)
        back = ac.slack_api(token, "conversations.replies",
                            {"channel": channel, "ts": rts, "oldest": f"{before - 2:.6f}", "limit": 50}, get=True)
        mine = [m for m in back.get("messages") or [] if m.get("ts") != rts and float(m.get("ts") or 0) >= before - 2]
        got = facts(mine)
        bad = [w for w in wants if not check(w, got, len(mine))]
        if not first.get("ok"):
            bad.insert(0, f"post failed: {first.get('error')}")
        print(("通过 " if not bad else "不通过 ") + name + ("" if not bad else f"  未满足：{bad}  实际：" + json.dumps(
            {k: v for k, v in got.items() if k != "text" and v}, ensure_ascii=False)[:400]))
        failed += bool(bad)
    if not keep:
        back = ac.slack_api(token, "conversations.replies", {"channel": channel, "ts": rts, "limit": 200}, get=True)
        for msg in reversed(back.get("messages") or []):
            ac.slack_api(token, "chat.delete", {"channel": channel, "ts": msg.get("ts")})
            time.sleep(0.4)
    else:
        link = ac.slack_api(token, "chat.getPermalink", {"channel": channel, "message_ts": rts}, get=True)
        print("自检串：", link.get("permalink") or rts)
    print(f"结果：{len(SAMPLES) - failed}/{len(SAMPLES)} 通过")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

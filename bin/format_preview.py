#!/usr/bin/env python3
"""Preview the new in-thread rendering. Default is a DRY RUN (prints payload sizes, no
Slack calls). With --post it starts ONE new thread in BOTS_CHANNEL_ID as the Claude bot,
exactly like OpenAB 0.10 sends: blocks=[{"type":"markdown"}] + full text fallback;
content >11,900 chars continues as reply messages inside that same thread. No Canvas."""
import json, os, sys, urllib.request
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import slack_format

HOME = Path(os.environ.get("OPENAB_HOME", "/home/ubuntu/ai-group-chat"))
CHANNEL = os.environ.get("BOTS_CHANNEL_ID", "C0EXAMPLE004")

SAMPLE = """*【格式预览】这是一条测试消息，可直接删除*

### 一、标题与加粗
mrkdwn 写法 *单星号加粗* 和标准写法 **双星号加粗**，斜体 _补充说明_，`行内代码`，[链接](https://slack.com)。

### 二、列表
结论如下：
1. 第一项：通过率*100%*。
2. 第二项
   - 子项 A
   - 子项 B
• 圆点列表一
• 圆点列表二

### 三、表格
| 维度 | 条数 | 说明 |
|---|---|---|
| 功能 | 111 | **主体** |
| 健壮 | 7 | 异常输入 |
| 稳定 | 4 | 长跑 |

### 四、代码块
```python
def hello():
    print("你好")
```

### 五、长文本（总长约 15000 字，会在本线程内自动续发）
"""


def build() -> list[str]:
    body = SAMPLE + "\n".join(f"{i}. 这是第 {i} 段长文本，用来验证超过一万二千字时会在同一线程里续发，而不是生成 Canvas。" * 2 for i in range(1, 140))
    text = slack_format.normalize(body)
    return slack_format.split_for_slack(text, 11900)


def call(token, method, payload):
    req = urllib.request.Request("https://slack.com/api/" + method, json.dumps(payload).encode(),
                                 {"Authorization": "Bearer " + token, "Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def main():
    parts = build()
    payloads = [{"channel": CHANNEL, "text": p, "blocks": [{"type": "markdown", "text": p}]} for p in parts]
    for i, p in enumerate(payloads):
        print(f"part {i + 1}: {len(p['text'])} chars, blocks={len(p['blocks'])}, markdown_len={len(p['blocks'][0]['text'])} (<=12000)")
    if "--post" not in sys.argv:
        print("dry run only; add --post to send")
        return
    token = (HOME / "claude-bot.token").read_text().strip()
    first = call(token, "chat.postMessage", payloads[0])
    print("thread", first.get("ok"), first.get("ts"), first.get("error", ""))
    for p in payloads[1:]:
        if first.get("ok"):
            r = call(token, "chat.postMessage", {**p, "thread_ts": first["ts"]})
            print("reply", r.get("ok"), r.get("error", ""))


if __name__ == "__main__":
    main()

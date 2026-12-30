#!/usr/bin/env python3
"""团队分工。队长已经决定要分工之后才运行。脚本不判断该不该发起。"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import debate as D
import debate_session as S

ITEM_RE = re.compile(r"(?:子任务|补充)\s*[:：]\s*(.+)")
ASSIGN_RE = re.compile(r"派给\s*@?([A-Za-z0-9_\-\u4e00-\u9fff]+)\s*[:：]\s*(.+)")
REVIEW_RE = re.compile(r"审核\s*@([A-Za-z0-9_\-\u4e00-\u9fff]+)\s*[:：]\s*「([^」]{2,160})」\s*[;；]?\s*(.*)")


def ledger(ts: str) -> Path:
    stem = str(ts).split(".", 1)[0]
    return D.WS / f"COLLAB_{stem}.md"


def append(ts: str, text: str) -> None:
    path = ledger(ts)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(f"# 团队分工 thread_ts={ts}\n\n过程只记在本文件，不发到 Slack。\n", encoding="utf-8")
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("\n" + text.rstrip() + "\n")


def lines_of(reply: str) -> list[str]:
    out = []
    for line in (reply or "").splitlines():
        m = ITEM_RE.search(line.strip())
        if m:
            text = m.group(1).strip()
            if text and text not in out:
                out.append(text)
    return out


def conduct(ts: str, task: str) -> Path:
    os.environ["OPENAB_DEBATE_THREAD"] = ts
    captain = S.captain_of(ts)
    os.environ["OPENAB_BOT"] = captain
    alive, dead = S.living(S.TEAM)
    if captain not in alive:
        alive.insert(0, captain)
    append(ts, f"\n# 分工 {D.now()}\n\n任务：{task}\n\n队长：{D.DISPLAY.get(captain, captain)}\n")
    for name, why in dead:
        append(ts, f"- 开场不在 {D.DISPLAY.get(name, name)}：{why}")
    append(ts, "当前团队：" + (S.names_for(alive) or "无"))
    S.mark(ts, [], "", "队长正在拆任务")

    split = S.ask_one(ts, captain, (
        f"你是队长。任务：{task}\n"
        "把任务拆成可以分给不同成员做的子任务。不要自己把活全揽下。\n"
        "每件一行：子任务：<一件具体的事>\n"
        "至少两件。不要写解释。"
    ), "队长拆任务")
    items = lines_of(split)
    if len(items) < 2:
        items = items or [task]
    append(ts, "队长拆出的子任务：\n" + "\n".join(f"{i}. {t}" for i, t in enumerate(items, 1)))

    def supplement(bot: str) -> str:
        shown = "\n".join(f"{i}. {t}" for i, t in enumerate(items, 1))
        return (
            f"【补充子任务】任务：{task}\n队长已经拆成：\n{shown}\n"
            "你可以补充还没覆盖到的事。没有要补的，只写：没有补充\n"
            "有要补的，每件一行：补充：<一件具体的事>"
        )

    extras = S.ask_all(ts, [b for b in alive if b != captain], supplement, "成员补充子任务")
    proposed = []
    for bot, reply in extras.items():
        for text in lines_of(reply):
            proposed.append((bot, text))
    accepted = list(items)
    if proposed:
        listing = "\n".join(f"{i}. {text}（{D.DISPLAY[bot]}）" for i, (bot, text) in enumerate(proposed, 1))
        judged = S.ask_one(ts, captain, (
            f"任务：{task}\n成员补充了这些子任务。偏出任务的否认，没偏的承认。\n"
            "每条一行：承认：<原文>\n或：否认：<原文>｜原因：<一句话>\n\n" + listing
        ), "队长审核补充")
        for bot, text in proposed:
            row = next((ln for ln in judged.splitlines() if text[:12] in ln or text in ln), "")
            if row.startswith("承认") or not row:
                accepted.append(text)
                append(ts, f"- 收进清单：{text}（{D.DISPLAY[bot]}）")
            else:
                why = row.split("原因：", 1)[-1].strip() if "原因" in row else "偏出任务"
                append(ts, f"- 不收：{text}（{D.DISPLAY[bot]}）原因：{why}")
    else:
        append(ts, "- 没有成员补充。")
    append(ts, "\n定稿子任务：\n" + "\n".join(f"{i}. {t}" for i, t in enumerate(accepted, 1)))

    names = S.names_for(alive)
    shown = "\n".join(f"{i}. {t}" for i, t in enumerate(accepted, 1))
    assigned_reply = S.ask_one(ts, captain, (
        f"你是队长。把下面每件派给当前团队里的一个人。不要全部派给自己。\n"
        f"成员：{names}\n{shown}\n"
        "每件一行：派给 @名字：<子任务原文>"
    ), "队长派活")
    plan = []
    for line in assigned_reply.splitlines():
        m = ASSIGN_RE.search(line.strip())
        if not m:
            continue
        who = S.canon(m.group(1))
        if who in alive:
            plan.append((who, m.group(2).strip()))
    if not plan:
        plan = [(alive[i % len(alive)], text) for i, text in enumerate(accepted)]
        append(ts, "- 队长没有派成，按成员轮流派下，避免堆在一个人身上。")
    if len({who for who, _ in plan}) == 1 and len(plan) > 1 and len(alive) > 1:
        again = S.ask_one(ts, captain, (
            "上一次把活派给了同一个人。请改派，至少两个人。\n"
            f"成员：{names}\n" + "\n".join(f"- {text}" for _w, text in plan) +
            "\n每件一行：派给 @名字：<子任务原文>"
        ), "队长改派")
        replanned = []
        for line in again.splitlines():
            m = ASSIGN_RE.search(line.strip())
            if m and S.canon(m.group(1)) in alive:
                replanned.append((S.canon(m.group(1)), m.group(2).strip()))
        if len({who for who, _ in replanned}) > 1:
            plan = replanned
    append(ts, "\n派工：\n" + "\n".join(f"- {D.DISPLAY[who]}：{text}" for who, text in plan))

    results = []
    for index, (who, text) in enumerate(plan, 1):
        S.mark(ts, [], who, f"正在做子任务 {index}/{len(plan)}")
        done = S.ask_one(ts, who, (
            f"【做子任务】总任务：{task}\n你负责：{text}\n"
            "把成果写出来。格式：成果：<你做成了什么，关键结论>"
        ), f"完成子任务 {D.DISPLAY[who]}")
        append(ts, f"\n### 子任务 {index} · {D.DISPLAY[who]}\n\n事项：{text}\n\n成果：\n{done}\n")
        others = [b for b in alive if b != who]

        def review(bot: str, text=text, done=done, who=who) -> str:
            return (
                f"【审核】总任务：{task}\n{D.DISPLAY[who]} 做的事：{text}\n成果全文：\n{done}\n"
                "同意就只写：没问题\n"
                f"有问题必须写成：审核 @{D.DISPLAY[who]}：「成果里的一句」；有问题，因为<一句话>"
            )

        reviews = S.ask_all(ts, others, review, f"审核 {D.DISPLAY[who]}")
        notes = []
        for bot, reply in reviews.items():
            if S.skipped(reply) or S.agrees(reply):
                continue
            for line in reply.splitlines():
                m = REVIEW_RE.search(line.strip())
                if m and S.canon(m.group(1)) == who:
                    notes.append((bot, m.group(2).strip(), m.group(3).strip() or "未写理由"))
        if notes:
            rows = "\n".join(f"- {D.DISPLAY[b]}：「{q}」{why}" for b, q, why in notes)
            append(ts, "审核意见：\n" + rows)
            closing = S.ask_one(ts, who, (
                f"下面是别人对你这个成果的审核。只有你能关闭。\n{rows}\n"
                "每一条一行：接受 @审核者：<一句话>\n或：不接受 @审核者：<一句话>"
            ), f"关闭审核 {D.DISPLAY[who]}")
            append(ts, f"完成人的关闭：\n{closing}")
        else:
            append(ts, "- 审核：没有人对这个成果提出具体问题。")
        results.append((who, text, done, notes))
        S.mark(ts, [w for w, _t in plan[:index]], "", f"子任务 {index}/{len(plan)} 已审核")

    summary = ["# 分工结果", "", f"任务：{task}", ""]
    for who, text, _done, notes in results:
        summary.append(f"- {D.DISPLAY[who]}：{text}。审核 {len(notes)} 条。")
    append(ts, "\n## 任务汇报\n\n" + "\n".join(summary))
    S.mark(ts, [w for w, _t in plan], "", "分工结果已写入文件")
    print(f"COLLAB {ledger(ts)}")
    return ledger(ts)


def main() -> int:
    conduct(D.norm_ts(sys.argv[1]), sys.argv[2])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

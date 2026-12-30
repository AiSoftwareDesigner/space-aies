#!/usr/bin/env python3
"""按《团队辩论合作》skill 执行。旧 debate.py 命令保留，本文件只新增入口。"""
from __future__ import annotations

import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import debate as D

EVIDENCE = re.compile(r"证据\s*[:：]\s*\S+")
TOPIC_RE = re.compile(r"(?:议题|子任务|补充)\s*[:：]\s*(.+)")
REBUT_RE = re.compile(
    r"反驳\s*@([A-Za-z0-9_\-\u4e00-\u9fff]+)\s*[:：]\s*「([^」]{2,200})」\s*[;；]?(.*)"
)


def opening_team(ts: str) -> list[str]:
    """临时团队：优先 THREAD_*_TEAM.json 锁定名单；否则开串消息里 @ 到的 bot。"""
    import re
    import captains
    locked = D.thread_local_bots(ts)
    if locked is not None:
        if not locked:
            raise SystemExit(
                f"skill: 线程 {ts} 有锁定 TEAM.json，但本机成员为空；禁止回退到开串 @ 全员"
            )
        return list(locked)
    channel = D._debate_channel(ts)
    token = captains.my_token() or ""
    if not token:
        for item in __import__("json").loads((D.ROOT / "bots.json").read_text(encoding="utf-8")):
            path = D.ROOT / f"{item.get('token','')}-bot.token"
            if path.is_file():
                token = path.read_text(encoding="utf-8").strip()
                if token:
                    break
    if not (channel and token):
        raise SystemExit(f"skill: 线程 {ts} 没有频道，读不到开串消息，无法确定临时团队")
    import acp_common
    got = acp_common.slack_api(token, "conversations.replies", {"channel": channel, "ts": ts, "limit": 1}, get=True)
    msgs = got.get("messages") or []
    if not msgs:
        raise SystemExit(f"skill: 读不到开串消息 {ts}：{got.get('error')}")
    # Prefer first matching name per uid to avoid chatgpt/codex-new collision inflate
    idmap = captains.bot_ids() or {}
    by_id: dict[str, str] = {}
    for name, uid in idmap.items():
        uid = str(uid)
        if uid not in by_id:
            by_id[uid] = str(name)
    team = []
    for uid in re.findall(r"<@(U[A-Z0-9]+)>", msgs[0].get("text") or ""):
        name = by_id.get(uid)
        if name and name not in team:
            team.append(name)
    if not team:
        raise SystemExit("skill: 开串消息没有 @ 到任何 bot，没有临时团队")
    return team


def team(captain: str, ts: str) -> list[str]:
    names = [b for b in opening_team(ts) if b != captain]
    if not names:
        raise SystemExit("skill: 临时团队里除队长外没有其他成员")
    return names


def call(bot: str, text: str) -> str:
    """使用 debate.py 已有的等待：默认 300 秒，服务仍活着则继续等到 15 分钟，再记未完成。"""
    reply = (D._safe_call(bot, text) or "").strip()
    return reply or "（无文字回复）"


def parallel(bots: list[str], prompt_for) -> list[tuple[str, str]]:
    if not bots:
        return []
    with ThreadPoolExecutor(max_workers=len(bots)) as pool:
        return list(pool.map(lambda b: (b, call(b, prompt_for(b))), bots))


def unfinished(reply: str) -> bool:
    text = reply or ""
    return text.startswith(D.ABSENT) or text.startswith("（未完成") or text.startswith("（无文字")


def items_of(reply: str) -> list[str]:
    out = []
    for line in (reply or "").splitlines():
        m = TOPIC_RE.search(line.strip())
        if m:
            text = m.group(1).strip()
            if text and text not in out:
                out.append(text)
    return out


def has_evidence(text: str) -> bool:
    return bool(EVIDENCE.search(text or ""))


def progress(ts: str, done: list[str], current: str, phase: str) -> None:
    done_txt = "、".join(f"R{i} {D.DISPLAY.get(b, b)}" for i, b in enumerate(done, 1)) or "还没有人结束"
    if current:
        n = len(done) + 1
        line = f"已完成 {len(done)} 人（{done_txt}）。正在 R{n} {D.DISPLAY.get(current, current)}：{phase}。"
    else:
        line = f"已完成 {len(done)} 人（{done_txt}）。{phase}。"
    D.append(ts, f"- 进度 {D.now()}：{line[:120]}")
    print("PROGRESS " + line[:120], flush=True)


def conduct(ts: str, task: str, mode: str) -> Path:
    os.environ["OPENAB_DEBATE_THREAD"] = ts
    captain = D.captain_of(ts) or "chatgpt"
    os.environ["OPENAB_BOT"] = captain
    full = opening_team(ts)
    if captain not in full:
        full = [captain, *full]
    alive = [b for b in full if b != captain]
    if not alive:
        raise SystemExit("skill: 临时团队里除队长外没有其他成员")
    kind = "分工" if mode == "collab" else "辩论"
    shown = "、".join(D.DISPLAY.get(b, b) for b in full)
    D.append(ts, f"\n# {kind} {D.now()}\n\n原题：{task}\n\n队长：{D.DISPLAY.get(captain, captain)}\n临时团队（开串消息里 @ 到的人，共 {len(full)} 人）：{shown}")
    try:
        import host_resources
        host_resources.ensure_ledger_stamp(ts)
    except Exception as exc:
        print(f"skill: 队长文件盖章没写入台账：{exc!r}", flush=True)
    progress(ts, [], captain, "拆分")
    label = "子任务" if mode == "collab" else "议题"
    split = call(captain, (
        f"【团队辩论合作】你是队长。原题：{task}\n"
        f"先拆成至少两项{label}。不要自己把结论写完。不要写完成。\n"
        f"每项一行：{label}：<要交付的一件事>"
    ))
    topics = items_of(split) or [task]
    D.append(ts, "队长拆分：\n" + "\n".join(f"{i}. {x}" for i, x in enumerate(topics, 1)))
    shown = "\n".join(f"{i}. {x}" for i, x in enumerate(topics, 1))
    progress(ts, [], "", "对比拆分")
    supplements = parallel(alive, lambda bot: (
        f"【团队辩论合作】原题：{task}\n队长拆分：\n{shown}\n"
        "按自己的理解再拆一次，只补充队长没有的项。没有要补的，整段只写：没问题\n"
        "有缺的，每项一行：补充：<内容>"
    ))
    proposed = []
    for bot, reply in supplements:
        D.record_reply(ts, bot, reply, "成员拆分")
        if unfinished(reply):
            D.append(ts, f"- 未完成：{D.DISPLAY.get(bot, bot)}，对比拆分")
            continue
        if reply.strip() == "没问题" or reply.strip().startswith("没问题"):
            D.append(ts, f"- {D.DISPLAY.get(bot, bot)}：没问题")
            continue
        for text in items_of(reply):
            proposed.append((bot, text))
    accepted = list(topics)
    if proposed:
        listing = "\n".join(f"{i}. {text}（{D.DISPLAY.get(bot, bot)}）" for i, (bot, text) in enumerate(proposed, 1))
        judged = call(captain, (
            f"【团队辩论合作】原题：{task}\n成员补充如下。偏出原题的不纳入，没偏的纳入。\n"
            "每条一行：纳入：<原文>\n或：不纳入：<原文>｜理由：<一句话>\n\n" + listing
        ))
        D.record_reply(ts, captain, judged, "队长对比")
        for bot, text in proposed:
            row = next((ln for ln in judged.splitlines() if text[:16] in ln or text in ln), "")
            if row.startswith("不纳入"):
                why = row.split("理由：", 1)[-1].strip() if "理由" in row else "偏出原题"
                D.append(ts, f"- 不纳入：{text}（{D.DISPLAY.get(bot, bot)}）理由：{why}")
            else:
                accepted.append(text)
                D.append(ts, f"- 纳入：{text}（{D.DISPLAY.get(bot, bot)}）")
    D.append(ts, "定稿：\n" + "\n".join(f"{i}. {x}" for i, x in enumerate(accepted, 1)))
    if mode == "collab":
        _collab_do(ts, task, captain, alive, accepted)
    else:
        for index, topic in enumerate(accepted, 1):
            _debate_topic(ts, task, topic, index, len(accepted), captain, alive)
    report = _report(ts, kind, accepted)
    D.append(ts, "\n## 任务汇报\n\n" + report)
    print("REPORT\n" + report, flush=True)
    print(f"LEDGER {D.ledger(ts)}", flush=True)
    return D.ledger(ts)


def _debate_topic(ts, task, topic, index, total, captain, alive) -> None:
    D.append(ts, f"\n### 议题 {index}/{total}：{topic}\n")
    progress(ts, [], "", "私下理解")
    private = parallel(alive, lambda bot: (
        f"【团队辩论合作】议题：{topic}\n只写给你自己的理解，不超过五句。第一行：理解：\n"
        "不要写给其他成员，不要下团队结论。"
    ))
    for bot, reply in private:
        D.record_reply(ts, bot, reply, f"私下理解·议题{index}")
        if unfinished(reply):
            D.append(ts, f"- 未完成：{D.DISPLAY.get(bot, bot)}，私下理解")
    D.append(ts, "- 私下理解已收。正文不同步给其他成员。")
    spoken = []
    for speaker in alive:
        spoken.append(speaker)
        progress(ts, spoken[:-1], speaker, "发言")
        own = next((r for b, r in private if b == speaker), "")
        speech = call(speaker, (
            f"【团队辩论合作】议题：{topic}\n你自己的理解：{own[:500]}\n"
            "把观点全文说出来。第一行：观点："
        ))
        D.record_reply(ts, speaker, speech, f"发言 {D.DISPLAY.get(speaker, speaker)}")
        D.append(ts, f"\n#### {D.DISPLAY.get(speaker, speaker)} 的发言全文\n\n{speech}\n")
        if unfinished(speech):
            D.append(ts, f"- 未完成：{D.DISPLAY.get(speaker, speaker)}，发言。不进入结论。")
            continue
        others = [b for b in alive if b != speaker]
        progress(ts, spoken[:-1], speaker, "质疑第 1/8 轮")
        rebuts = parallel(others, lambda bot, speech=speech, speaker=speaker: (
            f"【团队辩论合作】议题：{topic}\n发言人：{D.DISPLAY.get(speaker, speaker)}\n发言全文：\n{speech[:2500]}\n"
            "同意则整段只写：没问题\n"
            "不同意必须写成：反驳 @"
            f"{D.DISPLAY.get(speaker, speaker)}：「发言里的原话」；不赞同，因为…；证据：<文件:行号或命令及输出或手册页码或图片路径>\n"
            "没有可核对证据的反驳不要写。"
        ))
        valid = []
        for bot, reply in rebuts:
            D.record_reply(ts, bot, reply, f"对照 {D.DISPLAY.get(speaker, speaker)}")
            if unfinished(reply) or reply.strip().startswith("没问题"):
                if unfinished(reply):
                    D.append(ts, f"- 未完成：{D.DISPLAY.get(bot, bot)}，对照")
                continue
            for line in reply.splitlines():
                m = REBUT_RE.search(line.strip())
                if not m or not has_evidence(line):
                    if "反驳" in line:
                        D.append(ts, f"- 不入账：{D.DISPLAY.get(bot, bot)} 的反驳缺少原话或可核对证据")
                    continue
                quote = m.group(2).strip()
                if re.sub(r"\s+", "", quote) not in re.sub(r"\s+", "", speech):
                    D.append(ts, f"- 不入账：{D.DISPLAY.get(bot, bot)} 的原话不在发言全文里")
                    continue
                valid.append((bot, quote, m.group(3).strip()))
        if not valid:
            D.append(ts, f"\n#### 结论 · {D.DISPLAY.get(speaker, speaker)}\n\n没有带证据的合格反驳。结论采用发言全文。\n")
            continue
        for bot, quote, reason in valid:
            D.append(ts, f"- 反驳 {D.DISPLAY.get(bot, bot)} → {D.DISPLAY.get(speaker, speaker)}：「{quote}」{reason}")
        progress(ts, spoken[:-1], speaker, "听审")
        heard = parallel(others, lambda bot, valid=valid, speaker=speaker: (
            "【团队辩论合作】核对下面每条反驳的证据是否打得开、是否支撑立场。"
            "每条一行：赞同 @被反驳的人：<原话>\n或：不赞同 @被反驳的人：<原话>，因为…\n\n"
            + "\n".join(f"反驳者 {D.DISPLAY.get(b, b)}：「{q}」{r}" for b, q, r in valid)
        ))
        for bot, reply in heard:
            D.record_reply(ts, bot, reply, f"听审 {D.DISPLAY.get(speaker, speaker)}")
        rows = "\n".join(f"- {D.DISPLAY.get(b, b)}：「{q}」{r}" for b, q, r in valid)
        progress(ts, spoken[:-1], speaker, "关闭")
        closing = call(speaker, (
            f"【团队辩论合作】下面是对你的反驳。只有你能关闭。每条一行："
            f"接受 @反驳者：<一句话>\n或：不接受 @反驳者：<一句话>\n\n{rows}"
        ))
        D.record_reply(ts, speaker, closing, f"关闭 {D.DISPLAY.get(speaker, speaker)}")
        D.append(ts, f"关闭：\n{closing}")
        progress(ts, spoken[:-1], captain, "写结论")
        conclusion = call(captain, (
            f"【团队辩论合作】议题：{topic}\n发言人：{D.DISPLAY.get(speaker, speaker)}\n"
            f"发言：{speech[:800]}\n反驳：\n{rows}\n关闭：{closing[:800]}\n"
            "只写这个人的结论，不超过五句。被明确不接受且听审多数否认的内容不要写进结论。"
        ))
        D.append(ts, f"\n#### 结论 · {D.DISPLAY.get(speaker, speaker)}\n\n{conclusion}\n")
    progress(ts, spoken, "", f"议题 {index}/{total} 已结束")


def _collab_do(ts, task, captain, alive, items) -> None:
    shown = "\n".join(f"{i}. {x}" for i, x in enumerate(items, 1))
    names = "、".join(D.DISPLAY.get(b, b) for b in alive)
    progress(ts, [], captain, "做子任务")
    assigned = call(captain, (
        f"【团队辩论合作】把每项派给不同成员，不要全派给自己。成员：{names}\n{shown}\n"
        "每项一行：派给 @名字：<子任务原文>"
    ))
    D.record_reply(ts, captain, assigned, "派工")
    D.append(ts, "派工：\n" + assigned)
    plan = []
    for i, text in enumerate(items):
        who = alive[i % len(alive)] if alive else captain
        for line in assigned.splitlines():
            if text[:12] in line:
                for bot in alive:
                    if D.DISPLAY.get(bot, bot) in line or bot in line.lower():
                        who = bot
                        break
        plan.append((who, text))
    results = parallel([w for w, _ in plan], lambda bot, plan=plan: (
        "【团队辩论合作】你负责下面这些子任务。每项第一行写：成果：\n"
        + "\n".join(t for w, t in plan if w == bot)
    ))
    by = {b: r for b, r in results}
    for who, text in plan:
        reply = by.get(who, "（无文字回复）")
        D.record_reply(ts, who, reply, "成果")
        if unfinished(reply):
            D.append(ts, f"- 未完成：{D.DISPLAY.get(who, who)}，做子任务 {text}")
        else:
            D.append(ts, f"\n### 子任务 · {D.DISPLAY.get(who, who)}\n\n事项：{text}\n\n{reply}\n")


def _report(ts, kind, items) -> str:
    return "\n".join([
        f"{kind}。",
        f"定稿 {len(items)} 项。",
        "各项结论见台账对应节。未返回的人已在台账记为未完成。",
        f"台账：{D.ledger(ts)}",
    ])


def main(argv: list[str]) -> int:
    ts = D.norm_ts(argv[1])
    mode = argv[2] if len(argv) > 2 and argv[2] in ("debate", "collab") else "debate"
    task = argv[3] if len(argv) > 3 else argv[2]
    conduct(ts, task, mode)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

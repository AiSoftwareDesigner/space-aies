#!/usr/bin/env python3
"""按架构九点跑一场辩论。队长点名，脚本只执行，进度写明 R 几和当前是谁。"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import debate as D

TEAM = ["antigravity", "chatgpt", "claude", "cursor", "geminiweb", "chatgptweb"]
DEPTH = {"low": 4, "mid": 8, "high": 16}
REBUT_RE = re.compile(
    r"反驳\s*@([A-Za-z0-9_\-\u4e00-\u9fff]+)\s*[:：]\s*「([^」]{4,160})」\s*[;；]?\s*(.*)"
)
CLOSE_RE = re.compile(r"(接受|不接受)\s*@([A-Za-z0-9_\-\u4e00-\u9fff]+)")
PICK_RE = re.compile(r"下一位\s*[:：]\s*([A-Za-z0-9_\-\u4e00-\u9fff]+)")


def living(names: list[str]) -> tuple[list[str], list[tuple[str, str]]]:
    alive, dead = [], []
    for name in names:
        ok, why = D.check_member_health(name)
        if ok:
            alive.append(name)
        else:
            dead.append((name, why))
    return alive, dead


def level_of(ts: str) -> str:
    try:
        import debate_mode
        lv = debate_mode.level(ts)
    except Exception:
        lv = "mid"
    return lv if lv in DEPTH else "mid"


def captain_of(ts: str) -> str:
    name = D.captain_of(ts) or "claude"
    return name if name in D.DISPLAY else "claude"


def ask_one(ts: str, bot: str, prompt: str, phase: str) -> str:
    reply = (D._safe_call(bot, prompt) or "").strip() or "（无文字回复）"
    D.record_reply(ts, bot, reply, phase)
    if reply.startswith(D.ABSENT):
        side = D.load_side(ts)
        D.mark_absent(ts, side, bot, phase, reply)
        D.save_side(ts, side)
    elif reply.startswith("（未完成："):
        D.append(ts, f"- 未完成 {D.DISPLAY[bot]}（{phase}）{D.now()}：活着，不记缺席")
    return reply


def ask_all(ts: str, bots: list[str], prompt_for, phase: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for bot, reply in D._parallel(bots, prompt_for):
        reply = (reply or "").strip() or "（无文字回复）"
        D.record_reply(ts, bot, reply, phase)
        out[bot] = reply
        if reply.startswith(D.ABSENT):
            side = D.load_side(ts)
            D.mark_absent(ts, side, bot, phase, reply)
            D.save_side(ts, side)
        elif reply.startswith("（未完成："):
            D.append(ts, f"- 未完成 {D.DISPLAY[bot]}（{phase}）{D.now()}：活着，不记缺席")
    return out


def canon(name: str) -> str:
    raw = re.sub(r"\s+", "", name or "").lower().replace("_", "")
    for bot, label in D.DISPLAY.items():
        if raw in {bot, label.lower(), label.lower().replace("-leishen", "")}:
            return bot
    return D.ALIASES.get(raw, raw)


def skipped(reply: str) -> bool:
    return (reply or "").startswith((D.ABSENT, "（未完成：", "（无文字"))


def agrees(reply: str) -> bool:
    lines = [ln.strip() for ln in (reply or "").splitlines() if ln.strip()]
    return bool(lines) and all(ln.startswith("没问题") for ln in lines)


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def names_for(bots: list[str]) -> str:
    return "、".join(D.DISPLAY[b] for b in bots)


def format_progress(done: list[str], current: str, phase: str, round_i: int = 0, depth: int = 0) -> str:
    """One line a person can read to see the debate has not hung."""
    done_txt = "、".join(f"R{i} {D.DISPLAY[b]}" for i, b in enumerate(done, 1)) or "还没有人结束"
    if current:
        n = done.index(current) + 1 if current in done else len(done) + 1
        step = f"质疑第 {round_i}/{depth} 轮" if round_i else phase
        return f"已完成 {len(done)} 人（{done_txt}）。正在 R{n} {D.DISPLAY[current]}：{step}。"
    return f"已完成 {len(done)} 人（{done_txt}）。{phase}。"


def mark(ts: str, done: list[str], current: str, phase: str, round_i: int = 0, depth: int = 0) -> str:
    text = format_progress(done, current, phase, round_i, depth)[:120]
    D.append(ts, f"- 进度 {D.now()}：{text}")
    try:
        import acp_common as ac
        ac.set_current(ts, text)
    except Exception:
        pass
    return text


def parse_rebuttals(bot: str, reply: str, speech: str, speaker: str) -> tuple[list[tuple[str, str]], str]:
    """Hits are (quote, reason) aimed at the current speaker. Fault means the reply is not a rebuttal."""
    if skipped(reply) or agrees(reply):
        return [], ""
    hits, faults, matched = [], [], False
    speaker_name = D.DISPLAY[speaker]
    for line in reply.splitlines():
        m = REBUT_RE.search(line.strip())
        if not m:
            continue
        matched = True
        target = canon(m.group(1))
        quote, reason = m.group(2).strip(), (m.group(3).strip() or "未写理由")
        if target != speaker:
            faults.append(f"这一轮只能反驳当前发言人 {speaker_name}")
            continue
        if _compact(quote) not in _compact(speech):
            faults.append(f"「{quote[:36]}」不是 {speaker_name} 这篇发言里的原话")
            continue
        hits.append((quote, reason))
    if not matched:
        return [], "没有写成「反驳 @发言人：「他的原话」；不赞同，因为…」。复述自己的观点或套模板都不算反驳"
    if faults and not hits:
        return [], "；".join(faults)
    return hits, ""


def pick_next(ts: str, captain: str, remaining: list[str]) -> str:
    prompt = (
        "你是队长。下面这些成员还没有对当前议题发言：" + names_for(remaining) + "\n"
        "一次只点一个人。只写一行：下一位：<名字>\n"
        "名字必须是上面其中之一。"
    )
    for _ in range(2):
        reply = ask_one(ts, captain, prompt, "队长点名")
        named = ""
        m = PICK_RE.search(reply or "")
        if m:
            named = canon(m.group(1))
        if named not in remaining:
            for bot in remaining:
                if D.DISPLAY[bot] in (reply or ""):
                    named = bot
                    break
        if named in remaining:
            return named
        prompt += "\n上一条没有点中还没发言的人。请只写：下一位：<名字>"
    D.append(ts, f"- 队长点名失败 {D.now()}：还没发言的人 {names_for(remaining)}")
    return ""


def drifted(ts: str, captain: str, topic: str, recent: str) -> bool:
    reply = ask_one(ts, captain, (
        f"议题：{topic}\n最近的质疑：\n{recent}\n"
        "你只判断有没有离开这个议题。只写一行：仍在议题\n或：偏离：<一句话>"
    ), "队长看是否偏题")
    first = next((ln.strip() for ln in reply.splitlines() if ln.strip()), "")
    return first.startswith("偏离")


def one_topic(ts: str, topic: str, alive: list[str], captain: str, depth: int) -> list[dict]:
    D.append(ts, f"\n### 议题：{topic}\n\n质疑上限：{depth} 轮\n")
    reports: list[dict] = []
    private: dict[str, str] = {}
    mark(ts, [], "", "私下理解尚未开始")
    for bot in alive:
        mark(ts, [], bot, "私下理解")
        private[bot] = ask_one(ts, bot, (
            f"【自己先想】议题：{topic}\n"
            "只写给你自己的理解，不超过五句。这不会同步给别人。\n"
            "格式：理解：<你的理解>"
        ), "私下理解")
    D.append(ts, "- 每人已各自理解。理解正文不写入公开过程。")
    mark(ts, [], "", "私下理解已完成，等待队长点名")

    spoken: list[str] = []
    while len(spoken) < len(alive):
        remaining = [b for b in alive if b not in spoken]
        mark(ts, spoken, "", "队长正在点名")
        speaker = pick_next(ts, captain, remaining)
        if not speaker:
            break
        spoken.append(speaker)
        done = spoken[:-1]
        mark(ts, done, speaker, "发言")
        speech = ask_one(ts, speaker, (
            f"【发言】议题：{topic}\n"
            f"你自己的理解（只有你看得到）：{private.get(speaker, '')}\n"
            "把你的观点全文说出来。格式：观点：<你的观点>"
        ), f"发言 {D.DISPLAY[speaker]}")
        D.append(ts, f"\n#### {D.DISPLAY[speaker]} 的发言全文\n\n{speech}\n")
        if skipped(speech):
            D.append(ts, f"- {D.DISPLAY[speaker]} 没有形成发言，过程记一笔，不进入结论。")
            reports.append({"speaker": speaker, "conclusion": "没有形成发言。", "process": []})
            mark(ts, spoken, "", f"R{len(spoken)} {D.DISPLAY[speaker]} 未形成发言")
            continue

        others = [b for b in alive if b != speaker]
        open_hits: list[tuple[str, str, str]] = []
        accepted: list[tuple[str, str, str]] = []
        denied: list[tuple[str, str, str]] = []
        supporters: dict[str, set[str]] = {}
        for round_i in range(1, depth + 1):
            mark(ts, spoken[:-1], speaker, "质疑", round_i, depth)
            base = speech if not open_hits else "\n".join(
                f"- {D.DISPLAY[src]} 反驳「{quote}」：{reason}。发言人尚未接受。"
                for src, quote, reason in open_hits
            )

            def rebut_prompt(bot: str, extra: str = "") -> str:
                return (
                    f"【质疑第 {round_i} 轮】议题：{topic}\n"
                    f"当前发言人：{D.DISPLAY[speaker]}\n"
                    f"你自己的理解（只有你看得到）：{private.get(bot, '')}\n"
                    f"发言全文：\n{speech}\n\n"
                    + (f"尚未关闭的质疑：\n{base}\n\n" if open_hits else "")
                    + "同意就只写：没问题\n"
                    + f"不同意必须写成：反驳 @{D.DISPLAY[speaker]}：「他的原话」；不赞同，因为<一句话>\n"
                    + "原话必须出现在发言全文里。不要复述你自己的观点，不要套模板。\n"
                    + (f"你上一条不合格：{extra}\n请重写。\n" if extra else "")
                )

            answered = ask_all(ts, others, rebut_prompt, f"质疑{round_i} {D.DISPLAY[speaker]}")
            bad = {}
            parsed: dict[str, list[tuple[str, str]]] = {}
            for bot, reply in answered.items():
                hits, fault = parse_rebuttals(bot, reply, speech, speaker)
                if fault:
                    bad[bot] = fault
                else:
                    parsed[bot] = hits
            if bad:
                redone = ask_all(ts, list(bad), lambda b: rebut_prompt(b, bad.get(b, "")), f"质疑{round_i}重写 {D.DISPLAY[speaker]}")
                for bot, reply in redone.items():
                    hits, fault = parse_rebuttals(bot, reply, speech, speaker)
                    answered[bot] = reply
                    if fault:
                        parsed[bot] = []
                        D.append(ts, f"- 反驳不合格 {D.DISPLAY[bot]}：{fault}")
                    else:
                        parsed[bot] = hits

            fresh = [(bot, quote, reason) for bot, hits in parsed.items() for quote, reason in hits]
            heard = "\n".join(f"- {D.DISPLAY[bot]}：{' '.join(reply.split())}" for bot, reply in answered.items())
            D.append(ts, f"\n质疑第 {round_i} 轮，所有人听到：\n\n{heard}\n")
            if not fresh and not open_hits:
                break

            def side_prompt(bot: str) -> str:
                rows = "\n".join(f"- {D.DISPLAY[src]} 反驳「{quote}」；不赞同，因为{reason}" for src, quote, reason in fresh)
                return (
                    f"【听审】议题：{topic}\n这些质疑所有人都听到了：\n{rows or '（这一轮没有新的合格反驳）'}\n"
                    f"你可以表态。赞同就写：赞同 @{D.DISPLAY[speaker]}：我也赞同 @反驳者 的「原话」\n"
                    "不赞同就写：不赞同 @发言人：<一句话>\n没有要补充就写：没问题"
                )

            if fresh:
                mark(ts, spoken[:-1], speaker, "听审", round_i, depth)
            chorus = ask_all(ts, others, side_prompt, f"听审{round_i} {D.DISPLAY[speaker]}") if fresh else {}
            if chorus:
                D.append(ts, "听审：\n" + "\n".join(f"- {D.DISPLAY[b]}：{' '.join(t.split())[:300]}" for b, t in chorus.items()))

            pending = open_hits + fresh
            mark(ts, spoken[:-1], speaker, "关闭质疑", round_i, depth)
            close_rows = "\n".join(f"- {D.DISPLAY[src]} 反驳你的原话「{quote}」。理由：{reason}" for src, quote, reason in pending)
            closing = ask_one(ts, speaker, (
                f"【关闭质疑】议题：{topic}\n下面每条都是点名你的，而且所有人都听到了。只有你能关闭。\n{close_rows}\n"
                "每一条一行：接受 @反驳者：「原话」<一句话>\n或：不接受 @反驳者：「原话」<一句话>"
            ), f"关闭{round_i} {D.DISPLAY[speaker]}")
            still = []
            for src, quote, reason in pending:
                decision = ""
                matched = []
                for line in closing.splitlines():
                    m = CLOSE_RE.search(line.strip())
                    if m and canon(m.group(2)) == src and quote[:12] in line:
                        matched.append(m.group(1))
                if len(matched) == 1:
                    decision = matched[0]
                elif not matched:
                    only = [CLOSE_RE.search(ln.strip()).group(1) for ln in closing.splitlines()
                            if CLOSE_RE.search(ln.strip()) and canon(CLOSE_RE.search(ln.strip()).group(2)) == src]
                    if len(only) == 1 and sum(1 for s, q, _r in pending if s == src) == 1:
                        decision = only[0]
                if decision == "接受":
                    accepted.append((src, quote, reason))
                else:
                    still.append((src, quote, reason))
            open_hits = still
            replied = [b for b, t in answered.items() if not skipped(t)]
            for src, quote, reason in open_hits:
                bucket = supporters.setdefault(quote, {src})
                bucket.add(src)
                for bot, text in chorus.items():
                    if text.strip().startswith("赞同") and (quote[:12] in text or D.DISPLAY[src] in text):
                        bucket.add(bot)
                if replied and len(bucket) > len(replied) / 2:
                    denied.append((src, quote, reason))
                    D.append(ts, f"- 过程记录（多数否认，不进结论）「{quote}」：{reason}")
            open_hits = [item for item in open_hits if item[1] not in {q for _s, q, _r in denied}]
            recent = "\n".join(f"{D.DISPLAY[s]}：「{q}」{r}" for s, q, r in open_hits) or "没有未关闭的质疑"
            if not open_hits:
                break
            if drifted(ts, captain, topic, recent):
                D.append(ts, "- 队长判定讨论离开议题，停止继续质疑。")
                break
            if round_i == depth:
                D.append(ts, f"- 质疑达到 {depth} 轮上限，队长停止。")

        mark(ts, spoken[:-1], speaker, "写结论")
        valid = [f"发言中未被多数否认、也未被接受为纠正的部分，以发言全文为准。\n{speech}"]
        for src, quote, reason in accepted:
            valid.append(f"发言人接受 {D.DISPLAY[src]} 的纠正：原话「{quote}」改为：{reason}")
        valid_text = "\n".join(valid)
        conclusion = ask_one(ts, captain, (
            f"议题：{topic}\n发言人：{D.DISPLAY[speaker]}\n"
            "只根据下面这些有效内容，写这个人的结论，不超过五句。被多数否认的内容不要写进来。\n"
            + valid_text
        ), f"结论 {D.DISPLAY[speaker]}")
        D.append(ts, f"\n#### 结论 · {D.DISPLAY[speaker]}\n\n{conclusion}\n")
        kept = []
        if denied:
            kept = [f"「{q}」{r}" for _s, q, r in denied]
            D.append(ts, "未进入结论、只留在过程里的：\n" + "\n".join(f"- {x}" for x in kept))
        reports.append({"speaker": speaker, "conclusion": conclusion, "process": kept})
        mark(ts, spoken, "", f"R{len(spoken)} {D.DISPLAY[speaker]} 已结束")
    return reports


def conduct(ts: str, task: str, topics: list[str]) -> Path:
    os.environ["OPENAB_DEBATE_THREAD"] = ts
    captain = captain_of(ts)
    os.environ["OPENAB_BOT"] = captain
    alive, dead = living(TEAM)
    if captain not in alive and captain in D.DISPLAY:
        alive.insert(0, captain)
    lv = level_of(ts)
    depth = DEPTH[lv]
    D.append(ts, (
        f"\n# 辩论 {D.now()}\n\n本题：{task}\n\n队长：{D.DISPLAY.get(captain, captain)}\n"
        f"级别：{lv}，每个人发言后的质疑上限 {depth} 轮\n"
    ))
    for name, why in dead:
        D.append(ts, f"- 开场不在 {D.DISPLAY.get(name, name)}：{why}")
    D.append(ts, "当前团队：" + (names_for(alive) or "无"))
    blocks = []
    for index, topic in enumerate(topics, 1):
        mark(ts, [], "", f"议题 {index}/{len(topics)} 开始")
        rows = one_topic(ts, topic, alive, captain, depth)
        lines = [f"议题 {index}：{topic}"]
        for row in rows:
            lines.append(f"- R 发言人 {D.DISPLAY[row['speaker']]} 的结论：{' '.join(str(row['conclusion']).split())[:400]}")
            for item in row["process"]:
                lines.append(f"  - 只在过程里：{item}")
        blocks.append("\n".join(lines))
    report = "\n\n".join(blocks) or "没有形成结论。"
    D.append(ts, "\n## 任务汇报\n\n" + report + "\n")
    mark(ts, [], "", "任务汇报已写入台账")
    D.append(ts, "\n每个人都走完的议题，辩论结束。\n")
    print(f"LEDGER {D.ledger(ts)}")
    return D.ledger(ts)


def main() -> int:
    ts = D.norm_ts(sys.argv[1])
    task = sys.argv[2]
    topics = [x.strip() for x in sys.argv[3].split("|") if x.strip()] or [task]
    conduct(ts, task, topics)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

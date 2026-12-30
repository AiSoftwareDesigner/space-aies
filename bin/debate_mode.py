#!/usr/bin/env python3
"""Per-thread debate switch + level, set by the human in Slack (管理员 2026-10-17).

Rules:
- Only the thread's captain runs the team debate. @-ing any other bot is a 1:1 conversation.
- Default: debate OFF. A captain task does not start a debate.
- Start one only when the current human sentence explicitly asks for 辩论,
  or explicitly asks the team to solve the problem together
  (「请你们团队解决这个问题」). The word 团队 by itself, including
  「呼叫团队成员汇报」, does not start a debate.
- The human can still say 「关闭辩论」「开启辩论」「辩论级别 高」.

  debate_mode.py show <thread_ts>
  debate_mode.py set  <thread_ts> on|off [--level 低|中|高]
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("OPENAB_HOME") or Path(__file__).resolve().parents[1])
STORE = ROOT / "state" / "debate_mode.json"
LEVELS = {"低": "low", "中": "mid", "高": "high", "low": "low", "mid": "mid", "high": "high",
          "l": "low", "m": "mid", "h": "high", "中等": "mid", "默认": "mid"}
LABEL = {"low": "低", "mid": "中", "high": "高"}
DEFAULT = {"enabled": False, "level": "mid", "source": "default"}
TEAM_SOLVE_RE = re.compile(
    r"团队\s*(?:一起|共同|来)?\s*(?:解决|处理这个问题|搞定这个问题|攻关)"
    r"|(?:请\s*(?:你们|你)?\s*|让\s*)?团队\s*(?:一起|共同)?\s*(?:解决|处理|做|帮我寻找)"
    r"|你们团队.{0,12}(?:再看|看下|再查|讨论|一起|研究|处理|解决)"
    r"|交给\s*团队"
    r"|(?:联合|组织|组建|组[层成]|协同|带领|发动|拉过来.{0,8})\s*(?:你|你们|当前)?\s*(?:的)?(?:.*?)(?:团队|bot组[层成]团队|组员|成员)(?!\s*(?:汇报|有没有|在吗|谁))"
    r"|接替\s*(?:上[个任]|前[个任]|原)?\s*队长"
    r"|(?:新建|重开|新开).{0,16}(?:消息串|协作串)"
    r"|(?:团队|队伍)?成员\s*(?:为|是|[:：])\s*(?:<@|@|[A-Za-z\u4e00-\u9fff]{2,})"
    r"|(?:请|让|安排|通知)\s*(?:你|你们)?(?:的)?(?:团队成员|组员|团队|所有人|每个人|大家|全员)\s*(?:每个人|所有人|全员|各自|分别|一起|都|去){0,4}.{0,16}(?:看|查看|读|阅读|浏览|研究|调研|检查|审查|review|分析|排查|梳理).{0,100}(?:代码|源码|目录|文件|仓库|项目|工程|实现|方案|问题|bug)"
    r"|(?:每个人|大家|各位|你们|全员|所有人)\s*(?:都\s*|分别\s*|各自\s*|一起\s*){0,3}(?:去\s*|来\s*)?(?:看|查看|读|阅读|浏览|研究|调研|检查|审查|review|分析|排查|梳理).{0,100}(?:代码|源码|目录|文件|仓库|项目|工程|实现|方案|问题|bug)"
    r"|(?:团队|大家|各位|你们|全员|团队成员).{0,28}(?:看|查看|读|阅读|研究|调研|检查|审查|review|分析|排查|梳理).{0,100}(?:代码|源码|目录|文件|仓库|项目|工程|实现|方案|问题|bug)"
)

DEBATE_CMD_RE = re.compile(
    r"请.{0,14}(?:大家|团队|你们)?.{0,6}(?:辩论|审判)"
    r"|(?:组织|来一场|发起).{0,8}(?:团队)?(?:辩论|审判)"
    r"|(?:开启|打开|开始|恢复|重新|进行)\s*(?:一场|组内|审判)?(?:辩论|审判)"
    r"|辩论一下"
    r"|(?:大家|全员|团队)\s*辩论\s*[:：]"
    r"|审判辩论"
)

QUESTION_CLAUSE_RE = re.compile(
    r"(?:^|[，,\s])(?:请问|想请问|我想问|帮我问|有人问|为什么|为何|怎么回事|有没有|是不是|了没|了吗|行不行|能否|可否|要不要|能不能|可不可以)"
    r"|(?:为什么|为何|怎么回事|是否|要不要|能不能|可不可以|有没有|了没|了吗|卡住了)"
    r"|(?:吗|呢|怎么[\u4e00-\u9fff]{1,6})\s*[?？]?$"
    r"|[?？]\s*$"
)

_D = r"(?:审判)?(?:辩论|审判)(?:机制)?"
OFF_RE = re.compile(r"(?:关闭|关掉|关了|不要|不用|不走|别走|取消|停止|停掉|跳过|免去|无需)\s*(?:组内)?" + _D
                    + r"|" + _D + r"\s*[:：=]?\s*(?:关闭|关掉|关|off|停)(?![^\s，。,]*(?:就|才|时))", re.I)
ON_RE = re.compile(r"(?:开启|打开|开|启用|恢复|要走|走)\s*(?:组内)?" + _D
                   + r"|" + _D + r"\s*[:：=]?\s*(?:开启|打开|开|on)(?!始)", re.I)
LEVEL_RE = re.compile(r"(?:辩论|审判|门禁)\s*(?:的)?\s*(?:级别|强度|等级|档位)\s*(?:设为|设成|改为|改成|调到|调成|为|是|用|[:：=])?\s*"
                      r"(低|中等|中|高|low|mid|high)", re.I)
QUESTION = re.compile(r"(吗|是否|要不要|能不能|可不可以|[?？])")


def parse(text: str) -> dict:
    """{'enabled': bool, 'level': 'low|mid|high'} keys present only when the text sets them."""
    out: dict = {}
    for line in re.split(r"(?<=[\n。！!；;])", text or ""):
        line = re.sub(r"<@U[A-Z0-9]+>", " ", line)
        m = LEVEL_RE.search(line)
        if m:
            out["level"] = LEVELS[m.group(1).lower()]
        if QUESTION.search(line):
            continue  # 「是否要开启辩论」这种是在问，不是指令
        off, on = OFF_RE.search(line), ON_RE.search(line)
        if off and not (on and on.start() >= off.end()):
            out["enabled"] = False
        elif on:
            out["enabled"] = True
    return out


def _key(ts: str) -> str:
    return str(ts or "").split(".", 1)[0]


def load() -> dict:
    try:
        return json.loads(STORE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def get(ts: str) -> dict:
    rec = dict(DEFAULT)
    rec.update(load().get(_key(ts)) or {})
    if rec.get("level") not in LABEL:
        rec["level"] = "mid"
    return rec


def record(ts: str, upd: dict, msg_ts: float | None = None, source: str = "auto") -> dict:
    if not upd:
        return get(ts)
    STORE.parent.mkdir(parents=True, exist_ok=True)
    with open(str(STORE) + ".lock", "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        data = load()
        old = data.get(_key(ts)) or {}
        mts = float(msg_ts if msg_ts is not None else time.time())
        if float(old.get("msg_ts") or 0) > mts:
            return get(ts)
        new = dict(old)
        new.update(upd)
        new.update(msg_ts=mts, source=source, at=time.strftime("%F %T"))
        data[_key(ts)] = new
        tmp = STORE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        tmp.replace(STORE)
    return get(ts)


def scan_messages(ts: str, msgs: list[dict], local_ids: set | None = None) -> dict:
    """Apply human settings from a thread's messages (oldest -> newest)."""
    local_ids = local_ids or set()
    for msg in msgs or []:
        if msg.get("bot_id") or msg.get("subtype") or msg.get("user") in local_ids:
            continue
        upd = parse(msg.get("text") or "")
        if upd:
            record(ts, upd, float(msg.get("ts") or 0))
    return get(ts)


def request_kind(text: str) -> str:
    """Return 'debate', 'collab', or '' when text only asks a question / status / unrelated task."""
    raw = text or ""
    if re.search(r"^\s*(?:〔辩论引擎〕|【团队辩论合作】)", raw):
        return ""
    if parse(raw).get("enabled") is False:
        return ""
    cleaned = re.sub(r"<@U[A-Z0-9]+>", " ", raw)
    # Hard guard: system gate warnings/error reports must NEVER authorize new team tasks or debate fields
    if re.search(r"本场协作证据不足|阶段=`?[a-z_]+`?|协作串完成拆分|（非队长不得加队长旗标）|awaiting_supplements|awaiting_breakdown|定稿前禁止派活", cleaned):
        return ""
    # Bot bypass/error/timeout echoes must never self-trigger new debate/team fields
    if re.search(r"旁路\s*(?:\n|\s)*问题[:：]|回答[:：]\s*(?:出错|Command\s*\[)|timed out after \d+ seconds|Agent exceeded hard timeout|All agent sessions are in use", cleaned):
        return ""
    # Progress/status queries are read-only inquiries, NOT new task/debate authorizations!
    # Exempt genuine multi-member / team delegation directives that merely ask members to report back after finishing ("...阅读好了之后所有人来跟我汇报一下").
    if (
        re.search(r"进度|进展|到哪|第几|多少了|百分|progress|status|汇报", cleaned, re.I)
        and not re.search(r"团队\s*(?:一起|共同)|开启辩论|开始辩论|联合\s*(?:你|你们)?\s*(?:的)?\s*团队", cleaned)
        and not TEAM_SOLVE_RE.search(cleaned)
    ):
        return ""
    if parse(raw).get("enabled") is True:
        return "debate"

    for seg in re.split(r"(?<=[\n。！!；;?？])", cleaned):
        s = seg.strip()
        if not s:
            continue
        if OFF_RE.search(s):
            continue
        if (m_dc := DEBATE_CMD_RE.search(s)) and (re.search(r"(?:大家|全员|团队)\s*辩论\s*[:：]", s) or (not QUESTION_CLAUSE_RE.search(s) and not QUESTION.search(s))):
            return "debate"
        if not QUESTION_CLAUSE_RE.search(s) and not QUESTION.search(s):
            if "辩论" in s or "审判" in s:
                if not re.search(r"辩论(?:的)?(?:结论|结果|引擎|过程中断|过程|卡住|原因|修好了|级别|强度|等级)", s):
                    return "debate"

    # Check team collaboration directives per sentence first, then comma clause (for mixed speech-to-text)
    for seg in re.split(r"(?<=[\n。！!；;?？])", cleaned):
        s = seg.strip()
        if not s:
            continue
        clauses = [c.strip() for c in re.split(r"[，,]+", s) if c.strip()]
        has_question_in_seg = bool(QUESTION.search(s) or QUESTION_CLAUSE_RE.search(s))
        for c in clauses:
            if QUESTION.search(c) or QUESTION_CLAUSE_RE.search(c):
                continue
            # If the sentence itself is framed as '请问/想请问..., ..., 有没有...?', skip pure mention/topic clauses
            if has_question_in_seg and re.search(r"^(?:我想)?请问|^想问|^有人问", clauses[0]):
                if re.search(r"请你们团队解决|联合.*团队|开启辩论|每个人看下代码帮我找|大家分别检查", c):
                    return "collab"
                continue
            if TEAM_SOLVE_RE.search(c):
                return "collab"
        if not has_question_in_seg and TEAM_SOLVE_RE.search(s):
            return "collab"
    return ""


def authorizes(text: str) -> bool:
    """True only when this sentence asks for a debate, or for the team to solve the problem."""
    return bool(request_kind(text))


def note_gate(ts: str, text: str) -> None:
    stem = str(ts or "").split(".", 1)[0]
    if not stem:
        return
    folder = ROOT / "state" / "debate_gate"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{stem}.json"
    allow = authorizes(text or "")
    prev_allow = False
    if path.is_file():
        try:
            prev_allow = bool(json.loads(path.read_text(encoding="utf-8")).get("allow"))
        except (OSError, ValueError):
            prev_allow = False
    # once authorized in this thread, do not let a later bot/system line flip it off
    allow = bool(allow or prev_allow)
    path.write_text(json.dumps({
        "text": (text or "")[:1000],
        "allow": allow,
    }, ensure_ascii=False), encoding="utf-8")


def enable_from_text(ts: str, text: str, msg_ts: float | None = None) -> bool:
    """If human text authorizes team/debate, turn the thread debate switch ON."""
    if not authorizes(text or ""):
        return False
    record(ts, {"enabled": True}, msg_ts=msg_ts, source="auto-team")
    return True


def enabled(ts: str) -> bool:
    return bool(get(ts).get("enabled", False))


is_enabled = enabled


def level(ts: str) -> str:
    return get(ts)["level"]


ROUNDS = {
    "low": "低：一个人发完观点后，其他人最多质疑 4 轮。",
    "mid": "中：一个人发完观点后，其他人最多质疑 8 轮。未写级别时用这一档。",
    "high": "高：一个人发完观点后，其他人最多质疑 16 轮。",
}


def rules_line(ts: str, captain: bool, text: str = "") -> str:
    """Who was @'d is identity. What the sentence means is for that bot to read."""
    rec = get(ts)
    if rec.get("source") != "default" and rec.get("enabled") is False:
        return ("【本线程】管理员已关闭辩论：不要运行 debate.py。"
                "被 @ 到仍要读完属于自己的那段并直接做。回复发在消息串里。")
    role = "你是本线程唯一的队长。" if captain else "你不是本线程队长。"
    return (
        "【谁被 @，谁读】一条消息串只认一个队长。" + role +
        "先看这一条里 @ 了谁。代码只把消息交给被 @ 的人，不分析这句话在说什么。"
        "约定：先 @ 谁，紧跟着的那一段就是给谁的，直到下一个 @ 为止。"
        "被 @ 到的人都读完整条，只做自己的那段。"
        "一般由队长先解析。队长被 @ 了，就要把整条读懂。"
        "如果同时还 @ 了别人，队长读懂之后自己判断：要不要帮着去叫这些人，哪一段交给哪个成员。"
        "这个判断由队长自己做。"
        "这一条如果 @ 的不是队长，就交给被 @ 的那个智能体直接做。"
        "任何人做自己这段时，如果需要别人来回答，可以再 @ 别人。'辩论或团队分工时，按《团队辩论合作》skill 执行。叫人就是在 Slack 网页里 @ 他，消息由云端送给每一个被 @ 的 bot，所有 bot 都能这样叫到。进行中只在消息串留一行进度，结束时只发一条短汇报。不要自己先写完成，不要改跑 review、cross、sign、call。同一消息串「可呼叫的 bot」内容戳没变就不要再读。'辩论里的回复进台账，不发到消息串。不是辩论的回复发在消息串里。"
    )


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] == "show":
        print(json.dumps(get(argv[1]), ensure_ascii=False))
        return 0
    if len(argv) >= 3 and argv[0] == "set":
        upd: dict = {"enabled": argv[2].lower() in ("on", "开", "开启", "1", "true")}
        if "--level" in argv:
            upd["level"] = LEVELS[argv[argv.index("--level") + 1].lower()]
        print(json.dumps(record(argv[1], upd, source="manual"), ensure_ascii=False))
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

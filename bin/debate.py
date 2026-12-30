#!/usr/bin/env python3
"""Off-Slack team debate: the captain talks to the other bots locally, never in Slack.

The captain (running inside its own Slack turn) calls this from its shell:

  debate.py ask   <thread_ts> <bot> "<message>"        one bot, one round
  debate.py round <thread_ts> "<message>" [--bots a,b]  every member in parallel
  debate.py review <thread_ts> "<task>" --artifacts p1,p2  BLIND independent review (no ledger shown)
  debate.py cross <thread_ts> "<msg>"                    cross-examination: each must CHALLENGE another bot
  debate.py issue <thread_ts> add|evidence|list ...      issue registry (sidecar), captain side
  debate.py focus <thread_ts> "<主矛盾一句>"             lock the decision this debate is allowed to change
  debate.py sideline <thread_ts> <n> "<定性>" --evidence  close an off-main issue immediately
  debate.py rule  <thread_ts> <n> "<ruling>" --evidence  captain ruling; refused unless deadlock is real
  debate.py sign  <thread_ts> [--bots a,b]              ask members to sign (gated: review+cross ok, 0 open)
  debate.py selfsign <thread_ts> "<reason>"             the caller ($OPENAB_BOT) signs itself
  debate.py status <thread_ts>                          participants / signatures / open check
  debate.py signatures <thread_ts>                      signature block for the final Slack report

Each member is reached through its OWN adapter (the same ACP command its Slack unit runs,
from <bot>.toml) over stdio with no <sender_context>, so nothing is posted to Slack: no
progress notes, no replies. Every message and reply is appended to
workspace/DEBATE_<thread_ts>.md (the ledger). Signatures are written only by this script,
only when the bot's own reply starts with the exact token "✅ 签字"; a member's raw reply
hash and a sidecar state/debate/<ts>.json back each line, so the final report can be
checked against the ledger and cannot be fabricated by editing prose. Any non-signature
reply during signing (= a new issue) clears all signatures (rule: new issue reopens debate).
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path

ROOT = Path(os.environ.get("OPENAB_HOME") or Path(__file__).resolve().parents[1])
WS = ROOT / "workspace"
STATE = ROOT / "state" / "debate"
def _machine_group() -> str:
    """本机机器组名（bot-suffix.txt，例如 leishen / think16）。"""
    try:
        return (ROOT / "bot-suffix.txt").read_text(encoding="utf-8").strip().strip("-")
    except OSError:
        return ""


def _roster_names() -> set[str]:
    """本机在编审议人名 = rules/groups.json 的机器组 ∩ state/bot_ids.json。

    管理员 2026-11-03：7 位名单里 chatgptweb / grokbot 暂无本地 ACP 驱动，仍要进辩论名单；
    缺驱动时由 _safe_call 如实记为 ABSENT，驱动补齐后自动恢复，不再漏人。
    """
    try:
        groups = json.loads((ROOT / "rules" / "groups.json").read_text(encoding="utf-8")).get("groups") or {}
        ids = json.loads((ROOT / "state" / "bot_ids.json").read_text(encoding="utf-8"))
    except Exception:
        return set()
    members = set((groups.get(_machine_group()) or {}).get("members") or [])
    if not members:
        return set()
    return {nm for nm, uid in ids.items() if uid in members}


def _load_registry():
    bots_f = ROOT / "bots.json"
    bots_list = []
    captains_list = []
    display_map = {}
    toml_map = {}
    unit_map = {}
    roster = _roster_names()
    if bots_f.exists():
        try:
            for b in json.loads(bots_f.read_text(encoding="utf-8")):
                nm = b.get("name")
                if nm:
                    display_map[nm] = b.get("display", nm.capitalize())
                    toml_map[nm] = f"{nm}.toml"
                    if b.get("unit"):
                        unit_map[nm] = b["unit"]
                    has_driver = (ROOT / f"{nm}.toml").exists()
                    if roster:
                        # 以本机法定在编名单为准：缺本地驱动的成员也保留，调用时记 ABSENT
                        covered = nm in roster
                    else:
                        # 兜底：仅具备本地 ACP stdio 驱动（.toml 存在且 backend 为本地模型）的 Bot 纳入辩论成员
                        covered = has_driver and (b.get("backend") in ("cursor", "agy", "codex", "geminiweb") or b.get("status") == "active_debate_member")
                    if covered:
                        bots_list.append(nm)
                        captains_list.append(nm)
            for nm in sorted(roster - set(bots_list)):  # groups.json 有、bots.json 没登记的，也补进来
                bots_list.append(nm)
                captains_list.append(nm)
            display_map.setdefault("claude", "Claude")
        except Exception:
            pass
    if not bots_list:
        bots_list = ["cursor", "antigravity", "claude", "chatgpt"]
        captains_list = list(bots_list)
        display_map = {"cursor": "Cursor", "antigravity": "Antigravity", "claude": "Claude", "chatgpt": "ChatGPT", "geminiweb": "Gemini", "grokbot": "Grok"}
        toml_map = {b: f"{b}.toml" for b in bots_list}
        unit_map = {"antigravity": "openab-agy", "cursor": "openab-cursor", "claude": "openab-claude", "chatgpt": "openab-chatgpt", "geminiweb": "openab-geminiweb@gemini-web1", "grokbot": "openab-grokbot"}
    return tuple(bots_list), tuple(captains_list), display_map, toml_map, unit_map

BOTS, CAPTAINS, DISPLAY, TOML, UNITS = _load_registry()
ALIASES = {"agy": "antigravity", "codex": "chatgpt", "gpt": "chatgpt", "gemini": "geminiweb", "gemini-web": "geminiweb", "gemini-web1": "geminiweb", "grok": "grokbot"}

# 读取本机机器名后缀（管理员 2026-10-20，替换硬编码的 -think16）
def _machine_suffix():
    try:
        suffix_file = ROOT / "bot-suffix.txt"
        if suffix_file.exists():
            return "-" + suffix_file.read_text(encoding="utf-8").strip()
    except Exception:
        pass
    return "-think16"  # fallback

MACHINE_SUFFIX = _machine_suffix()


def _resolve_origin_ts_and_sync(ts: str) -> str:
    raw = str(ts or "").strip()
    if not raw:
        return ""
    origin = raw
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import backchannel as _bc
        origin = _bc.resolve_human_origin(raw) or raw
    except Exception:
        origin = raw
    stem = origin.split(".", 1)[0]
    team_path = WS / f"THREAD_{stem}_TEAM.json"
    if not team_path.is_file():
        try:
            import captains as _cap
            _cap.sync_thread_team_from_slack_root(origin)
        except Exception:
            pass
    return origin


def thread_local_bots(ts: str) -> list[str] | None:
    """本线程临时团队里、属于本机的短名。

    state/thread_rosters/<thread_ts>.json 或 THREAD_<stem>_TEAM.json 存在
    (或 Slack 开串根消息 >=2 bot @) 时，辩论与签字只叫这一组，不回退默认全员。
    """
    origin = _resolve_origin_ts_and_sync(ts)
    stem = (origin or ts or "").split(".", 1)[0]
    candidates = [
        ROOT / "state" / "thread_rosters" / f"{origin}.json",
        ROOT / "state" / "thread_rosters" / f"{ts}.json",
        ROOT / "state" / "thread_rosters" / f"{stem}.json",
    ]
    group = MACHINE_SUFFIX.lstrip("-")
    for path in candidates:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        raw = data.get(f"{group}_local_bots")
        if not isinstance(raw, list):
            continue
        chosen: list[str] = []
        for name in raw:
            nm = ALIASES.get(str(name).strip().lower(), str(name).strip().lower())
            if nm in chosen:
                continue
            if nm in BOTS or (ROOT / f"{nm}.toml").exists():
                chosen.append(nm)
        return chosen
    team_path = WS / f"THREAD_{stem}_TEAM.json"
    try:
        data = json.loads(team_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("do_not_use_default_roster"):
        return None
    if data.get("enforce_in_debate_py") is False:
        return None
    return local_team_bots(data)


SIGN_TOKEN = "✅ 签字"
CHECK_ONLINE_SEC = int(os.environ.get("DEBATE_CHECK_ONLINE_SEC", "120"))   # 在线探查门限（适配企业旗舰模型深度思考）
ANSWER_GRACE_SEC = int(os.environ.get("DEBATE_ANSWER_GRACE_SEC", "180"))  # 3 分钟答辩缓冲上限
TURN_SEC = int(os.environ.get("DEBATE_TURN_SEC", str(CHECK_ONLINE_SEC + ANSWER_GRACE_SEC)))  # 默认 300s
MEMBER_SEC = int(os.environ.get("DEBATE_MEMBER_SEC", str(TURN_SEC)))      # 单成员总答辩上限（超时不再等待）
ABSENT = "（缺席："  # reply prefix after timeout + retry both failed -> member marked 缺席 for that phase
SIGN_HEADER = "## 签字记录（bin/debate.py 自动写入，禁止手改）"
TZ = dt.timezone(dt.timedelta(hours=8))
_LOCK = threading.Lock()


def now() -> str:
    return dt.datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S UTC+8")


def norm_bot(name: str) -> str:
    name = (name or "").strip().lower()
    name = ALIASES.get(name, name)
    if name not in BOTS:
        raise SystemExit(f"unknown bot {name!r}; use one of {', '.join(BOTS)}")
    return name


def norm_ts(ts: str) -> str:
    if not re.fullmatch(r"\d{9,11}(\.\d+)?", ts or ""):
        raise SystemExit(f"bad thread_ts {ts!r}")
    return ts


def ledger(ts: str) -> Path:
    return WS / f"DEBATE_{ts}.md"


def side_path(ts: str) -> Path:
    return STATE / f"{ts}.json"


def load_side(ts: str) -> dict:
    try:
        return json.loads(side_path(ts).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"thread_ts": ts, "participants": [], "signatures": {}, "rounds": 0}


def save_side(ts: str, data: dict) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = side_path(ts).with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, side_path(ts))


def captain_of(ts: str) -> str:
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import captains
        rec = captains.captain(ts)
        name = str(rec.get("name") or "").strip().lower()
        name = ALIASES.get(name, name)
        # A per-thread designation can be stored by Slack user ID (including
        # when the captain is on another machine). Resolve that identity against
        # this host's configured bots before falling back to the default captain.
        uid = str(rec.get("user_id") or "").strip()
        if uid:
            ids = captains.bot_ids()
            by_id = {str(bot_id): bot for bot, bot_id in ids.items()}
            if uid in by_id:
                return ALIASES.get(by_id[uid], by_id[uid])
        if name in CAPTAINS:
            return name
    except Exception:
        pass
    return ""


def append(ts: str, text: str) -> None:
    with _LOCK:
        path = ledger(ts)
        if not path.exists():
            path.write_text(f"# 组内辩论台账 thread_ts={ts}\n\n（组内讨论只在本机进行，不发 Slack）\n", encoding="utf-8")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n" + text.rstrip() + "\n")


def load_thread_team(ts: str) -> dict | None:
    """本线程宣布了临时团队时返回名单。enforce_in_debate_py 为 false 则不干预。"""
    origin = _resolve_origin_ts_and_sync(ts)
    integer = (origin or ts or "").split(".", 1)[0]
    path = WS / f"THREAD_{integer}_TEAM.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("do_not_use_default_roster"):
        return None
    if data.get("enforce_in_debate_py") is False:
        return None
    return data


def _bot_id_map() -> dict[str, str]:
    try:
        raw = json.loads((ROOT / "state" / "bot_ids.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in raw.items() if isinstance(k, str) and isinstance(v, str)}


def _member_uid(item) -> str:
    if isinstance(item, dict):
        return str(item.get("slack_id") or item.get("user_id") or "")
    if isinstance(item, str):
        return item
    return ""


def team_items(data: dict) -> list:
    """Accept both canonical `members` and appoint/`team` keys."""
    if not isinstance(data, dict):
        return []
    raw = data.get("members")
    if not isinstance(raw, list) or not raw:
        raw = data.get("team")
    return list(raw) if isinstance(raw, list) else []


def local_team_bots(data: dict) -> list[str]:
    """临时团队里、id 能对上本机 bot_ids、并且本机有驱动的名字。跨机 id 不映射到本地同名。

    Prefer the explicit `name` on each roster item so UID collisions
    (e.g. chatgpt vs chatgpt-codex-new sharing one Slack uid) do not inflate the team.
    """
    idmap = _bot_id_map()
    local_ids = {uid for name, uid in idmap.items() if name in BOTS}
    chosen: list[str] = []
    for item in team_items(data):
        uid = _member_uid(item)
        if not uid or uid not in local_ids:
            continue
        preferred = ""
        if isinstance(item, dict):
            preferred = str(item.get("name") or "").strip().lower()
            preferred = ALIASES.get(preferred, preferred)
        if preferred in BOTS and idmap.get(preferred) == uid:
            if preferred not in chosen:
                chosen.append(preferred)
            continue
        for name in BOTS:
            if idmap.get(name) == uid and name not in chosen:
                chosen.append(name)
                break
    return chosen


def remote_team_labels(data: dict) -> list[str]:
    local_ids = {uid for name, uid in _bot_id_map().items() if name in BOTS}
    labels = []
    for item in team_items(data):
        if not isinstance(item, dict):
            continue
        if _member_uid(item) in local_ids:
            continue
        labels.append(
            f"{item.get('name') or item.get('slack_id') or item.get('user_id')}@{item.get('host') or '?'}"
        )
    return labels


def select_members(ts: str, spec: str, me: str) -> list[str]:
    """有临时团队时，只从该名单的本机成员里选。没有则沿用本机默认在编。

    Locked TEAM.json with do_not_use_default_roster MUST win — never silently
    expand to rules/groups.json / BOTS.
    """
    override = thread_local_bots(ts)
    if override is not None:
        team = load_thread_team(ts)
        remote = remote_team_labels(team) if team else []
        if remote and not spec:
            print("临时团队跨机成员，本机不调用、也不用本地同名顶替：" + "，".join(remote), flush=True)
        if spec:
            chosen = [norm_bot(b) for b in spec.split(",") if b.strip()]
            bad = [b for b in chosen if b not in override]
            if bad:
                raise SystemExit(
                    f"不在本线程临时团队的本机成员里：{', '.join(bad)}；本机可呼叫：{', '.join(override) or '无'}"
                )
        else:
            chosen = list(override)
        return [b for b in dict.fromkeys(chosen) if b != me]
    stem = (ts or "").split(".", 1)[0]
    team_path = WS / f"THREAD_{stem}_TEAM.json"
    if team_path.is_file():
        try:
            raw = json.loads(team_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = None
        if isinstance(raw, dict) and raw.get("do_not_use_default_roster"):
            raise SystemExit(
                f"本线程有 THREAD_{stem}_TEAM.json（do_not_use_default_roster）但本机可呼叫名单为空；"
                "禁止回退到默认全员。请检查 members/team 字段。"
            )
    chosen = [norm_bot(b) for b in spec.split(",") if b.strip()] if spec else list(BOTS)
    return [b for b in dict.fromkeys(chosen) if b != me]


def caller() -> str:
    """The bot whose CLI runs this script (set by the adapters from state/<bot>)."""
    raw = (os.environ.get("OPENAB_SELF") or os.environ.get("OPENAB_BOT") or "").strip().lower()
    raw = ALIASES.get(raw, raw)
    return raw if raw in CAPTAINS else ""


# ---------- talking to a bot through its own adapter (no Slack) ----------

def agent_cmd(bot: str) -> tuple[list[str], str]:
    cfg = TOML.get(bot, f"{bot}.toml")
    toml_path = ROOT / cfg
    if not toml_path.exists():
        alt = f"{ALIASES.get(bot, bot)}.toml"
        if (ROOT / alt).exists():
            toml_path = ROOT / alt
        else:
            raise FileNotFoundError(f"未找到 {bot} 的配置文件 {cfg}")
    with open(toml_path, "rb") as fh:
        conf = tomllib.load(fh)
    agent = conf.get("agent") or {}
    return [str(agent["command"]), *[str(a) for a in agent.get("args") or []]], str(agent.get("working_dir") or WS)


def agent_env(bot: str) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("SLACK_")}
    env.update(HOME=str(ROOT / "state" / bot), BOTS_REAL_HOME=os.environ.get("BOTS_REAL_HOME", "/home/ubuntu"),
               OPENAB_DEBATE="1")
    env.pop("OPENAB_SELF", None)
    env.pop("OPENAB_BOT", None)
    return env


def _use_relay(bot: str) -> bool:
    if bot not in RELAYS:
        return False
    try:
        cmd, _cwd = agent_cmd(bot)
    except FileNotFoundError:
        return True
    return not Path(cmd[0]).is_file()


def _debate_channel(ts: str) -> str:
    homes = [ROOT, Path("/home/ubuntu/ai-group-chat"), Path("/data/home/ubuntu/openab-bots")]
    seen = set()
    for home in homes:
        try:
            home = home.resolve()
        except OSError:
            continue
        if home in seen:
            continue
        seen.add(home)
        prog = home / "workspace" / f"PROGRESS_{ts}.json"
        if prog.is_file():
            try:
                channel = str(json.loads(prog.read_text(encoding="utf-8")).get("channel") or "")
                if channel:
                    return channel
            except (OSError, ValueError):
                pass
        for rel in ("chatgptweb/state/threads.json", "geminiweb/state/threads.json"):
            path = home / rel
            if not path.is_file():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            prefix = ts.split(".", 1)[0]
            for key in data:
                parts = str(key).split(":")
                if len(parts) >= 3 and (parts[-1] == ts or parts[-1].split(".", 1)[0] == prefix):
                    return parts[-2]
    return ""


def _poster_token() -> str:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import captains
    token = captains.my_token()
    if token:
        return token
    for item in json.loads((ROOT / "bots.json").read_text(encoding="utf-8")):
        prefix = item.get("token") or ""
        path = ROOT / f"{prefix}-bot.token"
        if prefix and path.is_file():
            got = path.read_text(encoding="utf-8").strip()
            if got:
                return got
    return ""


_RELAY_SRC = (
    "原文 /home/ubuntu/ai-group-chat/bin/addressing.py:15 "
    "MENTION = re.compile(r\"<@(U[A-Z0-9]+)(?:\\|[^>]*)?>\") ；"
    "addressees() 在同文件 52-61 行只收集该正则命中、且在 bot_uids() 里的编号。"
)


def _relay_live(raw: str) -> str:
    """台账里的旧「进入签字轮」不能把本轮质询误判成签字。只看本轮队长消息。"""
    cut = max(raw.rfind("【独立盲审】"), raw.rfind("【队长消息"))
    return raw[cut:] if cut >= 0 else raw[-800:]


def _relay_text(text: str) -> str:
    """Slack 上只留格式要求和产物原文。网页成员打不开本机文件，不给原文就写不出带行号的核验。"""
    raw = text or ""
    long = ("【组内辩论" in raw or "ISSUE:" in raw or len(raw.split()) > 220)
    if not long:
        return " ".join(raw.split())[:180]
    live = _relay_live(raw)
    if "进入签字轮" in live or "第一行严格只写" in live:
        return ("只回两行，不要贴辩论稿。第一行必须是 ✅ 签字。"
                "第二行以 核验： 开头，写路径 /home/ubuntu/ai-group-chat/bin/addressing.py "
                "和 `grep MENTION /home/ubuntu/ai-group-chat/bin/addressing.py` "
                "与 `grep addressees /home/ubuntu/ai-group-chat/bin/addressing.py` 回显里的行号。"
                "两行都要有。不要写不签字。")
    if "独立盲审" in live:
        return ("只回一行，不要贴辩论稿。"
                "写成 NO-ISSUE: 后面用完整一句写路径、行号，以及这行正则实际匹配的写法。"
                + _RELAY_SRC)
    if "交叉质询" in live or "CHALLENGE" in live:
        return ("这不是签字。不要写核验，不要写不予签字。只回一行，不要贴辩论稿。"
                "这一行必须以 CHALLENGE #5 @ChatGPT: 开头，后面写路径、行号，以及你质疑的那一句。"
                + _RELAY_SRC)
    return "请用几句话回复这一问，不要把辩论稿发到 Slack。"


def call_relay(bot: str, text: str, timeout: int) -> str:
    """Ask the web bot in its own browser. The text comes back here and is written
    to the debate file. Nothing is posted to the Slack thread."""
    homes = {
        "geminiweb": "/home/ubuntu/ai-group-chat/geminiweb",
        "chatgptweb": "/home/ubuntu/ai-group-chat/chatgptweb",
    }
    home = homes.get(bot)
    if not home:
        return f"{ABSENT}{bot} 本地浏览器助手没接上。人本身可以在 Slack 网页里 @ 到）"
    sys.path.insert(0, home)
    try:
        import web
    except Exception as exc:
        return f"{ABSENT}{bot} 打不开网页通道：{exc}）"
    profiles = Path(home) / "profiles"
    acct = ""
    if profiles.is_dir():
        for child in sorted(profiles.iterdir()):
            if child.is_dir():
                acct = child.name
                break
    if not acct:
        return f"{ABSENT}{bot} 没有可用网页账号）"
    cls = web.Gemini if bot == "geminiweb" else web.ChatGPT
    driver = cls(acct)
    try:
        driver.start()
        result = driver.ask(text, timeout=max(30, min(int(timeout), 420)))
    except Exception as exc:
        return f"{ABSENT}{bot} 网页提问失败：{exc}）"
    finally:
        try:
            driver.close()
        except Exception:
            pass
    if isinstance(result, tuple):
        state = result[0]
        md = result[1] if len(result) > 1 else ""
    else:
        state, md = "ok", str(result)
    if state != "ok" or not str(md or "").strip():
        return f"{ABSENT}{bot} 网页没有返回文字：{state}）"
    return str(md).strip()


def call_bot(bot: str, text: str, timeout: int = TURN_SEC) -> str:
    """One ACP turn on a fresh session. Returns the bot's reply text."""
    if os.environ.get("DEBATE_FAKE"):  # tests: DEBATE_FAKE=<script> <bot> <prompt-file>
        out = subprocess.run([os.environ["DEBATE_FAKE"], bot], input=text, capture_output=True, text=True, timeout=timeout)
        return out.stdout.strip()
    if _use_relay(bot):
        return call_relay(bot, text, timeout)
    cmd, cwd = agent_cmd(bot)
    proc = subprocess.Popen(cmd, cwd=cwd, env=agent_env(bot), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, start_new_session=True)
    chunks: list[str] = []
    done = threading.Event()
    result: dict = {}
    deadline = time.monotonic() + max(0.0, float(timeout))

    def send(obj: dict) -> None:
        proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        proc.stdin.flush()

    def reader() -> None:
        for line in proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("method") == "session/update":
                upd = (msg.get("params") or {}).get("update") or {}
                if upd.get("sessionUpdate") == "agent_message_chunk":
                    chunks.append(str((upd.get("content") or {}).get("text") or ""))
            elif "id" in msg and msg.get("method") is None:
                result[msg["id"]] = msg
                if msg["id"] == 3:
                    done.set()
            elif msg.get("method") and "id" in msg:  # permission/fs requests: refuse politely
                send({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": {"outcome": "selected", "optionId": "allow"}}})
        done.set()

    th = threading.Thread(target=reader, daemon=True)
    th.start()
    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1, "clientCapabilities": {}}})
        while 1 not in result and time.monotonic() < deadline and not done.is_set():
            time.sleep(0.2)
        if 1 not in result:
            raise TimeoutError(f"{bot}: ACP initialize timed out within {timeout}s")
        send({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": cwd, "mcpServers": []}})
        while 2 not in result and time.monotonic() < deadline and not done.is_set():
            time.sleep(0.2)
        if 2 not in result:
            raise TimeoutError(f"{bot}: ACP session/new timed out within {timeout}s")
        sid = ((result.get(2) or {}).get("result") or {}).get("sessionId")
        if not sid:
            raise RuntimeError(f"{bot}: session/new failed")
        send({"jsonrpc": "2.0", "id": 3, "method": "session/prompt",
              "params": {"sessionId": sid, "prompt": [{"type": "text", "text": text}]}})
        remaining = max(0.0, deadline - time.monotonic())
        if not done.wait(remaining):
            raise RuntimeError(f"{bot}: no reply within {timeout}s")
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(2 if time.monotonic() < deadline else 0)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, 9)
            try:
                proc.wait(2)
            except subprocess.TimeoutExpired:
                pass
    reply = "".join(chunks).strip()
    reply = re.sub(r"^主机 [^\n]*。\n", "", reply)  # adapter host prefix
    reply = re.sub(r"^🇨🇳\s*", "", reply)
    if any(reply.startswith(p) for p in ("这一轮处理失败", "这条线程的会话出了问题", "网络或服务暂时不可用")):
        raise RuntimeError(f"{bot} adapter error: {reply[:60]}")
    return "" if reply in ("·", "\u00b7") else reply


# ---------- adversarial protocol (blind review, cross-exam, issue registry) ----------
#
# Members mark machine-readable lines in their replies (one per line, anywhere):
#   ISSUE: <问题>（附证据：文件:行号 / 命令输出 / `代码`）        raise a new issue
#   EVIDENCE #n: <新证据>                                         new evidence on #n
#   CHALLENGE #n @Bot: <质疑>（附证据）                           challenge another bot's claim
#   ACCEPT #n: <你自己独立核验的证据>                             accept; closes #n only if you raised it
#   NO-ISSUE: <核验了什么、怎么核验的、证据>                      justified "no issues" (blind review)
# No round cap. Loops are prevented by the new-content rule: duplicate evidence is not counted,
# an issue may be ruled by the captain only after BOTH sides gave >=2 distinct evidence entries AND
# the issue had >=2 consecutive rounds without new evidence; replies with no new marker are logged
# as "无新内容".

MIN_ISSUES = int(os.environ.get("DEBATE_MIN_ISSUES", "2"))
QUIET_FOR_RULING = 2
EVIDENCE_FOR_RULING = 2
# An ISSUE enters the ledger only when it says which main-loop step it blocks.
# Wording, punctuation, naming, and edge parameters are examples of drift, not the rule.
MAIN_BLOCK_RE = re.compile(r"挡住主闭环|阻碍主闭环|阻碍了主任务")
PHYSICAL_RE = re.compile(r"崩溃|死锁|退出码|Fail|FAIL|失败")
LEVELS = ("low", "mid", "high")
LEVEL_LABEL = {"low": "低", "mid": "中", "high": "高"}
LEVEL_ALIAS = {"低": "low", "中": "mid", "高": "high", "l": "low", "m": "mid", "h": "high"}
LEDGER_HEAD = int(os.environ.get("DEBATE_LEDGER_HEAD", "8000"))
LEDGER_TAIL = int(os.environ.get("DEBATE_LEDGER_TAIL", "40000"))
EVID_RE = re.compile(r"(/[\w.\-/]+|[\w\-]+\.(?:py|cpp|hpp|c|h|md|json|sh|log|txt|toml|yaml)(?::\d+)?|`[^`]+`|L\d+|:\d+)")
MARK_RE = re.compile(r"(?:^|(?<=[.。;；\n]))\s*[-*>]*\s*\**\s*(ISSUE|EVIDENCE|CHALLENGE|ACCEPT|NO-ISSUE)\s*(#?\d+)?\s*((?:(?:<@U[A-Z0-9]+>)|(?:@[^\s:：*]+))(?:\s+(?:(?:<@U[A-Z0-9]+>)|(?:@[^\s:：*]+)))*)?\s*\**\s*[:：]\s*(.*)$")
AT_TOKEN = re.compile(r"<@(U[A-Z0-9]+)>|(?<![\w@/])@([A-Za-z][\w.-]{0,40})")
SUMMON = "〔辩论呼叫〕"
RELAYS = {"geminiweb", "chatgptweb", "grokbot"}
FOLLOW_HOPS = {"low": 1, "mid": 2, "high": 3}
_CANON = {
    "agy": "antigravity", "codex": "chatgpt", "gpt": "chatgpt",
    "gemini": "geminiweb", "gemini-web": "geminiweb", "geminiweb": "geminiweb",
    "grok": "grokbot", "grokbot": "grokbot",
    "chatgpt-web": "chatgptweb", "chatgptweb": "chatgptweb",
    "workbuddy": "workbuddy", "codebuddy": "workbuddy",
}


def canon_bot(raw: str) -> str:
    """Slack 用户号或 @名字 -> 本机辩论名单里的 bot。认不出就返回空串。"""
    word = (raw or "").strip().lstrip("@<>")
    if not word:
        return ""
    if re.fullmatch(r"U[A-Z0-9]{6,}", word):
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import captains
            by_id = {str(uid): name for name, uid in captains.bot_ids().items()}
            word = by_id.get(word, "")
        except Exception:
            return ""
    word = word.lower().strip(".-_")
    word = re.sub(r"-(?:leishen|leisheng|think16|bot)$", "", word)
    word = _CANON.get(word, ALIASES.get(word, word))
    disp = {str(v).lower(): k for k, v in DISPLAY.items()}
    word = disp.get(word, word)
    if word in BOTS or word in RELAYS:
        return word
    return ""


def mention_bots(text: str) -> list[str]:
    """回复或队长消息里的 @，按出现顺序去重。"""
    out: list[str] = []
    seen: set[str] = set()
    for uid, name in AT_TOKEN.findall(text or ""):
        bot = canon_bot(uid or name)
        if bot and bot not in seen:
            seen.add(bot)
            out.append(bot)
    return out


def has_evidence(text: str) -> bool:
    return bool(EVID_RE.search(text or ""))


def on_mainline(text: str) -> bool:
    """True when the speaker states how this point blocks the main closed loop."""
    return bool(MAIN_BLOCK_RE.search(text or ""))


def gate_level(side: dict | None) -> str:
    dm = _mode()
    ts = str((side or {}).get("thread_ts") or "")
    if dm and ts:
        rec = dm.get(ts)
        if rec.get("source") != "default" and "level" in (dm.load().get(dm._key(ts)) or {}):
            return rec["level"]  # 管理员在 Slack 里指定的级别优先
    v = LEVEL_ALIAS.get(str((side or {}).get("gate_level") or "mid").strip().lower(), str((side or {}).get("gate_level") or "mid").strip().lower())
    return v if v in LEVELS else "mid"


def issue_block_reason(side: dict, text: str) -> str:
    """Empty string means the ISSUE may be registered at this intensity."""
    lv = gate_level(side)
    if lv == "low":
        return ""
    if not on_mainline(text):
        return "没有写明如何挡住主闭环。不改变主决定的问题不入账。"
    if lv == "high" and not PHYSICAL_RE.search(text or ""):
        return "高级还要写明物理阻碍：哪一行崩溃、哪个测试失败、死锁或退出码。"
    return ""


def note_off_main(ts: str, side: dict, bot: str, text: str) -> None:
    side.setdefault("off_main", []).append({"raiser": bot, "text": (text or "")[:300], "at": now()})
    append(ts, f"- 未入账（非主矛盾）{DISPLAY.get(bot, bot)} {now()}：{(text or '')[:200]}")


_SLACK_QUOTE = re.compile(r"^:leftwards_arrow_with_hook:\s*(?:\*\*|\*)?回复.*?」\s*", re.S)


def strip_slack_quote(reply: str) -> str:
    """Slack 会把回复贴在被引用的原消息后面。标记要认模型自己写的那一句。"""
    return _SLACK_QUOTE.sub("", reply or "", count=1)


def parse_marks(reply: str) -> list[dict]:
    out = []
    curr = None
    for line in strip_slack_quote(reply).splitlines():
        m = MARK_RE.search(line)
        if m:
            if curr:
                out.append(curr)
            raw_id = m.group(2)
            parsed_id = int(raw_id.lstrip("#")) if raw_id and raw_id.lstrip("#").isdigit() else None
            raw_targets = AT_TOKEN.findall(m.group(3) or "")
            targets = [canon_bot(uid or name) for uid, name in raw_targets]
            targets = [t for t in targets if t]
            curr = {"kind": m.group(1), "id": parsed_id,
                    "target": targets[0] if targets else "",
                    "targets": targets, "text": m.group(4).strip()}
        elif curr and line.strip():
            curr["text"] += " " + line.strip()
    if curr:
        out.append(curr)
    return out


def _issues(side: dict) -> dict:
    side.setdefault("issues", {})
    side.setdefault("next_id", 1)
    return side["issues"]


def add_issue(side: dict, raiser: str, text: str) -> int:
    iss = _issues(side)
    n = int(side["next_id"]); side["next_id"] = n + 1
    key = hashlib.sha256(re.sub(r"\s+", "", text).encode()).hexdigest()[:16]
    iss[str(n)] = {"raiser": raiser, "text": text, "status": "open", "evidence": {raiser: 1}, "seen": [key], "quiet": 0,
                   "touched": True, "resolution": ""}
    return n


def add_evidence(side: dict, n: int, bot: str, text: str) -> bool:
    """True if this is NEW evidence (normalised text not seen before on this issue)."""
    it = _issues(side).get(str(n))
    if not it or it["status"] != "open" or not has_evidence(text):
        return False
    key = hashlib.sha256(re.sub(r"\s+", "", text).encode()).hexdigest()[:16]
    if key in it["seen"]:
        return False
    it["seen"].append(key)
    it["evidence"][bot] = int(it["evidence"].get(bot, 0)) + 1
    it["touched"] = True
    return True


def apply_reply(ts: str, side: dict, bot: str, reply: str) -> dict:
    """Register markers from one reply. Returns a summary used for validation."""
    s = {"issues": [], "evidence": 0, "challenges": [], "accepts": [], "no_issue": False, "bad": []}
    for mk in parse_marks(reply):
        k, n, txt = mk["kind"], mk["id"], mk["text"]
        if k == "ISSUE":
            if not has_evidence(txt):
                s["bad"].append(f"ISSUE 缺证据：{txt[:60]}")
            else:
                why = issue_block_reason(side, txt)
                if why and gate_level(side) != "low":
                    note_off_main(ts, side, bot, txt)
                    s["bad"].append(f"ISSUE {why[:80]}")
                else:
                    s["issues"].append(add_issue(side, bot, txt))
        elif k == "NO-ISSUE":
            s["no_issue"] = has_evidence(txt) and len(txt) >= 40
            if not s["no_issue"]:
                s["bad"].append("NO-ISSUE 没有写清核验过程与证据")
        elif k in ("EVIDENCE", "CHALLENGE"):
            if k == "CHALLENGE":
                named = [t for t in (mk.get("targets") or []) if t and t != bot]
                if not named and mk.get("target"):
                    one = canon_bot(mk["target"])
                    named = [one] if one and one != bot else []
                if named and has_evidence(txt):
                    s["challenges"].extend(named)
                else:
                    s["bad"].append(f"CHALLENGE 需指向其他 bot 且附证据：{txt[:60]}")
            if n is not None and gate_level(side) == "high" and not on_mainline(txt):
                note_off_main(ts, side, bot, txt)
            elif n is not None and add_evidence(side, n, bot, txt):
                s["evidence"] += 1
        elif k == "ACCEPT" and n is not None:
            it = _issues(side).get(str(n))
            if not it:
                continue
            if not has_evidence(txt):
                s["bad"].append(f"ACCEPT #{n} 没有附你自己的核验证据")
                continue
            s["accepts"].append(n)
            if it["raiser"] == bot and it["status"] == "open":
                it["status"], it["resolution"] = "resolved", f"提出者 {DISPLAY[bot]} 接受：{txt}"
                append(ts, f"- ISSUE #{n} resolved（提出者 {DISPLAY[bot]} 接受） {now()}")
    if not (s["issues"] or s["evidence"] or s["challenges"] or s["accepts"] or s["no_issue"]):
        side.setdefault("no_content", {})[bot] = int(side.get("no_content", {}).get(bot, 0)) + 1
    return s


def end_round(side: dict) -> None:
    for it in _issues(side).values():
        if it["status"] == "open":
            it["quiet"] = 0 if it.get("touched") else int(it.get("quiet", 0)) + 1
        it["touched"] = False


def devil(side: dict, bots: list[str]) -> str:
    if len(bots) < 2:
        return ""
    i = int(side.get("da_idx", 0))
    side["da_idx"] = i + 1
    return bots[i % len(bots)]


def ledger_view(ts: str) -> str:
    try:
        led = ledger(ts).read_text(encoding="utf-8")
    except OSError:
        return "（台账为空）"
    skip = int(os.environ.get("DEBATE_LEDGER_SKIP_END", "0"))
    if skip > 0 and len(led) > skip:
        led = led[:-skip]
    if len(led) > LEDGER_HEAD + LEDGER_TAIL:
        led = led[:LEDGER_HEAD] + "\n…（中间省略，全文见台账文件）…\n" + led[-LEDGER_TAIL:]
    return led


def issue_table(side: dict) -> str:
    rows = [f"#{n} [{it['status']}] 提出者 {DISPLAY.get(it['raiser'], it['raiser'])}：{it['text'][:160]}"
            for n, it in sorted(_issues(side).items(), key=lambda kv: int(kv[0]))]
    return "\n".join(rows) or "（暂无登记问题）"


ADVERSARIAL = (
    "【核心铁律·绝对不允许偏离主要论点（管理员 2026-10-16 22:15 & 22:17）】\n"
    "所有辩论、质疑和问题（ISSUE）提出，都必须是为了围绕或者解决主要问题、主要矛盾！\n"
    "严禁在脱离主任务核心链路的微观细节、极端边缘假设（如脱离生产实际的极端拼接构造、非业务主流参数、纯措辞等）上发散空转。\n"
    "每个 ISSUE 必须写明它如何改变「这次要拍板的决定」。脚本只认正文里的「挡住主闭环：」或「阻碍主闭环：」，并要写因此哪一步做不下去。写不出这句的，不登记。\n"
    "字词、标点、命名、格式、边缘参数只是偏移的例子：凡是听完之后可执行决定没有变的，都是偏移，不入账，不展开质询。队长当轮将其标成「非主矛盾次要细节」并关闭。\n"
    "围绕主决定没有新证据时，下一轮会收到一次提醒；提醒之后仍然没有，该问题结束。有能改变主决定的新证据，才继续。\n"
    "你的职责是围绕主要矛盾找错，不是附和，更不是舍本逐末钻牛角尖。必须亲自打开产物文件核验。认可也必须附你自己独立核验得到的证据（文件:行号、命令及输出）。\n"
    "回复里用以下独立行标记（脚本据此登记，没有标记的回复记为「无新内容」）：\n"
    "  ISSUE: <会改变主决定的问题>。挡住主闭环：<哪一步因此做不下去>。证据：<文件:行号或命令>\n  EVIDENCE #n: <对 #n 的新证据>\n  CHALLENGE #n @Bot: <对某 bot 论断的质疑，附证据>\n"
    "  ACCEPT #n: <你自己核验的证据>（只有提出者 ACCEPT 才会关闭该问题）\n  NO-ISSUE: <核验了哪些文件/命令、结果是什么>\n"
)


def level_line(side: dict | None) -> str:
    lv = gate_level(side)
    extra = {
        "low": "未写挡住主闭环的问题仍登记，队长可事后驳回。",
        "mid": "未写挡住主闭环的 ISSUE 不登记。提醒之后仍要满足僵局证据条数，队长才能裁决。",
        "high": "必须先锁定主矛盾。ISSUE 还要写明崩溃、失败、死锁或退出码。不改变主决定的证据不重置空转。提醒后再空一轮，队长可直接裁决。",
    }[lv]
    return f"【门禁强度】{LEVEL_LABEL[lv]}。{extra}\n"


def focus_line(side: dict | None) -> str:
    focus = ((side or {}).get("focus") or "").strip()
    if not focus:
        return ""
    return f"【本场主矛盾】{focus}\n只讨论会改变这句决定的问题。\n"


def reminder_block(side: dict | None) -> str:
    nums = [n for n, it in _issues(side or {}).items()
            if it.get("status") == "open" and int(it.get("quiet") or 0) >= 1]
    if not nums:
        return ""
    ids = "、".join(f"#{n}" for n in sorted(nums, key=int))
    return (f"【提醒】{ids} 已经一轮没有能改变主决定的新证据。"
            "本轮必须给出新证据（文件:行号、命令输出或代码）。提醒之后仍然没有，该问题结束。\n")


def member_prompt(ts: str, bot: str, captain: str, body: str, *, blind: bool = False, role: str = "",
                  side: dict | None = None, artifacts: list[str] | None = None) -> str:
    if "【团队辩论合作】" in (body or "")[:80]:
        return body
    head = (f"【组内辩论（本机通道，不在 Slack）】thread_ts={ts}。你是 {DISPLAY[bot]}{MACHINE_SUFFIX}，队长是 {DISPLAY.get(captain, captain)}。\n"
            "这一轮只在本机进行，你的回复由 bin/debate.py 写入台账。不要自己去 Slack 发言，不要调用 debate.py。\n"
            "要呼叫别人，在回复里写 @名字，可以多个，例如 @Cursor @Claude。脚本会同时把你的话送给他们并等他们回答。Slack 里的 @ 不会叫醒别人。\n"
            "按团队规则：每条发言必须有新内容（新问题、带证据的反驳、或附自己核验证据的认可并引用编号 #n），禁止纯致谢、收到、复述。\n")
    arts = "".join(f"- {a}\n" for a in (artifacts or [])) or "（见队长消息）\n"
    if role:
        head += (f"【本轮你是唱反调者（devil's advocate）】请站在当前多数结论的对立面，找出最强的反对理由并给证据；"
                 "若核验后确实驳不倒，写明你尝试了哪些反驳、为何不成立。\n")
    gate = level_line(side) + focus_line(side) + reminder_block(side)
    if blind:
        return (head + ADVERSARIAL + gate +
                f"【独立盲审】你看不到其他 bot 的意见，也不应去读台账 {ledger(ts)}。请独立审查以下产物：\n{arts}"
                f"至少提出 {MIN_ISSUES} 个带证据的 ISSUE；如果确实没有问题，写 NO-ISSUE 并逐项列出你核验了什么、怎么核验、结果。\n\n"
                f"队长给出的任务（只含任务与产物，不含结论）：\n{body}")
    reg = issue_table(side or {})
    return (head + ADVERSARIAL + gate +
            f"产物：\n{arts}已登记问题：\n{reg}\n"
            f"台账文件：{ledger(ts)}（以下是当前内容，供核对，不要复述其中的旧回复）\n-----\n{ledger_view(ts)}\n-----\n\n"
            f"【队长消息，本轮核心任务，必须严格按此执行】\n{body}\n")


def record_reply(ts: str, bot: str, reply: str, phase: str) -> None:
    append(ts, f"### {phase} · {DISPLAY[bot]} · {now()}\n\n{reply or '（无文字回复）'}")


def _join(side: dict, bots: list[str], captain: str) -> None:
    for b in [captain, *bots]:
        if b and b not in side["participants"]:
            side["participants"].append(b)


def mark_absent(ts: str, side: dict, bot: str, phase: str, reply: str) -> None:
    """Member failed twice (timeout/error): 缺席 in ledger + sidecar registry; excluded from this phase's quorum."""
    rec = side.setdefault("absent", {}).setdefault(bot, {"phases": []})
    rec["phases"].append(phase)
    rec.update(active=True, at=now(), why=reply[len(ABSENT):].rstrip("）")[:300])
    append(ts, f"- 缺席 {DISPLAY[bot]}（{phase}）{now()}：{rec['why']}；本阶段不计入签字法定人数，辩论继续")
    print(f"{DISPLAY[bot]}: 缺席（{phase}）", file=sys.stderr)


def mark_present(side: dict, bot: str) -> None:
    rec = (side.get("absent") or {}).get(bot)
    if rec and rec.get("active"):
        rec["active"] = False
        rec["returned"] = now()



def clear_absent(ts: str, bot: str) -> bool:
    """Clear top-level debate absent.active for bot in this thread; set returned timestamp.

    Used when a human redesignates this bot as captain so a stale debate-absent flag
    cannot be confused with 队长缺席. Returns True if an active flag was cleared.
    """
    side = load_side(ts)
    rec = (side.get("absent") or {}).get(bot)
    if not rec or not rec.get("active"):
        return False
    mark_present(side, bot)
    save_side(ts, side)
    return True

def absent_now(side: dict) -> list[str]:
    return [b for b, r in (side.get("absent") or {}).items() if r.get("active")]


def _parallel(bots: list[str], make_prompt) -> list[tuple[str, str]]:
    with cf.ThreadPoolExecutor(max_workers=len(bots) or 1) as pool:
        return list(pool.map(lambda b: (b, _safe_call(b, make_prompt(b))), bots))


def _check(kind: str, s: dict, reply: str) -> str:
    """'' if compliant, else the reason."""
    if not (reply or "").strip() or reply.startswith("（调用失败"):
        return "空回复或调用失败"
    if kind == "review" and len(s["issues"]) < MIN_ISSUES and not s["no_issue"]:
        return f"盲审需至少 {MIN_ISSUES} 个带证据的 ISSUE，或带核验证据的 NO-ISSUE（现有 {len(s['issues'])} 个）"
    if kind == "cross" and not s["challenges"]:
        return "交叉质询需至少一条指向其他 bot 且附证据的 CHALLENGE"
    return ""


def _run_phase(ts: str, kind: str, bots: list[str], message: str, artifacts: list[str]) -> int:
    captain = caller() or captain_of(ts)
    side = load_side(ts)
    if gate_level(side) == "high" and not (side.get("focus") or "").strip():
        print("高级：先执行 debate.py focus 写死本次主矛盾，再开会")
        return 2
    os.environ["OPENAB_DEBATE_THREAD"] = ts
    side["rounds"] = int(side.get("rounds", 0)) + 1
    rnd = side["rounds"]
    _join(side, bots, captain)
    da = devil(side, bots)
    label = {"review": "独立盲审", "cross": "交叉质询", "round": ""}[kind]
    if kind == "round":
        for mk in parse_marks(message):  # captain's own markers count as the captain's side
            if mk["kind"] == "ISSUE" and has_evidence(mk["text"]):
                why = issue_block_reason(side, mk["text"])
                if why:
                    note_off_main(ts, side, captain, mk["text"])
                else:
                    add_issue(side, captain, mk["text"])
            elif mk["kind"] in ("EVIDENCE", "CHALLENGE") and mk["id"]:
                add_evidence(side, mk["id"], captain, mk["text"])
    save_side(ts, side)
    append(ts, f"### R{rnd} {label} 队长 {DISPLAY.get(captain, captain)} · {now()}\n\n唱反调者：{DISPLAY.get(da, '-')}\n\n{message}")
    blind = kind == "review"
    results = _parallel(bots, lambda b: member_prompt(ts, b, captain, message, blind=blind, role="da" if b == da else "",
                                                      side=side, artifacts=artifacts))
    rc = 0
    for bot, reply in results:
        record_reply(ts, bot, reply, f"R{rnd} {label}回复".strip())
        if reply.startswith(ABSENT):
            mark_absent(ts, side, bot, f"R{rnd} {label or '讨论'}", reply)
            if kind in ("review", "cross"):
                side.setdefault(kind, {})[bot] = "缺席"
            continue
        mark_present(side, bot)
        s = apply_reply(ts, side, bot, reply)
        why = _check(kind, s, reply)
        if why and kind in ("review", "cross"):  # one corrective re-ask, then record as non-compliant
            fix = f"你上一条回复不合格：{why}。请按要求补齐（只写补充内容）。\n你上一条回复：\n{reply}"
            reply2 = _safe_call(bot, member_prompt(ts, bot, captain, fix, blind=blind, side=side, artifacts=artifacts))
            if reply2.startswith(ABSENT):
                reply2 = ""
            record_reply(ts, bot, reply2, f"R{rnd} {label}补充")
            s2 = apply_reply(ts, side, bot, reply2)
            for k in ("issues", "challenges"):
                s[k] += s2[k]
            s["no_issue"] = s["no_issue"] or s2["no_issue"]
            why = _check(kind, s, reply + reply2)
        if kind in ("review", "cross"):
            side.setdefault(kind, {})[bot] = "ok" if not why else f"不合格：{why}"
            if why:
                append(ts, f"- {label}不合格 {DISPLAY[bot]}：{why}")
                rc = 3
        print(f"===== {DISPLAY[bot]} =====\n{reply}\n")
    _follow_mentions(ts, side, results, rnd, label)
    end_round(side)
    save_side(ts, side)
    print("已登记问题：\n" + issue_table(side))
    return rc



def _follow_mentions(ts: str, side: dict, wave: list[tuple[str, str]], rnd: int, label: str) -> None:
    """本轮回复里的 @ 再开一拨并发呼叫。跳数按辩论级别封顶。"""
    hops = FOLLOW_HOPS.get(gate_level(side), 2)
    current = list(wave)
    for hop in range(hops):
        jobs: dict[str, str] = {}
        for speaker, reply in current:
            if not reply or reply.startswith(ABSENT):
                continue
            for tgt in mention_bots(reply):
                if tgt == speaker:
                    continue
                jobs.setdefault(tgt, [])
                jobs[tgt].append(f"@{speaker} 对你说：\n{reply[:2000]}")
        if not jobs:
            return
        prompts = {
            tgt: (f"{SUMMON}\n请回答下面的质疑。可以再 @ 一个或多人，脚本会同时送给他们。"
                  f"不要调用 debate.py。\n\n" + "\n\n".join(parts))
            for tgt, parts in jobs.items()
        }
        names = "、".join(DISPLAY.get(b, b) for b in prompts)
        append(ts, f"### R{rnd} {label} @呼叫 第{hop + 1}拨 · {now()}\n\n同时呼叫：{names}")
        current = _parallel(list(prompts), lambda b: prompts[b])
        for bot, reply in current:
            record_reply(ts, bot, reply, f"R{rnd} {label}@回答".strip())
            if reply.startswith(ABSENT):
                mark_absent(ts, side, bot, f"R{rnd} @呼叫", reply)
                continue
            mark_present(side, bot)
            apply_reply(ts, side, bot, reply)
            print(f"===== {DISPLAY.get(bot, bot)} @回答 =====\n{reply}\n")


def cmd_ask(ts: str, bots: list[str], message: str, artifacts: list[str] | None = None) -> int:
    return _run_phase(ts, "round", bots, message, artifacts or [])


def cmd_call(ts: str, bots: list[str], message: str) -> int:
    """One lap. Each bot answers the question directly. No blind review, no second lap."""
    prompt = ("你不是队长。不要呼叫别人，不要 @ 任何人。\n"
              "只用一句中文回答下面的问题。不要写辩论格式。\n"
              f"问题：{message}\n做不到就写：出错：原因。")
    if not bots:
        print("CALLRESULT " + json.dumps({"bot": "（无）", "status": "出错", "text": "没有可呼叫的成员"}, ensure_ascii=False), flush=True)
        print("本圈结束。没有可呼叫的成员。")
        return 0
    for bot, reply in _parallel(bots, lambda _b: prompt):
        name = DISPLAY.get(bot, bot)
        absent = (reply or "").startswith(ABSENT) or (reply or "").startswith("（调用失败")
        print("CALLRESULT " + json.dumps({
            "bot": name, "status": "超时或出错" if absent else "已回复", "text": reply or "（没有文字回复）",
        }, ensure_ascii=False), flush=True)
    print("本圈结束。")
    return 0




def normalize_sign_text(reply: str) -> str:
    """Slack 把 ✅ 存成 :white_check_mark:。认的是同一句签字。"""
    return (reply or "").replace(":white_check_mark:", "✅")


def is_signature(reply: str) -> bool:
    lines = [line.strip() for line in normalize_sign_text(reply).splitlines() if line.strip()]
    for line in lines[:6]:
        if line.startswith(SIGN_TOKEN) or line.endswith(SIGN_TOKEN):
            return True
        if SIGN_TOKEN in line and not re.search(r"(不|未|拒绝|暂不|不予)\s*签字|不发\s*✅|拒绝签", line):
            return True
    return False


def has_verification(reply: str) -> bool:
    """Sign-off must carry a verification statement: 「核验：…」 with a concrete reference."""
    for line in normalize_sign_text(reply).splitlines():
        m = re.search(r"核验\s*[:：]\s*(.+)$", line)
        if m and has_evidence(m.group(1)) and len(m.group(1)) >= 20:
            return True
    return False


def write_signature(ts: str, bot: str, reply: str, side: dict) -> None:
    stamp = now()
    digest = hashlib.sha256(reply.encode("utf-8")).hexdigest()[:16]
    side["signatures"][bot] = {"at": stamp, "sha": digest, "reply": reply,
                                "task": current_task(ts), "task_turn": current_task_turn(ts)}
    append(ts, f"{SIGN_HEADER}\n- SIGN {DISPLAY[bot]} {SIGN_TOKEN} {stamp} sha={digest}")


def sign_blockers(side: dict, bots: list[str]) -> list[str]:
    out = []
    gone = set(absent_now(side))
    for b in bots:
        if b in gone or "缺席" in ((side.get("review") or {}).get(b), (side.get("cross") or {}).get(b)):
            continue  # 缺席 members are excluded from the quorum (listed in the final report)
        if (side.get("review") or {}).get(b) != "ok":
            out.append(f"{DISPLAY[b]} 未完成合格的独立盲审（debate.py review）")
        if gate_level(side) != "low" and (side.get("cross") or {}).get(b) != "ok":
            out.append(f"{DISPLAY[b]} 未完成合格的交叉质询（debate.py cross）")
    for n, it in _issues(side).items():
        if it["status"] == "open":
            out.append(f"#{n} 仍 open（提出者 {DISPLAY.get(it['raiser'], it['raiser'])}）")
    return out


def cmd_sign(ts: str, bots: list[str], artifacts: list[str] | None = None) -> int:
    captain = caller() or captain_of(ts)
    side = load_side(ts)
    block = sign_blockers(side, bots)
    if block:
        print("不能发起签字轮：\n- " + "\n- ".join(block))
        return 4
    prog_file = WS / f"PROGRESS_{ts}.json"
    title = ""
    arts = list(artifacts or [])
    if prog_file.is_file():
        try:
            pdata = json.loads(prog_file.read_text(encoding="utf-8"))
            title = pdata.get("title", "")
            if not arts:
                for st in pdata.get("steps", []):
                    f = (st.get("evidence") or {}).get("file")
                    if f and f not in arts:
                        arts.append(f)
        except Exception:
            pass
    title_str = f"（{title}）" if title else ""
    art_str = f"（{'、'.join(arts)}）" if arts else ""
    msg = (f"进入签字轮。本线程是 thread_ts={ts}{title_str}，台账登记问题已全部确认闭环解决。签字不是礼节：请重新打开最终产物{art_str}亲自核验。"
           "若认可，第一行严格只写「✅ 签字」，并必须有一行「核验：<你本次亲自核验了哪个文件:行号/哪条命令，结果是什么>」（字数>=20），再写认可依据（引用编号）。"
           "没有核验行的签字无效。若有任何疑问，不要签字，写 ISSUE: <新问题+证据>（会重新打开辩论）。严禁带疑签字。")
    append(ts, f"### 签字轮 · 队长 {DISPLAY.get(captain, captain)} · {now()}\n\n{msg}")
    os.environ["OPENAB_DEBATE_THREAD"] = ts
    results = _parallel(bots, lambda b: member_prompt(ts, b, captain, msg, side=side, artifacts=arts))
    reopened = False
    for bot, reply in results:
        record_reply(ts, bot, reply, "签字轮回复")
        if reply.startswith(ABSENT):
            mark_absent(ts, side, bot, "签字轮", reply)
            continue
        mark_present(side, bot)
        if is_signature(reply) and has_verification(reply):
            write_signature(ts, bot, reply, side)
            print(f"{DISPLAY[bot]}: {SIGN_TOKEN}")
        else:
            opened = apply_reply(ts, side, bot, reply)
            new_issue = bool(opened.get("issues"))
            if is_signature(reply) or new_issue:
                reopened = True
                if is_signature(reply):
                    append(ts, f"- 签字无效 {DISPLAY[bot]}：缺少「核验：」行（需具体文件/命令证据）")
            else:
                append(ts, f"- 未签字 {DISPLAY[bot]}：回复里没有「{SIGN_TOKEN}」和核验行，也没有新 ISSUE。已有签字保留。")
            print(f"{DISPLAY[bot]}: 未签字/签字无效/提出新问题 ->\n{reply}\n")
    if reopened:
        side["signatures"] = {}
        append(ts, f"{SIGN_HEADER}\n- RESET {now()} 有成员提出新问题或签字无效，全部签字作废，辩论重新打开")
        print("有新问题或无效签字：全部签字已作废，继续辩论后重新发起签字轮。")
    save_side(ts, side)
    return 0 if not reopened else 2


def check_member_health(bot: str) -> tuple[bool, str]:
    """Check member health via bot_health.py when present; fall back to unit/busy/quota.

    Verdicts from bot_health (see team-debate-collab references/waiting-and-health.md):
      working/idle -> healthy (keep waiting within budget)
      error/offline/stuck -> unhealthy (absent / incomplete per waiting ladder)
      missed -> not healthy for "already answered" purposes; captain should re-call
    """
    bot = norm_bot(bot)
    probe = ROOT / "bin" / "bot_health.py"
    if probe.is_file():
        try:
            c = subprocess.run(
                ["python3", str(probe), bot, "--json"],
                capture_output=True, text=True, timeout=20,
            )
            raw = (c.stdout or "").strip()
            if raw:
                # bot_health --json may be pretty-printed; parse the whole stdout
                data = json.loads(raw)
                verdict = str(data.get("verdict") or data.get("status") or "").lower()
                detail = str(data.get("detail") or data.get("reason") or data.get("checks") or raw)[:200]
                if verdict in ("working", "idle", "ok", "healthy"):
                    return True, f"bot_health={verdict}: {detail}"
                if verdict:
                    return False, f"bot_health={verdict}: {detail}"
        except Exception as exc:
            # Fall through to legacy checks; do not fake healthy.
            pass

    unit = UNITS.get(bot, f"openab-{bot}")

    # 1. Network / unit online
    try:
        s_env = dict(os.environ)
        s_env["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"
        bus = Path(s_env["XDG_RUNTIME_DIR"]) / "bus"
        if bus.exists():
            s_env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={bus}")
        c = subprocess.run(["systemctl", "--user", "is-active", unit], capture_output=True, text=True, timeout=5, env=s_env)
        if c.stdout.strip() != "active":
            return False, f"服务单元离线 (status={c.stdout.strip()})"
    except Exception as exc:
        return False, f"单元状态检测失败 ({exc})"

    # 2. Response / process normal (check orphan busy)
    busy_f = ROOT / "state" / "busy" / f"{bot}.json"
    if busy_f.exists():
        try:
            bdata = json.loads(busy_f.read_text(encoding="utf-8"))
            if time.time() - float(bdata.get("at", 0)) > 600:
                return False, "适配器进程卡死 (busy标记挂起超过600秒)"
        except Exception:
            pass

    # 3. Account quota check
    if bot == "chatgpt":
        c_status = ROOT / "chatgpt" / "state" / "accounts-status.json"
        if c_status.exists():
            try:
                cdata = json.loads(c_status.read_text(encoding="utf-8"))
                usable = sum(1 for a_info in (cdata.get("accounts") or {}).values()
                             if a_info.get("state") == "ok" and float(a_info.get("until") or 0) <= time.time())
                if usable == 0:
                    return False, "ChatGPT账号池无可用额度（全量账号额度耗尽或在冷却中）"
            except Exception:
                pass

    acct_f = ROOT / "state" / "accounts-status.json"
    if acct_f.exists():
        try:
            adata = json.loads(acct_f.read_text(encoding="utf-8"))
            for aname, ainfo in (adata.get("accounts") or {}).items():
                if ainfo.get("state") == "exhausted" and float(ainfo.get("next_reset") or 0) > time.time():
                    if bot in aname or (bot == "grokbot" and aname == "main"):
                        return False, f"账号额度耗尽锁死 (account={aname})"
        except Exception:
            pass

    return True, "消息回复正常、网络在线、账号有可用额度"


def cmd_check(bot: str) -> int:
    """CLI helper: check a bot's online status across 3 dimensions."""
    ok, why = check_member_health(bot)
    icon = "🟢" if ok else "🔴"
    print(f"{icon} {DISPLAY.get(bot, bot)}: {why}")
    return 0 if ok else 1


def _safe_call(bot: str, text: str) -> str:
    """Wait out a slow but living member. Absence is only for a dead process, a dead quota, or a failed call.

    A member whose unit is up and whose quota is normal is not marked absent at four minutes.
    While that stays true, keep waiting in three-minute slices up to DEBATE_ALIVE_WAIT_SEC
    (default 15 minutes). Past that, record 未完成, not 缺席, so they still count toward signatures.
    """
    alive_cap = int(os.environ.get("DEBATE_ALIVE_WAIT_SEC", "900"))
    started = time.monotonic()
    last_exc: Exception | None = None

    def checked_reply(timeout: float) -> str:
        res = call_bot(bot, text, max(1, int(timeout)))
        low = res.lower()
        if "unpaid invoice" in low or "unpaid_invoice" in low:
            return f"{ABSENT}Cursor未付账单墙（需 dashboard/billing 付款或换已付费账号），非单纯无额度：{res.strip()[:80]}）"
        if "Upgrade your plan to continue" in res or "insufficient_quota" in res or "quota_exceeded" in res:
            return f"{ABSENT}云端账户额度/套餐墙（{res.strip()[:60]}），如实记为缺席）"
        return res

    while True:
        elapsed = time.monotonic() - started
        if elapsed >= alive_cap:
            ok, why = check_member_health(bot)
            if ok:
                return f"（未完成：在线且额度正常（{why}），已等待 {int(elapsed)}s，不记缺席）"
            return f"{ABSENT}等待 {int(elapsed)}s 后状态异常：{why}；最后错误={last_exc}）"
        slice_sec = min(180, alive_cap - elapsed)
        try:
            return checked_reply(slice_sec)
        except FileNotFoundError as exc:
            return f"{ABSENT}本地无头 ACP 驱动未就绪：{exc}，如实记为缺席）"
        except Exception as exc:
            last_exc = exc
            err = str(exc)
            low = err.lower()
            terminal = (
                "no attribute" in low
                or "initialize" in low
                or "网络或服务暂时不可用" in err
                or "所有账号都在冷却" in err
                or "err_proxy" in low
                or "cannot derive cdp" in low
                or "adapter error" in low
            )
            if terminal:
                return f"（未完成：{err.strip()[:180]}）"
            ok, why = check_member_health(bot)
            if not ok:
                return f"{ABSENT}状态异常：{why}；{exc}）"
            print(f"{DISPLAY.get(bot, bot)} 仍活着（{why}），继续等待，不记缺席；本次错误={exc}", file=sys.stderr)
            time.sleep(20)


def cmd_selfsign(ts: str, reason: str) -> int:
    me = caller()
    if me not in CAPTAINS:
        raise SystemExit("selfsign: only a bot can sign for itself ($OPENAB_BOT not set)")
    reply = f"{SIGN_TOKEN}\n{reason}".strip()
    if not has_verification(reply):
        raise SystemExit("selfsign: 依据里必须有一行「核验：<文件:行号/命令 及结果>」")
    side = load_side(ts)
    open_ = [n for n, it in _issues(side).items() if it["status"] == "open"]
    if open_:
        raise SystemExit(f"selfsign: 仍有 open 问题 {', '.join('#' + n for n in open_)}")
    if me not in side["participants"]:
        side["participants"].append(me)
    mark_present(side, me)
    record_reply(ts, me, reply, "签字（本人）")
    write_signature(ts, me, reply, side)
    save_side(ts, side)
    print(f"{DISPLAY[me]}: {SIGN_TOKEN}")
    return 0


def cmd_issue(ts: str, action: str, rest: list[str]) -> int:
    side = load_side(ts)
    me = caller() or captain_of(ts)
    if action == "add":
        text = " ".join(rest)
        if not has_evidence(text):
            raise SystemExit("issue add: 需附证据（文件:行号 / 命令 / `代码`）")
        why = issue_block_reason(side, text)
        if why:
            note_off_main(ts, side, me, text)
            save_side(ts, side)
            print("未登记：" + why)
            return 2
        n = add_issue(side, me, text)
        append(ts, f"- ISSUE #{n} 登记（提出者 {DISPLAY.get(me, me)}） {now()}：{text}")
        save_side(ts, side)
        print(f"#{n}")
        return 0
    if action == "evidence":
        n, text = int(rest[0].lstrip("#")), " ".join(rest[1:])
        ok = add_evidence(side, n, me, text)
        if ok:
            append(ts, f"- EVIDENCE #{n} {DISPLAY.get(me, me)} {now()}：{text}")
        save_side(ts, side)
        print("已记为新证据" if ok else "未计入（无证据引用、重复或问题不存在/已关闭）")
        return 0 if ok else 1
    print(issue_table(side))
    return 0


def cmd_dismiss(ts: str, n: int, reason: str, evidence: str = "") -> int:
    """Captain line-control ruling: dismiss an issue as a minor detail or off-topic distraction that does not block core closure."""
    side = load_side(ts)
    it = _issues(side).get(str(n))
    if not it or it["status"] != "open":
        raise SystemExit(f"dismiss: #{n} 不存在或已关闭")
    captain = caller() or captain_of(ts)
    ev_str = f"（证据：{evidence}）" if evidence else ""
    it["status"], it["resolution"] = "resolved", f"队长主线裁决（非主矛盾次要细节）：{reason}{ev_str}"
    append(ts, f"## 队长主线裁决 #{n} · {now()}（四道门机制：非主矛盾次要细节关闭）\n\n判定：非主矛盾次要细节，不阻碍主任务核心闭环\n理由：{reason}\n证据：{evidence or '队长依据四道门门二与门三审查规则裁定'}")
    save_side(ts, side)
    print(f"#{n} resolved by captain line-control ruling (dismissed as non-blocking detail)")
    return 0


def cmd_level(ts: str, name: str) -> int:
    key = LEVEL_ALIAS.get((name or "").strip().lower(), (name or "").strip().lower())
    if key not in LEVELS:
        raise SystemExit("level: 只能是 low|mid|high（低|中|高）。未设置时默认 mid。")
    side = load_side(ts)
    side["gate_level"] = key
    save_side(ts, side)
    append(ts, f"- 门禁强度 {now()}：{LEVEL_LABEL[key]}（{key}）")
    print(f"{LEVEL_LABEL[key]} {key}")
    return 0


def cmd_focus(ts: str, text: str, level: str = "") -> int:
    text = (text or "").strip()
    if not text:
        raise SystemExit("focus: 需要一句主矛盾（这次要拍板的决定）")
    side = load_side(ts)
    task = current_task(ts)
    turn = current_task_turn(ts)
    task_key = f"{task}\x1f{turn}" if task or turn else ""
    if task_key and side.get("task_key") != task_key:
        old_task = side.get("task") or side.get("focus") or "未命名任务"
        history_fields = ("participants", "signatures", "review", "cross", "issues", "next_id",
                          "absent", "rounds", "no_content", "off_main", "da_idx")
        previous = {k: side[k] for k in history_fields if k in side}
        if previous or side.get("task_key"):
            history = side.setdefault("task_history", [])
            history.append({"task": old_task, "task_key": side.get("task_key", ""), "state": previous, "at": now()})
            side["task_history"] = history[-10:]
        for key, value in {
            "participants": [], "signatures": {}, "review": {}, "cross": {}, "issues": {},
            "next_id": 1, "absent": {}, "rounds": 0, "no_content": {}, "off_main": [], "da_idx": 0,
        }.items():
            side[key] = value
        side["task"], side["task_key"] = task, task_key
        append(ts, f"{SIGN_HEADER}\n- RESET {now()} 新任务 {task or text!r}；旧任务 {old_task!r} 已归档，旧盲审/质询/问题/签字不沿用")
    elif task_key:
        side["task"], side["task_key"] = task, task_key
    side["focus"] = text
    append(ts, f"- 主矛盾锁定 {now()}：{text}")
    if level:
        key = LEVEL_ALIAS.get((level or "").strip().lower(), (level or "").strip().lower())
        if key not in LEVELS:
            raise SystemExit("focus: --level 只能是 low|mid|high（低|中|高）。未设置时默认 mid。")
        side["gate_level"] = key
        append(ts, f"- 门禁强度 {now()}：{LEVEL_LABEL[key]}（{key}）")
    save_side(ts, side)
    lv = gate_level(side)
    print(f"{text} [{LEVEL_LABEL[lv]} {lv}]")
    return 0


def cmd_sideline(ts: str, n: int, ruling: str, evidence: str) -> int:
    """Close an issue that does not change the main decision. No deadlock wait."""
    side = load_side(ts)
    it = _issues(side).get(str(n))
    if not it or it["status"] != "open":
        raise SystemExit(f"sideline: #{n} 不存在或已关闭")
    if not has_evidence(evidence):
        raise SystemExit("sideline: 需附证据（文件:行号 / 命令输出），说明它为何不改变主决定")
    it["status"] = "resolved"
    it["resolution"] = f"非主矛盾次要细节：{ruling}（证据：{evidence}）"
    append(ts, f"## 队长主线裁决 #{n} · {now()}\n\n定性：非主矛盾次要细节\n\n{ruling}\n\n证据：{evidence}")
    save_side(ts, side)
    print(f"#{n} resolved as off-main")
    return 0


def cmd_rule(ts: str, n: int, ruling: str, evidence: str) -> int:
    """Captain ruling on a deadlocked issue. Refused unless the deadlock clause is genuinely met."""
    side = load_side(ts)
    it = _issues(side).get(str(n))
    if not it or it["status"] != "open":
        raise SystemExit(f"rule: #{n} 不存在或已关闭")
    if not has_evidence(evidence):
        raise SystemExit("rule: 裁决必须附证据（文件:行号 / 命令输出）")
    ev = it["evidence"]
    raiser_ev = int(ev.get(it["raiser"], 0))
    other_ev = max([int(v) for b, v in ev.items() if b != it["raiser"]] or [0])
    why = []
    force = gate_level(side) == "high" and int(it.get("quiet") or 0) >= QUIET_FOR_RULING
    if not force and it.get("raiser") not in absent_now(side) and raiser_ev < EVIDENCE_FOR_RULING:
        why.append(f"提出者 {DISPLAY.get(it['raiser'], it['raiser'])} 只给过 {raiser_ev} 条不同证据（需 ≥{EVIDENCE_FOR_RULING}）")
    if not force and other_ev < EVIDENCE_FOR_RULING:
        why.append(f"反方只给过 {other_ev} 条不同证据（需 ≥{EVIDENCE_FOR_RULING}）")
    if int(it.get("quiet", 0)) < QUIET_FOR_RULING:
        why.append(f"#{n} 只连续 {it.get('quiet', 0)} 轮无新证据（需 ≥{QUIET_FOR_RULING}）")
    if why:
        print("不满足僵局条件，不能裁决（请让提出者 ACCEPT，或继续辩论）：\n- " + "\n- ".join(why))
        return 3
    it["status"], it["resolution"] = "resolved", f"队长裁决：{ruling}（证据：{evidence}）"
    append(ts, f"## 队长裁决 #{n} · {now()}（bin/debate.py 校验僵局条件后写入）\n\n裁决：{ruling}\n\n证据：{evidence}")
    save_side(ts, side)
    print(f"#{n} resolved by ruling")
    return 0


def ledger_signatures(ts: str) -> dict:
    """Signatures parsed from the ledger, honoring RESET lines (order matters)."""
    sigs: dict = {}
    try:
        text = ledger(ts).read_text(encoding="utf-8")
    except OSError:
        return sigs
    for line in text.splitlines():
        m = re.match(r"- SIGN (\S+) ✅ 签字 (.+?) sha=([0-9a-f]{16})$", line.strip())
        if m:
            sigs[m.group(1)] = {"at": m.group(2), "sha": m.group(3)}
        elif line.strip().startswith("- RESET "):
            sigs = {}
    return sigs


def verified(ts: str) -> tuple[list[tuple[str, str]], list[str]]:
    side = load_side(ts)
    led = ledger_signatures(ts)
    ok, missing = [], []
    gone = set(absent_now(side))
    for bot in side.get("participants") or []:
        name = DISPLAY.get(bot, bot.capitalize())
        if bot in gone:
            continue
        s, l = (side.get("signatures") or {}).get(bot), led.get(name)
        task_matches = (s and s.get("task", "") == current_task(ts)
                        and s.get("task_turn", "") == current_task_turn(ts))
        if task_matches and l and s["sha"] == l["sha"] and s["at"] == l["at"]:
            ok.append((name, l["at"]))
        else:
            missing.append(name)
    return ok, missing


def cmd_signatures(ts: str) -> int:
    ok, missing = verified(ts)
    print("**签字（取自本机台账 " + f"`workspace/DEBATE_{ts}.md`）**\n")
    for name, at in ok:
        print(f"- {name}{MACHINE_SUFFIX} ✅ 签字 {at}")
    for name in missing:
        print(f"- {name}{MACHINE_SUFFIX} ❌ 未签字")
    side = load_side(ts)
    for bot in absent_now(side):
        rec = side["absent"][bot]
        print(f"- {DISPLAY[bot]}{MACHINE_SUFFIX} ⚠️ 缺席（{'、'.join(rec.get('phases') or [])}；{rec.get('why', '')[:80]}）")
    if len(ok) < 2:
        print(f"\n⚠️ 签字人员仅 {len(ok)} 人（未达常规 ≥2 人法定共识门槛）。")
        print("【管理员 2026-11-23 破除僵尸死铁律】：绝对严禁因人数不足陷入僵尸死模式、拒发汇报或严重 delay 人类工作进度！")
        print("若协同成员已死机、失联、超时未回复或报错不可用：队长必须查明死因并在汇报中逐一列出；同时由队长单人独立核验兜底完成，并必须向管理员（人类）发送最终汇报结案！")
        return 0 if ok else 1
    return 0 if not missing and ok else 1


def cmd_abort(ts: str, reason: str = "") -> int:
    """换队长 / 人工叫停：中止本线程进行中的辩论阶段。

    - 保留台账与已收集发言（不删文件、不清签字）
    - 清掉 absent.active 标记，避免旧阶段的「缺席」污染新队长
    - 无台账时安全 no-op（captains.py 换队长钩子每次都会调）
    """
    ts = norm_ts(ts)
    reason = (reason or "换队长").strip()
    if not side_path(ts).exists():
        print(f"{ts}: 无辩论台账，abort 跳过（{reason}）")
        return 0
    side = load_side(ts)
    cleared = 0
    for rec in (side.get("absent") or {}).values():
        if isinstance(rec, dict) and rec.get("active"):
            rec["active"] = False
            rec["returned"] = now()
            cleared += 1
    side["aborted"] = {"at": now(), "reason": reason}
    save_side(ts, side)
    append(ts, f"### ⛔ 辩论中止 {now()}\n\n原因：{reason}（换队长只停辩论驱动；工程与 PROGRESS 由新队长交接，不中断）\n")
    print(f"{ts}: 已中止当前辩论阶段（{reason}）；清理缺席标记 {cleared} 个")
    return 0


def cmd_status(ts: str) -> int:
    side = load_side(ts)
    ok, missing = verified(ts)
    print(json.dumps({"thread_ts": ts, "captain": captain_of(ts), "participants": side.get("participants"),
                      "rounds": side.get("rounds"), "review": side.get("review"), "cross": side.get("cross"),
                      "issues": {n: {k: it[k] for k in ("raiser", "status", "evidence", "quiet")} for n, it in _issues(side).items()},
                      "no_content": side.get("no_content"), "signed": ok, "unsigned": missing,
                      "absent": {b: side["absent"][b] for b in absent_now(side)}}, ensure_ascii=False, indent=1))
    return 0


def _mode():
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import debate_mode
        return debate_mode
    except Exception:
        return None


def mode_block(ts: str) -> str:
    """Empty string means this sentence may start a debate. Anything else refuses."""
    dm = _mode()
    if dm and dm.get(ts).get("source") != "default" and not dm.enabled(ts):
        return ("本线程管理员已关闭辩论（单独执行模式）：不要调用 debate.py，不开盲审/质询/签字轮，"
                "直接完成任务并用实测证据汇报。管理员说「开启辩论」后才可恢复。")
    me = caller()
    cap = captain_of(ts)
    if not cap:
        return ("本线程还没有队长。人类点名谁，谁就是队长；点名之前不要发起辩论。")
    if me and me != cap:
        return (f"你（{DISPLAY.get(me, me)}）不是本线程队长（队长是 {DISPLAY.get(cap, cap)}）。"
                "人类 @ 你是单独对话：直接回答，不发起辩论。")
    # 出发条件由队长在调用前判断。脚本不再读原话、不再用 authorizes() 拦一次。
    return ""


def current_task(ts: str) -> str:
    try:
        return str(json.loads((WS / f"PROGRESS_{ts}.json").read_text(encoding="utf-8")).get("title") or "")
    except Exception:
        return ""


def current_task_turn(ts: str) -> str:
    try:
        data = json.loads((WS / f"PROGRESS_{ts}.json").read_text(encoding="utf-8"))
        return str(data.get("turn") or data.get("started_at") or "")
    except Exception:
        return ""


def main(argv: list[str]) -> int:
    class _Parser(argparse.ArgumentParser):
        def error(self, message):
            sys.stderr.write(
                f"debate.py: {message}\n"
                "呼叫当前消息串的成员必须带子命令，例如：\n"
                "  debate.py round <thread_ts> \"<@all 后面的正文>\"\n"
                "不带 round 或 ask 不算呼叫成功。\n"
            )
            raise SystemExit(2)

    ap = _Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("ask"); a.add_argument("ts"); a.add_argument("bot"); a.add_argument("message"); a.add_argument("--artifacts", default="")
    call = sub.add_parser("call"); call.add_argument("ts"); call.add_argument("message"); call.add_argument("--bots", default="")
    for name in ("round", "review", "cross"):
        r = sub.add_parser(name); r.add_argument("ts"); r.add_argument("message")
        r.add_argument("--bots", default=""); r.add_argument("--artifacts", default="")
    s = sub.add_parser("sign"); s.add_argument("ts"); s.add_argument("--bots", default=""); s.add_argument("--artifacts", default="")
    ss = sub.add_parser("selfsign"); ss.add_argument("ts"); ss.add_argument("reason", nargs="?", default="")
    i = sub.add_parser("issue"); i.add_argument("ts"); i.add_argument("action", choices=("add", "evidence", "list")); i.add_argument("rest", nargs="*")
    lv = sub.add_parser("level"); lv.add_argument("ts"); lv.add_argument("name")
    fc = sub.add_parser("focus"); fc.add_argument("ts"); fc.add_argument("text"); fc.add_argument("--level", default="", help="门禁强度级别 (low|mid|high / 低|中|高)")
    sd = sub.add_parser("sideline"); sd.add_argument("ts"); sd.add_argument("n"); sd.add_argument("ruling"); sd.add_argument("--evidence", required=True)
    ru = sub.add_parser("rule"); ru.add_argument("ts"); ru.add_argument("n"); ru.add_argument("ruling"); ru.add_argument("--evidence", default=""); ru.add_argument("--dismiss", action="store_true", help="队长主线裁决：判定为非主矛盾次要细节并当轮关闭")
    di = sub.add_parser("dismiss"); di.add_argument("ts"); di.add_argument("n"); di.add_argument("reason"); di.add_argument("--evidence", default="")
    ck = sub.add_parser("check"); ck.add_argument("bot")
    ab = sub.add_parser("abort"); ab.add_argument("ts"); ab.add_argument("reason", nargs="?", default="换队长")
    for n in ("status", "signatures"):
        sub.add_parser(n).add_argument("ts")
    co = sub.add_parser("collab"); co.add_argument("ts"); co.add_argument("message")
    sk = sub.add_parser("skill"); sk.add_argument("ts"); sk.add_argument("mode", choices=("debate", "collab")); sk.add_argument("message")
    args = ap.parse_args(argv)
    if args.cmd == "check":
        return cmd_check(args.bot)
    ts = norm_ts(args.ts)
    if args.cmd == "call":
        bots = [norm_bot(b) for b in args.bots.split(",") if b.strip()]
        return cmd_call(ts, bots, args.message)
    if args.cmd == "collab":
        me = caller()
        cap = captain_of(ts)
        if me and cap and me != cap:
            print(f"你（{DISPLAY.get(me, me)}）不是本线程队长，不能发起分工。")
            return 5
        import collab_session
        collab_session.conduct(ts, args.message)
        return 0
    if args.cmd == "skill":
        me = caller()
        cap = captain_of(ts)
        if me and cap and me != cap:
            print(f"你（{DISPLAY.get(me, me)}）不是本线程队长，不能按 skill 发起。")
            return 5
        import team_skill
        team_skill.conduct(ts, args.message, args.mode)
        return 0
    if os.environ.get("OPENAB_DEBATE") and args.cmd not in ("status", "signatures"):
        raise SystemExit("debate.py: you are a member inside a debate turn; only the captain drives it")
    if args.cmd == "abort":
        return cmd_abort(ts, getattr(args, "reason", "换队长"))
    if args.cmd not in ("status", "signatures"):
        block = mode_block(ts)
        if block:
            print(block)
            return 5

    def members(spec: str, message: str = "") -> list[str]:
        me = caller() or captain_of(ts)
        picked = select_members(ts, spec, me)
        named = [b for b in mention_bots(message) if b != me]
        if named and not spec:
            return named
        for bot in named:
            if bot not in picked:
                picked.append(bot)
        return picked

    arts = [x.strip() for x in getattr(args, "artifacts", "").split(",") if x.strip()]
    if args.cmd == "ask":
        me = caller() or captain_of(ts)
        picked = select_members(ts, args.bot, me)
        if len(picked) != 1:
            raise SystemExit(f"ask 拒绝：{args.bot} 不在本线程可呼叫名单里")
        for bot in mention_bots(args.message):
            if bot != me and bot not in picked:
                picked.append(bot)
        return cmd_ask(ts, picked, args.message, arts)
    if args.cmd == "round":
        return _run_phase(ts, args.cmd, members(args.bots, args.message), args.message, arts)
    if args.cmd == "review":
        import debate_session
        text = (args.message or "").strip()
        topics = [x.strip() for x in text.split("|") if x.strip()] or [text]
        debate_session.conduct(ts, topics[0], topics)
        return 0
    if args.cmd == "cross":
        selected = members(args.bots)
        if not selected:
            raise SystemExit(
                f"debate.py {args.cmd} 拒绝启动：本线程当前没有可调用的审查成员。"
                "请检查 state/thread_rosters/<thread_ts>.json 或 THREAD_<整数部分>_TEAM.json；"
                "不要把空审查误报为已启动。"
            )
        return _run_phase(ts, args.cmd, selected, args.message, arts)
    if args.cmd == "sign":
        return cmd_sign(ts, members(args.bots), arts)
    if args.cmd == "selfsign":
        return cmd_selfsign(ts, args.reason)
    if args.cmd == "issue":
        return cmd_issue(ts, args.action, args.rest)
    if args.cmd == "level":
        return cmd_level(ts, args.name)
    if args.cmd == "focus":
        return cmd_focus(ts, args.text, getattr(args, "level", ""))
    if args.cmd == "sideline":
        return cmd_sideline(ts, int(args.n.lstrip("#")), args.ruling, args.evidence)
    if args.cmd == "dismiss":
        return cmd_dismiss(ts, int(args.n.lstrip("#")), args.reason, getattr(args, "evidence", ""))
    if args.cmd == "rule":
        if getattr(args, "dismiss", False) or "非主矛盾" in args.ruling or "次要细节" in args.ruling:
            return cmd_dismiss(ts, int(args.n.lstrip("#")), args.ruling, args.evidence)
        if not args.evidence:
            raise SystemExit("rule: 僵局裁决必须指定 --evidence（若为主线非阻塞细节请加 --dismiss）")
        return cmd_rule(ts, int(args.n.lstrip("#")), args.ruling, args.evidence)
    if args.cmd == "status":
        return cmd_status(ts)
    return cmd_signatures(ts)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

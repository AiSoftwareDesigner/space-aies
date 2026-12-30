"""Deterministic, persistent visual color + short-code registry for ChatGPT Projects and Sessions."""
from __future__ import annotations

import json
import os
import re
import threading
import time

_PROJ_SWATCHES: tuple[tuple[str, str, str], ...] = (
    ("🟦", "blue", "#2563EB"),
    ("🟩", "green", "#16A34A"),
    ("🟧", "orange", "#EA580C"),
    ("🟪", "purple", "#9333EA"),
    ("🟨", "yellow", "#CA8A04"),
    ("🟥", "red", "#DC2626"),
    ("🟫", "brown", "#78350F"),
)

_SESS_SWATCHES: tuple[tuple[str, str, str], ...] = (
    ("🟢", "green", "#16A34A"),
    ("🟣", "purple", "#9333EA"),
    ("🟠", "orange", "#EA580C"),
    ("🟡", "yellow", "#CA8A04"),
    ("🔴", "red", "#DC2626"),
    ("🟤", "brown", "#78350F"),
    ("🔵", "blue", "#2563EB"),
)

_LOCK = threading.RLock()
_CACHE: dict[str, tuple[float, dict]] = {}


def canonical_project_info(project_url: str = "", conv: str = "") -> tuple[str, str, str]:
    """Return (canonical_project_id, tail4, clickable_project_url)."""
    raw_proj = str(project_url or "").strip()
    raw_conv = str(conv or "").strip()
    pid = ""
    link = ""
    for u in (raw_proj, raw_conv):
        if not u:
            continue
        m = re.search(r"/g/(g-p-[0-9a-zA-Z]+)", u)
        if m:
            pid = m.group(1)
            break
    if not pid:
        for u in (raw_proj, raw_conv):
            if not u:
                continue
            m = re.search(r"/g/([^/?#]+)", u)
            if m:
                slug = m.group(1)
                pid = slug.split("-slack-", 1)[0]
                break
    if pid:
        if raw_proj and "/g/" in raw_proj:
            link = raw_proj if raw_proj.startswith("http") else ("https://chatgpt.com" + raw_proj)
        elif raw_conv:
            base = re.match(r"^(https?://[^/]+)", raw_conv)
            host = base.group(1) if base else "https://chatgpt.com"
            m_slug = re.search(r"/g/([^/?#]+)", raw_conv)
            slug = m_slug.group(1) if m_slug else pid
            link = f"{host}/g/{slug}/project"
    clean_tail = re.sub(r"[^0-9a-zA-Z]+", "", pid)[-4:] if pid else ""
    return pid, clean_tail, link


def canonical_session_info(conv: str = "") -> tuple[str, str, str]:
    """Return (canonical_session_id, tail4, clickable_conv_url)."""
    raw = str(conv or "").strip()
    if not raw or "/c/" not in raw:
        return "", "", ""
    m = re.search(r"/c/([0-9a-zA-Z_-]+)", raw)
    if not m:
        return "", "", ""
    cid = m.group(1)
    tail4 = re.sub(r"[^0-9a-zA-Z]+", "", cid)[-4:]
    link = raw if raw.startswith("http") else ("https://chatgpt.com" + raw)
    return cid, tail4, link


def _pair_combos(palette: tuple[tuple[str, str, str], ...]) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    for i, (ico_a, hue_a, hex_a) in enumerate(palette):
        for j, (ico_b, _hue_b, _hex_b) in enumerate(palette):
            if i != j:
                out.append((ico_a + ico_b, hue_a, hex_a))
    return out


_PROJ_COMBOS = _pair_combos(_PROJ_SWATCHES)
_SESS_COMBOS = _pair_combos(_SESS_SWATCHES)


def _load_unlocked(path: str) -> dict:
    try:
        st = os.stat(path)
        mtime = st.st_mtime
        cached = _CACHE.get(path)
        if cached and cached[0] == mtime:
            return cached[1]
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            data.setdefault("proj_seq", len(data.get("projects") or {}))
            data.setdefault("sess_seq", len(data.get("sessions") or {}))
            data.setdefault("projects", {})
            data.setdefault("sessions", {})
            _CACHE[path] = (mtime, data)
            return data
    except FileNotFoundError:
        pass
    except Exception:
        pass
    fresh = {"proj_seq": 0, "sess_seq": 0, "projects": {}, "sessions": {}}
    _CACHE[path] = (0.0, fresh)
    return fresh


def _save_unlocked(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    try:
        mtime = os.stat(path).st_mtime
    except OSError:
        mtime = time.time()
    _CACHE[path] = (mtime, data)


def _pick_swatch(
    existing: dict,
    seq_idx_zero: int,
    palette: tuple[tuple[str, str, str], ...],
    combos: list[tuple[str, str, str]],
    avoid_hue: str = "",
) -> tuple[str, str, str]:
    used_single = {v.get("swatch") for v in existing.values() if isinstance(v, dict) and v.get("swatch")}
    # Prefer unused single swatches whose hue contrasts with avoid_hue first.
    for prefer_contrast in (True, False):
        for ico, hue, hx in palette:
            if ico in used_single:
                continue
            if prefer_contrast and avoid_hue and hue == avoid_hue:
                continue
            return ico, hue, hx
    # After all 7 single swatches are allocated, use distinct 2-swatch combos (42 combinations).
    if avoid_hue:
        used_combos = {v.get("swatch") for v in existing.values() if isinstance(v, dict)}
        for ico, hue, hx in combos:
            if ico not in used_combos and hue != avoid_hue:
                return ico, hue, hx
    combo_idx = max(0, seq_idx_zero - len(palette)) % len(combos)
    return combos[combo_idx]


_PLACEHOLDER_NAME_RE = re.compile(
    r"^(?:slack[-_]\d+|[PS]\d+(?:·[0-9a-zA-Z]+)?|BC-\d+|旁路\d*|新建|待新建|待确认|常规会话|团队任务|对话项目|团队协作任务)$",
    re.I,
)
_NOISE_TEXT_RE = re.compile(
    r"(?:triad\s*probe|probe\s*#\d+|reply\s+exactly\s+with|进度条检测到本线程队长已停|alarm_clock|^收到[，,。.]|^【?(?:更正|系统))",
    re.I,
)
_PLACEHOLDER_PAT_FIX = None
_PLACEHOLDER_PAT_FIX = None
_PLACEHOLDER_PAT_FIX = None
_PLACEHOLDER_PAT_FIX = None
_PLACEHOLDER_PAT_FIX = None
_CAPTAIN_FILLER_RE = re.compile(
    r"^(?:"
    r"(?:现在|目前|下面|接下来)+(?:开始)?(?:你|您)?(?:来)?(?:担任|当|是)(?:我们的|本?场|本?线程)?队长(?:了)?|"
    r"(?:请你|请|麻烦|辛苦)*(?:作为队长)?(?:来)?(?:联合|带上|协同|组织)(?:你的)?(?:所有)?(?:团队)?(?:成员|队员|同事|伙伴)*|"
    r"(?:来|去)?(?:一起|共同)?(?:帮我)?(?:继续)?完成(?:这个|该|此)?(?:项目|任务)|"
    r"(?:这|那)?(?:就是|是)我要的|(?:我的|具体)?需求|(?:我)?(?:接[下接]?来|接下来|下面|这就|马上)?发(?:给|到)你|"
    r"(?:你|你们)?必须(?:完全)?基于(?:阅读)?源码(?:的基础上)?(?:来)?(?:帮我)?完成(?:这个)?任务|"
    r"(?:绝对|绝)?不允许胡编乱造|我非常满意(?:当天|现在|目前)的?效果|然后呢|然后我举个例子啊|"
    r"(?:就是说)?按照我的理解|你应该(?:很)?了解我的(?:思维方式|习惯)了?|"
    r"这个画的(?:非常|太|挺)?好|昨天刚生成的\s*skill\s*(?:应该)?也给队长了|然后去找队长要一下|"
    r"(?:然后|再)?(?:请|你)?(?:结合实际的?代码|按照(?:这个)?\s*skill\s*的思路)(?:帮我)?|"
    r"(?:你们两个|大家)?(?:分别|一起)?|"
    r"(?:请你们|请问|请你|麻烦你|你们两个|你们|请|你|再|先|接着|顺便|想问一下)(?:帮我|给我|为我)?|"
    r"(?:帮我|给我|为我)|(?:组成|组建)(?:一个)?(?:团队|小组)|"
    r"(?:看下|看一下|查下|查一下|分析一下|分析下|讲解一下|讲解下|梳理一下|梳理下|解释一下|解释下|研究一下)|"
    r"(?:就是说|也就是说|对吧|对不对|其实|就是|从)$|"
    r"^(?:就是说|也就是说|对吧|对不对|其实|就是)"
    r")[，,。.！!：:？?\s]*"
)
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{1,30}|3D|2D")
_WEAK_IDENT = {"skill", "open", "code", "file", "test", "ok", "bot", "web"}


def _smart_clip(text: str, max_len: int) -> str:
    s = (text or "").strip(" ，,。.：:；;、.-_")
    if len(s) <= max_len:
        return s
    m = re.search(r"[A-Za-z0-9_.-]+$", s[: max_len + 1])
    if m and m.start() > 4 and len(s) > max_len:
        if max_len < len(s) and re.match(r"[A-Za-z0-9_.-]", s[max_len]):
            return s[: m.start()].rstrip(" ，,。.：:；;、.-_")
    return s[:max_len].rstrip(" ，,。.：:；;、.-_")


def sanitize_badge_label(label: str, max_len: int = 20) -> str:
    """Keep Slack mrkdwn <url|tag> safe and clean."""
    s = re.sub(r"[|<>\n\r`\[\]*]+", " ", str(label or ""))
    s = re.sub(r"\s+", " ", s).strip(" ，,。.：:；;、.-_")
    return _smart_clip(s, max_len)


def is_placeholder_name(name: str) -> bool:
    s = (name or "").strip()
    return (not s) or bool(_PLACEHOLDER_NAME_RE.match(s))


def _peel_filler(text: str) -> str:
    cur = (text or "").strip(" ，,。.：:；;、")
    for _ in range(18):
        nxt = _CAPTAIN_FILLER_RE.sub("", cur).strip(" ，,。.：:；;、")
        nxt = re.sub(r"^(?:请你们|请问|请你|请|麻烦你|帮我|给我|你们两个分别|你们两个|你们|你|然后|再|就是|把|将)\s*", "", nxt).strip(" ，,。.：:；;、")
        nxt = re.sub(r"^(?:看下|看一下|查下|查一下|分析一下|分析下|讲解一下|讲解下|梳理一下|梳理下|解释一下|解释下|研究一下)\s*", "", nxt).strip(" ，,。.：:；;、")
        if not nxt:
            return ""
        if nxt == cur:
            break
        cur = nxt
    return cur


def summarize_semantic_title(text: str, *, fallback: str = "常规会话", max_len: int = 20) -> str:
    """Distill a human Slack prompt into a crisp semantic label for ChatGPT Project/Session."""
    s = str(text or "").strip()
    if not s:
        return fallback
    s = re.sub(r"<https?://[^|>\s]+\|([^>\n]+)>", r"\1", s)
    s = re.sub(r"<https?://[^>]+>|https?://\S+", " ", s)
    s = re.sub(r"<@[UW][A-Z0-9]+(?:\|[^>]*)?>", " ", s)
    s = re.sub(r"<#[CD][A-Z0-9]+\|([^>\n]+)>", r"\1", s)
    s = re.sub(r":[a-zA-Z0-9_\-+]+:", " ", s)
    s = re.sub(r"↩️\s*\*?回复\s+\d{1,2}:\d{2}(?:\s+的消息)?\*?\s*(?:「[^」\n]*」|（语音）)?", " ", s)
    s = re.sub(r"【顺位(?:接任|继承)[^】]*】\s*(?:原队长\s*chatgptweb[^。\n]*[。\n]?)?", " ", s)
    s = re.sub(r"(?m)^(?:📌|🔀)\s*\*?(?:主路|旁路)\*?[^\n]*", " ", s)
    s = re.sub(r"(?:^|\s)@(?:主路|旁路|same|bundle|bypass)(?:[:：]\S+)?", " ", s, flags=re.I)
    s = re.sub(r"(?:模型|强度)[:：]\S+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if not s or _NOISE_TEXT_RE.search(s):
        return fallback

    # Normalize common ASR/voice typos cleanly before extracting domain terms/clauses
    s = re.sub(r"(?<![a-z0-9_])dma[\s_-]*(?:he|hi|hit|hip)(?![a-z0-9_])", "dma-heap", s, flags=re.I)
    s = re.sub(r"(?<![a-z0-9_])dmahi(?![a-z0-9_])", "dma-heap", s, flags=re.I)
    s = re.sub(r"三\s*[dD]|3\s*[dD]", "3D", s)
    s = re.sub(r"(?<![a-z0-9_])(?:i\s*control|io\s*control)(?![a-z0-9_])", "ioctl", s, flags=re.I)
    s = re.sub(r"(?<![a-z0-9_])file\s+operations?(?![a-z0-9_])", "file_operations", s, flags=re.I)
    s = re.sub(r"购买连接", "购买链接", s)

    # Collect strong technical/domain identifiers first, weak ones as backup
    strong_ids, weak_ids = [], []
    for m in _IDENT_RE.finditer(s):
        tok = m.group(0)
        lst = weak_ids if tok.lower() in _WEAK_IDENT else strong_ids
        if tok.lower() not in [x.lower() for x in lst]:
            lst.append(tok)
    idents = strong_ids or weak_ids

    clauses = [c.strip(" ，,。.：:；;、！？!?") for c in re.split(r"[。\n！？!?;；，,]+", s) if c.strip()]
    best_clause = ""
    best_score = -999
    fallback_clause = ""
    _ACTION_KW = ("梳理", "分析", "讲解", "重绘", "重新画", "交互图", "3D", "模型", "设备节点", "购买链接", "变量", "宏", "作用", "调用链", "排查", "修复")
    _WEAK_FRAG_RE = re.compile(r"^(?:就是)?(?:当前|现在)?(?:我们|它|这)|(?:里面|的时候|来说|来讲|对吧|对不对)$")
    for idx, cl in enumerate(clauses):
        c2 = _peel_filler(cl)
        c2 = re.sub(r"^(?:就是)?(?:当前我们|我们当前|当前)\s*", "", c2).strip(" ，,。.：:；;、")
        c2 = re.sub(r"(?:驱动)?(?:里面|中)$", "驱动" if "驱动" in c2 and not c2.endswith("驱动") else "", c2).strip(" ，,。.：:；;、")
        if len(c2) < 4 or _NOISE_TEXT_RE.search(c2):
            continue
        if re.search(r"现在.*队长|接[下接]?来发(?:给|到)你|按照我的理解|了解我的思维|已判定失联|原队长|顺位(?:接任|继承)", c2):
            continue
        if not fallback_clause:
            fallback_clause = c2
        score = 0
        if idents and idents[0].lower() in c2.lower():
            score += 10
        elif any(tok.lower() in c2.lower() for tok in idents[:4]):
            score += 6
        if any(kw in c2 for kw in _ACTION_KW):
            score += 8
        if _WEAK_FRAG_RE.search(cl.strip()):
            score -= 7
        score -= idx * 0.2
        if score > best_score:
            best_score = score
            best_clause = c2

    chosen = best_clause or fallback_clause or _peel_filler(s) or s
    chosen = re.sub(r"(?:这个|该|此)?函数的(?:主要)?作用", "作用", chosen)
    chosen = re.sub(r"函数中的(?:所有的?)?", "", chosen)
    chosen = re.sub(r"(?:你)?都要展开(?:帮我)?讲解", "与展开讲解", chosen)
    chosen = re.sub(r"(?:并|然后)?转化成(?:我们的)?", "与", chosen)
    chosen = re.sub(r"(?:然后|顺便|接下来|另外)(?:再)?", "", chosen)
    chosen = re.sub(r"变量和宏定义", "变量与宏", chosen)
    chosen = re.sub(r"按?严格结合源码(?:和我的需求)?(?:制作好?给我)?", "与源码制作", chosen)
    chosen = re.sub(r"的代码(?:给我)?", "", chosen)
    chosen = re.sub(r"(?:代码)?重新梳理(?:一遍)?", "梳理", chosen)
    chosen = re.sub(r"的?(?:角度|来讲|来说)", "", chosen)
    chosen = re.sub(r"^(?:把|将|的|从)", "", chosen)
    chosen = re.sub(r"\s+", " ", chosen).strip(" ，,。.：:；;、")

    res = chosen
    if idents:
        lead_id = idents[0]
        if lead_id.lower() not in res.lower():
            room = max(4, max_len - len(lead_id) - 1)
            res = f"{lead_id} {res[:room]}" if room >= 4 else lead_id
        elif "变量" in s and "宏" in s and ("变量" not in res or "宏" not in res) and len(lead_id) + 5 <= max_len:
            res = f"{lead_id}作用与变量宏"
        if "3D" in s and "3D" not in res and len(res) + 3 <= max_len:
            res = f"{res}与3D"
    clean = sanitize_badge_label(res, max_len=max_len)
    if clean and not is_placeholder_name(clean):
        return clean
    return sanitize_badge_label(s, max_len=max_len) or fallback


def resolve_visuals(
    state_path: str,
    project_url: str = "",
    conv: str = "",
    project_name: str = "",
    session_name: str = "",
    update_project_name: bool = False,
    update_session_name: bool = False,
) -> dict[str, dict[str, str]]:
    """Resolve persistent color swatch, semantic name, short tag (P#/S#), tail4, and link."""
    pid, ptail, plink = canonical_project_info(project_url, conv)
    cid, ctail, clink = canonical_session_info(conv)
    clean_pname = sanitize_badge_label(project_name, max_len=20)
    clean_sname = sanitize_badge_label(session_name, max_len=18)
    out: dict[str, dict[str, str]] = {"project": {}, "session": {}}
    if not pid and not cid:
        return out

    with _LOCK:
        data = _load_unlocked(state_path)
        dirty = False
        proj_hue = ""

        if pid:
            projects = data.setdefault("projects", {})
            rec = projects.get(pid)
            if not isinstance(rec, dict):
                seq = int(data.get("proj_seq") or 0) + 1
                data["proj_seq"] = seq
                ico, hue, hx = _pick_swatch(projects, seq - 1, _PROJ_SWATCHES, _PROJ_COMBOS)
                rec = {
                    "code": f"P{seq}",
                    "tail": ptail,
                    "name": clean_pname if (clean_pname and not is_placeholder_name(clean_pname)) else "",
                    "swatch": ico,
                    "hue": hue,
                    "hex": hx,
                    "at": time.time(),
                }
                projects[pid] = rec
                dirty = True
            elif clean_pname and not is_placeholder_name(clean_pname):
                if update_project_name or is_placeholder_name(str(rec.get("name") or "")):
                    if rec.get("name") != clean_pname:
                        rec["name"] = clean_pname
                        dirty = True
            proj_hue = str(rec.get("hue") or "")
            out["project"] = {
                "id": pid,
                "code": str(rec.get("code") or "P?"),
                "tail": str(rec.get("tail") or ptail),
                "name": str(rec.get("name") or clean_pname or ""),
                "swatch": str(rec.get("swatch") or "🟦"),
                "hue": proj_hue,
                "hex": str(rec.get("hex") or "#2563EB"),
                "url": plink,
            }

        if cid:
            sessions = data.setdefault("sessions", {})
            rec = sessions.get(cid)
            if not isinstance(rec, dict):
                seq = int(data.get("sess_seq") or 0) + 1
                data["sess_seq"] = seq
                ico, hue, hx = _pick_swatch(
                    sessions, seq - 1, _SESS_SWATCHES, _SESS_COMBOS, avoid_hue=proj_hue
                )
                rec = {
                    "code": f"S{seq}",
                    "tail": ctail,
                    "name": clean_sname if (clean_sname and not is_placeholder_name(clean_sname)) else "",
                    "swatch": ico,
                    "hue": hue,
                    "hex": hx,
                    "proj": pid,
                    "at": time.time(),
                }
                sessions[cid] = rec
                dirty = True
            elif clean_sname and not is_placeholder_name(clean_sname):
                if update_session_name or is_placeholder_name(str(rec.get("name") or "")):
                    if rec.get("name") != clean_sname:
                        rec["name"] = clean_sname
                        dirty = True
            out["session"] = {
                "id": cid,
                "code": str(rec.get("code") or "S?"),
                "tail": str(rec.get("tail") or ctail),
                "name": str(rec.get("name") or clean_sname or ""),
                "swatch": str(rec.get("swatch") or "🟢"),
                "hue": str(rec.get("hue") or "green"),
                "hex": str(rec.get("hex") or "#16A34A"),
                "url": clink,
            }

        if dirty:
            _save_unlocked(state_path, data)

    return out

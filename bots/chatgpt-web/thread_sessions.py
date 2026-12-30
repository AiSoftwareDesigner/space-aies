"""Slack thread <-> ChatGPT account Project + 1:1 main & named bypass sessions.

Model (管理员硬需求):
  - One human Slack thread sticks to one ChatGPT account.
  - That thread owns one Project on the account (shared context/memory).
  - Main line uses one remembered /c session inside that Project.
  - Each bypass (旁路) has a unique label (user-provided or auto-assigned e.g. 旁路1)
    and a strict 1:1 /c session inside that SAME Project. Never cross-reuse an
    unrelated bypass's /c session.
"""
from __future__ import annotations

import re
import time

import convs

MAX_BYPASS = 0  # 0 = unlimited


def _acct_bucket(rec: dict, acct: str) -> dict:
    rec = rec if isinstance(rec, dict) else {}
    projects = rec.get("projects")
    if not isinstance(projects, dict):
        projects = {}
        if rec.get("project_url") and rec.get("acct"):
            projects[str(rec["acct"])] = {
                "url": rec["project_url"],
                "at": rec.get("at") or time.time(),
            }
        rec["projects"] = projects
    return projects.setdefault(acct, {})


def project_url(rec: dict | None, acct: str) -> str | None:
    if not rec or not acct:
        return None
    bucket = _acct_bucket(rec, acct)
    url = bucket.get("url") or ""
    if url and ("/project" in url or "/g/g-p-" in url or "/g/" in url):
        return url
    legacy = rec.get("project_url") or ""
    if legacy and rec.get("acct") == acct and ("/project" in legacy or "/g/g-p-" in legacy or "/g/" in legacy):
        return legacy
    return None


def set_project(rec: dict, acct: str, url: str, now: float | None = None) -> dict:
    if not acct or not url:
        return rec
    now = now or time.time()
    bucket = _acct_bucket(rec, acct)
    bucket["url"] = url
    bucket["at"] = now
    rec["project_url"] = url
    return rec


def bypass_list(rec: dict | None, acct: str) -> list[dict]:
    if not rec or not acct:
        return []
    bucket = _acct_bucket(rec, acct)
    raw = bucket.get("bypass")
    if not isinstance(raw, list):
        raw = []
        bucket["bypass"] = raw
    out = []
    for i, item in enumerate(raw):
        if isinstance(item, str) and item:
            out.append({"id": f"b{i}", "label": f"b{i}", "url": item, "last_ts": None, "at": 0, "turns": 0})
        elif isinstance(item, dict) and (item.get("url") or item.get("id")):
            d = dict(item)
            d.setdefault("id", f"b{i}")
            d.setdefault("label", d["id"])
            out.append(d)
    bucket["bypass"] = out
    return out


def bypass_entry(rec: dict | None, acct: str, slot_id: str) -> tuple[str | None, str | None]:
    for item in bypass_list(rec, acct):
        if item.get("id") == slot_id:
            return item.get("url"), item.get("last_ts")
    return None, None


def _norm_label(label: str) -> str:
    s = re.sub(r"\s+", " ", str(label or "")).strip()
    return s.lstrip("#")[:32]


def resolve_named_bypass(
    rec: dict,
    acct: str,
    label: str = "",
    msg_ts: str = "",
    prefix: str = "旁路",
    slot_prefix: str = "tag",
    now: float | None = None,
) -> tuple[str, str, str | None, str | None]:
    """Strictly resolve or allocate a 1:1 bypass slot for (rec, acct, label).

    Returns (slot_id, final_label, existing_url_or_None, last_ts_or_None).
    Never reuses another bypass's /c URL.
    """
    now = now or time.time()
    bucket = _acct_bucket(rec, acct)
    items = bypass_list(rec, acct)
    want = _norm_label(label)

    if want:
        want_low = want.lower()
        for item in items:
            iid = str(item.get("id") or "")
            ilbl = _norm_label(str(item.get("label") or iid))
            iurl = str(item.get("url") or "")
            conv_tail = iurl.rstrip("/").rsplit("/", 1)[-1].lower() if "/c/" in iurl else ""
            if (
                iid.lower() == want_low
                or ilbl.lower() == want_low
                or iid.lower() == f"{slot_prefix}:{want_low}"
                or (conv_tail and len(want_low) >= 6 and conv_tail.startswith(want_low))
            ):
                return iid, ilbl or want, (iurl if "/c/" in iurl else None), item.get("last_ts")
        slot_id = want if ":" in want else f"{slot_prefix}:{want}"
        final_label = want
        auto = False
    else:
        used_labels = {_norm_label(str(it.get("label") or "")).lower() for it in items}
        used_ids = {str(it.get("id") or "").lower() for it in items}
        n = 1
        while True:
            cand_lbl = f"{prefix}{n}"
            cand_id = f"auto:{cand_lbl}"
            if cand_lbl.lower() not in used_labels and cand_id.lower() not in used_ids:
                break
            n += 1
        slot_id = cand_id
        final_label = cand_lbl
        auto = True

    # Prune empty/failed unlinked entries only when a positive cap is configured.
    if MAX_BYPASS and len(items) >= MAX_BYPASS:
        unlinked = [it for it in items if not (it.get("url") and "/c/" in str(it.get("url")))]
        if unlinked:
            oldest = min(unlinked, key=lambda x: float(x.get("at") or 0))
            items.remove(oldest)

    rec_item = {
        "id": slot_id,
        "label": final_label,
        "auto": auto,
        "owner_ts": str(msg_ts or ""),
        "url": None,
        "last_ts": None,
        "at": now,
        "turns": 0,
    }
    items.append(rec_item)
    bucket["bypass"] = items
    return slot_id, final_label, None, None


def upsert_bypass(
    rec: dict,
    acct: str,
    slot_id: str,
    url: str | None,
    ts: str,
    ok: bool = True,
    now: float | None = None,
    label: str = "",
) -> dict:
    """Remember / refresh one 1:1 bypass session."""
    if not acct or not slot_id:
        return rec
    now = now or time.time()
    bucket = _acct_bucket(rec, acct)
    items = bypass_list(rec, acct)
    found = None
    for item in items:
        if item.get("id") == slot_id:
            found = item
            break
    if found is None:
        found = {
            "id": slot_id,
            "label": _norm_label(label) or slot_id.split(":", 1)[-1],
            "url": None,
            "last_ts": None,
            "at": now,
            "turns": 0,
        }
        items.append(found)
        bucket["bypass"] = items
    elif label:
        found["label"] = _norm_label(label)
    if ok and url and "/c/" in str(url):
        found["url"] = url
        found["last_ts"] = str(ts)
        found["at"] = now
        found["turns"] = int(found.get("turns") or 0) + 1
    elif ok and not url:
        found["last_ts"] = str(ts)
        found["at"] = now
    return rec


def _conv_id(url: str | None) -> str:
    u = str(url or "").strip().rstrip("/")
    if "/c/" not in u:
        return ""
    return u.rsplit("/c/", 1)[-1].split("?", 1)[0]


def has_duplicate_url(
    threads_dict: dict,
    acct: str,
    url: str | None,
    target_key: str,
    target_slot: str | None = None,
) -> list[str]:
    """Return any OTHER (thread_key, slot) that already owns (acct, /c/id)."""
    cid = _conv_id(url)
    if not cid or not acct:
        return []
    hits = []
    for k, v in (threads_dict or {}).items():
        if not isinstance(v, dict):
            continue
        c_ent = ((v.get("convs") or {}).get(acct))
        c_url = c_ent.get("url") if isinstance(c_ent, dict) else (c_ent if isinstance(c_ent, str) else None)
        if _conv_id(c_url) == cid:
            if not (k == target_key and not target_slot):
                hits.append(f"{k}:main")
        pbucket = ((v.get("projects") or {}).get(acct) or {})
        for bp in (pbucket.get("bypass") or []):
            if not isinstance(bp, dict):
                continue
            if _conv_id(bp.get("url")) == cid:
                sid = str(bp.get("id") or "")
                if not (k == target_key and sid == str(target_slot or "")):
                    hits.append(f"{k}:bypass[{sid}]")
    return hits


def summary(rec: dict | None, acct: str | None = None) -> str:
    if not rec:
        return "无会话"
    parts = [convs.summary(rec)]
    accts = [acct] if acct else list((rec.get("projects") or {}).keys()) or ([rec.get("acct")] if rec.get("acct") else [])
    for a in accts:
        if not a:
            continue
        pu = project_url(rec, a)
        bps = bypass_list(rec, a)
        if pu:
            parts.append(f"{a}:project={(pu.rsplit('/', 1)[-1])[:10]}")
        if bps:
            parts.append(f"{a}:bypass={len(bps)}/{MAX_BYPASS}" if MAX_BYPASS else f"{a}:bypass={len(bps)}")
    return "、".join(p for p in parts if p)

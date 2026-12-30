#!/usr/bin/env python3
"""Check whether a team/debate report may claim collaboration.

Usage:
  report_honesty_check.py <origin_ts> [--claim-text FILE|-]

Exit 0 + JSON: {ok, phase, substantive_replies, may_claim_collab, reasons[]}
"""
from __future__ import annotations
import argparse, json, os, re, sys
from pathlib import Path

ROOT = Path(os.environ.get("OPENAB_HOME") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(ROOT / "bin"))
import backchannel as bc  # noqa: E402
import captains  # noqa: E402
import acp_common as ac  # noqa: E402
import bc_substantive as bcs  # noqa: E402

# Re-export for callers/tests that still reference these names
NOISE = bcs.NOISE
CAPTAIN_PROCESS = bcs.CAPTAIN_PROCESS
FAKE_CLAIM = re.compile(r"已与|联合了?|一起(?:遍历|讨论|辩论|沟通|走通)|团队一致|达成共识|已辩论|已分工完成|彻底走通")


def _resolve_entry(origin_or_bc: str) -> dict:
    """Resolve field entry by origin_ts OR bc thread_ts (lookup alone is origin-keyed)."""
    key = str(origin_or_bc or "")
    if not key:
        return {}
    data = bc.load()
    entry = bc._find_entry(data, key)
    if entry:
        return entry
    entry = bc.lookup(key)
    if entry:
        return entry
    origin = bc.resolve_human_origin(key)
    if origin and origin != key:
        entry = bc._find_entry(data, origin) or bc.lookup(origin)
        if entry:
            return entry
    # Check directory mapping if key is human origin_ts or directory thread_ts
    dirs = data.get("directories") or {}
    dir_info = dirs.get(key)
    if not dir_info:
        stem = key.split(".", 1)[0]
        dir_info = dirs.get(stem)
    if dir_info and isinstance(dir_info, dict):
        dts = str(dir_info.get("thread_ts") or "")
        if dts:
            entry = bc._find_entry(data, dts) or bc.lookup(dts)
            if entry:
                return entry
            # If directory exists but threads[] entry not yet created, phase is at least awaiting_breakdown
            return {
                "thread_ts": dts,
                "origin_ts": key,
                "phase": bc.PHASE_AWAITING_BREAKDOWN,
                "link": dir_info.get("link") or "",
                "by": "antigravity",
            }
    return {}


def _is_member_substantive(text: str) -> bool:
    # Shared denoise + first-line marker helper (icons / bold / blank lines OK)
    return bcs.is_member_substantive(text)


def substantive_count(origin_or_bc: str) -> tuple[int, list[str], str]:
    data = bc.load()
    entry = _resolve_entry(origin_or_bc)
    bc_ts = str(entry.get("thread_ts") or "")
    phase = str(entry.get("phase") or "unknown")
    if not bc_ts:
        return 0, [], phase
    tok = bc.token_for(entry.get("by") or "antigravity")
    ch = data.get("channel_id") or bc.channel_id()
    try:
        r = ac.slack_api(tok, "conversations.replies", {"channel": ch, "ts": bc_ts, "limit": 50}, get=True)
    except Exception as e:
        r = {"ok": False, "error": f"read_failed:{e!r}"}
    if not r.get("ok"):
        # Fallback to local backchannel.json persisted inclusions and supplements on API failure (e.g. 429)
        local_hits = []
        for inc in entry.get("inclusions") or []:
            prev = inc.get("preview") or ""
            if _is_member_substantive(prev):
                local_hits.append(f"{inc.get('by')}:{prev[:120]}")
        for sup in entry.get("supplements") or []:
            prev = sup.get("preview") or ""
            if _is_member_substantive(prev):
                local_hits.append(f"{sup.get('by')}:{prev[:120]}")
        if local_hits:
            return len(local_hits), local_hits, phase
        return 0, [f"api_error:{r.get('error')}"], phase
    names = {v: k for k, v in captains.bot_ids().items()}
    captain_name = str(entry.get("by") or "")
    hits = []
    for m in r.get("messages") or []:
        if m.get("ts") == bc_ts:
            continue  # opener
        text = (m.get("text") or "").strip()
        if not _is_member_substantive(text):
            continue
        who = names.get(m.get("user", ""), m.get("user") or "?")
        # Extra guard: captain's own催办/process posts never count
        if captain_name and who == captain_name and CAPTAIN_PROCESS.search(text):
            continue
        hits.append(f"{who}:{text[:120]}")
    return len(hits), hits, phase


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("origin_ts")
    ap.add_argument("--claim-text", default="")
    a = ap.parse_args()
    claim = ""
    if a.claim_text == "-":
        claim = sys.stdin.read()
    elif a.claim_text:
        claim = Path(a.claim_text).read_text(encoding="utf-8")
    n, hits, phase = substantive_count(a.origin_ts)
    gate = bc.require_phase(a.origin_ts, bc.PHASE_AWAITING_SUPPLEMENTS)
    may = bool(gate.get("ok") and n > 0)
    reasons = []
    if not gate.get("ok"):
        reasons.append(f"phase={phase} need>={bc.PHASE_AWAITING_SUPPLEMENTS}")
    if n <= 0:
        reasons.append("no_substantive_bc_replies")
    fake = bool(claim and FAKE_CLAIM.search(claim) and not may)
    out = {
        "ok": may and not fake,
        "may_claim_collab": may,
        "phase": phase,
        "substantive_replies": n,
        "samples": hits[:8],
        "fake_claim_without_evidence": fake,
        "reasons": reasons,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    sys.exit(0 if out["ok"] or not claim else (2 if os.environ.get("HONESTY_STRICT") else 0))


if __name__ == "__main__":
    main()

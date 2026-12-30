#!/usr/bin/env python3
"""Monitor LeiShen bots status and recovery in real-time via Slack API."""
import json
import os
import sys
import time
from datetime import datetime, timezone, timedelta

ROOT = "/home/ubuntu/ai-group-chat"
sys.path.insert(0, f"{ROOT}/bin")
import captains

STATUS_FILE = f"{ROOT}/workspace/LEISHEN_MONITOR_STATUS.json"
TZ = timezone(timedelta(hours=8))

BOTS = [
    {"name": "Cursor-leishen", "uid": "U0EXAMPLE003"},
    {"name": "Antigravity-leishen", "uid": "U0EXAMPLE001"},
    {"name": "ChatGPT-leishen", "uid": "U0EXAMPLE002"},
    {"name": "Claude-leishen", "uid": "U0EXAMPLE004"},
    {"name": "GeminiWeb-leishen", "uid": "U0EXAMPLE005"},
]

def check_status():
    tok = captains._token("cursor")
    now_dt = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")
    results = {
        "updated_at": now_dt,
        "bots": {},
        "channel_activity": [],
        "all_online": True,
    }
    
    for b in BOTS:
        uid = b["uid"]
        r = captains.slack(tok, "users.getPresence", {"user": uid})
        presence = r.get("presence", "unknown")
        is_active = (presence == "active")
        results["bots"][b["name"]] = {
            "uid": uid,
            "presence": presence,
            "active": is_active,
            "ok": r.get("ok", False),
        }
        if not is_active:
            results["all_online"] = False

    # Check latest replies in LeiShen channel C0EXAMPLE006
    h = captains.slack(tok, "conversations.history", {"channel": "C0EXAMPLE006", "limit": 5})
    if h.get("ok"):
        for m in h.get("messages", []):
            results["channel_activity"].append({
                "ts": m.get("ts"),
                "user": m.get("user"),
                "text": (m.get("text") or "")[:80],
            })

    with open(STATUS_FILE, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)

    return results

if __name__ == "__main__":
    st = check_status()
    print(json.dumps(st, ensure_ascii=False, indent=2))

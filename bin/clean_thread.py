#!/usr/bin/env python3
"""Clean noisy/intermediate bot messages in a Slack thread.

Usage:
    python3 bin/clean_thread.py <thread_ts> [--channel <channel_id>] [--dry-run] [--all-bots]
"""

import argparse
import sys
from pathlib import Path

# Add bin to path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bin"))

import acp_common as ac
import captains

NOISE_PATTERNS = [
    "收到，正在处理",
    "还在处理…",
    "进度条检测到本线程队长已停",
    "这一轮已停止",
    "线路抖动",
    "本条回复失败",
    "网页服务异常",
]


def clean_thread(thread_ts: str, channel: str = "", dry_run: bool = True, delete_all_bot_msgs: bool = False):
    bots = captains.bots()
    bot_by_id = {b.get("bot_id"): b for b in bots if b.get("bot_id")}
    bot_tokens = {b.get("name"): captains._token(b.get("token")) for b in bots if b.get("token")}
    
    # Try to find channel if not provided
    if not channel:
        for p in [ROOT / "state" / "progress" / f"{thread_ts}.json", ROOT / "workspace" / f"PROGRESS_{thread_ts}.json"]:
            if p.is_file():
                try:
                    import json
                    data = json.loads(p.read_text())
                    ch = data.get("channel", "")
                    if ch and ch != "unknown":
                        channel = ch
                        break
                except Exception:
                    pass
    if not channel:
        channel = "C0EXAMPLE003"  # Default main channel if not found

    # Read thread messages using any available bot token
    reader_token = ""
    for b in bots:
        tok = captains._token(b.get("token"))
        if tok:
            reader_token = tok
            break

    if not reader_token:
        print("❌ Error: No valid bot token found to read thread.")
        return

    r = ac.slack_api(reader_token, "conversations.replies", {"channel": channel, "ts": thread_ts, "limit": 200}, get=True)
    if not r.get("ok"):
        print(f"❌ Failed to fetch messages: {r.get('error')}")
        return

    messages = r.get("messages", [])
    print(f"📌 Found {len(messages)} messages in thread {thread_ts} (Channel: {channel})")
    
    deleted_count = 0
    for m in messages:
        msg_ts = m.get("ts")
        if msg_ts == thread_ts:
            # Skip thread parent/root message
            continue
            
        user_id = m.get("user")
        bot_info = bot_by_id.get(user_id)
        if not bot_info:
            # Human message or unknown bot
            continue
            
        text = m.get("text", "")
        bot_name = bot_info.get("name")
        tok = bot_tokens.get(bot_name)
        if not tok:
            continue
            
        is_noise = any(p in text for p in NOISE_PATTERNS)
        should_delete = delete_all_bot_msgs or is_noise
        
        if should_delete:
            preview = text.replace("\n", " ")[:60]
            if dry_run:
                print(f"[DRY-RUN] Would delete {bot_name} ({user_id}) msg at {msg_ts}: {preview}...")
                deleted_count += 1
            else:
                del_res = ac.slack_api(tok, "chat.delete", {"channel": channel, "ts": msg_ts})
                if del_res.get("ok"):
                    print(f"✅ Deleted {bot_name} msg at {msg_ts}: {preview}...")
                    deleted_count += 1
                else:
                    print(f"⚠️ Failed to delete {bot_name} msg at {msg_ts}: {del_res.get('error')}")

    action = "Would delete" if dry_run else "Successfully deleted"
    print(f"\n📊 Summary: {action} {deleted_count} messages.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Clean noisy bot messages in a Slack thread.")
    parser.add_argument("thread_ts", help="Thread timestamp")
    parser.add_argument("--channel", default="", help="Slack Channel ID")
    parser.add_argument("--dry-run", action="store_true", default=False, help="Dry run mode")
    parser.add_argument("--all-bots", action="store_true", default=False, help="Delete all bot replies except root")
    args = parser.parse_args()

    clean_thread(args.thread_ts, channel=args.channel, dry_run=args.dry_run, delete_all_bot_msgs=args.all_bots)

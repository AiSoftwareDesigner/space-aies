#!/usr/bin/env python3
"""Retired 2026-10-15: Canvas output removed entirely (rendered poorly: lost line breaks,
giant H1, literal mrkdwn markers). Replies now render in-thread via OpenAB's Markdown
block, with adapters normalizing text through bin/slack_format.py. Old code is in
/home/ubuntu/openab-backups/20261015-1506-format/canvas_bridge.py. This stub makes no
Slack calls."""
import sys
print("canvas bridge retired; nothing to do", flush=True)
sys.exit(0)

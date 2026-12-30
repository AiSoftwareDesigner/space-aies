#!/usr/bin/env python3
"""Refresh every Antigravity project's GEMINI.md with the latest team rules and thread memory."""
import json
import os
import sys
from pathlib import Path

A = Path(__file__).resolve().parents[2]
os.environ.setdefault("OPENAB_HOME", str(A))
os.environ.setdefault("OPENAB_BOT", "antigravity")
sys.path.insert(0, str(A / "bin"))
sys.path.insert(0, str(A / "agy"))

import debate_mode  # noqa: E402

debate_mode.note_gate = lambda ts, text: None  # a background refresh must not overwrite a human's debate gate

import acp_common as ac  # noqa: E402
import app_runtime as AR  # noqa: E402

try:
    projects = json.load(open(AR.SLOTS_PATH, encoding="utf-8")).get("projects", {})
except FileNotFoundError:
    projects = {}
changed = []
for name, rec in projects.items():
    ts = rec.get("thread_ts") or name
    try:
        if AR.sync_project_rules(ts, ac.rules_block(ts, A / "workspace", None)):
            changed.append(name)
    except Exception as exc:  # one bad thread must not stop the others
        print(f"sync {name} failed: {exc!r}", file=sys.stderr)
print(f"projects={len(projects)} changed={len(changed)} {' '.join(changed)}")

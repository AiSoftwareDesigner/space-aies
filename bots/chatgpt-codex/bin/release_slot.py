#!/usr/bin/env python3
"""Ops: manually free a sticky session slot. Usage: release_slot.py <thread_ts> <session_key>"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app_runtime as AR
if len(sys.argv) != 3:
    raise SystemExit("usage: release_slot.py <thread_ts> <session_key>")
ok = AR.release_slot(sys.argv[1], sys.argv[2])
print("released" if ok else "not_found")

#!/usr/bin/env python3
"""Sync session stores between Donut Gmail profile and CDP-friendly chrome_profiles."""
from __future__ import annotations
import argparse, shutil
from pathlib import Path

FILES = [
  "Cookies", "Cookies-journal", "Login Data", "Login Data-journal",
  "Web Data", "Web Data-journal", "Preferences", "Secure Preferences",
  "Network Persistent State", "History",
]
DIRS = ["Local Storage", "Session Storage", "IndexedDB", "Service Worker", "Network"]

def sync(src: Path, dst: Path):
  dst.mkdir(parents=True, exist_ok=True)
  (dst / "Default").mkdir(parents=True, exist_ok=True)
  src_def = src / "Default" if (src / "Default").exists() else src
  dst_def = dst / "Default"
  for name in FILES:
    s = src_def / name
    if s.exists():
      shutil.copy2(s, dst_def / name)
  for name in DIRS:
    s = src_def / name
    if s.is_dir():
      d = dst_def / name
      if d.exists():
        shutil.rmtree(d)
      shutil.copytree(s, d)
  for name in ("Local State",):
    s = src / name
    if s.exists():
      shutil.copy2(s, dst / name)

def main():
  ap = argparse.ArgumentParser()
  ap.add_argument("direction", choices=["donut-to-chrome", "chrome-to-donut"])
  ap.add_argument("--gmail-id", required=True)
  ap.add_argument("--acct", required=True)
  x = ap.parse_args()
  root = Path("/home/ubuntu/ai-group-chat")
  donut = root / "gmail/gmail_donut_profiles" / x.gmail_id / "profile"
  chrome = root / "bots/workbuddy/chrome_profiles" / x.acct
  if x.direction == "donut-to-chrome":
    if donut.exists():
      sync(donut, chrome)
      print(f"synced donut->chrome {chrome}")
    else:
      chrome.mkdir(parents=True, exist_ok=True)
      print(f"no donut; ensured {chrome}")
  else:
    if chrome.exists() and donut.exists():
      sync(chrome, donut)
      print(f"synced chrome->donut {donut}")
    else:
      print("skip reverse; missing path")

if __name__ == "__main__":
  main()

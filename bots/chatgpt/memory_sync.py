#!/usr/bin/env python3
from pathlib import Path
from datetime import datetime

ROOT = Path(__file__).resolve().parents[2]  # bots/<name>/file.py -> project root
MEM = ROOT / "chatgpt" / "CHATGPT_MEMORY.md"
THREADS = ROOT / "workspace"

def main():
    rows = []
    for p in sorted(THREADS.glob("THREAD_*_MEMORY.md")):
        text = p.read_text(encoding="utf-8", errors="replace")
        if "ChatGPT" in text or "chatgpt" in text.lower():
            rows.append(f"- `{p.name}`（{p.stat().st_size} bytes，{datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec='seconds')}）")
    base = MEM.read_text(encoding="utf-8") if MEM.exists() else "# ChatGPT-leishen 总记忆（可热插拔）\n"
    marker = "\n## 线程记忆索引（自动提炼）\n"
    base = base.split(marker, 1)[0].rstrip() + marker + ("\n".join(rows) if rows else "- 暂无 ChatGPT 参与记录") + "\n"
    MEM.write_text(base, encoding="utf-8")

if __name__ == "__main__":
    main()

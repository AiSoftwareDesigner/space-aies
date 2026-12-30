"""Per-thread local transcript for grokbot, independent of the Grok Bot account that answers.

state/memory/<app>/<thread_ts>.jsonl, one JSON object per line: {ts, role: human|bot, user, text}.
relay.py appends human messages (deduped by ts) and puts compact() into each webhook payload;
send_reply.py appends the posted reply.
"""
import json, os, re, time

DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(DIR, "state", "memory")
CAP = int(os.environ.get("GROKBOT_MEMORY_CAP", "8000"))
TURNS = int(os.environ.get("GROKBOT_MEMORY_TURNS", "8"))


def path(app, thread_ts):
    safe = re.sub(r"[^0-9A-Za-z._-]", "_", str(thread_ts))
    return os.path.join(ROOT, re.sub(r"[^0-9A-Za-z_-]", "_", app or "main"), safe + ".jsonl")


def load(app, thread_ts):
    out = []
    try:
        with open(path(app, thread_ts), encoding="utf-8") as fh:
            for line in fh:
                try: out.append(json.loads(line))
                except ValueError: pass
    except OSError:
        pass
    return out


def append(app, thread_ts, role, text, ts=None, user=None):
    """Append one entry unless an entry with the same ts already exists. Returns True if written."""
    ts = str(ts or "%.6f" % time.time())
    if any(str(e.get("ts")) == ts for e in load(app, thread_ts)):
        return False
    p = path(app, thread_ts)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": ts, "role": role, "user": user, "text": text or ""}, ensure_ascii=False) + "\n")
    return True


def _line(e, n=None):
    t = " ".join(str(e.get("text") or "").split())
    if n and len(t) > n: t = t[:n] + "…"
    who = "bot" if e.get("role") == "bot" else "human" + (f"({e['user']})" if e.get("user") else "")
    return f"[{who}] {t}"


def compact(entries, cap=CAP, turns=TURNS):
    """Last `turns` entries verbatim; earlier ones as truncated one-liners; total <= cap chars."""
    entries = sorted(entries, key=lambda e: float(e.get("ts") or 0))
    recent, early = entries[-turns:], entries[:-turns] if len(entries) > turns else []
    tail = [_line(e) for e in recent]
    while tail and len("\n".join(tail)) > cap * 3 // 4:          # very long recent turns: trim the oldest first
        i = max(range(len(tail)), key=lambda k: len(tail[k]))
        if len(tail) > 1 and len(tail[i]) <= 800: tail.pop(0); continue
        tail[i] = tail[i][: len(tail[i]) // 2] + "…"
    budget = cap - len("\n".join(tail)) - 80
    head = []
    for e in reversed(early):
        l = _line(e, 160)
        if budget - len(l) - 1 < 0: break
        head.insert(0, l); budget -= len(l) + 1
    parts = []
    if early:
        skipped = len(early) - len(head)
        parts.append(f"## earlier ({len(early)} msgs, truncated" + (f", {skipped} oldest omitted" if skipped else "") + ")")
        parts += head
    if tail:
        parts.append(f"## recent ({len(tail)} msgs, verbatim)")
        parts += tail
    return "\n".join(parts)[:cap]

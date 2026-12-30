# Bot/bin path existence audit 2026-11-15
Sources scanned: 928
Unique missing: 17; high-priority groups: 8

## High priority

### `/home/ubuntu/ai-group-chat/bin/mermaid.min.js`
- `bots/gemini-web/slackrich.py:172` [join] `os.path.join(ROOT, "bin", "mermaid.min.js")`
- `bots/deepseek-web/slackrich.py:172` [join] `os.path.join(ROOT, "bin", "mermaid.min.js")`
- `bots/chatgpt-web/slackrich.py:172` [join] `os.path.join(ROOT, "bin", "mermaid.min.js")`

### `/home/ubuntu/ai-group-chat/bots/grok/webhook.json`
- `bots/grok/slackapi.py:59` [join] `os.path.join(DIR, "webhook.json")`
- `bots/grok/pool.py:21` [join] `os.path.join(DIR, "webhook.json")`

### `/home/ubuntu/ai-group-chat/bots/gemini-web/NOTION_ACCOUNTS_MATRIX.json`
- `bots/gemini-web/login_nodriver.py:69` [join] `os.path.join(DIR, "NOTION_ACCOUNTS_MATRIX.json")`

### `/home/ubuntu/ai-group-chat/bots/deepseek-web/apps/gemini-web1`
- `bots/deepseek-web/relay.py:30` [join] `os.path.join(DIR, "apps", APP)`

### `/home/ubuntu/ai-group-chat/bots/deepseek-web/apps/gemini-web1/relay.log`
- `bots/deepseek-web/relay.py:31` [join] `os.path.join(DIR, "apps", APP, "relay.log")`

### `/home/ubuntu/ai-group-chat/bots/deepseek-web/apps/gemini-web1/file-access.log`
- `bots/deepseek-web/relay.py:655` [join] `os.path.join(DIR, "apps", APP, "file-access.log")`

### `/home/ubuntu/ai-group-chat/bots/chatgpt-web/apps/gemini-web1/turns`
- `bots/chatgpt-web/relay.py:962` [join] `os.path.join(DIR, "apps", APP, "turns")`

### `/home/ubuntu/ai-group-chat/bots/chatgpt-web/apps/gemini-web1/file-access.log`
- `bots/chatgpt-web/relay.py:1093` [join] `os.path.join(DIR, "apps", APP, "file-access.log")`

## Other missing
- `/home/ubuntu/ai-group-chat/bots/gemini-web/state/failed-replies` (1 refs) e.g. `bots/gemini-web/relay.py:391`
- `/home/ubuntu/ai-group-chat/runtime/state/peer_identify.json` (1 refs) e.g. `bots/gemini-web/peer_identify.py:101`
- `/home/ubuntu/ai-group-chat/bots/antigravity/state/ecs-status.json` (1 refs) e.g. `bots/antigravity/pool.py:24`
- `/home/ubuntu/ai-group-chat/bots/antigravity/state/keepalive/status_misreport_audit.log` (1 refs) e.g. `bots/antigravity/pool.py:25`
- `/home/ubuntu/ai-group-chat/bots/chatgpt-web/state/failed-replies` (1 refs) e.g. `bots/chatgpt-web/relay.py:380`
- `/home/ubuntu/softwares/antigravity-skills/credentials/capsolver_key.json` (1 refs) e.g. `bots/antigravity/skills/hero-sms-verification/scripts/hero_sms.py:45`


## Round 3 — full bots+bin source re-audit

Scanned ~928 live `.py/.sh` under `bots/` and `bin/` for join/open/ROOT paths.

### Fixed this round
- `dirname(DIR)/workspace` in gemini `files.py` / `login_nodriver.py`
- `bots/chatgpt|claude/memory_sync.py` ROOT `parents[1]`→`parents[2]`
- `state/cursor/MEMORY.md` relative depth (`../../../bots/cursor/MEMORY.md`)
- `bin/memory_sync.py` cursor → `bots/cursor/MEMORY.md`
- `bin/bot_health.py` logs → `*/apps/*-web1/relay.log`

### Final pattern scan
No remaining `dirname(DIR)/{bin,rules,workspace,agy-bot}` single-climb; no stale health log strings.

### Known gaps (pre-existing / optional)
| Path | Notes |
|---|---|
| `bin/mermaid.min.js` | Missing entirely; slackrich diagram asset |
| `bots/grok/webhook.json` | Only in old backups |
| `openab-scheme1/agy/...` hardcodes | ThinkBook-oriented scripts |
| Runtime dirs (`failed-replies`, etc.) | Created on demand |

### Works via root symlinks (intentional)
`agy/`, `chatgptweb/`, `geminiweb/`, `workspace/THREAD_*` → new homes.

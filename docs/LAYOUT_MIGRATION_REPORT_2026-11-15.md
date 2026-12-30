# Layout migration report 2026-11-15

## Done
- `team/constitution/`: RED_LAW.md (ex CORE), BOTS, groups, PROTECTED, DEFAULT_CAPTAIN=`antigravity`
- `team/onboarding/ONBOARDING_MEMORY.md`
- `team/skills/` ← `.agents/skills` (symlink back)
- `team/CAPTAIN_MEMORY.md`, `team/CAPTAIN_BOT_QA_EXPERT.md` (no leader/)
- `TEAM_RULES` + flat `*_SKILL.md` → `backups/archive-rules-20261115/`
- `threads/{memories,ledgers,progress,artifacts,entry}` with workspace compat symlinks
- `bots/*` + root toml/token into config/; old names symlink
- `runtime/{bin,state,logs}`
- Code: `captains.captain()` falls back to DEFAULT; `acp_common` RED_LAW + debate skill path

## Compat symlinks kept
- `rules/CORE.md` → RED_LAW; `rules/CAPTAIN` → DEFAULT_CAPTAIN
- `agy` → `bots/antigravity`; `bin` → `runtime/bin`; etc.
- `workspace/THREAD_*` → `threads/memories/...`

## Not deleted
- CAPTAIN_MEMORY / ONBOARDING / QA full content retained

## Note on `runtime/bin`
Physical `bin/` stays at project root so `Path(__file__).parents[1]` keeps resolving to `OPENAB_HOME`.
`runtime/bin` is a symlink → `../bin`.

## Path audit 2026-11-15 (post-migration)

### Critical bugs found and fixed
1. `workspace/*` compat symlinks used `../../threads/...` (escaped project root) → rewrote to `../threads/...` (301/301 OK).
2. Web bots assumed `dirname(bot_dir) == project root`; after move parent is `bots/` → fixed:
   - gemini/chatgpt/deepseek `relay.py` (`bin`, `agy-bot.token`, `home`, `sys.path`)
   - `files.py`, `slackrich.py` ROOT
   - gemini `memory.py` / chatgpt-web `web.py` ONBOARDING
   - grok `relay.py` / `send_reply.py`
3. Re-audit focused suite: OK=18 WARN=0 FAIL=0

### Intentional legacy (works via symlink, not yet rewritten everywhere)
- `bin/*` still writes `workspace/THREAD_*` / `DEBATE_*` / `PROGRESS_*` names → resolved through symlinks to `threads/`.
- `acp_common.RULES` still points at `rules/TEAM_RULES.md` (archive symlink) for `rules_block` pre-slim; live prompt uses RED_LAW via `slim_rules`.
- Historical text inside MEMORY / debate ledgers / docs still *mentions* old paths; not runtime loaders.
- `.bak-*` copies under bots not patched (inactive).

### Logic verified
- `captains.default()` / unassigned fallback → `antigravity` `U0EXAMPLE001`
- `CORE_FILE` → `team/constitution/RED_LAW.md`
- Debate skill → `team/skills/team-debate-collab/SKILL.md`
- `bin/` physically at project root (`runtime/bin` → `../bin`) so `parents[1]` ROOT stays correct

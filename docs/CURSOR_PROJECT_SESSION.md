# Cursor：一消息串一 Project（2026-11-20 落地）

## 产品模型（与 AGY / Codex 对齐）

| 概念 | 落点 |
|---|---|
| 消息串 `thread_ts` | Slack 线程 |
| Project | `bots/cursor/project-roots/<thread_ts>/` |
| Session / 绘画 | 该 project 下的 Cursor ACP 会话（cwd = project root） |
| 进程 | OpenAB 池里该串对应的一条 ACP 连接；退出时 `killpg` 整棵 Agent+MCP |

**禁止**：所有串共用 `/home/ubuntu/ai-group-chat/workspace` 作为 `--workspace`。

## 代码入口

- `bots/cursor/app_runtime.py` — project root / AGENTS.md / shared-workspace 软链
- `bin/cursor-acp.sh` — 启动前解析 project cwd
- `bin/cursor_acp_retry.py` — `session/new`·`session/load`·`prompt` 绑定 project；`start_new_session` + `killpg`
- `bin/cursor_orphan_reaper.py` + user timer — 清 PPID=1 孤儿树

## 目录内容

每个 project root：

- `AGENTS.md` → `rules/CORE.md`
- `shared-workspace/` → `ai-group-chat/workspace`（THREAD_*/DEBATE_*）
- `THREAD_MEMORY.md` → 本串记忆（若已存在）
- `.cursor-project.json` — 绑定元数据

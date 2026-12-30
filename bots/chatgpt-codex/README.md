# ChatGPT-Codex-New（雷神 ai-group-chat）

由 Antigravity bot 拷贝改造的 ChatGPT Codex bot，执行引擎是 `codex exec`。Slack 应用借用 ChatGPT-leishen（`U0EXAMPLE002`），所以旧的 `openab-chatgpt` 停用。

## 产品模型
- 一条 Slack 消息串 = 一个 Project，Project 名 = `thread_ts`，目录 `project-roots/<thread_ts>`，写入 Codex 的 `projects` / `project_roots` 表和桌面 App 侧栏列表。
- 每个 Project 最多 16 个会话：主路 s0，每个旁路一个会话；第 17 个起复用最久未用的会话，会话 id 不变，提示前加「新任务」一句。
- 同一 Project 的会话通过 Project 目录下的 `AGENTS.md` 共享记忆（上限 24KB）。
- 旧消息串第一次进来时补建 Project；会话不在该 Project 目录下就丢弃重建。

## 多账号
- `app-data/` 是唯一数据根（Project、会话、技能、全局 `AGENTS.md`），所有账号共用。
- `entries/<acct>/` 是每个账号的 `CODEX_HOME`：除 `auth.json`、`ipc`、`.codex-global-state.json` 外全部软链接到 `app-data/`，所以多个账号能同时跑同一批 Project。
- 登录票在 `homes/<acct>/auth.json`（软链接到 `chatgpt/homes`），由 ECS 唯一刷新；跑完把 Codex 刷新过的票写回。
- 同时运行上限 `CODEX_NEW_MAX_RUNNING`（默认 8），可用内存低于 3GB 时排队。
- `workspace routing discovery` 报错立刻换号并冷却该号 15 分钟；401 的号进本地跳过名单 30 分钟；上下文超限在同一 Project 开新会话。

## 规则
- `sync_codex_rules()` 每轮把 `rules-next/CORE.md` 生成为 `app-data/AGENTS.md`，并把 `rules-next/skills/*` 软链接进 `app-data/skills/`；Codex 每次运行自己加载。
- 适配器只发每轮会变的几行（`slim_rules()`）：线程 ID、本线程队长、点名对象、进度条；新会话额外带 bot 名册和本线程记忆末尾。

## 文件
- `bin/chatgpt_codex_new_acp.py`：主路。
- `side_lane.py`：旁路（`bin/acp_common.py` 的 `run_side_model` 一行转交）。
- `app_runtime.py`：Project / 会话 / 账号入口 / 并发槽 / 规则。
- `pool.py`、`accounts.py`、`config.json`：账号池（模型梯子 `model_ladder`）。
- `chatgpt-codex-new.toml`：`max_sessions` = 最大消息数 1024。
- `systemd/openab-chatgpt-codex-new.service`：用户级服务，`BOTS_SIDE_SLOTS=16`。

---
name: codebuddy-account-pool
description: 仅在「添加 CodeBuddy 账号池 / 给 CodeBuddy（WorkBuddy）加号入库」时使用。用 Donut 已保存的 Gmail 登录态，在 CodeBuddy APP 内完成登录与切号（网页跳转也走对应 Donut profile），把登录态按 web-Donut 架构落盘进账号池；切号时共享本地工作区与会话，不因换号清空当前工作环境。触发词：添加 CodeBuddy 账号池、给 CodeBuddy 加号、CodeBuddy 加账号、CodeBuddy 账号入库、WorkBuddy 加号入库、往 CodeBuddy 池加账号。不是泛化的「对账 / 换号 / 保活」入口——那些仍走 account-pools。
---

# CodeBuddy 账号池（加号专用）

路径相对 `~/ai-group-chat/`。凭据不写进技能、不贴进 Slack。

## 何时加载（硬门闩）

**只**在人类或 bot 明确要「往 CodeBuddy 账号池添加账号 / 加号入库」时加载本技能。

不加载本技能的情况：

- 普通查池、对账、保活、换号调度 → 用 `account-pools`
- 只谈 Donut / 浏览器登录、与 CodeBuddy 加号无关 → 用 `browser-automation`

## 现状与目录

| 项 | 路径 |
|---|---|
| 池根（WorkBuddy bot） | `bots/workbuddy/`（别名 `codebuddy/` → 同目录） |
| 配置 | `bots/workbuddy/config.json` |
| CLI | `python3 bots/workbuddy/accounts.py …` |
| Donut Gmail 源 | `gmail/donut_gmail_profile_map.json` + `gmail/gmail_donut_profiles/` |
| CodeBuddy 侧 Donut 映射 | `bots/workbuddy/donut_app_profile_map.json` |
| CodeBuddy Donut profiles | `bots/workbuddy/codebuddy_donut_profiles/<acct>/` |
| 共享工作区约定 | `bots/workbuddy/shared_workspace.json`（指向本机 `~/.codebuddy/projects` 与 sessions） |
| 运行时鉴权文件（单活） | `~/.local/share/CodeBuddyExtension/Data/Public/auth/`（切号只轮换这里的凭证，不搬工作区） |

当前若 `config.json` 里 `accounts` 为空，表示池尚未播种。

## 加号流程（必须按序）

1. **选 Gmail**：从 `gmail/donut_gmail_profile_map.json` 取尚未入库的 id（如 `demo_trial03`）。禁止把密码写进池配置或 Slack。
2. **登记**：`python3 bots/workbuddy/accounts.py add <acct> --gmail <gmail_id> [--note …]`  
   - 写入 `config.json`  
   - 绑定 Donut profile id 到 `donut_app_profile_map.json`  
   - **不**复制整棵 Gmail profile 当 CodeBuddy profile（先复用 Gmail Donut 登录态完成 OAuth，再按需导出 CodeBuddy 会话 cookie/token 到池）
3. **APP 登录**：在 CodeBuddy / WorkBuddy APP 内触发登录或切号；若跳到网页，必须用该 Gmail 对应的 Donut profile 打开回调页（`browser-automation` 铁律：持久化 Profile、Agent 自己点完）。
4. **落盘**：登录成功后，把 CodeBuddy 鉴权产物写入池（`homes/<acct>/auth` 或池约定路径），更新 `state/accounts-status.json` 为可用。
5. **切号不丢会话**：切换当前活跃账号时：
   - 只替换鉴权文件 / 当前账号指针  
   - **禁止**删除或重置 `~/.codebuddy/projects`、`~/.codebuddy/sessions`、共享工作区  
   - 以 `shared_workspace.json` 为准：工作环境跨账号延续

## CLI 速查

```bash
python3 bots/workbuddy/accounts.py status
python3 bots/workbuddy/accounts.py list-gmail          # 列出 Donut Gmail 源与是否已入库
python3 bots/workbuddy/accounts.py add <acct> --gmail <gmail_id>
python3 bots/workbuddy/accounts.py enable|disable|remove <acct>
python3 bots/workbuddy/accounts.py use <acct>           # 切当前活跃号（保留共享工作区）
```

`add` / 入库类子命令 = 本技能触发点。其它子命令可在已加载本技能后顺带用，但不单独作为触发理由。

## 与 account-pools 的关系

- `account-pools` 表里有 CodeBuddy 一行，只作索引；**加号剧本以本技能为准**。
- 本池初期可不走 ECS；若日后播种到 ECS，闸门名预留 `CODEBUDDY_ALLOW_PUSH=1`，未设闸门禁止 push。

## 验收（加号闭环）

对每一个新加的账号，至少证实：

1. `accounts.py status` 能看到该账号，状态非空壳  
2. Donut 侧对应 Gmail profile 仍可打开且保持 Google 登录  
3. CodeBuddy APP 在该账号下已登录（或鉴权文件非空）  
4. `use` 切到另一账号后再切回，共享工作区会话目录仍在、未被清空  

未完成 1–4，不得宣称「CodeBuddy 账号已入库」。

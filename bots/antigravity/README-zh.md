# Antigravity (agy) 账号池

agy 机器人（openab-agy）每条消息都调用本机 `agy` CLI。账号额度用尽时自动切换到下一个账号，并**重试同一条消息**。

## Skill（账号池登录 / 同步）
- 权威 skill（与 `chatgpt-account-pool` 同级）：`/home/ubuntu/softwares/antigravity-skills/slack-bot/antigravity-account-pool/SKILL.md`
- 要点：**ThinkBook 本机登录**；**票只存 ECS**；雷神及其它机 **只 pull**；**禁止 ECS 装浏览器登录**；粘性住宅 + 每账号 Chrome；TOTP 优先；恢复挑战用 **sms991**（禁止 Hero）；队长「同步账号」= pull；队长种子 `AGY_ALLOW_SEED_PUSH=1`。

## agy 怎么登录
- `agy` 把 OAuth 令牌存在系统 keyring（Secret Service：service=gemini, username=antigravity）。这个槽位全局只有一个。
- 没有 D-Bus 会话总线时，agy 改用文件存储，放在 `$HOME/.gemini/` 下（对话记录也在 `$HOME/.gemini/antigravity-cli/`）。
- 所以：`acct1`（mode=system）= 原来的 keyring 登录、真实 HOME，不变；其它账号用 `HOME=agy/homes/<acct>` 且去掉 `DBUS_SESSION_BUS_ADDRESS`，各自独立。
  homes/<acct> 里除 `.gemini`、`.config/antigravity` 外都软链到真实 HOME（git/ssh/gh 等照常可用）。

## 额度用尽怎么识别
agy 的 JSON 输出 `status=ERROR`，`error` 如 `Individual quota reached. ... Resets in 10m26s.`。
`pool.verdict()`：quota/RESOURCE_EXHAUSTED/exhausted… → quota（冷却到 Resets in 给的时间 +1 分钟，没有就 `cooldown_min`/`quota_cooldown_min`=300 分钟）；
未登录/authentication failed → invalid（冷却 360 分钟）；连续 429 → 当 quota。切换时线程里发一条 ♻️ 提示。

## 线程上下文
agy 会话（conversation）属于账号的 HOME，所以 `agy-sessions.json` 里非 acct1 的键是 `<sessionId>@<acct>`。
每轮成功后把用户消息和回复记进 `state/memory/agy_<频道>_<线程>.jsonl`；换到一个在本线程还没有会话的账号时，用本地记忆（没有则用 Slack 线程最近消息）作为开头注入新会话。

## 添加账号（HARD：ThinkBook 登录 · ECS 票仓）
**登录在 ThinkBook 本机**（`AGY_ALLOW_LOCAL_LOGIN=1` + 加固 SOP）；**雷神禁止**本机加号/登录。
成功后把 oauth token **种子写入** `root@203.0.113.20:/opt/agy-pool`（`AGY_ALLOW_SEED_PUSH=1 bin/push_auth_to_server.sh <acct>` 或 `thinkbook_login_seed_ecs.sh`），各机再 `pull_auth_from_server.sh`。
**禁止在 ECS 装浏览器登录。** 未设 `AGY_ALLOW_LOCAL_LOGIN=1` 时本机 `add-account.sh` / `login_pty` / `relogin-safe` 硬拒绝（防误触）。

## 命令
```
cd ~/openab-scheme1/agy
./accounts.py status                           # 当前/账号/谷歌邮箱/状态/额度恢复时间
./accounts.py check acctN | reset acctN | use acctN | disable acctN | enable acctN | remove acctN
```
状态表同时写到群聊目录 canvas 的「Antigravity (agy) 账号」一节。改账号不需要重启服务。

## 负载均衡（默认 balance）
- 新线程分给「负载分」最低的健康账号：最近 5 小时轮次 + 24 小时内每次额度用尽 ×6 + 6 小时内每次卡死/超时 ×3。
- 同一线程只要原账号健康就一直用它（agy 会话能续上）；额度用尽/需登录时切到下一个并用本地记忆开头；冷却中的账号不参与，到点恢复。
- `./accounts.py strategy sticky` 改回「用当前账号直到用尽」；`./accounts.py strategy balance` 改回均衡。
- `status` 和 canvas 显示每个账号今日轮次。

## 不用重新登录 & 健康检查
- 每个独立账号的令牌在 `homes/acctN/.gemini/antigravity-cli/antigravity-oauth-token`（权限 600，含 refresh_token），agy 用它自动续期；acct1 在系统 keyring。
- `openab-agy-health.timer` 每 4 小时跑 `accounts.py health`：给每个健康账号发一次极小请求（顺便续期令牌），丢失登录会显示 🔴 需登录（status + canvas），记录在 `state/health.log`。
- 无终端加号：`./add-account-bg.sh` 在后台打开谷歌选号页，授权码从浏览器回调页自动取得，日志 `state/add-account.log`。


## 令牌随模板同步（敏感，Mia 已批准）
`sync_scheme1_templates.py` 会把每个 `homes/acctN/.gemini/antigravity-cli/antigravity-oauth-token`（含 refresh_token，权限 600）打进 skill 模板。
- **acct2 / acct3**：本来就是文件令牌，原样同步。
- **acct1**：源机仍用 keyring（`mode=system`）。同步前会从 keyring 导出一份同格式的文件令牌到 `homes/acct1/...`；模板里的 `config.json` 把 acct1 改成 `mode=home`，新机器部署后无需登录、也不依赖 keyring。源机行为不变。
- 新机器 deploy 后若只拿到了令牌文件、还没有 symlink 农场，第一次用该账号时 `pool.env_for` 会自动 `prepare_home`。

## 多机共享令牌（ThinkBook 登录 · ECS 票仓 · HARD）
- 票仓：`root@203.0.113.20:/opt/agy-pool`（详见 `SERVER-SYNC.md`）
- **ThinkBook** 登录 / 加号；成功后种子写 `antigravity-oauth-token` 到 ECS；**禁止 ECS 装浏览器登录**
- **雷神及其它 PC** 只 `agy/bin/pull_auth_from_server.sh`；禁止本机登录；禁止日常 push
- `push_auth_to_server.sh` / `pool.push_auth_to_server`：未设 `AGY_ALLOW_SEED_PUSH=1` 硬拒绝；队长种子需指定账号

> **2026-10-27 Amanda**：登录在 **Grok Bot box**；ECS `/opt/agy-pool` **只存票**；ThinkBook **禁止** Chrome 做 agy Google 登录（只凭据/SSH/pull）。

# Antigravity (agy) 账号池：ECS 云主机登录 · 票仓同机 · ThinkBook 不开浏览器 · 其它机只 pull（HARD）

## ECS keepalive + PC pull-only + 444（phase-1+2 · 2026-10-28 Amanda）
- **唯一刷票写者**：ECS `/opt/agy-pool/bin/refresh_pool_tokens.py`（Google OAuth `refresh_token`→`access_token`）。
- **Cron**：`*/50 * * * * AGY_POOL_PROXY=direct ... >> state/keepalive/cron.out`（AT≈1h；勿改成 6h）。**勿停用**。
- **日志**：`state/keepalive/refresh.log` + `cron.out`（只记 AT/RT sha8 与 expiry，不打全量 token）。
- **PC 永不 refresh**：ThinkBook / 雷神 / 其它机 **只** `pull_auth_from_server.sh`；禁止本地 oauth cron；`openab-agy-health.timer` **保持 masked**。
- **检测**：只用 `accounts.py status` / 文件 stat；`health`/`check` 在非 ECS **硬拒绝**（除非显式 `AGY_ALLOW_HEALTH=1` / `AGY_ALLOW_LOCAL_CHECK=1`，不推荐）。
- **登录政策不变**：Google 登录仍在 **Grok Bot box**；ECS **不装 Chrome**；push 仍需 `AGY_ALLOW_SEED_PUSH=1`。
- **Phase-2 已完成（2026-10-28）**：`bin/pull_auth_from_server.sh` 成功 pull 后对 `homes/<acct>/.gemini/antigravity-cli/antigravity-oauth-token` **`chmod 444`**（目录仍可 rsync；对齐 ChatGPT `auth.json` 防本地误写）。ThinkBook + 雷神脚本均已同步。

## 唯一票仓（权威源）
- 服务器：`root@203.0.113.20:/opt/agy-pool`
- 令牌路径：`homes/<acct>/.gemini/antigravity-cli/antigravity-oauth-token`
- 账号列表：`config.json`
- **ECS = 唯一票仓 + keepalive 刷票**（Amanda 2026-10-28）：**禁止**在 ECS 装 Chrome/浏览器登录；登录在 **Grok Bot box**；ThinkBook **禁止** Chrome 做 agy 登录。

## 铁律（2026-10-27 Amanda 修订）
1. **登录在 Grok Bot box**（Chrome + 住宅代理 + CapSolver）；成功后 `AGY_ALLOW_SEED_PUSH=1` 种子 ECS。**禁止 ECS 装浏览器登录**。
2. **票只存 ECS**：登录成功后 token **直接写** `/opt/agy-pool/homes/<acct>/...`；ThinkBook 只 pull。
3. **雷神 / 任何其它 PC**：**只 pull**；**禁止**本机登录；**禁止**日常 push（会用本地旧票盖掉服务器好票）。
4. 日常「故意重登成功后随便 push」仍 **禁止**；仅允许 **受控种子**：`AGY_ALLOW_SEED_PUSH=1` 或单文件 `scp/rsync`。
5. 禁止把空/损坏的 NEED_RELOGIN home 覆盖服务器好票。
6. **同步账号权限**：只有**队长（Captain）**可下令「同步账号」；各 bot 分别同步自己的池；agy = 对本机 local pool **pull**，必须成功。

## 任意机器：本机 local pool 路径（同步目标）
每台电脑有**自己的** agy 根目录（含 `homes/`）。同步 = 从**同一** ECS `/opt/agy-pool` pull 进**本机**该目录。

| 机器 | 本机 agy 根（local pool / homes） | 角色 |
|------|-----------------------------------|------|
| ThinkBook | `/home/ubuntu/ai-group-chat/agy` | **只 pull** + SSH/凭据跳板（**不开** agy Chrome） |
| 雷神（ControlNode） | **`/data/home/ubuntu/openab-bots/agy`** | **只 pull**（SSH 从 ThinkBook：`/home/ubuntu/.local/bin/tailscale --socket=/home/ubuntu/.local/share/tailscale/tailscaled.sock ssh ubuntu@control-node-01`；LAN 备用 `192.168.1.10`） |
| 其它 PC | 本机 openab 仓库下的 `agy/` | **只 pull** |
| ECS | `/opt/agy-pool` | **登录执行机 + 唯一票仓** |

也可显式指定：`export AGY_HOME=/本机/agy根`（同义 `AGY_POOL_DIR`）。未设时脚本默认用自身所在 `agy` 根（`bin/..`）。

## 环境变量（任意 PC 无需猜测）
```bash
export AGY_POOL_HOST=203.0.113.20
export AGY_POOL_REMOTE=/opt/agy-pool
export AGY_POOL_USER=root
# 可选：本机目标根（默认=脚本所在 agy 根）
export AGY_HOME=/path/to/this/machine/agy    # 或 AGY_POOL_DIR
```

## ThinkBook：只 pull（登录改走 ECS）
```bash
export AGY_HOME=/home/ubuntu/ai-group-chat/agy

# 一键加固登录并种子单 token 到 ECS
"$AGY_HOME/thinkbook_login_seed_ecs.sh" acctN

# 或：本机登录成功后受控种子（推荐闸门）
AGY_ALLOW_SEED_PUSH=1 "$AGY_HOME/bin/push_auth_to_server.sh" acctN

# 或：单文件 scp/rsync（与一键脚本相同）
TOKEN="$AGY_HOME/homes/acctN/.gemini/antigravity-cli/antigravity-oauth-token"
RDIR="/opt/agy-pool/homes/acctN/.gemini/antigravity-cli"
ssh root@203.0.113.20 "mkdir -p -m 700 '$RDIR'"
rsync -a "$TOKEN" "root@203.0.113.20:$RDIR/antigravity-oauth-token"

# 全量 / 单账号拉（允许）
"$AGY_HOME/bin/pull_auth_from_server.sh"
"$AGY_HOME/bin/pull_auth_from_server.sh" acct3

# 未设 AGY_ALLOW_SEED_PUSH=1 时 push 硬拒绝（exit 1）
"$AGY_HOME/bin/push_auth_to_server.sh"   # FORBIDDEN (casual)
```

crontab：hourly pull（无本地 oauth refresh cron；无 push cron）。ECS 侧 `*/50` keepalive 刷 AT；PC 只 pull。

Python：`agy/pool.py` → `pull_auth_from_server`（可用）；`push_auth_to_server` 仅当环境已设 `AGY_ALLOW_SEED_PUSH=1` 时调用脚本，否则 **raise RuntimeError**。

本机登录入口：未设 `AGY_ALLOW_LOCAL_LOGIN=1` 时硬拒绝。该 env **仅**用于 ThinkBook 队长登录（及历史 ECS 应急）；**雷神不得设**。

## 雷神（pull-only）
```bash
export AGY_HOME=/data/home/ubuntu/openab-bots/agy
export AGY_POOL_HOST=203.0.113.20
export AGY_POOL_REMOTE=/opt/agy-pool
export AGY_POOL_USER=root
"$AGY_HOME/bin/pull_auth_from_server.sh"
```
- crontab：`10 * * * *` hourly pull（与 ThinkBook 同刻）；**禁止** `openab-agy-health.timer` / `accounts.py health` 本地 oauth 刷票；**禁止** push / 本机 login / `AGY_ALLOW_SEED_PUSH` / `AGY_ALLOW_LOCAL_LOGIN`。
- 免密 SSH 雷神→ECS `root@203.0.113.20` 须可用（与 ThinkBook 同）。
- 加号与重登在 **ThinkBook** 完成并种子 ECS，再让各机 pull。

## 成功标准
- 进程 exit code **0**
- `homes/<acct>/.gemini/antigravity-cli/antigravity-oauth-token` 对已播种账号存在且字节数 > 0
- 失败必须重试并如实报告，**不得假装成功**

## 与 ChatGPT 池对照
- ChatGPT：客户端日常只 pull；队长 OAuth 播种 `CHATGPT_ALLOW_PUSH=1`；详见 `chatgpt/SERVER-SYNC.md`。
- Antigravity：客户端日常只 pull；队长 ThinkBook 登录后播种 `AGY_ALLOW_SEED_PUSH=1`（或 scp 单 token）；**禁止 ECS 装浏览器登录**；雷神永远 pull-only。

## 残留说明（未迁 bot）
- `openab-agy.service` 仍在 ThinkBook：CLI 用号时可能旁路改写本地 access 文件；靠 hourly pull 覆盖。权威源仍以 ECS 为准。
- `openab-agy-health.timer` **必须保持 masked**；`accounts.py health`/`check` 已硬拒绝（检测=status only）。
- Phase-2 **已落地**：pull 后 oauth token `chmod 444`（ThinkBook + 雷神）；ECS keepalive cron 仍运行；PC 只 pull。

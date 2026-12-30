# ChatGPT 账号池：ECS 单写点同步（HARD 2026-10-27）

## 唯一权威源
- 服务器：`root@203.0.113.20:/opt/chatgpt-pool`
- 令牌路径：`homes/<acct>/auth.json`（含 `refresh_token`）
- 账号列表：`config.json`
- **只有 ECS** 跑 `bin/refresh_pool_tokens.py`（cron 保活）

## 铁律（与 agy 同级：PC 日常只 pull）
1. **仅 ECS** 可：refresh / 保活写入 `auth.json` 权威源。
2. **ThinkBook / 雷神 / box / 任何其它 PC**：**禁止**跑 `refresh_pool_tokens.py`；**禁止日常 push**。
3. 各机日常 **只 pull**，用已拉取的 `auth.json` 做 Codex（pull 后 `chmod 444`，尽量阻止本机 Codex 改写 RT）。
4. 旧「临时双路径」`pull→Codex→push` **已废除**。ACP / cli_acp **不再** `push_auth_to_server`。
5. `push_auth_to_server` 仅队长 **OAuth 播种** 一次：`CHATGPT_ALLOW_PUSH=1 bash bin/push_auth_to_server.sh <name>`；未设 env 时脚本与 `pool.push_auth_to_server` 均硬拒绝。
6. **同步账号权限**：只有**队长（Captain）**可下令「同步账号」；ChatGPT 侧 = 对本机 local pool 执行 pull，且必须成功。

## 任意机器：本机 local pool 路径
| 机器 | 本机 chatgpt 根 |
|------|-----------------|
| ThinkBook | `/home/ubuntu/ai-group-chat/chatgpt` |
| 雷神 | 部署根下的 `chatgpt/`（含 `homes/` + `bin/pull_auth_from_server.sh`） |
| 其它 PC | 本机 openab 仓库下的 `chatgpt/` |

环境变量：
```bash
export CHATGPT_POOL_HOST=203.0.113.20
export CHATGPT_POOL_REMOTE=/opt/chatgpt-pool
export CHATGPT_POOL_USER=root
```

## ThinkBook
```bash
# 全量拉（允许）
/home/ubuntu/ai-group-chat/chatgpt/bin/pull_auth_from_server.sh
# 单账号
/home/ubuntu/ai-group-chat/chatgpt/bin/pull_auth_from_server.sh acct-ms01
# refresh 已硬拒绝（非 ECS exit 2）
python3 .../chatgpt/bin/refresh_pool_tokens.py
# push 日常硬拒绝；播种：
CHATGPT_ALLOW_PUSH=1 .../chatgpt/bin/push_auth_to_server.sh acct-msXX
```
crontab：hourly pull；**refresh 行必须注释**；**无 push cron**。

Python：`chatgpt/pool.py` → `pull_auth_from_server` 可用；`push_auth_to_server` 无 `CHATGPT_ALLOW_PUSH=1` 时 **raise**。

## 新登录写入流程（队长 / chatgpt账号添加）
1. OAuth 成功拿到 `homes/<name>/auth.json`（>1KB）并写入本机 `config.json` enabled
2. `CHATGPT_ALLOW_PUSH=1` 推到 ECS 作权威源
3. 各机再 `pull_auth_from_server.sh`
4. **禁止**本机装 refresh cron；**禁止** ACP 回写 push

## 成功标准（队长「同步账号」· ChatGPT）
- `pull_auth_from_server.sh` exit **0**
- 至少一个 enabled 账号 `homes/<name>/auth.json` 存在且 >1KB、mode 含只读
- 失败必须重试并如实报告，**不得假装成功**

## 槽位铁律（防 ms07/08/09 类灾难）
- `next_ms_name` **跳过**已有 live `auth.json`（≥500B）的 home
- 禁止对已有 RT 的 home 再跑 `codex login`，除非显式 `FORCE_REAUTH=1`（会作废旧会话）
- 一号一邮；Hero 号不可跨邮箱复用

## Status reconcile (HARD 2026-10-27 误报消除)

- ECS `state/accounts-status.json` is source of truth for ok vs invalid.
- `bin/pull_auth_from_server.sh` also pulls to `state/ecs-status.json` and **merges**:
  if ECS healthy and local says `invalid` / `refresh_token_invalidated` → force local `ok` + audit.
- `accounts.py status|check|reconcile` calls `pool.reconcile_status_with_ecs` before printing 🔴 需登录 (60s ECS cache).
- Audit: `state/keepalive/status_misreport_audit.log` (JSON lines; mirrored to ECS on clear).
- Do **not** trust stale local `accounts-status.json` alone for UI.

## 出池铁律（HARD 2026-10-28）
- 额度用尽≠死号，禁止因 quota 剔除；详见 `POOL_POLICY.md`。
- 仅 `account_deactivated` 出池归档；票废标需登录但不删 homes/config。

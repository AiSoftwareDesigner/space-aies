---
name: antigravity-account-pool
description: Antigravity/agy 账号池。添加账号/登录播种、检测、同步、ECS刷票保活、避坑。Login on Grok Bot box only; ECS /opt/agy-pool tickets only; ThinkBook credentials/SSH/pull only — no Chrome for agy Google OAuth.
---

# Antigravity / agy 账号池（antigravity-account-pool）

ThinkBook 权威副本：`/home/ubuntu/softwares/antigravity-skills/slack-bot/antigravity-account-pool/SKILL.md`；
运行时镜像：`/home/ubuntu/ai-group-chat/agy/skills/antigravity-account-pool/SKILL.md`。
另见 `openab-scheme1/agy/SERVER-SYNC.md` 与 `openab-scheme1/rules/CAPTAIN_MEMORY.md`。

**禁止**：把 live oauth token、邮箱密码、2FA/TOTP 密钥、sms991 凭据写入本文件或提交到公开仓库。凭据只从 Notion「账号矩阵」或 ThinkBook 镜像读取，运行时用，不入库。

## 角色

| 角色 | 机器 | 允许 / 禁止 |
|------|------|-------------|
| **登录执行机** | **Grok Bot box** `/home/box/agy-login` | Chrome + 住宅代理 + CapSolver 加固登录；成功后种子写 ECS |
| **唯一票仓 + 刷票** | **ECS** `203.0.113.20:/opt/agy-pool` | **只存票 + keepalive 刷 AT**；**禁止**装 Chrome / 浏览器登录 |
| **凭据 / SSH / pull** | **ThinkBook** `/home/ubuntu/ai-group-chat/agy` | 矩阵凭据、SSH 跳板、`pull_auth_from_server`；**禁止**本机 Chrome 登 agy |
| **只用票** | **雷神** `/data/home/ubuntu/openab-bots/agy` 及其它 PC | **只 pull**；禁止登录、禁止日常 push、禁止本机刷票 |

核心句：**盒上登录；票只存 ECS；PC 只 pull；ECS 不装 Chrome。**

## 路径速查

| 用途 | 路径 |
|------|------|
| box 登录根 `AGY_HOME` | `/home/box/agy-login` |
| ThinkBook 本地池 | `/home/ubuntu/ai-group-chat/agy` |
| 雷神本地池 | `/data/home/ubuntu/openab-bots/agy` |
| ECS 票仓 | `root@203.0.113.20:/opt/agy-pool/` |
| Token 文件 | `homes/<acct>/.gemini/antigravity-cli/antigravity-oauth-token` |
| Pull | `$AGY_HOME/bin/pull_auth_from_server.sh` |
| 种子写 ECS | `AGY_ALLOW_SEED_PUSH=1` + `box_seed_token_to_ecs.sh`（或 `push_auth_to_server.sh` / 单文件 rsync） |
| 刷票脚本 | ECS `/opt/agy-pool/bin/refresh_pool_tokens.py` |
| 凭据 | Notion「账号矩阵」；ThinkBook 镜像 `agy/skills/google-account-matrix/data/google_accounts_database.json`（拷到 box，**勿写进 skill**） |
| 雷神 SSH（自 ThinkBook） | `/home/ubuntu/.local/bin/tailscale --socket=/home/ubuntu/.local/share/tailscale/tailscaled.sock ssh ubuntu@control-node-01` |

环境：`AGY_POOL_HOST=203.0.113.20` `AGY_POOL_REMOTE=/opt/agy-pool` `AGY_POOL_USER=root`；`AGY_ALLOW_LOCAL_LOGIN=1` **仅** box 登录。

---

## 添加账号 / 登录播种

触发：「添加账号」「登录」「播种」「重登某号」。

### 代理

- **默认**：住宅 sticky IPRoyal，box `:18899`（`AGY_RESIDENTIAL=1`；DoH 真实 IP）。
- **Clash `:7890`**：仅当 Amanda **明确说**用 Clash 时才切（SMS/拒登风险更高）。
- 先确认 `accounts.google.com` 可开（302/200）再弹窗。

### 浏览器会话铁律

1. **每账号独立** Chrome profile：`chrome-profiles/<acct>`。
2. **禁止**中途关闭 / kill / 重启 Chrome（会丢掉已过人机与表单）。
3. Captcha：CapSolver + 视觉，**原地**过。
4. 密码错：同一窗口再输；禁止关窗当重试。
5. 同一次 OAuth = 同一 profile + 同一粘性 IP。
6. 仅 token 写完或用户叫停才结束浏览器。

### 验证与 SMS

- 优先：密码 → **会话内 enroll TOTP**（有矩阵 2FA 先走 TOTP）。
- sms991：**只收码**；设 `AGY_NO_SMS_BURN=1`；禁 Hero。
- Google 要求手机 **向外发 SMS** → **跳过该号**，记 skip 原因，不烧号。
- 无 sms991 可用 / 短信通道失败 → 跳过，记原因。
- Google 拒登「资料不足 / not enough info」→ 跳过，记原因，不硬怼。

### 凭据与操作分工

- 凭据从 Notion「账号矩阵」（ThinkBook 镜像路径可拷到 box）。
- **助手自己填**密码/表单；SMS 脚本自动收码。
- 用户只在卡住需决策时介入。
- GUI：box desktop **computerUse**；准备脚本不自己 CDP 点页面。

### 成功与停跳

- 成功：`AGY_ALLOW_SEED_PUSH=1` + `box_seed_token_to_ecs.sh <acct>`（写 ECS 后各机只 pull）。
- **acct14** 等标 `cloud_restricted` / `do_not_enroll`：**未经确认绝不登录**。
- 绿号勿动；未播种号保持 `enabled=false` 直至 ECS 有票。

```bash
export AGY_HOME=/home/box/agy-login AGY_ALLOW_LOCAL_LOGIN=1 AGY_RESIDENTIAL=1 AGY_NO_SMS_BURN=1
# 准备 proxy + profile → computerUse 完成 OAuth →
AGY_ALLOW_SEED_PUSH=1 "$AGY_HOME/box_seed_token_to_ecs.sh" acctN
```

---

## 检测账号

触发：「检测账号」「查 agy 状态」「调用 skill 检测」。

| 允许 | 禁止 |
|------|------|
| `accounts.py status` | `health` / `check`（非 ECS **硬拒绝**） |
| ECS 上对 token 文件 `stat` / 只读 ssh | 本地 oauth refresh |
| 可选先 pull 再 status（注明非刷票） | 为检测而开 Chrome 登录 |

口语映射：**检测 = status**（不是 health）。

回报三行：(A) 范围 (B) 方法 (C) 摘要。

AT 保活由 ECS `*/50` 完成；PC 不刷票。

---

## 同步账号

触发：「同步账号」。**仅队长**可下令。

- 含义：**同步 = pull**（不是 push、不是刷票）。
- 每台机对自己的 `AGY_HOME` 跑 `pull_auth_from_server.sh`。
- Pull 成功后 token **`chmod 444`**（防本机回写；phase-2 已落地）。
- **禁止**未设 `AGY_ALLOW_SEED_PUSH=1` 时 push（会盖掉服务器好票）。
- 成功标准：exit 0，且已播种号的 oauth 文件存在且非空；失败重试并如实报，不得假装成功。

| 机器 | 命令要点 |
|------|----------|
| ThinkBook | `AGY_HOME=/home/ubuntu/ai-group-chat/agy` → `bin/pull_auth_from_server.sh` |
| 雷神 | 经上表 Tailscale SSH 后，`AGY_HOME=/data/home/ubuntu/openab-bots/agy` → 同脚本 |

---

## ECS 保活刷票

| 项 | 规定 |
|----|------|
| **唯一写者** | ECS `/opt/agy-pool/bin/refresh_pool_tokens.py`（RT→AT；不删 homes） |
| **Cron** | `*/50 * * * *`（AT≈1h；`AGY_POOL_PROXY=direct`；**勿停用**、勿改成 6h） |
| **`_assert_ecs_only`** | 路径必须是 `/opt/agy-pool`；`AGY_POOL_PROXY` **≠** 授权旁路（direct 也不能绕过路径检查） |
| **跳过** | `mode=system` / keyring（如 acct1）；无 oauth 文件；`enabled=false` |
| **写盘** | 原子写（tmp + replace）；权限 600 |
| **失败分类** | `invalid_grant` / revoked → **need-relogin** 硬失败；**quota ≠ dead**；网络/HTTP 瞬时 → 保留票、下次再刷 |
| **PC** | **永不 refresh**；`openab-agy-health.timer` 保持 masked |

日志：`state/keepalive/refresh.log` + `cron.out`（只记 AT/RT sha8 与 expiry，不打全量 token）。

---

## 避坑 / 经验

1. **停用 / 无票 ≠ 没刷票**。常见原因：从未播种、坏种已清、`cloud_restricted`。先查 ECS 是否有票与 RT。
2. **无 `refresh_token` 无法刷票** → 只能在 **box 上重登** 再播种；刷 cron 救不了。
3. **OpenAI RT 会轮换** → 必须单写者。**Google 当前实证 RT 不轮换**，但仍坚持 **ECS 单写 + PC pull 后 444**。
4. **双写 / 本机 `health`** 会打乱权威票；人手 **勿再跑 health/check**。
5. 口语：**检测 → status**；**同步 → pull**；**保活 → ECS cron**；**播种 → box 登录 + `AGY_ALLOW_SEED_PUSH=1`**。
6. **ChatGPT 池对齐参考**：ECS 刷、PC pull + 444、日常禁止 push、播种闸门；agy 同构。
7. 禁止空/损坏 NEED_RELOGIN home 覆盖 ECS 好票。
8. ThinkBook 上残留 `openab-agy.service` 可能旁路改本地 AT → 靠 hourly pull + 444 压住；权威仍以 ECS 为准。

---

## 修订锚点

- **2026-10-27**：登录机改为 Grok Bot box；ECS 只存票；ThinkBook/雷神 pull-only。
- **2026-10-28**：ECS `*/50` keepalive；`_assert_ecs_only` 路径唯一；PC health/check 硬拒绝；phase-2 pull 后 `chmod 444`。

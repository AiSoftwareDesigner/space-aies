---
name: account-pools
description: 运维各 bot 的账号池：ChatGPT/Codex 软件池、Antigravity(agy) 池、网页版 ChatGPT/Gemini/DeepSeek 池、CodeBuddy 池索引，以及 Hero-SMS 接码、Outlook 邮箱库、ECS 单写点同步、保活检测。查池状态、换号、扩池、重登、同步账号、处理 token 失效或账号停用时使用。若任务是「添加 CodeBuddy 账号池 / 给 CodeBuddy 加号入库」，改走 codebuddy-account-pool，不要只用本技能。触发词：账号池、号池、换号、加号、添加账号、扩池、额度用尽、额度满了、quota、token 失效、票掉了、掉票、need_reauth、需登录、重登、刷票、接码、Hero、Hero-SMS、泰国号、Outlook、微软邮箱、保活、账号保活、检测账号、同步账号、account_deactivated、账号停用、refresh_token_invalidated、refresh_token_reused、agy 账号、Codex 账号、网页版账号、Gemini 账号、DeepSeek 账号。
---

# 账号池运维

路径一律相对 `~/ai-group-chat/`（项目根）。凭据（邮箱密码、token、cookie、接码平台登录、验证码、手机号）见本机，不写进技能、不贴进 Slack。

## 先记住四句话

1. 票只存 ECS（`root@203.0.113.20`），只有 ECS 刷票。
2. 雷神、ThinkBook 和其它 PC 只 pull；pull 后 token 文件 `chmod 444`。
3. 日常禁止 push；只有登录/重登成功后，带闸门变量 push 一次（播种）。
4. 口语映射：检测 = `status`；同步 = pull；保活 = ECS cron；播种 = 登录成功 + 闸门 push。

## 详细手册在哪

| 场景 | 去读 |
|---|---|
| ChatGPT/Codex 扩池、无 Hero 慢重登、出池/额度规则、444 重登顺序、`<!DOCTYPE` 假警报、ECS 状态校准 | 仓库 `antigravity-skills/.cursor/skills/slack-bot/chatgpt-account-pool/SKILL.md`（雷神上在 `/data/antigravity-skills/` 下） |
| agy 加号/播种、检测、同步、ECS 刷票、浏览器会话铁律 | 仓库 `antigravity-skills/.cursor/skills/slack-bot/antigravity-account-pool/SKILL.md`；运行时镜像 `agy/skills/antigravity-account-pool/SKILL.md` |
| 同步脚本细节 | `chatgpt/SERVER-SYNC.md`、`agy/SERVER-SYNC.md` |
| ChatGPT 出池策略原文 | `chatgpt/POOL_POLICY.md` + `chatgpt/config.json` 的 `pool_policy` |
| 各 bot 通道逐个巡检（含网页版） | 本目录 `references/keepalive-check.md` |
| **添加** CodeBuddy / WorkBuddy 账号入库 | `team/skills/codebuddy-account-pool/SKILL.md`（**仅加号触发**；对账/保活仍用本技能） |

本技能只写跨池通用的硬规定和入口；上面两个成熟技能里的操作细节以它们为准，不要在这里另写一套。

## 池与路径

| 池 | 本机目录 | 票文件 | ECS 权威目录 | push 闸门 |
|---|---|---|---|---|
| ChatGPT/Codex 软件池 | `chatgpt/` | `homes/<acct>/auth.json` | `/opt/chatgpt-pool` | `CHATGPT_ALLOW_PUSH=1` |
| Antigravity(agy) | `agy/` | `homes/<acct>/.gemini/antigravity-cli/antigravity-oauth-token` | `/opt/agy-pool` | `AGY_ALLOW_SEED_PUSH=1` |
| ChatGPT 网页版 | `chatgptweb/` | 整棵 Chrome profile + config | `/opt/chatgptweb-pool` | `CHATGPTWEB_ALLOW_PUSH=1` |
| Gemini 网页版 | `geminiweb/` | Chrome profile 矩阵，`config.json` | — | — |
| DeepSeek 网页版 | `deepseekweb/` | Web Relay 通道 | — | — |
| CodeBuddy / WorkBuddy | `bots/workbuddy/`（别名 `codebuddy/`） | `homes/<acct>/auth` + Donut 映射；工作区共享 | —（预留） | `CODEBUDDY_ALLOW_PUSH=1`（未开闸禁止 push） |

Codex 池和 ChatGPT 网页版池是两回事：路径、闸门、保活方式都不同。禁止混路径、混闸门，禁止把网页 cookie 当 Codex RT 推，反之亦然。

## 查状态（检测账号）

- ChatGPT/Codex：`python3 ~/ai-group-chat/chatgpt/accounts.py status`。输出必须是红绿灯 + 重置时间：🟢 正常 / 🔴 额度用尽 至 MM-DD HH:MM / 🔴 需登录 / 🟡 限流 / ⚪ 停用；列：账号、邮箱、套餐、状态、今日轮次、已用、额度恢复、最近成功、详情。
- agy：`python3 ~/ai-group-chat/agy/accounts.py status`（**必须**内部先 `reconcile_status_with_ecs`；缺则先 `accounts.py reconcile`）。也可 `accounts.py reconcile [acct]`。禁止 `accounts.py health` / `check`（会写本地 oauth；`openab-agy-health.timer` 保持 masked）。
- Gemini 网页版：`python3 ~/ai-group-chat/geminiweb/accounts.py status`。
- 判死活：不要只看 `logs/*-adapter.log` 里的历史旧报错；必须交叉核验实时 systemd 服务状态、真实网关链路、该池的状态文件。以 ECS reconcile 后的结果为准；本地标红但 ECS 健康 = 假红，按成熟技能里的校准流程改回。
- 软假红（「没有文字回复」、Reconnecting、代理抖动）≠ `refresh_token_*`：先查代理和探针，不要立刻重登。
- 回报三行：(A) 范围 (B) 方法 = status + reconcile (C) 摘要，分清 ECS 真废票和本地假红。

## HARD 假红铁律（2026-11-16 · 管理员追问固化）

**每次**查账号池状态必须遵守 `references/false-red-ecs-reconcile.md`。

最短口令：

1. 检测 = `accounts.py status`（agy/chatgpt 必须先 ECS reconcile；不是裸读本地 JSON）。
2. 本地大片「待重试」而 ECS `ok` = **假红**，先 reconcile / 校准，禁止汇报成「池子只剩 1 个」。
3. 选号看 `until` 冷却，不是看状态列吓人文案；但假 ticket 冷却窗仍会缩池，必须清掉。
4. 真废票只认 ECS：`refresh_token_invalidated` / `invalid_grant` / `DEAD`。
5. 回报格式强制三栏：ECS真废 / 本地假红 / 真冷却。

队长共享位置：`team/skills/account-pools/`（`.agents/skills` 软链到此）。


## 同步账号（只有队长能下令）

1. 只有队长可以执行「同步账号」；其它 bot 和人不得擅自同步、登录或改票。
2. 队长下令后，各池各自同步自己的池，不得由一个 bot 越权改写别的池。
3. 同步 = 对本机池执行 pull，不是 push，也不是刷票：
   - ChatGPT：`chatgpt/bin/pull_auth_from_server.sh [acct]`（只拉 `homes/` + `config.json`，绝不 refresh；pull 后 `auth.json` 444）。
   - agy：`agy/bin/pull_auth_from_server.sh [acct]`（或 `agy/pool.py` 的 `pull_auth_from_server`）。环境变量：`AGY_POOL_HOST=203.0.113.20` `AGY_POOL_REMOTE=/opt/agy-pool` `AGY_POOL_USER=root`，本机目标可用 `AGY_HOME`（同义 `AGY_POOL_DIR`）指定，未设时用脚本所在的 `agy` 根。
4. 成功标准：进程 exit 0，且已播种账号的票文件存在且非空。失败就重试并如实上报，不得假装成功。
5. 雷神现行 crontab：每小时 `:05` 拉 ChatGPT、`:10` 拉 agy，日志在各池 `state/keepalive/pull.log`。

## 雷神的特别规定

- 雷神只从 ECS 拉 auth，禁止本地刷新 token。
- 禁止在雷神跑 `refresh_pool_tokens.py`、装刷票 cron、做 agy `login` / `relogin` / `add-account*` / `login_pty` / `auto_agy_login`。
- 雷神不得设置 `AGY_ALLOW_LOCAL_LOGIN=1`、`AGY_ALLOW_SEED_PUSH=1`。
- 登录雷神用 Tailscale SSH，入口见 `infra-hosts` 技能。

## ECS 保活（唯一写者）

| 池 | 脚本 | cron | 要点 |
|---|---|---|---|
| ChatGPT | `/opt/chatgpt-pool/bin/refresh_pool_tokens.py` | `15 */6 * * *`，必须带 `CHATGPT_POOL_PROXY=direct` | ECS 上没有 `127.0.0.1:7890`，走代理会让整池保活假死；非 ECS 路径运行硬 exit 2 |
| agy | `/opt/agy-pool/bin/refresh_pool_tokens.py` | `*/50 * * * *`（AT 约 1 小时），`AGY_POOL_PROXY=direct` | 勿停用、勿改成 6 小时；路径必须是 `/opt/agy-pool`，direct 也不能绕过路径检查 |

- 原子写（tmp + replace），票文件权限 600；日志只记 sha8 和过期时间，不打全量 token。
- agy 失败分类：`invalid_grant` / revoked → 需重登；quota ≠ 死号；网络/HTTP 瞬时错误 → 保留票，下次再刷。
- 播种后立刻在 ECS 验：`wc -c`、rt/at 长度，确认不是约 77B 的空壳。

## ChatGPT/Codex 池要点

- 每个账号独立 `CODEX_HOME=chatgpt/homes/<acct>`，切号只换这个环境变量，靠 `refresh_token` 静默续期。禁止在单例里注销重登（会触发 OpenAI 手机二次验证）。
- 新号或重登成功后：
  1. `auth.json` 约 3–4KB（必须 >1KB；约 77B 空壳禁止 enable、禁止 push）。
  2. 同步更新 `chatgpt/config.json` 和 `chatgpt/state/accounts-status.json`。
  3. 探活：`CODEX_HOME=chatgpt/homes/<acct> codex run --skip-update "echo 'probe'"`，退出码 0 才能标可用；清掉本地 `invalidated` / `need_reauth` 红标再 probe，再汇报。
  4. `CHATGPT_ALLOW_PUSH=1 chatgpt/bin/push_auth_to_server.sh <acct>` 播种一次 → 各机 pull。
- 新账号目录的 `config.toml` 必须把 `[marketplaces.openai-bundled]` 指向本地离线路径 `~/.codex/.tmp/bundled-marketplaces/openai-bundled`，否则 Codex 启动时远程 `git clone` 会超时卡死。
- 一键批量：`python3 workspace/chatgpt_account_provisioner.py --batch <数量>`（切片去重、建目录、注入配置、探活、入库）；对应技能 `agy/skills/chatgpt-account-provisioning/`，仅队长使用。
- 出池与留池：
  - 只有 `account_deactivated` 才出池归档（删 config、homes 归档、邮箱写进 `chatgpt/state/dead_emails.txt`）。
  - 额度用尽必须留池（`enabled: true`，保留 homes），调度跳过冷却即可。
  - RT 废 / `need_reauth` / AT 401：标需登录，不删 homes 和 config，无 Hero 慢重登一次再播种。
  - `refresh_token_invalidated` / `token_revoked` / `refresh_token_reused`：按废票处理，一次慢重登（优先无 Hero）→ push → pull。
  - 批量废票时，重登名单须管理员批准后再动。

## Outlook 邮箱库

- 主源头：仓库 `antigravity-skills/email_login_cursor/data/accounts.txt`（每行 `邮箱----邮箱密码----账号密码 # 备注`，内容含密码，只在本机读取）。
- 中间表：`workspace/state/outlook_accounts_for_chatgpt.json`；大底库：`drive_merge_2026-09-06/合并账号总表.csv`。
- 扩池时从主源头取未用账号，跳过 `chatgpt/state/dead_emails.txt` 里的邮箱，不要去外部乱抓。
- 微软登录优先用邮箱密码；微软邮箱一次性码的取码与交接（`chatgpt/state/pending_ms_otp.txt`）见 chatgpt-account-pool 技能。

## Hero-SMS 接码（只用于 ChatGPT/OpenAI）

- 技能：`agy/skills/hero-sms-verification/`（脚本 `scripts/hero_sms.py`）；命令行入口 `workspace/hero_sms_client.py`；各 agy home 下 `.gemini/skills/hero-sms-verification` 是软链。
- 每天购买号码 ≤10 次，计数在 `workspace/state/hero_sms_usage.json`，满 10 次立即停。
- 服务锁 `OpenAI`，国家锁泰国（+66），模式锁短信。
- 等短信最长 300 秒，超时立即取消退款。
- Cloudflare Turnstile 在 Xvfb 真实环境里自动通过；Hero 走直连。
- 一邮一号：每个新邮箱用从未绑过任何 OpenAI 账号的新号；已买但还没绑过的库存号先用掉再买；绑过的号永不跨邮箱复用。
- 卡住或限流先退款/取消，不要叠购；不要给同一邮箱换第二个号。
- agy 不用 Hero：agy 的短信走 sms991 只收码（`AGY_NO_SMS_BURN=1`），Google 要求向外发短信就跳过该号。

## account_deactivated 防再发

`account_deactivated` = 账号级封禁，重登、换号、再接码全部无效。根因是同一邮箱短时间多次 OAuth、先后提交两个虚拟号、同晚批量扩池（同出口 IP + 自动化指纹）、掉票后强行浏览器重登。

1. 同一邮箱一旦向 OpenAI 提交过手机号（哪怕验证码超时），禁止再换第二个号；停手，退款或换邮箱，隔日再评估。
2. 同一邮箱 OAuth/接码失败每天 ≤2 次；超限标 `cooldown`，不得 FORCE_REAUTH 连环打。
3. 掉票先做 `oauth/token` refresh 探针分级：`refresh_token_invalidated` 才考虑重登（仍要控速）；浏览器已出现 `account_deactivated` → 立刻停，标 DEAD，零 Hero。
4. 扩池限速：每天新号 ≤3；两个账号之间间隔 ≥30 分钟；禁止一晚连开一串同网段 Hero。
5. DEAD 号：`config.enabled=false`，note 写明 `account_deactivated`；`next_ms_name` / reauth 必须跳过。
6. `next_ms_name` 不得复用已有 auth/config 的槽；homes 里有 auth 却没进 config 的，先入库或归档再登录。
7. 同一时刻只允许一个代理/主机写同一个号的 auth；一人接手，另一人停手交接材料。

## Antigravity(agy) 池要点

- 登录只在 Grok Bot box（`/home/box/agy-login`，`AGY_ALLOW_LOCAL_LOGIN=1` 只在那里设）；ECS 只存票、不装 Chrome/浏览器登录栈；ThinkBook 只做凭据、SSH 跳板和 pull，不开 Chrome 登 agy；雷神永不登录。
- 登录成功后播种：`AGY_ALLOW_SEED_PUSH=1 "$AGY_HOME/box_seed_token_to_ecs.sh" <acct>`（或 `push_auth_to_server.sh <acct>` / 单文件 rsync），然后各机 pull。
- 未播种的号保持 `enabled=false`，直到 ECS 有票；标 `cloud_restricted` / `do_not_enroll` 的号未经确认绝不登录。
- 禁止把空的或损坏的 NEED_RELOGIN home 覆盖 ECS 好票。
- 没有 `refresh_token` 的号刷不了票，只能在 box 上重登再播种。
- 加号时的代理、浏览器会话、验证顺序见 antigravity-account-pool 技能。

## 网页版池要点

- ChatGPT 网页版：正式权威是整棵 Chrome profile（只注入 `storage_state`/cookie 会卡 Cloudflare）；没有 RT 刷新，现行用 `accounts.py check` 和登录机；push 必须 `CHATGPTWEB_ALLOW_PUSH=1`。
- Gemini 网页版、DeepSeek 网页版、Grok 等中继通道的巡检项见 `references/keepalive-check.md`。

## 禁止清单（汇总）

- 在 ECS 以外任何机器跑 `refresh_pool_tokens.py` 或装刷票 cron。
- 不带闸门变量 push；ACP/CLI 在 Codex 成功后自动 push。
- 两台机或两个代理同时 refresh / OAuth / push 同一个号。
- 用 Google Drive、网盘或 rsync 双向同步 `auth.json` / oauth token。
- 把空壳（约 77B）或损坏票推到 ECS。
- 因额度用尽把号出池或挪进 orphan。
- 把 refresh_token、密码、验证码、手机号贴进聊天、技能或 Slack；同事交接只给池名、路径和文件体积。

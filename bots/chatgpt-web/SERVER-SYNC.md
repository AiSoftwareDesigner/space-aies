# ChatGPT-web 账号池：ECS 单写点同步（HARD 2026-10-28）

## 和 Codex / agy 的同与不同
| | Codex `/opt/chatgpt-pool` | agy `/opt/agy-pool` | **Web `/opt/chatgptweb-pool`** |
|--|--|--|--|
| 票形态 | `auth.json` RT | oauth token | **Chrome `profiles/<acct>/` 会话** |
| ECS 刷票 cron | 每 6h RT→票 | 每 50min RT→AT | **无**（没有 RT 可刷） |
| 保活 | ECS refresh | ECS refresh | **ThinkBook：`accounts.py check` + 正常 relay 用号；掉登录 `./login.sh`** |
| PC | 只 pull + 444 | 只 pull + 444 | **只 pull**；日常禁止 push |
| 播种 | `CHATGPT_ALLOW_PUSH=1` | `AGY_ALLOW_SEED_PUSH=1` | **`CHATGPTWEB_ALLOW_PUSH=1`** |

## 唯一权威源
- 服务器：`root@203.0.113.20:/opt/chatgptweb-pool`
- 配置：`config.json`
- 会话：`profiles/<acct>/`（rsync 时排除 Singleton* / Cache / `*.lock`）
- 状态：`state/accounts-status.json`

## 铁律
1. **登录 / check / 重登只在指定机（ThinkBook）**；同一 profile **禁止多机并行开浏览器**。
2. **各 PC 日常只 pull**；禁止日常 push（双写会毁 cookie / 互踢）。
3. 播种：登录成功后 `CHATGPTWEB_ALLOW_PUSH=1 bin/push_auth_to_server.sh [acct]`。
4. **不要**给 Web 池装 `refresh_pool_tokens` cron——那是 Codex/agy 的机制，Web 没有 RT。
5. 同邮/手机若与 Codex 共用：继承「同邮禁第二号、≤2 失败/天、deactivated 出池」。

## ThinkBook
```bash
# 全量拉
/home/ubuntu/ai-group-chat/chatgptweb/bin/pull_auth_from_server.sh
# 单账号
.../chatgptweb/bin/pull_auth_from_server.sh acct2
# 播种（登录后）
CHATGPTWEB_ALLOW_PUSH=1 .../chatgptweb/bin/push_auth_to_server.sh acct2
# 保活探活（现行）
cd .../chatgptweb && python3 accounts.py check acct2
# 重登
./login.sh acct2
```

crontab 建议：hourly pull；**无** refresh；**无** push cron。


## [HARD · 2026-10-28 实测] cookie / storage_state 小票 **未通过**

验收要求：export →（ECS）→ 注入空/新 profile → check/开聊仍可用。

结果：
- 从绿号 `acct2` 导出 `storage_state.json` 成功（含 `__Secure-next-auth.session-token`，约 87 cookies）。
- **空 profile / ephemeral context 注入后**打开 chatgpt.com **长期停在 Cloudflare「请稍候…」**，无法得到输入框 → **FAIL**。
- **整棵 profile 克隆**（排除 Cache/Singleton）可进入已登录 UI；现网 `chatgptweb.py check acct2/acct3` 仍为 ok。

结论：**不能把 ECS SoT 切成仅 cookie**，否则多机 pull 后账号会表现为不可用/像过期。
现行权威源仍为 `/opt/chatgptweb-pool` 的 **profiles + config**（已播种）；`sessions/` 仅作实验产物，非正式保活路径。

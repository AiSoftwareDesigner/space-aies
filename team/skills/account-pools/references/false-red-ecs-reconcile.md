# 账号池假红铁律（ECS reconcile · 2026-11-16 HARD）

触发词：账号池状态、号池、检测账号、待重试、假红、只有一个绿、偏薄、ECS。

## 为什么会反复报错

1. 本地 `state/accounts-status.json` 会残留 `ticket http 400 Invalid Value` / 过期 `quota`。
2. `rows()` 在 `until` 已过期时仍把 `ticket|quota|invalid|sync` 画成 **待重试**。
3. 人/队长若只数绿灯，会得出「只剩 1 个号」——这是**展示假红**，不是票仓真相。
4. 权威在 ECS（`/opt/agy-pool`、`/opt/chatgpt-pool`）keepalive；雷神只 pull。

## 法定检测步骤（每次必做）

1. 跑对应池 `python3 <pool>/accounts.py status`（必须已 reconcile-on-status）。
2. 若仍大量待重试：立刻 `accounts.py reconcile`，并读 ECS accounts-status。
3. 回报必须分栏：
   - **ECS 真废**：`refresh_token_invalidated` / `invalid_grant` / DEAD
   - **本地假红**：ECS=`ok` 且本地仍 ticket/待重试
   - **真冷却**：`until > now` 的 quota / ticket
4. 禁止只贴一列「绿1 / 黄9」当结论。

## 选号代码 ≠ 状态表吓人画风

| 池 | 选号门闩 | 是否等于「待重试」文案 |
|---|---|---|
| agy | `usable()` = enabled 且 `until<=now`；`pick` 优先 `state=ok` | **否**。冷却过期后假红号仍可被选；冷却期内会被暂时踢出 |
| chatgpt | `is_available()` = 非 disabled、非 confirmed RT 死、且 `until<=now`；status 已 reconcile | **否**（同 until 模型） |
| geminiweb | `usable()` 同 until；`read_status` 会 soft-heal 过期 invalid/quota | **否** |

因此：展示假红会误导队长，但**不一定**等于运行时池子已空。冷却窗内的假 ticket 仍会短暂缩池，必须清。

## 禁止

- 禁止 `accounts.py health` / `check` 当日常检测（会写本地 oauth）。
- 禁止未对 ECS 就宣布「只剩 N 个可用」。
- 禁止把网页 cookie 池和 Codex/agy 票仓混谈。

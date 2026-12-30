# HARD · geminiweb ↔ agy 池隔离（2026-10-27）

- **geminiweb cookies / Chrome profiles**（本目录 `profiles/<acct>/`）**≠** **agy ECS oauth tickets**（`root@203.0.113.20:/opt/agy-pool/homes/<acct>/.../antigravity-oauth-token`）。
- `openab-geminiweb-health.timer` **只**可刷新 geminiweb 浏览器会话 / cookies；**不得**当作 agy token 保活，也**不得**对 agy oauth 做 refresh。
- **禁止**把 geminiweb cookies 推入 `/opt/agy-pool`。
- **禁止**对 agy tokens 跑 geminiweb health（或把 agy homes 指给 geminiweb health）。
- agy 侧：`openab-agy-health.timer` 已 masked；检测用 `accounts.py status`，不等于 refresh。

# ChatGPT 池策略（HARD · 2026-10-28 管理员确认）

## 出池条件（唯一）
- **仅** `account_deactivated` → 出池、config 删除、homes 归档 `orphan-homes-dead-rm-*`
- **禁止**对 deactivated 救尸 / 重登 / 换 Hero

## 额度用尽 ≠ 死号
- `quota` / 额度用尽：**必须留在池**（`enabled: true`，homes/auth 保留）
- 禁止因 quota / used_percent=100 剔除 config 或挪 orphan
- UI 可显示「🔴 额度用尽」；调度跳过冷却中的号即可

## 票废 / 需登录
- RT 无效、`refresh_token_invalidated`、空壳、AT 探测明确坏 → 状态标 **需登录**（`state=invalid` / `need_reauth=true`）
- **不删除** homes、**不删** config 条目；可 `enabled: true` 等待重登
- 重登成功后再 `CHATGPT_ALLOW_PUSH=1` 播种 ECS

## 本机禁令
- ThinkBook / 雷神 / 其它 PC：**禁止** `refresh_pool_tokens`；日常只 pull
- 日常禁止 push；仅队长 OAuth 播种可 push

## 配置落点
- `config.json` → `pool_policy.quota_exhausted_stay_in_pool = true`
- 本文件与 `SERVER-SYNC.md` 并列；改动出池逻辑前先读此处

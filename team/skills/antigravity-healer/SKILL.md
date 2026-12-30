---
name: antigravity-healer
description: 当 Antigravity(agy) 机器人遭遇地区资格未通过、出口限制、账号池假冷却或服务异常时，供团队中任何存活的 Bot（Cursor、ChatGPT、Claude、Antigravity 自身等）执行一键自愈与恢复。包含代理节点切换、真实 Google 接口探针检验、账号冷却解冻、ECS 凭证校准与服务守护。触发词：修复 Antigravity、救一下 Antigravity、救一下 agy、Antigravity 挂了、agy 挂了、地区资格未通过、共享出口被 Google 限制、当前出口地区资格未通过、出口地区受限、修复 agy 代理、解冻 agy 账号、解冻账号、账号池全红、修复代理、切换节点、heal agy、fix agy。
---

# Antigravity Healer（通用一键自愈技能）

本技能专为 Slack AI 群聊团队（`ai-group-chat`）设计。当 Antigravity 机器人遭遇网络出口受限、账号假冷却或并发死锁导致无法响应时，**团队中任何存活的 Bot（如 Cursor、ChatGPT、Claude 等）只要活着，均可直接调用本技能为 Antigravity 执行全链路自愈恢复**。

---

## 核心技术原则与根因判定边界

### 1. 严格区分「账号资质限制」与「网络出口限制」
- **单账号资质受限**：
  - 表现形式：`Eligibility check failed: Your current account is not eligible for Antigravity, because it is not currently available in your location.` 或 `SUBSCRIPTION_REQUIRED`。
  - 实证分析：同一健康美国出口下，部分账号正常，个别账号返回此错误。这是 Google 对账号归属地及订阅资质的判定。
  - 处理铁律：**严禁触发 Clash 切换节点**！否则会将正在正常工作的账号带入恶性循环。机器人静默切至下一可用账号（如 `acct2`, `acct11` 等）。
- **全局网络出口受限**：
  - 表现形式：`FAILED_PRECONDITION (code 400): User location is not supported for the API use (Detected location: CN)`。
  - 处理策略：判定为发包出口被 Google 风控，立即触发 Clash 节点动态扫描并自动钉选至绿色节点。

### 2. 账号支持多进程并发复用（解除“单号独占”死锁）
- 底层 Antigravity CLI 采用独立 `--project <thread_ts>` 工作区隔离，不同进程共享 `$HOME` 认证目录时并发读写 Token 无冲突。
- 租约锁作为软调度和负载均衡器（优先分配空闲账号），当全部账号均在服务时自动启用 `shared` 弹性并发，**绝不拒答或跳过用户提问**，彻底根除“健康账号均在服务其他线程（占用中，不抢占）”故障。
- 租约生命周期严格限制在 180 秒以内，常驻守护进程 PID 误判被彻底修复，僵尸租约秒级回收。

### 3. 真实业务探针与多重门禁验证
- 动态遍历 Clash 中的高质美国候选节点，使用真实 Google Antigravity API 调用作为业务探针（基于轻量低延迟的 `gemini-3.8-flash-high`），同时校验出口 IP 为美国有效公网 IP，双重通过方可钉选。

---

## 快速自愈（存活 Bot 一键执行）

存活的 Bot 收到人类（管理员）@ 或故障报告后，在终端执行以下标准自愈命令：

```bash
python3 /home/ubuntu/ai-group-chat/team/skills/antigravity-healer/scripts/heal.py --force --restart-service
```

### 命令参数说明

| 参数 | 功能说明 | 适用场景 |
|---|---|---|
| `--force` | 强制扫描 Clash 候选节点并切换至通过 Google 检验的可用节点 | 出现“地区资格未通过”或出口被限制时必须使用 |
| `--status` | 仅诊断当前出口节点健康度、IP 与账号冷却状态（不切节点） | 查看当前网络健康状态时使用 |
| `--restart-service` | 节点切换与解冻后，自动重启 `aigroupchat-agy.service` | 机器人卡死或需要重载状态时使用 |
| `--pull-auth` | 从 ECS 权威源（`100.64.0.16`）重新拉取最新 Access Token | 遇到凭据失效或过期时附加使用 |
| `--json` | 输出机器可读的 JSON 结构数据 | 供自动化脚本或二级看门狗调用解析 |

---

## 完整执行排错流程（供 Bot 深度诊断）

若一键自愈后仍有异常，存活 Bot 可按以下四步深度巡检：

### 1. 验证当前出口与真实探针
```bash
python3 -c "import sys; sys.path.insert(0, '/home/ubuntu/ai-group-chat/bin'); import agy_egress_heal; print('当前节点探针:', agy_egress_heal.probe_antigravity())"
```
- 若输出 `(True, 'ok')`：说明当前节点 100% 可用；
- 若输出 `(False, 'location_blocked')`：说明当前节点被 Google 限制，需带 `--force` 重新执行 `heal.py`。

### 2. 查看账号池状态（排除额度用尽）
```bash
python3 /home/ubuntu/ai-group-chat/agy/accounts.py status
```
- 核对是否有可用的 `🟢 正常` 账号；
- 若出现因旧逻辑误伤的冷却，运行 `heal.py` 会自动解冻。

### 3. 查看账号租约占用（排除僵尸租约）
```bash
cat /home/ubuntu/ai-group-chat/bots/antigravity/state/account-leases.json
```
- 正常情况下 `leases` 字典仅记录最近 180 秒内真正活跃的线程。

### 4. 守护服务检查
```bash
systemctl --user status aigroupchat-agy.service --no-pager
```

---

## 向管理员 / Slack 交付汇报模板

存活 Bot 在执行完本技能后，**必须向发起指令的人类（管理员）在 Slack 中提供结构化交付汇报**，格式如下：

```markdown
:white_check_mark: 【Antigravity 机器人网络与账号池自愈已完成】

- **自愈状态**：🟢 成功（真实通过 Google Antigravity 业务探针与出口双重检验）
- **当前出口节点**：`🇺🇸美国圣何塞06 | 三网推荐`（延迟 307ms）
- **出口 IP**：`134.195.101.180` (美国)
- **可用账号**：`acct2, acct11, acct12, acct13` 等（支持多线程弹性并发复用）
- **守护服务**：`aigroupchat-agy.service` 运行正常

:point_right: Antigravity 机器人已完全恢复就绪，您可以继续向 @Antigravity-leishen 派发任务。
```

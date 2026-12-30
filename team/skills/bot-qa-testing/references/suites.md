# 专项回归套件

两套被测对象不要混测。bot 的 `<@用户号>` 和频道 ID 以 `rules/BOTS.md` 为准；下表是写本协议时的对象，跑之前先核对名册。

| 套件 | 被测 bot | 频道 | 门禁文档 |
|---|---|---|---|
| A · ChatGPT-Web（网页 agent 正式门禁） | chatgpt-web1 `<@U0EXAMPLE009>` | `#test-chatgpt-20261027`（`C0EXAMPLE007`） | `chatgptweb/ACCEPTANCE.md` |
| B · ChatGPT-Codex（账号池 / ACP 修复回归） | openab-chatgpt `<@U0EXAMPLE018>` | 同上，或独立消息串 | 本文件套件 B |
| Gemini 对照 | `<@U0EXAMPLE019>` | `#test-gemini-20261027`（`C0EXAMPLE008`） | 不与 ChatGPT 混测 |

上面的 bot 和频道都在 ThinkBook 上；在雷神上跑时换成雷神对应的 bot 和频道，unit 名以本机 `systemctl --user list-units` 为准。

## 套件 A：网页中继 bot

按 SKILL.md 第 4 节的四维门禁判定。

### 标准协议（短问）

1. 顺序发三条短问：`PONG` → `回复1` → `说ok`。第 1 条算冷启动，第 2、3 条算暖启动。
2. 可以扩展为同频道暖启动连跑约 20 轮短问。每一轮都必须有最终回复；任何一轮只有进度或静默，整套 FAIL。
3. 计时：Slack `ts` 对齐 `chatgptweb/apps/chatgpt-web1/relay.log` 里的 `mention` / `phase` / `phase_done` / `state=ok`。

### 证据位置

- 门禁标准：`chatgptweb/ACCEPTANCE.md`
- 日志：`chatgptweb/apps/chatgpt-web1/relay.log`
- unit：`openab-chatgptweb@chatgpt-web1`
- 报告：`workspace/CHATGPTWEB_ACCEPTANCE_REPORT_<stamp>.md`

## 套件 B：Codex bot 20 轮

用于账号池或 ACP 修复后的性能与稳定性回归。

1. 脚本：`workspace/run_chatgpt_bot_qa_20rounds.py`，用例 TC-01…TC-20 写在脚本的 `CASES` 里（握手、status、读 `POOL_POLICY`、`SERVER-SYNC`、上下文口令、防推诿、排障 DOCTYPE 等）。
2. 同一个消息串串行跑 20 轮。
3. 通过率目标 20/20，硬线 ≥ 18/20。
4. 统计时过滤中间态，包括单独的「…」。
5. 单题超时：短题 300s，读代码题 600s。这比网页门禁的 180s 宽松，因为 Codex 要读盘推理。
6. 短题软门禁（写进报告）：P50 ≤ 120s，P95 ≤ 300s。
7. 报告里 Codex 的耗时单列，不能拿来冒充网页门禁。
8. unit：`openab-chatgpt.service`
9. 报告：`workspace/CHATGPT_BOT_QA_20ROUNDS_REPORT_<stamp>.md`

## 套件 C：架构验收（并发与异常注入）

改过网关、会话池、旁路线程池或记忆写入的 bot 进生产前跑。指标来源见 `../infra-hosts/references/system-architecture.md`。雷神 bot 可用打靶频道 `C0EXAMPLE006`（固定测试串 `1792714873.493829`，见 `rules/BOTS.md`）或新开独立测试串。

1. **64 串并发**：同时发起 64 个独立 Slack 消息串，核对网关调度、槽位分配和系统资源平稳；64 串全部正常回复，没有拒绝。
2. **16 旁路并发**：在同一个消息串里同时触发 16 个旁路请求，16 个 worker 并行处理，每个响应都在 20 秒以内。
3. **记忆并发写**：多个并发任务高频读写同一个线程记忆文件，结束后 SHA-256 完整性核验 100% 通过，没有截断和竞态冲突。
4. **异常注入自愈**：人为注入子线程除零错误、进程挂死、网络超时、429 报错；进程 100% 不崩溃，主循环不挂起，状态 100% 自动收敛（没有残留 `running` 和孤儿锁）。

四项全部通过才算过；报告落盘到 `workspace/`，写每项的实测数据和证据路径。

## 和上线门槛的关系

套件 A、B、C 是专项回归。bot 修改后的上线验收仍然要过 SKILL.md 第 5 节：至少 30 道复杂真实用例，100% PASS。

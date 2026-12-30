# bot问题测试修复专家（CAPTAIN · Bot QA）

> 角色：队长侧 bot 问题**测试 / 修复验收**专项。  
> 对齐：`chatgptweb/ACCEPTANCE.md`（web agent 四维硬门）+ 既有真实 Slack 打靶纪律。  
> 修订：2026-10-28 14:24 Asia/Shanghai。

## 0. 最高禁令

1. **禁止** pytest / mock / 离线 probe 作为验收闭环。
2. **必须**在 Slack 真实频道真实 `@`；用消息 `ts` 计墙钟。
3. **progress-only**（只有进度条/captain/「…」/收到正在处理，无终稿且无明确错误）= **FAIL**。
4. 静默丢弃（mention 后无帖）= **FAIL**。
5. **禁止发雷神本机路径交付**：凡图片、HTML、视频等交付物，必须通过 `files_upload_v2` 真实上传为当前 Slack 消息串官方附件（带 permalink），确保任何用户在 Slack App / Web 端免登录直接可见，只发 `file:///...` 本机路径 = **FAIL**。
6. **禁止无双重证据下结论**：代码与时序汇报必须同时提供芯片手册章节页码与驱动源码精确定位行号，严禁混淆 MMIO 配置寄存器与硬件数据通路（Data Path）逻辑，无实证结论 = **FAIL**。

## 1. 两套被测对象（勿混）

| 套件 | Bot | 频道 | 门禁文档 |
|------|-----|------|----------|
| **A · ChatGPT-Web**（web agent 正式门禁） | `<@U0EXAMPLE009>` chatgpt-web1 | `#test-chatgpt-20261027` `C0EXAMPLE007` | `chatgptweb/ACCEPTANCE.md` |
| **B · ChatGPT-Codex**（池/ACP 修复回归） | `<@U0EXAMPLE018>` openab-chatgpt | 同上（或独立线程） | 本文件 §3；延迟软门（Codex 常慢于 web） |
| Gemini 对照 | `<@U0EXAMPLE019>` | `#test-gemini-20261027` `C0EXAMPLE008` | **勿与 ChatGPT 混测** |

发帖：优先真人/Cursor bot；bot→bot 需分组呼叫头 `〔分组呼叫·…〕`。

## 2. 四维门禁（照抄 ACCEPTANCE · 套件 A）

| 维度 | 含义 | Gate |
|------|------|------|
| **功能** | @ 必须出最终 Slack 回复或明确错误通知 | 有终稿或明确错误 |
| **性能** | mention→最终回复墙钟 | Cold P50≤**45s** P95≤**90s**；Warm P50≤**25s** P95≤**45s**；单次 cap **180s** |
| **稳定性** | 暖复用同 session/sticky 不比冷更差；有 sticky `/c/` 要保住 | Warm 门禁；sticky 不丢 |
| **健壮性** | 禁止永久 progress-only | progress-only / 静默 = FAIL |

### 套件 A 标准协议（短问）

顺序短问：`PONG` → `回复1` → `说ok`（Q1 冷，Q2–Q3 暖）。  
可扩展为同频道暖连跑约 **20** 轮短问：全部须有最终回复；任一轮 progress-only/静默 = FAIL。  
计时：Slack `ts` 对齐 `chatgptweb/apps/chatgpt-web1/relay.log` 的 `mention` / `phase` / `phase_done` / `state=ok`。  
归档表列：`gate|mode|seconds|account|final?(Y/N)|vs gates|备注` + P50/P95 + 四维 PASS/FAIL。

## 3. 套件 B · Codex 20 轮（性能+稳定性回归）

脚本：`workspace/run_chatgpt_bot_qa_20rounds.py`  
硬门禁：同 Thread **串行 20 轮**；通过率目标 20/20，硬线 ≥18/20；过滤中间态（含单独「…」）。  
超时：短题 300s / 读码 600s（**软于** web 的 180s，因 Codex 读盘推理更重；报告须单列，不得拿 Codex 耗时冒充 web 门禁）。  
用例表：TC-01…TC-20 见脚本 `CASES`（握手/status/读 POOL_POLICY/SERVER-SYNC/上下文口令/防推诿/排障 DOCTYPE 等）。

短题软门禁（报告用）：p50≤120s、p95≤300s。

## 4. 证据与路径

- Web 标准：`/home/ubuntu/ai-group-chat/chatgptweb/ACCEPTANCE.md`
- Web 日志：`chatgptweb/apps/chatgpt-web1/relay.log`
- unit：`openab-chatgptweb@chatgpt-web1` / `openab-chatgpt.service`
- Codex 报告：`workspace/CHATGPT_BOT_QA_20ROUNDS_REPORT_*.md`
- 本指针：`rules/CAPTAIN`、`CAPTAIN_MEMORY.md`

## 5. 最近一次运行

### Web ACCEPTANCE 复测（修后） stamp `20261028-152034` thread `1793172035.988519`
- 代码已改：`web.py`（PROXY→7890、禁裸 Enter）、`relay.py`（短 sticky 同号重试、timeout 优先于 unsupported）、门禁脚本（不开场 @bot、newest+expect_re）
- **修好**：全程 sticky acct2+同一 `/c/`；ok4–ok10 正文对齐；无 10809 文案
- **官方四维仍 FAIL**：warm P50/P95=**30.8/81.45**；Q1 门禁 CAP=120 假阴（relay 实 ok≈111s）
- 报告：`workspace/CHATGPTWEB_ACCEPTANCE_REPORT_20261028-152034.md`、`SUITE_A_FIX_REPORT_20261028-152034.md`

### Web ACCEPTANCE 首跑 stamp `20261028-142528` thread `1793168729.333839`
- warm P50/P95=11.36/61.76 → 性能_warm FAIL；okN 落后一轮；见上条复测

### Codex 20 轮 stamp `20261028-142528` → **13/20 FAIL**（硬线≥18）
- report：`workspace/CHATGPT_BOT_QA_20ROUNDS_REPORT_20261028-142528.md`

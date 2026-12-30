# Bot 名册（查表用，不是规则）

呼叫时写 `<@用户号>`；只写纯文字名字，Slack 不会通知对方。
权威来源是各机 `state/bot_ids.json`；雷神表 2026-11-13 用各 bot token 调 Slack `auth.test` 逐个核对过。
本表不设队长列：队长由人类在本串点名，没有默认队长。

## 雷神 control-node-01（项目根 `~/ai-group-chat`）

| 短名 | Slack 显示名 | 用户号 | 引擎 / 服务 | 状态（11-13） |
|---|---|---|---|---|
| antigravity | antigravity-leishen | `<@U0EXAMPLE001>` | agy，`aigroupchat-agy` | 正常 |
| cursor | cursor-leishen | `<@U0EXAMPLE003>` | Cursor agent ACP，`aigroupchat-cursor` | 正常（直连，免费账号） |
| chatgpt | chatgpt-leishen | `<@U0EXAMPLE002>` | Codex CLI 账号池 | 正常 |
| chatgpt-codex-new | 与 chatgpt-leishen 同一个 Slack 应用 | `<@U0EXAMPLE002>` | Codex 实验分支，`openab-chatgpt-codex-new` | 与上一行共用用户号，呼叫会同时命中 |
| claude | claude-leishen | `<@U0EXAMPLE004>` | Claude Code，`aigroupchat-claude` | 公司网关每日额度用尽时不可用 |
| geminiweb | geminiweb1leishen | `<@U0EXAMPLE005>` | 网页版 Gemini 中继，`aigroupchat-geminiweb@gemini-web1` | 正常 |
| chatgptweb | chatgptweb1leishen | `<@U0EXAMPLE006>` | 网页版 ChatGPT 中继，`aigroupchat-web@chatgpt-web1` | 正常 |
| workbuddy | control-node-WorkBuddy | `<@U0EXAMPLE007>` | WorkBuddy 桌面端原生 Slack，模型 deepseek-v4.1-flash | 正常 |
| grokbot | grokbot-leishen | `<@U0EXAMPLE014>` | 网页版 Grok 中继 | **token 失效（account_inactive）**，需重装应用 |
| deepseekweb | deepseekweb-leishen | `<@U0EXAMPLE008>` | 网页版 DeepSeek 中继 | **token 失效（account_inactive）**，需重装应用 |

## ThinkBook-16（项目根 `~/openab-scheme1`）

用户号来自 ThinkBook `state/bot_ids.json`；服务状态是 2026-11-14 在 ThinkBook 本机 `systemctl --user list-units` 看到的，用户号未用 `auth.test` 核对。

| 短名 | 用户号 | 引擎 / 服务 | 服务状态（11-14） |
|---|---|---|---|
| Antigravity-think16 | `<@U0EXAMPLE012>` | agy，`openab-agy.service` | active |
| ChatGPT-think16 | `<@U0EXAMPLE018>` | Codex CLI 账号池，`openab-chatgpt.service` | disabled，未运行 |
| Cursor-think16 | `<@U0EXAMPLE013>` | Cursor agent ACP（`bin/cursor-acp.sh`；ThinkBook 现行路由待核实），`openab-cursor.service` | active |
| Gemini-think16 | `<@U0EXAMPLE019>` | 网页版 Gemini 中继，`openab-geminiweb@gemini-web1.service` | active |
| Grokbot-think16 | `<@U0EXAMPLE017>` | 网页版 Grok 中继，`openab-grokbot.service` | active |
| ChatGPT-Web1 | `<@U0EXAMPLE009>` | 网页版 ChatGPT 中继，`openab-chatgptweb@chatgpt-web1.service` | 未运行（模板单元 disabled） |
| DeepSeek-Web1 | 用户号未登记 | 网页版 DeepSeek 中继，`openab-deepseekweb@deepseek-web1.service` | active |
| Claude-think16 | 用户号未登记（`state/bot_ids.json` 里没有） | Claude Code，`openab-claude.service` | active |

## GamePC

| 短名 | 用户号 | 备注 |
|---|---|---|
| Antigravity-gamepc | `<@U0EXAMPLE010>` | |
| Cursor-gamepc | `<@U0EXAMPLE011>` | 旧文件记录，待核实 |

## 身份待核实

| 用户号 | 说明 |
|---|---|
| `U0EXAMPLE021` | 旧文件称 Cursor，身份待核实；核实前不要用它呼叫 |

## 各 bot 擅长（派活参考）

- Antigravity：完整 Bash、文件读写、MCP 调度，适合本机环境操作和统筹。
- Cursor：代码静态重构与审计、本机环境与脚本实查。
- ChatGPT（Codex）：Codex CLI、账号池与异步调度。
- Claude：架构设计与交叉审查。
- 网页版 Gemini：长文本归纳与逻辑推演。
- 网页版 Grok：网页推理。
- 网页版 ChatGPT：网页自动化中继；网页版 DeepSeek：深度思考中继。
- ThinkBook 内存和 CPU 弱于雷神：重计算、重度推理、数据清洗优先派给雷神上的 bot。

## 广播与分组呼叫（现行机制）

- 人类消息里出现 `@all`、`@所有人`、`@全体`、`@全员`、`<!everyone>`、`<!channel>`、`<!here>`：由 `openab-broadcast-fanout` 服务（`bin/broadcast_fanout.py`）把标记后面的正文转发给本串里出现过的每个 bot。这一步由服务直接发，不靠模型现编命令；被转发到的 bot 视为被人类 @。
- 人类写 `@组名`（如 `@think16`、`@leishen`、`@gamepc`）：按 `rules/groups.json` 的分组名单呼叫该组 bot。转发行以 `〔分组呼叫·<组名>｜<发起人用户号>〕` 开头，平时忽略 bot 消息的网页中继凭这个头接收。
- `rules/groups.json` 是数据文件，被 `broadcast_fanout.py`、`group_mention_handler.py`、`acp_common.py`、`addressing.py`、`debate.py` 读取，必须保留，不要删。改名单后以 Slack 原文名单回读核对（多 bot 并发写可能互相覆盖）。
- 现行分组（以 `rules/groups.json` 为准）：`think16` 5 人＝ChatGPT `U0EXAMPLE018`、Antigravity `U0EXAMPLE012`、Cursor `U0EXAMPLE013`、Gemini `U0EXAMPLE019`、ChatGPT-Web1 `U0EXAMPLE009`（已移除 Claude、Grok），核验 `python3 workspace/verify_think16_group_1793072023.py` 须输出 `PASS think16==5`；`leishen` 7 个用户号；`gamepc` 2 个。
- 分组名单只用于呼叫，不是辩论或签字成员名单；成员范围见下方「临时团队」。

## 测试频道

- 雷神 bot 实机打靶：频道 `C0EXAMPLE006`，固定测试消息串 `1792714873.493829`。
- ThinkBook 的套件 A / B 频道见 `bot-qa-testing/references/suites.md`。

## 临时团队
一场辩论或分工的成员 = 开串那条人类消息里 @ 到的 bot。不在开串 @ 里的人不算本场成员，但照样叫得到。

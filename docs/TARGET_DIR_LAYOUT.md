# 目标目录规划（细化版）

> 工程根：`~/ai-group-chat/`  
> 日期：2026-11-15  
> 配套：`docs/OLD_PATH_SCAN.md`（旧路径引用扫描）、`docs/BOT_DIR_INVENTORY.md`（各 bot 现况）

---

## 关于把 `shared` 改成 `leader` —— 我的建议

**不建议**把整个共用顶层都叫 `leader`。

- `CORE` / 技能 / 入职手册是**全队**用的，不是只有队长用。  
- 顶层叫 `leader` 会让人以为「这里全是队长的」，技能也会被误会成队长专属。

**建议**：

| 名字 | 放什么 |
|---|---|
| `team/`（或继续叫 `shared/`） | 全队共用：宪法、名册、技能、入职 |
| `team/leader/`（或 `team/captain/`） | **只有队长**的记忆与 QA |

你若坚持顶层就叫 `leader`，技能和宪法会语义别扭。下面树按 **`team/` + `team/leader/`** 画；你点名要改成别的词我再改文档。

### 「默认队长名」还要不要？

`rules/CAPTAIN` 现在的作用：某消息串**还没被人类点名队长**时，用这个文件里的默认 bot 名。  
若你规定「必须人类点名才有队长、禁止默认」，可以废除该文件，改成「未点名则本串无队长」。  
**建议**：可删默认文件，但代码里要改「无 CAPTAIN 文件时的行为」——列入迁移项，不静默删。

---

## 拟议总树（含下层细节）

```
~/ai-group-chat/
│
├── team/                              【全队共用正本】
│   ├── constitution/                  # 宪法与名册
│   │   ├── CORE.md                    # 宪法
│   │   ├── TEAM_RULES.md              # 细则长文（逐步迁入 skills）
│   │   ├── BOTS.md                    # Slack 用户号名册
│   │   ├── groups.json                # 组配置
│   │   └── PROTECTED.md               # 禁止乱删清单
│   │
│   ├── leader/                        # ★ 队长目录（只放队长资产）
│   │   ├── CAPTAIN_MEMORY.md          # 队长长期记忆（任命后读）
│   │   └── CAPTAIN_BOT_QA_EXPERT.md   # 队长 QA / 排障手册
│   │   # （可选）DEFAULT_CAPTAIN.txt  # 若保留「未点名时的默认队长」
│   │
│   ├── onboarding/                    # 入职
│   │   └── ONBOARDING_MEMORY.md
│   │
│   └── skills/                        # 技能正本（现 .agents/skills）
│       ├── team-debate-collab/SKILL.md
│       ├── captain-progress/SKILL.md
│       ├── captain-report/SKILL.md
│       ├── account-pools/SKILL.md
│       ├── browser-automation/SKILL.md
│       ├── bot-qa-testing/SKILL.md
│       ├── infra-hosts/SKILL.md
│       ├── code-graph/SKILL.md
│       ├── code-explainer-animation/SKILL.md
│       ├── memory-layout-format/SKILL.md
│       ├── ai-director-storyboard/SKILL.md
│       ├── multi-platform-video/SKILL.md
│       └── …                          # 以目录清单为准
│
├── threads/                           【消息串工作区 · 替代 workspace】
│   ├── memories/
│   │   └── THREAD_<串号>_MEMORY.md    # 见下文「记忆来自谁」
│   ├── ledgers/
│   │   ├── DEBATE_<串号>.md
│   │   └── COLLAB_<串号>.md
│   ├── progress/
│   │   └── PROGRESS_<串号>.json
│   ├── entry/
│   │   └── AGENTS.md ──软链──► team/constitution/CORE.md
│   └── artifacts/                     # 报告/图片等产物
│
├── bots/                              【各 bot 私有 · 并列】
│   ├── antigravity/                   # 现 agy/
│   │   ├── MEMORY.md                  # 该 bot 总记忆（私有）
│   │   ├── config/                    # antigravity.toml、token…
│   │   ├── runtime/
│   │   │   ├── sessions/
│   │   │   ├── homes/                 # 账号隔离 HOME
│   │   │   ├── project-roots/<串号>/  # 每串一个小工程（含 GEMINI.md 投影）
│   │   │   └── app-data/
│   │   └── adapter 相关由 runtime/bin 统一调用
│   │
│   ├── cursor/
│   │   ├── MEMORY.md                  # 现 state/cursor/MEMORY.md
│   │   ├── config/                    # cursor.toml、token
│   │   └── runtime/                   # sessions、ACP 状态
│   │
│   ├── claude/
│   │   ├── MEMORY.md / CLAUDE_MEMORY.md
│   │   ├── config/
│   │   └── runtime/
│   │
│   ├── chatgpt-codex/                 # 现 chatgpt-codex-new/
│   │   ├── MEMORY.md（若有）
│   │   ├── config/
│   │   └── runtime/
│   │       ├── app-data/
│   │       │   ├── AGENTS.md          # 由 CORE【生成】
│   │       │   └── skills/* ──软链──► team/skills/*
│   │       └── project-roots/<串号>/
│   │
│   ├── chatgpt-web/ | gemini-web/ | grok/ | deepseek-web/ | workbuddy/
│   │   └── 同样三段：MEMORY.md + config/ + runtime/
│   └── …
│
├── runtime/                           【程序与主机运行态】
│   ├── bin/                           # 适配器、debate、bot_health、backchannel…
│   ├── state/                         # busy、captains.json、progress…
│   └── logs/
│
├── backups/
└── docs/
```

---

## `threads/memories` 里的记忆来自谁？

**来自本消息串里参与过的所有 bot（以及人类相关结论的记录）**，不是某一个 bot 私有。

| 层级 | 文件 | 谁写 | 谁读 |
|---|---|---|---|
| 消息串共享 | `threads/memories/THREAD_<ts>_MEMORY.md` | 本串主路/旁路各 bot 都可追加；队长也会写 | 本串所有 bot 共享同一份 |
| Bot 总记忆 | `bots/<名>/MEMORY.md` | `memory_sync.py` 从各 THREAD 提炼进 AUTO 区；bot 也可手写非 AUTO 区 | 主要该 bot 自己用 |
| 队长共用 | `team/leader/CAPTAIN_MEMORY.md` | 队长/教学写入 | 被点名的队长读 |

一句话：`THREAD_*` = **这个串的公共黑板**；`bots/*/MEMORY.md` = **这个 bot 的个人笔记本**（从黑板提炼）。

---

## 技能目录（`team/skills/`）里有什么

每个子目录一个技能，核心是 `SKILL.md`（触发词、步骤、禁令）。  
现行列表见 `docs/BOT_DIR_INVENTORY.md` 末节；引擎侧用**软链**指过来（WorkBuddy / Codex 等），不在引擎目录维护正本。

---

## 旧路径扫描（第一点）

已跑全盘扫描（代码 + 记忆/台账等文本）：

- 报告：`docs/OLD_PATH_SCAN.md`
- 内容：按 `rules/`、`workspace/`、`agy/`、`chatgpt-codex-new`、`.agents/skills` 等分类的命中数、代码样本、文件清单

**尚未批量改路径**——等目录名拍板后再改，避免改两遍。

---

## 下一步需要你拍板

1. 顶层共用叫 `team/` 还是你坚持 `leader/`？  
2. 是否废除「默认队长名」文件？  
3. 拍板后：按 `OLD_PATH_SCAN.md` 批量改代码与记忆中的旧路径，并做兼容软链。

> **逐文件审核树**：`docs/LAYOUT_AUDIT_TREE.md`


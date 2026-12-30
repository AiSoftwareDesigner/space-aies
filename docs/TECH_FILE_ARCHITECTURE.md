# AI Group Chat — 文件与共享架构（盘点权威稿）

> **工程根（雷神）**：`~/ai-group-chat/`  
> **成文 / 修订**：2026-11-15（加人话版树状图与软链标注）


> **目录拟更名（队长目录 / threads / bots 并列）详见**：`docs/TARGET_DIR_LAYOUT.md`

---

## 人话版（先看这张）

### workspace 是什么？

`workspace/` = **干活工作台**：各消息串的记忆、辩论台账、进度条、以及很多任务产物都扔在这里。  
它**不是**「规则仓库」。规则正本在 `rules/`。

里面有一个特殊文件：

```
workspace/AGENTS.md  ——软链——►  rules/CORE.md
```

意思：Cursor 等引擎习惯读工作区里的 `AGENTS.md`；我们不复制一份宪法，而是做一个**快捷方式**，打开 `AGENTS.md` 等于打开 `rules/CORE.md`。

### 「软链」是谁链到谁？（本机实况）

软链 = 快捷方式。左边是「引擎去找的名字」，右边是「真正的文件」。

```
【宪法】
  workspace/AGENTS.md
       └─软链─►  rules/CORE.md          ← 真正只改这一份

【技能】（例子，其它技能同理）
  ~/.workbuddy-ai/skills/team-debate-collab
       └─软链─►  .agents/skills/team-debate-collab

  chatgpt-codex-new/app-data/skills/team-debate-collab
       └─软链─►  .agents/skills/team-debate-collab

  （权威技能正文只在 .agents/skills/ 里）

【队长记忆】——没有软链
  点名当队长后，提醒去直接读：
    rules/CAPTAIN_MEMORY.md
    rules/CAPTAIN_BOT_QA_EXPERT.md
  （全队共用同一路径，不是每个 bot 目录里再链一条）
```

### 带标注的总树状图

```
~/ai-group-chat/                         【工程根：整套系统装在这里】
│
├── rules/                               【① 共用正本：改规则只改这里】
│   ├── CORE.md                          ← 宪法正本 ★全 bot 共用
│   ├── TEAM_RULES.md                    ← 细则长文
│   ├── BOTS.md                          ← 谁是哪个 Slack 号
│   ├── CAPTAIN                          ← 默认队长名
│   ├── CAPTAIN_MEMORY.md                ← 队长记忆正本 ★共用（不是软链出去的）
│   ├── CAPTAIN_BOT_QA_EXPERT.md         ← 队长 QA 手册 ★共用
│   ├── ONBOARDING_MEMORY.md             ← 入职手册正本 ★共用
│   ├── groups.json / PROTECTED.md       ← 组配置 / 禁止乱删清单
│   └── *_SKILL.md                       ← 旧技能单文件（遗留；现行看 .agents/skills）
│
├── .agents/skills/<技能名>/             【① 技能正本】
│   └── SKILL.md                         ← 辩论/进度/账号池等流程手册
│
├── workspace/                           【② 工作台：消息串干活的地方】
│   ├── AGENTS.md  ──软链──► rules/CORE.md     ← 标注：快捷方式，不是第二份宪法
│   ├── THREAD_<串号>_MEMORY.md  ×75           ← 每个 Slack 消息串一份记忆
│   ├── DEBATE_<串号>.md / COLLAB_*.md         ← 辩论台账 / 分工台账
│   ├── PROGRESS_*.json                        ← 进度条数据
│   └── （大量任务产物、报告、图片…）            ← 标注：工作垃圾/产物区，不是规则区
│
├── agy/  chatgpt/  claude/  …           【③ 各 bot 私有目录】
│   ├── MEMORY.md（或 CHATGPT_MEMORY.md 等）   ← 该 bot 自己的总记忆
│   ├── *.token / *.toml / sessions            ← 登录与配置（私有）
│   ├── project-roots/<串号>/                  ← 某些引擎按「串」开的小工程
│   │     └── GEMINI.md / AGENTS.md            ← 标注：适配器生成的投影，不是正本
│   └── …
│
├── chatgpt-codex-new/app-data/
│   ├── AGENTS.md                              ← 标注：从 CORE.md【生成】的副本给 Codex 读
│   └── skills/<名> ──软链──► .agents/skills/<名>
│
├── bin/  state/  logs/  backups/  docs/ 【④ 程序、状态、备份、文档】
│
└── （机器上另有）
    ~/.workbuddy-ai/skills/<名> ──软链──► .agents/skills/<名>
    ~/WorkBuddy AI/Claw/CODEBUDDY.md           ← 标注：WorkBuddy 读的指导文件（内容对齐 CORE，目前是普通文件）
```

### 一张图看懂「共用怎么到 bot」

```
          rules/CORE.md  ←──── 唯一宪法正本
               │
     ┌─────────┼──────────────────┐
     │软链      │生成               │注入/提醒读路径
     ▼         ▼                  ▼
 workspace/  Codex            slim_rules 每轮几行
 AGENTS.md   app-data/        + 队长去读 CAPTAIN_MEMORY.md
             AGENTS.md

          .agents/skills/  ←──── 唯一技能正本
               │
        ┌──────┴──────┐
        │软链          │软链
        ▼             ▼
   WorkBuddy       Codex
   ~/.workbuddy-ai  app-data/skills
   /skills
```

---

## 0. 先回答：每个 bot 怎么接到「共用规则」？

**不是**「每个 bot 目录里都有一整套规则副本」。  
**是**「权威只在工程根存一份」，各引擎用三种方式接到：

| 方式 | 含义 | 典型 |
|---|---|---|
| **软链（symlink）** | 引擎原生读固定文件名，链到权威 | `workspace/AGENTS.md` → `rules/CORE.md`；`~/.workbuddy-ai/skills/*` → `.agents/skills/*` |
| **生成（generate）** | 启动/同步时把权威写成引擎要的文件 | Codex：`chatgpt-codex-new/app-data/AGENTS.md` 由 `rules/CORE.md` 生成；AGY：每个消息串 `project-roots/<ts>/GEMINI.md` 由适配器写出 |
| **注入（inject）** | 适配器每轮把短文本塞进 prompt | `acp_common.slim_rules()`：本串身份行、进度、记忆摘要；队长任命时提醒去读 `rules/CAPTAIN_MEMORY.md` |

队长记忆 **不是** 软链进每个 bot 家目录的。  
队长被点名后，适配器/`captains.py` **提醒**去读：

- `rules/CAPTAIN_MEMORY.md`
- `rules/CAPTAIN_BOT_QA_EXPERT.md`

（绝对路径，全队共用同一份。）

---

## 1. 按「共享关系」看的结构树（请用这张，不要用「目录名=层级」）

旧盘点把 `rules/` 叫「规则层」不合适：里面混了宪法、队长记忆、组数据、旧技能单文件。  
下面按 **职责 + 分发方式** 重画：

```
~/ai-group-chat/                          【工程根 = 唯一仓库】
│
├── ① 全队共用权威（只改这里；禁止在 bot 目录另存「正本」）
│   │
│   ├── rules/CORE.md                     宪法（全 bot 常驻）
│   ├── rules/TEAM_RULES.md               细则长文（技能化前的完整版；部分路径仍引用）
│   ├── rules/BOTS.md                     名册 / Slack 用户号
│   ├── rules/CAPTAIN                     默认队长名（无点名时）
│   ├── rules/groups.json                 组配置（脚本读）
│   ├── rules/PROTECTED.md                永久保留清单
│   │
│   ├── rules/CAPTAIN_MEMORY.md           ★队长记忆（全队共用一份；任命时读）
│   ├── rules/CAPTAIN_BOT_QA_EXPERT.md    ★队长 QA 手册（同上）
│   ├── rules/ONBOARDING_MEMORY.md        ★入职/员工手册权威
│   │
│   └── .agents/skills/<name>/SKILL.md    ★技能正文权威（命中触发词才加载）
│
├── ② 分发触点（不是第二份权威；只是「怎么接到 ①」）
│   │
│   ├── workspace/AGENTS.md  ──symlink──► rules/CORE.md
│   │         ↑ Cursor / 部分引擎在 workspace 下自动读 AGENTS.md
│   │
│   ├── ~/.workbuddy-ai/skills/<name>  ──symlink──► .agents/skills/<name>
│   ├── chatgpt-codex-new/app-data/skills/<name>  ──symlink──► .agents/skills/<name>
│   ├── chatgpt-codex-new/app-data/AGENTS.md      ← 由 CORE.md 生成（非软链）
│   │
│   ├── agy/project-roots/<thread_ts>/GEMINI.md   ← 适配器每轮/同步写出（含宪法摘要+本串记忆）
│   ├── chatgpt-codex-new/project-roots/<ts>/AGENTS.md  ← 串级投影（短，非权威）
│   │
│   ├── ~/WorkBuddy AI/Claw/CODEBUDDY.md  ← 目前是「CORE 内容 + WorkBuddy 专属」的落地文件
│   │                                       （应用层当 project_guidance；改规则后需对齐）
│   │
│   └── 适配器注入（无文件软链）
│         bin/acp_common.slim_rules() / core_rules()
│         bin/captains.py 任命提醒读 CAPTAIN_* 
│
├── ③ Bot 私有（每 bot 一份；不软链给别人）
│   ├── agy/MEMORY.md
│   ├── chatgpt/CHATGPT_MEMORY.md
│   ├── claude/CLAUDE_MEMORY.md
│   ├── state/cursor/MEMORY.md
│   ├── chatgptweb|geminiweb|grokbot|deepseekweb|workbuddy/MEMORY.md
│   ├── <bot>/*.token / *.toml / sessions / homes / app-data …
│   └── 由 bin/memory_sync.py 把 THREAD 记忆提炼进各 MEMORY.md 的 AUTO-EXTRACT 区
│
├── ④ 消息串私有（按 thread_ts；主路+旁路共享同一文件）
│   ├── workspace/THREAD_<ts整数>_MEMORY.md
│   ├── workspace/DEBATE_<ts>.md
│   ├── workspace/COLLAB_<ts>.md
│   └── workspace/PROGRESS_<ts>.json + state/progress/…
│
├── ⑤ 运行时 / 工具（不参与「规则共享」叙事）
│   ├── bin/          适配器、辩论、健康探针、backchannel…
│   ├── state/        busy / captains / progress / 各 bot 运行态
│   ├── logs/
│   ├── backups/      ★清理包永久保留（PROTECTED）
│   └── docs/         本文件等技术文档
│
└── ⑥ 过渡与双份（盘点待裁；不是权威）
    ├── rules-next/                 新体系草稿（评审/安装脚本；现行仍以 rules/ 为准）
    ├── rules/*_SKILL.md            旧「单文件技能」入口（与 .agents/skills 可能双份）
    ├── workspace/rules/            旧快照拷贝（11-03），不是软链
    ├── chatgpt/memory_pack/        已废弃路径回潮残留
    └── ~/.codebuddy/memories/…     引擎侧拷贝（≠权威时勿当正本）
```

---

## 2. 各 Bot「接到共用内容」对照表

| Bot | 宪法 CORE | 技能 skills | 队长记忆 | 本串记忆 |
|---|---|---|---|---|
| **Cursor** | **一串一 project**：`bots/cursor/project-roots/<ts>/`（AGENTS.md→CORE）；prompt slim；见 `docs/CURSOR_PROJECT_SESSION.md` | 引擎技能目录 / 工作区技能（安装时链到 `.agents/skills`） | 任命后按路径读 `rules/CAPTAIN_*` | `workspace/THREAD_*`（新会话 slim 注入摘要） |
| **Antigravity** | 写入/维护 `agy/project-roots/<ts>/GEMINI.md` | 项目内能力 + 团队技能约定 | 同上（路径读） | 写入 GEMINI.md + THREAD 文件 |
| **ChatGPT-Codex-new** | `app-data/AGENTS.md` 由 CORE **生成**；账号 CODEX_HOME 链到共享 | `app-data/skills/*` **软链** → `.agents/skills` | 路径读 | THREAD + slim |
| **Claude** | `slim_rules(with_core)` / 系统指令带宪法 | `.agents/skills`（Claude skills 链或触发加载） | 路径读 | THREAD + slim |
| **WorkBuddy** | `Claw/CODEBUDDY.md`（落地文件，内容对齐 CORE+专属） | `~/.workbuddy-ai/skills/*` **软链** → `.agents/skills` | 路径读 | `Claw/threads/<频道>_<ts>/THREAD_MEMORY.md` + 工程 THREAD |
| **网页中继**（Gemini/ChatGPT web 等） | 不每轮灌全文；员工手册按账号导入一次 | 不适用同一套 skills 链 | 少用 | 中继侧会话 + 工程 THREAD（队长侧） |

要点：**共用 = 权威一份 +（软链 | 生成 | 注入）**；不是每个 bot 目录复制一套 `rules/`。

---

## 3. 记忆分层（和「规则目录」分开看）

```
                    ┌─────────────────────────────┐
                    │  rules/CAPTAIN_MEMORY.md     │  全队队长共用
                    │  rules/ONBOARDING_MEMORY.md  │  全队入职共用
                    └──────────────┬──────────────┘
                                   │ 任命/入职时读
                                   ▼
┌──────────────┐    memory_sync     ┌──────────────────────────┐
│ THREAD_*_    │ ────────────────► │ <bot>/MEMORY.md          │
│ MEMORY.md    │   提炼 AUTO 区     │ （bot 总记忆，私有）       │
│ （串内共享）  │                    └──────────────────────────┘
└──────────────┘
```

- **不要**把 `CAPTAIN_MEMORY.md` 理解成「规则层附属说明」——它是 **共用记忆资产**，只是物理放在 `rules/` 方便全员同一路径。  
- **目录规划债**：`rules/` 一名多用（宪法 + 共用记忆 + 组数据 + 旧技能 md）。长期应收束为例如 `rules/`（宪法/名册）+ `memory/shared/`（队长/入职），但 **未迁移前以本文件路径为准，禁止私自搬家**。

---

## 4. 软链 / 生成 实况清单（雷神抽查 2026-11-15）

| 路径 | 类型 | 指向 / 来源 |
|---|---|---|
| `workspace/AGENTS.md` | symlink | `../rules/CORE.md` |
| `~/.workbuddy-ai/skills/<技能>` | symlink | `~/ai-group-chat/.agents/skills/<技能>` |
| `chatgpt-codex-new/app-data/skills/<技能>` | symlink | 同上 |
| `chatgpt-codex-new/app-data/AGENTS.md` | 生成文件 | `sync_codex_rules()` ← `rules/CORE.md` |
| `agy/project-roots/<ts>/GEMINI.md` | 生成文件 | `agy/app_runtime.py` |
| `WorkBuddy AI/Claw/CODEBUDDY.md` | 普通文件 | 内容对齐 CORE（+专属段）；**当前不是 symlink** |

---

## 5. 与旧「A/B/C/D 目录树」的对应（纠偏）

| 旧说法 | 问题 | 正确理解 |
|---|---|---|
| A 规则层 = `rules/` | 把队长记忆、groups、旧技能 md 都叫「规则」 | 拆成：宪法/名册、**共用记忆**、组数据、遗留技能文件 |
| B 技能层 = `.agents/skills` | 对 | 权威技能正文；其它位置应是软链 |
| C Bot MEMORY | 对 | 私有；由 sync 从 THREAD 提炼 |
| D workspace THREAD | 对 | 串私有、串内共享 |
| 「每个 bot 有个链接到队长规则」 | 易误解成 bot 家目录里有 CAPTAIN 软链 | 实际是：**共用路径** + 任命时 **提醒去读**；宪法才是 AGENTS/GEMINI/CODEBUDDY 那条链 |

---

## 6. 维护铁律

1. **改宪法**：只改 `rules/CORE.md`，然后确认 Cursor 软链仍有效；跑 Codex `sync_codex_rules`；WorkBuddy 的 `CODEBUDDY.md` 若未改成软链，要同步内容。  
2. **改技能**：只改 `.agents/skills/<name>/`；各引擎 skills 目录应是软链，不要在链目标外再复制一份正本。  
3. **改队长记忆**：只改 `rules/CAPTAIN_MEMORY.md`（PROTECTED）。  
4. **清理**：只删已证明无读者且内容被权威覆盖的副本；先打包进 `backups/`；不确定先问管理员（见 `rules/PROTECTED.md`）。  
5. **禁止**：在 `agy/homes`、`project-roots`、`.codebuddy/memories` 里维护「另一份正本规则」。

---

## 7. 相关文件

| 文件 | 内容 |
|---|---|
| `docs/TECH_FILE_ARCHITECTURE.md` | 本文件（文件/共享架构） |
| `rules/SYSTEM_ARCHITECTURE.md` | 并发 64/16、记忆总线、自愈指标 |
| `rules/PROTECTED.md` | 禁止删除清单 |
| `rules-next/README.md` | 新规则体系启用说明（草稿态） |
| `bin/acp_common.py` | `core_rules` / `slim_rules` |
| `bin/memory_sync.py` | THREAD → bot MEMORY 提炼 |
| `bin/captains.py` | 任命后读队长记忆提醒 |

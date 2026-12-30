# 永久保留清单（管理员 2026-11-14 定：宝贵记忆与资产，禁止删除、禁止移走、禁止清空）

任何清理、瘦身、迁移、去重都不得删除下列文件或目录。不确定是否在清单内：先问管理员。
其他文件要删：必须是逐字节相同或每一行都在现存文件里的复制品；或经逐条核对新版已完整覆盖、没有程序读取、且管理员对该文件逐个点头。删前打包备份。

- rules/CAPTAIN_BOT_QA_EXPERT.md
- rules/CAPTAIN_MEMORY.md（队长记忆）
- rules/ONBOARDING_MEMORY.md
- rules/CAPTAIN
- rules/groups.json（数据文件，5 个脚本在读）
- 各 bot 总记忆：agy/MEMORY.md、chatgpt/CHATGPT_MEMORY.md、claude/CLAUDE_MEMORY.md、state/cursor/MEMORY.md、chatgptweb/MEMORY.md、geminiweb/MEMORY.md、grokbot/MEMORY.md、deepseekweb/MEMORY.md、workbuddy/MEMORY.md
- workspace/THREAD_*_MEMORY.md（每个消息串的记忆）
- ~/WorkBuddy AI/Claw/.workbuddy-ai/memory/MEMORY.md 及 MEMORY.md.bak-pre-agy-import（WorkBuddy 导入前的原始记忆）
- backups/ 下的所有备份包


## 2026-11-15 布局迁移后权威路径

- 红线：`team/constitution/RED_LAW.md`（旧名 CORE）
- 默认队长：`team/constitution/DEFAULT_CAPTAIN`（`antigravity`）
- 名册/分组：`team/constitution/BOTS.md`、`groups.json`
- 队长记忆 / QA：`team/CAPTAIN_MEMORY.md`、`team/CAPTAIN_BOT_QA_EXPERT.md`
- 入职：`team/onboarding/ONBOARDING_MEMORY.md`
- 技能：`team/skills/`
- 消息串：`threads/{memories,ledgers,progress,artifacts}/`
- Bot：`bots/<名>/`
- 运行时：`runtime/{bin,state,logs}/`

旧路径 `rules/*`、`workspace/THREAD_*`、`agy/` 等多为软链兼容，禁止删软链目标。

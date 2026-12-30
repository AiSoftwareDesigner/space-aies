# 目录架构审核树（拟议路径 ← 现有文件）

> 用途：你从**顶层往下**审每一个现有文件该落在哪、是否合理。
> 标记：`← 现:` 当前真实路径；`【待定】` 需你拍板；`【建议】` 我的归类建议。
> **尚未搬家。**

---

```
~/ai-group-chat/
│
├── team/                                    【全队共用正本】
│   ├── constitution/                        # 宪法与名册
│   │   ├── CORE.md
│   │   │     ← 现: rules/CORE.md
│   │   │     【宪法正本】
│   │   ├── TEAM_RULES.md
│   │   │     ← 现: rules/TEAM_RULES.md
│   │   │     【细则长文】
│   │   ├── BOTS.md
│   │   │     ← 现: rules/BOTS.md
│   │   │     【名册】
│   │   ├── groups.json
│   │   │     ← 现: rules/groups.json
│   │   │     【组配置】
│   │   ├── PROTECTED.md
│   │   │     ← 现: rules/PROTECTED.md
│   │   │     【保护清单】
│   │   └── （SYSTEM_ARCHITECTURE.md → 建议进 docs/，见下）
│   │         ← 现: rules/SYSTEM_ARCHITECTURE.md
│   │
│   ├── leader/                              # ★ 队长目录
│   │   ├── CAPTAIN_MEMORY.md
│   │   │     ← 现: rules/CAPTAIN_MEMORY.md
│   │   ├── CAPTAIN_BOT_QA_EXPERT.md
│   │   │     ← 现: rules/CAPTAIN_BOT_QA_EXPERT.md
│   │   └── DEFAULT_CAPTAIN（可选）
│   │         ← 现: rules/CAPTAIN
│   │         【待定】保留默认队长 / 废除
│   │
│   ├── onboarding/
│   │   └── ONBOARDING_MEMORY.md
│   │         ← 现: rules/ONBOARDING_MEMORY.md
│   │
│   ├── _from_rules_pending/                 # 现仍在 rules/、待你归类
│   │   ├── AI_DIRECTOR_STORYBOARD_SKILL.md
│   │   │     ← 现: rules/AI_DIRECTOR_STORYBOARD_SKILL.md
│   │   │     【待定】并入 team/skills 对应目录 / 或删除（与 .agents 双份）
│   │   ├── CAPTAIN_MEMORY.md.bak-keepalive-20261028
│   │   │     ← 现: rules/CAPTAIN_MEMORY.md.bak-keepalive-20261028
│   │   │     【待定】进 backups/legacy-rules / 或删除
│   │   ├── CODE_EXPLAINER_STRIP_VIDEO_SKILL.md
│   │   │     ← 现: rules/CODE_EXPLAINER_STRIP_VIDEO_SKILL.md
│   │   │     【待定】并入 team/skills 对应目录 / 或删除（与 .agents 双份）
│   │   ├── CODE_GRAPH_SKILL.md
│   │   │     ← 现: rules/CODE_GRAPH_SKILL.md
│   │   │     【待定】并入 team/skills 对应目录 / 或删除（与 .agents 双份）
│   │   ├── CODE_TO_ANIMATION_VIDEO_SKILL.md
│   │   │     ← 现: rules/CODE_TO_ANIMATION_VIDEO_SKILL.md
│   │   │     【待定】并入 team/skills 对应目录 / 或删除（与 .agents 双份）
│   │   ├── groups.json.bak-20261020214029
│   │   │     ← 现: rules/groups.json.bak-20261020214029
│   │   │     【待定】进 backups/legacy-rules / 或删除
│   │   ├── groups.json.bak-20261027113734
│   │   │     ← 现: rules/groups.json.bak-20261027113734
│   │   │     【待定】进 backups/legacy-rules / 或删除
│   │   ├── MULTI_PLATFORM_VIDEO_GENERATION_SKILL.md
│   │   │     ← 现: rules/MULTI_PLATFORM_VIDEO_GENERATION_SKILL.md
│   │   │     【待定】并入 team/skills 对应目录 / 或删除（与 .agents 双份）
│   │   ├── TEAM_DEBATE_COLLAB_SKILL.md
│   │   │     ← 现: rules/TEAM_DEBATE_COLLAB_SKILL.md
│   │   │     【待定】并入 team/skills 对应目录 / 或删除（与 .agents 双份）
│   │   ├── TEAM_DEBATE_COLLAB_SKILL.md.bak-20261110-1700
│   │   │     ← 现: rules/TEAM_DEBATE_COLLAB_SKILL.md.bak-20261110-1700
│   │   │     【待定】并入 team/skills 对应目录 / 或删除（与 .agents 双份）
│   │   ├── TEAM_RULES.md.bak-20261017-1412
│   │   │     ← 现: rules/TEAM_RULES.md.bak-20261017-1412
│   │   │     【待定】进 backups/legacy-rules / 或删除
│   │   ├── TEAM_RULES.md.bak-20261017-2045
│   │   │     ← 现: rules/TEAM_RULES.md.bak-20261017-2045
│   │   │     【待定】进 backups/legacy-rules / 或删除
│   │   ├── TEAM_RULES.md.bak-p3-handoff-20261027-164715
│   │   │     ← 现: rules/TEAM_RULES.md.bak-p3-handoff-20261027-164715
│   │   │     【待定】进 backups/legacy-rules / 或删除
│   │   ├── VIDEO_ANALYSIS_SKILL.md
│   │   │     ← 现: rules/VIDEO_ANALYSIS_SKILL.md
│   │   │     【待定】并入 team/skills 对应目录 / 或删除（与 .agents 双份）
│   │
│   └── skills/                              # 技能正本 ← 现 .agents/skills/
│       ├── account-pools/
│       │     ← 现: .agents/skills/account-pools/
│       │     【SKILL.md=有】
│       ├── ai-director-storyboard/
│       │     ← 现: .agents/skills/ai-director-storyboard/
│       │     【SKILL.md=有】
│       ├── bot-qa-testing/
│       │     ← 现: .agents/skills/bot-qa-testing/
│       │     【SKILL.md=有】
│       ├── browser-automation/
│       │     ← 现: .agents/skills/browser-automation/
│       │     【SKILL.md=有】
│       ├── captain-progress/
│       │     ← 现: .agents/skills/captain-progress/
│       │     【SKILL.md=有】
│       ├── captain-report/
│       │     ← 现: .agents/skills/captain-report/
│       │     【SKILL.md=有】
│       ├── code-explainer-animation/
│       │     ← 现: .agents/skills/code-explainer-animation/
│       │     【SKILL.md=有】
│       ├── code-explainer-strip-video/
│       │     ← 现: .agents/skills/code-explainer-strip-video/
│       │     【SKILL.md=有】
│       ├── code-graph/
│       │     ← 现: .agents/skills/code-graph/
│       │     【SKILL.md=有】
│       ├── code-to-animation-video/
│       │     ← 现: .agents/skills/code-to-animation-video/
│       │     【SKILL.md=有】
│       ├── infra-hosts/
│       │     ← 现: .agents/skills/infra-hosts/
│       │     【SKILL.md=有】
│       ├── memory-layout-format/
│       │     ← 现: .agents/skills/memory-layout-format/
│       │     【SKILL.md=有】
│       ├── multi-platform-video/
│       │     ← 现: .agents/skills/multi-platform-video/
│       │     【SKILL.md=有】
│       └── team-debate-collab/
│       │     ← 现: .agents/skills/team-debate-collab/
│       │     【SKILL.md=有】
│
├── threads/                                 【消息串工作区 ← 现 workspace/】
│   ├── entry/
│   │   └── AGENTS.md ──软链──► team/constitution/CORE.md
│   │         ← 现: workspace/AGENTS.md → rules/CORE.md
│   ├── memories/
│   │   └── THREAD_<串号>_MEMORY.md        ×75
│   │         ← 现: workspace/THREAD_*_MEMORY.md
│   │         【本串所有 bot 共用黑板】
│   ├── ledgers/
│   │   ├── DEBATE_*.md                     ×84
│   │   └── COLLAB_*.md                     ×12
│   │         ← 现: workspace/DEBATE_* / COLLAB_*
│   ├── progress/
│   │   └── PROGRESS_*.json                 ×134
│   │         ← 现: workspace/PROGRESS_*
│   ├── legacy-snapshot/rules/             【建议：迁 backups 或删除】
│   │   ├── CAPTAIN
│   │   │     ← 现: workspace/rules/CAPTAIN
│   │   ├── CAPTAIN_MEMORY.md
│   │   │     ← 现: workspace/rules/CAPTAIN_MEMORY.md
│   │   ├── ONBOARDING_MEMORY.md
│   │   │     ← 现: workspace/rules/ONBOARDING_MEMORY.md
│   │   ├── TEAM_RULES.md
│   │   │     ← 现: workspace/rules/TEAM_RULES.md
│   │   ├── groups.json
│   │   │     ← 现: workspace/rules/groups.json
│   └── artifacts/                           【产物/杂项】
│         ← 现: workspace/ 下其余顶层项约 ×1281
│         【报告、脚本、图片、临时文件——按串归档或进 backups】
│
├── bots/                                    【各 bot 私有并列】
│   ├── antigravity/
│   │     ← 现: agy/
│   │   ├── MEMORY.md（或等价）
│   │   │     ← 现: agy/MEMORY.md
│   │   │     ← 现: agy/memory.py
│   │   ├── config/
│   │   │   ├── config.json
│   │   │   │     ← 现: agy/config.json
│   │   └── runtime/
│   │       ├── app-data/
│   │       │     ← 现: agy/app-data/
│   │       ├── homes/
│   │       │     ← 现: agy/homes/
│   │       ├── project-roots/
│   │       │     ← 现: agy/project-roots/
│   │       ├── state/
│   │       │     ← 现: agy/state/
│   │   └── （尚未归类的现有项）【待定】
│   │       ├── __pycache__/
│   │       │     ← 现: agy/__pycache__/
│   │       ├── accounts.py
│   │       │     ← 现: agy/accounts.py
│   │       ├── accounts.py.bak-keepalive-20261028
│   │       │     ← 现: agy/accounts.py.bak-keepalive-20261028
│   │       ├── add-account-bg.sh
│   │       │     ← 现: agy/add-account-bg.sh
│   │       ├── add-account-remote.sh
│   │       │     ← 现: agy/add-account-remote.sh
│   │       ├── add-account.sh
│   │       │     ← 现: agy/add-account.sh
│   │       ├── agy-login.sh
│   │       │     ← 现: agy/agy-login.sh
│   │       ├── agy-login.sh.bak-20261026
│   │       │     ← 现: agy/agy-login.sh.bak-20261026
│   │       ├── agy_donut_profiles/
│   │       │     ← 现: agy/agy_donut_profiles/
│   │       ├── antigravity-add-account.desktop
│   │       │     ← 现: agy/antigravity-add-account.desktop
│   │       ├── app_runtime.py
│   │       │     ← 现: agy/app_runtime.py
│   │       ├── auto_add_account.py
│   │       │     ← 现: agy/auto_add_account.py
│   │       ├── auto_agy_login.py
│   │       │     ← 现: agy/auto_agy_login.py
│   │       ├── auto_agy_login.py.bak-20261026
│   │       │     ← 现: agy/auto_agy_login.py.bak-20261026
│   │       ├── auto_agy_login.py.bak-20261026-125555
│   │       │     ← 现: agy/auto_agy_login.py.bak-20261026-125555
│   │       ├── bin/
│   │       │     ← 现: agy/bin/
│   │       ├── chrome-profiles/
│   │       │     ← 现: agy/chrome-profiles/
│   │       ├── chrome_profile.py
│   │       │     ← 现: agy/chrome_profile.py
│   │       ├── chrome_profile.py.bak-20261026
│   │       │     ← 现: agy/chrome_profile.py.bak-20261026
│   │       ├── config.json.bak-20261027_155021
│   │       │     ← 现: agy/config.json.bak-20261027_155021
│   │       ├── config.json.bak-acct15-20261105_183505
│   │       │     ← 现: agy/config.json.bak-acct15-20261105_183505
│   │       ├── config.json.bak-del-invalid-20261103_142953
│   │       │     ← 现: agy/config.json.bak-del-invalid-20261103_142953
│   │       ├── enroll_acct15_once.py
│   │       │     ← 现: agy/enroll_acct15_once.py
│   │       ├── ensure_login_proxies.sh
│   │       │     ← 现: agy/ensure_login_proxies.sh
│   │       ├── ensure_login_proxies.sh.bak-iproyal-20261027-153317
│   │       │     ← 现: agy/ensure_login_proxies.sh.bak-iproyal-20261027-153317
│   │       ├── ensure_login_proxies.sh.bak-launcher-20261027-1614
│   │       │     ← 现: agy/ensure_login_proxies.sh.bak-launcher-20261027-1614
│   │       ├── login_pty.py
│   │       │     ← 现: agy/login_pty.py
│   │       ├── login_pty.py.bak-20261017-1852
│   │       │     ← 现: agy/login_pty.py.bak-20261017-1852
│   │       ├── login_pty.py.bak-20261026
│   │       │     ← 现: agy/login_pty.py.bak-20261026
│   │       ├── model_policy.py
│   │       │     ← 现: agy/model_policy.py
│   │       └── … +24
│   ├── chatgpt-codex/
│   │     ← 现: chatgpt-codex-new/
│   │   ├── MEMORY.md（或等价）
│   │   │     ← 现: chatgpt-codex-new/memory.py
│   │   ├── config/
│   │   │   ├── config.json
│   │   │   │     ← 现: chatgpt-codex-new/config.json
│   │   └── runtime/
│   │       ├── app-data/
│   │       │     ← 现: chatgpt-codex-new/app-data/
│   │       ├── entries/
│   │       │     ← 现: chatgpt-codex-new/entries/
│   │       ├── homes/
│   │       │     ← 现: chatgpt-codex-new/homes/
│   │       ├── project-roots/
│   │       │     ← 现: chatgpt-codex-new/project-roots/
│   │       ├── state/
│   │       │     ← 现: chatgpt-codex-new/state/
│   │   └── （尚未归类的现有项）【待定】
│   │       ├── __pycache__/
│   │       │     ← 现: chatgpt-codex-new/__pycache__/
│   │       ├── accounts.py
│   │       │     ← 现: chatgpt-codex-new/accounts.py
│   │       ├── app_runtime.py
│   │       │     ← 现: chatgpt-codex-new/app_runtime.py
│   │       ├── app_runtime.py.bak-rules-20261114-215719
│   │       │     ← 现: chatgpt-codex-new/app_runtime.py.bak-rules-20261114-215719
│   │       ├── bin/
│   │       │     ← 现: chatgpt-codex-new/bin/
│   │       ├── chrome-profiles/
│   │       │     ← 现: chatgpt-codex-new/chrome-profiles/
│   │       ├── config.json.bak-dead-20261114121314
│   │       │     ← 现: chatgpt-codex-new/config.json.bak-dead-20261114121314
│   │       ├── config.json.bak-dead-acct9-20261114120420
│   │       │     ← 现: chatgpt-codex-new/config.json.bak-dead-acct9-20261114120420
│   │       ├── pool.py
│   │       │     ← 现: chatgpt-codex-new/pool.py
│   │       ├── README.md
│   │       │     ← 现: chatgpt-codex-new/README.md
│   │       ├── side_lane.py
│   │       │     ← 现: chatgpt-codex-new/side_lane.py
│   ├── chatgpt-classic/
│   │     ← 现: chatgpt/
│   │   ├── MEMORY.md（或等价）
│   │   │     ← 现: chatgpt/CHATGPT_MEMORY.md
│   │   │     ← 现: chatgpt/CHATGPT_MEMORY.md.bak-infuse-20261111-142811
│   │   │     ← 现: chatgpt/CHATGPT_MEMORY.md.bak-infuse-20261111-142940
│   │   │     ← 现: chatgpt/memory.py
│   │   │     ← 现: chatgpt/memory_pack
│   │   │     ← 现: chatgpt/memory_sync.py
│   │   ├── config/
│   │   │   ├── config.json
│   │   │   │     ← 现: chatgpt/config.json
│   │   │   ├── donut_app_profile_map.json
│   │   │   │     ← 现: chatgpt/donut_app_profile_map.json
│   │   └── runtime/
│   │       ├── homes/
│   │       │     ← 现: chatgpt/homes/
│   │       ├── state/
│   │       │     ← 现: chatgpt/state/
│   │   └── （尚未归类的现有项）【待定】
│   │       ├── .pytest_cache/
│   │       │     ← 现: chatgpt/.pytest_cache/
│   │       ├── __pycache__/
│   │       │     ← 现: chatgpt/__pycache__/
│   │       ├── accounts.py
│   │       │     ← 现: chatgpt/accounts.py
│   │       ├── accounts.py.bak-clearseed-20261027152827
│   │       │     ← 现: chatgpt/accounts.py.bak-clearseed-20261027152827
│   │       ├── accounts.py.bak-reconcile-20261027153022
│   │       │     ← 现: chatgpt/accounts.py.bak-reconcile-20261027153022
│   │       ├── batch_provision.log
│   │       │     ← 现: chatgpt/batch_provision.log
│   │       ├── batch_provision_official.py
│   │       │     ← 现: chatgpt/batch_provision_official.py
│   │       ├── batch_provision_official.py.bak-20261026-msflow
│   │       │     ← 现: chatgpt/batch_provision_official.py.bak-20261026-msflow
│   │       ├── batch_provision_official.py.bak-20261026-routeerr
│   │       │     ← 现: chatgpt/batch_provision_official.py.bak-20261026-routeerr
│   │       ├── batch_provision_official.py.bak-20261026-serve
│   │       │     ← 现: chatgpt/batch_provision_official.py.bak-20261026-serve
│   │       ├── batch_provision_official.py.bak-20261026-wait
│   │       │     ← 现: chatgpt/batch_provision_official.py.bak-20261026-wait
│   │       ├── batch_provision_official.py.bak-20261027-emailfirst
│   │       │     ← 现: chatgpt/batch_provision_official.py.bak-20261027-emailfirst
│   │       ├── batch_provision_official.py.bak-20261027-emailforce
│   │       │     ← 现: chatgpt/batch_provision_official.py.bak-20261027-emailforce
│   │       ├── batch_provision_official.py.bak-20261027-msnav
│   │       │     ← 现: chatgpt/batch_provision_official.py.bak-20261027-msnav
│   │       ├── batch_provision_official.py.bak-20261027-mspwd
│   │       │     ← 现: chatgpt/batch_provision_official.py.bak-20261027-mspwd
│   │       ├── batch_provision_official.py.bak-20261027-thfix2
│   │       │     ← 现: chatgpt/batch_provision_official.py.bak-20261027-thfix2
│   │       ├── batch_provision_official.py.bak-20261027-userhero-142513
│   │       │     ← 现: chatgpt/batch_provision_official.py.bak-20261027-userhero-142513
│   │       ├── batch_provision_official.py.bak-clearseed-20261027152827
│   │       │     ← 现: chatgpt/batch_provision_official.py.bak-clearseed-20261027152827
│   │       ├── batch_provision_official.py.bak-phone-detect
│   │       │     ← 现: chatgpt/batch_provision_official.py.bak-phone-detect
│   │       ├── batch_provision_official.py.bak-th-phone
│   │       │     ← 现: chatgpt/batch_provision_official.py.bak-th-phone
│   │       ├── bin/
│   │       │     ← 现: chatgpt/bin/
│   │       ├── chatgpt_donut_profiles/
│   │       │     ← 现: chatgpt/chatgpt_donut_profiles/
│   │       ├── config.json.bak-20261025-2309-captain
│   │       │     ← 现: chatgpt/config.json.bak-20261025-2309-captain
│   │       ├── config.json.bak-20261026-smoke
│   │       │     ← 现: chatgpt/config.json.bak-20261026-smoke
│   │       ├── config.json.bak-20261109_223352
│   │       │     ← 现: chatgpt/config.json.bak-20261109_223352
│   │       ├── config.json.bak-20261112_135128
│   │       │     ← 现: chatgpt/config.json.bak-20261112_135128
│   │       ├── config.json.bak-before-dead-rm-20261027-122915
│   │       │     ← 现: chatgpt/config.json.bak-before-dead-rm-20261027-122915
│   │       ├── config.json.bak-before-kimberley-20261027
│   │       │     ← 现: chatgpt/config.json.bak-before-kimberley-20261027
│   │       ├── config.json.bak-before-ms06-dead-20261028-112657
│   │       │     ← 现: chatgpt/config.json.bak-before-ms06-dead-20261028-112657
│   │       ├── config.json.bak-before-ms08-restore
│   │       │     ← 现: chatgpt/config.json.bak-before-ms08-restore
│   │       └── … +27
│   ├── claude/
│   │     ← 现: claude/
│   │   ├── MEMORY.md（或等价）
│   │   │     ← 现: claude/CLAUDE_MEMORY.md
│   │   │     ← 现: claude/memory_sync.py
│   │   ├── config/
│   │   │   ├── config.json
│   │   │   │     ← 现: claude/config.json
│   │   └── runtime/
│   │       ├── state/
│   │       │     ← 现: claude/state/
│   │   └── （尚未归类的现有项）【待定】
│   │       ├── __pycache__/
│   │       │     ← 现: claude/__pycache__/
│   │       ├── accounts.py
│   │       │     ← 现: claude/accounts.py
│   │       ├── config.json.bak-pt9u
│   │       │     ← 现: claude/config.json.bak-pt9u
│   │       ├── config.json.bak.20261106-145405
│   │       │     ← 现: claude/config.json.bak.20261106-145405
│   │       ├── config.json.bak.20261106-145836-baseurl
│   │       │     ← 现: claude/config.json.bak.20261106-145836-baseurl
│   │       ├── GATEWAY_QUOTA_NOTE.md
│   │       │     ← 现: claude/GATEWAY_QUOTA_NOTE.md
│   │       ├── pool.py
│   │       │     ← 现: claude/pool.py
│   │       ├── pool.py.bak-verdict-20261026-125928
│   │       │     ← 现: claude/pool.py.bak-verdict-20261026-125928
│   │       ├── tests/
│   │       │     ← 现: claude/tests/
│   ├── chatgpt-web/
│   │     ← 现: chatgptweb/
│   │   ├── MEMORY.md（或等价）
│   │   │     ← 现: chatgptweb/MEMORY.md
│   │   │     ← 现: chatgptweb/memory.py
│   │   │     ← 现: chatgptweb/memory.py.bak-cross-thread-20261111
│   │   ├── config/
│   │   │   ├── config.json
│   │   │   │     ← 现: chatgptweb/config.json
│   │   │   ├── dom_inspect.json
│   │   │   │     ← 现: chatgptweb/dom_inspect.json
│   │   │   ├── donut_app_profile_map.json
│   │   │   │     ← 现: chatgptweb/donut_app_profile_map.json
│   │   └── runtime/
│   │       ├── inject_sessions.py
│   │       │     ← 现: chatgptweb/inject_sessions.py
│   │       ├── profiles/
│   │       │     ← 现: chatgptweb/profiles/
│   │       ├── sessions/
│   │       │     ← 现: chatgptweb/sessions/
│   │       ├── state/
│   │       │     ← 现: chatgptweb/state/
│   │       ├── thread_sessions.py
│   │       │     ← 现: chatgptweb/thread_sessions.py
│   │   └── （尚未归类的现有项）【待定】
│   │       ├── .bak-iso-20261111-120211/
│   │       │     ← 现: chatgptweb/.bak-iso-20261111-120211/
│   │       ├── .pytest_cache/
│   │       │     ← 现: chatgptweb/.pytest_cache/
│   │       ├── .venv-pw/
│   │       │     ← 现: chatgptweb/.venv-pw/
│   │       ├── __pycache__/
│   │       │     ← 现: chatgptweb/__pycache__/
│   │       ├── ACCEPTANCE.md
│   │       │     ← 现: chatgptweb/ACCEPTANCE.md
│   │       ├── accounts.py
│   │       │     ← 现: chatgptweb/accounts.py
│   │       ├── acct2_conv_after.png
│   │       │     ← 现: chatgptweb/acct2_conv_after.png
│   │       ├── acct2_normal_result.png
│   │       │     ← 现: chatgptweb/acct2_normal_result.png
│   │       ├── add_app.sh
│   │       │     ← 现: chatgptweb/add_app.sh
│   │       ├── after_ask.png
│   │       │     ← 现: chatgptweb/after_ask.png
│   │       ├── agyreader.py
│   │       │     ← 现: chatgptweb/agyreader.py
│   │       ├── apps/
│   │       │     ← 现: chatgptweb/apps/
│   │       ├── assets/
│   │       │     ← 现: chatgptweb/assets/
│   │       ├── bin/
│   │       │     ← 现: chatgptweb/bin/
│   │       ├── chatgptweb.py
│   │       │     ← 现: chatgptweb/chatgptweb.py
│   │       ├── chatgptweb_donut_profiles/
│   │       │     ← 现: chatgptweb/chatgptweb_donut_profiles/
│   │       ├── chatgptweb_donut_profiles.bak-home-20261105115225/
│   │       │     ← 现: chatgptweb/chatgptweb_donut_profiles.bak-home-20261105115225/
│   │       ├── check_other_convs.py
│   │       │     ← 现: chatgptweb/check_other_convs.py
│   │       ├── config.json.bak-20261026
│   │       │     ← 现: chatgptweb/config.json.bak-20261026
│   │       ├── config.json.bak-20261102154937
│   │       │     ← 现: chatgptweb/config.json.bak-20261102154937
│   │       ├── conv_check.png
│   │       │     ← 现: chatgptweb/conv_check.png
│   │       ├── conv_error_inspect.png
│   │       │     ← 现: chatgptweb/conv_error_inspect.png
│   │       ├── conv_inspect.png
│   │       │     ← 现: chatgptweb/conv_inspect.png
│   │       ├── convs.py
│   │       │     ← 现: chatgptweb/convs.py
│   │       ├── create_leishen_app.py
│   │       │     ← 现: chatgptweb/create_leishen_app.py
│   │       ├── current_state.png
│   │       │     ← 现: chatgptweb/current_state.png
│   │       ├── debug_ask.py
│   │       │     ← 现: chatgptweb/debug_ask.py
│   │       ├── donut_runtime.py
│   │       │     ← 现: chatgptweb/donut_runtime.py
│   │       ├── donut_runtime.py.bak-slot-20261107-144637
│   │       │     ← 现: chatgptweb/donut_runtime.py.bak-slot-20261107-144637
│   │       ├── dump_turn.py
│   │       │     ← 现: chatgptweb/dump_turn.py
│   │       └── … +82
│   ├── gemini-web/
│   │     ← 现: geminiweb/
│   │   ├── MEMORY.md（或等价）
│   │   │     ← 现: geminiweb/MEMORY.md
│   │   │     ← 现: geminiweb/memory.py
│   │   │     ← 现: geminiweb/memory.py.bak-onboard-import-20261112-162047
│   │   │     ← 现: geminiweb/memory.py.bak-stuckfix-20261028-094740
│   │   ├── config/
│   │   │   ├── config.json
│   │   │   │     ← 现: geminiweb/config.json
│   │   │   ├── donut_app_profile_map.json
│   │   │   │     ← 现: geminiweb/donut_app_profile_map.json
│   │   └── runtime/
│   │       ├── profiles/
│   │       │     ← 现: geminiweb/profiles/
│   │       ├── sessions/
│   │       │     ← 现: geminiweb/sessions/
│   │       ├── state/
│   │       │     ← 现: geminiweb/state/
│   │   └── （尚未归类的现有项）【待定】
│   │       ├── .bak-iso-20261111-115020/
│   │       │     ← 现: geminiweb/.bak-iso-20261111-115020/
│   │       ├── .pytest_cache/
│   │       │     ← 现: geminiweb/.pytest_cache/
│   │       ├── __pycache__/
│   │       │     ← 现: geminiweb/__pycache__/
│   │       ├── accounts.py
│   │       │     ← 现: geminiweb/accounts.py
│   │       ├── add-account-bg.sh
│   │       │     ← 现: geminiweb/add-account-bg.sh
│   │       ├── add_app.sh
│   │       │     ← 现: geminiweb/add_app.sh
│   │       ├── agyreader.py
│   │       │     ← 现: geminiweb/agyreader.py
│   │       ├── agyreader.py.bak-20261017-1902
│   │       │     ← 现: geminiweb/agyreader.py.bak-20261017-1902
│   │       ├── apps/
│   │       │     ← 现: geminiweb/apps/
│   │       ├── auto_login_google.py
│   │       │     ← 现: geminiweb/auto_login_google.py
│   │       ├── auto_login_google.py.bak-20261101-2245
│   │       │     ← 现: geminiweb/auto_login_google.py.bak-20261101-2245
│   │       ├── auto_login_google.py.bak-before-forcecheck
│   │       │     ← 现: geminiweb/auto_login_google.py.bak-before-forcecheck
│   │       ├── bin/
│   │       │     ← 现: geminiweb/bin/
│   │       ├── chromecookies.py
│   │       │     ← 现: geminiweb/chromecookies.py
│   │       ├── config.bak-perf10-20261028-124155
│   │       │     ← 现: geminiweb/config.bak-perf10-20261028-124155
│   │       ├── config.bak-perf13-20261028-125310
│   │       │     ← 现: geminiweb/config.bak-perf13-20261028-125310
│   │       ├── config.json.bak-0823
│   │       │     ← 现: geminiweb/config.json.bak-0823
│   │       ├── config.json.bak-121127
│   │       │     ← 现: geminiweb/config.json.bak-121127
│   │       ├── config.json.bak-20261017
│   │       │     ← 现: geminiweb/config.json.bak-20261017
│   │       ├── config.json.bak-20261020-2145
│   │       │     ← 现: geminiweb/config.json.bak-20261020-2145
│   │       ├── config.json.bak-20261026
│   │       │     ← 现: geminiweb/config.json.bak-20261026
│   │       ├── config.json.bak-20261026-e2e
│   │       │     ← 现: geminiweb/config.json.bak-20261026-e2e
│   │       ├── config.json.bak-20261026-lat
│   │       │     ← 现: geminiweb/config.json.bak-20261026-lat
│   │       ├── config.json.bak-20261026-smoke
│   │       │     ← 现: geminiweb/config.json.bak-20261026-smoke
│   │       ├── config.json.bak-20261102-012607
│   │       │     ← 现: geminiweb/config.json.bak-20261102-012607
│   │       ├── config.json.bak-20261102-115241
│   │       │     ← 现: geminiweb/config.json.bak-20261102-115241
│   │       ├── config.json.bak-20261102151257
│   │       │     ← 现: geminiweb/config.json.bak-20261102151257
│   │       ├── config.json.bak-acct9-del-20261027-164039
│   │       │     ← 现: geminiweb/config.json.bak-acct9-del-20261027-164039
│   │       ├── config.json.bak-perf13d-20261028-125956
│   │       │     ← 现: geminiweb/config.json.bak-perf13d-20261028-125956
│   │       ├── config.json.bak-perf13g-20261028-130704
│   │       │     ← 现: geminiweb/config.json.bak-perf13g-20261028-130704
│   │       └── … +183
│   ├── grok/
│   │     ← 现: grokbot/
│   │   ├── MEMORY.md（或等价）
│   │   │     ← 现: grokbot/MEMORY.md
│   │   │     ← 现: grokbot/memory.py
│   │   ├── config/
│   │   │   ├── accounts.json
│   │   │   │     ← 现: grokbot/accounts.json
│   │   │   ├── grokbot-app.token
│   │   │   │     ← 现: grokbot/grokbot-app.token
│   │   │   ├── grokbot-bot.token
│   │   │   │     ← 现: grokbot/grokbot-bot.token
│   │   │   ├── slack-manifest-grokbot.json
│   │   │   │     ← 现: grokbot/slack-manifest-grokbot.json
│   │   └── runtime/
│   │       ├── state/
│   │       │     ← 现: grokbot/state/
│   │   └── （尚未归类的现有项）【待定】
│   │       ├── __pycache__/
│   │       │     ← 现: grokbot/__pycache__/
│   │       ├── accounts.json.bak
│   │       │     ← 现: grokbot/accounts.json.bak
│   │       ├── accounts.py
│   │       │     ← 现: grokbot/accounts.py
│   │       ├── accounts.py.bak
│   │       │     ← 现: grokbot/accounts.py.bak
│   │       ├── add_app.sh
│   │       │     ← 现: grokbot/add_app.sh
│   │       ├── apps/
│   │       │     ← 现: grokbot/apps/
│   │       ├── manifests/
│   │       │     ← 现: grokbot/manifests/
│   │       ├── pool.py
│   │       │     ← 现: grokbot/pool.py
│   │       ├── pool.py.bak
│   │       │     ← 现: grokbot/pool.py.bak
│   │       ├── pool.py.bak-20261017-1204
│   │       │     ← 现: grokbot/pool.py.bak-20261017-1204
│   │       ├── README-zh.md
│   │       │     ← 现: grokbot/README-zh.md
│   │       ├── relay.log
│   │       │     ← 现: grokbot/relay.log
│   │       ├── relay.py
│   │       │     ← 现: grokbot/relay.py
│   │       ├── relay.py.bak-20261017
│   │       │     ← 现: grokbot/relay.py.bak-20261017
│   │       ├── relay.py.bak-20261017-1238
│   │       │     ← 现: grokbot/relay.py.bak-20261017-1238
│   │       ├── relay.py.bak-20261017-1250
│   │       │     ← 现: grokbot/relay.py.bak-20261017-1250
│   │       ├── relay.py.bak-20261017-1310
│   │       │     ← 现: grokbot/relay.py.bak-20261017-1310
│   │       ├── relay.py.bak-20261017-1330
│   │       │     ← 现: grokbot/relay.py.bak-20261017-1330
│   │       ├── relay.py.bak-20261017-2040
│   │       │     ← 现: grokbot/relay.py.bak-20261017-2040
│   │       ├── relay.py.bak-20261018-1350
│   │       │     ← 现: grokbot/relay.py.bak-20261018-1350
│   │       ├── relay.py.bak-20261019-1121
│   │       │     ← 现: grokbot/relay.py.bak-20261019-1121
│   │       ├── relay.py.bak-20261020-task1
│   │       │     ← 现: grokbot/relay.py.bak-20261020-task1
│   │       ├── relay.py.bak-20261020213346
│   │       │     ← 现: grokbot/relay.py.bak-20261020213346
│   │       ├── relay.py.bak-20261026
│   │       │     ← 现: grokbot/relay.py.bak-20261026
│   │       ├── relay.py.bak-20261026-e2e
│   │       │     ← 现: grokbot/relay.py.bak-20261026-e2e
│   │       ├── relay.py.bak.20261020_212214
│   │       │     ← 现: grokbot/relay.py.bak.20261020_212214
│   │       ├── routine-prompt.txt
│   │       │     ← 现: grokbot/routine-prompt.txt
│   │       ├── send_reply.py
│   │       │     ← 现: grokbot/send_reply.py
│   │       ├── send_reply.py.bak-20261017-2040
│   │       │     ← 现: grokbot/send_reply.py.bak-20261017-2040
│   │       ├── send_reply.py.bak-20261018-1350
│   │       │     ← 现: grokbot/send_reply.py.bak-20261018-1350
│   │       └── … +5
│   ├── deepseek-web/
│   │     ← 现: deepseekweb/
│   │   ├── MEMORY.md（或等价）
│   │   │     ← 现: deepseekweb/MEMORY.md
│   │   │     ← 现: deepseekweb/memory.py
│   │   ├── config/
│   │   │   ├── config.json
│   │   │   │     ← 现: deepseekweb/config.json
│   │   └── runtime/
│   │       ├── profiles/
│   │       │     ← 现: deepseekweb/profiles/
│   │       ├── state/
│   │       │     ← 现: deepseekweb/state/
│   │   └── （尚未归类的现有项）【待定】
│   │       ├── accounts.py
│   │       │     ← 现: deepseekweb/accounts.py
│   │       ├── add_app.sh
│   │       │     ← 现: deepseekweb/add_app.sh
│   │       ├── agyreader.py
│   │       │     ← 现: deepseekweb/agyreader.py
│   │       ├── apps/
│   │       │     ← 现: deepseekweb/apps/
│   │       ├── bin/
│   │       │     ← 现: deepseekweb/bin/
│   │       ├── deepseekweb.py
│   │       │     ← 现: deepseekweb/deepseekweb.py
│   │       ├── files.py
│   │       │     ← 现: deepseekweb/files.py
│   │       ├── gpool.py
│   │       │     ← 现: deepseekweb/gpool.py
│   │       ├── import_chrome.py
│   │       │     ← 现: deepseekweb/import_chrome.py
│   │       ├── login.sh
│   │       │     ← 现: deepseekweb/login.sh
│   │       ├── manifests/
│   │       │     ← 现: deepseekweb/manifests/
│   │       ├── models.py
│   │       │     ← 现: deepseekweb/models.py
│   │       ├── relay.py
│   │       │     ← 现: deepseekweb/relay.py
│   │       ├── slackapi.py
│   │       │     ← 现: deepseekweb/slackapi.py
│   │       ├── slackapi.py.bak-proxy-resilience-20261028-154405
│   │       │     ← 现: deepseekweb/slackapi.py.bak-proxy-resilience-20261028-154405
│   │       ├── slackrich.py
│   │       │     ← 现: deepseekweb/slackrich.py
│   │       ├── solve_captcha_loop.py
│   │       │     ← 现: deepseekweb/solve_captcha_loop.py
│   │       ├── tests/
│   │       │     ← 现: deepseekweb/tests/
│   │       ├── watch_login.py
│   │       │     ← 现: deepseekweb/watch_login.py
│   │       ├── web.py
│   │       │     ← 现: deepseekweb/web.py
│   ├── workbuddy/
│   │     ← 现: workbuddy/
│   │   ├── MEMORY.md（或等价）
│   │   │     ← 现: workbuddy/MEMORY.md
│   │   ├── config/
│   │   │     【配置可能在仓库根 *.toml/*.token——见下方 cursor 与根配置】
│   │   └── runtime/
│   └── cursor/                               【现散落，需收拢】
│       ├── ← 现: cursor.toml  [有]
│       ├── ← 现: cursor-bot.token  [有]
│       ├── ← 现: cursor-app.token  [有]
│       ├── ← 现: state/cursor/  [有]
│       ├── ← 现: bin/cursor-acp.sh  [有]
│       ├── ← 现: bin/cursor_acp_retry.py  [有]
│       ├── ← 现: bin/cursor  [有]
│       ├── ← 现: bin/gw/  [有]
│
├── runtime/
│   ├── bin/                                 ← 现: bin/
│   │   ├── __pycache__/
│   │   │     ← 现: bin/__pycache__
│   │   ├── acp_common.py
│   │   │     ← 现: bin/acp_common.py
│   │   ├── acp_common.py.bak-20261017-0944
│   │   │     ← 现: bin/acp_common.py.bak-20261017-0944
│   │   ├── acp_common.py.bak-20261017-1250
│   │   │     ← 现: bin/acp_common.py.bak-20261017-1250
│   │   ├── acp_common.py.bak-20261017-1256
│   │   │     ← 现: bin/acp_common.py.bak-20261017-1256
│   │   ├── acp_common.py.bak-20261017-1412
│   │   │     ← 现: bin/acp_common.py.bak-20261017-1412
│   │   ├── acp_common.py.bak-20261017-1418
│   │   │     ← 现: bin/acp_common.py.bak-20261017-1418
│   │   ├── acp_common.py.bak-20261019-1121
│   │   │     ← 现: bin/acp_common.py.bak-20261019-1121
│   │   ├── acp_common.py.bak-20261020-claude
│   │   │     ← 现: bin/acp_common.py.bak-20261020-claude
│   │   ├── acp_common.py.bak-20261027-eof-transient
│   │   │     ← 现: bin/acp_common.py.bak-20261027-eof-transient
│   │   ├── acp_common.py.bak-20261112225104
│   │   │     ← 现: bin/acp_common.py.bak-20261112225104
│   │   ├── acp_common.py.bak-20261112230115
│   │   │     ← 现: bin/acp_common.py.bak-20261112230115
│   │   ├── acp_common.py.bak-20261113101705
│   │   │     ← 现: bin/acp_common.py.bak-20261113101705
│   │   ├── acp_common.py.bak-20261113113612
│   │   │     ← 现: bin/acp_common.py.bak-20261113113612
│   │   ├── acp_common.py.bak-20261113113844
│   │   │     ← 现: bin/acp_common.py.bak-20261113113844
│   │   ├── acp_common.py.bak-20261113120635
│   │   │     ← 现: bin/acp_common.py.bak-20261113120635
│   │   ├── acp_common.py.bak-20261113121926
│   │   │     ← 现: bin/acp_common.py.bak-20261113121926
│   │   ├── acp_common.py.bak-20261113122140
│   │   │     ← 现: bin/acp_common.py.bak-20261113122140
│   │   ├── acp_common.py.bak-before-ccn-side-20261112
│   │   │     ← 现: bin/acp_common.py.bak-before-ccn-side-20261112
│   │   ├── acp_common.py.bak-fix-20261111-144837
│   │   │     ← 现: bin/acp_common.py.bak-fix-20261111-144837
│   │   ├── acp_common.py.bak-infuse-20261111-142940
│   │   │     ← 现: bin/acp_common.py.bak-infuse-20261111-142940
│   │   ├── acp_common.py.bak-p2-handoff-20261027-164051
│   │   │     ← 现: bin/acp_common.py.bak-p2-handoff-20261027-164051
│   │   ├── acp_common.py.bak-preferfree-fix-20261027-163211
│   │   │     ← 现: bin/acp_common.py.bak-preferfree-fix-20261027-163211
│   │   ├── acp_common.py.bak-proxy-resilience-20261028-154405
│   │   │     ← 现: bin/acp_common.py.bak-proxy-resilience-20261028-154405
│   │   ├── acp_common.py.bak-quiet-161043
│   │   │     ← 现: bin/acp_common.py.bak-quiet-161043
│   │   ├── acp_common.py.bak-quiet-20261106
│   │   │     ← 现: bin/acp_common.py.bak-quiet-20261106
│   │   ├── acp_common.py.bak-recall-20261114-212408
│   │   │     ← 现: bin/acp_common.py.bak-recall-20261114-212408
│   │   ├── acp_common.py.bak-wakeauth-20261027-160821
│   │   │     ← 现: bin/acp_common.py.bak-wakeauth-20261027-160821
│   │   ├── addressing.py
│   │   │     ← 现: bin/addressing.py
│   │   ├── agent-pinned
│   │   │     ← 现: bin/agent-pinned
│   │   ├── agy_acp.py
│   │   │     ← 现: bin/agy_acp.py
│   │   ├── agy_acp.py.bak-20261017-0944
│   │   │     ← 现: bin/agy_acp.py.bak-20261017-0944
│   │   ├── agy_acp.py.bak-20261017-1250
│   │   │     ← 现: bin/agy_acp.py.bak-20261017-1250
│   │   ├── agy_acp.py.bak-20261017-1418
│   │   │     ← 现: bin/agy_acp.py.bak-20261017-1418
│   │   ├── agy_acp.py.bak-20261019-stdin
│   │   │     ← 现: bin/agy_acp.py.bak-20261019-stdin
│   │   ├── agy_acp.py.bak-20261026-1420
│   │   │     ← 现: bin/agy_acp.py.bak-20261026-1420
│   │   ├── backchannel.py
│   │   │     ← 现: bin/backchannel.py
│   │   ├── bot_health.py
│   │   │     ← 现: bin/bot_health.py
│   │   ├── broadcast_fanout.py
│   │   │     ← 现: bin/broadcast_fanout.py
│   │   ├── canvas_bridge.py
│   │   │     ← 现: bin/canvas_bridge.py
│   │   ├── captains.py
│   │   │     ← 现: bin/captains.py
│   │   ├── captains.py.bak-20261017-1300
│   │   │     ← 现: bin/captains.py.bak-20261017-1300
│   │   ├── captains.py.bak-call-20261107-120313
│   │   │     ← 现: bin/captains.py.bak-call-20261107-120313
│   │   ├── captains.py.bak-capmem-20261114-215907
│   │   │     ← 现: bin/captains.py.bak-capmem-20261114-215907
│   │   ├── captains.py.bak-p3-abort-hook-20261027-164715
│   │   │     ← 现: bin/captains.py.bak-p3-abort-hook-20261027-164715
│   │   ├── chatgpt_codex_new_acp.py
│   │   │     ← 现: bin/chatgpt_codex_new_acp.py
│   │   ├── check_files_scope.py
│   │   │     ← 现: bin/check_files_scope.py
│   │   ├── clean_thread.py
│   │   │     ← 现: bin/clean_thread.py
│   │   ├── cli_acp.py
│   │   │     ← 现: bin/cli_acp.py
│   │   ├── cli_acp.py.bak-20261017-1250
│   │   │     ← 现: bin/cli_acp.py.bak-20261017-1250
│   │   ├── cli_acp.py.bak-20261020-claude
│   │   │     ← 现: bin/cli_acp.py.bak-20261020-claude
│   │   ├── cli_acp.py.bak-capacity-20261111-152447
│   │   │     ← 现: bin/cli_acp.py.bak-capacity-20261111-152447
│   │   ├── cli_acp.py.bak-fix-20261111-144837
│   │   │     ← 现: bin/cli_acp.py.bak-fix-20261111-144837
│   │   ├── cli_acp.py.bak-infuse-20261111-142940
│   │   │     ← 现: bin/cli_acp.py.bak-infuse-20261111-142940
│   │   ├── cli_acp.py.bak-p2-handoff-20261027-164051
│   │   │     ← 现: bin/cli_acp.py.bak-p2-handoff-20261027-164051
│   │   ├── cli_acp.py.bak-pre-workbuddy-20261103-181646
│   │   │     ← 现: bin/cli_acp.py.bak-pre-workbuddy-20261103-181646
│   │   ├── cli_acp.py.bak-reconcile-20261028-false-red
│   │   │     ← 现: bin/cli_acp.py.bak-reconcile-20261028-false-red
│   │   ├── cli_acp.py.bak-resume-holder-20261108
│   │   │     ← 现: bin/cli_acp.py.bak-resume-holder-20261108
│   │   ├── cli_acp.py.bak-workbuddy-parse-20261104-000759
│   │   │     ← 现: bin/cli_acp.py.bak-workbuddy-parse-20261104-000759
│   │   ├── collab_session.py
│   │   │     ← 现: bin/collab_session.py
│   │   ├── collect_all_accounts.py
│   │   │     ← 现: bin/collect_all_accounts.py
│   │   ├── config.toml.example
│   │   │     ← 现: bin/config.toml.example
│   │   ├── cursor
│   │   │     ← 现: bin/cursor
│   │   ├── cursor-acp.sh
│   │   │     ← 现: bin/cursor-acp.sh
│   │   ├── cursor-acp.sh.bak-20261026-proxyforce
│   │   │     ← 现: bin/cursor-acp.sh.bak-20261026-proxyforce
│   │   ├── cursor-acp.sh.bak-connlost
│   │   │     ← 现: bin/cursor-acp.sh.bak-connlost
│   │   ├── cursor-acp.sh.bak-forcecomm-20261115134647
│   │   │     ← 现: bin/cursor-acp.sh.bak-forcecomm-20261115134647
│   │   ├── cursor-acp.sh.bak-forcecomm-20261115134714
│   │   │     ← 现: bin/cursor-acp.sh.bak-forcecomm-20261115134714
│   │   ├── cursor-acp.sh.bak-gw-20261114-211802
│   │   │     ← 现: bin/cursor-acp.sh.bak-gw-20261114-211802
│   │   ├── cursor-acp.sh.bak-harden-20261028-114612
│   │   │     ← 现: bin/cursor-acp.sh.bak-harden-20261028-114612
│   │   ├── cursor-acp.sh.bak-ipv4-20261111-161236
│   │   │     ← 现: bin/cursor-acp.sh.bak-ipv4-20261111-161236
│   │   ├── cursor-acp.sh.bak-pt9u
│   │   │     ← 现: bin/cursor-acp.sh.bak-pt9u
│   │   ├── cursor-acp.sh.bak-route-20261113-161357
│   │   │     ← 现: bin/cursor-acp.sh.bak-route-20261113-161357
│   │   ├── cursor-bin
│   │   │     ← 现: bin/cursor-bin
│   │   ├── cursor_acp_retry.py
│   │   │     ← 现: bin/cursor_acp_retry.py
│   │   ├── cursor_acp_retry.py.bak-20261017-1250
│   │   │     ← 现: bin/cursor_acp_retry.py.bak-20261017-1250
│   │   ├── cursor_acp_retry.py.bak-20261026-proxyforce
│   │   │     ← 现: bin/cursor_acp_retry.py.bak-20261026-proxyforce
│   │   ├── debate.py
│   │   │     ← 现: bin/debate.py
│   │   ├── debate.py.bak-20261028-gemini
│   │   │     ← 现: bin/debate.py.bak-20261028-gemini
│   │   ├── debate.py.bak-bothealth-20261115134833
│   │   │     ← 现: bin/debate.py.bak-bothealth-20261115134833
│   │   ├── debate.py.bak-call-20261107-120313
│   │   │     ← 现: bin/debate.py.bak-call-20261107-120313
│   │   ├── debate.py.bak-p1-integrity-20261027-163442
│   │   │     ← 现: bin/debate.py.bak-p1-integrity-20261027-163442
│   │   ├── debate.py.bak.20261020_212451
│   │   │     ← 现: bin/debate.py.bak.20261020_212451
│   │   ├── debate_mode.py
│   │   │     ← 现: bin/debate_mode.py
│   │   ├── debate_mode.py.bak-call-20261107-120313
│   │   │     ← 现: bin/debate_mode.py.bak-call-20261107-120313
│   │   ├── debate_session.py
│   │   │     ← 现: bin/debate_session.py
│   │   ├── debate_session.py.bak-before-close-20261108
│   │   │     ← 现: bin/debate_session.py.bak-before-close-20261108
│   │   ├── ensure-clash-gemini.sh
│   │   │     ← 现: bin/ensure-clash-gemini.sh
│   │   ├── ensure-clash.sh
│   │   │     ← 现: bin/ensure-clash.sh
│   │   ├── ensure-clash.sh.bak-20261020213044
│   │   │     ← 现: bin/ensure-clash.sh.bak-20261020213044
│   │   ├── ensure-clash.sh.bak-notunoff-20261026152911
│   │   │     ← 现: bin/ensure-clash.sh.bak-notunoff-20261026152911
│   │   ├── ensure-clash.sh.bak-tun
│   │   │     ← 现: bin/ensure-clash.sh.bak-tun
│   │   ├── ensure-mihomo-7890.sh
│   │   │     ← 现: bin/ensure-mihomo-7890.sh
│   │   ├── ensure-mihomo-7890.sh.bak-dualcore-20261026152850
│   │   │     ← 现: bin/ensure-mihomo-7890.sh.bak-dualcore-20261026152850
│   │   ├── format_preview.py
│   │   │     ← 现: bin/format_preview.py
│   │   ├── geminiweb_acp.py.bak
│   │   │     ← 现: bin/geminiweb_acp.py.bak
│   │   ├── google_connect_proxy.py
│   │   │     ← 现: bin/google_connect_proxy.py
│   │   ├── group_mention_handler.py
│   │   │     ← 现: bin/group_mention_handler.py
│   │   ├── group_mention_handler.py.bak-20261020214029
│   │   │     ← 现: bin/group_mention_handler.py.bak-20261020214029
│   │   ├── gw/
│   │   │     ← 现: bin/gw
│   │   ├── hold-tun-off-for-oauth.sh
│   │   │     ← 现: bin/hold-tun-off-for-oauth.sh
│   │   ├── host_resources.py
│   │   │     ← 现: bin/host_resources.py
│   │   ├── ide_catalog.py
│   │   │     ← 现: bin/ide_catalog.py
│   │   ├── kill-pnpm-view-storm.sh
│   │   │     ← 现: bin/kill-pnpm-view-storm.sh
│   │   ├── libforce_comm.so
│   │   │     ← 现: bin/libforce_comm.so
│   │   ├── libslack_resolve.so
│   │   │     ← 现: bin/libslack_resolve.so
│   │   ├── libslack_resolve.so.bak-20261101-2132
│   │   │     ← 现: bin/libslack_resolve.so.bak-20261101-2132
│   │   ├── local_stt.py
│   │   │     ← 现: bin/local_stt.py
│   │   ├── local_stt.py.bak-20261017
│   │   │     ← 现: bin/local_stt.py.bak-20261017
│   │   ├── memory_sync.py
│   │   │     ← 现: bin/memory_sync.py
│   │   ├── mention_followup.py
│   │   │     ← 现: bin/mention_followup.py
│   │   ├── missed_mentions.py
│   │   │     ← 现: bin/missed_mentions.py
│   │   ├── monitor_leishen.py
│   │   │     ← 现: bin/monitor_leishen.py
│   │   ├── openab
│   │   │     ← 现: bin/openab
│   │   ├── openab_vhost_engine.py
│   │   │     ← 现: bin/openab_vhost_engine.py
│   │   ├── openab_watchdog.py
│   │   │     ← 现: bin/openab_watchdog.py
│   │   ├── openab_watchdog.py.bak-proxy-resilience-20261028-154405
│   │   │     ← 现: bin/openab_watchdog.py.bak-proxy-resilience-20261028-154405
│   │   ├── progress_bar.py
│   │   │     ← 现: bin/progress_bar.py
│   │   ├── progress_bar.py.bak-20261017-1250
│   │   │     ← 现: bin/progress_bar.py.bak-20261017-1250
│   │   ├── progress_bar.py.bak-20261017-1256
│   │   │     ← 现: bin/progress_bar.py.bak-20261017-1256
│   │   ├── progress_bar.py.bak-20261017-1412
│   │   │     ← 现: bin/progress_bar.py.bak-20261017-1412
│   │   ├── progress_bar.py.bak-20261017-1418
│   │   │     ← 现: bin/progress_bar.py.bak-20261017-1418
│   │   ├── progress_bar.py.bak-20261017-1825
│   │   │     ← 现: bin/progress_bar.py.bak-20261017-1825
│   │   ├── progress_bar.py.bak-p3-wake-20261027-164715
│   │   │     ← 现: bin/progress_bar.py.bak-p3-wake-20261027-164715
│   │   ├── progress_bar.py.bak-wakeauth-20261027-160821
│   │   │     ← 现: bin/progress_bar.py.bak-wakeauth-20261027-160821
│   │   ├── progress_template.py
│   │   │     ← 现: bin/progress_template.py
│   │   ├── recover_leishen.sh
│   │   │     ← 现: bin/recover_leishen.sh
│   │   ├── run-agy-openab.sh
│   │   │     ← 现: bin/run-agy-openab.sh
│   │   ├── run-openab.sh
│   │   │     ← 现: bin/run-openab.sh
│   │   ├── set_captain.sh
│   │   │     ← 现: bin/set_captain.sh
│   │   ├── slack_attachment.py
│   │   │     ← 现: bin/slack_attachment.py
│   │   ├── slack_format.py
│   │   │     ← 现: bin/slack_format.py
│   │   ├── slack_http.py
│   │   │     ← 现: bin/slack_http.py
│   │   ├── slack_image_upload.py
│   │   │     ← 现: bin/slack_image_upload.py
│   │   ├── slack_resolve.c
│   │   │     ← 现: bin/slack_resolve.c
│   │   ├── sync_antigravity_to_webpools.py
│   │   │     ← 现: bin/sync_antigravity_to_webpools.py
│   │   ├── sync_onboarding.py
│   │   │     ← 现: bin/sync_onboarding.py
│   │   ├── sync_rules.sh
│   │   │     ← 现: bin/sync_rules.sh
│   │   ├── team_skill.py
│   │   │     ← 现: bin/team_skill.py
│   │   ├── thread_canvas.py
│   │   │     ← 现: bin/thread_canvas.py
│   │   ├── thread_index.py
│   │   │     ← 现: bin/thread_index.py
│   │   ├── thread_index.py.bak-20261017-1250
│   │   │     ← 现: bin/thread_index.py.bak-20261017-1250
│   │   ├── vhost-exec
│   │   │     ← 现: bin/vhost-exec
│   │   ├── vhost_hal.py
│   │   │     ← 现: bin/vhost_hal.py
│   │   ├── vhost_hal.py.bak-place-unit
│   │   │     ← 现: bin/vhost_hal.py.bak-place-unit
│   │   ├── vhost_hal.py.bak-probe-fix
│   │   │     ← 现: bin/vhost_hal.py.bak-probe-fix
│   │   ├── vhost_hal.py.bak-ssh-xdg
│   │   │     ← 现: bin/vhost_hal.py.bak-ssh-xdg
│   │   ├── vhost_worker_run.sh
│   │   │     ← 现: bin/vhost_worker_run.sh
│   │   ├── voice_cleanup.py
│   │   │     ← 现: bin/voice_cleanup.py
│   │   ├── voice_stt.py
│   │   │     ← 现: bin/voice_stt.py
│   │   ├── voice_stt.py.bak-20261017
│   │   │     ← 现: bin/voice_stt.py.bak-20261017
│   │   ├── wait-proxy-7890.sh
│   │   │     ← 现: bin/wait-proxy-7890.sh
│   │   ├── wait-proxy-7890.sh.bak-no-tun
│   │   │     ← 现: bin/wait-proxy-7890.sh.bak-no-tun
│   │   ├── wait-proxy-7890.sh.bak-notunoff-20261026152911
│   │   │     ← 现: bin/wait-proxy-7890.sh.bak-notunoff-20261026152911
│   ├── state/                               ← 现: state/
│   │   ├── accounts-status.json
│   │   │     ← 现: state/accounts-status.json
│   │   ├── accounts-status.json.lock
│   │   │     ← 现: state/accounts-status.json.lock
│   │   ├── acks.json
│   │   │     ← 现: state/acks.json
│   │   ├── acks.json.lock
│   │   │     ← 现: state/acks.json.lock
│   │   ├── activity_1793842633.676159.json
│   │   │     ← 现: state/activity_1793842633.676159.json
│   │   ├── agy-seen.json
│   │   │     ← 现: state/agy-seen.json
│   │   ├── agy-seen.json.lock
│   │   │     ← 现: state/agy-seen.json.lock
│   │   ├── antigravity/
│   │   │     ← 现: state/antigravity
│   │   ├── assignment_posted.json
│   │   │     ← 现: state/assignment_posted.json
│   │   ├── backchannel.json
│   │   │     ← 现: state/backchannel.json
│   │   ├── bot_ids.json
│   │   │     ← 现: state/bot_ids.json
│   │   ├── busy/
│   │   │     ← 现: state/busy
│   │   ├── captains.json
│   │   │     ← 现: state/captains.json
│   │   ├── captains.json.bak-20261017-1300
│   │   │     ← 现: state/captains.json.bak-20261017-1300
│   │   ├── captains.json.lock
│   │   │     ← 现: state/captains.json.lock
│   │   ├── captains.merge-done
│   │   │     ← 现: state/captains.merge-done
│   │   ├── chatgpt/
│   │   │     ← 现: state/chatgpt
│   │   ├── chatgpt-codex-new/
│   │   │     ← 现: state/chatgpt-codex-new
│   │   ├── chatgpt-codex-new-seen.json
│   │   │     ← 现: state/chatgpt-codex-new-seen.json
│   │   ├── chatgpt-codex-new-seen.json.lock
│   │   │     ← 现: state/chatgpt-codex-new-seen.json.lock
│   │   ├── chatgpt-seen.json
│   │   │     ← 现: state/chatgpt-seen.json
│   │   ├── chatgpt-seen.json.lock
│   │   │     ← 现: state/chatgpt-seen.json.lock
│   │   ├── claude/
│   │   │     ← 现: state/claude
│   │   ├── claude-seen.json
│   │   │     ← 现: state/claude-seen.json
│   │   ├── claude-seen.json.lock
│   │   │     ← 现: state/claude-seen.json.lock
│   │   ├── cursor/
│   │   │     ← 现: state/cursor
│   │   ├── cursor-seen.json
│   │   │     ← 现: state/cursor-seen.json
│   │   ├── cursor-seen.json.lock
│   │   │     ← 现: state/cursor-seen.json.lock
│   │   ├── cursor-seen.tmp105703
│   │   │     ← 现: state/cursor-seen.tmp105703
│   │   ├── cursor-seen.tmp108406
│   │   │     ← 现: state/cursor-seen.tmp108406
│   │   ├── cursor-seen.tmp2360977
│   │   │     ← 现: state/cursor-seen.tmp2360977
│   │   ├── cursor_cap60_test-seen.json
│   │   │     ← 现: state/cursor_cap60_test-seen.json
│   │   ├── cursor_cap60_test-seen.json.lock
│   │   │     ← 现: state/cursor_cap60_test-seen.json.lock
│   │   ├── cursor_cross_test-seen.json.lock
│   │   │     ← 现: state/cursor_cross_test-seen.json.lock
│   │   ├── debate/
│   │   │     ← 现: state/debate
│   │   ├── debate_gate/
│   │   │     ← 现: state/debate_gate
│   │   ├── debate_mode.json
│   │   │     ← 现: state/debate_mode.json
│   │   ├── debate_mode.json.lock
│   │   │     ← 现: state/debate_mode.json.lock
│   │   ├── dual_host_accounts.json
│   │   │     ← 现: state/dual_host_accounts.json
│   │   ├── memory_sync/
│   │   │     ← 现: state/memory_sync
│   │   ├── missed-mentions.json
│   │   │     ← 现: state/missed-mentions.json
│   │   ├── onboarding_sync.json
│   │   │     ← 现: state/onboarding_sync.json
│   │   ├── progress/
│   │   │     ← 现: state/progress
│   │   ├── side/
│   │   │     ← 现: state/side
│   │   ├── skill_captain_read.json
│   │   │     ← 现: state/skill_captain_read.json
│   │   ├── thread_index.json
│   │   │     ← 现: state/thread_index.json
│   │   ├── thread_index_pin_preview.json
│   │   │     ← 现: state/thread_index_pin_preview.json
│   │   ├── thread_names.json
│   │   │     ← 现: state/thread_names.json
│   │   ├── thread_names.json.lock
│   │   │     ← 现: state/thread_names.json.lock
│   │   ├── thread_rosters/
│   │   │     ← 现: state/thread_rosters
│   │   ├── turns/
│   │   │     ← 现: state/turns
│   │   ├── vhost_placement.json
│   │   │     ← 现: state/vhost_placement.json
│   │   ├── watchdog.json
│   │   │     ← 现: state/watchdog.json
│   │   ├── workbuddy/
│   │   │     ← 现: state/workbuddy
│   │   ├── workbuddy-seen.json
│   │   │     ← 现: state/workbuddy-seen.json
│   │   ├── workbuddy-seen.json.lock
│   │   │     ← 现: state/workbuddy-seen.json.lock
│   └── logs/                                ← 现: logs/
│
├── docs/                                    ← 现: docs/ + 建议迁入的架构 md
│   ├── BOT_DIR_INVENTORY.md
│   │     ← 现: docs/BOT_DIR_INVENTORY.md
│   ├── LAYOUT_AUDIT_TREE.md
│   │     ← 现: docs/LAYOUT_AUDIT_TREE.md
│   ├── OLD_PATH_SCAN.md
│   │     ← 现: docs/OLD_PATH_SCAN.md
│   ├── TARGET_DIR_LAYOUT.md
│   │     ← 现: docs/TARGET_DIR_LAYOUT.md
│   ├── TECH_FILE_ARCHITECTURE.md
│   │     ← 现: docs/TECH_FILE_ARCHITECTURE.md
│   ├── chatgpt-codex-new
│   │     ← 现: docs/chatgpt-codex-new
│
├── backups/                                 ← 现: backups/ 【PROTECTED 保留】
│
├── rules-next/                              【待定：并入 team/ 草稿或 backups】
│     ← 现: rules-next/
│
└── （仓库根上其它平铺项）【待定：迁入 bots/*/config 或 runtime】
    ├── _diag/
    │     ← 现: _diag/
    ├── agy-app.token
    │     ← 现: agy-app.token
    ├── agy-bot.token
    │     ← 现: agy-bot.token
    ├── agy-bot.token.bak-think16-identity
    │     ← 现: agy-bot.token.bak-think16-identity
    ├── agy-sessions.json
    │     ← 现: agy-sessions.json
    ├── agy-sessions.json.lock
    │     ← 现: agy-sessions.json.lock
    ├── antigravity.toml
    │     ← 现: antigravity.toml
    ├── antigravity.toml.bak-20261017-1930
    │     ← 现: antigravity.toml.bak-20261017-1930
    ├── antigravity.toml.bak-maxturns-20261111101129
    │     ← 现: antigravity.toml.bak-maxturns-20261111101129
    ├── antigravity.toml.bak-pt9u-stream
    │     ← 现: antigravity.toml.bak-pt9u-stream
    ├── bot-groups.json
    │     ← 现: bot-groups.json
    ├── bot-groups.json.bak-20261027113734
    │     ← 现: bot-groups.json.bak-20261027113734
    ├── bot-groups.json.bak-20261027114848
    │     ← 现: bot-groups.json.bak-20261027114848
    ├── bot-groups.json.bak-pre-workbuddy
    │     ← 现: bot-groups.json.bak-pre-workbuddy
    ├── bot-suffix.txt
    │     ← 现: bot-suffix.txt
    ├── bots.json
    │     ← 现: bots.json
    ├── bots.json.bak-20261028-cleanup
    │     ← 现: bots.json.bak-20261028-cleanup
    ├── bots.json.bak-20261103_094708
    │     ← 现: bots.json.bak-20261103_094708
    ├── bots.json.bak-before-codex-new-20261112
    │     ← 现: bots.json.bak-before-codex-new-20261112
    ├── bots.json.bak-pre-wbai-slack-20261112-113052
    │     ← 现: bots.json.bak-pre-wbai-slack-20261112-113052
    ├── broadcast-fanout-seen.json
    │     ← 现: broadcast-fanout-seen.json
    ├── canvas-bridge-state.json
    │     ← 现: canvas-bridge-state.json
    ├── chatgpt-app.token
    │     ← 现: chatgpt-app.token
    ├── chatgpt-bot.token
    │     ← 现: chatgpt-bot.token
    ├── chatgpt-codex-new-app.token
    │     ← 现: chatgpt-codex-new-app.token
    ├── chatgpt-codex-new-bot.token
    │     ← 现: chatgpt-codex-new-bot.token
    ├── chatgpt-codex-new-sessions.json
    │     ← 现: chatgpt-codex-new-sessions.json
    ├── chatgpt-codex-new-sessions.json.lock
    │     ← 现: chatgpt-codex-new-sessions.json.lock
    ├── chatgpt-codex-new.toml
    │     ← 现: chatgpt-codex-new.toml
    ├── chatgpt-sessions.json
    │     ← 现: chatgpt-sessions.json
    ├── chatgpt-sessions.json.lock
    │     ← 现: chatgpt-sessions.json.lock
    ├── chatgpt.toml
    │     ← 现: chatgpt.toml
    ├── chatgpt.toml.bak-20261017-1930
    │     ← 现: chatgpt.toml.bak-20261017-1930
    ├── chatgpt.toml.bak-maxturns-20261111101129
    │     ← 现: chatgpt.toml.bak-maxturns-20261111101129
    ├── chatgpt.toml.bak-pt9u-stream
    │     ← 现: chatgpt.toml.bak-pt9u-stream
    ├── clash-gemini/
    │     ← 现: clash-gemini/
    ├── claude-app.token
    │     ← 现: claude-app.token
    ├── claude-bot.token
    │     ← 现: claude-bot.token
    ├── claude-sessions.json
    │     ← 现: claude-sessions.json
    ├── claude-sessions.json.lock
    │     ← 现: claude-sessions.json.lock
    ├── claude.toml
    │     ← 现: claude.toml
    ├── claude.toml.bak-20261017-1930
    │     ← 现: claude.toml.bak-20261017-1930
    ├── claude.toml.bak-maxturns-20261111101129
    │     ← 现: claude.toml.bak-maxturns-20261111101129
    ├── claude.toml.bak-pt9u-stream
    │     ← 现: claude.toml.bak-pt9u-stream
    ├── cursor-app.token
    │     ← 现: cursor-app.token
    ├── cursor-bot.token
    │     ← 现: cursor-bot.token
    ├── cursor-openab.log
    │     ← 现: cursor-openab.log
    ├── cursor-openab.pid.old-bare
    │     ← 现: cursor-openab.pid.old-bare
    ├── cursor.toml
    │     ← 现: cursor.toml
    ├── cursor.toml.bak-20261017-1930
    │     ← 现: cursor.toml.bak-20261017-1930
    ├── cursor.toml.bak-20261101-2222
    │     ← 现: cursor.toml.bak-20261101-2222
    ├── cursor.toml.bak-maxturns-20261111101129
    │     ← 现: cursor.toml.bak-maxturns-20261111101129
    ├── cursor.toml.bak-pt9u-stream
    │     ← 现: cursor.toml.bak-pt9u-stream
    ├── cursor.toml.bak.20261103-oom
    │     ← 现: cursor.toml.bak.20261103-oom
    ├── E2E-30-PLAN.md
    │     ← 现: E2E-30-PLAN.md
    ├── E2E-30-RESULTS.md
    │     ← 现: E2E-30-RESULTS.md
    ├── FIXLOG-20261026.md
    │     ← 现: FIXLOG-20261026.md
    ├── gamepc-credentials/
    │     ← 现: gamepc-credentials/
    ├── gemini-bot.token
    │     ← 现: gemini-bot.token
    ├── geminiweb-bot.token
    │     ← 现: geminiweb-bot.token
    ├── geminiweb.toml
    │     ← 现: geminiweb.toml
    ├── gmail/
    │     ← 现: gmail/
    ├── grok-bot.token
    │     ← 现: grok-bot.token
    ├── grokbot-bot.token
    │     ← 现: grokbot-bot.token
    ├── host-prefix.txt
    │     ← 现: host-prefix.txt
    ├── mention-followup-state.json
    │     ← 现: mention-followup-state.json
    ├── OPENAB_CHATGPT_ALIGN_PLAN.md
    │     ← 现: OPENAB_CHATGPT_ALIGN_PLAN.md
    ├── RESIDENTIAL_CF_WIRING.md
    │     ← 现: RESIDENTIAL_CF_WIRING.md
    ├── scripts/
    │     ← 现: scripts/
    ├── server.log
    │     ← 现: server.log
    ├── server.py
    │     ← 现: server.py
    ├── skills/
    │     ← 现: skills/
    ├── slack-manifest-antigravity.json
    │     ← 现: slack-manifest-antigravity.json
    ├── slack-manifest-chatgpt.json
    │     ← 现: slack-manifest-chatgpt.json
    ├── slack-manifest-claude.json
    │     ← 现: slack-manifest-claude.json
    ├── slack-manifest-cursor.json
    │     ← 现: slack-manifest-cursor.json
    ├── slack-step-failed.png
    │     ← 现: slack-step-failed.png
    ├── state.json
    │     ← 现: state.json
    ├── tests/
    │     ← 现: tests/
    ├── tools/
    │     ← 现: tools/
    └── … +7 项
```

---

## 审核时请逐项打勾

1. `team/constitution` 里列出的每个 `rules/*` 是否同意归类？
2. `team/leader` 是否只保留两份队长文件？默认队长名留/废？
3. `team/skills` 是否接受现有全部 `.agents/skills/*`？有无要删的旧技能？
4. `threads/` 四分法（memories/ledgers/progress/artifacts）是否同意？
5. 每个 `bots/<名>` 下「未归类项」要放 config、runtime 还是删？
6. 仓库根平铺的 `*.toml` / `*.token` / 报告 md 迁到哪里？

你回复「通过」或按编号改意见后，再开始搬家与改旧路径。

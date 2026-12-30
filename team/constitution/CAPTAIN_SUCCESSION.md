# 队长顺位继承（防误判版 · 2026-11-22）

## 会不会误判？

**会。** 早期版本曾因 `bots.json` unit 名过期，把活着的 Antigravity 判成 `unit_inactive` 并误提拔。已禁止「单拍即提拔」。

## 防误判铁律（现行）

1. **连续确认**：同一 origin 连续 `CONFIRM_STRIKES` 拍（默认 **5 分钟**）都 `hard_dead` 才提拔。
2. **双信号 hard_dead**：
   - unit 真挂；或
   - unit 在，但 Socket 挂 **且** `auth.test` 也失败。
3. **auth.test 一票否决误杀**：token 还能调 Slack → **绝不**因 journal 噪音提拔。
4. **心跳单独不算死**：只作辅助，不能单独触发继承。
5. **SUSPECT 阶段**：只写 `logs/captain_succession.log` + state，**不改** `captains.json`、不发继承公告。
6. 提拔冷却默认 10 分钟。

环境变量：
- `CAPTAIN_CONFIRM_STRIKES=5`
- `CAPTAIN_SUCCESSION_SAFE=1`（设 `0` 才允许单拍提拔，危险）
- `CAPTAIN_PROMOTE_COOLDOWN=600`

## 代码

- 监视器：`bin/captain_succession.py`
- 队长 API：`bin/captains.py`（`promote_successor` / `write_heartbeat`）
- 顺位：`team/constitution/SUCCESSION_ORDER`
- timer：`captain-succession.timer`

## 继承后必须就职（2026-11-22 · 新队长开场）

只改 `captains.json` / 在旧串 @ 一下 = **无效继承**。

提拔成功后立刻调用 `inaugurate_successor`（内含 `wake_successor_to_resume`）：

1. **新开** `#bot-backchannel` 协作串（`ensure_open(..., force_new=True)`）——新队长新开场，不挂旧串名
2. 开场同一调用内发出**队长拆分 ≥2 + 征求补充**（代码强制首发）
3. **人类串**必须收到可点链接（`_announce_in_human` + 顺位提示）
4. 旧协作串留移交指针 → 新串
5. 由另一名存活 bot 在**新串**原生 `@新队长` 强制续跑（按阶段：催补/纳入/定稿）
6. 禁止只回执不推进；写心跳

OpenAB `allow_bot_messages=mentions` 靠第 5 步给新队长开真干活回合。

## 团队成员必须随继承移交（2026-11-22）

新队长开场时必须携带上一任场的 `team_uids`（`bc.effective_team_uids`）：
1. 写入开场 seed 的「当前团队成员为 …」
2. 传给 `ensure_open(..., team_uids=)`
3. 写入续跑令，禁止新队长擅自换成另一套名单

## 交接时成员状态 + 修理工只检不修（2026-11-22）

`inaugurate_successor` 必须：
1. 继承人类锁定的临时团队（优先 `THREAD_*_TEAM.json` / `do_not_use_default_roster`，其次上一任 `team_uids`）；**禁止**把 `detect_roster` 的全机存活名单写成新团队
2. 调用 `repairman.detect_roster(team_uids)`（**只检测，不新开修理场**）
3. 仅从**已锁定的指定成员**里过滤掉确认不工作的人；不得用存活扫描扩编或换成雷神默认全员
4. 开场 seed 写入「当前团队成员为 …」（仅锁定名单）+「成员状态交接」
5. `debate.py` / ACP 提示词 / `opener_mentions` 一律以锁定花名册为准；`TEAM.json` 的 `members` 与 `team` 两键等价

## 就职首条人类回执（2026-11-22 晚 · 管理员）

`inaugurate_successor` 在人类串只发**一条**由**新任队长身份**发出的就职回执，格式固定：

1) 新任队长主场协作串（#bot-backchannel，与人类串不同频道）——主题讨论唯一入口  
2) 修理工旁路串（若已触发；未触发写「无」）——只修 bot，不是主题  
3) 上一任主场旧串（只读对照，可选）

回执必须写清：接替谁、锁定议题 1..n、已完成、接下来做什么、团队成员。  
禁止：成员代报、只丢无编号裸链接、把修理串标题当成主场汇报。  
`wake_successor_to_resume` 不再往人类串发第二条短链（只在 BC 内 @ 新队长）。


## 副队长监管（2026-11-22 17:00）

- 法定副队长：`team/constitution/VICE_CAPTAIN`（当前 `cursor`）
- 人类点名队长时必须披露副队长；可另点名更换
- 软停摆：`CAPTAIN_SOFT_STALL_SEC` 默认 **300 秒**；确认拍默认 **3**
- 进度条唤醒耗尽 → `escalate_to_deputy` → 顺位监视器提拔副队长续跑主场
- 坚决禁止队长带领的团队空转；副队长接任后只续主场议题，不改成修理旁路

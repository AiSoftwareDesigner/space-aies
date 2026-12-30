# 修理工机制（2026-11-22）

## 目标

只要还有 **至少一个 bot 存活**，就必须有一名 **修理工**（可顺位继承）。

## 流程

1. 定时扫描：写出 `state/repairman.json` 的 `alive` 列表（unit + socket + auth）。
2. 指定修理工：按 `REPAIRMAN_ORDER` 在存活列表中取第一名；原修理工挂了则顺位继承。
3. 协作/辩论进行中（`awaiting_*` / `dispatching`）：若场内团队成员有人 **hard_dead**，且尚无针对该 bot 的开放修理场：
   - 由现任修理工 **新开** `#bot-backchannel` 修理会话
   - 标题：`【修理工】修复 <dead_bot> …`
   - 人类串发链接；开场拆分围绕「定位故障 / 修复或热备 / 验证归队」
   - 团队成员沿用原场 `team_uids`（去掉已死 bot，加入修理工若缺失）

## 与队长顺位的关系

- 队长顺位：`SUCCESSION_ORDER` + `captain_succession.py`（必须携带上一任 `team_uids`）
- 修理工顺位：`REPAIRMAN_ORDER` + `repairman.py`
- 两者独立；存活极少时同一 bot 可身兼两职

## 代码

- `bin/repairman.py`
- timer：`repairman.timer`（默认 1 分钟）

## 成员失能：踢出改派 + 修理工（2026-11-22）

当队长反复 @ 同一成员，但对方连续 **N 次**（默认 3，`MEMBER_IMPAIR_STRIKES`）只有：

- 固定 FRIENDLY / TIMEOUT 回执
- 地区资格 / 无可选账号等罐头错误
- 空回 / 无「补充：」「没问题」等实质内容

则 **不得死等**：

1. 将该成员移出本场 `team_uids`（本场少一人继续）
2. 在协作串公告改派，@ 其余存活成员接手
3. 触发修理工新开修理会话（旁路修复）

实现：`bin/member_impairment.py`（由 `repairman.timer` 每分钟调用）

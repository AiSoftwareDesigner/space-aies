# 各 bot 通道账号保活巡检

什么时候读：有人说「账号保活检测」「查一下各 bot 账号还活着没」「某 bot 说账号不在线」时。路径相对 `~/ai-group-chat/`。

## 通用规则

- 不要只凭 `logs/*-adapter.log` 的历史旧报错判死活；每个通道都要交叉核验三样：实时 systemd 服务状态、真实网关/代理链路、该通道自己的账号池状态文件。
- user 级服务命令要带环境变量：
  ```bash
  XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus systemctl --user status <unit>
  ```
- 服务名按本机 `systemd/` 和 `rules/BOTS.md` 为准，下面写的是源文件记录的名字。

## 逐个通道

| 通道 | 检测方法 | 异常时 |
|---|---|---|
| Antigravity(agy) | 只用 `python3 agy/accounts.py status`（或 stat ECS 票文件）；禁止 `health` / `check` | `journalctl --user -u openab-agy.service`；必要时重启 `openab-agy.service` |
| Cursor | 网关链路见 `infra-hosts` 技能的「Cursor 网关 cgw」一节（`cgw-agent` 状态、`/etc/hosts`、`CURSOR_ROUTE`） | 重启 `openab-cursor.service` |
| ChatGPT/Codex 软件 | `python3 chatgpt/accounts.py status`；状态文件 `chatgpt/state/accounts-status.json`；不要再用已废弃的旧第三方 API | 重启 `openab-chatgpt.service`；票的问题按 SKILL.md 和 chatgpt-account-pool 技能处理 |
| Gemini 网页版 | `python3 geminiweb/accounts.py status`；核对 `geminiweb/state/models.json` 只含 `["3.8 Flash", "3.1 Pro", "4 Argon"]`（剔除 `3.5 Flash-Lite` 脏缓存），`4 Argon` 优先，降级到 `3.8 Flash` | 服务 `openab-geminiweb@gemini-web1.service` |
| ChatGPT 网页版 | 服务 `openab-chatgptweb@chatgpt-web1.service`；Chrome profile 池；Web 代理 `10809`，连接重置时自动回退 `7890` | 按 SKILL.md「网页版池要点」 |
| Claude / Grokbot | `state/accounts-status.json` 里的 `claude.main` / `grokbot.main`；Grokbot 服务 `openab-grokbot@pro2.service`、`openab-grokbot@pro3.service` | 重启对应服务 |
| DeepSeek 网页版 | 服务 `openab-deepseekweb@deepseek-web1.service` | 重启对应服务 |

## 汇报

- 每个通道写清：检测命令、实际输出要点、结论（正常 / 本地假红 / ECS 真废 / 服务挂了）。
- 账号池结论以 ECS reconcile 后的结果为准，不要用未校准的本地红灯吓人。

## 假红
见同目录 `false-red-ecs-reconcile.md`（HARD）。查状态禁止只数本地绿灯。

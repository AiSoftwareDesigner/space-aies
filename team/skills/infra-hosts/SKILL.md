---
name: infra-hosts
description: 多机运维：雷神（ControlNode）、ThinkBook、GamePC 三台主机的登录入口（Tailscale SSH、局域网备用、向日葵）、跨机文件访问与身份标注、Clash 代理与 DNS、Slack 直连预加载、user systemd 与 watchdog、雷神 Cursor 本机网关 cgw、跨机同步与健康巡检、置顶看板、bot 系统架构与并发指标、管理员背景资料，以及用 Lark MCP 读飞书 Wiki/云文档/多维表格。要登录或操作另一台机器、排查网络/代理/本地服务、读飞书链接时使用。触发词：雷神、ControlNode、ThinkBook、think16、leishen、GamePC、SSH、登录雷神、连不上、Tailscale、远程主机、跨机、双机、代理、Clash、Mihomo、7890、DNS、systemd、watchdog、向日葵、cgw、网关、Cursor 网关、CURSOR_ROUTE、飞书 Wiki、飞书文档、飞书链接、读飞书、wiki token、131006、多维表格、系统架构、并发、64 串、旁路、置顶看板、thread_index、广播、@all、groups.json、管理员背景、管理员的项目。
---

# 多机运维

路径一律相对 `~/ai-group-chat/`（项目根）。所有密码、远控码、token 见本机，不写进技能、不贴进 Slack。bot 名册以 `rules/BOTS.md` 为准；队长由人类在本串点名，没有任何主机的默认队长。

## 主机一览

| 主机 | 主机名 | 地址 | 说明 |
|---|---|---|---|
| 雷神 | `control-node-01`（Tailscale MagicDNS 小写 `control-node-01`） | Tailscale `100.64.0.10`；局域网 `192.168.1.10:22` | Linux x86_64；项目根 `~/ai-group-chat`；桌面会话 `DISPLAY=:0`；技能仓库 `/data/antigravity-skills` |
| ThinkBook | `workstation-01` | Tailscale `100.64.0.11` | Linux x86_64；本机 tailscaled 用户态 socket `~/.local/share/tailscale/tailscaled.sock` |
| GamePC | — | — | Windows 主机，运维细节见仓库 `antigravity-skills/.cursor/skills/slack-bot/gamepc/SKILL.md` |

- 雷神旧局域网 IP `192.168.1.33` 已失效，禁止再用。
- ThinkBook 内存和 CPU 弱于雷神：重计算、重度推理、数据清洗主要放雷神。
- 视频资产分布：雷神 `/data/antigravity-skills/` 下有 `video-maker`、`video-production-skill`、`video-use`、`xiangongyun-video-studio`、`runninghub-video-studio`、`storyboard-remake`、`capcut`、`opencut`；ThinkBook 有 `hyperframes`、`hyperframes-creative`、`hyperframes-animation`、`faceless-explainer`。跨机做视频时按任务调用两边的资产，路径前标主机。
- 每台机还有一份专属运维技能：`slack-bot/leisheng/`（雷神）、`slack-bot/think16/`（ThinkBook）、`slack-bot/gamepc/`，都在仓库 `antigravity-skills/.cursor/skills/` 下。

## 登录雷神

首选 Tailscale SSH，在 ThinkBook 上执行：

```bash
# 交互登录
~/.local/bin/tailscale ssh ubuntu@control-node-01
# 非交互执行
~/.local/bin/tailscale ssh ubuntu@control-node-01 'bash -lc "<remote command>"'
```

- ThinkBook 的 `~/.local/bin/tailscale` 是包装脚本，已经自带 `--socket=~/.local/share/tailscale/tailscaled.sock`。不要再给它加 `--socket`，否则报 `flag provided multiple times`。要显式指定 socket 就直接调 `~/.local/bin/tailscale.bin --socket=/home/ubuntu/.local/share/tailscale/tailscaled.sock ssh ...`。
- 跨网段、外出、自动化一律走 Tailscale；只有同局域网且 Tailscale 不可用时，才用局域网 OpenSSH `ubuntu@192.168.1.10`（端口 22，凭据见本机）。
- 这条通路可用就视为已通；禁止另造 host/port/用户，禁止说「不会连雷神」。

其它方向和备用通道：

- 雷神 → ThinkBook：`ssh -o StrictHostKeyChecking=no ubuntu@100.64.0.11 "<cmd>"`。
- 跨机传文件：走上面的 Tailscale SSH/SCP；局域网备用时用 `rsync -avz --timeout=15 -e "ssh -o StrictHostKeyChecking=no" <本地路径> ubuntu@192.168.1.10:<远端路径>`。
- 向日葵（Sunlogin）备用：本地 `127.0.0.1:8908` REST 接口（MCP 服务），图形 VNC 端口 `5901`，用于图形会话穿透和桌面自愈；远控识别码和免密凭据见本机。

## 跨机身份与文件归属

- `*-think16` 后缀的 bot 跑在 ThinkBook，`*-leishen` 跑在雷神，`*-gamepc` 跑在 GamePC。先认清自己在哪台机。
- 跨机读、写、调用文件时，在路径前标明主机，例如 `[think16] workspace/...`、`[leishen] workspace/...`、`[leishen] /data/antigravity-skills/...`。
- 访问对方主机的文件必须走 Tailscale SSH/SCP；不要把对方路径当本机路径用（会 `No such file or directory`）。
- 双机组成同一个 Tailscale 网，文件可以互通，但每条结论都要写清是哪台机上的文件。
- 跨机合作时，辩论和签字成员以当前任务实际指派的团队为准，不默认套用单机固定名单（流程本身见辩论技能）。

## 代理与网络

- 通用出海代理：Clash/Mihomo `http://127.0.0.1:7890`，出口为阿里云新加坡。
- Web 专用代理：`http://127.0.0.1:10809`；遇到 `ERR_CONNECTION_RESET` 时代码会自动回退到 `7890`。
- Mihomo 把系统 DNS 劫持到 `198.18.0.2`，`slack.com` 会解析成 `SERVFAIL`。所有直连 Slack Socket Mode 的 systemd 单元必须在 drop-in 里配置（systemd 不展开 `~`，写成绝对路径）：
  ```ini
  Environment=BOTS_PROXY=http://127.0.0.1:7890
  Environment=http_proxy=http://127.0.0.1:7890
  Environment=https_proxy=http://127.0.0.1:7890
  Environment=LD_PRELOAD=<项目根绝对路径>/bin/libslack_resolve.so
  ```
- ECS 服务器上没有本机 `7890`，在 ECS 跑的脚本要走 direct（见 `account-pools` 技能）。

## 雷神 Cursor 本机网关 cgw

- `cgw-agent` 是系统级服务（不是 user 单元），监听 `127.1.1.5:443`。查看：`systemctl status cgw-agent`。
- `/etc/hosts` 把 `api2.cursor.sh` 等一批 `*.cursor.sh` 域名指向 `127.1.1.5`。查看：`grep cursor.sh /etc/hosts`。
- 网关按进程名分流：名为 `cursor` 的进程走网关号池；名为 `node` 的进程直连（用 `~/.config/cursor/auth.json`）。
- Cursor bot 启动脚本 `bin/cursor-acp.sh` 用 `CURSOR_ROUTE` 选路，默认 `direct`：
  - `direct`（默认）：用当前 CLI 安装的 `node`，设代理 `BOTS_PROXY`（默认 `http://127.0.0.1:7890`）。
  - `gateway`：用 `bin/cursor`（拷贝出的 node 二进制，进程名为 cursor），清掉所有代理并设 `NO_PROXY='*'`，命中 hosts → cgw。
- 脚本会把 `grok*` 模型改成 `auto`；必须经 `bin/run-openab.sh` 启动（HOME 不在 `state/<bot>` 下会拒绝）。
- Cursor bot 异常时先查上面三项，再重启 `openab-cursor.service`。

## 本机服务运维

- 管 user 级单元必须带环境变量：
  ```bash
  XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus systemctl --user <command>
  ```
- Watchdog：`bin/openab_watchdog.py` 每 2 分钟巡检一次单元状态和 Socket 存活；状态 `state/watchdog.json`，日志 `logs/watchdog.log`。
- 雷神工具链：保证 `ln -sfn /home/ubuntu/.local /data/home/ubuntu/.local` 存在，`agy`、`codex`、`claude`、`cursor` 二进制才能找到。
- sudo 等系统凭据见本机，不写进技能。
- 置顶看板（现行机制，免费，不用 Canvas）：`openab-thread-index.service` 跑 `bin/thread_index.py`，默认 `THREAD_INDEX_OUTPUT=pin`，用 `chat.postMessage` + `pins.add` 发一条频道置顶消息，之后 `chat.update` 原位刷新。内容：用「命名：」改过名的消息串目录（名字、打开链接、队长、状态、最后更新）、未读计数 `🔴 新 N`（人类进串发消息或点表情后清除）、账号池本地与 ECS 对账排序。不要把 `THREAD_INDEX_OUTPUT` 改成 `canvas` 或 `both`。2026-11-14 看到 ThinkBook 上这个单元是 disabled，用之前先在本机 `systemctl --user` 核对。
- 广播与分组呼叫服务 `openab-broadcast-fanout`（`bin/broadcast_fanout.py`）和分组名单 `rules/groups.json` 的说明见 `rules/BOTS.md`；`groups.json` 被多个脚本读取，同步和清理时不得删。

## 系统架构与验收标准

bot 网关、会话并发、旁路线程池、线程记忆写入、异常自愈的设计指标（每 bot 64 串并发、串内 16 旁路、记忆原子写、超时熔断等），改适配器或评估架构时读 `references/system-architecture.md`。上线验收打靶见 `bot-qa-testing` 的套件 C。

## 管理员资料

管理员的工作背景、主工程和项目摘要见 `references/owner-profile.md`（只供理解上下文，不是待办）。

## 跨机同步与健康巡检

1. 先确认两台机的代码仓库与凭据镜像对齐（账号池凭据只按 `account-pools` 技能的 pull 规则走，不手工拷票）。
2. 同步 `rules/`（含 `groups.json`）。
3. 同步 `bin/`（含 `sync_onboarding.py`、`sync_rules.sh`、`debate.py`、`slack_format.py`）。
4. 在雷神执行 `bin/sync_onboarding.py --sync`。
5. 重载 systemd，跑 `verify.sh` 自检，必须 0 阻断：
   ```bash
   ~/.local/bin/tailscale ssh ubuntu@control-node-01 'bash /data/antigravity-skills/slack-bot/leishen/verify.sh'
   ```

## 读飞书 Wiki / 云文档

1. 授权：`bash ~/.codex/skills/feishu-mcp-auth/scripts/ensure_feishu_auth.sh`；探针必须 `useUAT: true`。UAT 过期就把脚本打印的 `localhost:3000/authorize` 链接发给人类，在浏览器里点允许（SSH 场景先 `ssh -L 3000:localhost:3000 <主机>`）。
2. `/wiki/<TOKEN>` 链接：先 `wiki_v2_space_getNode`（`obj_type=wiki`，`useUAT=true`）拿 `obj_token` 和 `obj_type`。
3. docx：`docx_v1_document_rawContent`（`document_id=obj_token`，`useUAT=true`）；多维表格走 `bitable_v1_*`。
4. 禁止用 `useUAT:false` 读受限 Wiki（稳定报 `131006 tenant needs read permission`，不是文档坏了）。
5. 丢掉链接 query 里的一次性参数，只用路径里的稳定 token。

常用知识库链接、排障表、落盘约定见 `references/feishu-wiki.md`。完整操作手册见 `agy/skills/feishu-wiki-access/SKILL.md`。

设计、评审、执行测试或分析硬件瓶颈前，先读这些固定页，对齐模块性能边界，不要把硬件正常拒绝当成组件缺陷：
- QA 空间主页：https://wiki.example.com/wiki/P96gw8z45iHbBqkeuv9cWVEfnyg
- 测试报告汇总之门：https://wiki.example.com/wiki/Y0a1ww9qXiOlqMkAaWccYqu4nGh
- 规范与指南：https://wiki.example.com/wiki/JmOhwJ2a2icWXVkT5vfc6NhDnGb
- 硬件模块性能规范与覆盖度讨论：https://wiki.example.com/wiki/Ooq8wQaPWiqxWRkSWkLcWntYnlH

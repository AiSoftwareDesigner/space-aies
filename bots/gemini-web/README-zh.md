# Gemini 网页版 Slack bot（geminiweb）

用 Playwright 驱动 **gemini.google.com 网页**（不是 Gemini CLI），适合“网页能登录、CLI 受限”的账号。
每个 Google 账号一个持久化浏览器配置 `profiles/<账号>/`；每个 Slack 应用一个进程 `openab-geminiweb@<应用>`，
一个账号同一时间只开一个浏览器（文件锁），请求排队串行处理。

## Mia 需要做的 3 步（第一个账号 acct1 → Slack 应用 gemini-web1）

1. **建 Slack 应用**：https://api.slack.com/apps → Create New App → From a manifest → 选工作区 →
   粘贴 `~/openab-scheme1/geminiweb/manifests/slack-manifest-gemini-web1.json` → Create → Install to Workspace。
   - Basic Information → App-Level Tokens → Generate（scope 选 `connections:write`）→ 复制 `xapp-...`
   - OAuth & Permissions → 复制 Bot User OAuth Token `xoxb-...`
2. **登录 Gemini**（在本机桌面上运行，会弹出可见的 Chrome 窗口；密码/两步验证只由你在窗口里输入）：
   ```bash
   ~/openab-scheme1/geminiweb/login.sh acct1
   ```
   登录后确认能看到 Gemini 输入框，**关闭浏览器窗口**；脚本会自动检测无头/隐藏桌面模式（打印 `使用模式: headless` 或 `xvfb`）。
3. **写入 token 并启动**（token 输入不回显）：
   ```bash
   ~/openab-scheme1/geminiweb/add_app.sh gemini-web1 acct1
   ```
   然后在频道里 `/invite @gemini-web1`，@ 它提问测试。

## 行为
- @ 提及 → 加 👀 → 用线程上下文（首轮附一句简短团队约定）在该线程对应的 Gemini 对话里提问
  （每个 Slack 线程一个 Gemini 对话，URL 存 `state/threads.json`，后续只发新消息）→ 等待回答完成
  （停止按钮消失且文本稳定）→ 转成 Slack Markdown 回帖 → 👀 换成 ✅。失败换成 ⚠️。
- 检测到未登录 / 人机验证 / 额度用尽 / 地区或浏览器被拒 / 超时：在线程里发一条简短中文提示，
  同类提示 6 小时内只发一次（`state/notices.json`），并记日志 `apps/<应用>/relay.log`。
- 浏览器走代理 `127.0.0.1:7890`（`GEMINIWEB_PROXY` 可改，置空则直连）；使用本机 `google-chrome`。
- 没有 token 时 unit 不会启动（`ConditionPathExists`）；watchdog 只在 token 存在后看护它。

## 常用命令
```bash
cd ~/openab-scheme1/geminiweb
python3 geminiweb.py check acct1          # 检查登录状态并选模式
python3 geminiweb.py ask acct1 "你好"      # 不经 Slack 直接测一问（需先停 unit，避免抢浏览器）
systemctl --user status openab-geminiweb@gemini-web1
tail -f apps/gemini-web1/relay.log
```
再加账号：`login.sh acct2`，建新 Slack 应用（复制 manifest 改名），`add_app.sh gemini-web2 acct2`，
并把 `gemini-web2` 加到 `bin/openab_watchdog.py` 的 `GEMINIWEB_APPS`。

## 文件
`web.py`（页面驱动 + HTML→Markdown + 状态判定）、`relay.py`（Socket Mode）、`geminiweb.py`（login/check/ask）、
`login.sh`、`add_app.sh`、`config.json`（应用→账号）、`profiles/`（登录 cookie，勿外传）、`apps/<应用>/*.token`（600）、
`tests/test_geminiweb.py`。

## 本机文件只读访问（files.py）
两种方式，默认整台机器可读（`/`），但敏感文件始终拒绝：
1. **消息里直接写路径**：`~/x/a.py`、`/etc/hosts`、相对 `base`（默认 `~/openab-scheme1`）的 `rules/` 等。
   文件带行号内联（单文件 60KB、总量 180KB 上限，超出提示用 `READ 路径 起-止` 续读）；目录给 2 层树 + README 等关键文件。
2. **Gemini 自己读**：每个新对话开头告诉 Gemini 可只回复
   ```tool
   LIST <目录>
   READ <文件> [起-止]
   GREP <正则> <路径>
   FIND <通配符> <目录>
   ```
   中继只读执行（不执行命令、不写文件），结果作为下一条消息发回同一 Gemini 对话；最多 8 轮 / 15 分钟，然后要求给最终答案。
   线程里有一条会被编辑的进度消息「🔎 正在阅读：…」。

配置在 `config.json` 的 `"files"`：`allow_roots`、`deny_globs`、`base`、`file_max`、`total_max`、`max_rounds`、`time_budget`。
默认拒绝：`**/.env*`、`*token*`、`*.token`、`*secret*`、`*.pem`、`*.key`、`id_rsa*`、`~/.ssh/**`、`~/.gnupg/**`、
`**/webhook.json`、`**/accounts.json`、浏览器配置（`geminiweb/profiles/**`、`~/.config/google-chrome/**`、`~/.mozilla/**` 等）、
`~/.config/*/Cookies`、`/proc`、`/sys`、`/dev`，以及二进制文件。先解析软链接再判断。
每次访问记录在 `apps/gemini-web1/file-access.log`（命令行测试记在 `apps/cli/file-access.log`）。
命令行测试：`systemctl --user stop openab-geminiweb@gemini-web1; python3 geminiweb.py ask acct1 "问题"; systemctl --user start openab-geminiweb@gemini-web1`

## 模型 / 强度
Gemini 网页模型菜单（2026-10-16 acct1 实测）：`3.5 Flash-Lite`、`3.8 Flash`、`3.1 Pro`、`4 Argon`；
「思考等级」子菜单：低 / 中 / 高（越南语界面显示 Thấp / Trung bình / Cao）。
- 每个应用的默认值在 `config.json` → `apps.<应用>`：当前 `gemini-web1` = `Gemini 4`（匹配到 **4 Argon**）+ `medium`。
  也可用 `./accounts.py model gemini-web1 "4 Argon" --strength medium` 修改。
- 在 Slack 线程里 @gemini-web1：
  - `模型：Pro`（模糊匹配：`Gemini 4`/`4`/`argon`、`pro`、`flash`、`flash-lite`…）→ ✅，只影响本线程
  - `强度：低` / `中` / `高` → ✅
  - `模型列表` → 回复可选模型、强度和本线程当前设置
  命令后面可以接着写问题，同一条消息里先改设置再提问。设置存在 `state/thread-settings.json`。
- 每个新 Gemini 对话（以及设置改变时）先在菜单里选好并回读校验；控件不在或没选上会照常回答，并在线程里提示一次（6 小时内不重复）。

## 本地记忆（与 Google 账号无关）
每个 Slack 线程一份 `state/memory/<应用>_<频道>_<线程>.jsonl`：用户问题、Gemini 回答、读过的文件。
当本线程必须开新的 Gemini 对话（换账号、对话链接失效、首次）时，先发一段「本地记忆」：
较早轮次摘要 + 最近 6 轮原文 + 读过的文件清单（上限 12000 字）。

## 多账号（账号池）
`config.json`：`accounts`（顺序即优先级）、`bindings`（应用 → 账号或账号列表）、`shared`（可被多个应用共用的账号）。
- 应用只用自己绑定的账号；不够时只用**空闲**账号（不属于其他应用，除非在 `shared` 里），并记住这个替补；原账号恢复后释放。
- 页面判定：额度用尽 → 冷却 `quota_cooldown_min`（默认 180 分钟）；未登录/人机验证/地区或浏览器被拒 → `invalid_cooldown_min`（默认 360 分钟）后重试；超时/出错 → 不改状态。
- 每个账号一个登录配置 `profiles/<账号>/`。

加第二个账号（例 acct2 作为 gemini-web1 的备用）：
```bash
cd ~/openab-scheme1/geminiweb
./accounts.py add acct2 --bind gemini-web1   # 或不 --bind，作为空闲备用
./login.sh acct2                              # 在弹出的 Chrome 里本人登录，然后关窗
./accounts.py status
```
其它：`./accounts.py bind <应用> <账号> [--share]`、`unbind`、`share <账号> [--off]`、`enable|disable|remove <账号>`、`check <账号>`（先停用该账号的 unit）。

## 账号池（2026-10-16 起，与 agy 一致）
- **添加账号（无需终端、无需重输密码）**：双击桌面「Gemini 添加账号」。会在你平时用的 Chrome 里开一个新窗口（谷歌账号选择页），点一个账号进 Gemini 即可；也可以切换 Chrome 用户后打开 gemini.google.com。脚本从 Chrome 历史里发现这次访问，把该账号的谷歌登录 cookie 复制到 `profiles/acctN`（只读你的 Chrome，不改动），无头验证、识别邮箱、已在池中的自动跳过，并加入 gemini-web1 的账号池。日志 `state/add-account.log`。
- **负载均衡**：`accounts.py strategy balance|sticky`（默认 balance：新线程给负载最低的健康账号，线程粘在原账号；额度/验证码/掉登录时自动切到下一个，并用本地记忆接上下文）。`accounts.py status` 显示 今日轮次 / 负载分；群聊目录 canvas 有「Gemini 网页 (gemini-web) 账号」一节。
- **健康检查**：`openab-geminiweb-health.timer` 每 4 小时用每个空闲账号打开一次 Gemini（顺便刷新会话）；掉登录先自动从你的 Chrome 恢复（`accounts.py relogin acctN`），恢复不了显示 🔴 需登录。
- **登录凭据同步**：`profiles/<acct>` 的最小会话文件（Cookies、Local Storage、Local State、Preferences、.mode/.email/.authuser）会随私有技能仓库模板同步（敏感），缓存不同步。
- **跨机器可移植性（2026-10-16 实测结论）**：`geminiweb.py export/restore` 与 `sessions/<acct>.json` 自动注入已实现，但实测谷歌会在约 1–5 分钟内**作废被复制到新浏览器的会话，并连带作废原会话**（acct1 原登录、acct2 及其来源 Chrome 用户都被登出过）。因此**不把导出会话放进仓库**；换机器后请用「Gemini 添加账号」重新从该机 Chrome 选择账号。

## 读文件交给 Antigravity（2026-10-17）
Gemini 网页版读大量原始文件/日志后常回「我只是一个语言模型…」，所以现在默认（`config.json` → `files.reader` = `"agy"`）：
消息涉及本机文件/日志/进度等 → 先由 `agyreader.py` 调本机 `agy` CLI（用 agy 账号池、plan 模式、只读提示）读取并整理成 ≤6000 字简报
→ 简报交给 Gemini 回答，Gemini 不再自己读文件。线程进度消息显示「📚 Antigravity 简报（acctN，N 字）」。
agy 全部不可用时自动退回 Gemini 自己读。改回旧方式：`files.reader` 设为 `"gemini"`。

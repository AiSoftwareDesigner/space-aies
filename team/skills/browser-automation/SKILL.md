---
name: browser-automation
description: Agent 自己操作浏览器完成登录、填表、过人机验证，并让多账号登录态永久保留：持久化 Profile、多账号物理隔离、Donut / Browser-Use / Playwright 选型、Cloudflare Turnstile 处理、雷神远程桌面实操坑、网页 bot「未登录」误判的判断流程。任何要打开网页、登录账号、扫码、切换账号、处理验证码的任务都用本技能。触发词：浏览器、打开网页、自动登录、登录、免登、登录态、会话丢失、重复登录、扫码、Turnstile、Cloudflare、人机验证、验证码、过盾、Donut、多账号、账号隔离、防关联、Chrome Profile、user-data-dir、CDP、Browser-Use、Playwright、无头、headless、未登录、请运行 login.sh、账号切换失败。
---

# 浏览器自动化与多账号登录态

## 一、Agent 自己做，不指挥人类

- 浏览器点击、登录、填表、过验证由 Agent 端到端完成。禁止把这些推给人类。
- 禁止对人类说「请连接远程桌面 / 向日葵去点浏览器」「已在前台拉起，等您操作」。
- 两台主机（雷神、ThinkBook）通过 Tailscale 互联，Agent 有完整 sudo 权限和登录通道，直接 SSH 过去操作。sudo 等凭据见本机，不写进技能。
- 遇到障碍：自己分析 → 互联网搜索（Google / GitHub）找方案 → 需要时找团队辩论吸收思路 → 把可行方案分给不同 bot 并发实测，以实机通过率定方案。不得停下来跟人类说「这不行」。

唯一例外：账号密码不在本机凭据里，或登录必须用手机接收验证码 / 扫码时，才找人类，并写清缺的是哪一项。

## 二、登录态必须持久化

登录总丢的三个原因：

1. 用了临时上下文（`p.chromium.launch()` + `browser.new_context()`），脚本一关 Cookies、LocalStorage、IndexedDB、登录 token 全清空。
2. 无头模式被平台识别（`navigator.webdriver === true`、SwiftShader 软件渲染），即使登录了也会在几小时内被踢。
3. 多个账号共用一个默认 Profile，后登录的覆盖先登录的。

规定：

- 禁止临时目录、未持久化的空 Profile；禁止不落盘就关浏览器。
- 任何涉及账号登录（微信公众平台、小红书、抖音、Google、飞书等）的任务，必须绑定持久化 user data dir / Profile。登录一次后，再运行直接免扫码、免输账号密码。
- 每个账号一个独立 Profile 目录，例如 `/data/browser_profiles/<platform>_<account_id>`，或防关联浏览器里的独立环境。多账号可同时保持登录、后台并发执行。
- 需要人扫码的平台，只扫一次，之后永久复用该 Profile。

## 三、工具选型

| 工具 | 定位 | 用法 |
|---|---|---|
| Donut Browser（雷神 `~/.local/bin/donutbrowser`） | 指纹防关联浏览器；Canvas、Audio、WebGL、硬件指纹伪装；每个 Profile 独立存储，登录一次长期有效 | 用 Donut 的本地 CDP / 调试端口启动指定 Profile，Playwright 或 Browser-Use attach 上去控制 |
| Browser-Use（雷神 `~/software/browser-use`） | 面向大模型的浏览器智能体；用可访问性树 + 截图标号让模型看懂界面、自己绕开弹窗 | 挂持久化 `--user-data-dir`，或连接已有 Chrome（`--remote-debugging-port`） |
| Playwright / Puppeteer | 传统脚本 | 只用 `launch_persistent_context(user_data_dir=...)`，禁止临时上下文；配真实图形环境 `DISPLAY=:0` 或 Stealth 插件 |
| DrissionPage、Patchright、MCP 浏览器服务 | Agent 控浏览器的其他方案 | 可按需调研选用 |

注意第四节：带调试端口启动的 Chrome 会被 Cloudflare 判为自动化。过盾那一步和 CDP 控制要分开考虑。

## 四、Cloudflare Turnstile 与人机验证

### 4.1 可选方案

1. 底层无痕 CDP：用 DrissionPage 或 Patchright 清除 `navigator.webdriver` 和 CDP 自动化特征。
2. 系统级鼠标事件：页面校验 `isTrusted=true` 时，用 X11 / PyAutoGUI 按贝塞尔曲线移动真实鼠标去点复选框。
3. Token 提取注入：用 `deflare` 或打码服务（CapSolver / 2Captcha）拿 `cf-turnstile-response`，注入 DOM 或回调。
4. Clearance 跨机注入：导出有效的 `cf_clearance`，注入新环境免过盾。

### 4.2 雷神实测经验（Cursor 登录）

- 带 `--remote-debugging-port` 启动的 Chrome，会被 Cloudflare 人机验证判为自动化。过 Turnstile 时用不带调试端口的正常 Chrome。
- Clash 7890 代理的出口是阿里云新加坡机房 IP，Turnstile 不放行。过盾要走直连或住宅 IP 出口。
- 雷神桌面开着中文输入法，xdotool 输入的英文会被拼音转换。启动 Chrome 时加环境变量：
  ```bash
  XMODIFIERS=@im=none DISPLAY=:0 google-chrome --user-data-dir=<持久化目录> <URL>
  ```
- `agent login` 这类等浏览器回调的命令，会随 SSH 会话退出而被杀。把「启动登录命令 → 打开链接 → 点确认 → 等结果」写进同一个远程脚本，一次跑完，不要分几次 SSH。
- 桌面可能锁屏，操作前先解锁：
  ```bash
  loginctl list-sessions
  loginctl unlock-session <session_id>
  ```

## 五、网页 bot 报「未登录」：先判断，再处理

适用于每一条消息串、每一个 bot。成员报「账号未登录」「请运行 login.sh」「需登录」或账号切换失败时，由队长按下面判断，不把这句警告当成账号真掉了。

背景：网页版 ChatGPT、Gemini、DeepSeek 的登录态存在 Donut 的账号配置里，Donut 一直保留登录。bot 重启浏览器时，可能把还没加载完的页面记成未登录，再把账号冷却几个小时。冷却只是账本标记，不代表 Donut 里的登录没了。

1. 先确认是哪个账号（如 `acct13`）。打开这个账号在 Donut 里的原配置，看实际页面。ChatGPT 的配置在 `chatgptweb/chatgptweb_donut_profiles/<acct>/profile`。
2. 页面是产品首页，地址不是登录页，能看到输入框和账号名：登录还在。清除误判冷却 `python3 chatgptweb/accounts.py reset <acct>`（Gemini、DeepSeek 用各自池里同样的 reset），用这个账号继续当前任务。不要叫人重新登录。
3. 页面确实是登录墙：才算真掉线。写明账号，由 Agent 自己在那台电脑桌面上重新登录（`login.sh <acct>` 或按第四节自动化完成）。只有缺密码、要手机验证码或扫码时，才按第一节例外找人类。
4. 先出现页面或网络错误，紧接着同一次重启被记成未登录：按第 2 步处理，这是已知误判，不是掉线证明。
5. 把判断写进台账：账号、看到的页面、误判还是真掉线、接着用哪个账号。没打开 Donut 原配置之前，不得写「账号已掉，需要重登」。

## 六、跨主机共享登录态

- ACP 账号池（OAuth 票据）：ECS 是唯一写入点（`root@203.0.113.20:/opt/*-pool`）。各主机只单向 pull，本地文件保持 444 只读。禁止本地刷票、禁止主机之间互推 token。账号池细节见 `account-pools` 技能。
- 非 ACP 账号池（网页 bot 的 Session / Profile），两个方案同时落地、互为兜底：
  - 方案 A：用脚本通过 CDP 导出 Cookies（含 `cf_clearance` 和 session token），中转后注入目标机的原生 Profile，由目标机本地 Keyring 加密保存，绕开跨机 Keyring 密钥不通的问题。
  - 方案 B：各机读取 ECS 上的统一凭据库，由本机 Agent（Browser-Use + TOTP 自动取码）在本地全自动登录，生成原生 Profile。

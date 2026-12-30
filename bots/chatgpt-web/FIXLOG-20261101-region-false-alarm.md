# FIXLOG · 2026-11-01 「ChatGPT 网页不可用（地区/代理被拒）」误报事故

## 现象
Slack 里 ChatGPT 网页 bot 回复：
> ⚠️ ChatGPT 网页不可用（地区/代理被拒），请检查专线代理 127.0.0.1:7890 是否通畅。

但代理**没有问题**（实测 `curl -x 127.0.0.1:7890 https://chatgpt.com/` 可通，
浏览器实测也能正常登录/开聊）。同时账号池状态页把健康号 `acct2` 打成 🔴「需登录，至 11-02 04:07」。

## 复现与证据（22:07 relay.log）
```
22:06:53 WARNING account acct6 timed out after 420s
22:07:21 WARNING wait_hydration timed out after 25s; returning None
22:07:21 WARNING account acct2 -> unsupported
22:07:21 INFO    ts=... acct=acct2 state=unsupported
```

## 根因（两处，都在 `web.py`）
1. `classify(snap, has_input=False)` 在「输入框没挂上来」时**无条件返回 `unsupported`**。
   而 `wait_hydration` 失败的原因绝大多数是页面还没加载完（CF 拦截、TLS 抖动、机器压力），
   于是「加载慢」被翻译成「地区/代理被拒」。
2. `unsupported` 在 `gpool.BAD` 里映射为 `invalid` → 好号被打入 `invalid_cooldown_min`=360 分钟冷却，
   后续候选里少了它；同一时刻 notices 只认 `unsupported` 文案，用户看到的就是「专线代理不通」。

## 修复
### `chatgptweb/web.py`
- 快照新增 `pagerr` / `switched` 两个字段；新增 `PAGE_ERROR`、`SWITCHED` 正则。
- `classify()` 新状态：
  - `network_error`：Chromium 错误页 / `net::ERR_*` / 页面没输入框但**找不到任何**登出/地区/验证码实证；
  - `switched`：「你的账户已切换，请重新发送消息」横幅；
  - `unsupported` 只保留给页面上**真有**地区/国家被拒文案的情况；
  - `has_input=False` 且正文有「登录/注册」→ `logged_out`（保持原行为）。
- `open()`：
  - goto 全程失败（含备用代理）不再抛异常冒泡（旧行为会 `job crashed`、连提示都不发），
    统一返回 `network_error`；
  - compose 挂不上时先做 2 次 reload + 重新等 hydration（可自愈线路抖动），仍失败才按证据分类。
- `ask()`：线路全断时 fast-fail，不再白等 25s hydration。
- `wait_done()`：`network_error` / `switched` 立即返回；新增 `click_retry()` + reload 重发，
  最多 2 轮，自愈「账户已切换 / Something went wrong」。
- 超时重发增加**composer 仍持有原文**的前置判断：已发出去的绝不重发（23:14 实测会重复提问）。
- `is_network_error()`：补齐 `net::ERR_*`、`SSL_*`、`socket hang up`、`target closed` 等。
- `NOTICE`：`unsupported` 文案改为「页面提示地区/代理被拒」；新增
  `network_error`=「线路抖动、**账号未受影响**」、`switched`。

### `chatgptweb/relay.py`
- `switched` 视为可换号的成功态之外状态（不写记忆，交给下一个号）。
- `network_error` 单独处理：重启该号浏览器后**同号重试一次**，不计罚、不进冷却。
- `post()` 包三层重试 + 纯文本兜底；最终仍失败时把答案落盘 `state/failed-replies/<ch>-<ts>.md`，
  避免 Slack TLS 抖动把整条回复弄丢（23:14 实测 `job crashed` + 回复消失）。

### `chatgptweb/slackapi.py`
- 重试 3 次 → 6 次、指数退避 + 抖动；最后一次改走**直连兜底**（实测代理 8/8 成功、直连 5/8，
  直连仍能救回一部分）。

## 测试
- `tests/test_netfix_20261101.py`（新增 9 条）：Chromium 错误页、hydration 超时、
  真地区拦截仍 `unsupported`、登出仍识别、`switched`、NOTICE 文案、正则。
- 隔离断网集成测试（死代理 + 死备用代理）：`state=network_error`、
  `gpool.record` 落成 `transient network_error`（`until=0`，不进 invalid）、文案含「账号未受影响」。
- Slack 实机回归：见对话中三次 @ 调用（新建会话 / 同会话追问 / 故障注入后回归）。

---

# 追加（2026-11-02 00:00~00:25）：真正让 bot「闷掉」的三处

排查到后半夜发现，「地区/代理被拒」只是表面，bot 不出答案还有三层原因，均已修复并实测：

## 1. 新版前端（Codex 应用壳）fill 不点亮编辑器
- 现象：`compose filled=True` 后 `wait_done count=0 stop=True` 或干脆 `compose filled=False`，
  一路等到 420s → `timeout` → 换号 → 全池轮一遍 → 用户只收到「长时间无响应」。
- 根因：新前端用 ProseMirror，`fill()` / `insert_text()` 只写 DOM，编辑器事务状态仍是空的，
  发送按钮永远 `disabled`；旧代码用 JS 强拆 `disabled` 再 click → 消息进了黑洞（页面不跳转）。
- 修复：`_arm_and_type()` —— 用 1 个字符真键盘探测「可输入窗口」（应用壳启动后约 10s 才会开），
  清掉探针后用 `keyboard.type` 敲全文，并校验正文长度；`send_ready()` 双重确认（有字 + 按钮可用）。
  老前端（`textarea#prompt-textarea` / `#pending-home-input`）保持原 fill + 强拆点击路径，
  因为那套 UI 里强拆点击确实能提交（历史一直如此），不做就绪门禁。

## 2. 免费额度「升级墙」被当成超时
- 现象：回答位置显示「你正在使用 ChatGPT 免费版。升级即可使用高级模型…升级至 Plus」，
  RESP 选择器抓不到（`count=0`），一路等到超时。
- 修复：`LIMIT` 正则 + snap `limit` 字段 → `classify` / `wait_done` 直接判 `quota`（15s 内结束），
  不再空等；`gpool` 按 quota 冷却，NOTICE 文案改成「额度/模型受限，已自动换号」。

## 3. 应用壳没就绪却硬发
- 新增 `not_ready`：new-UI 探针 45s 内点不亮 → 直接换号（不判 invalid、不计罚），
  不再「强拆 disabled 硬发 + 等 420s」。
- `relay` 侧：`quota` / `not_ready` **不计入**级联上限（这俩是账号个体状态，池里还有健康号就该继续试）。

## 4. 顺带：代理抖到 Slack 直接连不上
- 00:03~00:11 专线代理出现「CONNECT 通但 TLS 卡死」（`SSL: UNEXPECTED_EOF_WHILE_READING`），
  socket mode 只走代理 → bot 整体离线（日志里只有 `loop error`）。
- 修复：`run_once()` 先代理、失败立刻 **直连兜底**（实测直连 3/3 通、代理 0/3），
  现在日志会打 `socket mode connected via DIRECT`；`slackapi.call` 同样 6 次退避 + 直连兜底。

## 实测（Slack 频道 C0EXAMPLE004）
- 00:21 @ 呼叫 → 00:23 线程内回复「收到」，链路 `acct2(quota) → acct5(ok)` 自动换号，无任何误报。
- 单测 36 passed；断网注入测试 `state=network_error` + 账号 `transient`（`until=0`）。

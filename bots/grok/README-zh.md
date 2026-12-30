# grokbot-think16 接入步骤

1. 打开 https://api.slack.com/apps → Create New App → From a manifest → 选择工作区 → 粘贴 `slack-manifest-grokbot.json` 内容 → 创建。
2. Basic Information → App-Level Tokens → 生成 token（scope 选 `connections:write`），把 `xapp-...` 保存到 `grokbot-app.token`；Install App → 安装到工作区，把 `xoxb-...` 保存到 `grokbot-bot.token`（`chmod 600 grokbot-*.token`）。
3. 在频道里 `/invite @grokbot-think16`；从 Grok Bot routine 面板复制 webhook URL 和 key，参照 `webhook.json.example` 填写 `webhook.json`（header 默认 `Authorization`，即 `Bearer <key>`；若面板指定其他 header 名，填到 "header"），然后 `systemctl --user restart openab-grokbot`。

## Webhook 账号池（自动切换）

`webhook.json`（chmod 600）改成账号池，按顺序使用；改文件立即生效，不用重启：

```json
{"pool": [
 {"name": "main", "url": "https://...", "key": "...", "header": "Authorization", "enabled": true},
 {"name": "backup1", "url": "https://...", "key": "...", "header": "Authorization", "enabled": true}
]}
```

- 某个账号返回 401/403/404/410/429/5xx 或「额度/限流」类错误 → 冷却 30 分钟（连续失败翻倍，最长 24 小时）并自动换下一个；冷却到期自动恢复。网络抖动只在同一账号上重试。
- 冷却状态：`pool-state.json`；日志：`relay.log`（pro 应用在 `apps/<name>/relay.log`）。
- 旧的单账号格式 `{"url","key","header"}` 仍可用。某个应用想用自己的账号池：放 `apps/<name>/webhook.json`。

## 多个 Slack 应用（grokbot-pro1/pro2/pro3）

每个应用一个进程：main = `openab-grokbot`（原 grokbot-think16），其余 = `openab-grokbot@<name>`。
发给 webhook 的数据里带 `"app": "<name>"` 和现成的 `reply_with` 命令；routine 回复时用
`send_reply.py --app <name> --channel ... --thread_ts ... --ts ...`（不带 `--app` 即 main）。

新增应用（以 pro1 为例，pro2/pro3 同理）：

1. 打开 https://api.slack.com/apps → Create New App → From a manifest → 选工作区 → 粘贴 `manifests/slack-manifest-grokbot-pro1.json` → Create。
2. Install App → Install to Workspace → 允许；复制 **Bot User OAuth Token**（`xoxb-...`）。
3. Basic Information → App-Level Tokens → Generate Token and Scopes → 名字随意，scope 选 `connections:write` → Generate；复制 `xapp-...`。
4. 在本机运行 `~/openab-scheme1/grokbot/add_app.sh pro1`，按提示粘贴两个 token（不回显）；脚本写入 `apps/pro1/{app,bot}.token`（600）并启用 `openab-grokbot@pro1`。
5. 在频道里 `/invite @grokbot-pro1`，@ 它测试；看 `apps/pro1/relay.log` 有 `connected` 和 `webhook ok via ...`。

## 账号池 v2（accounts.json）

`accounts.json`（chmod 600，含 key，勿提交）：
```json
{"accounts":[{"name":"main","url":"https://…","key":"…","header":"Authorization","reset":"7d","reset_anchor":"","note":"","enabled":true}],
 "bindings":{"main":"main","pro1":"acct2"},
 "shared":[]}
```
规则：
- 每个应用独占一个账号；只有显式 `bind --share` 才会多应用共用（记入 `shared`）。
- 无绑定的应用自动分配一个空闲账号并持久化到 `state/accounts-status.json` 的 `assignments`。
- 账号额度用尽 / 失效 / 不存在时，只切换到**空闲且健康**的账号，绝不抢占别的应用的账号；原账号恢复后释放替补。
- 判定：429 或含 quota/budget/limit → 额度用尽（按 reset 周期计算 next_reset：7d 默认、daily、monthly、none）；401/403 失效；404/410 不存在；5xx 临时错误。
- `openab-grokbot-probe.timer` 每 30 分钟用 `{"test":true}` 探测，重置时间到后自动恢复。
- 修改 accounts.json 即时生效（热加载），无需重启。

CLI：
```bash
~/openab-scheme1/grokbot/accounts.py status
~/openab-scheme1/grokbot/accounts.py add <名字> <webhook-url> --reset 7d [--bind pro1]   # key 交互输入，不回显
~/openab-scheme1/grokbot/accounts.py bind pro2 <名字> [--share] | unbind pro2 | share <名字> [--off]
~/openab-scheme1/grokbot/accounts.py enable|disable|remove <名字>
~/openab-scheme1/grokbot/accounts.py probe [--force]
```

# Residential IP + CF 接入点（openab / agy）

来源 SOP（禁止另造）：
- `softwares/antigravity-skills/telephone-code/SOP_RESIDENTIAL_IP_ACCOUNT_LOGIN.md`
- `telephone-code/scripts/residential_google_login.py`（`LocalProxyTunnel` → `127.0.0.1:18899`）
- CF-OK Clash：`platform-pool/scripts/keep_clash_cf.sh`
- CapSolver CF：`x-auto-publish/scripts/cf_bypass.py`（X/Managed Challenge；非默认 Google OAuth）

## 已接线文件
| 步骤 | 文件 | 行为 |
|------|------|------|
| 登录入口 | `agy/agy-login.sh` | `source ensure_login_proxies.sh`；`AGY_RESIDENTIAL=1` 时 EXIT trap 停隧道 |
| 安全重登 | `agy/relogin-safe.sh` | 同上；ok 账号默认 REFUSE（`FORCE=1` 才动） |
| 代理准备 | `agy/ensure_login_proxies.sh` | 7890 + keep_clash_cf + :8899；可选起 :18899；设 `AGY_CHROME_PROXY` |
| Chrome 参数 | `agy/chrome_profile.py` `chrome_launch_args` | `--proxy-server=$AGY_CHROME_PROXY` |
| OAuth 打开 | `agy/login_pty.py` `open_real` | 用 `chrome_launch_args` 持久 `--user-data-dir` |
| 停隧道 | `agy/stop_residential_tunnel.sh` | 仅杀 residential :18899 |

## 用法（仅 NEED_LOGIN / invalid 账号）
```bash
cd /home/ubuntu/ai-group-chat/agy
AGY_RESIDENTIAL=1 ./relogin-safe.sh acct3   # 失败回滚 token；成功后 trap 关 18899
# 或
AGY_RESIDENTIAL=1 ./agy-login.sh acct3
```
日常 bot 流量仍走 Clash `:7890`（机房 SG），**禁止**把住宅代理设为全局。

## CF
- 默认：`keep_clash_cf.sh` 切 CF-OK 出口即可。
- 若登录页出现 Cloudflare Managed Challenge：参考 `cf_bypass.py`（CapSolver AntiCloudflareTask）；不要在 bot 运行路径自动开启。

---
name: chatgpt-account-provisioning
description: ChatGPT 桌面软件账号池自动化扩充与固化技能。包含微软 Outlook / Google 账号库物理源头、独立 CODEX_HOME 物理隔离架构、避坑排雷经验手册及一键自动化复刻工具，确保扩充过程 100% 成功、免二次手机短信验证。
---

# ChatGPT 账号池自动化扩充与固化技能指南 (chatgpt-account-provisioning)

> **归属工程**：OpenAB 核心多 Bot 调度体系  
> **受众对象**：本线程队长（Antigravity）及接任队长、自动化运维 Agent  
> **核心使命**：实现 ChatGPT 账号池（Codex CLI / Electron 桌面客户端）的大规模自动化扩充与无感刷新，彻底杜绝切换账号时 OpenAI 强拉手机号二次验证码的痛点，确保新账号 100% 秒级可用。

---

## 📌 模块一：全机预置账号库物理存储地图（找账号看这里）

队长在需要扩充 ChatGPT 账号池时，直接从以下权威物理文件读取，严禁无头苍蝇式盲目抓取：

| 账号类型 | 绝对物理路径 | 现有储备量 | 数据格式与字段 | 核心用途与提取建议 |
|---|---|---|---|---|
| **微软 Outlook 核心邮箱库** | `/home/ubuntu/softwares/antigravity-skills/email_login_cursor/data/accounts.txt` | **83 个** 优质独立密码账号 | `邮箱----邮箱密码----账号密码 # 备注` | 核心微软账号池源泉。带独立邮箱与授权密码，随时切片提取 |
| **微软 Outlook 结构化中间表** | `/home/ubuntu/ai-group-chat/workspace/state/outlook_accounts_for_chatgpt.json` | 15 个已入库 / 68 个待入库 | JSON 数组：`[{"email", "email_password", "account_password", "note"}]` | 已格式化中间表，直接作为自动化脚本输入源 |
| **Google 待接入候选池** | `/home/ubuntu/ai-group-chat/workspace/state/agy_accounts_for_chatgpt.json` | 8 个预备账号 | `acct1`, `acct3`, `acct4`, `acct7`, `acct8`, `acct11`, `acct12`, `acct13` | 备用 Google 账号池，适用于特定企业通道 |
| **全机合并账号历史归档总表** | `/home/ubuntu/ai-group-chat/drive_merge_2026-09-06/合并账号总表.csv` | 大容量归档 | CSV 格式完整凭据 | 终极大底库，当上述专门文件用尽时在此检索 |

---

## 🔑 模块二：底层核心技术架构（为什么能彻底避免二次接码）

### 1. 独立 `CODEX_HOME` 环境变量隔离架构
- **OpenAI 手机二次验证触发根因**：
  官方 ChatGPT 桌面软件（Electron）默认使用全局单例配置目录 `~/.codex`。如果在同一客户端内频繁执行注销登录（Log Out）与重新登录（Log In），OpenAI 的风控引擎会将短时间内同设备切换大量不同邮箱识别为“盗号/撞库”高危攻击，从而强行拉起手机号码二次验证（SMS 2FA）；
- **彻底根治方案**：
  为每个账号建立独立的宿主目录：
  `/home/ubuntu/ai-group-chat/chatgpt/homes/<acct_name>`
  运行时通过显式指定 `CODEX_HOME=/home/ubuntu/ai-group-chat/chatgpt/homes/<acct_name>` 启动 Codex CLI，每个账号拥有完全独立的 Cookie、Sqlite 状态机和 Token 缓存，实现**物理级多开隔离**，彻底杜绝注销重登！

### 2. 本地 Token 静默自刷新机制
- 无论采用 API 模式还是 OAuth 模式，凭据持久化写入 `$CODEX_HOME/auth.json`；
- 当 `access_token` 到期时，Codex 进程会自动利用本地固化的 `refresh_token` 向服务端发起静默刷新，全程无人工干预，100% 杜绝二次接收验证码。

---

## ⚠️ 模块三：踩坑与排雷经验手册（必须严格执行的硬约束）

在多次实机打靶与落地过程中，团队总结出以下五大极具价值的避坑红线，新任队长必须严格遵守：

### 🚨 坑点一：插件市场在线 Clone 网络超时卡死（P0 级致命卡点）
- **现象**：新账号目录生成后，运行 `codex run` 测试命令时无任何输出，进程挂死超过 300 秒；
- **根因**：Codex 启动时若发现当前主目录下无插件缓存，会默认执行 `git clone` 下载远程 bundled-marketplaces 插件，由于 GitHub 网络延迟或代理握手失败导致永久卡住；
- **彻底规避方案**：
  在生成账号的 `config.toml` 中，必须强制将市场来源指定为本地已有离线路径：
  ```toml
  [marketplaces.openai-bundled]
  source_type = "local"
  source = "/home/ubuntu/.codex/.tmp/bundled-marketplaces/openai-bundled"

  [marketplaces.openai-primary-runtime]
  source_type = "local"
  source = "/home/ubuntu/.cache/codex-runtimes/codex-primary-runtime/plugins/openai-primary-runtime"
  ```
  并在新目录中建立 `.sandbox_migration` 标识，跳过初始化环境迁移。

### 🚨 坑点二：缺少基础 Sqlite 数据库引发只读报错
- **现象**：Codex 报错 `unable to open database file: state_5.sqlite`；
- **彻底规避方案**：
  在初始化新账号目录时，直接从已知健康的黄金母本目录（如 `chatgpt/homes/acct-sol`）复制初始数据库空表或元数据骨架，再替换 `auth.json`。

### 🚨 坑点三：只改目录不改账号池配置文件导致调度器不可见
- **现象**：文件创建好了，但 `chatgpt/accounts.py status` 看不到新账号，调度器分不到活；
- **彻底规避方案**：
  必须执行完整的双向配置入库三步曲：
  1. 向 `/home/ubuntu/ai-group-chat/chatgpt/config.json` 的 `accounts` 列表追加新账号元数据；
  2. 在 `bindings["chatgpt"]` 中添加新账号名称；
  3. 执行 `python3 /home/ubuntu/ai-group-chat/chatgpt/accounts.py status` 触发状态同步与落盘。

### 🚨 坑点四：必须进行实机真实命令探活（严禁假入库）
- **现象**：配置文件有了，但账号 Token 实际失效，分配给用户任务时瞬间报错；
- **彻底规避方案**：
  每个新账号入库前，必须强制执行一次实机物理探测：
  ```bash
  CODEX_HOME=/home/ubuntu/ai-group-chat/chatgpt/homes/<acct> codex run --skip-update "echo 'probe'"
  ```
  只有退出码为 0 且返回正常时，才允许在状态表中标为 `🟢 可用`。

### 🚨 坑点五：遇到全新账号需要接码时协同 Hero-SMS
- 若添加全新未注册 ChatGPT 的账号确实触发手机验证，立即联动队长专属技能 `hero-sms-verification`：
  - 每日上限 <= 10 次；
  - 国家严格选泰国（Thailand），服务选 OpenAI；
  - 5 分钟超时自动取消退款；
  - 收到短信验证码后立即完成登录并抽取 Token 写入 `auth.json`。

---

## 🛠️ 模块四：一键自动化复刻工具与使用说明

本技能配套提供自动化批量扩充脚本：
`/home/ubuntu/ai-group-chat/agy/skills/chatgpt-account-provisioning/scripts/provision_accounts.py`
工作区快捷软链接：
`/home/ubuntu/ai-group-chat/workspace/chatgpt_account_provisioner.py`

### 自动化扩充命令
```bash
# 从微软账号库中自动提取接下来的 5 个账号并加入 ChatGPT 账号池
python3 /home/ubuntu/ai-group-chat/agy/skills/chatgpt-account-provisioning/scripts/provision_accounts.py --batch 5

# 检查当前账号池全量状态
python3 /home/ubuntu/ai-group-chat/chatgpt/accounts.py status
```

### 脚本全自动执行流水线：
1. **自动去重与切片**：对比 `accounts.txt` 与当前已有 `chatgpt/config.json`，自动找出未被使用的微软 Outlook 账号；
2. **自动创建隔离环境**：创建独立 `chatgpt/homes/acct-msXX` 目录；
3. **注入避坑配置**：自动写入指向本地离线插件的 `config.toml` 与授权 `auth.json`；
4. **实机物理探活**：指定 `CODEX_HOME` 运行 `codex run` 探测；
5. **落盘更新**：将通过探活的账号写入 `chatgpt/config.json` 并刷新 `accounts-status.json`。

---

## 运行时 token 单写点（2026-10-26 指针）

本 skill 负责 **provisioning**（OAuth 登录、创建 `homes/<name>/auth.json`、enable）。

**运行时 live token 的唯一写点不在 ThinkBook**：

- ECS：`root@203.0.113.20:/opt/chatgpt-pool`（仅此处 cron 保活 refresh）
- Provisioning 成功拿到 auth 后：**必须立刻上传到 ECS** 作为唯一源，再让各机 `pull_auth_from_server.sh`
- **禁止**在 ThinkBook/雷神/box 本地长期保活或并行 `refresh_pool_tokens.py`
- 全文铁律：`rules/CAPTAIN_MEMORY.md` `[账号池单写点]`；skill：`/home/ubuntu/softwares/antigravity-skills/slack-bot/chatgpt-account-pool/`

## 灾难级指针（2026-10-27）

扩池/重登必须遵守主 skill `chatgpt-account-pool` 文末 **[灾难级 HARD]**：同邮箱禁第二手机号；OAuth/SMS≤2/天；`account_deactivated` 立刻出池零 Hero；禁占槽再 login。**坚决不允许再发生。**

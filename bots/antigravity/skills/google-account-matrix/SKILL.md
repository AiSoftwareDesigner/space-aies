---
name: google-account-matrix
description: Google 全矩阵账号池与 Antigravity (agy) 自动化扩充技能。沉淀了 13 个 Google 账号完整凭据矩阵数据库、OAuth 自动化授权换票引擎、Playwright/Patchright 浏览器隔离 Profile 会话克隆及 TOTP 动态接码算法，作为队长（Antigravity）持久化私有资产。
---

# Google 全矩阵账号池与 Antigravity 自动化扩充技能指南 (google-account-matrix)

> **归属工程**：OpenAB 多 Bot 协同体系 / Antigravity (`agy`)  
> **受众对象**：本线程队长（Antigravity-think16）及接任队长、自动化运维 Agent  
> **核心使命**：管理全机 Google 账号物理矩阵，实现 Antigravity 账号池的自动化扩充、静默登录、OAuth 授权换票与故障自愈，彻底杜绝手动换票与切换风控。

---

## 📌 模块一：全矩阵账号池物理存储资产

队长在需要排查账号、扩充槽位或重新授权时，直接从以下持久化私有资产读取：

| 资产类型 | 绝对物理路径 | 记录账号数 | 格式与字段 | 核心用途与建议 |
|---|---|---|---|---|
| **全量 Google 账号矩阵数据库** | `/home/ubuntu/ai-group-chat/agy/skills/google-account-matrix/data/google_accounts_database.json` | **13 个** 完整账号 | JSON 结构化表：`email`, `password`, `recovery_email`, `2fa_key`, `agy_slot`, `tier`, `note` | 队长私有数据库，一站式记录全网 Google 资产与各应用映射 |
| **Notion 原始区块树文本** | `/home/ubuntu/ai-group-chat/workspace/notion_blocks_tree.txt` | 原始区块 dump | 文本与代码块 | 来源溯源与审计，记录原始发货格式与历史 Token |
| **Web 跨模块账号矩阵表** | `/home/ubuntu/ai-group-chat/workspace/NOTION_ACCOUNTS_MATRIX.json` | 13 个账号 | JSON 字典 | 共享中间表，兼容 Gemini Web 与 ChatGPT Web |
| **Antigravity 账号池配置** | `/home/ubuntu/ai-group-chat/agy/config.json` | 12 个当前槽位 (`acct1`–`acct14`) | JSON 配置 | 运行时槽位配置与健康分发 |

---

## 🔑 模块二：Antigravity 自动化登录与授权技术架构

### 1. 独立沙箱目录隔离架构 (`AGY_HOME`)
- Antigravity CLI 为每个账号分配了独立的沙箱主目录：`/home/ubuntu/ai-group-chat/agy/homes/<acct_name>`；
- 沙箱内维护独立的 `.gemini/antigravity-cli/antigravity-oauth-token`，互不干扰，彻底避免多账号在系统 Keyring 中相互污染或风控封禁。

### 2. OAuth 自动化换票流水线
```
[accounts.py / login_pty.py] 启动 Antigravity 登录
       │
       ▼
自动选择 "1. Google OAuth" 并捕获授权 URL:
https://accounts.google.com/o/oauth2/auth?client_id=...&state=<STATE>
       │
       ▼
自动化浏览器 (Playwright / Chrome Profile) 打开授权 URL
       │
       ├─► 情况 A: 已有 Chrome Profile 会话 (免输入密码) ──► 自动点击「允许/继续」
       │
       └─► 情况 B: 全新无头环境 ──► 自动输入 Email / Password
                                   └──► 触发 2FA: 本地算法自动生成 TOTP 6 位动态码提交
       │
       ▼
Google 重定向到回调地址: https://antigravity.google/oauth-callback?code=<CODE>&state=<STATE>
       │
       ▼
浏览器拦截提取授权码 Code ──► 写入沙箱 `.agy-login-bin/code.txt`
       │
       ▼
login_pty.py 监听到 code.txt ──► 自动注入 PTY 虚拟终端
       │
       ▼
Antigravity CLI 完成 Token 兑换 ──► 生成 antigravity-oauth-token ──► 闭环入池！
```

### 3. TOTP RFC 6238 纯原生算法（免第三方包）
无需安装额外依赖，通过 Python 原生 `hmac` + `hashlib` + `base64` 计算 Base32 密钥的 30 秒动态 6 位验证码：
```python
def get_totp(secret: str) -> str:
    secret = secret.replace(" ", "").upper()
    missing_padding = len(secret) % 8
    if missing_padding:
        secret += "=" * (8 - missing_padding)
    key = base64.b32decode(secret)
    counter = int(time.time() // 30)
    msg = struct.pack(">Q", counter)
    h = hmac.new(key, msg, hashlib.sha1).digest()
    offset = h[-1] & 0x0F
    code = (struct.unpack(">I", h[offset:offset+4])[0] & 0x7FFFFFFF) % 1000000
    return f"{code:06d}"
```

---

## 🛠️ 模块三：自动化入池一键复刻工具 (`auto_enroll.py`)

脚本路径：`/home/ubuntu/ai-group-chat/agy/skills/google-account-matrix/scripts/auto_enroll.py`
支持：
- `--acct`: 指定目标槽位（如 `acct14`）
- `--email`: 指定 Google 邮箱
- 自动根据账号数据库匹配密码、2FA 密钥与对应 Chrome Profile
- 一键无感完成 Playwright 登录、授权捕获与 PTY 注入。

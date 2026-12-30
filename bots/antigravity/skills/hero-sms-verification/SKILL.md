---
name: hero-sms-verification
description: Hero-SMS (hero-sms.com) 虚拟平台手机号码购买与短信验证码自动接收规程，专用于 ChatGPT / OpenAI 账号池扩充与登录验证。
---

# Hero-SMS 虚拟平台接码与验证码自动化技能指南

## 📌 技能定位与核心原则
本技能专为在自动化部署、账号池扩充及登录验证过程中，解决 OpenAI / ChatGPT 账号绑定的海外手机验证码（SMS Code）接收需求。

### 🚨 四大安全红线与硬约束（管理员 2026-10-24 明确指示）
1. **每日购买频次硬上限（Daily Hard Cap）**：
   - 每日调用 `hero-sms.com` 购买虚拟号码的次数**严格限制在 10 次以内（<= 10 次）**；
   - 状态记录于 `/home/ubuntu/ai-group-chat/workspace/state/hero_sms_usage.json`，达到 10 次立即熔断，拒绝任何进一步购买请求。
2. **服务与国家严格锁死**：
   - **服务（Service）**：必须选择 `OpenAI`；
   - **国家（Country）**：必须选择 `泰国`（Thailand）；
   - **购买模式**：默认选择 `短信`（SMS，单价约 $0.12 美元）。
3. **5 分钟超时自动退款与故障处理**：
   - 在 ChatGPT 界面触发发送短信后，Hero-SMS 平台轮询等待验证码；
   - **等待上限 5 分钟（300 秒）**。若满 5 分钟仍未收到短信，必须判定该号码存在上游运营商拥塞或被 OpenAI 标记，立即在平台点击退款（Cancel / Report Issue），平台将自动全额退款到账户余额。
4. **账号态 100% 完整固化（Zero Re-verification Policy）**：
   - 登录成功后，必须将 ChatGPT 的全套凭据（`id_token`、`access_token`、`refresh_token`、`account_id`）持久化写入 `CODEX_HOME/auth.json`，并将浏览器 Profile 隔离落盘；
   - 确保未来账号轮转与切换时直接利用 `refresh_token` 无感重签，**严禁因切换账号导致掉线而重复触发手机短信验证**！

---

## 🔑 平台接入凭据与网络拓扑

| 配置项 | 详细参数 |
|---|---|
| **平台地址** | `https://hero-sms.com/cn` |
| **登录邮箱** | `user@example.com` |
| **登录密码** | `CHANGE_ME_PASSWORD` |
| **出海代理** | `http://127.0.0.1:7890`（Mihomo/Clash） |
| **人机验证策略** | Cloudflare Turnstile 自动审查与复选框点击 |

---

## 🛠️ 工具与脚本使用规程

### 1. 检查今日购买配额
```bash
python3 /home/ubuntu/ai-group-chat/agy/skills/hero-sms-verification/scripts/hero_sms.py limit
```

### 2. 探查平台余额与登录态
```bash
python3 /home/ubuntu/ai-group-chat/agy/skills/hero-sms-verification/scripts/hero_sms.py status
```

### 3. 购买 OpenAI 泰国接码手机号
```bash
python3 /home/ubuntu/ai-group-chat/agy/skills/hero-sms-verification/scripts/hero_sms.py buy --service OpenAI --country 泰国
```

---

## 🔄 ChatGPT 账号池扩充与登录全链路 SOP

```mermaid
flowchart TD
    A["从 Anti-Gravity (AGY) 提取候选 Google 账号"] --> B["检查 Hero-SMS 每日配额 (<10)"]
    B --> C["启动 ChatGPT 登录 (Continue with Google)"]
    C --> D{"是否要求手机短信验证?"}
    D -- 否 --> E["直接登录成功，提取 auth.json"]
    D -- 是 --> F["Hero-SMS 购买泰国 OpenAI 虚拟号码"]
    F --> G["在 ChatGPT 输入号码，触发发送验证码"]
    G --> H["Hero-SMS 轮询等待短信 (最长 5 分钟)"]
    H --> I{"5 分钟内收到验证码?"}
    I -- 是 --> J["在 ChatGPT 填入验证码，登录成功"]
    I -- 否 --> K["Hero-SMS 点击退款，释放号码并记日志"]
    J --> L["将完整凭据固化到 chatgpt/homes/acctN/auth.json"]
    E --> L
    L --> M["注册入 chatgpt/config.json 并更新线程目录 Canvas"]
    M --> N["实测调用验证，闭环无感切换"]
```

---

## 🛡️ 异常与风控应对指南
1. **Cloudflare 人机验证拦截**：
   - Hero-SMS 在登录或高频操作时会下发 Cloudflare Turnstile；
   - 解决方案：必须通过真实的 Xvfb 虚拟显示器与 `--disable-blink-features=AutomationControlled` 运行，通过定位 iframe 坐标执行物理点击通过验证。
2. **短信长时间未送达**：
   - 泰国外号偶发被 OpenAI 频控；
   - 解决方案：满 5 分钟严格执行退款，重新购买新批次号码，严禁无限期挂起阻塞主线进程。

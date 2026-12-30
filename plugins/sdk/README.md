# Leishen 第三方平台插件开发 SDK

零外部依赖（仅 Python 标准库），4 步完成开发、提审、官方 Ed25519 签名与商业化分成上架。

## 1. 初始化插件脚手架

```bash
python3 plugins/sdk/agplugin_cli.py init my-ai-pool \
  --name "My AI Pool" \
  --category api \
  --price-model subscription \
  --price-yuan 12.9 \
  --domain api.example.com
```

定价模式支持：
- `free`：官方/社区认证免费
- `one_time`：买断制（签发永久离线容错 License JWT）
- `subscription`：按月订阅制（签发 30 天 + 7 天离线宽限 License JWT）

## 2. 安全沙盒规范

- **严禁高危导入**：`subprocess`, `ctypes`, `pty`, `shutil`, `socket`, `multiprocessing`
- **严禁动态执行 / 进程 / 删文件**：`eval`, `exec`, `compile`, `__import__`, `os.system`, `os.popen`, `os.remove`, `os.unlink`
- **严禁引用敏感凭据路径**：`ui_auth.json`, `official_root_private.pem`, `google_sso_vault`, `.ssh`, `/etc/shadow`, `id_ed25519`
- **存储与域名隔离**：仅使用宿主注入的 `PluginContext.plugin_data_dir` 与 `allowed_domains` 声明域名；零明文邮箱密码/2FA 接触。

## 3. 打包未签名 `.agplugin`

```bash
python3 plugins/sdk/agplugin_cli.py pack ./my-ai-pool -o ./my-ai-pool.agplugin
```

## 4. 提交审核、官方签名与 75/25 分成

1. 将 `.agplugin` 上传至控制台「插件生态市场 → 提审与分账台」（或调用 `POST /api/marketplace/submissions`）。
2. 审核台自动执行 Python AST 静态安全扫描（不安全直接置为 `rejected_ast` 并禁止通过）。
3. 管理员人工审核通过后，官方私钥对包内全部文件哈希签发 `signature.sig`（Ed25519），上架至生态商店。
4. 付费插件成交后默认 **开发者 75% / 平台 25%** 自动记账分账，并向买家签发绑定设备指纹的 **Ed25519 License JWT**。

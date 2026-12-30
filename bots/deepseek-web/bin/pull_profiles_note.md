# DeepSeek Web 多 PC 同步（无 RT）

- **登录机（唯一写）**：ThinkBook `/home/ubuntu/ai-group-chat/deepseekweb/profiles/`
- **用票机**：只读 rsync（同步后 `chmod -R a-w profiles/<acct>`），禁止再 `login.sh` / Playwright 写同一 profile
- **禁止**：双向网盘同步、多机同时持 `profiles/<acct>.lock`
- 示例（ThinkBook → 雷神，单向）：
  `rsync -a --delete ThinkBook:.../deepseekweb/profiles/<acct>/ 雷神:.../profiles/<acct>/ && chmod -R a-w .../profiles/<acct>`

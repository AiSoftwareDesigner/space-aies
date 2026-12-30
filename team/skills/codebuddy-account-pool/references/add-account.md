# 添加 CodeBuddy 账号（执行清单）

1. `python3 bots/workbuddy/accounts.py list-gmail` — 看哪些 Donut Gmail 未入库  
2. `python3 bots/workbuddy/accounts.py add <acct> --gmail <gmail_id>` — 只登记，不打印密码  
3. 打开 CodeBuddy APP → 登录/切号；网页回调用该 Gmail 的 Donut profile  
4. 把鉴权产物放到 `bots/workbuddy/homes/<acct>/auth`（文件或目录）  
5. `python3 bots/workbuddy/accounts.py use <acct>` — 切活跃号，确认 `~/.codebuddy/projects` 未被清空  
6. `python3 bots/workbuddy/accounts.py status` — 状态应反映已登记/已切换  

失败时只改本账号 `homes/` 与映射，禁止动共享工作区。

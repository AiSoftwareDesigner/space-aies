# Space AIES (AI Group Chat)

多智能体群聊协作、队长辩论仲裁、账号池统一网关与可插拔跨网组网控制面（默认端口 `:8090`）。

## 核心特性

1. **多智能体群聊与队长仲裁协作**
   - 支持多模型群聊房间（Group Chat）、单智能体工作台（Solo）、AI 创作工坊与队长主责辩论仲裁。
2. **账号池与反向代理路由控制面**
   - 集中监控与调度多平台模型池、配额巡检、MCP / DSH 工具桥接与服务单元日志。
3. **可插拔异地组网与 NAT / 防火墙穿透管理**
   - 内置 `Tailscale` 拓扑与 DERP / NAT 深度诊断，支持在面板内**免 root 插件化安装与一键切换**：
     - **EasyTier（推荐，零服务器成本）**：原生支持用户态 TCP / WebSocket 隧道（`--no-tun --use-smoltcp`）与子网代理（`-n`），穿透封锁 UDP 的办公网防火墙与家庭宽带多层 CGNAT，消除海外 DERP 绕行的高延迟。
     - **Headscale / 自建低延迟 DERP**：自动生成云主机 `derper` Docker Compose 与 Tailscale ACL `derpMap`。
     - **ZeroTier One** / **WireGuard + FRP TCPMux** / **用户自定义 SD-WAN 插件**。
   - **全界面状态同步**：切换组网方案后，顶部指标卡、链路诊断横幅、主机拓扑矩阵、端到端测速与侧边栏状态实时同步切换，并自动保留集群全部登记节点。

---

## 一分钟快速部署

### 方式一：Linux 宿主机一键部署（推荐，免 sudo 开箱即用）

系统要求：`Python >= 3.10`，构建前端需 `Node.js >= 18`（支持 `x86_64` 与 `ARM64`；若处于无 `systemd --user` 的容器或 WSL 环境，脚本自动回退为后台守护进程模式）。

```bash
git clone https://github.com/AiSoftwareDesigner/space-aies.git
cd space-aies

# 标准一键部署（自动创建 .venv、安装依赖、构建前端、注册自启服务并执行自检）
./deploy.sh

# 若主机处于跨网 NAT / 禁 UDP 环境，可同时自动安装并启用 EasyTier 用户态 TCP 组网插件：
./deploy.sh --with-easytier
```

部署完成后终端将直接打印本地访问地址（`http://127.0.0.1:8090`）、局域网地址与管理员 `UI Token`。

常用可选参数：
- `--port 8090`：自定义监听端口（也可通过环境变量 `AGUI_PORT` 指定）。
- `--with-playwright`：额外安装 Playwright 与 Chromium（用于自动化网页登录流）。
- `--strict-auth`：即使来自本机或内网 IP 也强制校验 `UI Token`。
- `--foreground`：前台直接运行服务（适合调试或容器入口）。

### 方式二：Docker Compose 一键部署

```bash
docker compose up -d --build
```

容器默认监听 `:8090`，运行时状态、组网插件与日志持久化挂载于 `./runtime/{state,logs,workspace}`。查看初始管理员 Token：

```bash
cat runtime/state/ui_auth.json
```

---

## 多主机跨网组网与低延迟直连指南

### 为什么跨网使用 Tailscale 可能出现 300~500ms 高延迟？

当两端同时满足以下任一组合时，基于 WireGuard UDP 的 STUN 打洞无法建立裸连：
1. 访问端位于**封锁非白名单出站 UDP** 的企业/校园网防火墙内；
2. 通信两端位于**对称型 NAT（Symmetric NAT）** 或运营商多层 **CGNAT** 后且无公网 IPv6。

此时 Tailscale 会回退至官方海外 DERP 中继（东京/香港/新加坡），导致单次请求往返高达 200~500ms。

### 解决方案：一键启用 EasyTier 用户态 TCP 组网

每个部署实例首次启动时会自动生成**全局唯一的随机网络名（`aigc-mesh-xxxxxx`）与高强度共享密钥**（保存在本地未追踪的 `state/network_mesh.json` 中，绝不与其他开源用户冲突）：

1. 打开控制台左侧 **「网络与组网管理」**；
2. 在插件中心点击 **「EasyTier -> 一键安装插件」** 并点击 **「设为当前组网」**；
3. 点击右上角 **「子节点一键接入指南」** 或 **「SSH 远程下发新主机」** 即可将其他机器拉入同一虚拟网：

#### 1. 异地跨网 Linux 子节点单行免克隆接入

在任意需要接入的 Linux 算力机或开发机上执行面板生成的单行命令（自动识别 `x86_64` / `aarch64` / `armv7`，无需 root）：

```bash
curl -fsSL "http://<CONTROL_PLANE_IP>:8090/api/network/join-script" | bash
```

或者在已克隆本仓库的节点上运行：

```bash
bash scripts/join-mesh.sh \
  --network-name '<YOUR_MESH_NAME>' \
  --network-secret '<YOUR_MESH_SECRET>' \
  --peers 'tcp://public.easytier.cn:11010'
```

#### 2. 同局域网设备免安装子网直达（`-n` 路由）

与任一已入网节点处于**同一路由器/局域网**下的机器（例如局域网内的 Windows GPU 主机或 NAS）**无需安装任何客户端**：
- 只需在已入网节点的 EasyTier「配置与清单 -> 导出本机局域网子网 (`-n`)」中填入目标局域网网段（如 `192.168.1.88/32` 或 `192.168.1.0/24`），全网节点即可直接访问。

#### 3. 客户端浏览器本地 `:8090` 多路竞速与静态资源加速

若你在异地办公笔记本上高频访问远端主控面板，可在接入组网时加上 `--enable-ui-proxy`：

```bash
bash scripts/join-mesh.sh \
  --network-name '<YOUR_MESH_NAME>' \
  --network-secret '<YOUR_MESH_SECRET>' \
  --enable-ui-proxy \
  --remote-host '<MASTER_LAN_OR_VIRTUAL_IP>'
```

该模式会在本地启动 `scripts/client_ui_proxy.py`：
- 每 10 秒并发探测 `局域网直连`、`EasyTier TCP 数据面` 与 `Tailscale` 的真实 `/health` 延迟，毫秒级无感择优切换；
- 自动将 Vite 构建的带哈希静态资源包（`/assets/*-<hash>.js|css`）缓存至本地内存与磁盘，二次刷新加载仅需 `~1ms`。

---

## 自定义节点别名与目录结构

- **节点备注管理**：可在 WebUI「网络与组网管理」任意主机行右侧点击 **「备注」** 在线编辑主机显示名称、角色说明、物理局域网 IP、默认 SSH 用户与探测端口；也可参考 [`config/network_peers.example.json`](config/network_peers.example.json) 复制为 `config/network_peers.json`（已被 `.gitignore` 忽略，不会泄露私有 IP）。

```text
ai-group-chat/
├── deploy.sh                         # 一键部署与服务注册入口（支持免 root / .venv / EasyTier）
├── Dockerfile                        # 多阶段构建镜像（Node 22 前端构建 + Python 3.12 运行时）
├── docker-compose.yml                # 容器化一键编排配置
├── requirements.txt                  # Python 核心依赖清单
├── config/
│   └── network_peers.example.json    # 集群主机别名与局域网提示示例模板
├── scripts/
│   ├── install_aigroupchat.sh        # 兼容旧版安装入口（转发至 deploy.sh）
│   ├── join-mesh.sh                  # 多架构跨网子节点一键入网与本地加速安装脚本
│   └── client_ui_proxy.py            # 客户端 :8090 多路 RTT 竞速转发与静态资源缓存代理
├── systemd/
│   └── aigroupchat-ui.service.in     # 参数化 systemd 用户态服务模板
├── bin/                              # 多智能体消息总线、群聊编排与辩论仲裁引擎
└── ui/
    ├── server.py                     # WebUI 控制面 aiohttp API 服务 (:8090)
    ├── network_helper.py             # 可插拔多驱动异地组网与 NAT/链路诊断引擎
    ├── frontend/                     # React + Vite + Tailwind 控制面前端源码
    └── tests/                        # 自动化单元与路由集成测试
```

## 安全与隐私设计

- **零硬编码密钥与私有地址**：仓库源码不包含任何固定组网密钥、个人主机 IP 或账号信息；每个实例在本地 `state/` 下独立生成随机 `UI Token`（`0600` 权限）与独立随机 `EasyTier` 组网凭证。
- **Git 提交防泄漏保护**：`state/`、`**/network_plugins/**`、`config/network_peers.json`、`**/accounts.json` 等全部运行时凭证与生成的含密钥启动脚本均默认排除在版本控制之外。

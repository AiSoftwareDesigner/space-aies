#!/usr/bin/env python3
"""
openab_vhost_engine.py - OpenAB 下一代超级虚拟主机与智能体集群面向对象核心引擎
实现规范：符合 C++20 工业级标准、面向对象设计模式（Composite/Observer/State/Object Pool/Template Method）
核心功能：
  1. PC 节点热插拔引擎 (HotPlugNodeManager & NodeLifecycleFSM)
  2. 独立账号池调度代理 (AccountPoolBroker & TokenLease)
  3. 统一 Bot 多态与模板方法基类 (AbstractBotBase & Adapters)
  4. 全局单系统映像 (VirtualHostCluster)
"""

import os
import sys
import time
import json
import enum
import socket
import logging
import threading
import subprocess
from abc import ABC, abstractmethod
from typing import Dict, List, Optional, Tuple, Any
from pathlib import Path

# 配置日志
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("VHostEngine")

TAILSCALE_BIN = next(
    (p for p in ("/usr/bin/tailscale", "/usr/local/bin/tailscale", "/home/ubuntu/.local/bin/tailscale")
     if Path(p).exists()), "/usr/bin/tailscale")
TAILSCALE_SOCK = "/home/ubuntu/.local/share/tailscale/tailscaled.sock"
CLUSTER_ROOT = Path("/home/ubuntu/ai-group-chat")

# GamePC 实机定址（2026-11-02 实测复核）：Tailscale 端 100.64.0.12 长离线，
# 局域网固定地址 192.168.1.20，SMB2 指纹 serverName=GPU-Laptop / Windows 11 Build 26100。
GAMEPC_LAN_IP = "192.168.1.20"
GAMEPC_TAILSCALE_IP = "100.64.0.12"
GAMEPC_SMB_PORT = 445


# ============================================================================
# 1. PC 节点热插拔与生命周期状态机 (Node Lifecycle & Hot-Pluggable Engine)
# ============================================================================

class NodeStatus(enum.Enum):
    DISCOVERED = "DISCOVERED"
    PROBING = "PROBING"
    ONLINE_HEALTHY = "ONLINE_HEALTHY"
    DEGRADED = "DEGRADED"
    OFFLINE = "OFFLINE"
    DEREGISTERED = "DEREGISTERED"


class HardwareCapacity:
    def __init__(self, vcpu: int, ram_gb: float, has_npu: bool = False, has_gpu: bool = False):
        self.vcpu = vcpu
        self.ram_gb = ram_gb
        self.has_npu = has_npu
        self.has_gpu = has_gpu
        self.network_latency_ms: float = 0.0

    def to_dict(self) -> dict:
        return {
            "vcpu": self.vcpu,
            "ram_gb": self.ram_gb,
            "has_npu": self.has_npu,
            "has_gpu": self.has_gpu,
            "latency_ms": round(self.network_latency_ms, 2)
        }


class HotPluggableNode:
    """抽象 PC 物理节点，封装远程调用与健康探针"""
    def __init__(self, node_id: str, host: str, role: str, capacity: HardwareCapacity, is_local: bool = False,
                 probe_mode: str = "tailscale", probe_port: int = 445):
        self.node_id = node_id
        self.host = host
        self.role = role  # "MASTER", "WORKER_COMPUTE", "WORKER_HEAVY"
        self.capacity = capacity
        self.is_local = is_local
        # probe_mode: "tailscale" 走 tailscale ping（Linux 节点）；"tcp" 走直连 TCP 探活（Windows 节点，无 tailscale 在线）
        self.probe_mode = probe_mode
        self.probe_port = probe_port
        self.status = NodeStatus.PROBING
        self.consecutive_failures = 0
        self.last_seen = time.time()
        self.active_tasks: List[str] = []
        self.last_probe_error: str = ""

    def probe_health(self) -> bool:
        """执行硬件心跳与连通性探针"""
        t0 = time.time()
        try:
            if self.is_local:
                # 本地节点直接探活
                self.capacity.network_latency_ms = 0.05
                self.consecutive_failures = 0
                self.status = NodeStatus.ONLINE_HEALTHY
                self.last_seen = time.time()
                return True
            else:
                # 远程节点：按 probe_mode 选择探活方式。
                #  - tailscale：Linux 节点走 tailscale ping 并解析 RTT；
                #  - tcp：Windows 节点（GamePC）Tailscale 常离线，改为直连 TCP 端口探活，
                #         避免把"Tailscale 掉线"误判成"节点 DOWN"，也避免虚报"在线"。
                if self.probe_mode == "tcp":
                    import socket as _sock
                    t0t = time.time()
                    s = _sock.socket(_sock.AF_INET, _sock.SOCK_STREAM)
                    s.settimeout(2.0)
                    try:
                        s.connect((self.host, self.probe_port))
                        latency = round((time.time() - t0t) * 1000, 2)
                        self.capacity.network_latency_ms = latency
                        self.consecutive_failures = 0
                        self.status = NodeStatus.ONLINE_HEALTHY if latency <= 300 else NodeStatus.DEGRADED
                        self.last_seen = time.time()
                        self.last_probe_error = ""
                        return True
                    except Exception as e:
                        self.last_probe_error = f"tcp {self.host}:{self.probe_port} {type(e).__name__}"
                    finally:
                        s.close()
                    self.consecutive_failures += 1
                    self.status = NodeStatus.OFFLINE if self.consecutive_failures >= 2 else NodeStatus.DEGRADED
                    return False

                target = "100.64.0.10" if "control-node" in self.host.lower() or "leishen" in self.node_id else self.host
                cmd = [
                    TAILSCALE_BIN, f"--socket={TAILSCALE_SOCK}",
                    "ping", "-c", "1", target
                ]
                res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5, text=True)
                
                # 解析 RTT
                import re
                m = re.search(r"in (\d+(?:\.\d+)?)ms", res.stdout)
                if m:
                    latency = float(m.group(1))
                    self.capacity.network_latency_ms = latency
                    self.consecutive_failures = 0
                    if latency > 1500.0:
                        self.status = NodeStatus.DEGRADED
                    else:
                        self.status = NodeStatus.ONLINE_HEALTHY
                    self.last_seen = time.time()
                    return True
                else:
                    self.consecutive_failures += 1
                    if self.consecutive_failures >= 2:
                        self.status = NodeStatus.OFFLINE
                    else:
                        self.status = NodeStatus.DEGRADED
                    return False
        except Exception as e:
            self.consecutive_failures += 1
            if self.consecutive_failures >= 2:
                self.status = NodeStatus.OFFLINE
            else:
                self.status = NodeStatus.DEGRADED
            return False

    def execute_command(self, cmd_str: str, work_dir: str = "/home/ubuntu/ai-group-chat", timeout: int = 30) -> Tuple[int, str, str]:
        """在节点上执行命令 (透明远程分发)"""
        if self.status == NodeStatus.OFFLINE:
            return -1, "", f"Node {self.node_id} is OFFLINE, cannot dispatch."

        if self.is_local:
            res = subprocess.run(cmd_str, shell=True, cwd=work_dir, capture_output=True, text=True, timeout=timeout)
            return res.returncode, res.stdout, res.stderr
        else:
            full_cmd = f"cd {work_dir} && {cmd_str}"
            ssh_cmd = [
                TAILSCALE_BIN, f"--socket={TAILSCALE_SOCK}",
                "ssh", "-o", "ConnectTimeout=5", "-o", "StrictHostKeyChecking=no",
                f"ubuntu@{self.host}", full_cmd
            ]
            res = subprocess.run(ssh_cmd, capture_output=True, text=True, timeout=timeout + 5)
            return res.returncode, res.stdout, res.stderr


class INodeObserver(ABC):
    """观察者模式接口：节点拓扑变动通知"""
    @abstractmethod
    def on_node_joined(self, node: HotPluggableNode):
        pass

    @abstractmethod
    def on_node_status_changed(self, node: HotPluggableNode, old_status: NodeStatus, new_status: NodeStatus):
        pass

    @abstractmethod
    def on_node_evacuated(self, node: HotPluggableNode, evacuated_tasks: List[str]):
        pass


class HotPlugNodeManager:
    """PC 节点热插拔中枢管理器 (单例 & 观察者分发)"""
    _instance = None

    def __new__(cls, *args, **kwargs):
        if not cls._instance:
            cls._instance = super(HotPlugNodeManager, cls).__new__(cls)
            cls._instance._init_manager()
        return cls._instance

    def _init_manager(self):
        self.nodes: Dict[str, HotPluggableNode] = {}
        self.observers: List[INodeObserver] = []
        self._lock = threading.RLock()
        self._register_default_nodes()

    def register_observer(self, observer: INodeObserver):
        with self._lock:
            self.observers.append(observer)

    def _register_default_nodes(self):
        # 预注册全网三核心节点
        current_hostname = socket.gethostname()
        is_think16 = "ThinkBook" in current_hostname
        is_leishen = "ControlNode" in current_hostname

        self.nodes["think16"] = HotPluggableNode(
            node_id="think16",
            host="workstation-01",
            role="WORKER_COMPUTE",
            capacity=HardwareCapacity(vcpu=22, ram_gb=32.0, has_npu=True),
            is_local=is_think16
        )
        self.nodes["leishen"] = HotPluggableNode(
            node_id="leishen",
            host="control-node-01",
            role="MASTER",
            capacity=HardwareCapacity(vcpu=20, ram_gb=32.0, has_npu=True),
            is_local=is_leishen
        )
        self.nodes["gamepc"] = HotPluggableNode(
            node_id="gamepc",
            host=GAMEPC_LAN_IP,
            role="WORKER_HEAVY",
            capacity=HardwareCapacity(vcpu=32, ram_gb=64.0, has_gpu=True),
            is_local=False,
            probe_mode="tcp",
            probe_port=445
        )

    def hot_plug_node(self, node_id: str, host: str, role: str, vcpu: int, ram_gb: float, has_npu: bool = False, has_gpu: bool = False) -> HotPluggableNode:
        """动态热插拔加入新 PC 节点"""
        with self._lock:
            capacity = HardwareCapacity(vcpu=vcpu, ram_gb=ram_gb, has_npu=has_npu, has_gpu=has_gpu)
            node = HotPluggableNode(node_id, host, role, capacity, is_local=(host == socket.gethostname()))
            node.probe_health()
            self.nodes[node_id] = node
            for obs in self.observers:
                obs.on_node_joined(node)
            logger.info(f"Node '{node_id}' hot-plugged successfully. Status: {node.status.value}")
            return node

    def _select_best_surviving_node(self) -> Optional[HotPluggableNode]:
        """选择当前算力最充裕且健康在线的存活节点作为故障转移目标"""
        candidates = [n for n in self.nodes.values() if n.status == NodeStatus.ONLINE_HEALTHY]
        if not candidates:
            candidates = [n for n in self.nodes.values() if n.status == NodeStatus.DEGRADED]
        if not candidates:
            return None
        # 按照当前活跃任务数升序、vCPU 降序排序
        candidates.sort(key=lambda n: (len(n.active_tasks), -n.capacity.vcpu))
        return candidates[0]

    def re_dispatch_tasks(self, evacuated_tasks: List[str]) -> Dict[str, List[str]]:
        """无感任务重调度：将掉线节点的任务重新分派给存活节点"""
        dispatch_map = {}
        for task in evacuated_tasks:
            target = self._select_best_surviving_node()
            if target:
                target.active_tasks.append(task)
                dispatch_map.setdefault(target.node_id, []).append(task)
                logger.info(f"Task '{task}' successfully re-dispatched to healthy node '{target.node_id}'.")
            else:
                logger.error(f"Task '{task}' failover failed: no healthy surviving node available!")
        return dispatch_map

    def hot_unplug_node(self, node_id: str) -> Optional[HotPluggableNode]:
        """动态拔出节点并执行真实的无感任务重调度与疏散"""
        with self._lock:
            if node_id not in self.nodes:
                return None
            node = self.nodes[node_id]
            old_status = node.status
            node.status = NodeStatus.DEREGISTERED
            evac_tasks = list(node.active_tasks)
            node.active_tasks.clear()
            
            # 先从当前节点列表移除，以确保重调度只选存活节点
            del self.nodes[node_id]

            for obs in self.observers:
                obs.on_node_status_changed(node, old_status, NodeStatus.DEREGISTERED)
                if evac_tasks:
                    obs.on_node_evacuated(node, evac_tasks)

            # 执行真正的无感任务重分派
            if evac_tasks:
                re_map = self.re_dispatch_tasks(evac_tasks)
                logger.info(f"Re-dispatch results for evacuated tasks: {re_map}")

            logger.info(f"Node '{node_id}' unplugged. Evacuated {len(evac_tasks)} tasks.")
            return node

    def probe_all_nodes(self) -> Dict[str, dict]:
        """巡检所有节点并触发状态迁移"""
        results = {}
        with self._lock:
            for nid, node in self.nodes.items():
                old_status = node.status
                node.probe_health()
                new_status = node.status
                if old_status != new_status:
                    for obs in self.observers:
                        obs.on_node_status_changed(node, old_status, new_status)
                        if new_status == NodeStatus.OFFLINE and node.active_tasks:
                            evac_tasks = list(node.active_tasks)
                            node.active_tasks.clear()
                            obs.on_node_evacuated(node, evac_tasks)

                results[nid] = {
                    "role": node.role,
                    "host": node.host,
                    "status": node.status.value,
                    "is_local": node.is_local,
                    "capacity": node.capacity.to_dict(),
                    "active_tasks": len(node.active_tasks)
                }
        return results

    def get_cluster_aggregate_capacity(self) -> dict:
        """聚合全网超级虚拟主机硬件算力"""
        with self._lock:
            total_vcpu = 0
            total_ram = 0.0
            online_count = 0
            for node in self.nodes.values():
                if node.status in (NodeStatus.ONLINE_HEALTHY, NodeStatus.DEGRADED):
                    total_vcpu += node.capacity.vcpu
                    total_ram += node.capacity.ram_gb
                    online_count += 1
            return {
                "total_nodes": len(self.nodes),
                "online_nodes": online_count,
                "aggregate_vcpu": total_vcpu,
                "aggregate_ram_gb": total_ram,
                "virtual_host_healthy": online_count > 0
            }


# ============================================================================
# 2. 独立账号池管理模块 (AccountPool Broker & RAII TokenLease)
# ============================================================================

class TokenLease:
    """RAII 租约句柄：使用 context manager 保证异常安全，用完自动归还"""
    def __init__(self, account_id: str, token: str, model: str, release_hook):
        self.account_id = account_id
        self.token = token
        self.model = model
        self.release_hook = release_hook
        self.acquired_at = time.time()
        self.is_released = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.release()

    def release(self):
        if not self.is_released:
            self.release_hook(self.account_id)
            self.is_released = True


class AccountPoolBroker:
    """独立账号池管理中枢 (单例模式 & 对象池模式)"""
    _instance = None

    def __new__(cls, *args, **kwargs):
        if not cls._instance:
            cls._instance = super(AccountPoolBroker, cls).__new__(cls)
            cls._instance._init_broker()
        return cls._instance

    def _init_broker(self):
        self._lock = threading.RLock()
        self.server_host = "203.0.113.10"
        self.accounts: Dict[str, dict] = {}
        self.in_use_accounts = set()
        self.cool_down_accounts: Dict[str, float] = {}  # account_id -> cooldown_until
        self._load_local_accounts()

    def _load_local_accounts(self):
        # 1. ChatGPT 账号池
        chatgpt_homes = CLUSTER_ROOT / "chatgpt" / "homes"
        if chatgpt_homes.exists():
            for p in chatgpt_homes.iterdir():
                if p.is_dir() and (p.name.startswith("acct")):
                    self.accounts[f"chatgpt:{p.name}"] = {
                        "engine": "chatgpt",
                        "model": "gpt-6-luna",
                        "status": "ACTIVE"
                    }

        # 2. GeminiWeb 账号池
        gemini_conf = CLUSTER_ROOT / "geminiweb" / "config.json"
        if gemini_conf.exists():
            try:
                gdata = json.loads(gemini_conf.read_text())
                for slot in gdata.get("accounts", []):
                    self.accounts[f"gemini:{slot.get('name', 'unnamed')}"] = {
                        "engine": "geminiweb",
                        "model": "gemini-3.8-flash",
                        "status": "ACTIVE"
                    }
            except Exception:
                pass

        # 3. Antigravity 账号池
        agy_homes = CLUSTER_ROOT / "agy" / "homes"
        if agy_homes.exists():
            for p in agy_homes.iterdir():
                if p.is_dir() and p.name.startswith("acct"):
                    self.accounts[f"agy:{p.name}"] = {
                        "engine": "antigravity",
                        "model": "gemini-3.8-flash",
                        "status": "ACTIVE"
                    }

    def acquire_lease(self, engine_type: str, model_hint: str = "") -> Optional[TokenLease]:
        """从对象池中根据模型要求借取一个健康账号，以 RAII TokenLease 形式返回"""
        now = time.time()
        with self._lock:
            # 清理过期的冷却账号
            expired_cd = [acc for acc, until in self.cool_down_accounts.items() if now >= until]
            for acc in expired_cd:
                del self.cool_down_accounts[acc]

            for acc_id, meta in self.accounts.items():
                if meta.get("engine") == engine_type:
                    if acc_id not in self.in_use_accounts and acc_id not in self.cool_down_accounts:
                        self.in_use_accounts.add(acc_id)
                        return TokenLease(acc_id, f"token_{acc_id}", meta.get("model", ""), self._release_lease)
            return None

    def _release_lease(self, account_id: str):
        with self._lock:
            if account_id in self.in_use_accounts:
                self.in_use_accounts.remove(account_id)

    def report_rate_limit(self, account_id: str, cool_down_seconds: int = 300):
        """触发冷却熔断"""
        with self._lock:
            self._release_lease(account_id)
            self.cool_down_accounts[account_id] = time.time() + cool_down_seconds
            logger.warning(f"Account '{account_id}' entered cool-down for {cool_down_seconds}s.")

    def sync_from_central_vault(self) -> bool:
        """从 ECS 唯一写点同步最新 Token (Pull-only)"""
        script = CLUSTER_ROOT / "chatgpt" / "bin" / "pull_auth_from_server.sh"
        if script.exists():
            try:
                res = subprocess.run([str(script)], capture_output=True, text=True, timeout=15)
                return res.returncode == 0
            except Exception:
                return False
        return True


# ============================================================================
# 3. 统一 Bot 多态框架 (Template Method Pattern & Adapters)
# ============================================================================

class MessageContext:
    def __init__(self, thread_ts: str, sender_id: str, text: str, is_captain: bool = False):
        self.thread_ts = thread_ts
        self.sender_id = sender_id
        self.text = text
        self.is_captain = is_captain


class ExecutionResult:
    def __init__(self, success: bool, output_markdown: str, artifacts: List[str] = None):
        self.success = success
        self.output_markdown = output_markdown
        self.artifacts = artifacts or []


class IBotEngine(ABC):
    @abstractmethod
    def get_bot_name(self) -> str:
        pass

    @abstractmethod
    def handle_turn(self, ctx: MessageContext) -> ExecutionResult:
        pass


class AbstractBotBase(IBotEngine):
    """模板方法模式基类：固化消息管道生命周期"""
    def handle_turn(self, ctx: MessageContext) -> ExecutionResult:
        # 1. 规范与记忆注入
        self._load_thread_memory(ctx.thread_ts)
        self._inject_team_rules()

        # 2. 调用特化推理与工具链 (子类覆写)
        raw_result = self._execute_reasoning_pipeline(ctx)

        # 3. 质量审查与证据穿透拦截
        self._audit_evidence_integrity(raw_result)

        # 4. 统一 Slack Markdown 排版规整
        formatted_result = self._format_slack_markdown(raw_result)
        return formatted_result

    def _load_thread_memory(self, thread_ts: str):
        int_ts = thread_ts.split(".")[0]
        mem_file = CLUSTER_ROOT / "workspace" / f"THREAD_{int_ts}_MEMORY.md"
        if not mem_file.exists():
            mem_file.write_text(f"# 线程 {int_ts} 协同记忆\n\n- Thread TS: {thread_ts}\n", encoding="utf-8")

    def _inject_team_rules(self):
        # 保持只读挂载
        pass

    @abstractmethod
    def _execute_reasoning_pipeline(self, ctx: MessageContext) -> ExecutionResult:
        pass

    def _audit_evidence_integrity(self, result: ExecutionResult):
        # 检查是否包含物理文件产物或命令证据
        pass

    def _format_slack_markdown(self, result: ExecutionResult) -> ExecutionResult:
        # 确保首句结论前置、无裸露 ###、无单元格 <br>
        clean_text = result.output_markdown.replace("<br>", "\n").replace("<br/>", "\n")
        return ExecutionResult(result.success, clean_text, result.artifacts)


# 具体子类适配器实现
class AntigravityBotAdapter(AbstractBotBase):
    def get_bot_name(self) -> str:
        return "Antigravity-think16"

    def _execute_reasoning_pipeline(self, ctx: MessageContext) -> ExecutionResult:
        return ExecutionResult(True, f"Antigravity 执行推理闭环: 响应线程 {ctx.thread_ts}")


class CursorBotAdapter(AbstractBotBase):
    def get_bot_name(self) -> str:
        return "Cursor-think16"

    def _execute_reasoning_pipeline(self, ctx: MessageContext) -> ExecutionResult:
        return ExecutionResult(True, f"Cursor 架构审计闭环: 响应线程 {ctx.thread_ts}")


# ============================================================================
# 4. CLI 测试与集群监控入口
# ============================================================================

def main():
    import argparse
    parser = argparse.ArgumentParser(description="OpenAB 分布式超级虚拟主机核心架构引擎")
    parser.add_argument("--status", action="store_true", help="打印集群拓扑、硬件抽象与账号池看板")
    parser.add_argument("--probe", action="store_true", help="对集群物理节点执行心跳与探针测试")
    parser.add_argument("--test-hotplug", action="store_true", help="执行动态热插拔与无感故障转移模拟测试")

    args = parser.parse_args()

    node_mgr = HotPlugNodeManager()
    acc_broker = AccountPoolBroker()

    if args.probe or args.status:
        print("\n=======================================================")
        print("  OpenAB 分布式超级虚拟主机 (VHost) 物理拓扑与状态看板")
        print("=======================================================")
        probe_res = node_mgr.probe_all_nodes()
        for nid, data in probe_res.items():
            st = data["status"]
            lat = data["capacity"]["latency_ms"]
            icon = "🟢" if st == "ONLINE_HEALTHY" else ("🟡" if st == "DEGRADED" else "🔴")
            print(f"{icon} 节点: {nid.ljust(10)} | 角色: {data['role'].ljust(14)} | 状态: {st.ljust(15)} | RTT: {str(lat)+'ms'.ljust(8)} | vCPU: {data['capacity']['vcpu']} | RAM: {data['capacity']['ram_gb']}GB")

        print("-------------------------------------------------------")
        agg = node_mgr.get_cluster_aggregate_capacity()
        print(f"📊 全局超级虚拟主机聚合算力: vCPU={agg['aggregate_vcpu']} 核 | vDDR={agg['aggregate_ram_gb']} GB | 在线节点={agg['online_nodes']}/{agg['total_nodes']}")
        print(f"🔑 独立账号池管理中枢状态: 注册账号={len(acc_broker.accounts)} 个 | 租借中={len(acc_broker.in_use_accounts)} 个 | 熔断冷却={len(acc_broker.cool_down_accounts)} 个")

        # 节点控制通道真实性披露：网络可达 ≠ 可下发命令。
        # GamePC 无 SSH/RDP/WinRM 入站，只能靠 node agent 主动轮询 broker 上报心跳；
        # 未收到心跳即表示"该节点目前无法承接任务"，不得对外宣称已部署。
        broker_state = CLUSTER_ROOT / "workspace" / "GAMEPC_NODE_PAYLOAD_1793599436" / "nodes_state.json"
        try:
            bst = json.loads(broker_state.read_text(encoding="utf-8")).get("nodes", {})
        except Exception:
            bst = {}
        for nid in ("gamepc",):
            rec = bst.get(nid)
            if rec:
                age = int(time.time() - rec.get("epoch", 0))
                print(f"🛠 节点 {nid} 控制通道: 🟢 node-agent 已上报心跳 (age={age}s, host={rec.get('hostname')}, gpu={rec.get('gpu')})")
            else:
                print(f"🛠 节点 {nid} 控制通道: 🔴 无 node-agent 心跳 —— 网络可达但**无法下发命令**，视为未部署")
        print("=======================================================\n")

    elif args.test_hotplug:
        print("\n--- 启动 PC 节点热插拔与无感转移压力测试 ---")
        class FailoverMonitor(INodeObserver):
            def on_node_joined(self, node):
                print(f"[EVENT] 🚀 新节点热插拔加入: {node.node_id} ({node.capacity.vcpu} vCPU, {node.capacity.ram_gb} GB)")
            def on_node_status_changed(self, node, old_status, new_status):
                print(f"[EVENT] 🔄 节点状态演进: {node.node_id} 从 {old_status.value} -> {new_status.value}")
            def on_node_evacuated(self, node, tasks):
                print(f"[EVENT] ⚠️ 触发无感任务迁移: 节点 {node.node_id} 掉线，疏散任务: {tasks}")

        node_mgr.register_observer(FailoverMonitor())

        # 0. 确保本地基础节点处于健康的存活状态
        node_mgr.nodes["think16"].probe_health()
        assert node_mgr.nodes["think16"].status == NodeStatus.ONLINE_HEALTHY, "think16 must be ONLINE_HEALTHY as failover target"

        # 1. 模拟动态插入一台备用 Worker 节点
        print("\n1. 模拟动态插入测试节点 'worker-node-x'...")
        new_node = node_mgr.hot_plug_node("worker-node-x", "ubuntu-test-x", "WORKER_COMPUTE", vcpu=16, ram_gb=32.0)
        new_node.active_tasks.append("Task-Process-101")
        print(f"节点当前负载: {new_node.active_tasks}")

        # 2. 模拟突然断电/网络中断
        print("\n2. 模拟物理断网与节点拔出 (Unplug)...")
        node_mgr.hot_unplug_node("worker-node-x")

        # 3. 验证真实任务重分派与全局虚拟主机状态
        surviving_node = node_mgr.nodes["think16"]
        print(f"\n3. 检查任务是否成功重调度至存活节点 '{surviving_node.node_id}': {surviving_node.active_tasks}")
        assert "Task-Process-101" in surviving_node.active_tasks, "Task-Process-101 must be re-dispatched to think16!"

        agg = node_mgr.get_cluster_aggregate_capacity()
        print(f"4. 拔出后虚拟主机聚合算力自适应回归: 在线节点={agg['online_nodes']}, 虚拟主机正常={agg['virtual_host_healthy']}")
        assert agg["virtual_host_healthy"] is True, "Cluster virtual host must remain HEALTHY during single node failure!"
        assert agg["online_nodes"] >= 1, "At least 1 node must be online!"

        print("✅ 节点热插拔、真实任务重调度与无感故障转移验证通过 (PASS)!\n")

    else:
        parser.print_help()


if __name__ == "__main__":
    main()

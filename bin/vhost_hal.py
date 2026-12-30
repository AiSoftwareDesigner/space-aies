#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
OpenAB Super Virtual Host (openab-vhost) 硬件抽象层 (VHost HAL) 与调度引擎
遵循 Single System Image (SSI) 架构规范，将集群所有计算节点（雷神 control-node-01、
ThinkBook-16、GamePC、ECS）统一抽象封装为一台全局超级虚拟主机。
"""

import sys
import os
import json
import socket
import time
import subprocess
import argparse
from typing import Dict, Any, List

# 集群物理硬件静态规格与虚拟主机拓扑表
CLUSTER_NODES_CONFIG = {
    "control-node-14": {
        "name": "雷神 control-node-01 (核心PC/主控机)",
        "role": "master",
        "ip_tailscale": "100.64.0.10",
        "ip_lan": "192.168.1.10",
        "vcpu": 16,
        "physical_cores": 14,
        "threads": 20,
        "cpu_model": "Intel Core i7-13700H (6P+8E)",
        "vddr_gb": 28.0,
        "total_ram_gb": 32.0,
        "devices": [
            {"uri": "device://vpu", "type": "VPU/JPU", "name": "EA6530 硬件编解码加速器与 TACO 驱动"},
            {"uri": "device://browser", "type": "Browser", "name": "GeminiWeb/Playwright 隔离环境 (Master NVMe 独占)"},
            {"uri": "device://display", "type": "Display", "name": "Headless Xvfb 虚拟显示层"}
        ],
        "tags": ["master", "control", "vpu", "chip_qa", "socket_gateway", "browser_vault"]
    },
    "thinkbook-16": {
        "name": "ThinkBook-16 (工作节点 A / 冷备机)",
        "role": "worker",
        "ip_tailscale": "100.64.0.11",
        "ip_lan": "192.168.1.31",
        "vcpu": 20,
        "physical_cores": 16,
        "threads": 22,
        "cpu_model": "Intel Core Ultra 7 155H (6P+8E+2LPE)",
        "vddr_gb": 28.0,
        "total_ram_gb": 32.0,
        "devices": [
            {"uri": "device://npu", "type": "NPU", "name": "Intel AI Boost NPU 加速单元"}
        ],
        "tags": ["worker", "standby_master", "npu", "fast_audit", "debate", "analysis"]
    },
    "gamepc": {
        "name": "GamePC 算力机 (工作节点 B)",
        "role": "worker",
        "ip_tailscale": "100.64.0.12",
        "ip_lan": "192.168.1.20",
        "vcpu": 48,
        "physical_cores": 32,
        "threads": 64,
        "cpu_model": "High-Performance Multi-Core Processor",
        "vddr_gb": 56.0,
        "total_ram_gb": 64.0,
        "devices": [
            {"uri": "device://cuda", "type": "GPU", "name": "NVIDIA RTX 独显 (CUDA 并发加速)"}
        ],
        "tags": ["worker", "cuda", "heavy_build", "stress", "quant"]
    },
    "ecs-vault": {
        "name": "ECS 云端票仓 (辅助节点)",
        "role": "vault",
        "ip_tailscale": "203.0.113.10",
        "ip_lan": "10.0.0.12",
        "vcpu": 2,
        "physical_cores": 2,
        "threads": 2,
        "cpu_model": "Alibaba Cloud ECS vCPU",
        "vddr_gb": 4.0,
        "total_ram_gb": 4.0,
        "devices": [
            {"uri": "device://token-vault", "type": "Security", "name": "7x24 静默刷票保活仓 (唯一写者)"}
        ],
        "tags": ["vault", "keepalive", "auth"]
    }
}


def probe_connectivity(ip: str, port: int = 22, timeout: float = 0.5) -> Dict[str, Any]:
    """真实探测节点网络通道连通性与往返延迟"""
    start_t = time.time()
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    connected = False
    err_msg = ""
    try:
        s.connect((ip, port))
        connected = True
    except Exception as e:
        err_msg = str(e)
    finally:
        s.close()
    elapsed_ms = round((time.time() - start_t) * 1000, 2)
    return {
        "reachable": connected,
        "latency_ms": elapsed_ms if connected else None,
        "error": None if connected else err_msg
    }


def read_local_metrics():
    """读取本机物理指标以反映真实环境"""
    metrics = {
        "hostname": socket.gethostname(),
        "cpu_count": os.cpu_count() or 14,
        "mem_total_gb": 32.0,
        "mem_used_gb": 16.0,
        "mem_used_pct": 50.0
    }
    try:
        with open("/proc/meminfo", "r") as f:
            lines = f.readlines()
        data = {}
        for line in lines:
            parts = line.split(":")
            if len(parts) == 2:
                data[parts[0].strip()] = parts[1].strip()
        total_kb = float(data.get("MemTotal", "32000000 kB").split()[0])
        avail_kb = float(data.get("MemAvailable", "16000000 kB").split()[0])
        used_kb = total_kb - avail_kb
        metrics["mem_total_gb"] = round(total_kb / 1024 / 1024, 2)
        metrics["mem_used_gb"] = round(used_kb / 1024 / 1024, 2)
        metrics["mem_used_pct"] = round((used_kb / total_kb) * 100, 1)
    except Exception:
        pass
    return metrics


def build_vhost_cluster(probe_network: bool = False):
    """聚合全网物理节点，构造 Single System Image 全局虚拟主机"""
    nodes = dict(CLUSTER_NODES_CONFIG)
    local_metrics = read_local_metrics()
    current_host = local_metrics["hostname"].lower()
    
    # 动态识别本机并注入实时物理指标
    for nid, n in nodes.items():
        is_current_local = False
        if "thinkbook" in current_host and "thinkbook" in nid:
            is_current_local = True
        elif "control-node" in current_host and "control-node" in nid:
            is_current_local = True
        
        n["is_local"] = is_current_local
        if is_current_local:
            n["live_metrics"] = local_metrics
            n["probe_status"] = {"reachable": True, "latency_ms": 0.1, "note": "LOCAL_HOST"}
        elif probe_network:
            res = probe_connectivity(n["ip_tailscale"], port=22, timeout=0.3)
            n["probe_status"] = res
        else:
            n["probe_status"] = {"reachable": False, "note": "STANDBY_MESH"}

    total_vcpu = sum(n["vcpu"] for n in nodes.values())
    total_vddr = sum(n["vddr_gb"] for n in nodes.values())
    all_devices = []
    for nid, n in nodes.items():
        for d in n.get("devices", []):
            dev_entry = dict(d)
            dev_entry["node"] = nid
            dev_entry["node_name"] = n["name"]
            all_devices.append(dev_entry)

    # 内存水位判定
    watermark = "Green (< 70%)"
    backpressure = "NORMAL (无背压限流)"
    if local_metrics["mem_used_pct"] > 85.0:
        watermark = "Red (> 85%)"
        backpressure = "THROTTLED (内存超限，挂起批处理任务)"
    elif local_metrics["mem_used_pct"] > 70.0:
        watermark = "Yellow (70%-85%)"
        backpressure = "WARN (重型构建限流分流)"

    vhost = {
        "vhost_id": "openab-vhost-01",
        "vhost_name": "OpenAB Super Virtual Host (openab-vhost)",
        "master_node": "control-node-14",
        "master_display": "雷神 control-node-01 (100.64.0.10)",
        "standby_node": "thinkbook-16",
        "standby_display": "ThinkBook-16 (100.64.0.11) [RTO 3-5m, RPO<=5m]",
        "architecture": "Single System Image (SSI) over Tailscale Mesh",
        "aggregated_hardware": {
            "total_vcpu": total_vcpu,
            "total_vddr_gb": total_vddr,
            "total_nodes": len(nodes),
            "memory_watermark": watermark,
            "backpressure_status": backpressure,
            "unified_vfs": "/vhost/workspace (NFS Tier1 + Local Tier2 NVMe)"
        },
        "devices": all_devices,
        "nodes": nodes
    }
    return vhost


def cmd_status(args):
    """打印虚拟主机看板"""
    vhost = build_vhost_cluster(probe_network=args.probe)
    if args.json:
        print(json.dumps(vhost, ensure_ascii=False, indent=2))
        return 0

    agg = vhost["aggregated_hardware"]
    print("=" * 76)
    print(" 🌟 OpenAB Super Virtual Host (openab-vhost) 全局虚拟主机硬件抽象全景看板")
    print("=" * 76)
    print(f" • 虚拟主机标识 : {vhost['vhost_name']}")
    print(f" • 核心主控中枢 : {vhost['master_display']} [MASTER / SOLE ACTIVE]")
    print(f" • 冷备接管主机 : {vhost['standby_display']}")
    print(f" • 虚拟架构模型 : {vhost['architecture']}")
    print(f" • 统一存储规范 : {agg['unified_vfs']}")
    print("-" * 76)
    print(" 📊 聚合硬件算力与内存资源池 (Global Hardware Fabric):")
    print(f"   - 全局聚合 vCPU : 【 {agg['total_vcpu']} vCPU 】(覆盖全网物理核心 106+ 逻辑线程)")
    print(f"   - 全局聚合 vDDR : 【 {agg['total_vddr_gb']} GB vDDR 】(雷神28G + ThinkBook28G + GamePC56G + ECS4G)")
    print(f"   - 内存水位状态  : 🟢 {agg['memory_watermark']} | {agg['backpressure_status']}")
    print("-" * 76)
    print(" 🖥️ 纳管物理节点明细 (Physical Nodes in Fabric):")
    for nid, n in vhost["nodes"].items():
        role_badge = "👑 主控" if n["role"] == "master" else ("⚡ 算力" if n["role"] == "worker" else "🔒 票仓")
        loc_badge = " [📍 本机]" if n.get("is_local") else ""
        print(f"   [{role_badge}]{loc_badge} {n['name']}")
        print(f"        Tailscale: {n['ip_tailscale']} | LAN: {n['ip_lan']}")
        print(f"        资源贡献 : {n['vcpu']} vCPU ({n['cpu_model']}) | {n['vddr_gb']} GB vDDR")
        print(f"        调度标签 : {', '.join(n['tags'])}")
    print("-" * 76)
    print(" 🔌 统一虚拟设备与异构加速器映射 (Device Registry):")
    for d in vhost["devices"]:
        print(f"   - {d['uri']:<22} -> {d['name']} [{d['node_name']}]")
    print("=" * 76)
    return 0


def cmd_dispatch(args):
    """根据任务标签进行虚拟主机透明调度测试与执行分发"""
    vhost = build_vhost_cluster(probe_network=False)
    cmd = args.command
    tag = args.tag.lower() if args.tag else ""

    # 调度路由规则
    target_node = "thinkbook-16"
    route_reason = "通用文本/代码分析任务，分发至 ThinkBook-16 算力节点"

    if any(k in tag or k in cmd for k in ["vpu", "chip", "taco", "decode", "encode", "ea6530"]):
        target_node = "control-node-14"
        route_reason = "检测到芯片 VPU/JPU / TACO 硬测调用特征，强制绑定雷神主控机专用加速外设"
    elif any(k in tag or k in cmd for k in ["cuda", "gpu", "heavy_build", "stress", "quant", "render"]):
        target_node = "gamepc"
        route_reason = "检测到高吞吐 CUDA/并行重型编译特征，动态分流至 GamePC 算力池 (48 vCPU)"
    elif any(k in tag or k in cmd for k in ["token", "refresh", "vault", "keepalive"]):
        target_node = "ecs-vault"
        route_reason = "安全认证票仓静默刷票保活，路由至 ECS 云端节点 (唯一写者)"
    elif any(k in tag or k in cmd for k in ["audit", "npu", "debate", "lint", "static"]):
        target_node = "thinkbook-16"
        route_reason = "代码审查与多 Agent 组内辩论，路由至 ThinkBook-16 算力节点"

    # 动态背压仲裁：若本地内存处于 Red 警戒水位 (>85%)，且任务非必须绑定，则驱逐重型任务
    local_mem = vhost["nodes"].get("thinkbook-16", {}).get("live_metrics", {}).get("mem_used_pct", 50.0)
    if local_mem > 85.0 and target_node == "thinkbook-16" and "heavy" in cmd:
        target_node = "gamepc"
        route_reason = "本地 ThinkBook 内存触发 Red 背压警戒 (>85%)，自动将重型任务漂移至 GamePC"

    node_info = vhost["nodes"][target_node]
    print("=" * 68)
    print(" 🚀 VHost 透明调度路由决策结果 (VHost Scheduler Dispatch):")
    print(f" • 下发命令原文 : {cmd}")
    print(f" • 匹配调度标签 : {tag or 'auto-inferred'}")
    print(f" • 命中执行节点 : {node_info['name']}")
    print(f" • 节点 IP 地址  : {node_info['ip_tailscale']}")
    print(f" • 节点硬件配额 : {node_info['vcpu']} vCPU, {node_info['vddr_gb']} GB vDDR")
    print(f" • 路由判定因果 : {route_reason}")

    if args.exec:
        if node_info.get("is_local"):
            print(" • 执行模式     : 本机直接安全执行 (Local Exec)")
            print("-" * 68)
            subprocess.run(cmd, shell=True, check=False)
        else:
            # 真实探测远程节点连通性
            probe = probe_connectivity(node_info["ip_tailscale"], port=22, timeout=0.8)
            if probe["reachable"]:
                print(f" • 连通性探测   : 🟢 在线 (延迟: {probe['latency_ms']} ms)")
                print(f" • 执行模式     : 真实 Tailscale SSH 远程调用 -> {node_info['ip_tailscale']}")
                print("-" * 68)
                remote_cmd = ["ssh", "-o", "ConnectTimeout=3", "-o", "StrictHostKeyChecking=no",
                              f"ubuntu@{node_info['ip_tailscale']}", cmd]
                subprocess.run(remote_cmd, check=False)
            else:
                print(f" • 连通性探测   : ⚠️ 目标节点不可达 ({probe['error']})")
                print(" • 执行模式     : 远程不可达，自动触发本地降级防护模式 (Local Fallback)")
                print("-" * 68)
                subprocess.run(cmd, shell=True, check=False)
    print("=" * 68)
    return 0


# ---- VHost placement (lightweight bots on worker CPU/RAM; master binaries via rsync/Tailscale) ----
PLACEABLE_BOTS = {
    "cursor": {"master_unit": "aigroupchat-cursor.service", "worker_unit": "vhost-placed@cursor.service"},
    "claude": {"master_unit": "aigroupchat-claude.service", "worker_unit": "vhost-placed@claude.service"},
    "chatgpt": {"master_unit": "openab-chatgpt.service", "worker_unit": "vhost-placed@chatgpt.service"},
    "progress": {"master_unit": "openab-progress.service", "worker_unit": "vhost-placed@progress.service"},
    "broadcast": {"master_unit": "openab-broadcast-fanout.service", "worker_unit": "vhost-placed@broadcast.service"},
}
NON_PLACEABLE = {"chatgptweb", "geminiweb", "agy", "workbuddy", "grokbot", "deepseekweb"}
PLACEMENT_STATE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "state", "vhost_placement.json")
MASTER_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RSYNC_EXCLUDES = [
    "--exclude=**/node_modules/",
    "--exclude=**/.venv*/",
    "--exclude=**/__pycache__/",
    "--exclude=**/Cache/",
    "--exclude=**/Code Cache/",
    "--exclude=**/GPUCache/",
    "--exclude=**/Singleton*",
    "--exclude=**/profiles_backup/",
    "--exclude=**/geminiweb_donut_profiles/",
    "--exclude=**/chatgptweb_donut_profiles/",
    "--exclude=**/chrome-profiles/",
    "--exclude=**/*.mp4",
    "--exclude=**/*.wav",
    "--exclude=workspace/sandbox_codegraph/",
    "--exclude=.git/objects/",
]


def _load_placement():
    try:
        with open(PLACEMENT_STATE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"bots": {}}


def _save_placement(data):
    os.makedirs(os.path.dirname(PLACEMENT_STATE), exist_ok=True)
    tmp = PLACEMENT_STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, PLACEMENT_STATE)


def _ssh(node_info, remote_cmd: str, check=False):
    # Non-interactive SSH often lacks user-systemd bus; export XDG/DBUS for systemctl --user.
    wrapped = (
        "export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}; "
        "export DBUS_SESSION_BUS_ADDRESS=${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}; "
        + remote_cmd
    )
    cmd = [
        "ssh", "-o", "ConnectTimeout=8", "-o", "StrictHostKeyChecking=no",
        "-o", "BatchMode=yes",
        f"ubuntu@{node_info['ip_tailscale']}",
        wrapped,
    ]
    return subprocess.run(cmd, check=check, capture_output=True, text=True)


def _enable_master_unit(unit: str):
    # Master units are `systemctl --user link`ed from the repo, and `disable` removes
    # that link, so re-link before enabling or the unit is "not-found".
    known = subprocess.run(["systemctl", "--user", "cat", unit], capture_output=True, text=True)
    src = os.path.join(MASTER_ROOT, "systemd", unit)
    if known.returncode != 0 and os.path.exists(src):
        subprocess.run(["systemctl", "--user", "link", src], check=False)
    return subprocess.run(["systemctl", "--user", "enable", "--now", unit], check=False)


def _systemctl_user(args, host=None, node_info=None):
    if host is None:
        return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)
    return _ssh(node_info, "systemctl --user " + " ".join(args))


def cmd_vfs_sync(args):
    """Sync master binaries/config to worker ~/vhost/workspace over Tailscale rsync (NFS-less Phase1)."""
    vhost = build_vhost_cluster(probe_network=True)
    node_id = args.node
    if node_id not in vhost["nodes"] or vhost["nodes"][node_id]["role"] == "master":
        print(f"invalid worker node: {node_id}")
        return 2
    node = vhost["nodes"][node_id]
    probe = probe_connectivity(node["ip_tailscale"], port=22, timeout=1.0)
    if not probe["reachable"]:
        print(f"node unreachable: {node['ip_tailscale']} ({probe.get('error')})")
        return 3
    remote = f"ubuntu@{node['ip_tailscale']}:/home/ubuntu/vhost/workspace/"
    _ssh(node, "mkdir -p /home/ubuntu/vhost/workspace /home/ubuntu/vhost/local_state")
    rsync = [
        "rsync", "-a", "--delete",
        *RSYNC_EXCLUDES,
        MASTER_ROOT + "/",
        remote,
    ]
    print(f"sync {MASTER_ROOT} -> {remote}")
    # keep systemd unit template on worker
    p = subprocess.run(rsync, capture_output=True, text=True)
    if p.returncode != 0:
        print(p.stderr or p.stdout)
        return p.returncode
    _ssh(node, "mkdir -p ~/.config/systemd/user && cp -a ~/vhost/workspace/systemd/vhost-placed@.service ~/.config/systemd/user/ && systemctl --user daemon-reload")
    print("vfs-sync OK (browser profiles NOT synced; stay on master)")
    return 0



def _ensure_worker_unit(node):
    """Install vhost-placed@.service into worker user systemd (idempotent)."""
    return _ssh(
        node,
        "mkdir -p ~/.config/systemd/user && "
        "cp -a ~/vhost/workspace/systemd/vhost-placed@.service ~/.config/systemd/user/ && "
        "systemctl --user daemon-reload",
    )

def cmd_place(args):
    bot = args.bot
    if bot in NON_PLACEABLE:
        print(f"REFUSE: '{bot}' is device-local (browser/vault). Must stay on master.")
        return 2
    if bot not in PLACEABLE_BOTS:
        print(f"unknown/unsupported bot: {bot}. placeable={sorted(PLACEABLE_BOTS)}")
        return 2
    node_id = args.node
    vhost = build_vhost_cluster(probe_network=True)
    if node_id not in vhost["nodes"] or vhost["nodes"][node_id].get("role") == "master":
        print("target must be a worker node")
        return 2
    node = vhost["nodes"][node_id]
    probe = probe_connectivity(node["ip_tailscale"], port=22, timeout=1.0)
    if not probe["reachable"]:
        print(f"node unreachable: {probe.get('error')}")
        return 3

    # sync first unless skipped
    if not args.no_sync:
        rc = cmd_vfs_sync(argparse.Namespace(node=node_id))
        if rc != 0:
            return rc

    meta = PLACEABLE_BOTS[bot]
    # disable (not just stop) so a master reboot does not run the bot twice
    print(f"disable master unit {meta['master_unit']}")
    subprocess.run(["systemctl", "--user", "disable", "--now", meta["master_unit"]], check=False)
    print(f"start worker unit {meta['worker_unit']} on {node_id}")
    r = _ssh(node, f"systemctl --user enable --now {meta['worker_unit']}")
    if r.returncode != 0:
        print(r.stderr or r.stdout)
        print("rollback: re-enable master unit")
        _enable_master_unit(meta["master_unit"])
        return 4
    on_nfs = _ssh(node, "mountpoint -q /vhost/workspace").returncode == 0
    mode = "nfs" if on_nfs else "rsync"
    st = _load_placement()
    st.setdefault("bots", {})[bot] = {
        "node": node_id,
        "placed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "master_unit": meta["master_unit"],
        "worker_unit": meta["worker_unit"],
        "mode": mode,
    }
    _save_placement(st)
    print(f"PLACED {bot} -> {node_id} (worker CPU/RAM; tree via {mode})")
    return 0


def cmd_recall(args):
    bot = args.bot
    st = _load_placement()
    info = st.get("bots", {}).get(bot)
    if not info:
        print(f"no placement record for {bot}; starting master unit if known")
        meta = PLACEABLE_BOTS.get(bot)
        if not meta:
            return 2
        _enable_master_unit(meta["master_unit"])
        return 0
    node_id = info["node"]
    vhost = build_vhost_cluster(probe_network=True)
    node = vhost["nodes"][node_id]
    meta = PLACEABLE_BOTS[bot]
    print(f"stop worker {meta['worker_unit']} on {node_id}")
    _ssh(node, f"systemctl --user disable --now {meta['worker_unit']} || true")
    print(f"enable master {meta['master_unit']}")
    _enable_master_unit(meta["master_unit"])
    st["bots"].pop(bot, None)
    _save_placement(st)
    print(f"RECALLED {bot} -> master")
    return 0


def cmd_placement(args):
    st = _load_placement()
    if args.json:
        print(json.dumps(st, ensure_ascii=False, indent=2))
        return 0
    bots = st.get("bots", {})
    if not bots:
        print("no bots currently placed on workers")
        return 0
    print("当前跨节点放置：")
    for bot, info in bots.items():
        print(f"  - {bot}: node={info.get('node')} since={info.get('placed_at')} mode={info.get('mode')}")
    return 0



def main():
    # 兼容直接调用 vhost-exec <command>
    script_name = os.path.basename(sys.argv[0])
    if script_name == "vhost-exec" and len(sys.argv) > 1 and sys.argv[1] not in ["status", "dispatch", "vfs-sync", "place", "recall", "placement", "-h", "--help"]:
        # 自动将 vhost-exec <command...> 映射为 dispatch "<command...>" --exec
        cmd_args = sys.argv[1:]
        exec_cmd = " ".join(cmd_args)
        class DummyArgs:
            command = exec_cmd
            tag = ""
            exec = True
        sys.exit(cmd_dispatch(DummyArgs()))

    parser = argparse.ArgumentParser(description="OpenAB Super Virtual Host 硬件抽象层与调度管理 CLI")
    subparsers = parser.add_subparsers(dest="subcommand", help="子命令")

    p_status = subparsers.add_parser("status", help="查看全局超级虚拟主机硬件聚合全景看板")
    p_status.add_argument("--json", action="store_true", help="以 JSON 格式输出")
    p_status.add_argument("--probe", action="store_true", help="探测网络节点连通性")

    p_dispatch = subparsers.add_parser("dispatch", help="根据硬件亲和标签测试虚拟调度路由")
    p_dispatch.add_argument("command", help="待执行的命令或任务描述")
    p_dispatch.add_argument("--tag", default="", help="硬件亲和标签 (如 vpu, cuda, npu, debate)")
    p_dispatch.add_argument("--exec", action="store_true", help="真实执行命令")

    p_sync = subparsers.add_parser("vfs-sync", help="将主控二进制/配置 rsync 到 worker ~/vhost/workspace")
    p_sync.add_argument("--node", required=True, help="worker 节点 id，如 thinkbook-16")

    p_place = subparsers.add_parser("place", help="把轻量 bot 放到 worker（停主控、起 worker）")
    p_place.add_argument("bot", help="cursor|claude|chatgpt|progress|broadcast")
    p_place.add_argument("--node", required=True, help="worker 节点 id")
    p_place.add_argument("--no-sync", action="store_true", help="跳过 vfs-sync")

    p_recall = subparsers.add_parser("recall", help="把 bot 从 worker 收回主控")
    p_recall.add_argument("bot", help="bot name")

    p_pl = subparsers.add_parser("placement", help="查看当前跨节点放置表")
    p_pl.add_argument("--json", action="store_true")

    args = parser.parse_args()
    # bare `vhost_hal.py` has no status subparser attrs; synthesize defaults
    if not args.subcommand:
        args.subcommand = "status"
        if not hasattr(args, "json"):
            args.json = False
        if not hasattr(args, "probe"):
            args.probe = False
    if args.subcommand == "status":
        sys.exit(cmd_status(args))
    elif args.subcommand == "dispatch":
        sys.exit(cmd_dispatch(args))
    elif args.subcommand == "vfs-sync":
        sys.exit(cmd_vfs_sync(args))
    elif args.subcommand == "place":
        sys.exit(cmd_place(args))
    elif args.subcommand == "recall":
        sys.exit(cmd_recall(args))
    elif args.subcommand == "placement":
        sys.exit(cmd_placement(args))
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()

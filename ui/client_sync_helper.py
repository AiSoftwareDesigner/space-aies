#!/usr/bin/env python3
"""Multi-host gateway client app discovery & selective model catalog sync."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import time
from pathlib import Path
from typing import Any

import host_bridge_helper as _hbh


DEFAULT_HOST_SPECS: list[dict[str, Any]] = [
    {
        "host_id": "thinkbook",
        "host_label": "ThinkBook 开发主力机",
        "role": "开发主力机 · 当前本地/ThinkBook",
        "os_hint": "linux",
        "transport": "dsh",
        "ips": ["100.64.0.11", "10.144.144.2", "192.168.1.31"],
        "gateway_candidates": ["http://127.0.0.1:8046", "http://127.0.0.1:28100"],
        "priority": 10,
    },
    {
        "host_id": "win-omen",
        "host_label": "win-omen (Windows GPU)",
        "role": "Windows 游戏本 · 局域网/Tailscale",
        "os_hint": "windows",
        "transport": "ssh",
        "ips": ["192.168.1.20", "100.64.0.12"],
        "ssh_candidates": [
            {"target": "win-omen"},
            {"target": "user@192.168.1.20"},
            {"target": "user@100.64.0.12"},
        ],
        "gateway_candidates": ["http://192.168.1.10:8046", "http://100.64.0.10:8046", "http://10.144.144.1:8046"],
        "priority": 20,
    },
    {
        "host_id": "leishen",
        "host_label": "Leishen 控制宿主机",
        "role": "AI Group Chat 主控 (:8090 / :8046)",
        "os_hint": "linux",
        "transport": "local",
        "ips": ["192.168.1.10", "100.64.0.10", "10.144.144.1"],
        "gateway_candidates": ["http://127.0.0.1:8046"],
        "priority": 30,
    },
    {
        "host_id": "gpu-vm01",
        "host_label": "gpu-vm01 (算力节点)",
        "role": "内网双卡 RTX 3080 推理节点",
        "os_hint": "linux",
        "transport": "ssh",
        "ips": ["192.168.1.30", "100.64.0.13", "10.144.144.3"],
        "ssh_candidates": [
            {"target": "gpu-vm01"},
            {"target": "ubuntu@192.168.1.30"},
            {"target": "ubuntu@100.64.0.13"},
        ],
        "gateway_candidates": ["http://100.64.0.10:8046", "http://192.168.1.10:8046"],
        "priority": 40,
    },
    {
        "host_id": "tx-sg",
        "host_label": "tx-sg (新加坡云主机)",
        "role": "海外公网 SSH / 隧道中继",
        "os_hint": "linux",
        "transport": "ssh",
        "ips": ["203.0.113.10", "100.64.0.14", "10.144.144.4"],
        "ssh_candidates": [
            {"target": "tx-sg"},
            {"target": "root@203.0.113.10"},
            {"target": "root@100.64.0.14"},
        ],
        "gateway_candidates": ["http://100.64.0.10:8046"],
        "priority": 50,
    },
    {
        "host_id": "d3",
        "host_label": "d3 (company 办公主机)",
        "role": "内网办公开发机",
        "os_hint": "linux",
        "transport": "ssh",
        "ips": ["100.64.0.15", "192.168.1.32"],
        "ssh_candidates": [
            {"target": "d3-lan"},
            {"target": "d3"},
            {"target": "ops@100.64.0.15"},
            {"target": "ops@192.168.1.32"},
        ],
        "gateway_candidates": ["http://100.64.0.10:8046"],
        "priority": 60,
    },
    {
        "host_id": "ecs-old",
        "host_label": "ecs-old (历史云节点)",
        "role": "历史云主机",
        "os_hint": "linux",
        "transport": "ssh",
        "ips": ["100.64.0.16", "203.0.113.20"],
        "ssh_candidates": [
            {"target": "ecs-old"},
            {"target": "root@100.64.0.16"},
            {"target": "root@203.0.113.20"},
        ],
        "gateway_candidates": ["http://100.64.0.10:8046"],
        "priority": 70,
    },
]

_IP_TO_CANONICAL: dict[str, str] = {}
for _hs in DEFAULT_HOST_SPECS:
    for _ip in _hs.get("ips") or []:
        _IP_TO_CANONICAL[_ip] = _hs["host_id"]


def load_wb_client_setup_module():
    candidates = [
        Path.home() / "softwares/antigravity-skills/ai-account-vault/bin/wb_client_setup.py",
        Path.home() / ".local/bin/wb_client_setup.py",
    ]
    for cand in candidates:
        if cand.is_file():
            spec = importlib.util.spec_from_file_location("wb_client_setup_live", str(cand))
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
    return None


def _read_wb_client_setup_source() -> str:
    for cand in (
        Path.home() / "softwares/antigravity-skills/ai-account-vault/bin/wb_client_setup.py",
        Path.home() / ".local/bin/wb_client_setup.py",
    ):
        if cand.is_file():
            return cand.read_text(encoding="utf-8")
    return ""


def _load_gw_cfg(wb_dir: Path | None = None) -> dict[str, Any]:
    cfg_dir = wb_dir or (Path.home() / ".wb-gateway")
    cfg_path = cfg_dir / "config.json"
    if not cfg_path.is_file():
        return {}
    return json.loads(cfg_path.read_text(encoding="utf-8"))


def build_network_hosts_spec(root: Path) -> list[dict[str, Any]]:
    """Merge static canonical host definitions with `config/network_peers.json`."""
    hosts_by_id: dict[str, dict[str, Any]] = {
        h["host_id"]: {
            **h,
            "ips": list(h.get("ips") or []),
            "ssh_candidates": [dict(c) for c in (h.get("ssh_candidates") or [])],
            "gateway_candidates": list(h.get("gateway_candidates") or []),
        }
        for h in DEFAULT_HOST_SPECS
    }
    peers_cfg = root / "config/network_peers.json"
    if peers_cfg.is_file():
        try:
            raw = json.loads(peers_cfg.read_text(encoding="utf-8"))
        except Exception:
            raw = {}
        if isinstance(raw, dict):
            idx = 100
            for ip, info in raw.items():
                if not isinstance(info, dict):
                    continue
                ip_s = str(ip or "").strip()
                lan_hint = str(info.get("lan_hint") or "").strip()
                ssh_user = str(info.get("ssh_user") or "ubuntu").strip()
                name = str(info.get("name") or ip_s).strip()
                canon = _IP_TO_CANONICAL.get(ip_s) or _IP_TO_CANONICAL.get(lan_hint)
                if not canon:
                    low = name.lower()
                    if "control-node" in low or "leishen" in low:
                        canon = "leishen"
                    elif "thinkbook" in low:
                        canon = "thinkbook"
                    elif "win-omen" in low or "GPU-Laptop" in low:
                        canon = "win-omen"
                    elif "gpu-vm01" in low:
                        canon = "gpu-vm01"
                    elif "tx-sg" in low:
                        canon = "tx-sg"
                    elif "d3" in low or "company" in low:
                        canon = "d3"
                    elif "ecs-old" in low:
                        canon = "ecs-old"
                if canon and canon in hosts_by_id:
                    h = hosts_by_id[canon]
                    for addr in (ip_s, lan_hint):
                        if addr and addr not in h["ips"]:
                            h["ips"].append(addr)
                        if addr and h.get("transport") == "ssh":
                            tgt = f"{ssh_user}@{addr}"
                            if not any(c.get("target") == tgt for c in h["ssh_candidates"]):
                                h["ssh_candidates"].append({"target": tgt})
                elif ip_s:
                    idx += 1
                    hid = name.lower().replace(" ", "-")[:24] or f"peer-{idx}"
                    os_hint = "windows" if ("win" in name.lower() or ssh_user.isdigit()) else "linux"
                    cands = [{"target": f"{ssh_user}@{ip_s}"}]
                    if lan_hint and lan_hint != ip_s:
                        cands.append({"target": f"{ssh_user}@{lan_hint}"})
                    hosts_by_id[hid] = {
                        "host_id": hid,
                        "host_label": name,
                        "role": str(info.get("role") or "网络节点"),
                        "os_hint": os_hint,
                        "transport": "ssh",
                        "ips": [x for x in (ip_s, lan_hint) if x],
                        "ssh_candidates": cands,
                        "gateway_candidates": ["http://100.64.0.10:8046", "http://192.168.1.10:8046"],
                        "priority": idx,
                    }

    return sorted(hosts_by_id.values(), key=lambda x: int(x.get("priority") or 999))


def _sort_clients_list(clients: list[dict[str, Any]], host_priority_map: dict[str, int]) -> list[dict[str, Any]]:
    cat_rank = {
        "cursor": 0, "vscode": 1, "codex": 2, "claude": 3,
        "workbuddy": 4, "codebuddy": 5, "antigravity": 6,
        "cherry_studio": 7, "gemini_cli": 8,
    }
    def _key(c: dict[str, Any]) -> tuple[int, int, int, str]:
        hid = str(c.get("host_id") or "")
        syncable = 0 if c.get("syncable") else 1
        cid = str(c.get("client_id") or "")
        return (host_priority_map.get(hid, 999), syncable, cat_rank.get(cid, 9), str(c.get("client_name") or ""))
    return sorted(clients, key=_key)


def discover_gateway_clients(
    root: Path,
    *,
    wb_dir: Path | None = None,
    include_thinkbook: bool = True,
    include_disabled: bool = False,
) -> dict[str, Any]:
    """Probe Leishen, ThinkBook (via DSH), and reachable SSH/LAN peers for AI clients."""
    mod = load_wb_client_setup_module()
    if mod is None:
        return {"ok": False, "error": "wb_client_setup.py not found", "hosts": [], "clients": [], "catalog_summary": {}}
    cfg = _load_gw_cfg(wb_dir)
    if not cfg:
        return {"ok": False, "error": "missing ~/.wb-gateway/config.json", "hosts": [], "clients": [], "catalog_summary": {}}

    bundle = mod.fetch_gateway_catalog_bundle(cfg, include_disabled=include_disabled)
    hosts_spec = build_network_hosts_spec(root)
    spec_by_id = {h["host_id"]: h for h in hosts_spec}
    priority_map = {h["host_id"]: int(h.get("priority") or 999) for h in hosts_spec}
    ssh_peers = [h for h in hosts_spec if h.get("transport") == "ssh"]
    api_key = str(cfg.get("api_key") or "")
    script_txt = _read_wb_client_setup_source()

    def _scan_leishen() -> dict[str, Any]:
        spec = spec_by_id.get("leishen") or {"host_id": "leishen", "host_label": "Leishen 控制宿主机"}
        res = mod.discover_local_clients(
            cfg,
            Path.home(),
            host_id="leishen",
            host_label=str(spec.get("host_label") or "Leishen 控制宿主机"),
            gateway_base_url="http://127.0.0.1:8046",
        )
        res["online"] = True
        res["via_host"] = "local"
        return res

    def _scan_thinkbook_and_peers() -> dict[str, Any]:
        if not include_thinkbook:
            return {"ok": False, "skipped": True}
        return _hbh.dsh_thinkbook_discover_gateway_clients(
            script_text=script_txt,
            peers_spec=ssh_peers,
            api_key=api_key,
            timeout_sec=22.0,
        )

    def _scan_leishen_direct_peers() -> list[dict[str, Any]]:
        direct_subset = [p for p in ssh_peers if p["host_id"] in ("tx-sg",)]
        if not direct_subset:
            return []
        return mod.probe_ssh_peers_batch(
            direct_subset,
            api_key=api_key,
            gateway_candidates=["http://100.64.0.10:8046"],
            via_host="leishen",
            timeout_sec=6.0,
        )

    with ThreadPoolExecutor(max_workers=3) as ex:
        fut_ls = ex.submit(_scan_leishen)
        fut_tb = ex.submit(_scan_thinkbook_and_peers)
        fut_direct = ex.submit(_scan_leishen_direct_peers)
        ls_res = fut_ls.result()
        tb_bundle = fut_tb.result()
        direct_peers = fut_direct.result()

    discovered_map: dict[str, dict[str, Any]] = {}
    if isinstance(ls_res, dict):
        discovered_map["leishen"] = ls_res

    if isinstance(tb_bundle, dict) and tb_bundle.get("ok"):
        tb_node = tb_bundle.get("thinkbook")
        if isinstance(tb_node, dict):
            tb_node["online"] = True
            tb_node["via_host"] = "dsh"
            discovered_map["thinkbook"] = tb_node
        for pnode in tb_bundle.get("peers") or []:
            if isinstance(pnode, dict) and pnode.get("host_id"):
                discovered_map[str(pnode["host_id"])] = pnode
    elif include_thinkbook:
        discovered_map["thinkbook"] = {
            "ok": False,
            "online": False,
            "host_id": "thinkbook",
            "host_label": spec_by_id["thinkbook"]["host_label"],
            "hostname": "ThinkBook",
            "os": "linux",
            "via_host": "dsh",
            "error": str((tb_bundle or {}).get("error") or "DSH 离线"),
            "clients": [],
        }

    for dp in direct_peers or []:
        if isinstance(dp, dict) and dp.get("host_id"):
            pid = str(dp["host_id"])
            cur = discovered_map.get(pid)
            if cur is None or (not cur.get("online") and dp.get("online")):
                discovered_map[pid] = dp

    hosts_out: list[dict[str, Any]] = []
    clients_out: list[dict[str, Any]] = []

    for hspec in hosts_spec:
        hid = hspec["host_id"]
        dnode = discovered_map.get(hid) or {}
        online = bool(dnode.get("online", False))
        clients = [dict(c) for c in (dnode.get("clients") or []) if isinstance(c, dict)]
        hlabel = str(dnode.get("host_label") or hspec.get("host_label") or hid)
        syncable_cnt = sum(1 for c in clients if c.get("syncable"))
        for c in clients:
            c["host_id"] = hid
            c["host_label"] = hlabel
            c["host_role"] = str(hspec.get("role") or "")
            c["host_ips"] = list(hspec.get("ips") or [])
            c["host_os"] = str(dnode.get("os") or hspec.get("os_hint") or "linux")
            c["via_host"] = str(dnode.get("via_host") or hspec.get("transport") or "")
            c["host_online"] = online
            clients_out.append(c)

        hosts_out.append({
            "host_id": hid,
            "host_label": hlabel,
            "hostname": str(dnode.get("hostname") or hlabel),
            "role": str(hspec.get("role") or ""),
            "ips": list(hspec.get("ips") or []),
            "os": str(dnode.get("os") or hspec.get("os_hint") or "linux"),
            "online": online,
            "via_host": str(dnode.get("via_host") or hspec.get("transport") or ""),
            "gateway_base_url": str(dnode.get("gateway_base_url") or (hspec.get("gateway_candidates") or [""])[0]),
            "clients_total": len(clients),
            "syncable_count": syncable_cnt,
            "error": str(dnode.get("error") or ""),
        })

    return {
        "ok": True,
        "ts": int(time.time()),
        "catalog_summary": bundle.get("summary") or {},
        "hosts": hosts_out,
        "clients": _sort_clients_list(clients_out, priority_map),
    }


def sync_gateway_clients(
    root: Path,
    *,
    wb_dir: Path | None = None,
    include_thinkbook: bool = True,
    targets: list[dict[str, Any]] | None = None,
    include_disabled: bool = False,
) -> dict[str, Any]:
    """Sync gateway model catalogs into selected (or default auto-detected) clients across network hosts."""
    mod = load_wb_client_setup_module()
    if mod is None:
        return {"ok": False, "error": "wb_client_setup.py not found"}
    cfg = _load_gw_cfg(wb_dir)
    if not cfg:
        return {"ok": False, "error": f"missing {(wb_dir or Path.home() / '.wb-gateway') / 'config.json'}"}

    if targets is None:
        bundle = mod.fetch_gateway_catalog_bundle(cfg, include_disabled=include_disabled)
        leishen_res = mod.sync_clients_selective(
            cfg,
            Path.home(),
            target_clients=None,
            base_url_override="http://127.0.0.1:8046",
            include_disabled=include_disabled,
            catalog_bundle=bundle,
            host_id="leishen",
            host_label="Leishen 控制宿主机",
        )
        leishen_res["host"] = "leishen"
        thinkbook_res: dict[str, Any] = {"ok": False, "skipped": True}
        if include_thinkbook and wb_dir is None:
            try:
                thinkbook_res = _hbh.dsh_thinkbook_sync_gateway_clients(
                    script_text=_read_wb_client_setup_source(),
                    timeout_sec=18.0,
                )
            except Exception as exc:
                thinkbook_res = {"ok": False, "host": "thinkbook", "error": str(exc)}
        return {
            "ok": bool(leishen_res.get("ok")) or bool(thinkbook_res.get("ok")),
            "include_disabled": bool(include_disabled),
            "catalog_summary": bundle.get("summary") or {},
            "leishen": leishen_res,
            "thinkbook": thinkbook_res,
        }

    targets_by_host: dict[str, list[str]] = {}
    gateway_url_by_host: dict[str, str] = {}
    for item in targets:
        if not isinstance(item, dict):
            continue
        hid = str(item.get("host_id") or "").strip().lower()
        cid = str(item.get("client_id") or "").strip().lower()
        if not hid or not cid:
            continue
        lst = targets_by_host.setdefault(hid, [])
        if cid not in lst:
            lst.append(cid)
        if item.get("gateway_base_url") and hid not in gateway_url_by_host:
            gateway_url_by_host[hid] = str(item["gateway_base_url"]).strip()

    if not targets_by_host:
        return {"ok": False, "error": "未选择任何需要同步的客户端"}

    bundle = mod.fetch_gateway_catalog_bundle(cfg, include_disabled=include_disabled)
    compact_bundle = {
        "routing_doc": {},
        "selected_models": bundle.get("selected_models") or [],
        "enabled_models": bundle.get("enabled_models") or [],
    }
    hosts_spec = build_network_hosts_spec(root)
    spec_by_id = {h["host_id"]: h for h in hosts_spec}
    script_txt = _read_wb_client_setup_source()
    api_key = str(cfg.get("api_key") or "")

    results_by_host: dict[str, dict[str, Any]] = {}

    def _run_leishen() -> dict[str, Any]:
        cids = targets_by_host.get("leishen")
        if not cids:
            return {}
        return mod.sync_clients_selective(
            cfg,
            Path.home(),
            target_clients=cids,
            base_url_override=gateway_url_by_host.get("leishen") or "http://127.0.0.1:8046",
            include_disabled=include_disabled,
            catalog_bundle=bundle,
            host_id="leishen",
            host_label="Leishen 控制宿主机",
        )

    remote_targets = {k: v for k, v in targets_by_host.items() if k != "leishen"}

    def _run_thinkbook_side() -> dict[str, Any]:
        if not remote_targets:
            return {}
        peers_for_dsh = []
        for hid in remote_targets:
            if hid == "thinkbook":
                continue
            sp = dict(spec_by_id.get(hid) or {"host_id": hid, "host_label": hid, "os_hint": "linux", "ssh_candidates": [{"target": hid}]})
            if hid in gateway_url_by_host:
                sp["gateway_base_url"] = gateway_url_by_host[hid]
            peers_for_dsh.append(sp)
        return _hbh.dsh_thinkbook_sync_gateway_clients(
            script_text=script_txt,
            targets_by_host=remote_targets,
            include_disabled=include_disabled,
            catalog_bundle=compact_bundle,
            peers_spec=peers_for_dsh,
            api_key=api_key,
            default_model=str(cfg.get("default_model") or "deepseek-v4.1-flash"),
            timeout_sec=42.0,
        )

    with ThreadPoolExecutor(max_workers=2) as ex:
        fut_ls = ex.submit(_run_leishen) if "leishen" in targets_by_host else None
        fut_tb = ex.submit(_run_thinkbook_side) if remote_targets else None
        if fut_ls is not None:
            results_by_host["leishen"] = fut_ls.result()
        if fut_tb is not None:
            tb_out = fut_tb.result()
            if isinstance(tb_out, dict) and isinstance(tb_out.get("results_by_host"), dict):
                for kh, vh in tb_out["results_by_host"].items():
                    results_by_host[kh] = vh
            elif isinstance(tb_out, dict):
                for kh in remote_targets:
                    results_by_host.setdefault(kh, {"ok": False, "host_id": kh, "errors": [str(tb_out.get("error") or "ThinkBook DSH sync failed")]})

    for hid, cids in list(remote_targets.items()):
        if hid == "thinkbook":
            continue
        r = results_by_host.get(hid) or {}
        if not r.get("ok") and hid in spec_by_id and spec_by_id[hid].get("transport") == "ssh":
            sp = dict(spec_by_id[hid])
            if hid in gateway_url_by_host:
                sp["gateway_base_url"] = gateway_url_by_host[hid]
            direct_r = mod.sync_ssh_peer(
                sp,
                target_clients=cids,
                api_key=api_key,
                rich_models=compact_bundle["selected_models"],
                default_model=str(cfg.get("default_model") or "deepseek-v4.1-flash"),
                timeout_sec=12.0,
            )
            if direct_r.get("ok"):
                results_by_host[hid] = direct_r

    synced_total = sum(len((r or {}).get("synced") or []) for r in results_by_host.values() if isinstance(r, dict))
    failed_hosts = [hid for hid, r in results_by_host.items() if not (isinstance(r, dict) and r.get("ok"))]
    return {
        "ok": len(failed_hosts) == 0,
        "include_disabled": bool(include_disabled),
        "catalog_summary": bundle.get("summary") or {},
        "results_by_host": results_by_host,
        "leishen": results_by_host.get("leishen") or {"ok": True, "skipped": True},
        "thinkbook": results_by_host.get("thinkbook") or {"ok": True, "skipped": True},
        "synced_total": synced_total,
        "failed_hosts": failed_hosts,
    }

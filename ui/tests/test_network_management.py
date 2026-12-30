#!/usr/bin/env python3
"""Unit & integration tests for multi-provider network_helper and /api/network* routes."""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import AioHTTPTestCase, unittest_run_loop

UI_DIR = Path(__file__).resolve().parents[1]
if str(UI_DIR) not in sys.path:
    sys.path.insert(0, str(UI_DIR))

import network_helper as net_helper  # noqa: E402
import server as ui_server  # noqa: E402

MOCK_TS_STATUS = {
    "Version": "1.82.0",
    "BackendState": "Running",
    "MagicDNSSuffix": "example-tailnet.ts.net",
    "CurrentTailnet": {"Name": "example-tailnet.ts.net"},
    "Self": {
        "ID": "nSelf",
        "HostName": "control-node-01",
        "DNSName": "control-node-01.example-tailnet.ts.net.",
        "OS": "linux",
        "TailscaleIPs": ["100.64.10.1", "fd7a:115c:a1e0::1"],
        "Relay": "tok",
        "Addrs": ["198.51.100.10:6881", "192.168.1.10:41641"],
        "RxBytes": 102400,
        "TxBytes": 204800,
        "Online": True,
        "Active": True,
    },
    "Peer": {
        "nodekey:1": {
            "ID": "nPeer1",
            "HostName": "dev-laptop-01",
            "DNSName": "dev-laptop-01.example-tailnet.ts.net.",
            "OS": "linux",
            "TailscaleIPs": ["100.64.10.2"],
            "Relay": "hkg",
            "CurAddr": "",
            "Online": True,
            "Active": True,
            "RxBytes": 4096,
            "TxBytes": 8192,
        },
        "nodekey:2": {
            "ID": "nPeer2",
            "HostName": "cloud-relay-01",
            "DNSName": "cloud-relay-01.example-tailnet.ts.net.",
            "OS": "linux",
            "TailscaleIPs": ["100.64.10.3"],
            "Relay": "sin",
            "CurAddr": "203.0.113.10:41641",
            "Online": True,
            "Active": True,
            "RxBytes": 16384,
            "TxBytes": 32768,
        },
    },
}

SAMPLE_ET_PEER = """
┌─────────────────┬────────────────────────┬──────────┬────────┬───────────┬──────────┬──────────┬──────────────┬──────────────────┬────────────┬────────────────┐
│ ipv4            │ hostname               │ cost     │ lat_ms │ loss_rate │ rx_bytes │ tx_bytes │ tunnel_proto │ nat_type         │ id         │ version        │
├─────────────────┼────────────────────────┼──────────┼────────┼───────────┼──────────┼──────────┼──────────────┼──────────────────┼────────────┼────────────────┤
│ 10.144.144.1/24 │ control-node-01        │ Local    │ -      │ -         │ -        │ -        │ -            │ PortRestricted   │ 1624940533 │ 2.2.4-67100407 │
├─────────────────┼────────────────────────┼──────────┼────────┼───────────┼──────────┼──────────┼──────────────┼──────────────────┼────────────┼────────────────┤
│ 10.144.144.2/24 │ dev-laptop-01          │ relay(2) │ 40.0   │ 0.000     │ 12.0 kB  │ 24.0 kB  │ tcp          │ SymmetricEasyInc │ 3343019116 │ 2.2.4-67100407 │
├─────────────────┼────────────────────────┼──────────┼────────┼───────────┼──────────┼──────────┼──────────────┼──────────────────┼────────────┼────────────────┤
│                 │ PublicServer_easytier  │ p2p      │ 16.5   │ 0.000     │ 27.9 kB  │ 82.9 kB  │ tcp          │ PortRestricted   │ 2505148246 │ 2.6.4-8428a89d │
└─────────────────┴────────────────────────┴──────────┴────────┴───────────┴──────────┴──────────┴──────────────┴──────────────────┴────────────┴────────────────┘
"""

SAMPLE_ET_ASCII_V27 = """
| ipv4            | hostname               | cost     | lat(ms) | loss | rx        | tx       | tunnel | NAT            | version                 |
|-----------------|------------------------|----------|---------|------|-----------|----------|--------|----------------|-------------------------|
| 10.144.144.1/24 | control-node-01        | Local    | -       | -    | -         | -        | -      | PortRestricted | 2.7.2-2d5d1c9e-20261223 |
|                 | PublicServer_easytier  | p2p      | 14.64   | 0.0% | 716.22 kB | 30.53 MB | tcp    | PortRestricted | 2.6.4-8428a89d          |
| 10.144.144.2/24 | dev-laptop-01          | relay(2) | 16.00   | 0.0% | 0 B       | 0 B      |        | Symmetric      | 2.7.2-2d5d1c9e-20261223 |
"""

SAMPLE_ET_ROUTE_V27 = """
| ipv4            | hostname        | proxy_cidrs      | next_hop_ipv4 | next_hop_hostname |
|-----------------|-----------------|------------------|---------------|-------------------|
| 10.144.144.1/24 | control-node-01 | 192.168.1.10/32  | -             | Local             |
|                 |                 | 192.168.1.88/32  |               |                   |
"""


class TestNetworkManagementRoutes(AioHTTPTestCase):
    async def get_application(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        for sub in ("state", "rules", "logs", "workspace"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        gw = ui_server.AiGroupChatUiApp(self.root, require_auth=False, trust_local=True)
        return gw.build_app()

    async def tearDownAsync(self):
        await super().tearDownAsync()
        self.tmpdir.cleanup()

    @unittest_run_loop
    async def test_arch_detection_and_unique_default_config(self):
        self.assertEqual(net_helper.easytier_arch_slug("x86_64"), "x86_64")
        self.assertEqual(net_helper.easytier_arch_slug("amd64"), "x86_64")
        self.assertEqual(net_helper.easytier_arch_slug("aarch64"), "aarch64")
        self.assertEqual(net_helper.easytier_arch_slug("arm64"), "aarch64")
        self.assertEqual(net_helper.easytier_arch_slug("armv7l"), "armv7")

        cfg = net_helper._generate_default_easytier_cfg(self.root)
        self.assertRegex(cfg["network_name"], r"^aigc-mesh-[0-9a-f]{6}$")
        self.assertGreaterEqual(len(cfg["network_secret"]), 12)

    @unittest_run_loop
    async def test_easytier_table_parser(self):
        rows = net_helper._parse_box_table(SAMPLE_ET_PEER)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["hostname"], "control-node-01")
        self.assertEqual(rows[1]["ipv4"], "10.144.144.2/24")
        self.assertEqual(rows[2]["cost"], "p2p")
        self.assertGreater(net_helper._parse_human_bytes("27.9 kB"), 28000)

        rows27 = net_helper._parse_box_table(SAMPLE_ET_ASCII_V27)
        self.assertEqual(len(rows27), 3)
        self.assertEqual(rows27[1]["lat_ms"], "14.64")
        self.assertEqual(rows27[1]["tunnel_proto"], "tcp")
        self.assertEqual(rows27[2]["nat_type"], "Symmetric")

        r27 = net_helper._parse_box_table(SAMPLE_ET_ROUTE_V27)
        self.assertEqual(len(r27), 1)
        self.assertIn("192.168.1.88/32", r27[0]["proxy_cidrs"])

    @unittest_run_loop
    async def test_peer_profile_customization_and_join_script(self):
        fake_proc = mock.Mock(returncode=0, stdout=json.dumps(MOCK_TS_STATUS), stderr="")
        with mock.patch("network_helper.subprocess.run", return_value=fake_proc):
            prof_resp = await self.client.request(
                "POST",
                "/api/network/peers/profile",
                json={
                    "key": "100.64.10.2",
                    "name": "GPU Worker Alpha",
                    "role": "Dual GPU Inference Node",
                    "lan_hint": "192.168.1.55",
                    "ssh_user": "ubuntu",
                    "probe_port": "22",
                    "note": "Rack 2",
                },
            )
            self.assertEqual(prof_resp.status, 200)
            pdata = await prof_resp.json()
            peer_node = next(n for n in pdata["tailscale"]["nodes"] if n["ipv4"] == "100.64.10.2")
            self.assertEqual(peer_node["display_name"], "GPU Worker Alpha")
            self.assertEqual(peer_node["lan_hint"], "192.168.1.55")
            self.assertEqual(peer_node["role"], "Dual GPU Inference Node")

            # Reset custom profile
            del_prof = await self.client.request(
                "POST",
                "/api/network/peers/profile",
                json={"key": "100.64.10.2", "delete": True},
            )
            self.assertEqual(del_prof.status, 200)
            pdata2 = await del_prof.json()
            peer_node2 = next(n for n in pdata2["tailscale"]["nodes"] if n["ipv4"] == "100.64.10.2")
            self.assertEqual(peer_node2["display_name"], "dev-laptop-01")

            # Standalone join script endpoint
            js_resp = await self.client.request("GET", "/api/network/join-script?ui_proxy=1")
            self.assertEqual(js_resp.status, 200)
            js_txt = await js_resp.text()
            self.assertIn("--no-tun --use-smoltcp", js_txt)
            self.assertIn("aarch64", js_txt)
            self.assertIn("client_ui_proxy.py", js_txt)

    @unittest_run_loop
    async def test_network_overview_and_dynamic_provider_switching(self):
        fake_proc = mock.Mock(returncode=0, stdout=json.dumps(MOCK_TS_STATUS), stderr="")
        with mock.patch("network_helper.subprocess.run", return_value=fake_proc):
            resp = await self.client.request("GET", "/api/network")
            self.assertEqual(resp.status, 200)
            body = await resp.json()
            self.assertTrue(body["ok"])
            self.assertEqual(body["active_provider"], "tailscale")
            self.assertEqual(body["active_topology"]["provider_id"], "tailscale")
            self.assertIn("worker_join", body["join_commands"])
            self.assertIn("client_ui_accel", body["join_commands"])
            summary = body["active_topology"]["summary"]
            self.assertEqual(summary["total_nodes"], 3)
            self.assertEqual(summary["direct_peers"], 1)
            self.assertEqual(summary["foreign_relay_peers"], 1)

            # Switch to EasyTier -> active_topology must dynamically switch to easytier!
            sw_et = await self.client.request(
                "POST",
                "/api/network/provider/select",
                json={"provider_id": "easytier", "set_active": True},
            )
            self.assertEqual(sw_et.status, 200)
            et_body = await sw_et.json()
            self.assertEqual(et_body["active_provider"], "easytier")
            self.assertEqual(et_body["active_topology"]["provider_id"], "easytier")
            self.assertEqual(et_body["active_topology"]["self_virtual_ip"], "10.144.144.1")

            brief = net_helper.read_active_mesh_brief(self.root)
            self.assertEqual(brief["mesh_label"], "EasyTier")
            self.assertEqual(brief["mesh_ip"], "10.144.144.1")

            # Register custom mesh plugin
            reg = await self.client.request(
                "POST",
                "/api/network/plugins/register",
                json={
                    "id": "nebula-cn",
                    "name": "Nebula CN Overlay",
                    "tagline": "Custom Lighthouse Mesh",
                    "protocols": "UDP, TCP",
                    "binary": "nebula",
                    "install_cmd": "echo install nebula",
                },
            )
            self.assertEqual(reg.status, 200)

            # Switch active provider & render artifacts for wireguard-frp
            sw_frp = await self.client.request(
                "POST",
                "/api/network/provider/select",
                json={
                    "provider_id": "wireguard-frp",
                    "set_active": True,
                    "config": {"server_addr": "203.0.113.10", "server_port": "7000"},
                },
            )
            self.assertEqual(sw_frp.status, 200)
            frp_data = await sw_frp.json()
            self.assertEqual(frp_data["active_provider"], "wireguard-frp")
            self.assertEqual(frp_data["active_topology"]["provider_id"], "wireguard-frp")
            self.assertEqual(len(frp_data["active_topology"]["nodes"]), 2)

            # Uninstall custom plugin
            del_resp = await self.client.request("DELETE", "/api/network/plugins/nebula-cn")
            self.assertEqual(del_resp.status, 200)

            # Tailscale builtin cannot be uninstalled
            bad_del = await self.client.request("DELETE", "/api/network/plugins/tailscale")
            self.assertEqual(bad_del.status, 400)

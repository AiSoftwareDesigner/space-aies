#!/usr/bin/env python3
"""Unit + integration tests for Tailscale personal Android phone streaming (scrcpy_bridge + WebUI)."""
from __future__ import annotations

import asyncio
import io
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import AioHTTPTestCase, unittest_run_loop
from PIL import Image

UI_DIR = Path(__file__).resolve().parents[1]
if str(UI_DIR) not in sys.path:
    sys.path.insert(0, str(UI_DIR))

import network_helper  # noqa: E402
import pools_helper as pools  # noqa: E402
import scrcpy_bridge  # noqa: E402
import server as ui_server  # noqa: E402


class TestScrcpyProtocolAndHelpers(unittest.TestCase):
    def tearDown(self) -> None:
        scrcpy_bridge.close_all_sessions()

    def test_binary_control_serialization(self):
        kc_pkt = scrcpy_bridge.serialize_inject_keycode(scrcpy_bridge.ACTION_DOWN, 4, repeat=0, meta_state=0)
        self.assertEqual(len(kc_pkt), 14)
        self.assertEqual(struct.unpack(">BBiii", kc_pkt), (0, 0, 4, 0, 0))

        touch_pkt = scrcpy_bridge.serialize_inject_touch(
            scrcpy_bridge.ACTION_DOWN, 1, 540, 1200, 1080, 2400, pressure=1.0, action_button=1, buttons=1
        )
        self.assertEqual(len(touch_pkt), 32)
        mtype, act, pid, px, py, sw, sh, pres, act_btn, btns = struct.unpack(">BBQiiHHHII", touch_pkt)
        self.assertEqual((mtype, act, pid, px, py, sw, sh, pres, act_btn, btns), (2, 0, 1, 540, 1200, 1080, 2400, 65535, 1, 1))

        scroll_pkt = scrcpy_bridge.serialize_inject_scroll(300, 800, 1080, 2400, 0.0, -8.0)
        self.assertEqual(len(scroll_pkt), 21)
        s_fields = struct.unpack(">BiiHHhhI", scroll_pkt)
        self.assertEqual(s_fields[:5], (3, 300, 800, 1080, 2400))
        self.assertLess(s_fields[6], 0)

        clip_pkt = scrcpy_bridge.serialize_set_clipboard(42, "你好世界", paste=True)
        c_type, seq, paste, length = struct.unpack_from(">BQBI", clip_pkt, 0)
        self.assertEqual((c_type, seq, paste), (9, 42, 1))
        self.assertEqual(clip_pkt[14:14 + length].decode("utf-8"), "你好世界")

        self.assertEqual(scrcpy_bridge.serialize_set_display_power(False), b"\x0a\x00")
        self.assertEqual(scrcpy_bridge.serialize_set_display_power(True), b"\x0a\x01")
        self.assertEqual(scrcpy_bridge.serialize_expand_notification_panel(), b"\x05")
        self.assertEqual(scrcpy_bridge.serialize_collapse_panels(), b"\x07")
        self.assertEqual(scrcpy_bridge.serialize_rotate_device(), b"\x0b")

    def test_v4_v5_packet_parser_and_jpeg_extractor(self):
        parser = scrcpy_bridge.ScrcpyPacketParser(version="5.2")
        self.assertEqual(parser.layout, "v4")
        self.assertEqual(parser.meta_size, 80)

        dev_meta = bytearray(80)
        dev_meta[:7] = b"Pixel-9"
        struct.pack_into(">I", dev_meta, 64, 0x68323634)  # h264
        struct.pack_into(">II", dev_meta, 72, 1080, 2424)

        cfg_payload = b"\x00\x00\x00\x01\x67sps"
        cfg_pkt = struct.pack(">QI", 1 << 62, len(cfg_payload)) + cfg_payload  # first byte 0x40 -> config
        vid_payload = b"\x00\x00\x00\x01\x65idr"
        vid_pkt = struct.pack(">QI", (1 << 61) | 1234, len(vid_payload)) + vid_payload  # first byte 0x20 -> keyframe
        sess_pkt = struct.pack(">B3xII", 0x80, 2424, 1080)

        stream = bytes(dev_meta) + cfg_pkt + vid_pkt + sess_pkt
        # Feed split across arbitrary boundaries
        events = []
        events.extend(parser.feed(stream[:40]))
        events.extend(parser.feed(stream[40:95]))
        events.extend(parser.feed(stream[95:]))

        self.assertEqual(events[0], {"kind": "meta", "device_name": "Pixel-9", "width": 1080, "height": 2424})
        self.assertEqual(events[1], {"kind": "config", "data": cfg_payload})
        self.assertEqual(events[2], {"kind": "media", "data": vid_payload, "key_frame": True})
        self.assertEqual(events[3], {"kind": "session", "width": 2424, "height": 1080})

        ext = scrcpy_bridge.JpegFrameExtractor()
        f1 = b"\xff\xd8\xff\xe0hello\xff\xd9"
        f2 = b"\xff\xd8\xff\xdbworld\xff\xd9"
        out = []
        out.extend(ext.feed(b"\x00\x01" + f1[:5]))
        self.assertEqual(out, [])
        out.extend(ext.feed(f1[5:] + f2[:4]))
        self.assertEqual(out, [f1])
        out.extend(ext.feed(f2[4:]))
        self.assertEqual(out, [f1, f2])

    def test_validation_and_redroid_isolation(self):
        self.assertEqual(scrcpy_bridge.validate_host("100.88.12.34"), "100.88.12.34")
        self.assertEqual(scrcpy_bridge.validate_host("pixel-9.tail1234.ts.net"), "pixel-9.tail1234.ts.net")
        for bad in ("", "100.1.2.3; id", "foo bar", "100.1.2.3:5555", "a/b"):
            with self.assertRaises(ValueError):
                scrcpy_bridge.validate_host(bad)

        self.assertEqual(scrcpy_bridge.validate_port("5555"), 5555)
        for badp in ("0", "65536", "abc"):
            with self.assertRaises(ValueError):
                scrcpy_bridge.validate_port(badp)

        self.assertEqual(scrcpy_bridge.validate_pair_code("123 456"), "123456")
        with self.assertRaises(ValueError):
            scrcpy_bridge.validate_pair_code("12345")

        self.assertEqual(scrcpy_bridge.normalize_phone_target("phone:My Pixel-9!"), "phone:my_pixel-9")

        # Personal Tailscale wireless phone must NOT be hijacked as recovery Redroid emulator
        with mock.patch.object(
            pools, "_list_adb_devices_sync", return_value=[{"serial": "100.88.12.34:5555", "state": "device"}]
        ), mock.patch.object(
            pools, "_redroid_container_state_sync", return_value={"exists": False, "running": False}
        ):
            serial, state, _devs = pools._pick_online_android_serial("/usr/bin/adb")
            self.assertEqual(serial, "")
            self.assertEqual(state, "offline")

    def test_adb_fallback_capture_and_scrcpy_control_dispatch(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            scrcpy_bridge.connect_remote_phone_test_seed = None
            with mock.patch.object(scrcpy_bridge, "_find_adb", return_value="/usr/bin/adb"), \
                 mock.patch.object(scrcpy_bridge, "_run_adb", side_effect=[
                     (0, "connected to 100.90.1.5:38881"),
                     (0, "device"),
                     (0, "Pixel 9"),
                     (0, "15"),
                     (0, "Physical size: 1080x2424"),
                 ]):
                res = scrcpy_bridge.connect_remote_phone(root, host="100.90.1.5", port=38881, alias="pixel9")
            self.assertTrue(res["ok"])
            self.assertEqual(res["target"], "phone:pixel9")
            self.assertEqual(res["phone"]["model"], "Pixel 9")

            # Mock raw ADB screencap RGBA payload and ensure scrcpy failure falls back to adb
            img = Image.new("RGBA", (100, 200), (20, 120, 220, 255))
            raw_rgba = struct.pack("<IIII", 100, 200, 1, 0) + img.tobytes()
            with mock.patch.object(scrcpy_bridge, "_find_adb", return_value="/usr/bin/adb"), \
                 mock.patch.object(scrcpy_bridge, "_run_adb", return_value=(0, "device")), \
                 mock.patch.object(scrcpy_bridge, "_ensure_scrcpy_session", return_value=None), \
                 mock.patch.object(scrcpy_bridge.subprocess, "check_output", return_value=raw_rgba):
                frame = scrcpy_bridge.capture_phone_frame(root, "phone:pixel9", quality=70, scale=1.0)
            self.assertEqual(frame["stream_backend"], "adb")
            self.assertEqual(frame["device_width"], 100)
            self.assertTrue(frame["jpeg"].startswith(b"\xff\xd8"))

            # Mock active scrcpy session and verify binary Chinese clipboard + click control
            sent = []

            class _FakeSess:
                frame_width = 540
                frame_height = 1212
                device_width = 1080
                device_height = 2424

                def is_control_ready(self):
                    return True

                def send_control(self, data: bytes) -> bool:
                    sent.append(data)
                    return True

            with scrcpy_bridge._SESSIONS_LOCK:
                scrcpy_bridge._SESSIONS["100.90.1.5:38881"] = _FakeSess()  # type: ignore[assignment]
            try:
                with mock.patch.object(scrcpy_bridge, "_find_adb", return_value="/usr/bin/adb"), \
                     mock.patch.object(scrcpy_bridge, "_run_adb", return_value=(0, "device")):
                    r_click = scrcpy_bridge.dispatch_phone_input(
                        root, "phone:pixel9", {"type": "click", "x": 270, "y": 606, "stream_width": 540, "stream_height": 1212}
                    )
                    r_zh = scrcpy_bridge.dispatch_phone_input(
                        root, "phone:pixel9", {"type": "paste_text", "text": "微信验证码"}
                    )
                self.assertEqual(r_click["transport"], "scrcpy")
                self.assertEqual(len(sent), 3)  # DOWN + UP + SET_CLIPBOARD
                self.assertEqual(sent[0][0], scrcpy_bridge.CTRL_INJECT_TOUCH_EVENT)
                self.assertEqual(sent[2][0], scrcpy_bridge.CTRL_SET_CLIPBOARD)
                self.assertTrue(r_zh["ok"])
            finally:
                with scrcpy_bridge._SESSIONS_LOCK:
                    scrcpy_bridge._SESSIONS.clear()


class TestRemotePhoneServerEndpoints(AioHTTPTestCase):
    async def get_application(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        for d in ("data", "rules", "bots", "logs", "state"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        (self.root / "bots.json").write_text("[]", encoding="utf-8")
        (self.root / "dsh-tools-daemon").mkdir(parents=True, exist_ok=True)
        (self.root / "dsh-tools-daemon/mcp_servers.json").write_text(
            json.dumps({"servers": [{"serverName": "scrcpy", "transport": "stdio"}]}),
            encoding="utf-8",
        )
        self.dist = self.root / "dist"
        self.dist.mkdir()
        (self.dist / "index.html").write_text("<html><body>MOCK</body></html>", encoding="utf-8")
        self.app_inst = ui_server.AiGroupChatUiApp(self.root, static_dir=self.dist, override_token="test-phone-token-123")
        return self.app_inst.build_app()

    async def tearDownAsync(self) -> None:
        scrcpy_bridge.close_all_sessions()
        self.tmpdir.cleanup()
        await super().tearDownAsync()

    @unittest_run_loop
    async def test_phone_api_lifecycle_and_ws_streaming(self):
        hdr = {"Authorization": "Bearer test-phone-token-123"}

        fake_topo = {
            "peers": [
                {
                    "id": "n1",
                    "hostname": "my-pixel-9",
                    "display_name": "Pixel 9",
                    "os": "android",
                    "ipv4": "100.77.66.55",
                    "online": True,
                    "conn_mode": "direct",
                    "conn_label": "直连",
                    "relay_city": "",
                }
            ]
        }

        connected_serials = set()

        def fake_run_adb(_adb, args, **_kw):
            if args[:2] == ["devices", "-l"]:
                lines = ["List of devices attached"]
                for s in sorted(connected_serials):
                    lines.append(f"{s}\tdevice product:tokay model:Pixel_9")
                return 0, "\n".join(lines) + "\n"
            if args[0] == "pair":
                return 0, f"Successfully paired to {args[1]}"
            if args[0] == "connect":
                connected_serials.add(args[1])
                return 0, f"connected to {args[1]}"
            if args[0] == "disconnect":
                connected_serials.discard(args[1])
                return 0, f"disconnected {args[1]}"
            if "tcpip" in args:
                connected_serials.add("100.77.66.55:5555")
                return 0, "restarting in TCP mode port: 5555"
            if "get-state" in args:
                return 0, "device"
            if "ro.product.model" in args:
                return 0, "Pixel 9"
            if "ro.build.version.release" in args:
                return 0, "15"
            if "wm" in args and "size" in args:
                return 0, "Physical size: 1080x2424"
            return 0, "ok"

        with mock.patch.object(network_helper, "read_tailscale_topology", return_value=fake_topo), \
             mock.patch.object(scrcpy_bridge, "_find_adb", return_value="/usr/bin/adb"), \
             mock.patch.object(scrcpy_bridge, "_find_ffmpeg", return_value="/usr/bin/ffmpeg"), \
             mock.patch.object(scrcpy_bridge, "_find_scrcpy_server", return_value=("/data/android/bin/scrcpy-v5.2/scrcpy-server", "5.2")), \
             mock.patch.object(scrcpy_bridge, "_run_adb", side_effect=fake_run_adb):
            # 1. Invalid pair request returns 400
            r_bad_pair = await self.client.post("/api/phones/pair", headers=hdr, json={"host": "100.77.66.55", "port": 37000, "pairing_code": "123"})
            self.assertEqual(r_bad_pair.status, 400)

            # 2. Valid pair
            r_pair = await self.client.post("/api/phones/pair", headers=hdr, json={"host": "100.77.66.55", "port": 37111, "pairing_code": "654321"})
            self.assertEqual(r_pair.status, 200)
            self.assertTrue((await r_pair.json())["ok"])

            # 3. Connect phone and persist
            r_conn = await self.client.post("/api/phones/connect", headers=hdr, json={"host": "100.77.66.55", "port": 38999, "alias": "myphone", "switch_tcpip": True})
            self.assertEqual(r_conn.status, 200)
            cdata = await r_conn.json()
            self.assertTrue(cdata["ok"])
            self.assertEqual(cdata["target"], "phone:myphone")
            self.assertEqual(cdata["serial"], "100.77.66.55:5555")

            # 4. GET /api/phones lists Tailscale Android peer + connected phone
            r_list = await self.client.get("/api/phones", headers=hdr)
            self.assertEqual(r_list.status, 200)
            ldata = await r_list.json()
            self.assertTrue(ldata["scrcpy_available"])
            self.assertTrue(ldata["dsh_scrcpy_mcp"]["configured"])
            self.assertEqual(ldata["phones"][0]["id"], "myphone")
            self.assertTrue(ldata["phones"][0]["online"])
            self.assertEqual(ldata["tailscale_peers"][0]["ipv4"], "100.77.66.55")

            # 5. GET /api/pools/remote-desktop/info returns phone_targets
            with mock.patch.object(pools, "android_recovery_status", return_value={"emulator_online": False, "device_serial": ""}), \
                 mock.patch.object(pools.social_mobile, "list_active_emulator_targets", return_value=[]):
                r_info = await self.client.get("/api/pools/remote-desktop/info?target=phone:myphone", headers=hdr)
                self.assertEqual(r_info.status, 200)
                idata = await r_info.json()
                self.assertEqual(idata["target"], "phone:myphone")
                self.assertTrue(idata["phone_online"])
                self.assertEqual(idata["phone_targets"][0]["target"], "phone:myphone")

            # 6. Snapshot, input, & WebSocket stream for phone:myphone
            fake_jpg = b"\xff\xd8\xff\xe0SCRCPY_TEST\xff\xd9"
            fake_frame = {
                "unchanged": False,
                "raw_hash": "h_scrcpy_1",
                "jpeg": fake_jpg,
                "width": 456,
                "height": 1024,
                "device_width": 1080,
                "device_height": 2424,
                "target": "phone:myphone",
                "serial": "100.77.66.55:5555",
                "stream_backend": "scrcpy",
                "fps": 30.0,
            }
            dispatched = []

            def fake_phone_dispatch(_root, target, ev):
                dispatched.append((target, ev))
                return {"ok": True, "target": target, "action": ev.get("type"), "transport": "scrcpy"}

            with mock.patch.object(scrcpy_bridge, "capture_phone_frame", return_value=fake_frame), \
                 mock.patch.object(scrcpy_bridge, "dispatch_phone_input", side_effect=fake_phone_dispatch):
                r_snap = await self.client.get("/api/pools/remote-desktop/snapshot?target=phone:myphone", headers=hdr)
                self.assertEqual(r_snap.status, 200)
                self.assertEqual(r_snap.headers.get("X-Stream-Backend"), "scrcpy")
                self.assertEqual(await r_snap.read(), fake_jpg)

                r_in = await self.client.post(
                    "/api/pools/remote-desktop/input",
                    headers=hdr,
                    json={"target": "phone:myphone", "event": {"type": "click", "x": 100, "y": 200}},
                )
                self.assertEqual(r_in.status, 200)
                self.assertEqual(dispatched[0], ("phone:myphone", {"type": "click", "x": 100, "y": 200}))

                async with self.client.ws_connect("/api/pools/remote-desktop/ws?target=phone:myphone", headers=hdr) as ws:
                    meta = await ws.receive_json(timeout=3.0)
                    self.assertEqual(meta["type"], "meta")
                    self.assertEqual(meta["target"], "phone:myphone")
                    self.assertEqual(meta["stream_backend"], "scrcpy")
                    self.assertEqual(meta["fps"], 30.0)
                    frame_bytes = await ws.receive_bytes(timeout=3.0)
                    self.assertEqual(frame_bytes, fake_jpg)
                    await ws.send_json({"type": "key", "key": "Rotate"})
                    await asyncio.sleep(0.1)
                    self.assertTrue(any(ev.get("key") == "Rotate" for _, ev in dispatched))

            # 7. Phone actions (screen_off + remove)
            r_off = await self.client.post("/api/phones/myphone/action", headers=hdr, json={"action": "screen_off"})
            self.assertEqual(r_off.status, 200)
            self.assertTrue((await r_off.json())["ok"])

            r_rm = await self.client.post("/api/phones/myphone/action", headers=hdr, json={"action": "remove"})
            self.assertEqual(r_rm.status, 200)
            r_list2 = await self.client.get("/api/phones", headers=hdr)
            self.assertEqual((await r_list2.json())["phones"], [])

            # 8. LAN discovery & Tailscale install endpoints
            with mock.patch.object(scrcpy_bridge, "discover_lan_phones", return_value={
                "ok": True, "lan_subnets": [{"iface": "wlo1", "cidr": "192.168.1.0/24"}],
                "discovered": [{"key": "lan:192.168.1.77", "kind": "wireless_mdns", "host": "192.168.1.77", "connect_port": 39555, "pair_port": 40111}],
                "tailscale_account": {"login_name": "demoultra@gmail.com", "apk_ready": True},
            }):
                r_disc = await self.client.get("/api/phones/discover", headers=hdr)
                self.assertEqual(r_disc.status, 200)
                d_json = await r_disc.json()
                self.assertEqual(d_json["discovered"][0]["connect_port"], 39555)

            with mock.patch.object(scrcpy_bridge, "install_tailscale_on_phone", return_value={
                "ok": True, "serial": "192.168.1.77:39555", "installed_now": True, "launched": True,
                "message": "已更新安装并打开手机端 Tailscale App",
            }):
                r_ts = await self.client.post("/api/phones/install-tailscale", headers=hdr, json={"serial": "192.168.1.77:39555"})
                self.assertEqual(r_ts.status, 200)
                self.assertTrue((await r_ts.json())["installed_now"])


    def test_mdns_parser_and_lan_discover_and_tailscale_install(self):
        import struct as _st

        def _enc_name(name: str) -> bytes:
            out = bytearray()
            for part in name.strip(".").split("."):
                b = part.encode("utf-8")
                out.append(len(b))
                out.extend(b)
            out.append(0)
            return bytes(out)

        # Synthesize a real mDNS answer with PTR + SRV + A for _adb-tls-connect & _adb-tls-pairing
        pkt = bytearray(_st.pack(">HHHHHH", 0, 0x8400, 0, 4, 0, 0))
        inst_conn = "adb-1234._adb-tls-connect._tcp.local"
        inst_pair = "studio-5678._adb-tls-pairing._tcp.local"
        host_fqdn = "Android-Phone.local"

        for svc, target in (("_adb-tls-connect._tcp.local", inst_conn), ("_adb-tls-pairing._tcp.local", inst_pair)):
            rdata = _enc_name(target)
            pkt.extend(_enc_name(svc) + _st.pack(">HHIH", 12, 1, 120, len(rdata)) + rdata)

        srv_conn = _st.pack(">HHH", 0, 0, 39111) + _enc_name(host_fqdn)
        pkt.extend(_enc_name(inst_conn) + _st.pack(">HHIH", 33, 1, 120, len(srv_conn)) + srv_conn)

        srv_pair = _st.pack(">HHH", 0, 0, 40222) + _enc_name(host_fqdn)
        pkt.extend(_enc_name(inst_pair) + _st.pack(">HHIH", 33, 1, 120, len(srv_pair)) + srv_pair)

        # Additional A record appended cleanly
        _st.pack_into(">H", pkt, 10, 1)
        pkt.extend(_enc_name(host_fqdn) + _st.pack(">HHIH", 1, 1, 120, 4) + b"\xc0\xa8\x01\x63")

        recs = scrcpy_bridge.parse_mdns_adb_records(bytes(pkt), "192.168.1.99")
        self.assertTrue(any(r["type"] == "SRV" and r["port"] == 39111 for r in recs))
        self.assertTrue(any(r["type"] == "A" and r["ip"] == "192.168.1.99" for r in recs))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_apk = root / "ts.apk"
            fake_apk.write_bytes(b"PK\x03\x04fakeapkdata")

            with mock.patch.object(scrcpy_bridge, "_find_adb", return_value="/usr/bin/adb"),                  mock.patch.object(scrcpy_bridge, "_local_lan_subnets", return_value=[]),                  mock.patch.object(scrcpy_bridge, "_scan_adb_mdns", return_value=[
                     {"host": "192.168.1.99", "mdns_name": host_fqdn, "connect_port": 39111, "pair_port": 40222, "label": "Android-Phone", "model": ""}
                 ]),                  mock.patch.object(scrcpy_bridge, "_list_adb_devices", return_value=[{"serial": "R58M123456A", "state": "device", "model": "Galaxy_S24"}]),                  mock.patch.object(scrcpy_bridge, "_probe_device_props", return_value={"model": "SM-S9210", "android_version": "15", "screen_width": 1080, "screen_height": 2340}),                  mock.patch.object(scrcpy_bridge, "_probe_usb_wlan_ip", return_value="192.168.1.88"),                  mock.patch.object(scrcpy_bridge, "_probe_tailscale_installed", return_value=False),                  mock.patch.object(scrcpy_bridge, "get_tailscale_account_info", return_value={"login_name": "demoultra@gmail.com", "apk_ready": True}):
                disc = scrcpy_bridge.discover_lan_phones(root, timeout_sec=0.1, scan_5555=False)
            self.assertEqual(len(disc["discovered"]), 2)
            usb_dev = next(d for d in disc["discovered"] if d["kind"] == "usb")
            lan_dev = next(d for d in disc["discovered"] if d["kind"] == "wireless_mdns")
            self.assertEqual(usb_dev["wlan_ip"], "192.168.1.88")
            self.assertEqual(lan_dev["connect_port"], 39111)
            self.assertEqual(lan_dev["pair_port"], 40222)

            adb_calls = []
            def fake_inst_adb(_bin, args, **_kw):
                adb_calls.append(args)
                if "get-state" in args:
                    return 0, "device"
                if "pm" in args and "path" in args:
                    return 1, ""
                if "install" in args:
                    return 0, "Performing Streamed Install\nSuccess"
                if "monkey" in args:
                    return 0, "Events injected: 1"
                return 0, "ok"

            with mock.patch.object(scrcpy_bridge, "_find_adb", return_value="/usr/bin/adb"),                  mock.patch.object(scrcpy_bridge, "_ensure_tailscale_apk", return_value=fake_apk),                  mock.patch.object(scrcpy_bridge, "get_tailscale_account_info", return_value={"login_name": "demoultra@gmail.com", "apk_ready": True}),                  mock.patch.object(scrcpy_bridge, "_run_adb", side_effect=fake_inst_adb):
                res = scrcpy_bridge.install_tailscale_on_phone(root, target_or_serial="R58M123456A")
            self.assertTrue(res["ok"])
            self.assertTrue(res["installed_now"])
            self.assertTrue(res["launched"])
            self.assertIn("demoultra@gmail.com", res["message"])
            self.assertTrue(any("install" in c for c in adb_calls))
            self.assertTrue(any("monkey" in c for c in adb_calls))


    def test_thinkbook_usb_discovery_and_mtp_warning(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Case A: ThinkBook sees Huawei USB without ADB interface -> emits actionable usb_warning
            with mock.patch.object(scrcpy_bridge, "_find_adb", return_value="/usr/bin/adb"),                  mock.patch.object(scrcpy_bridge, "_local_lan_subnets", return_value=[]),                  mock.patch.object(scrcpy_bridge, "_scan_adb_mdns", return_value=[]),                  mock.patch.object(scrcpy_bridge, "_list_adb_devices", return_value=[]),                  mock.patch.object(scrcpy_bridge, "_discover_thinkbook_usb_phones", return_value={
                     "ok": True, "devices": [], "usb_raw": [{"vid": "12d1", "pid": "107e", "desc": "Huawei Technologies Co., Ltd. P10 smartphone"}]
                 }),                  mock.patch.object(scrcpy_bridge, "get_tailscale_account_info", return_value={"login_name": "demoultra@gmail.com"}):
                d_warn = scrcpy_bridge.discover_lan_phones(root, timeout_sec=0.1, scan_5555=False)
            self.assertEqual(d_warn["discovered"], [])
            self.assertTrue(len(d_warn["usb_warnings"]) == 1)
            self.assertIn("仅充电模式下允许 ADB 调试", d_warn["usb_warnings"][0])

            # Case B: ThinkBook sees authorized USB ADB device
            with mock.patch.object(scrcpy_bridge, "_find_adb", return_value="/usr/bin/adb"),                  mock.patch.object(scrcpy_bridge, "_local_lan_subnets", return_value=[]),                  mock.patch.object(scrcpy_bridge, "_scan_adb_mdns", return_value=[]),                  mock.patch.object(scrcpy_bridge, "_list_adb_devices", return_value=[]),                  mock.patch.object(scrcpy_bridge, "_discover_thinkbook_usb_phones", return_value={
                     "ok": True,
                     "devices": [{"serial": "23F0223C12000290", "state": "device", "model": "ALN-AL10", "android_version": "12", "wlan_ip": "192.168.1.102", "tailscale_installed": False}],
                     "usb_raw": [],
                 }),                  mock.patch.object(scrcpy_bridge, "get_tailscale_account_info", return_value={"login_name": "demoultra@gmail.com"}):
                d_ok = scrcpy_bridge.discover_lan_phones(root, timeout_sec=0.1, scan_5555=False)
            self.assertEqual(d_ok["usb_warnings"], [])
            self.assertEqual(d_ok["discovered"][0]["host_node"], "thinkbook")
            self.assertEqual(d_ok["discovered"][0]["usb_serial"], "23F0223C12000290")


if __name__ == "__main__":
    unittest.main()

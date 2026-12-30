#!/usr/bin/env python3
"""Unit tests for multi-host AI client discovery & selective gateway model sync."""
from __future__ import annotations

import base64
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

for p in (
    str(Path(__file__).resolve().parents[1]),
    "/home/ubuntu/softwares/antigravity-skills/ai-account-vault/bin",
    "/home/ubuntu/.local/bin",
):
    if p not in sys.path and Path(p).is_dir():
        sys.path.insert(0, p)

import wb_client_setup as wcs  # noqa: E402
import client_sync_helper as csh  # noqa: E402


def _make_fake_home(base: Path) -> Path:
    home = base / "home"
    home.mkdir(parents=True, exist_ok=True)

    # Cursor with stale trycloudflare URL
    cur_user = home / ".config/Cursor/User"
    (cur_user / "globalStorage").mkdir(parents=True, exist_ok=True)
    (cur_user / "settings.json").write_text(json.dumps({
        "cursor.general.modelProvider": "openai-compatible",
        "cursor.general.apiUrl": "https://old-tunnel.trycloudflare.com/v1",
        "cursor.general.apiKey": "sk-old",
        "cursor.general.enabledModels": ["wb_deepseek-v4.1-flash", "custom-local-only"],
    }), encoding="utf-8")
    con = sqlite3.connect(str(cur_user / "globalStorage/state.vscdb"))
    con.execute("CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value TEXT)")
    con.execute(
        "INSERT INTO ItemTable (key, value) VALUES (?, ?)",
        (
            "src.vs.platform.reactivestorage.browser.reactiveStorageServiceImpl.persistentStorage.applicationUser",
            json.dumps({
                "useOpenAIKey": True,
                "openAIBaseUrl": "https://old-tunnel.trycloudflare.com/v1",
                "availableAPIKeyModels": ["wb_deepseek-v4.1-flash", "my-cursor-model"],
            }),
        ),
    )
    con.commit()
    con.close()

    # VS Code with Anthropic + stale WorkBuddy group
    vs_user = home / ".config/Code/User"
    vs_user.mkdir(parents=True, exist_ok=True)
    (vs_user / "chatLanguageModels.json").write_text(json.dumps([
        {"name": "Anthropic", "vendor": "anthropic", "apiKey": "${input:anth}"},
        {
            "name": "WorkBuddy · Old",
            "vendor": "customendpoint",
            "apiType": "chat-completions",
            "apiKey": "old",
            "models": [{"id": "old-wb", "name": "Old", "url": "http://127.0.0.1:8046/v1/chat/completions"}],
        },
    ]), encoding="utf-8")
    (vs_user / "settings.json").write_text("{}", encoding="utf-8")

    # Codex
    codex_dir = home / ".codex"
    codex_dir.mkdir(parents=True, exist_ok=True)
    (codex_dir / "config.toml").write_text('model_provider = "workbuddy"\nmodel = "wb_deepseek-v4.1-flash"\n[model_providers.workbuddy]\nbase_url = "http://127.0.0.1:8046/v1"\n', encoding="utf-8")

    # Claude Code
    cl_dir = home / ".claude"
    cl_dir.mkdir(parents=True, exist_ok=True)
    (cl_dir / "settings.json").write_text(json.dumps({
        "env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1:8046"},
        "modelPicker": {"options": []},
    }), encoding="utf-8")
    (home / ".claude.json").write_text(json.dumps({"customApiKeyResponses": {"approved": []}}), encoding="utf-8")

    # WorkBuddy & CodeBuddy desktop
    wb_dir = home / ".workbuddy"
    wb_dir.mkdir(parents=True, exist_ok=True)
    (wb_dir / "models.json").write_text(json.dumps([
        {"id": "native-glm", "name": "Native GLM", "vendor": "Custom", "url": "https://dyschop.online:8444/v1/chat/completions", "apiKey": "k"},
        {"id": "stale-wb", "name": "[WB网关] stale", "vendor": "Custom", "url": "http://127.0.0.1:8046/v1/chat/completions", "apiKey": "k"},
    ]), encoding="utf-8")

    cb_dir = home / ".codebuddy"
    cb_dir.mkdir(parents=True, exist_ok=True)
    (cb_dir / "models.json").write_text(json.dumps({
        "models": [{"id": "native-kimi", "name": "Native Kimi", "vendor": "Custom", "url": "https://dyschop.online:8444/v1/chat/completions", "apiKey": "k"}]
    }), encoding="utf-8")

    # Antigravity, Cherry Studio, Gemini CLI
    (home / ".config/Antigravity").mkdir(parents=True, exist_ok=True)
    (home / ".config/CherryStudio").mkdir(parents=True, exist_ok=True)
    (home / ".gemini").mkdir(parents=True, exist_ok=True)
    (home / ".gemini/settings.json").write_text("{}", encoding="utf-8")
    return home


class TestWbClientSetupAndMultiHost(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = _make_fake_home(self.root)
        self.cfg = {"port": 8046, "api_key": ("sk-wb-" + "test1234567890abcdef"), "default_model": "deepseek-v4.1-flash"}
        self.fake_routing = {
            "routes": [
                {"route_kind": "builtin", "route_key": "workbuddy_deepseek-v4.1-flash", "client_model": "wb_deepseek-v4.1-flash", "upstream_model": "deepseek-v4.1-flash", "pool": "workbuddy", "enabled": True, "context_window": 300000, "max_output_tokens": 16000, "description": "DeepSeek"},
                {"route_kind": "builtin", "route_key": "codex_gpt-6-luna", "client_model": "codex_gpt-6-luna", "upstream_model": "gpt-6-luna", "pool": "codex", "enabled": True, "context_window": 272000, "max_output_tokens": 32000, "description": "GPT-6 Luna"},
                {"route_kind": "builtin", "route_key": "onemin_gemini-4-carbon", "client_model": "onemin_gemini-4-carbon", "upstream_model": "gemini-4-carbon", "pool": "onemin", "enabled": True, "context_window": 128000, "max_output_tokens": 32000, "description": "Gemini Carbon"},
                {"route_kind": "builtin", "route_key": "workbuddy_gpt-6.2-astra", "client_model": "wb_gpt-6.2-astra", "upstream_model": "gpt-6.2-astra", "pool": "workbuddy", "enabled": False, "requires_pro": True, "context_window": 1000000, "max_output_tokens": 32000, "description": "Disabled Pro"},
            ],
            "local_openai_routes": [
                {"id": "gpu_qwen2.5-coder-32b", "description": "Local GPU 32B", "context_window": 32768, "max_output_tokens": 16384},
            ],
        }

    def test_catalog_bundle_counts_enabled_and_all(self) -> None:
        with mock.patch.object(wcs, "fetch_gateway_routing", return_value=self.fake_routing), \
             mock.patch("urllib.request.build_opener") as m_open:
            m_open.side_effect = OSError("skip live")
            en_bundle = wcs.fetch_gateway_catalog_bundle(self.cfg, include_disabled=False)
            all_bundle = wcs.fetch_gateway_catalog_bundle(self.cfg, include_disabled=True)

        self.assertEqual(en_bundle["summary"]["enabled_count"], 4)
        self.assertEqual(en_bundle["summary"]["total_routes_count"], 5)
        self.assertEqual(en_bundle["summary"]["disabled_count"], 1)
        self.assertEqual([m["id"] for m in en_bundle["selected_models"]], [
            "wb_deepseek-v4.1-flash", "codex_gpt-6-luna", "onemin_gemini-4-carbon", "gpu_qwen2.5-coder-32b",
        ])
        self.assertEqual(len(all_bundle["selected_models"]), 5)
        self.assertIn("wb_gpt-6.2-astra", [m["id"] for m in all_bundle["selected_models"]])

    def test_discover_and_selective_sync_preserves_custom_and_fixes_cursor_url(self) -> None:
        with mock.patch.object(wcs, "fetch_gateway_routing", return_value=self.fake_routing):
            disc = wcs.discover_local_clients(
                self.cfg, self.home, host_id="thinkbook", host_label="ThinkBook", gateway_base_url="http://127.0.0.1:8046",
            )
            by_id = {c["client_id"]: c for c in disc["clients"]}
            self.assertTrue(by_id["cursor"]["url_mismatch"])
            self.assertTrue(by_id["cursor"]["syncable"])
            self.assertFalse(by_id["antigravity"]["syncable"])
            self.assertEqual(by_id["antigravity"]["sync_mode"], "unsupported_protocol")
            self.assertFalse(by_id["cherry_studio"]["syncable"])
            self.assertIn("base_url", by_id["cherry_studio"]["copy_config"])

            bundle = wcs.fetch_gateway_catalog_bundle(self.cfg, include_disabled=False)
            res = wcs.sync_clients_selective(
                self.cfg,
                self.home,
                target_clients=["cursor", "vscode", "codex", "claude", "workbuddy", "codebuddy", "antigravity"],
                base_url_override="http://127.0.0.1:8046",
                catalog_bundle=bundle,
                host_id="thinkbook",
                host_label="ThinkBook",
            )
        self.assertTrue(res["ok"])
        self.assertIn("cursor_settings", res["synced"])
        self.assertIn("vscode_chat_models", res["synced"])
        self.assertIn("workbuddy_models", res["synced"])
        self.assertIn("codebuddy_models", res["synced"])
        self.assertIn("antigravity", res["skipped"])

        # Cursor settings updated URL + preserved custom tail
        cs = json.loads((self.home / ".config/Cursor/User/settings.json").read_text())
        self.assertEqual(cs["cursor.general.apiUrl"], "http://127.0.0.1:8046/v1")
        self.assertEqual(cs["cursor.general.apiKey"], self.cfg["api_key"])
        self.assertIn("custom-local-only", cs["cursor.general.enabledModels"])
        self.assertIn("onemin_gemini-4-carbon", cs["cursor.general.enabledModels"])

        # VS Code kept Anthropic and updated WorkBuddy group cleanly
        vs = json.loads((self.home / ".config/Code/User/chatLanguageModels.json").read_text())
        self.assertEqual(len(vs), 2)
        self.assertEqual(vs[0]["name"], "Anthropic")
        self.assertEqual(len(vs[1]["models"]), len(bundle["selected_models"]))
        self.assertEqual(vs[1]["apiKey"], self.cfg["api_key"])

        # WorkBuddy kept native-glm, replaced stale-wb with all gateway models
        wb_mods = json.loads((self.home / ".workbuddy/models.json").read_text())
        wb_ids = [x["id"] for x in wb_mods]
        self.assertIn("native-glm", wb_ids)
        self.assertNotIn("stale-wb", wb_ids)
        self.assertIn("gpu_qwen2.5-coder-32b", wb_ids)

    def test_windows_stdin_ps_payload_ascii_clean(self) -> None:
        ps = wcs.build_windows_discover_ps(
            host_id="win-omen",
            host_label="GPU-Laptop (win-omen)",
            gateway_candidates=["http://192.168.1.10:8046"],
            api_key="sk-test",
        )
        encoded = wcs.encode_windows_stdin_payload(ps)
        decoded = base64.b64decode(encoded.strip()).decode("utf-8")
        self.assertIn("GPU-Laptop (win-omen)", decoded)
        self.assertIn("OutputEncoding", decoded)

    def test_network_hosts_spec_dedup_and_discover_merge(self) -> None:
        ui_root = self.root / "repo"
        (ui_root / "config").mkdir(parents=True)
        (ui_root / "config/network_peers.json").write_text(json.dumps({
            "100.64.0.12": {"name": "GPU-Laptop (win-omen)", "lan_hint": "192.168.1.20", "ssh_user": "user"},
            "192.168.1.20": {"name": "GPU-Laptop (win-omen)", "lan_hint": "192.168.1.20", "ssh_user": "user"},
            "100.99.99.99": {"name": "custom-box", "lan_hint": "192.168.9.9", "ssh_user": "ops", "role": "Custom Dev"},
        }), encoding="utf-8")
        hosts = csh.build_network_hosts_spec(ui_root)
        ids = [h["host_id"] for h in hosts]
        self.assertEqual(ids.count("win-omen"), 1)
        self.assertIn("custom-box", ids)

    def test_multi_host_discover_and_selective_sync_dispatch(self) -> None:
        ui_root = self.root / "repo"
        (ui_root / "config").mkdir(parents=True, exist_ok=True)
        (ui_root / "config/network_peers.json").write_text("{}", encoding="utf-8")
        wb_dir = self.root / "wb"
        wb_dir.mkdir(parents=True, exist_ok=True)
        (wb_dir / "config.json").write_text(json.dumps(self.cfg), encoding="utf-8")

        fake_dsh_discover = {
            "ok": True,
            "thinkbook": {
                "ok": True,
                "host_id": "thinkbook",
                "host_label": "ThinkBook 开发主力机",
                "os": "linux",
                "gateway_base_url": "http://127.0.0.1:8046",
                "clients": [
                    {"client_id": "cursor", "client_name": "Cursor IDE", "syncable": True, "url_mismatch": True, "status_label": "地址过期", "gateway_base_url": "http://127.0.0.1:8046"},
                    {"client_id": "antigravity", "client_name": "Antigravity (gravity)", "syncable": False, "sync_mode": "unsupported_protocol", "status_label": "仅支持 Google CloudCode / Gemini BYOK", "gateway_base_url": "http://127.0.0.1:8046"},
                ],
            },
            "peers": [
                {
                    "ok": True,
                    "online": True,
                    "via_host": "thinkbook",
                    "host_id": "win-omen",
                    "host_label": "win-omen (Windows GPU)",
                    "os": "windows",
                    "gateway_base_url": "http://192.168.1.10:8046",
                    "clients": [
                        {"client_id": "cursor", "client_name": "Cursor IDE", "syncable": True, "url_mismatch": False, "status_label": "未接入网关", "gateway_base_url": "http://192.168.1.10:8046"},
                    ],
                },
            ],
        }
        fake_dsh_sync = {
            "ok": True,
            "results_by_host": {
                "thinkbook": {"ok": True, "host_id": "thinkbook", "synced": ["cursor_settings"], "gateway_base_url": "http://127.0.0.1:8046"},
                "win-omen": {"ok": True, "host_id": "win-omen", "synced": ["cursor_settings"], "gateway_base_url": "http://192.168.1.10:8046"},
            },
        }

        with mock.patch.object(csh, "load_wb_client_setup_module", return_value=wcs), \
             mock.patch.object(csh, "_read_wb_client_setup_source", return_value=""), \
             mock.patch.object(wcs, "fetch_gateway_routing", return_value=self.fake_routing), \
             mock.patch.object(wcs.Path, "home", return_value=self.home), \
             mock.patch.object(csh._hbh, "dsh_thinkbook_discover_gateway_clients", return_value=fake_dsh_discover), \
             mock.patch.object(csh._hbh, "dsh_thinkbook_sync_gateway_clients", return_value=fake_dsh_sync) as m_dsh_sync, \
             mock.patch.object(wcs, "probe_ssh_peers_batch", return_value=[]):
            disc = csh.discover_gateway_clients(ui_root, wb_dir=wb_dir, include_thinkbook=True, include_disabled=False)
            self.assertTrue(disc["ok"])
            self.assertEqual(disc["catalog_summary"]["enabled_count"], 4)
            host_map = {h["host_id"]: h for h in disc["hosts"]}
            self.assertTrue(host_map["thinkbook"]["online"])
            self.assertTrue(host_map["win-omen"]["online"])
            self.assertTrue(host_map["leishen"]["online"])
            win_clients = [c for c in disc["clients"] if c["host_id"] == "win-omen"]
            self.assertEqual(win_clients[0]["host_os"], "windows")

            sync_res = csh.sync_gateway_clients(
                ui_root,
                wb_dir=wb_dir,
                include_disabled=True,
                targets=[
                    {"host_id": "leishen", "client_id": "vscode", "gateway_base_url": "http://127.0.0.1:8046"},
                    {"host_id": "thinkbook", "client_id": "cursor", "gateway_base_url": "http://127.0.0.1:8046"},
                    {"host_id": "win-omen", "client_id": "cursor", "gateway_base_url": "http://192.168.1.10:8046"},
                ],
            )
        self.assertTrue(sync_res["ok"])
        self.assertEqual(sync_res["catalog_summary"]["selected_count"], 5)
        self.assertIn("leishen", sync_res["results_by_host"])
        self.assertIn("thinkbook", sync_res["results_by_host"])
        self.assertIn("win-omen", sync_res["results_by_host"])
        m_dsh_sync.assert_called_once()
        kw = m_dsh_sync.call_args.kwargs
        self.assertEqual(kw["targets_by_host"], {"thinkbook": ["cursor"], "win-omen": ["cursor"]})
        self.assertTrue(kw["include_disabled"])



    def test_cursor_recovery_and_codex_catalog_json_and_gateway_alias(self) -> None:
        # 1) Simulate broken Cursor state (useOpenAIKey=False + dead URL + stale settings.json)
        db_path = self.home / ".config/Cursor/User/globalStorage/state.vscdb"
        con = sqlite3.connect(str(db_path))
        app_key = "src.vs.platform.reactivestorage.browser.reactiveStorageServiceImpl.persistentStorage.applicationUser"
        con.execute(
            "INSERT OR REPLACE INTO ItemTable (key, value) VALUES (?, ?)",
            (
                app_key,
                json.dumps({
                    "useOpenAIKey": False,
                    "openAIBaseUrl": "https://dead-tunnel.trycloudflare.com/v1",
                    "availableAPIKeyModels": ["wb_stale"],
                    "aiSettings": {"userAddedModels": ["wb_stale"], "modelOverrideEnabled": []},
                    "availableDefaultModels2": [{"name": "default", "defaultOn": True, "isUserAdded": False}],
                }),
            ),
        )
        con.commit()
        con.close()

        # Probe must detect useOpenAIKey=False in state.vscdb despite settings.json
        bad_probe = wcs._probe_cursor_status(self.home, "http://127.0.0.1:8046/v1")
        self.assertIsNotNone(bad_probe)
        self.assertFalse(bad_probe["configured"])
        self.assertTrue(bad_probe["url_mismatch"])

        # Missing model_catalog_json in Codex config.toml must also be flagged
        bad_codex = wcs._probe_codex_status(self.home, "http://127.0.0.1:8046/v1")
        self.assertIsNotNone(bad_codex)
        self.assertTrue(bad_codex["url_mismatch"])

        with mock.patch.object(wcs, "fetch_gateway_routing", return_value=self.fake_routing):
            bundle = wcs.fetch_gateway_catalog_bundle(self.cfg, include_disabled=False)
            res = wcs.sync_clients_selective(
                self.cfg,
                self.home,
                target_clients=["cursor", "codex"],
                base_url_override="http://127.0.0.1:8046",
                catalog_bundle=bundle,
                host_id="thinkbook",
                host_label="ThinkBook",
            )
        self.assertTrue(res["ok"])

        # Verify Cursor DB fully recovered + synced into all 4 Cursor UI lists
        con = sqlite3.connect(str(db_path))
        row = con.execute("SELECT value FROM ItemTable WHERE key=?", (app_key,)).fetchone()
        sec = con.execute("SELECT value FROM ItemTable WHERE key=?", ("secret://cursorAuth/openAIKey",)).fetchone()
        con.close()
        ao = json.loads(row[0])
        self.assertTrue(ao["useOpenAIKey"])
        self.assertEqual(ao["openAIBaseUrl"], "http://127.0.0.1:8046/v1")
        self.assertIn("onemin_gemini-4-carbon", ao["aiSettings"]["userAddedModels"])
        self.assertIn("onemin_gemini-4-carbon", ao["aiSettings"]["modelOverrideEnabled"])
        self.assertTrue(any(m.get("name") == "onemin_gemini-4-carbon" and m.get("isUserAdded") for m in ao["availableDefaultModels2"]))
        self.assertTrue(any(m.get("name") == "default" for m in ao["availableDefaultModels2"]))
        sec_buf = bytes(json.loads(sec[0])["data"])
        self.assertEqual(wcs.decrypt_chromium_v10(sec_buf), self.cfg["api_key"])
        good_probe = wcs._probe_cursor_status(self.home, "http://127.0.0.1:8046/v1")
        self.assertTrue(good_probe["configured"])
        self.assertFalse(good_probe["url_mismatch"])

        # Verify Codex config.toml keeps model_catalog_json + model_catalog_url + timeout/retries
        toml_txt = (self.home / ".codex/config.toml").read_text(encoding="utf-8")
        self.assertIn("model_catalog_json =", toml_txt)
        self.assertIn("model_catalog_url =", toml_txt)
        self.assertIn("stream_idle_timeout_ms = 600000", toml_txt)
        self.assertIn("request_max_retries = 4", toml_txt)
        good_codex = wcs._probe_codex_status(self.home, "http://127.0.0.1:8046/v1")
        self.assertTrue(good_codex["configured"])
        self.assertFalse(good_codex["url_mismatch"])

        # Verify wb_gateway never sends alias IDs verbatim upstream even when present in known_models
        import wb_gateway as wbg  # noqa: E402
        target, aliased = wbg.resolve_model(
            "claude-sonnet-4-6",
            {"default_model": "deepseek-v4.1-flash"},
            known_models={"claude-sonnet-4-6", "claude-opus-4-6", "gpt-4o", "hy4flash-free"},
        )
        self.assertEqual(target, "deepseek-v4.1-flash")
        self.assertTrue(aliased)


if __name__ == "__main__":
    unittest.main()

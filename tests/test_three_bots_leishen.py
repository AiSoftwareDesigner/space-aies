#!/usr/bin/env python3
"""Comprehensive End-to-End Verification Suite for ControlNode (Leishen) Three Bots:
1. chatgpt-web-leishen (aigroupchat-web@chatgpt-web1)
2. cursor-leishen (aigroupchat-cursor)
3. claude-leishen (aigroupchat-claude)
"""
import json
import os
import subprocess
import sys
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WS = ROOT / "workspace"

class TestThreeBotsLeishen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = os.environ.copy()
        cls.env["BOTS_REAL_HOME"] = "/home/ubuntu"
        cls.env["OPENAB_HOME"] = str(ROOT)
        cls.env["BOTS_NAME_SUFFIX"] = "leishen"
        cls.env["http_proxy"] = "http://127.0.0.1:7890"
        cls.env["https_proxy"] = "http://127.0.0.1:7890"
        cls.env["OPENAB_DEBATE"] = "1"

    def test_01_systemd_services_active(self):
        """Verify all 3 bots are active and zero legacy openab units remain."""
        services = [
            "aigroupchat-web@chatgpt-web1",
            "aigroupchat-cursor",
            "aigroupchat-claude",
        ]
        for svc in services:
            res = subprocess.run(
                ["systemctl", "--user", "is-active", svc],
                capture_output=True,
                text=True,
            )
            self.assertEqual(
                res.stdout.strip(),
                "active",
                f"Service {svc} is not active: {res.stderr}",
            )

        # Legacy openab units check
        res_legacy = subprocess.run(
            ["systemctl", "--user", "list-units", "openab*", "--state=active"],
            capture_output=True,
            text=True,
        )
        self.assertIn(
            "0 loaded units listed",
            res_legacy.stdout,
            f"Legacy openab units found active: {res_legacy.stdout}",
        )

    def test_02_tokens_and_identities(self):
        """Verify Slack token validity and bot identity isolation."""
        tokens = {
            "chatgpt-web": (ROOT / "chatgptweb/apps/chatgpt-web1/bot.token", "U0EXAMPLE006"),
            "cursor": (ROOT / "cursor-bot.token", "U0EXAMPLE003"),
            "claude": (ROOT / "claude-bot.token", "U0EXAMPLE004"),
        }
        for name, (path, expected_uid) in tokens.items():
            self.assertTrue(path.exists(), f"Token file missing: {path}")
            token = path.read_text().strip()
            req = urllib.request.Request(
                "https://slack.com/api/auth.test",
                headers={"Authorization": f"Bearer {token}"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode())
                self.assertTrue(data.get("ok"), f"{name} auth.test failed: {data}")
                self.assertEqual(
                    data.get("user_id"),
                    expected_uid,
                    f"{name} user_id mismatch: expected {expected_uid}, got {data.get("user_id")}",
                )

    def test_03_claude_acp_execution(self):
        """Verify claude ACP adapter + DeepSeek Claude Code CLI execution."""
        env = self.env.copy()
        env["HOME"] = str(ROOT / "state/claude")
        env["OPENAB_BOT"] = "claude"

        proc = subprocess.Popen(
            [str(ROOT / "bin/cli_acp.py"), "claude"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=0,
            env=env,
            cwd=str(WS),
        )

        def send(obj):
            proc.stdin.write(json.dumps(obj) + "\n")
            proc.stdin.flush()

        def read():
            line = proc.stdout.readline()
            return json.loads(line) if line else None

        try:
            # 1. Init
            send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}})
            init_res = read()
            self.assertEqual(init_res.get("result", {}).get("protocolVersion"), 1)

            # 2. Session/New
            send({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {}})
            new_res = read()
            session_id = new_res.get("result", {}).get("sessionId")
            self.assertTrue(bool(session_id))

            # 3. Prompt
            send({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "session/prompt",
                "params": {
                    "sessionId": session_id,
                    "prompt": [{"type": "text", "text": "请回答：中国空间站叫什么名字？只回答名字。"}]
                }
            })

            output_text = []
            stop_reason = ""
            while True:
                resp = read()
                if not resp:
                    break
                if resp.get("id") == 3:
                    stop_reason = resp.get("result", {}).get("stopReason")
                    break
                if "params" in resp:
                    chunk = resp["params"].get("update", {}).get("content", {}).get("text", "")
                    if chunk:
                        output_text.append(chunk)

            full_reply = "".join(output_text)
            self.assertEqual(stop_reason, "end_turn")
            self.assertIn("天宫", full_reply)
        finally:
            proc.terminate()
            proc.wait(timeout=5)

    def test_04_cursor_acp_execution(self):
        """Verify Cursor Agent ACP protocol and model inference."""
        proc = subprocess.Popen(
            ["/home/ubuntu/.local/bin/agent", "acp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=0,
            cwd=str(WS),
        )

        def send(obj):
            proc.stdin.write(json.dumps(obj) + "\n")
            proc.stdin.flush()

        def read():
            line = proc.stdout.readline()
            return json.loads(line) if line else None

        try:
            # 1. Init
            send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}})
            init_res = read()
            self.assertEqual(init_res.get("result", {}).get("protocolVersion"), 1)

            # 2. Session/New
            send({
                "jsonrpc": "2.0",
                "id": 2,
                "method": "session/new",
                "params": {"cwd": str(WS), "mcpServers": []}
            })
            new_res = read()
            session_id = new_res.get("result", {}).get("sessionId")
            self.assertTrue(bool(session_id))

            # 3. Prompt
            send({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "session/prompt",
                "params": {
                    "sessionId": session_id,
                    "prompt": [{"type": "text", "text": "Say PONG in one word"}]
                }
            })

            output_text = []
            stop_reason = ""
            while True:
                resp = read()
                if not resp:
                    break
                if resp.get("id") == 3:
                    stop_reason = resp.get("result", {}).get("stopReason")
                    break
                if "params" in resp:
                    update = resp["params"].get("update", {})
                    if update.get("sessionUpdate") == "agent_message_chunk":
                        chunk = update.get("content", {}).get("text", "")
                        if chunk:
                            output_text.append(chunk)

            self.assertEqual(stop_reason, "end_turn")
            self.assertTrue(len(output_text) > 0, "No text chunks received from Cursor")
        finally:
            proc.terminate()
            proc.wait(timeout=5)

    def test_05_chatgptweb_pipeline_health(self):
        """Verify ChatGPT-Web1 relay connectivity, acct availability, and log closed loop."""
        log_file = ROOT / "chatgptweb/apps/chatgpt-web1/relay.log"
        self.assertTrue(log_file.exists(), f"Log file missing: {log_file}")
        full_log = log_file.read_text(encoding="utf-8", errors="replace")
        self.assertIn("connected bot_uid=U0EXAMPLE006", full_log)
        self.assertIn("state=ok", full_log[-20000:])


if __name__ == "__main__":
    unittest.main(verbosity=2)

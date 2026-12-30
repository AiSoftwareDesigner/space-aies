#!/usr/bin/env python3
"""ChatGPT 模型降级梯子：容量不足时按 高->低 逐级重试（管理员 2026-11-03）。"""
from __future__ import annotations

import os
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
_REAL_HOME = os.environ.get("BOTS_REAL_HOME") or os.path.expanduser("~")
# home_guard(): HOME 必须落在 <root>/state/<bot> 下，否则 cli_acp 拒绝启动
os.environ["HOME"] = str(ROOT / "state" / "claude")
os.environ["OPENAB_HOME"] = str(ROOT)
os.environ["BOTS_REAL_HOME"] = _REAL_HOME

import cli_acp  # noqa: E402


class StubTurn:
    killed = False
    hung = False
    proc = None

    def note(self, *a, **k):
        pass

    def sleep(self, *a, **k):
        return True


def _fake_pool(cfg):
    return types.SimpleNamespace(
        load_config=lambda: cfg,
        pick=lambda ts: ["acct-test"],
        read_status=lambda: {"threads": {}},
        record_ok=lambda *a, **k: None,
        record_error=lambda *a, **k: None,
        verdict=lambda t: "",
        adopt_current_login=lambda: None,
        home=lambda name: str(ROOT / "chatgpt" / "homes" / name),
        pull_auth_from_server=lambda name: None,
    )


def _install(monkeypatch, cfg, reply_for):
    calls = []

    def fake_run_cli(cmd, *, cwd, env, turn, input_text=None):
        model = ""
        for i, a in enumerate(cmd):
            if a == "-c" and i + 1 < len(cmd):
                model = cmd[i + 1]
        calls.append(model)
        return reply_for(model, len(calls))

    monkeypatch.setattr(cli_acp, "KIND", "chatgpt")
    monkeypatch.setattr(cli_acp, "chatgpt_pool", lambda: _fake_pool(cfg))
    monkeypatch.setattr(cli_acp.ac, "run_cli", fake_run_cli)
    monkeypatch.setattr(cli_acp, "_chatgpt_remember", lambda *a, **k: None)
    return calls


def test_model_ladder_helper():
    cfg = {"model": "m-top", "model_ladder": ["m-top", "m-mid", "m-low"]}
    assert cli_acp.model_ladder(cfg) == ["m-top", "m-mid", "m-low"]
    assert cli_acp.model_ladder({"model": "only"}) == ["only"]
    assert cli_acp.model_ladder({}) == ["gpt-6-luna"]


def test_capacity_downgrades_one_step(monkeypatch):
    cfg = {"model": "m-top", "model_ladder": ["m-top", "m-mid", "m-low"], "accounts": [{"name": "acct-test"}]}

    def reply_for(model, n):
        if "m-top" in model:
            return 1, "", '{"type":"error","message":"Selected model is at capacity. Please try a different model."}', False
        return 0, '{"type":"agent_message","text":"OK","thread_id":"t1"}', "", False

    calls = _install(monkeypatch, cfg, reply_for)
    tid, text = cli_acp.run_chatgpt("hi", "", StubTurn(), "")
    assert text == "OK"
    assert len(calls) == 2, calls
    assert "m-top" in calls[0] and "m-mid" in calls[1], calls


def test_non_capacity_error_does_not_downgrade(monkeypatch):
    cfg = {"model": "m-top", "model_ladder": ["m-top", "m-mid"], "accounts": [{"name": "acct-test"}]}

    def reply_for(model, n):
        return 1, "", "some permanent failure", False

    calls = _install(monkeypatch, cfg, reply_for)
    try:
        cli_acp.run_chatgpt("hi", "", StubTurn(), "")
    except Exception:
        pass
    assert len(calls) == 1, calls

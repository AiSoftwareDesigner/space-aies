"""Regression coverage for pool-wide ChatGPT-Web execution errors."""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHATGPTWEB = ROOT / "chatgptweb"
if str(CHATGPTWEB) in sys.path:
    sys.path.remove(str(CHATGPTWEB))
sys.path.insert(0, str(CHATGPTWEB))


def load_relay():
    spec = importlib.util.spec_from_file_location("chatgptweb_relay_under_test", CHATGPTWEB / "relay.py")
    relay = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(relay)
    return relay


def test_error_notice_reports_attempted_pool_not_only_last_account(monkeypatch):
    relay = load_relay()
    posted = []
    monkeypatch.setattr(relay, "jload", lambda _name: {})
    monkeypatch.setattr(relay, "jsave", lambda *_args: None)
    monkeypatch.setattr(relay, "post", lambda _bot, _ch, _ts, message: posted.append(message))
    monkeypatch.setattr(relay.time, "time", lambda: 30_000)

    relay.notice("bot", "C1", "1.1", "error", "acct10", extra="已尝试账号：acct1、acct2、acct10。")

    assert len(posted) == 1
    assert "acct1、acct2、acct10" in posted[0]
    assert "账号 `acct10`" not in posted[0]
    assert "服务执行异常" in posted[0]


def test_error_notice_keeps_pool_context_during_notice_cooldown(monkeypatch):
    relay = load_relay()
    posted = []
    monkeypatch.setattr(relay, "jload", lambda _name: {"chatgpt-web1:error": 29_500})
    monkeypatch.setattr(relay, "jsave", lambda *_args: None)
    monkeypatch.setattr(relay, "post", lambda _bot, _ch, _ts, message: posted.append(message))
    monkeypatch.setattr(relay.time, "time", lambda: 30_000)

    relay.notice("bot", "C1", "1.1", "error", "acct10", extra="已尝试账号：acct1、acct2、acct10。")

    assert len(posted) == 1
    assert "acct1、acct2、acct10" in posted[0]
    assert "账号 `acct10`" not in posted[0]

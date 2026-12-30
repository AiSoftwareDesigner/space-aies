"""P0/P2: prefer-free must not shadow run_side_model's env/item; side uses exclude_homes."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path("/home/ubuntu/openab-scheme1")
sys.path.insert(0, str(ROOT / "bin"))
sys.path.insert(0, str(ROOT / "chatgpt"))


def test_preferfree_source_no_shadow():
    src = (ROOT / "bin" / "acp_common.py").read_text(encoding="utf-8")
    a = src.find('elif bot == "chatgpt":')
    b = src.find('elif _bot_name(token_file) == "cursor"')
    assert a != -1 and b != -1 and b > a
    chunk = src[a:b]
    assert "for item in env" not in chunk
    assert "proc_env" in chunk
    assert "for entry in proc_env" in chunk
    assert "busy_homes" in chunk
    assert "exclude_homes=" in chunk
    # Must not reassign outer env/item inside the chatgpt side block
    assert "\nenv =" not in chunk and "\n        env =" not in chunk


def test_old_shadow_logic_fails_new_passes():
    item = {"thread": "10.0"}
    env = {"HOME": "/h", "X": "1"}
    cg_names = ["acct1", "acct2"]
    busy_home = "/pool/acct1"

    # old
    env_o, item_o = dict(env), dict(item)
    env_o = [b"CODEX_HOME=" + busy_home.encode(), b""]
    for item_o in env_o:
        if item_o.startswith(b"CODEX_HOME="):
            break
    try:
        item_o.get("thread")
        old_ok = True
    except AttributeError:
        old_ok = False
    assert old_ok is False

    # new scan style (no shadow)
    env_n, item_n = dict(env), dict(item)
    proc_env = [b"CODEX_HOME=" + busy_home.encode(), b""]
    busy_homes = []
    for entry in proc_env:
        if entry.startswith(b"CODEX_HOME="):
            busy_homes.append(entry.split(b"=", 1)[1].decode())
            break
    assert item_n.get("thread") == "10.0"
    assert dict(env_n)["HOME"] == "/h"
    assert busy_homes == [busy_home]


class ExcludeHomesPickTest(unittest.TestCase):
    def test_pool_exclude_homes(self):
        import pool as P
        import os, json, shutil
        td = tempfile.mkdtemp()
        try:
            P.CONFIG = os.path.join(td, "config.json")
            P.STATUS = os.path.join(td, "state", "accounts-status.json")
            P.HOMES = os.path.join(td, "homes")
            P.LOGIN_AUTH = os.path.join(td, "login", "auth.json")
            P.save_config({
                "accounts": [
                    {"name": "acct1", "enabled": True},
                    {"name": "acct2", "enabled": True},
                ],
                "strategy": "balance",
                "handoff": True,
            })
            os.makedirs(P.home("acct1"), exist_ok=True)
            os.makedirs(P.home("acct2"), exist_ok=True)
            names = P.pick("side", exclude_homes=[P.home("acct1")])
            self.assertEqual(names[0], "acct2")
        finally:
            shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    test_preferfree_source_no_shadow()
    test_old_shadow_logic_fails_new_passes()
    unittest.main(verbosity=2)

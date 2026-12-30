"""Offline tests for the agy account pool and adapter failover (no network, fake agy binary)."""
import json, os, sys, tempfile, time, types, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import pool as P


class PoolTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        P.CONFIG = os.path.join(self.d, "config.json"); P.STATUS = os.path.join(self.d, "st.json")
        P.HOMES = os.path.join(self.d, "homes")
        P.save_config({"accounts": [{"name": "acct1", "enabled": True, "mode": "system"},
                                    {"name": "acct2", "enabled": True, "mode": "home", "cooldown_min": 10}]})

    def test_verdict(self):
        self.assertEqual(P.verdict("RESOURCE_EXHAUSTED: quota exceeded"), "quota")
        self.assertEqual(P.verdict("You have reached your daily limit"), "quota")
        self.assertEqual(P.verdict("authentication failed or timed out"), "invalid")
        self.assertEqual(P.verdict("HTTP 429 Too Many Requests"), "rate")
        self.assertEqual(P.verdict("ECONNRESET"), "")

    def test_real_quota_message(self):
        msg = "Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 10m26s."
        self.assertEqual(P.verdict(msg), "quota"); self.assertEqual(P.reset_seconds(msg), 626)
        P.record("acct2", "quota", msg, c=P.load_config(), now=1000)
        self.assertEqual(P.read_status()["accounts"]["acct2"]["until"], 1000 + 686)

    def test_cooldown_switch_and_back(self):
        c = P.load_config(); now = time.time()
        self.assertEqual(P.candidates(c, now=now), ["acct1", "acct2"])
        P.record("acct1", "quota", "x", c=c, now=now)
        self.assertEqual(P.candidates(c, now=now), ["acct2"])
        P.record("acct2", "ok", c=c, now=now)
        self.assertEqual(P.read_status()["current"], "acct2")
        self.assertEqual(P.candidates(c, now=now + 301 * 60), ["acct2", "acct1"])  # sticky current, acct1 back
        P.record("acct2", "quota", c=c, now=now)
        self.assertEqual(P.read_status()["accounts"]["acct2"]["until"], now + 600)  # per-account cooldown
        self.assertTrue(P.read_status()["table"])

    def test_env_isolation(self):
        c = P.load_config()
        base = {"HOME": "/home/ubuntu", "DBUS_SESSION_BUS_ADDRESS": "unix:x"}
        self.assertEqual(P.env_for("acct1", base, c), base)
        e = P.env_for("acct2", base, c)
        self.assertEqual(e["HOME"], os.path.join(P.HOMES, "acct2")); self.assertNotIn("DBUS_SESSION_BUS_ADDRESS", e)

    def test_prepare_home(self):
        real = os.path.join(self.d, "real"); os.makedirs(real + "/.gemini/skills"); os.makedirs(real + "/.config/gh")
        os.makedirs(real + "/.config/antigravity"); open(real + "/.gitconfig", "w").close()
        open(real + "/.gemini/oauth_creds.json", "w").close()
        h = P.prepare_home("acct2", real=real)
        self.assertTrue(os.path.islink(h + "/.gitconfig")); self.assertTrue(os.path.islink(h + "/.config/gh"))
        self.assertFalse(os.path.lexists(h + "/.config/antigravity"))
        self.assertFalse(os.path.lexists(h + "/.gemini/oauth_creds.json"))
        self.assertTrue(os.path.islink(h + "/.gemini/skills"))


FAKE = r'''#!/usr/bin/env python3
import json, os, sys
home = os.environ["HOME"]; args = sys.argv[1:]
prompt = args[args.index("-p") + 1] if "-p" in args else sys.stdin.read()
open(os.environ["FAKE_LOG"], "a").write(json.dumps({"home": home, "conv": "--conversation" in args, "prompt": prompt}) + "\n")
if home == os.environ["QUOTA_HOME"]:
    print("Error: RESOURCE_EXHAUSTED quota", file=sys.stderr)
    print(json.dumps({"conversation_id": "", "status": "ERROR", "response": "", "error": "model request failed"}))
else:
    print(json.dumps({"conversation_id": "c-" + os.path.basename(home), "status": "SUCCESS", "response": "hi from " + os.path.basename(home)}))
'''


class AdapterFailover(PoolTest):
    def test_switch_retries_same_message_with_memory(self):
        os.environ.setdefault("HOME", "/tmp")
        bin_dir = HERE.parent / "bin"; sys.path.insert(0, str(bin_dir))
        import acp_common as ac
        saved = {k: getattr(ac, k) for k in ("home_guard", "Turn", "rules_block", "handoff_block",
                                              "sender_context", "thread_ts", "channel_id")}
        self.addCleanup(lambda: [setattr(ac, k, v) for k, v in saved.items()])
        ac.home_guard = lambda *a, **k: None
        import importlib; A = importlib.import_module("agy_acp")
        self.addCleanup(lambda: sys.modules.pop("agy_acp", None))
        A.AP.CONFIG, A.AP.STATUS, A.AP.HOMES = P.CONFIG, P.STATUS, P.HOMES
        A.AM.DIR = os.path.join(self.d, "mem"); A.STATE = Path(self.d) / "sessions.json"
        fake = os.path.join(self.d, "agy"); open(fake, "w").write(FAKE); os.chmod(fake, 0o755)
        A.AGY = fake; log = os.path.join(self.d, "log")
        for k in ("FAKE_LOG", "QUOTA_HOME"):
            self.addCleanup(os.environ.pop, k, None)
        os.environ["FAKE_LOG"] = log; os.environ["QUOTA_HOME"] = os.environ.get("BOTS_REAL_HOME", "/home/ubuntu")
        notes = []
        class T:
            killed = False; proc = None
            def __init__(s, *a): pass
            def start(s): return s
            def stop(s): pass
            def note(s, t): notes.append(t)
            def sleep(s, w): return True
        A.ac.Turn = T
        A.ac.rules_block = lambda *a, **k: ""
        A.ac.handoff_block = lambda *a, **k: "HANDOFF"
        A.ac.sender_context = lambda t: {"channel": "C1", "thread_ts": "111.1"}
        A.ac.thread_ts = lambda ctx: "111.1"; A.ac.channel_id = lambda ctx: "C1"
        # earlier turn in this thread, answered by acct1
        A.AM.add(A.AM.path("agy", "C1", "111.1"), "user", "remember 42", acct="acct1")
        A.AM.add(A.AM.path("agy", "C1", "111.1"), "agy", "ok 42", acct="acct1")
        out = A.run_agy("S1", "what number?")
        self.assertEqual(out, "hi from acct2")
        calls = [json.loads(l) for l in open(log)]
        self.assertEqual(len(calls), 2)
        self.assertIn("remember 42", calls[1]["prompt"]); self.assertIn("what number?", calls[1]["prompt"])
        st = P.read_status(); self.assertEqual(st["current"], "acct2"); self.assertEqual(st["accounts"]["acct1"]["state"], "quota")
        self.assertEqual(json.load(open(A.STATE))["S1@acct2"], "c-acct2")
        self.assertTrue(any("acct2" in n for n in notes))
        out = A.run_agy("S1", "again")          # next turn: sticky acct2, resumes its conversation
        self.assertTrue(json.loads(open(log).readlines()[-1])["conv"])


if __name__ == "__main__":
    unittest.main()


class AddFlow(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        P.CONFIG = os.path.join(self.d, "config.json"); P.STATUS = os.path.join(self.d, "st.json")
        P.HOMES = os.path.join(self.d, "homes")
        P.save_config({"accounts": [{"name": "acct1", "enabled": True, "mode": "system", "email": "a@gmail.com"}]})
        import accounts as A
        self.A = A
        A.check = lambda name, c: 0
        self.real = os.path.join(self.d, "real"); os.makedirs(self.real + "/.ssh")

    def login(self, name, mail):
        g = os.path.join(P.HOMES, name, ".gemini", "antigravity-cli"); os.makedirs(g, exist_ok=True)
        open(os.path.join(g, "cli.log"), "w").write(f"I1016 x server_oauth.go:229] OAuth: authenticated successfully as {mail}\n")

    def new(self):
        c = P.load_config(); n = P.next_name(c)
        c["accounts"].append({"name": n, "enabled": True, "mode": "home"}); P.save_config(c)
        P.prepare_home(n, real=self.real); return n

    def test_next_name_and_success_labels_email(self):
        n = self.new(); self.assertEqual(n, "acct2")
        self.login(n, "b@gmail.com")
        self.assertEqual(self.A.finish(n, P.load_config()), 0)
        self.assertEqual(P.account(P.load_config(), n)["email"], "b@gmail.com")
        self.assertEqual(P.next_name(), "acct3")

    def test_aborted_login_is_removed_without_touching_real_home(self):
        n = self.new()
        self.assertEqual(self.A.finish(n, P.load_config()), 1)
        self.assertIsNone(P.account(P.load_config(), n))
        self.assertFalse(os.path.exists(os.path.join(P.HOMES, n)))
        self.assertTrue(os.path.isdir(self.real + "/.ssh"))

    def test_duplicate_email_rejected(self):
        n = self.new(); self.login(n, "A@gmail.com")
        self.assertEqual(self.A.finish(n, P.load_config()), 1)
        self.assertEqual([a["name"] for a in P.load_config()["accounts"]], ["acct1"])

    def test_status_table_shows_email(self):
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.A.status(P.load_config())
        self.assertIn("a@gmail.com", buf.getvalue()); self.assertIn("⭐", buf.getvalue()) if P.read_status().get("current") else None


class LoginHelpers(unittest.TestCase):
    URL = ("https://accounts.google.com/o/oauth2/auth?access_type=offline&client_id=1-x.apps.googleusercontent.com"
           "&code_challenge=abc&code_challenge_method=S256&prompt=consent&redirect_uri=https%3A%2F%2Fantigravity.google"
           "%2Foauth-callback&response_type=code&scope=a+b&state=XYZ")

    def test_force_chooser_keeps_params_once(self):
        import login_pty as L, urllib.parse as up
        q = up.parse_qs(up.urlsplit(L.force_chooser(self.URL)).query)
        self.assertEqual(q["prompt"], ["consent select_account"]); self.assertEqual(q["state"], ["XYZ"])
        self.assertTrue(L.valid(L.force_chooser(self.URL)))

    def test_wrapped_screen_url_and_garbled_rejected(self):
        import login_pty as L
        wrapped = " Your browser should open automatically. If not:\r\n\n " + "\r\n ".join(
            self.URL[i:i + 40] for i in range(0, len(self.URL), 40)) + "\r\n\n If you aren't"
        self.assertEqual(L.extract_url(wrapped), self.URL)
        self.assertFalse(L.valid(self.URL + "&state=XYZ"))

    def test_isolated_env_hides_session_bus(self):
        d = tempfile.mkdtemp(); P.HOMES = d; P.CONFIG = os.path.join(d, "c.json")
        P.save_config({"accounts": [{"name": "acct1", "mode": "system"}, {"name": "acct2", "mode": "home"}]})
        e = P.env_for("acct2", {"XDG_RUNTIME_DIR": "/run/user/1000", "DBUS_SESSION_BUS_ADDRESS": "x", "HOME": "/h"})
        self.assertEqual(e["XDG_RUNTIME_DIR"], os.path.join(d, "acct2", ".run")); self.assertNotIn("DBUS_SESSION_BUS_ADDRESS", e)


class Balance(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        P.CONFIG = os.path.join(d, "c.json"); P.STATUS = os.path.join(d, "s.json"); P.HOMES = d
        P.save_config({"accounts": [{"name": n, "mode": "home" if n != "acct1" else "system"} for n in ("acct1", "acct2", "acct3")]})

    def test_new_threads_spread_and_threads_stick(self):
        c = P.load_config(); now = time.time()
        got = []
        for i in range(6):
            a = P.pick(f"T{i}", c, now=now)[0]; got.append(a)
            P.record(a, "ok", c=c, now=now, thread=f"T{i}")
        self.assertEqual(sorted(got), ["acct1", "acct1", "acct2", "acct2", "acct3", "acct3"])
        self.assertEqual(P.pick("T0", c, now=now)[0], got[0])          # sticky while healthy
        P.record(got[0], "quota", "Resets in 1h", c=c, now=now)
        self.assertNotIn(got[0], P.pick("T0", c, now=now))             # cooled -> excluded, fail over
        self.assertEqual(P.rows(c)[0]["today"] + P.rows(c)[1]["today"] + P.rows(c)[2]["today"], 6)

    def test_quota_history_penalises_and_sticky_mode(self):
        c = P.load_config(); now = time.time()
        P.record("acct1", "quota", "Resets in 1m", c=c, now=now - 600)   # cooled earlier, back now
        self.assertEqual(P.pick("new", c, now=now)[-1], "acct1")
        c["strategy"] = "sticky"; P.save_config(c)
        with P.locked() as st: st["current"] = "acct3"
        self.assertEqual(P.pick("new", P.load_config(), now=now)[0], "acct3")

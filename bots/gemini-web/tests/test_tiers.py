import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import tiers as T

def test_top_and_one_below_task_mode():
    assert T.tiers("Gemini 4", ["3.8 Flash", "4 Argon"]) == ["4 Argon", "3.8 Flash"]

def test_never_skips_to_lite():
    t = T.tiers("Gemini 4", ["3.5 Flash-Lite", "3.8 Flash", "3.1 Pro", "4 Argon"])
    assert t == ["4 Argon", "3.8 Flash"] and "3.5 Flash-Lite" not in t

def test_stale_config_uses_real_top():
    assert T.tiers("3.1 Pro", ["3.8 Flash", "4 Argon"])[0] == "4 Argon"

def test_default_when_unknown():
    assert T.tiers("Gemini 4", None) == ["4 Argon", "3.8 Flash"]

def test_strictly_excludes_models_below_3_8():
    t = T.tiers(None, ["3.5 Flash-Lite", "3.0 Pro", "2.5 Flash", "3.8 Flash", "4 Argon"])
    assert t == ["4 Argon", "3.8 Flash"]
    for m in t:
        assert T.ver(m) >= 3.8

def test_probe_selects_tier_and_level():
    class DummyPage:
        def evaluate(self, js):
            if "TASK_BTN_JS" in js or "chat-spark-toggle" in js:
                return {"present": True, "task": True, "selected": True}
            return None
    class DummyGemini:
        page = DummyPage()
        def open(self, url):
            return "ok", None, None
    g = DummyGemini()
    import unittest.mock as mock
    with mock.patch("models.select", return_value={"ok": True, "model": "4 Argon", "models": ["4 Argon", "3.8 Flash"]}):
        res = T.probe(g, None, "4 Argon", level="high")
        assert res["state"] == "ok"
        assert res["has"] is True
        assert res["model"] == "4 Argon"
        assert res["task_on"] is True

def test_probe_rejects_sub_3_8_models():
    class DummyPage:
        def evaluate(self, js):
            return {"present": True, "task": True, "selected": True}
    class DummyGemini:
        page = DummyPage()
        def open(self, url):
            return "ok", None, None
    g = DummyGemini()
    import unittest.mock as mock
    with mock.patch("models.select", return_value={"ok": True, "model": "3.5 Flash-Lite", "models": ["3.5 Flash-Lite"]}):
        res = T.probe(g, None, "4 Argon", level="high")
        assert res["has"] is False

def test_web_ask_model_select_failed_aborts_send():
    import web
    class DummyKeyboard:
        inserted = []
        def insert_text(self, text):
            self.inserted.append(text)
    class DummyPage:
        keyboard = DummyKeyboard()
        def evaluate(self, js): return None
    gw = web.Gemini.__new__(web.Gemini)
    gw.page = DummyPage()
    gw.last = {}
    gw.applied = {}
    gw.log = None
    gw.open = lambda url: ("ok", None, None)
    import unittest.mock as mock
    with mock.patch("models.select", return_value={"ok": False, "model": "3.5 Flash-Lite", "note": "not offered"}):
        st, out, cv = gw.ask("hello prompt", None, model="4 Argon", level="high")
        assert st == "model_select_failed"
        assert len(gw.page.keyboard.inserted) == 0

def test_fallback_strictly_locks_to_3_8_flash_never_pro_or_lite():
    opts = ["3.5 Flash-Lite", "3.8 Flash", "3.1 Pro", "4 Argon"]
    allowed = [o for o in T.ordered(opts) if T.ver(o) >= 3.8]
    import models as M
    # 4 Argon fallback -> 3.8 Flash
    canon_cur = M.match_model("4 Argon", allowed)
    idx = allowed.index(canon_cur)
    nxt = allowed[idx + 1] if idx + 1 < len(allowed) else None
    assert nxt == "3.8 Flash"

    # 3.8 Flash fallback -> None (never Pro or Lite)
    canon_cur_38 = M.match_model("3.8 Flash", allowed)
    idx_38 = allowed.index(canon_cur_38)
    nxt_38 = allowed[idx_38 + 1] if idx_38 + 1 < len(allowed) else None
    assert nxt_38 is None




def test_explicit_flash_respected():
    """Config model 3.8 Flash must not be force-upgraded to 4 Argon (latency)."""
    assert T.tiers("3.8 Flash", ["3.8 Flash", "4 Argon"]) == ["3.8 Flash"]
    assert T.tiers("flash", ["3.8 Flash", "4 Argon"])[0] == "3.8 Flash"

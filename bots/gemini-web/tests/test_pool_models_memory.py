import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import gpool as P
import memory
import models as M

OPTS = ["3.5 Flash-Lite", "3.8 Flash", "3.1 Pro", "4 Argon"]   # real picker, 2026-10-16


def test_match_model_real_options():
    cases = {"Gemini 4": "4 Argon", "4": "4 Argon", "argon": "4 Argon", "pro": "3.1 Pro", "Gemini 3 Pro": "3.1 Pro",
             "flash": "3.8 Flash", "flash-lite": "3.5 Flash-Lite", "3.8": "3.8 Flash", "4 Argon": "4 Argon"}
    for q, want in cases.items():
        assert M.match_model(q, OPTS) == want, q
    assert M.match_model("ultra", OPTS) is None
    assert M.resolve_default("Gemini 4", OPTS) == ("4 Argon", True)
    assert M.resolve_default("Gemini 9 Ultra", OPTS) == ("4 Argon", False)
    assert M.top_model(["3.1 Pro", "3.1 Flash"]) == "3.1 Pro"


def test_levels_and_commands():
    for s, want in {"低": "low", "中": "medium", "高": "high", "中等": "medium", "High": "high",
                    "Trung bình Độ sâu cân bằng": "medium", "Thấp": "low", "Cao": "high"}.items():
        assert M.norm_level(s) == want, s
    c = M.parse_commands("<@U1> 模型：Gemini 4\n强度：中")
    assert c["model"] == "Gemini 4" and c["level"] == "medium" and c["rest"] == "" and not c["list"]
    c = M.parse_commands("<@U1> 模型列表")
    assert c["list"] and c["rest"] == ""
    c = M.parse_commands("<@U1> 强度：超级\n帮我看看 /etc/hosts")
    assert c["bad_level"] == "超级" and c["rest"] == "帮我看看 /etc/hosts"
    assert M.parse_commands("<@U1> 普通问题，模型怎么选？")["model"] is None


class FakePage:
    """Minimal page for models.select(): menu with options + thinking submenu."""
    def __init__(self):
        self.model, self.level, self.open, self.sub = "3.8 Flash", "low", False, False
        self.keyboard = self

    def press(self, k):
        if k == "Escape": self.open = self.sub = False

    def locator(self, sel):
        page = self
        class L:
            def count(s): return 1 if (sel == M.PICKER or (sel == M.OPTION and page.open) or sel == "[data-gw-pick]") else 0
            @property
            def first(s): return s
            def is_visible(s): return True
            def click(s, timeout=None):
                if sel == M.PICKER: page.open = True
                elif sel == "[data-gw-pick]": page.pick()
        return L()

    def items(self):
        out = [{"i": i, "dt": "bard-mode-option-x", "label": m, "text": m, "selected": m == self.model} for i, m in enumerate(OPTS)]
        out.append({"i": 4, "dt": "", "label": "Cấp độ tư duy", "text": "Cấp độ tư duy", "selected": False})
        if self.sub:
            for j, (lab, k) in enumerate([("Thấp", "low"), ("Trung bình", "medium"), ("Cao", "high")]):
                out.append({"i": 5 + j, "dt": "", "label": lab, "text": lab, "selected": k == self.level})
        return out if self.open else []

    def evaluate(self, js, arg=None):
        if js == M.ITEMS_JS: return self.items()
        if js == M.MARK_JS: self.marked = arg; return True

    def pick(self):
        it = self.items()[self.marked]
        if it["dt"]: self.model = it["label"]; self.open = False
        elif it["i"] == 4: self.sub = True
        else: self.level = M.norm_level(it["label"]); self.open = self.sub = False


def test_select_with_fake_picker(monkeypatch):
    monkeypatch.setattr(M.time, "sleep", lambda s: None)
    pg = FakePage()
    r = M.select(pg, "Gemini 4", "medium")
    assert r["ok"] and r["model"] == "4 Argon" and r["level"] == "medium" and r["models"] == OPTS
    r = M.select(pg, "ultra", "high")
    assert not r["ok"] and "not offered" in r["note"] and r["level"] == "high" and r["model"] == "4 Argon"


def test_select_without_picker():
    class NoPicker(FakePage):
        def locator(self, sel):
            class L:
                def count(s): return 0
                first = property(lambda s: s)
                def is_visible(s): return False
            return L()
    import models
    old = models.time.monotonic
    t = [0]
    models.time.monotonic = lambda: (t.__setitem__(0, t[0] + 5), t[0])[1]
    try:
        r = M.select(NoPicker(), "Gemini 4", "medium")
    finally:
        models.time.monotonic = old
    assert not r["ok"] and r["note"] == "no model picker"


def test_memory_seed(tmp_path):
    p = memory.path("gemini-web1", "C1", "1.0", base=str(tmp_path))
    for i in range(10):
        memory.add(p, "user", f"问题{i}\n细节{i}")
        memory.add(p, "gemini", f"回答{i} " + "x" * 50)
    memory.add(p, "files", json.dumps(["/etc/hosts", "~/a.py"]))
    s = memory.seed(p, last_turns=3)
    assert s.startswith("[本地记忆]") and "较早的对话摘要" in s and "- 用户: 问题0" in s and "细节0" not in s
    assert "用户：问题9\n细节9" in s and "/etc/hosts、~/a.py" in s
    assert len(memory.seed(p, last_turns=3, total_cap=600)) <= 600
    assert memory.seed(str(tmp_path / "none.jsonl")) == ""


def cfg(**kw):
    c = P.migrate({"gemini-web1": "a1", "files": {}})
    c["accounts"] += [{"name": "a2", "enabled": True}, {"name": "a3", "enabled": True}]
    c.update(kw)
    return c


def test_migrate_and_candidates(tmp_path):
    c = cfg()
    assert c["bindings"] == {"gemini-web1": "a1"} and "gemini-web1" not in c and c["files"] == {}
    st = {"accounts": {}, "assignments": {}}
    assert P.candidates("gemini-web1", c, st, 100) == ["a1", "a2", "a3"]
    c["bindings"]["gemini-web2"] = "a2"                      # a2 belongs to another app: never stolen
    assert P.candidates("gemini-web1", c, st, 100) == ["a1", "a3"]
    c["shared"] = ["a2"]                                      # unless shared
    assert P.candidates("gemini-web1", c, st, 100) == ["a1", "a2", "a3"]


def test_record_cooldown_failover_and_release(tmp_path):
    c = cfg(); path = str(tmp_path / "st.json")
    P.record("gemini-web1", "a1", "quota", c=c, now=1000, path=path)
    st = P.read_status(path)
    assert st["accounts"]["a1"]["state"] == "quota" and st["accounts"]["a1"]["until"] == 1000 + 180 * 60
    assert P.candidates("gemini-web1", c, st, 1001) == ["a2", "a3"]
    P.record("gemini-web1", "a2", "ok", c=c, now=1002, path=path)          # stand-in persisted
    st = P.read_status(path)
    assert st["assignments"] == {"gemini-web1": "a2"}
    c["bindings"]["gemini-web3"] = "a3"
    assert P.candidates("gemini-web3", c, st, 1003) == ["a3"]              # a2 now belongs to web1
    assert P.candidates("gemini-web1", c, st, 1000 + 181 * 60) == ["a1", "a2"]
    P.record("gemini-web1", "a1", "ok", c=c, now=1000 + 181 * 60, path=path)
    assert P.read_status(path)["assignments"] == {}                       # bound healthy -> release a2
    P.record("gemini-web1", "a1", "captcha", c=c, now=5000, path=path)
    assert P.read_status(path)["accounts"]["a1"]["state"] == "invalid"
    P.record("gemini-web1", "a1", "timeout", c=c, now=5001, path=path)
    assert P.read_status(path)["accounts"]["a1"]["state"] == "invalid"     # transient: unchanged
    c["accounts"][0]["enabled"] = False
    assert "a1" not in P.candidates("gemini-web1", c, P.read_status(path), 10 ** 9)


def test_rows_table():
    c = cfg(); st = {"accounts": {"a1": {"state": "ok", "last_ok": 1}, "a2": {"state": "quota", "until": 10 ** 10}},
                     "assignments": {}}
    r = {x["account"]: x for x in P.rows(c, st, 100)}
    assert r["a1"]["state"] == "🟢 正常" and r["a2"]["state"].startswith("🔴 额度用尽") and r["a3"]["state"] == "⚪ 未使用"


def test_pick_balance_sticky_and_thread():
    now = 1_800_000_000
    c = P.migrate({"accounts": [{"name": "acct1"}, {"name": "acct2"}, {"name": "acct3"}],
                   "bindings": {"gemini-web1": ["acct1", "acct2", "acct3"]}})
    st = {"assignments": {}, "accounts": {
        "acct1": {"turns": [now - 60] * 5},
        "acct2": {"turns": [now - 60] * 2},
        "acct3": {"state": "quota", "until": now + 600}}}
    assert P.pick("gemini-web1", None, c, st, now) == ["acct2", "acct1"]          # least loaded, quota skipped
    assert P.pick("gemini-web1", "acct1", c, st, now) == ["acct1", "acct2"]       # thread stays on its account
    assert P.pick("gemini-web1", "acct3", c, st, now) == ["acct2", "acct1"]       # its account cooling -> failover
    c["strategy"] = "sticky"
    assert P.pick("gemini-web1", None, c, st, now) == ["acct1", "acct2"]
    r = {x["account"]: x for x in P.rows(c, st, now)}
    assert r["acct1"]["score"] == 5 and r["acct3"]["state"].startswith("🔴 额度用尽")


def test_two_line_task_models_and_upsell_lock(monkeypatch):
    monkeypatch.setattr(M.time, "sleep", lambda s: None)
    assert M.top_model(["4 Hydrogen", "4 Neon"]) == "4 Neon"
    assert M.top_model(["4 Hydrogen", "4 Neon", "4 Carbon"]) == "4 Carbon"

    class TaskPage:
        def __init__(self):
            self.btn = "Hydrogen"
            self.open = False
            self.keyboard = self
            self.marked = None

        def press(self, k):
            if k == "Escape":
                self.open = False

        def locator(self, sel):
            pg = self
            class L:
                def count(s):
                    return 1 if (sel == M.PICKER or (sel == M.OPTION and pg.open) or sel == "[data-gw-pick]") else 0
                @property
                def first(s):
                    return s
                def is_visible(s):
                    return True
                def inner_text(s, timeout=None):
                    return pg.btn
                def click(s, timeout=None):
                    if sel == M.PICKER:
                        pg.open = True
                    elif sel == "[data-gw-pick]":
                        items = pg.items()
                        chosen = items[pg.marked]
                        if "Neon" in chosen["text"]:
                            pg.btn = "Neon"
                        elif "Hydrogen" in chosen["text"]:
                            pg.btn = "Hydrogen"
                        pg.open = False
            return L()

        def items(self):
            return [
                {"i": 0, "dt": "bard-mode-option-h", "label": "日常帮助",
                 "text": "日常帮助 4 Hydrogen", "lines": ["日常帮助", "4 Hydrogen"],
                 "locked": False, "selected": self.btn == "Hydrogen"},
                {"i": 1, "dt": "bard-mode-option-n", "label": "更深入的分析",
                 "text": "更深入的分析 4 Neon", "lines": ["更深入的分析", "4 Neon"],
                 "locked": False, "selected": self.btn == "Neon"},
                {"i": 2, "dt": "bard-mode-option-upsell_MODE_CATEGORY_ULTRA", "label": "代码和复杂工作",
                 "text": "代码和复杂工作 4 Carbon", "lines": ["代码和复杂工作", "4 Carbon"],
                 "locked": True, "selected": False},
            ]

        def evaluate(self, js, arg=None):
            if js == M.ITEMS_JS:
                return self.items() if self.open else []
            if js == M.MARK_JS:
                self.marked = arg
                return True

    pg = TaskPage()
    r = M.select(pg, "4 Neon", None)
    assert r["ok"] and r["model"] == "4 Neon" and pg.btn == "Neon"
    assert r["models"] == ["4 Hydrogen", "4 Neon"]
    # Fast-path when button already reads "Neon" for want="4 Neon"
    r_fast = M.select(pg, "4 Neon", None)
    assert r_fast["ok"] and r_fast["model"] == "4 Neon" and r_fast["note"] == "button-already"
    # Locked upsell option must not be offered or spuriously return ok=True
    r_locked = M.select(pg, "4 Carbon", None)
    assert not r_locked["ok"] and "not offered" in r_locked["note"]
def test_warm_accounts_promotes_usable_donut_over_cooled_down(tmp_path):
    donut_dir = tmp_path / "donut"
    for nm in ("a1", "a2", "a3", "a4", "a5"):
        (donut_dir / nm / "profile").mkdir(parents=True)
    c = {
        "warm_slots": 4,
        "prefer_accounts": ["a1", "a2", "a3", "a4"],
        "accounts": [{"name": nm, "enabled": True} for nm in ("a1", "a2", "a3", "a4", "a5")],
        "bindings": {"gemini-web1": ["a1", "a2", "a3", "a4", "a5"]},
        "shared": [],
    }
    now = 10 ** 9
    st = {
        "accounts": {
            "a1": {"state": "quota", "until": now + 600},
            "a2": {"state": "invalid", "until": now + 600},
            "a3": {"state": "ok", "until": 0},
            "a4": {"state": "ok", "until": 0},
            "a5": {"state": "ok", "until": 0},
        },
        "assignments": {},
    }
    got = P.warm_accounts("gemini-web1", c=c, st=st, now=now, donut_dir=str(donut_dir))
    assert got == ["a3", "a4", "a5", "a1"]


def test_match_model_localized_and_versionless():
    assert M.match_model("4 Neon", ["Ajuda no dia a dia", "Neon", "Carbon"]) == "Neon"
    assert M.match_model("4 Hydrogen", ["Ajuda no dia a dia", "Neon"]) == "Ajuda no dia a dia"
    assert M.top_model(["Auto", "3.8 Flash"]) == "3.8 Flash"
    assert M.top_model(["Auto", "Neon"]) == "Neon"
    assert M._looks_like_model("Helium")
    assert M.canon_model("氦") == "Helium"

"""Account pool v2: exclusive per-app accounts, failover only to FREE accounts, quota resets, migration, CLI."""
import io, json, logging, os, sys, time, urllib.error
from pathlib import Path
import pytest
D = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(D))
import pool
import accounts

log = logging.getLogger("t")
T0 = 1792130000.0  # 2026-10-16 ~14:33 UTC+8


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(pool, "DIR", str(tmp_path))
    monkeypatch.setattr(pool, "ACCOUNTS", str(tmp_path / "accounts.json"))
    monkeypatch.setattr(pool, "LEGACY", str(tmp_path / "webhook.json"))
    monkeypatch.setattr(pool, "STATUS", str(tmp_path / "state/accounts-status.json"))
    for a in ("pro1", "pro2"):
        (tmp_path / "apps" / a).mkdir(parents=True)
    return tmp_path


def cfg(home, accts, bindings=None, shared=None):
    pool.save_config({"accounts": [{"name": n, "url": f"https://{n}", "key": "k" + n, "reset": r}
                                   for n, r in accts], "bindings": bindings or {}, "shared": shared or []})


def post_by(rules, hits):
    def post(url, payload, h):
        n = url.split("//")[1]
        hits.append(n)
        r = rules.get(n, (200, "ok"))
        if r[0] >= 400:
            raise urllib.error.HTTPError(url, r[0], "x", {}, io.BytesIO(r[1].encode()))
        return r
    return post


def test_migrates_legacy_pool_as_shared(home):
    (home / "webhook.json").write_text(json.dumps({"pool": [{"name": "main", "url": "https://m", "key": "K"}]}))
    c = pool.config()
    assert c["bindings"] == {"main": "main", "pro1": "main", "pro2": "main"} and c["shared"] == ["main"]
    assert oct(os.stat(pool.ACCOUNTS).st_mode & 0o777) == "0o600" and not (home / "webhook.json").exists()
    hits = []
    assert pool.send("pro2", {}, post_by({}, hits), log, now=T0) == "main"


def test_auto_assign_exclusive_free_accounts(home):
    cfg(home, [("A", "7d"), ("B", "7d")])
    hits = []
    assert pool.send("main", {}, post_by({}, hits), log, now=T0) == "A"
    assert pool.send("pro1", {}, post_by({}, hits), log, now=T0) == "B"       # A is main's -> B
    assert pool.send("pro2", {}, post_by({}, hits), log, now=T0) is None      # nothing free, no stealing
    assert pool.read_status()["assignments"] == {"main": "A", "pro1": "B"}


def test_exhausted_switches_to_free_never_steals(home):
    cfg(home, [("A", "daily"), ("B", "7d"), ("C", "7d")], bindings={"pro1": "B"})
    hits = []
    assert pool.send("main", {}, post_by({}, hits), log, now=T0) == "A"
    hits.clear()
    post = post_by({"A": (429, "quota exceeded")}, hits)
    assert pool.send("main", {}, post, log, now=T0 + 10) == "C"               # B is pro1's: skipped
    assert hits == ["A", "C"]
    st = pool.read_status()["accounts"]["A"]
    assert st["state"] == "exhausted" and st["next_reset"] > T0               # next local midnight
    # C now main's; pro2 gets nothing; pro1 keeps B
    assert pool.send("pro2", {}, post_by({}, []), log, now=T0 + 20) is None
    assert pool.send("pro1", {}, post_by({}, []), log, now=T0 + 20) == "B"


def test_invalid_gone_transient(home):
    assert pool.classify(401) == "invalid" and pool.classify(403) == "invalid"
    assert pool.classify(403, "budget limit reached") == "exhausted"
    assert pool.classify(404) == "gone" and pool.classify(410) == "gone"
    assert pool.classify(503) == "transient" and pool.classify("TimeoutError") == "transient"
    assert pool.classify(200, '{"ok": false, "error": "usage limit"}') == "exhausted"
    cfg(home, [("A", "7d")])
    hits = []
    assert pool.send("main", {}, post_by({"A": (503, "")}, hits), log, sleep=lambda s: None, now=T0) is None
    assert hits == ["A", "A", "A"] and pool.read_status()["accounts"].get("A", {}).get("state") != "exhausted"


def test_next_reset_periods():
    at = T0
    assert pool.next_reset({"reset": "7d"}, at) == at + 7 * 86400
    assert pool.next_reset({}, at) == at + 7 * 86400
    d = pool.next_reset({"reset": "daily"}, at)
    assert 0 < d - at <= 86400 and time.strftime("%H:%M", time.localtime(d)) == "00:00"
    m = pool.next_reset({"reset": "monthly", "reset_anchor": "2026-01-05T08:00:00+08:00"}, at)
    assert pool.dt.datetime.fromtimestamp(m, pool.TZ).strftime("%m-%d %H:%M") == "11-05 08:00"
    w = pool.next_reset({"reset": "7d", "reset_anchor": "2026-10-12T00:00:00+08:00"}, at)
    assert pool.dt.datetime.fromtimestamp(w, pool.TZ).strftime("%m-%d") == "10-19"
    assert pool.next_reset({"reset": "none"}, at) == 0


def test_reset_reenables_and_probe(home):
    cfg(home, [("A", "daily")])
    pool.record("A", "exhausted", {"reset": "daily"}, now=T0)
    st = pool.read_status()
    assert not pool.usable(pool.config(), st, "A", T0 + 60)
    nr = st["accounts"]["A"]["next_reset"]
    assert pool.usable(pool.config(), st, "A", nr + 1)
    hits = []
    assert pool.probe(post=post_by({}, hits), now=T0 + 60) == {"A": "skip (exhausted)"} and hits == []
    res = pool.probe(post=post_by({}, hits), now=nr + 1)
    assert res["A"].startswith("ok") and pool.read_status()["accounts"]["A"]["state"] == "ok"


def test_cli_bind_requires_share_and_status_has_no_keys(home, capsys, monkeypatch):
    cfg(home, [("A", "7d"), ("B", "7d")], bindings={"main": "A"})
    monkeypatch.setattr(accounts, "_post", lambda: post_by({}, []))
    with pytest.raises(SystemExit):
        accounts.main(["bind", "pro1", "A"])
    accounts.main(["bind", "pro1", "A", "--share"])
    assert pool.config()["shared"] == ["A"]
    accounts.main(["add", "C", "https://C", "--key", "SECRETKEY", "--reset", "monthly", "--bind", "pro2"])
    out = capsys.readouterr().out
    assert "SECRETKEY" not in out and "kA" not in out and "pro2" in out
    snap = json.loads(Path(pool.STATUS).read_text())
    assert "SECRETKEY" not in json.dumps(snap) and snap["table"]


def test_hot_reload(home):
    cfg(home, [("A", "7d")])
    assert pool.send("main", {}, post_by({}, []), log, now=T0) == "A"
    pool._rw(lambda st: st["assignments"].clear())
    cfg(home, [("Z", "7d")])                       # file edited while running: next send uses it
    assert pool.send("main", {}, post_by({}, []), log, now=T0) == "Z"


def test_rate_limit_vs_quota_reset():
    at = T0
    body = '{"success":false,"error":"Automation run rate limit exceeded: grok bot limit 20000 per minute, current_count=20002"}'
    # Rate limit error -> exactly 60.0s cooldown
    assert pool.next_reset({"reset": "7d"}, at, detail="probe 400 " + body[:200]) == at + 60.0
    assert pool.next_reset({"reset": "daily"}, at, detail="429 ") == at + 60.0
    assert pool.next_reset({"reset": "7d"}, at, detail="probe 429 ") == at + 60.0
    assert pool.next_reset({"reset": "7d"}, at, detail='{"ok": false, "error": "rate limit exceeded per minute"}') == at + 60.0

    # reset == "none" always returns 0.0, never overridden by rate limit
    assert pool.next_reset({"reset": "none"}, at, detail="probe 400 " + body[:200]) == 0.0

    # Quota / billing / budget / usage limit / monthly anchor -> respects full account reset cycle
    assert pool.next_reset({"reset": "7d"}, at, detail="429 quota exceeded") == at + 7 * 86400
    assert pool.next_reset({"reset": "7d"}, at, detail='{"ok": false, "error": "usage limit"}') == at + 7 * 86400
    assert pool.next_reset({"reset": "7d"}, at, detail="403 budget limit reached") == at + 7 * 86400
    assert pool.next_reset({"reset": "7d"}, at, detail="400 usage limit exceeded") == at + 7 * 86400
    assert pool.next_reset({"reset": "7d"}, at, detail="400 too many requests") == at + 7 * 86400

    # Monthly anchor with monthly keyword preserves anchor
    m = pool.next_reset({"reset": "monthly", "reset_anchor": "2026-01-05T08:00:00+08:00"}, at, detail="400 monthly rate limit")
    assert pool.dt.datetime.fromtimestamp(m, pool.TZ).strftime("%m-%d %H:%M") == "11-05 08:00"

    # Send and probe 200-char slice consistency
    long_body = "rate limit exceeded " + "x" * 100 + " usage limit"
    assert pool.next_reset({"reset": "7d"}, at, detail=f"400 {long_body[:200]}") == at + 7 * 86400
    assert pool.next_reset({"reset": "7d"}, at, detail=f"probe 400 {long_body[:200]}") == at + 7 * 86400


def test_probe_rate_limit_and_quota_reset(home):
    body_rate = '{"success":false,"error":"Automation run rate limit exceeded: grok bot limit 20000 per minute, current_count=20002"}'
    body_quota = '{"success":false,"error":"Quota exceeded: billing monthly budget limit reached"}'
    cfg(home, [("A", "7d")])

    # Probe 400 rate limit -> 60s
    pool.probe(post=post_by({"A": (400, body_rate)}, []), now=T0, force=True)
    st = pool.read_status()["accounts"]["A"]
    assert st["state"] == "exhausted"
    assert st["next_reset"] == T0 + 60.0

    # Probe 400 quota -> 7 days
    pool.probe(post=post_by({"A": (400, body_quota)}, []), now=T0, force=True)
    st = pool.read_status()["accounts"]["A"]
    assert st["state"] == "exhausted"
    assert st["next_reset"] == T0 + 7 * 86400

    # 200 with ok: false and rate limit -> 60s
    pool.probe(post=post_by({"A": (200, '{"ok": false, "error": "rate limit exceeded per minute"}')}, []), now=T0, force=True)
    st = pool.read_status()["accounts"]["A"]
    assert st["state"] == "exhausted"
    assert st["next_reset"] == T0 + 60.0

    # 200 with ok: false and usage limit -> 7 days
    pool.probe(post=post_by({"A": (200, '{"ok": false, "error": "usage limit"}')}, []), now=T0, force=True)
    st = pool.read_status()["accounts"]["A"]
    assert st["state"] == "exhausted"
    assert st["next_reset"] == T0 + 7 * 86400


def test_wear_leveling_balance_strategy(home):
    # Strategy balance evenly distributes requests across available accounts by load score
    pool.save_config({
        "strategy": "balance",
        "accounts": [
            {"name": "A", "url": "https://A", "key": "kA", "reset": "7d"},
            {"name": "B", "url": "https://B", "key": "kB", "reset": "7d"},
            {"name": "C", "url": "https://C", "key": "kC", "reset": "7d"}
        ],
        "bindings": {"main": ["A", "B", "C"]},
        "shared": ["A", "B", "C"]
    })
    hits = []
    post = post_by({}, hits)

    # hold: the same account serves every message for HOLD_HOURS (5 h)
    assert pool.send("main", {}, post, log, now=T0) == "A"
    assert pool.send("main", {}, post, log, now=T0 + 1) == "A"
    assert pool.send("main", {}, post, log, now=T0 + 4 * 3600) == "A"
    # after 5 h -> least-loaded other account takes over and is held again
    t = T0 + 5 * 3600 + 1
    assert pool.send("main", {}, post, log, now=t) == "B"
    assert pool.send("main", {}, post, log, now=t + 60) == "B"
    # probes do not count as turns
    pool.probe(post=post, now=t + 61)
    assert pool.load_score(pool.read_status(), "C", t + 62) == 0
    assert hits[:5] == ["A", "A", "A", "B", "B"]



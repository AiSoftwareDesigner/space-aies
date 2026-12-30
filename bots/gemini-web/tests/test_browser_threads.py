"""修法 2：每个账号一个浏览器线程；同账号串行、不同账号并行；同一消息串按顺序。"""
import threading, time
import relay


class FakeGemini:
    starts = []

    def __init__(self, acct, log=None):
        self.acct, self.mode, self.last, self.owner = acct, "headless", {}, None

    def start(self):
        self.owner = threading.get_ident(); FakeGemini.starts.append(self.acct); return self

    def ask(self, *a, **k):
        assert threading.get_ident() == self.owner, "browser used off its owner thread"
        time.sleep(0.3); return "ok", self.acct, None

    def close(self):
        assert threading.get_ident() == self.owner


def test_accounts_parallel_and_thread_affine(monkeypatch):
    monkeypatch.setattr(relay.web, "Gemini", FakeGemini)
    pool = relay.BrowserPool()
    out = []
    t0 = time.time()
    ths = [threading.Thread(target=lambda a=a: out.append(pool.call(a, lambda g: g.ask("x")))) for a in ("a1", "a2")]
    [t.start() for t in ths]; [t.join() for t in ths]
    assert sorted(o[1] for o in out) == ["a1", "a2"]
    assert time.time() - t0 < 0.55          # two accounts ran at the same time
    t0 = time.time()
    ths = [threading.Thread(target=lambda: pool.call("a1", lambda g: g.ask("x"))) for _ in range(2)]
    [t.start() for t in ths]; [t.join() for t in ths]
    assert time.time() - t0 >= 0.55         # same account queued
    pool.reset("a1"); pool.call("a1", lambda g: g.ask("x"))   # fresh owner thread after reset
    pool.close_all()

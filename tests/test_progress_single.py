"""openab-progress: two progress messages per task turn, edited in place; concurrent side workers.

Run:  cd <repo> && python3 -m unittest tests.test_progress_single -v
No network: Slack is a fake `api(token, method, payload, get=False)`, the home is a temp dir.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
for _try in range(3):               # bin/acp_common.py and friends are being edited by others
    try:
        import acp_common as ac
        import captain_delivery
        import progress_bar as pb
        break
    except Exception:               # noqa: BLE001
        if _try == 2:
            raise
        time.sleep(30)

SINGLE_BOLD = re.compile(r"(?<!\*)\*(?!\*)[^*\n]+(?<!\*)\*(?!\*)")
TS = "1792000000.000100"
EV = {"cmd": "true"}                # evidence that verifies


class FakeSlack:
    """Records every call. hook(token, method, payload) may return a response or raise."""

    def __init__(self):
        self.calls = []
        self.posted = 0
        self.hook = None

    def __call__(self, token, method, payload, get=False):
        self.calls.append((token, method, json.loads(json.dumps(payload))))
        if self.hook:
            r = self.hook(token, method, payload)
            if r is not None:
                return r
        if get:
            return {"ok": True, "messages": []}
        if method == "chat.postMessage":
            self.posted += 1
            return {"ok": True, "ts": f"1800000000.{self.posted:06d}"}
        return {"ok": True, "ts": payload.get("ts")}

    def of(self, method):
        return [(tok, p) for tok, m, p in self.calls if m == method]

    def texts(self):
        out = []
        for _, m, p in self.calls:
            if m in ("chat.postMessage", "chat.update"):
                out.append(p.get("text") or "")
                out += [b.get("text") or "" for b in p.get("blocks") or []]
        return out


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="progress-single-"))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.tmp)]))
        self.ws, self.state = self.tmp / "workspace", self.tmp / "state" / "progress"
        self.busy = self.tmp / "state" / "busy"
        for d in (self.ws, self.state, self.busy):
            d.mkdir(parents=True)
        self.captain = "cursor"
        self.slack = FakeSlack()
        bots = [{"name": n, "token": n} for n in ("cursor", "claude")]
        for target, name, value in (
            (pb, "ROOT", self.tmp), (pb, "WS", self.ws), (pb, "STATE", self.state), (pb, "BUSY", self.busy),
            (ac, "ROOT", self.tmp),
            (pb, "THROTTLE", 0), (pb, "REPORT_EVERY", 60), (pb, "BUDGET", 20), (pb, "SIDE_SLOTS", 16),
            (pb, "_RESUME", [""]), (pb, "_SIDE_WORKERS", {}), (pb, "_ACK_SCAN", {}),
            (pb, "captain_token", lambda ts: (self.captain, f"tok-{self.captain}")),
            (pb, "_bot_token", lambda name: f"tok-{name}" if name else ""),
            (pb, "thread_title", lambda ts, st, api=None: ("", False)),
            (pb.captains, "bots", lambda: bots),
            (pb.captains, "bot_ids", lambda refresh=False: {"cursor": "UBOT", "claude": "UCLAUDE"}),
            (captain_delivery, "tick", lambda *a, **k: {"actions": []}),
            (ac, "log", lambda msg: None),
        ):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("PYTEST_CURRENT_TEST", None)
        self.now = 2000.0

    def plan(self, statuses, ts=TS, turn="t1", channel="C0000001", **extra):
        steps = [{"name": f"步骤{i}", "status": s, **({"evidence": EV} if s == "done" else {})}
                 for i, s in enumerate(statuses, 1)]
        path = self.ws / f"PROGRESS_{ts}.json"
        path.write_text(json.dumps({"channel": channel, "title": "演示任务", "turn": turn, "started_at": 1000,
                                    "steps": steps, **extra}, ensure_ascii=False), encoding="utf-8")
        return path

    def run_step(self, path, dt=100.0):
        self.now += dt
        return pb.step(path, self.now, self.slack)

    def st(self, ts=TS):
        return json.loads((self.state / f"{ts}.json").read_text(encoding="utf-8"))


class TwoSlots(Base):
    def test_a_five_updates_two_posts_no_delete(self):
        path = self.plan(["doing", "todo", "todo"])
        self.assertEqual(self.run_step(path), "posted")
        for statuses in (["done", "doing", "todo"], ["done", "done", "doing"], ["done", "done", "todo"],
                         ["done", "done", "doing"], ["done", "done", "done"]):
            path = self.plan(statuses)
            self.assertEqual(self.run_step(path), "updated")
        self.assertEqual(self.run_step(path), "skip")                   # closed: nothing more
        posts, updates = self.slack.of("chat.postMessage"), self.slack.of("chat.update")
        self.assertEqual(len(posts), 2)
        self.assertEqual(len(updates), 10)                              # 5 updates x (slot A + slot B)
        self.assertEqual(self.slack.of("chat.delete"), [])
        ab = self.st()["ab"]
        self.assertEqual({p["ts"] for _, p in updates}, {ab["a_ts"], ab["b_ts"]})
        self.assertNotEqual(ab["a_ts"], ab["b_ts"])
        self.assertIn("任务进度", posts[0][1]["text"])                    # slot A: the plan
        self.assertIn("步骤3", posts[0][1]["text"])
        self.assertIn("阶段：", posts[1][1]["text"])                      # slot B: the status line
        self.assertIn("心跳", posts[1][1]["text"])
        for _, p in posts + updates:
            self.assertTrue(p["text"].startswith(ac.PROGRESS_PREFIX), p["text"][:40])
            self.assertEqual(p["blocks"], [{"type": "markdown", "text": p["text"]}])
        last_a = [p for _, p in updates if p["ts"] == ab["a_ts"]][-1]["text"]
        self.assertIn("✅ 完成", last_a)
        self.assertIn("100%", last_a)
        self.assertTrue(self.st()["closed"])
        self.assertEqual(self.st()["msg_ts"], ab["a_ts"])               # what acp_common.progress_line links to

    def test_b_new_turn_gets_a_fresh_pair_and_old_pair_is_untouched(self):
        self.run_step(self.plan(["doing", "todo"], turn="t1"))
        self.run_step(self.plan(["done", "doing"], turn="t1"))
        old = self.st()["ab"]
        before = len(self.slack.calls)
        self.assertEqual(self.run_step(self.plan(["doing", "todo", "todo"], turn="t2")), "posted")
        self.run_step(self.plan(["done", "doing", "todo"], turn="t2"))
        new = self.st()["ab"]
        self.assertEqual(new["turn"], "t2")
        self.assertEqual(len(self.slack.of("chat.postMessage")), 4)     # 2 per task turn
        self.assertFalse({old["a_ts"], old["b_ts"]} & {new["a_ts"], new["b_ts"]})
        touched = {p.get("ts") for _, m, p in self.slack.calls[before:] if m != "chat.postMessage"}
        self.assertFalse({old["a_ts"], old["b_ts"]} & touched)
        self.assertEqual(self.slack.of("chat.delete"), [])

    def test_c_deleted_message_is_recreated_exactly_once(self):
        self.run_step(self.plan(["doing", "todo"]))
        first_a = self.st()["ab"]["a_ts"]
        gone = {first_a}
        self.slack.hook = lambda tok, m, p: ({"ok": False, "error": "message_not_found"}
                                             if m == "chat.update" and p["ts"] in gone else None)
        self.assertEqual(self.run_step(self.plan(["done", "doing"])), "posted")
        second_a = self.st()["ab"]["a_ts"]
        self.assertNotEqual(second_a, first_a)
        self.assertEqual(self.run_step(self.plan(["done", "todo"])), "updated")     # the new one is edited
        self.assertEqual(self.slack.of("chat.update")[-2][1]["ts"], second_a)
        gone.add(second_a)                                              # deleted again: not posted a third time
        self.assertEqual(self.run_step(self.plan(["done", "doing"])), "error")
        self.assertEqual(self.run_step(self.plan(["done", "todo"])), "error")
        a_posts = [p for _, p in self.slack.of("chat.postMessage") if "任务进度" in p["text"]]
        self.assertEqual(len(a_posts), 2)                               # the original + one re-creation
        self.assertEqual(len(self.slack.of("chat.postMessage")), 3)     # ... + slot B
        self.assertEqual(self.slack.of("chat.delete"), [])

    def test_d_captain_change_is_a_line_in_slot_b_not_a_message(self):
        self.run_step(self.plan(["doing", "todo"]))
        ab = self.st()["ab"]
        posts = len(self.slack.of("chat.postMessage"))
        self.captain = "claude"
        self.assertEqual(self.run_step(self.plan(["doing", "todo"]), dt=1), "same")  # before slot B is due
        self.assertEqual(len(self.slack.of("chat.postMessage")), posts)
        self.assertEqual(self.slack.of("chat.delete"), [])
        tok, b = self.slack.of("chat.update")[-1]
        self.assertEqual(b["ts"], ab["b_ts"])
        self.assertIn("队长交接", b["text"])
        self.assertIn("cursor → claude", b["text"])
        self.assertEqual(tok, "tok-cursor")                             # a message is edited by its poster
        self.assertEqual(self.st()["bot"], "claude")
        self.run_step(self.plan(["done", "doing"]))                      # later updates: still the same pair
        self.assertEqual(len(self.slack.of("chat.postMessage")), posts)
        self.assertEqual(self.st()["ab"]["a_ts"], ab["a_ts"])
        self.assertIn("cursor → claude", self.slack.of("chat.update")[-1][1]["text"])

    def test_f_one_failing_thread_does_not_stop_the_others(self):
        names = []
        for i, ch in enumerate(("C0000001", "C0000BAD", "C0000003")):
            names.append(self.plan(["doing", "todo"], ts=f"179200000{i}.000100", channel=ch).name)

        def hook(tok, method, payload):
            if payload.get("channel") == "C0000BAD":
                raise RuntimeError("slack exploded")
        self.slack.hook = hook
        with mock.patch.object(pb, "ack_queued", lambda now, api=None: 0):
            out = pb.once(self.slack)
        self.assertEqual(out, {names[0]: "posted", names[1]: "error", names[2]: "posted"})
        channels = [p["channel"] for _, p in self.slack.of("chat.postMessage")]
        self.assertEqual(channels.count("C0000001"), 2)
        self.assertEqual(channels.count("C0000003"), 2)

    def test_g_no_single_asterisk_bold(self):
        self.run_step(self.plan(["doing", "todo"]))
        self.run_step(self.plan(["done", "doing"], current_blocker="KeyError: 'DISPLAY'"))
        self.captain = "claude"
        self.run_step(self.plan(["done", "done"]))
        auto = self.plan(["doing", "todo"], ts="1792000009.000100", auto=True)   # the other checklist layout
        (self.state / "activity_1792000009.000100.json").write_text(json.dumps(
            {"at": self.now, "events": [{"text": "已阅读 a.py", "at": self.now}]}), encoding="utf-8")
        self.run_step(auto)
        texts = self.slack.texts()
        self.assertGreaterEqual(len(texts), 8)
        self.assertTrue(any("**步骤1**" in t for t in texts))
        self.assertTrue(any("**阶段：**" in t for t in texts))
        for t in texts:
            self.assertIsNone(SINGLE_BOLD.search(t), t)

    def test_update_falls_back_to_text_only_when_slack_refuses_the_block(self):
        self.run_step(self.plan(["doing", "todo"]))
        self.slack.hook = lambda tok, m, p: ({"ok": False, "error": "invalid_blocks"}
                                             if m == "chat.update" and p.get("blocks") else None)
        self.assertEqual(self.run_step(self.plan(["done", "doing"])), "updated")
        a_ts = self.st()["ab"]["a_ts"]
        a_updates = [p for _, p in self.slack.of("chat.update") if p["ts"] == a_ts]
        self.assertEqual(["blocks" in p for p in a_updates], [True, False])
        self.assertEqual(a_updates[0]["text"], a_updates[1]["text"])
        self.assertEqual(len(self.slack.of("chat.postMessage")), 2)

    def test_plan_written_by_a_program_needs_no_model_turn(self):
        # No busy marker, no activity file, no captain turn: e.g. debate_engine.py writes the plan.
        self.assertEqual(list(self.busy.iterdir()), [])
        self.assertEqual(self.run_step(self.plan(["doing", "todo"], turn="debate-1")), "posted")
        self.assertEqual(self.run_step(self.plan(["done", "doing"], turn="debate-1")), "updated")
        self.assertEqual(len(self.slack.of("chat.postMessage")), 2)
        self.assertEqual(len(self.slack.of("chat.update")), 2)
        self.assertEqual([m for _, m, _ in self.slack.calls if "postMessage" not in m and "update" not in m], [])

    def test_old_state_file_is_taken_over_without_new_messages(self):
        (self.state / f"{TS}.json").write_text(json.dumps({
            "bot": "cursor", "channel": "C0000001", "thread_ts": TS, "msg_ts": "111.000001", "key": "旧进度条",
            "turn": "t1", "at": 1500, "started": 1000, "closed": False, "closed_bumps": 2, "bumped": "deep",
            "scan_at": 1500, "pending_progress_report": {"error": "ratelimited"},
            "ab": {"a_ts": "222.000002", "b_ts": "333.000003", "a_text": "x", "b_text": "y"},
            "last_progress_report": {"ts": "333.000003", "snapshot": "abc", "text": "y"},
        }, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(self.run_step(self.plan(["done", "doing"])), "updated")
        self.assertEqual(self.slack.of("chat.postMessage"), [])
        self.assertEqual(self.slack.of("chat.delete"), [])
        self.assertEqual({p["ts"] for _, p in self.slack.of("chat.update")}, {"111.000001", "333.000003"})

    def test_bump_markers_are_deleted_and_ignored(self):
        path = self.plan(["doing", "todo"])
        with mock.patch.object(pb, "ack_queued", lambda now, api=None: 0):
            pb.once(self.slack)
            calls = len(self.slack.calls)
            for name in (f"bump_{TS}", "bump_1700000000.000001"):
                (self.state / name).write_text("1", encoding="utf-8")
            self.assertEqual(pb.once(self.slack), {path.name: "same"})
        self.assertEqual(list(self.state.glob("bump_*")), [])
        self.assertEqual(len(self.slack.calls), calls)

    def test_closed_slot_a_gets_the_signed_name_line_in_place(self):
        path = self.plan(["done", "done"])
        self.assertEqual(self.run_step(path), "posted")
        self.assertTrue(self.st()["closed"])
        with mock.patch.object(pb, "thread_title", lambda ts, st, api=None: ("解码二轮", True)):
            self.assertEqual(self.run_step(path), "skip")
            self.assertEqual(self.run_step(path), "skip")
        self.assertEqual(len(self.slack.of("chat.postMessage")), 1)     # done at once: slot A only
        updates = self.slack.of("chat.update")
        self.assertEqual(len(updates), 1)
        self.assertIn("📌 解码二轮｜✅ 已签字", updates[0][1]["text"])

    def test_wake_and_delivery_errors_do_not_stop_the_update(self):
        path = self.plan(["doing", "todo"])
        self.run_step(path)
        (self.state / f"activity_{TS}.json").write_text(json.dumps({"at": self.now - 5000}), encoding="utf-8")
        woke = []

        def boom(*a, **k):
            woke.append(1)
            raise RuntimeError("wake failed")
        with mock.patch.object(pb, "wake_captain", boom), \
                mock.patch.object(captain_delivery, "tick", side_effect=RuntimeError("tick failed")):
            self.assertEqual(self.run_step(self.plan(["done", "doing"])), "updated")
        self.assertEqual(woke, [1])
        self.assertEqual(self.st()["verified"], 1)

    def test_time_budget_resumes_round_robin(self):
        names = [self.plan(["doing", "todo"], ts=f"179200000{i}.000100").name for i in range(3)]
        seen = []
        real = pb.step

        def slow(path, now, api):
            seen.append(path.name)
            if path.name == names[0]:
                time.sleep(0.2)                         # one thread's Slack call is slow
            return real(path, now, api)
        with mock.patch.object(pb, "ack_queued", lambda now, api=None: 0), \
                mock.patch.object(pb, "step", slow), mock.patch.object(pb, "BUDGET", 0.1):
            self.assertEqual(list(pb.once(self.slack)), [names[0]])     # budget used up by the slow one
            self.assertEqual(pb._RESUME[0], names[1])
            self.assertEqual(list(pb.once(self.slack))[:2], names[1:])  # the others go first next pass
        self.assertEqual(seen[:3], names)


class SideLanes(Base):
    UID = "UBOT"

    def offer(self, ts, n, start=0):
        path = ac._side_path(self.UID, ts)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        for i in range(start, start + n):
            mid = f"{ts.split('.')[0]}.{i + 1:06d}"
            data[mid] = {"msg": mid, "text": f"问题 {i}", "sender_id": "UHUMAN", "channel": "C0000001",
                         "thread": ts, "receiver_id": self.UID, "status": "pending", "at": time.time()}
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def statuses(self, ts):
        data = json.loads(ac._side_path(self.UID, ts).read_text(encoding="utf-8"))
        return sorted(rec["status"] for rec in data.values())

    def fake_worker(self):
        self.lock, self.release = threading.Lock(), threading.Event()
        self.together = threading.Barrier(16)           # passes only with 16 workers inside at once
        self.inside, self.peak, self.delivered, self.broken = 0, 0, [], []

        def deliver(tok_file, token, item):
            with self.lock:
                self.inside += 1
                self.peak = max(self.peak, self.inside)
                self.delivered.append(item["msg"])
            try:
                if len(self.delivered) <= 16:
                    self.together.wait(timeout=20)
            except threading.BrokenBarrierError:
                self.broken.append(item["msg"])
            self.release.wait(timeout=20)
            with self.lock:
                self.inside -= 1
            ac.finish_side(item, "done")
        p = mock.patch.object(ac, "deliver_side", deliver)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.release.set)

    def join(self):
        for w in list(pb._SIDE_WORKERS.get(self.UID, [])):
            w.join(timeout=20)

    def test_e_sixteen_in_flight_at_once_and_the_seventeenth_waits(self):
        t1, t2 = "1792000001.000100", "1792000002.000100"
        self.offer(t1, 9)
        self.offer(t2, 8)                               # 17 for one bot uid, over two threads
        self.fake_worker()
        self.assertEqual(pb.run_side(self.UID, t1, "cursor", "tok"), 9)
        self.assertEqual(pb.run_side(self.UID, t2, "cursor", "tok"), 7)
        deadline = time.time() + 20
        while self.together.n_waiting and time.time() < deadline:   # barrier released = 16 were inside together
            time.sleep(0.01)
        while self.peak < 16 and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.broken, [])
        self.assertEqual((self.peak, self.inside), (16, 16))
        self.assertEqual(self.statuses(t2).count("pending"), 1)     # the 17th waits
        self.assertEqual(pb.run_side(self.UID, t2, "cursor", "tok"), 0)
        self.assertEqual(len(self.delivered), 16)
        self.release.set()
        self.join()
        self.assertEqual(pb.run_side(self.UID, t2, "cursor", "tok"), 1)  # a slot is free: it runs now
        self.join()
        self.assertEqual(self.peak, 16)                 # never more than 16
        self.assertEqual(len(self.delivered), 17)
        self.assertEqual(len(set(self.delivered)), 17)  # each item taken by exactly one worker
        self.assertEqual(self.statuses(t1) + self.statuses(t2), ["done"] * 17)

    def test_worker_exception_marks_the_item_failed(self):
        ts = "1792000003.000100"
        self.offer(ts, 1)
        with mock.patch.object(ac, "deliver_side", side_effect=RuntimeError("model crashed")):
            self.assertEqual(pb.run_side(self.UID, ts, "cursor", "tok"), 1)
            self.join()
        self.assertEqual(self.statuses(ts), ["failed"])

    def test_waiting_item_is_served_after_its_turn_died(self):
        ts = "1792000004.000100"
        dead = subprocess.Popen(["true"])
        dead.wait()
        self.assertFalse(pb._pid_alive(dead.pid))
        (self.busy / f"{self.UID}_{ts}.json").write_text(json.dumps(
            {"pid": dead.pid, "msg": "1792000004.000050", "text": "长任务", "channel": "C0000001"}), encoding="utf-8")
        self.offer(ts, 2)
        self.fake_worker()
        self.release.set()
        self.together.abort()                           # not used here
        self.assertEqual(pb.ack_queued(time.time(), self.slack), 0)
        self.join()
        self.assertEqual(self.statuses(ts), ["done", "done"])
        self.assertEqual(self.slack.calls, [])          # dead turn: no thread scan, no new ack
        # the ingress-only unit never runs workers
        self.offer(ts, 1, start=2)
        self.assertEqual(pb.ack_queued(time.time(), self.slack, launch_workers=False), 0)
        self.assertEqual(self.statuses(ts), ["done", "done", "pending"])

    def test_pid_of_another_user_counts_as_alive(self):
        with mock.patch.object(pb.os, "kill", side_effect=PermissionError()):
            self.assertTrue(pb._pid_alive(1))
        with mock.patch.object(pb.os, "kill", side_effect=ProcessLookupError()):
            self.assertFalse(pb._pid_alive(1))


if __name__ == "__main__":
    unittest.main()

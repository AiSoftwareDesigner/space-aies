"""Hung CLI call kill, wake preemption, ack-is-not-a-reply, outage window from turn start."""
import json, subprocess, sys, threading, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import acp_common as ac
import missed_mentions as mm
import openab_watchdog as wd
from test_turn_ladder import fast


def test_hung_call_killed_turn_continues(monkeypatch, tmp_path):
    fast(monkeypatch, tmp_path, stall=60, cap=60)
    monkeypatch.setattr(ac, "CALL_IDLE_SEC", 1)
    turn = ac.Turn("none.token", {}).start()
    stop = threading.Event()
    threading.Thread(target=lambda: [turn.touch() for _ in iter(lambda: stop.wait(0.2), True)], daemon=True).start()
    t0 = time.time()
    rc, out, err, timed_out = ac.run_cli(["sleep", "30"], cwd="/tmp", env={}, turn=turn)
    took = time.time() - t0
    stop.set(); turn.stop()
    assert turn.hung and not turn.killed and not timed_out and took < 10


def test_busy_call_not_hung(monkeypatch, tmp_path):
    fast(monkeypatch, tmp_path, stall=60, cap=60)
    monkeypatch.setattr(ac, "CALL_IDLE_SEC", 1); monkeypatch.setattr(ac, "CALL_IDLE_CPU", 0.05)
    turn = ac.Turn("none.token", {}).start()
    rc, *_ = ac.run_cli(["timeout", "3", "sh", "-c", "while :; do :; done"], cwd="/tmp", env={}, turn=turn)
    turn.stop()
    assert not turn.hung and not turn.killed


def test_preempt_flag_stops_turn(monkeypatch, tmp_path):
    fast(monkeypatch, tmp_path, stall=60, cap=60)
    monkeypatch.setattr(ac, "BUSY_DIR", tmp_path / "busy")
    turn = ac.Turn("none.token", {"receiver_id": "UBOT", "thread_id": "1792000000.1"})
    turn.start()
    threading.Timer(0.5, lambda: ac.preempt_path(turn.busy_path).write_text("{}")).start()
    rc, out, err, timed_out = ac.run_cli(["sleep", "20"], cwd="/tmp", env={}, turn=turn)
    turn.stop()
    assert timed_out and turn.kill_reason == "preempt" and not ac.preempt_path(turn.busy_path).exists()


def test_ack_and_progress_are_not_replies():
    for t in [":cn: <@U1> 收到，当前这一轮完成后接着处理「x」；进度见下方进度条。",
              ":pushpin: 解码｜:white_check_mark: 已签字 :cn: 任务进度（Task 1） ▓▓▓▓░░ 60%（3/5 已核验）",
              ":mag_right: 已阅读：`a.md`", "⏳ 还在处理…（已 3 分钟）", "收到，已在处理上一条相同指令"]:
        assert not mm.real_reply(t), t
    assert mm.real_reply(":cn: 我是 Antigravity-think16。Task 1 辩论过程汇报如下：……")
    q = {"ts": "10.0", "user": "UH", "text": "<@UB> 汇报", "reactions": [{"name": "eyes", "users": ["UB"]}]}
    ack = {"ts": "11.0", "user": "UB", "text": ":cn: <@UH> 收到，当前这一轮完成后接着处理「汇报」；进度见下方进度条。"}
    assert not mm.answered(q, [q, ack], "UB")
    assert mm.find_missed({"1.0": [q, ack]}, "UB", {"UB"}, 0, 100)
    assert mm.answered(q, [q, ack, {"ts": "12", "user": "UB", "text": "Task 1 汇报：已完成三项，剩余两项……"}], "UB")


def test_outage_starts_at_running_turn(tmp_path):
    (tmp_path / "UB_1.0.json").write_text(json.dumps({"pid": 999999, "since": 1000.0}))
    assert wd.oldest_turn("UB", tmp_path) == 1000.0
    assert wd.outage_start({"last_ok": 2500.0, "turn_since": 1000.0}, 3000) == 1000.0
    assert wd.outage_start({"last_ok": 2500.0}, 3000) == 2500.0


def test_progress_preempts_wake(monkeypatch, tmp_path):
    import progress_bar as pb
    mk = tmp_path / "UB_1.0.json"; mk.write_text("{}")
    pb.preempt_wake(mk, {"wake": True}, {"user": "UH", "ts": "2.0"})
    assert (tmp_path / "UB_1.0.preempt").exists()

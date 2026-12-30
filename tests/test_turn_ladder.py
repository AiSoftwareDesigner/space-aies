"""Progress-aware ladder with shortened timers: stall 2 s, cap 8 s, tick 0.2 s."""
import subprocess, sys, threading, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import acp_common as ac


def fast(monkeypatch, tmp_path, stall=2, cap=8):
    monkeypatch.setattr(ac, "STALL_SEC", stall); monkeypatch.setattr(ac, "CAP_SEC", cap)
    monkeypatch.setattr(ac, "TICK_SEC", 0.2); monkeypatch.setattr(ac, "NOTE_1_SEC", 0)
    monkeypatch.setattr(ac, "PROGRESS_STATE", tmp_path / "progress")
    monkeypatch.setattr(ac, "activity_roots", lambda: [(tmp_path / "ws", 1)])
    (tmp_path / "ws").mkdir()
    posts = []
    monkeypatch.setattr(ac, "slack_api", lambda *a, **k: posts.append(a[1]) or {"ok": True, "ts": "9.9"})
    return posts


def run(turn, sec):
    proc = subprocess.Popen(["sleep", str(sec)], start_new_session=True)
    turn.proc = proc
    t0 = time.time(); proc.wait(); return time.time() - t0


def test_progressing_turn_survives_past_stall_window(monkeypatch, tmp_path):
    fast(monkeypatch, tmp_path)
    turn = ac.Turn("none.token", {}).start()
    stop = threading.Event()
    def worker():  # ACP chunks / file writes every 0.5 s
        while not stop.wait(0.5):
            turn.touch("acp"); (tmp_path / "ws" / "f").write_text(str(time.time()))
    threading.Thread(target=worker, daemon=True).start()
    took = run(turn, 5)              # 2.5x the stall window
    stop.set(); turn.stop()
    assert not turn.killed and took >= 4.9


def test_stalled_turn_killed(monkeypatch, tmp_path):
    fast(monkeypatch, tmp_path)
    turn = ac.Turn("none.token", {}).start()
    took = run(turn, 30)
    turn.stop()
    assert turn.killed and turn.kill_reason == "stall" and 1.8 <= took < 4


def test_file_activity_alone_keeps_alive_and_cap_still_applies(monkeypatch, tmp_path):
    fast(monkeypatch, tmp_path, stall=2, cap=4)
    turn = ac.Turn("none.token", {}).start()
    stop = threading.Event()
    def writer():
        while not stop.wait(0.5):
            (tmp_path / "ws" / "g").write_text(str(time.time()))
    threading.Thread(target=writer, daemon=True).start()
    took = run(turn, 30)
    stop.set(); turn.stop()
    assert turn.killed and turn.kill_reason == "cap" and 3.8 <= took < 6


def test_notice_is_one_message_edited_in_place(monkeypatch, tmp_path):
    posts = fast(monkeypatch, tmp_path, stall=3)
    monkeypatch.setattr(ac, "NOTE_EVERY_SEC", 0)
    monkeypatch.setattr(ac, "bot_token", lambda f: "tok")
    turn = ac.Turn("x", {"channel_id": "C1", "thread_ts": "1792000000.1"}).start()
    monkeypatch.setattr(turn, "channel", "C1"); monkeypatch.setattr(turn, "ts", "1792000000.1")
    for _ in range(4):
        turn.touch(); time.sleep(0.4)
    turn.started -= 120  # pretend 2 minutes passed so the text changes
    time.sleep(0.6)
    turn.stop()
    assert posts.count("chat.postMessage") == 1 and posts.count("chat.update") >= 1

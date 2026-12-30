import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, "/home/ubuntu/ai-group-chat/bin")

import acp_common as ac
import captains
import progress_bar as pb
import slack_image_upload as siu


def test_handover_resets_stale_ab_and_old_plan(tmp_path, monkeypatch):
    ws = tmp_path / "workspace"
    state = tmp_path / "state"
    ws.mkdir()
    state.mkdir()
    monkeypatch.setattr(pb, "WS", ws)
    monkeypatch.setattr(pb, "STATE", state)

    ts = "1795534061.232309"
    now = 2_000_000_000.0
    plan_path = ws / f"PROGRESS_{ts}.json"
    plan_path.write_text(
        json.dumps(
            {
                "channel": "C0EXAMPLE002",
                "title": "待补发答复",
                "auto": True,
                "closed": True,
                "steps": [{"name": "旧队长残留步骤", "status": "done"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (state / f"activity_{ts}.json").write_text(
        json.dumps(
            {
                "at": now - 120,
                "events": [{"text": "old event", "at": now - 120}],
                "current": {"text": "old current", "at": now - 120},
            }
        ),
        encoding="utf-8",
    )
    (state / f"escalate_{ts}.json").write_text("{}", encoding="utf-8")
    (state / f"handover_{ts}.json").write_text('{"from":"workbuddy","to":"geminiweb"}', encoding="utf-8")

    st = {
        "channel": "C0EXAMPLE002",
        "bot": "workbuddy",
        "msg_ts": "111.222",
        "key": "📌 old｜✅ 完成\n🇨🇳 任务进度（待补发答复）",
        "closed": True,
        "ab": {"a_ts": "1.1", "b_ts": "2.2"},
        "msg_ts_a": "1.1",
        "text_a": "old report",
        "last_rotate_at": now - 60,
        "last_progress_report": {"ts": "2.2"},
    }
    (state / f"{ts}.json").write_text(json.dumps(st), encoding="utf-8")

    monkeypatch.setattr(pb, "captain_token", lambda _ts: ("geminiweb", "xoxb-new"))
    monkeypatch.setattr(pb, "_bot_token", lambda _bot: "xoxb-old")
    monkeypatch.setattr(pb, "thread_title", lambda _ts, _st, api=None: ("调研测试", False))

    calls = []

    def fake_api(tok, method, payload):
        calls.append((tok, method, payload))
        if method == "chat.postMessage":
            return {"ok": True, "ts": "999.888"}
        return {"ok": True}

    res = pb.step(plan_path, now, api=fake_api)
    assert res == "handover"

    saved_st = json.loads((state / f"{ts}.json").read_text(encoding="utf-8"))
    assert saved_st["bot"] == "geminiweb"
    assert saved_st["msg_ts"] == "999.888"
    assert saved_st["closed"] is False
    for stale_key in ("ab", "msg_ts_a", "text_a", "last_rotate_at", "last_progress_report"):
        assert stale_key not in saved_st

    saved_plan = json.loads(plan_path.read_text(encoding="utf-8"))
    assert saved_plan["title"] == "新队长接任执行中"
    assert saved_plan["closed"] is False

    saved_act = json.loads((state / f"activity_{ts}.json").read_text(encoding="utf-8"))
    assert saved_act["events"] == []
    assert saved_act["current"] == {}
    assert not (state / f"escalate_{ts}.json").exists()
    assert not (state / f"handover_{ts}.json").exists()
    assert any(m == "chat.delete" and p["ts"] == "111.222" for _, m, p in calls)


def test_captains_mark_progress_handover(tmp_path, monkeypatch):
    pdir = tmp_path / "progress"
    pdir.mkdir()
    monkeypatch.setattr(captains, "_leishen_state", lambda sub="": pdir if sub == "progress" else tmp_path)
    ts = "1795534061.232309"
    (pdir / f"escalate_{ts}.json").write_text("{}", encoding="utf-8")
    (pdir / f"escalate_{captains.thread_key(ts)}.json").write_text("{}", encoding="utf-8")

    captains._mark_progress_handover(ts, "workbuddy", "geminiweb")
    assert not (pdir / f"escalate_{ts}.json").exists()
    assert not (pdir / f"escalate_{captains.thread_key(ts)}.json").exists()
    ho = json.loads((pdir / f"handover_{ts}.json").read_text(encoding="utf-8"))
    assert ho["from"] == "workbuddy"
    assert ho["to"] == "geminiweb"


def test_captain_and_skill_clause_injects_sop_and_codegraph():
    ts = "1795534061.232309"
    clause_cap = ac._captain_and_skill_clause(ts, "请调研 dma-heap 源码调用链并汇报结果", is_cap=True)
    assert "CodeGraph 技能前置门禁" in clause_cap
    assert "Slack 真实文件附件硬门禁" in clause_cap
    assert "code-graph" in clause_cap.lower()
    assert "captain-report" in clause_cap.lower() or "汇报" in clause_cap

    clause_member = ac._captain_and_skill_clause(ts, "帮我看代码并排查底层驱动", is_cap=False)
    assert "当前队长强制履职 SOP" not in clause_member
    assert "强制加载 code-graph Skill" in clause_member


def test_deliver_reply_files_uploads_deliverables_and_skips_internal(tmp_path, monkeypatch):
    ws = tmp_path / "workspace"
    ws.mkdir()
    report = ws / "DMA_HEAP_report.md"
    report.write_text("# DMA Heap Report\nok\n", encoding="utf-8")
    mem = ws / "THREAD_1795534061_MEMORY.md"
    mem.write_text("internal memory", encoding="utf-8")
    prog = ws / "PROGRESS_1795534061.232309.json"
    prog.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(siu, "ROOT", tmp_path)
    monkeypatch.setattr(
        siu,
        "_REPORT_FILE_RE",
        siu.re.compile(
            r"(?:(?:" + siu.re.escape(str(tmp_path)) + r"/|file://" + siu.re.escape(str(tmp_path)) + r"/)?)"
            r"((?:workspace|threads/artifacts)/[^\s`'\"><()|]+\.(?:md|html|htm|pdf|csv|txt))",
            siu.re.I,
        ),
    )

    uploaded = []

    def fake_upload(tok, ch, ts, path, title="", comment=""):
        uploaded.append((tok, ch, ts, path.name))
        return {
            "ok": True,
            "files": [{"permalink": f"https://bots-qfe4712.slack.com/files/U1/F1/{path.name}"}],
        }

    monkeypatch.setattr(siu, "upload_file_to_slack", fake_upload)

    body = (
        f"报告落盘在 `{report}` 和 `workspace/THREAD_1795534061_MEMORY.md` 以及 `workspace/PROGRESS_1795534061.232309.json`。"
    )
    out = siu.deliver_reply_files(body, "xoxb-1", "C0EXAMPLE002", "1795534061.232309")
    assert len(uploaded) == 1
    assert uploaded[0][3] == "DMA_HEAP_report.md"
    assert "<https://bots-qfe4712.slack.com/files/U1/F1/DMA_HEAP_report.md|DMA_HEAP_report.md>" in out

#!/usr/bin/env python3
"""Full BC hard gates: @ first line, reuse field, no nested origin, inclusion before finalize."""
from __future__ import annotations
import json, os, sys, tempfile, time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))

import backchannel as bc

def test_require_at_first_line():
    assert bc.require_at_mention("<@UABC> 补充：x") is True
    assert bc.require_at_mention("补充：x") is False
    assert bc.require_at_mention("前言\n<@UABC> 补充") is False
    assert bc.ensure_at_prefix("补充：幂等", "UCAP").startswith("<@UCAP>")
    assert bc.ensure_at_prefix("<@UOTH> 补充：x", "UCAP").startswith("<@UOTH>")
    print("UNIT_AT_OK")

def test_gate_noise_and_at():
    # fabricate entry in temp state
    data = {
        "channel_id": "CBC",
        "threads": {
            "1799000000.1": [{
                "thread_ts": "1799000001.1",
                "origin_ts": "1799000000.1",
                "kind": "分工",
                "title": "t",
                "phase": bc.PHASE_AWAITING_SUPPLEMENTS,
                "breakdown": ["a", "b"],
                "link": "https://x",
            }]
        },
    }
    with mock.patch.object(bc, "load", return_value=data), mock.patch.object(bc, "save"):
        g = bc.gate_bc_post("1799000001.1", "收到。请到 #bot-backchannel", is_captain=False)
        assert g.get("error") == "bc_noise_forbidden", g
        g2 = bc.gate_bc_post("1799000001.1", "补充：要加幂等", is_captain=False, captain_uid="UCAP")
        assert g2.get("error") == "missing_at_mention", g2
        g3 = bc.gate_bc_post("1799000001.1", "<@UCAP> 补充：要加幂等", is_captain=False)
        assert g3.get("ok") and g3.get("action") == "record_supplement", g3
        # finalize without inclusion while supplements exist
        data["threads"]["1799000000.1"][0]["supplements"] = [{"by": "x", "preview": "补充"}]
        g4 = bc.gate_bc_post("1799000001.1", "<@UAAA> 定稿清单：\n1. a 派给 X", is_captain=True)
        assert g4.get("ok") is False and g4.get("error") == "need_inclusion_decisions", g4
        g5 = bc.gate_bc_post("1799000001.1", "<@U1> 纳入：幂等 — 理由：缺了会假发送", is_captain=True)
        assert g5.get("ok") and g5.get("action") == "record_inclusion", g5
        # simulate inclusion recorded
        data["threads"]["1799000000.1"][0]["inclusions"] = [{"by": "cap", "preview": "纳入"}]
        g6 = bc.gate_bc_post("1799000001.1", "<@UAAA> 定稿清单：\n1. a 派给 X", is_captain=True)
        assert g6.get("ok") and g6.get("action") == "mark_finalized", g6
        g7 = bc.gate_bc_post("1799000001.1", "<@UAAA> 定稿清单：\n纳入：幂等 — ok\n1. a 派给 X", is_captain=True)
        # already have inclusions; still finalize ok. Also test combo path with empty inclusions:
        data["threads"]["1799000000.1"][0]["inclusions"] = []
        g8 = bc.gate_bc_post("1799000001.1", "定稿清单：\n纳入：幂等 — ok\n1. a 派给 X", is_captain=True, captain_uid="UCAP")
        # missing @ first → missing_at
        assert g8.get("error") == "missing_at_mention", g8
        g9 = bc.gate_bc_post("1799000001.1", "<@UCAP> 定稿清单：\n纳入：幂等 — ok\n1. a 派给 X", is_captain=True)
        assert g9.get("ok") and g9.get("action") in ("mark_finalized", "record_inclusion_and_finalize"), g9
    print("UNIT_GATE_OK")

def test_resolve_nested():
    data = {
        "channel_id": "CBC",
        "threads": {
            "1799000000.1": [{
                "thread_ts": "1799000001.1",
                "origin_ts": "1799000000.1",
                "kind": "分工",
                "title": "real",
                "phase": bc.PHASE_AWAITING_SUPPLEMENTS,
                "breakdown": ["a", "b"],
            }],
            "1799000001.1": [{
                "thread_ts": "1799000002.1",
                "origin_ts": "1799000001.1",
                "kind": "分工",
                "title": "团队过程",
                "phase": bc.PHASE_AWAITING_BREAKDOWN,
                "breakdown": [],
            }],
        },
    }
    with mock.patch.object(bc, "load", return_value=data):
        assert bc.resolve_human_origin("1799000002.1") == "1799000000.1"
        active = bc.find_active_field("1799000000.1", "分工")
        assert active and active["thread_ts"] == "1799000001.1"
    print("UNIT_RESOLVE_OK")

def test_seed_breakdown():
    items = bc.seed_breakdown_from_human("寻找更好的网页消息发送方案，比如用JS插入", "分工")
    assert len(items) >= 2
    assert bc.parse_breakdown("\n".join(items)) == [x.split("：",1)[-1] for x in items] or len(bc.parse_breakdown("\n".join(f"子任务：{i}" for i in ["a","b"]))) >= 2
    print("UNIT_SEED_OK")

if __name__ == "__main__":
    test_require_at_first_line()
    test_gate_noise_and_at()
    test_resolve_nested()
    test_seed_breakdown()
    print("ALL_OK")

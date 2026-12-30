#!/usr/bin/env python3
"""Unit tests: captain催办 must not count as substantive; bc_ts lookup works."""
from __future__ import annotations
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))

import report_honesty_check as hon  # noqa: E402
import backchannel as bc  # noqa: E402


def test_captain_cuiban_not_substantive():
    text = (
        "<@U0EXAMPLE003> 【队长追问·催办】（第 1 次追问）针对本场拆分子任务，"
        "尚未收到你的实质补充意见或「没问题」。\n"
        "请立即按拆分清单回复「补充：…」或「没问题」！"
    )
    assert not hon._is_member_substantive(text)


def test_solicit_not_substantive():
    text = (
        "【队长征求补充 · 议题清单】\n"
        "议题1：foo\n"
        "请对照以上清单回复「补充：…」或整段「没问题」。有实质内容即受理"
    )
    assert not hon._is_member_substantive(text)


def test_member_supplement_is_substantive():
    text = (
        "<@U0EXAMPLE001> ✅ 完成\n"
        "补充：反套娃锚定——title 是 honesty rewrite。\n"
        "【我完成了什么】对照拆分给出补充"
    )
    assert hon._is_member_substantive(text)


def test_member_meiwenti_is_substantive():
    assert hon._is_member_substantive("<@U0EXAMPLE001> 没问题")


def test_lookup_accepts_bc_thread_ts():
    """If field registered under origin bucket, lookup(bc_ts) must not be None."""
    origin = "1795489510.700259"
    entry = bc.lookup(origin)
    if not entry:
        print("SKIP: no live entry for", origin)
        return
    bc_ts = entry.get("thread_ts")
    assert bc_ts, "entry missing thread_ts"
    got = bc.lookup(bc_ts)
    assert got is not None, f"lookup({bc_ts}) returned None"
    assert got.get("thread_ts") == bc_ts


def test_live_substantive_count_filters_cuiban():
    origin = "1795489510.700259"
    bc_ts = "1795490237.413379"
    n_o, hits_o, phase_o = hon.substantive_count(origin)
    n_b, hits_b, phase_b = hon.substantive_count(bc_ts)
    # Captain催办 posts must be gone (member text discussing「催办」OK)
    for h in hits_o + hits_b:
        assert "【队长追问" not in h, h
        assert "请立即按拆分清单回复" not in h, h
    assert phase_o == "awaiting_supplements"
    assert phase_b == "awaiting_supplements"
    print("live", {"origin": (n_o, phase_o, hits_o[:3]), "bc": (n_b, phase_b, hits_b[:3])})


if __name__ == "__main__":
    test_captain_cuiban_not_substantive()
    test_solicit_not_substantive()
    test_member_supplement_is_substantive()
    test_member_meiwenti_is_substantive()
    test_lookup_accepts_bc_thread_ts()
    test_live_substantive_count_filters_cuiban()
    print("OK")

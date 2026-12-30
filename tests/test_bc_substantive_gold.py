#!/usr/bin/env python3
"""Gold samples: prefixed supplements must count; captain催办 / egress must not."""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))

import bc_substantive as bcs  # noqa: E402
import member_impairment as mi  # noqa: E402
import report_honesty_check as hon  # noqa: E402
import backchannel as bc  # noqa: E402


GOLD_OK = [
    "<@U0EXAMPLE001> 补充：解析入口归一必须落地",
    "<@U0EXAMPLE001> ✅ 完成 补充：带状态徽章仍算实质",
    "📌\n<@U0EXAMPLE001> 补充：首行图标后空行仍算",
    "*📌 小标题*\n\n<@U0EXAMPLE001> 补充：加粗小标题前缀仍算",
    "\n\n<@U0EXAMPLE001> 没问题",
    "🇨🇳\n<@U0EXAMPLE001> 补充：国旗前缀仍算",
]

GOLD_NO = [
    "<@U0EXAMPLE003> 【队长追问·催办】（第 1 次追问）尚未收到你的实质补充意见或「没问题」。\n请立即按拆分清单回复「补充：…」或「没问题」！",
    ":cn: 当前出口地区资格未通过（共享出口被 Google 限制）。已自动触发后台出口智能自愈切到可用美国节点，并在验证通过后解除账号冷却；请稍候数秒后重试。",
    "收到，正在处理「定稿清单」；进度见下方进度条。",
]


def test_gold_samples_count():
    for t in GOLD_OK:
        assert bcs.is_member_substantive(t), f"should count: {t!r}"
        assert mi.is_substantive(t), f"impairment should count: {t!r}"
        assert hon._is_member_substantive(t), f"honesty should count: {t!r}"
        assert bcs.looks_like_supplement_or_ok(t) or "没问题" in t, f"looks like supplement: {t!r}"


def test_gold_noise_rejected():
    for t in GOLD_NO:
        assert not bcs.is_member_substantive(t), f"should reject: {t!r}"
        assert not mi.is_substantive(t), f"impairment reject: {t!r}"
        assert not hon._is_member_substantive(t), f"honesty reject: {t!r}"


def test_gate_records_prefixed_supplement():
    raw = "*标题*\n\n<@U0EXAMPLE001> 补充：金样例入账"
    # gate needs a known entry — use synthetic path via looks_like only if no live entry
    assert bcs.looks_like_supplement_or_ok(raw)
    assert bcs.has_member_marker(raw)


def test_consecutive_fail_clears_after_substantive():
    """Window with historical 补充： must not keep accumulating failed pings."""
    now = time.time()
    member = "U0EXAMPLE003"
    captain = "U0EXAMPLE001"
    msgs = [
        {"ts": f"{now-400:.6f}", "user": captain, "text": f"<@{member}> 请对照清单回复补充：或没问题"},
        {"ts": f"{now-300:.6f}", "user": member, "text": f"<@{captain}> 补充：历史已交付四条未覆盖项"},
        {"ts": f"{now-200:.6f}", "user": captain, "text": f"<@{member}> 【队长追问·催办】请立即回复补充：或没问题"},
        {"ts": f"{now-100:.6f}", "user": captain, "text": f"<@{member}> 【队长追问·催办】第2次请回复补充："},
    ]
    # grace default 90s — age pings
    analysis = mi.analyze_member(msgs, member, now)
    assert analysis["substantive_ever"] is True
    # After substantive, later催办 without new reply still ages — but last_substantive clears older;
    # consecutive from end: last two pings have no reply AFTER them, so consec may be 2.
    # Critical: first ping must NOT remain as unrecoverable forever once substantive landed.
    assert analysis["substantive_ever"]
    # Simulate a reply after second催办
    msgs2 = msgs + [
        {"ts": f"{now-50:.6f}", "user": member, "text": "📌\n\n*小标题*\n<@U0EXAMPLE001> 补充：带前缀金样例再交"},
    ]
    a2 = mi.analyze_member(msgs2, member, now)
    assert a2["substantive_ever"] is True
    assert a2["consecutive_failed"] == 0, a2


def test_bc_gate_noise_vs_supplement():
    # Pure noise blocked when we can resolve — without entry, gate returns skipped
    g = bc.gate_bc_post("0.0", "收到。进度见下方", is_captain=False)
    # unknown thread → skipped ok
    assert g.get("ok") is True and g.get("skipped")


if __name__ == "__main__":
    test_gold_samples_count()
    test_gold_noise_rejected()
    test_gate_records_prefixed_supplement()
    test_consecutive_fail_clears_after_substantive()
    test_bc_gate_noise_vs_supplement()
    # Keep legacy honesty tests green for marker path
    from test_honesty_substantive_filter import (  # noqa: E402
        test_captain_cuiban_not_substantive,
        test_solicit_not_substantive,
        test_member_supplement_is_substantive,
        test_member_meiwenti_is_substantive,
    )
    test_captain_cuiban_not_substantive()
    test_solicit_not_substantive()
    test_member_supplement_is_substantive()
    test_member_meiwenti_is_substantive()
    print("OK gold+legacy")

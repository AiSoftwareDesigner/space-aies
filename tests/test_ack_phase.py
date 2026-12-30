#!/usr/bin/env python3
import sys
from pathlib import Path
from unittest import mock
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import acp_common as ac
import backchannel as bc

def run():
    ctx = {"sender_id": "UHUMAN", "thread_id": "1794750384.934579"}
    # awaiting_supplements with breakdown
    st = {"phase": bc.PHASE_AWAITING_SUPPLEMENTS, "n_break": 3, "n_sup": 1, "n_inc": 0, "link": "https://x"}
    with mock.patch.object(ac, "_team_ack_status", return_value=st):
        with mock.patch.object(ac, "thread_ts", return_value="1794750384.934579"):
            msg = ac.ack_text(ctx, "请你们团队帮我寻找更好的网页发送方案", captain=True)
    assert "下一步在协作串先拆" not in msg, msg
    assert "拆分已在协作串发出" in msg, msg
    print("ACK_SUPPLEMENTS_OK", msg[:80])

    st2 = {"phase": bc.PHASE_AWAITING_BREAKDOWN, "n_break": 0, "n_sup": 0, "n_inc": 0, "link": ""}
    with mock.patch.object(ac, "_team_ack_status", return_value=st2):
        with mock.patch.object(ac, "thread_ts", return_value="179999.1"):
            msg2 = ac.ack_text(ctx, "请你们团队解决", captain=True)
    assert "即时拆分" in msg2 or "开场同一调用" in msg2, msg2
    assert "下一步在协作串先拆" not in msg2
    print("ACK_BREAKDOWN_OK", msg2[:80])

    st3 = {"phase": bc.PHASE_FINALIZED, "n_break": 3, "n_sup": 2, "n_inc": 2, "link": "https://y"}
    with mock.patch.object(ac, "_team_ack_status", return_value=st3):
        with mock.patch.object(ac, "thread_ts", return_value="1794750384.934579"):
            msg3 = ac.ack_text(ctx, "你们团队再看一下", captain=True)
    assert "已定稿" in msg3, msg3
    print("ACK_FINAL_OK", msg3[:80])
    print("ALL_ACK_OK")

if __name__ == "__main__":
    run()

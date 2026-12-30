import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import acp_common as ac


def test_reply_is_not_rewritten_into_roster_pings():
    reply = "已核对，这轮只回报这一句。"
    os.environ["OPENAB_USER_TEXT"] = "确认找到问题之后帮我修改！请呼叫 @all @所有人 成员"
    ctx = {
        "thread_ts": "1794006069.390749",
        "receiver_id": "U0EXAMPLE004",
        "channel_id": "C0EXAMPLE002",
    }
    out = ac.deliver_captain_call(reply, ctx)
    assert out == reply
    assert "<@" not in out

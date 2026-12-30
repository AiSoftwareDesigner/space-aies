#!/usr/bin/env python3
"""Tests for listen_mode (all_hear_all vs captain_only), anti-overwrite anchors, and multi-dim retrospective stats."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import AioHTTPTestCase, unittest_run_loop

UI_DIR = Path(__file__).resolve().parents[1]
BIN_DIR = UI_DIR.parent / "bin"
for p in (str(UI_DIR), str(BIN_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import pools_helper  # noqa: E402
import server as ui_server  # noqa: E402
import solo_helper  # noqa: E402
import web_group_bus  # noqa: E402


class TestGroupHearAndRetro(AioHTTPTestCase):
    async def get_application(self):
        self._orig_real_home = os.environ.get("BOTS_REAL_HOME")
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        os.environ["BOTS_REAL_HOME"] = str(self.root)

        for d in (
            "state/debate",
            "state/progress",
            "state/captain_heartbeat",
            "state/thread_rosters",
            "workspace",
            "rules",
            "team/constitution",
            "team/skills",
            "bots/antigravity/state/app",
            "bots/claude/state",
            "bots/cursor/state",
        ):
            (self.root / d).mkdir(parents=True, exist_ok=True)

        bots_cfg = [
            {"name": "antigravity", "backend": "agy", "display": "Antigravity", "unit": "aigroupchat-agy", "bot_id": "UAGY"},
            {"name": "claude", "backend": "claude", "display": "Claude", "unit": "aigroupchat-claude", "bot_id": "UCLD"},
            {"name": "cursor", "backend": "cursor", "display": "Cursor", "unit": "aigroupchat-cursor", "bot_id": "UCUR"},
        ]
        (self.root / "bots.json").write_text(json.dumps(bots_cfg), encoding="utf-8")
        (self.root / "state/bot_ids.json").write_text(json.dumps({b["name"]: b["bot_id"] for b in bots_cfg}), encoding="utf-8")
        for b in bots_cfg:
            (self.root / f"bots/{b['name']}/config.json").write_text(json.dumps({"accounts": [{"name": "acct1", "enabled": True}]}), encoding="utf-8")
            (self.root / f"bots/{b['name']}/state/accounts-status.json").write_text(json.dumps({"accounts": {"acct1": {"status": "ok"}}}), encoding="utf-8")

        self.dist = self.root / "dist"
        self.dist.mkdir(exist_ok=True)
        (self.dist / "index.html").write_text("<html><body>MOCK_UI</body></html>", encoding="utf-8")
        self._fetch_patcher = mock.patch.object(pools_helper, "fetch_local_json", return_value=(False, {}))
        self._fetch_patcher.start()
        self.srv = ui_server.AiGroupChatUiApp(self.root, static_dir=self.dist, override_token="test-ui-pass-123456")
        return self.srv.build_app()

    async def tearDownAsync(self):
        self._fetch_patcher.stop()
        if self._orig_real_home is None:
            os.environ.pop("BOTS_REAL_HOME", None)
        else:
            os.environ["BOTS_REAL_HOME"] = self._orig_real_home
        self.tmpdir.cleanup()
        await super().tearDownAsync()

    @unittest_run_loop
    async def test_listen_mode_switch_and_casual_all_hear_all_with_anchors(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "全员订阅测试群",
            "members": ["antigravity", "claude", "cursor"],
            "captain": "antigravity",
            "mode": "casual",
            "listen_mode": "all_hear_all",
            "hear_max_rounds": 2,
            "preflight": False,
        })).json()
        self.assertTrue(cr["ok"])
        rid = cr["room"]["room_id"]
        self.assertEqual(cr["room"]["listen_mode"], "all_hear_all")
        self.assertEqual(cr["room"]["hear_max_rounds"], 2)

        # Toggle to captain_only and verify casual turn skips peer-hearing waves
        upd = await (await self.client.post(f"/api/group-chat/rooms/{rid}/settings", headers=hdr, json={
            "listen_mode": "captain_only",
            "hear_max_rounds": 3,
        })).json()
        self.assertEqual(upd["room"]["listen_mode"], "captain_only")
        self.assertEqual(upd["room"]["hear_max_rounds"], 3)

        seen_prompts: list[tuple[str, str]] = []

        async def _mock_chat(root, bot, acct, msg, *, project_id="", session_id="", cwd_override="", thread_ts=""):
            seen_prompts.append((bot, msg))
            if "仅被 @ 发言人可关闭" in msg:
                return {"ok": True, "reply": "接受 @antigravity：补齐超时边界\n不接受 @cursor：已有测试覆盖", "conversation_id": session_id}
            if "全员订阅" in msg:
                if bot == "antigravity":
                    return {"ok": True, "reply": "@claude 建议 @claude：请补充超时重试边界条件\n证据：`ui/server.py:1`", "conversation_id": session_id}
                if bot == "cursor":
                    return {"ok": True, "reply": "反驳 @claude：「接口已覆盖全部异常」；不赞同，因为未处理429；证据：`ui/server.py:2`", "conversation_id": session_id}
                return {"ok": True, "reply": "肯定 @antigravity：确认已完成核验", "conversation_id": session_id}
            if "卡座全员已收齐" in msg:
                return {"ok": True, "reply": "@all 卡座汇总完毕，结论已确认。", "conversation_id": session_id}
            return {"ok": True, "reply": "@human @antigravity 接口已覆盖全部异常，详情见 `ui/server.py:1`", "conversation_id": session_id}

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_mock_chat):
            r_cap = await (await self.client.post(f"/api/group-chat/rooms/{rid}/message", headers=hdr, json={
                "message": "@claude 请核查接口异常覆盖",
                "sync": True,
            })).json()
            self.assertTrue(r_cap["ok"])
            self.assertEqual(r_cap["result"]["listen_mode"], "captain_only")
            self.assertEqual(r_cap["result"]["hearing_waves"], [])

            # Switch back to all_hear_all and send @all message
            await self.client.post(f"/api/group-chat/rooms/{rid}/settings", headers=hdr, json={
                "listen_mode": "all_hear_all",
                "hear_max_rounds": 2,
            })
            seen_prompts.clear()
            r_all = await (await self.client.post(f"/api/group-chat/rooms/{rid}/message", headers=hdr, json={
                "message": "@all 请评估接口异常处理方案",
                "sync": True,
            })).json()
            self.assertTrue(r_all["ok"])
            self.assertEqual(r_all["result"]["listen_mode"], "all_hear_all")
            self.assertGreaterEqual(len(r_all["result"]["hearing_waves"]), 1)

        # Verify anti-overwrite anchors (root initiator + self Wave-0 reply) were pinned in hearing prompts
        hearing_prompts = [p for p in seen_prompts if "全员订阅 · 听后思考与主动@" in p[1]]
        self.assertTrue(hearing_prompts)
        for bot, hp in hearing_prompts:
            self.assertIn("原始议题 / 发起人原文锚点", hp)
            self.assertIn("请评估接口异常处理方案", hp)
            self.assertIn("你自己的初始独立思考锚点（防覆盖底稿）", hp)

        # Verify retrospective stats captured from->to, thought_replies, and accept/reject counts
        retro_resp = await (await self.client.post(f"/api/group-chat/rooms/{rid}/retrospective", headers=hdr, json={
            "emit_message": True,
        })).json()
        self.assertTrue(retro_resp["ok"])
        sc = retro_resp["scorecard"]
        self.assertGreater(sc["antigravity"]["peer_interactions_sent"].get("claude", 0), 0)
        self.assertGreater(sc["cursor"]["peer_interactions_sent"].get("claude", 0), 0)
        self.assertGreater(sc["antigravity"]["adoption_stats"]["as_proposer"]["accepted"], 0)
        self.assertGreater(sc["cursor"]["adoption_stats"]["as_proposer"]["rejected"], 0)
        self.assertGreater(sc["claude"]["adoption_stats"]["as_target"]["accepted_fixes"], 0)
        self.assertGreater(sc["claude"]["adoption_stats"]["as_target"]["rejected_fixes"], 0)
        self.assertTrue(retro_resp["interaction_matrix"])

    @unittest_run_loop
    async def test_debate_and_collab_retrospective_breakdown(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "辩论多维统计验证",
            "members": ["antigravity", "claude", "cursor"],
            "captain": "antigravity",
            "mode": "debate",
            "depth_level": "low",
            "listen_mode": "all_hear_all",
            "preflight": False,
        })).json()
        rid = cr["room"]["room_id"]

        seen_debate_prompts: list[tuple[str, str]] = []

        async def _mock_debate(root, bot, acct, msg, *, project_id="", session_id="", cwd_override="", thread_ts=""):
            seen_debate_prompts.append((session_id, msg))
            if "先拆成至少 2 个独立" in msg:
                return {"ok": True, "reply": "议题：内存布局检查\n议题：并发锁检查", "conversation_id": session_id}
            if "卡座征求补充" in msg:
                if bot == "claude":
                    return {"ok": True, "reply": "补充：异常恢复路径核验", "conversation_id": session_id}
                return {"ok": True, "reply": "补充：纯风格格式调整", "conversation_id": session_id}
            if "成员补充如下" in msg:
                return {"ok": True, "reply": "纳入：异常恢复路径核验\n不纳入：纯风格格式调整｜理由：非主矛盾细节", "conversation_id": session_id}
            if "私下独立理解" in msg:
                return {"ok": True, "reply": f"理解：{bot} 自己的独立思考锚点", "conversation_id": session_id}
            if "队长点名第" in msg:
                return {"ok": True, "reply": "观点：采用分段锁保护状态\n核心句子：分段锁不会产生死锁。证据：`ui/server.py:10`", "conversation_id": session_id}
            if "全群看帖跟贴" in msg:
                if bot == "claude":
                    return {"ok": True, "reply": "反驳 @antigravity：「分段锁不会产生死锁」；不赞同，因为跨段加锁顺序未固定；证据：`ui/server.py:20`", "conversation_id": session_id}
                return {"ok": True, "reply": "没问题\n否定穷尽说明：已核验加锁顺序固定，证据：`ui/server.py:10`", "conversation_id": session_id}
            if "听审" in msg or "全员听取成员补充" in msg:
                return {"ok": True, "reply": f"肯定 @claude：同意补充核验，证据：`ui/server.py:20`", "conversation_id": session_id}
            if "仅发言人可关闭反驳" in msg:
                return {"ok": True, "reply": "接受 @claude：已明确按序号加锁避免死锁", "conversation_id": session_id}
            if "结案签字门禁" in msg:
                return {"ok": True, "reply": "@antigravity ✅ 签字\n核验：`ui/server.py:10`", "conversation_id": session_id}
            if "专用任务汇报群" in msg or "最终汇总汇报与最终结论" in msg:
                return {"ok": True, "reply": "最终结论：分段锁与异常恢复路径已完成交叉验证，同意合入。依据：`ui/server.py:10`", "conversation_id": session_id}
            if "请本人反省与经验认可" in msg:
                return {
                    "ok": True,
                    "reply": (
                        f"1. 问题反省与认可：认可自身问题｜{bot} 自省并认领本场暴露的证据引用/空赞不足，后续立即改进\n"
                        f"2. 经验总结认可：认可经验总结｜确认写入 eval-{bot}/SKILL.md 并严格遵守\n"
                        "3. 复盘签字：@antigravity ✅ 已反省并认可经验总结"
                    ),
                    "conversation_id": session_id,
                }
            return {"ok": True, "reply": "@all 裁决通过。", "conversation_id": session_id}

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_mock_debate):
            res = await (await self.client.post(f"/api/group-chat/rooms/{rid}/orchestrate", headers=hdr, json={
                "task": "审计并发锁与异常恢复",
                "mode": "debate",
                "sync": True,
            })).json()
            self.assertTrue(res["ok"])
            sc = res["result"]["scorecard"]

            # Verify dedicated topic sub-rooms (sub_*), report sub-room (rpt_*), and retro sub-room (ret_*)
            self.assertEqual(res["result"].get("host_captain"), "antigravity")
            ret_rid = res["result"].get("retro_room_id", "")
            rpt_rid = res["result"].get("report_room_id", "")
            topic_subs = res["result"].get("topic_subrooms") or {}
            self.assertTrue(ret_rid.startswith("ret_"))
            self.assertTrue(rpt_rid.startswith("rpt_"))
            self.assertGreaterEqual(len(topic_subs), 2)
            self.assertTrue(any(sid.startswith("sub_") and "跨 Session 共享记忆摘要" in pm for sid, pm in seen_debate_prompts))
            self.assertTrue(any(sid.startswith("rpt_") and "专用任务汇报群" in pm for sid, pm in seen_debate_prompts))
            for s_rid in topic_subs.values():
                self.assertTrue(str(s_rid).startswith("sub_"))
                sub_det = await (await self.client.get(f"/api/group-chat/rooms/{s_rid}", headers=hdr)).json()
                self.assertEqual(sub_det["room"]["kind"], "sub")
                self.assertEqual(sub_det["room"]["project_id"], cr["room"]["project_id"])
                self.assertEqual(sub_det["room"]["status"], "done")
            rpt_det = await (await self.client.get(f"/api/group-chat/rooms/{rpt_rid}", headers=hdr)).json()
            self.assertEqual(rpt_det["room"]["kind"], "report")
            self.assertEqual(rpt_det["room"]["status"], "done")
            self.assertTrue(any(m["msg_kind"] == "final_report" for m in rpt_det["messages"]))

            proj_ctx = await (await self.client.get(f"/api/group-chat/projects/{cr['room']['project_id']}/context", headers=hdr)).json()
            self.assertTrue(proj_ctx["ok"])
            self.assertEqual(proj_ctx["project_context"]["report_room_id"], rpt_rid)
            self.assertTrue(proj_ctx["project_context"]["topic_outcomes"])

            self.assertGreater(res["result"].get("final_report_seq", 0), 0)
            self.assertIn("最终结论", res["result"].get("final_report", ""))
            detail_d = await (await self.client.get(f"/api/group-chat/rooms/{rid}", headers=hdr)).json()
            self.assertEqual(detail_d.get("report_room_id"), rpt_rid)
            kinds_d = [m["msg_kind"] for m in detail_d["messages"]]
            self.assertIn("final_report", kinds_d)
            self.assertIn("subroom_spawn", kinds_d)
            self.assertIn("topic_digest", kinds_d)
            self.assertIn("retrospective", kinds_d)
            self.assertGreater(kinds_d.index("final_report"), kinds_d.index("signoff"))
            self.assertGreater(kinds_d.index("retrospective"), kinds_d.index("final_report"))
            retro_msg_d = [m for m in detail_d["messages"] if m["msg_kind"] == "retrospective"][-1]
            self.assertEqual(retro_msg_d["sender_bot"], "antigravity")
            self.assertIn("队长 `antigravity` 主持并负责", retro_msg_d["text"])
            self.assertIn("对谁的议题/发言做出回应统计表", retro_msg_d["text"])
            self.assertIn("团队成员对每位成员发言的互评明细（谁 → 对谁）", retro_msg_d["text"])
            self.assertIn("| 发言成员 | 面向对象 | 总回复 | 肯定 | 否定/反驳 | 建议 |", retro_msg_d["text"])
            self.assertEqual(res["result"]["reflection_summary"]["acknowledged_count"], 3)
            self.assertEqual(res["result"]["reflection_summary"]["endorsed_count"], 3)
            self.assertTrue(res["result"].get("topic_response_matrix"))

            # Verify dedicated retro sub-room contents
            ret_detail = await (await self.client.get(f"/api/group-chat/rooms/{ret_rid}", headers=hdr)).json()
            self.assertEqual(ret_detail["room"]["kind"], "retro")
            self.assertEqual(ret_detail["room"]["parent_id"], rid)
            ret_kinds = [m["msg_kind"] for m in ret_detail["messages"]]
            self.assertIn("retro_host", ret_kinds)
            self.assertIn("retro_reflection", ret_kinds)
            self.assertIn("retrospective", ret_kinds)
            self.assertEqual(ret_detail["retrospective"]["host_captain"], "antigravity")
            self.assertEqual(ret_detail["retrospective"]["retro_room_id"], ret_rid)

            # Verify topic supplement accepted vs rejected counts
            self.assertEqual(sc["claude"]["supplements"]["topic_proposed"], 1)
            self.assertEqual(sc["claude"]["supplements"]["topic_accepted"], 1)
            self.assertEqual(sc["claude"]["supplements"]["topic_rejected"], 0)
            self.assertEqual(sc["cursor"]["supplements"]["topic_proposed"], 1)
            self.assertEqual(sc["cursor"]["supplements"]["topic_rejected"], 1)

            # Verify peer reflection + acceptance stats + conference reflection acks
            self.assertGreater(sc["claude"]["thought_replies"]["rebut"], 0)
            self.assertGreater(sc["claude"]["adoption_stats"]["as_proposer"]["accepted"], 0)
            self.assertGreater(sc["antigravity"]["adoption_stats"]["as_target"]["accepted_fixes"], 0)
            self.assertGreater(sc["claude"]["peer_interactions_sent"].get("antigravity", 0), 0)
            self.assertEqual(sc["claude"]["reflection_status"], "acknowledged")
            self.assertEqual(sc["claude"]["endorsement_status"], "endorsed")

        # Verify collab mode also executes owner closing (accept/reject) and records task supplements
        cr2 = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "分工闭环统计验证",
            "members": ["antigravity", "claude"],
            "captain": "antigravity",
            "mode": "collab",
            "depth_level": "low",
            "listen_mode": "all_hear_all",
            "preflight": False,
        })).json()
        rid2 = cr2["room"]["room_id"]

        async def _mock_collab(root, bot, acct, msg, *, project_id="", session_id="", cwd_override="", thread_ts=""):
            if "先拆成至少 2 个独立" in msg:
                return {"ok": True, "reply": "子任务：梳理路由\n子任务：补充测试", "conversation_id": session_id}
            if "卡座征求补充" in msg:
                return {"ok": True, "reply": "补充：回归冒烟检查", "conversation_id": session_id}
            if "成员补充如下" in msg:
                return {"ok": True, "reply": "纳入：回归冒烟检查", "conversation_id": session_id}
            if "团队分工 · 子任务" in msg:
                return {"ok": True, "reply": "成果：已完成路由梳理。关键路径：`ui/server.py:50`", "conversation_id": session_id}
            if "议题式成果审核" in msg:
                return {"ok": True, "reply": f"审核 @{'claude' if bot == 'antigravity' else 'antigravity'}：「已完成路由梳理」；有问题，因为缺少错误码断言；证据：`ui/server.py:55`", "conversation_id": session_id}
            if "仅被 @ 发言人可关闭" in msg:
                return {"ok": True, "reply": f"接受 @{'claude' if bot == 'antigravity' else 'antigravity'}：已补齐错误码断言", "conversation_id": session_id}
            if "结案签字门禁" in msg:
                return {"ok": True, "reply": "@antigravity ✅ 签字\n核验：`ui/server.py:50`", "conversation_id": session_id}
            if "专用任务汇报群" in msg or "最终汇总汇报与最终结论" in msg:
                return {"ok": True, "reply": "最终结论：分工路由与测试已全数落地。依据：`ui/server.py:50`", "conversation_id": session_id}
            if "请本人反省与经验认可" in msg:
                return {
                    "ok": True,
                    "reply": (
                        f"1. 问题反省与认可：认可自身问题｜{bot} 确认补齐分工单测边界\n"
                        "2. 经验总结认可：认可经验总结｜确认写入个人 SKILL\n"
                        "3. 复盘签字：@antigravity ✅ 已反省并认可经验总结"
                    ),
                    "conversation_id": session_id,
                }
            return {"ok": True, "reply": "@all 本阶段通过。", "conversation_id": session_id}

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_mock_collab):
            res2 = await (await self.client.post(f"/api/group-chat/rooms/{rid2}/orchestrate", headers=hdr, json={
                "task": "分工审计后端",
                "mode": "collab",
                "sync": True,
            })).json()
            self.assertTrue(res2["ok"])
            self.assertTrue(res2["result"].get("retro_room_id", "").startswith("ret_"))
            self.assertGreater(res2["result"].get("final_report_seq", 0), 0)
            self.assertIn("最终结论", res2["result"].get("final_report", ""))
            sc2 = res2["result"]["scorecard"]
            self.assertEqual(sc2["claude"]["supplements"]["task_proposed"], 1)
            self.assertEqual(sc2["claude"]["supplements"]["task_accepted"], 1)
            self.assertGreater(sc2["claude"]["adoption_stats"]["as_proposer"]["accepted"], 0)
            self.assertEqual(sc2["claude"]["reflection_status"], "acknowledged")
            self.assertEqual(sc2["claude"]["endorsement_status"], "endorsed")

    @unittest_run_loop
    async def test_subroom_interactive_retrospective_and_rejection_tracking(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "子群复盘主群",
            "members": ["antigravity", "claude", "cursor"],
            "captain": "antigravity",
            "mode": "debate",
            "depth_level": "low",
            "preflight": False,
        })).json()
        rid = cr["room"]["room_id"]

        ngc = await (await self.client.post(f"/api/group-chat/rooms/{rid}/message", headers=hdr, json={
            "message": "/ngc @claude @cursor 子议题排查",
        })).json()
        sub_rid = ngc["ngc_created"]["room_id"]
        self.assertTrue(sub_rid.startswith("sub_"))

        web_group_bus.append_message(self.root, sub_rid, "antigravity", "主贴：议题1排查结论。证据：`ui/server.py:1`", msg_kind="debate_turn", topic_idx=1)
        web_group_bus.append_message(self.root, sub_rid, "claude", "反驳 @antigravity：「议题1排查结论」；不赞同，因为未验证边界；证据：`ui/server.py:2`", msg_kind="peer_rebuttal", topic_idx=1, at_targets=["antigravity"])
        web_group_bus.append_message(self.root, sub_rid, "cursor", "没问题", msg_kind="peer_rebuttal", topic_idx=1, at_targets=["antigravity"])

        async def _mock_reflect(root, bot, acct, msg, *, project_id="", session_id="", cwd_override="", thread_ts=""):
            if bot == "cursor":
                return {
                    "ok": True,
                    "reply": "1. 问题反省与认可：不认可自身问题｜我认为没有问题\n2. 经验总结认可：不认可经验总结｜不同意写进SKILL",
                    "conversation_id": session_id,
                }
            return {
                "ok": True,
                "reply": (
                    f"1. 问题反省与认可：认可自身问题｜{bot} 已深刻反省并列出改进项\n"
                    "2. 经验总结认可：认可经验总结｜同意遵守\n"
                    "3. 复盘签字：@antigravity ✅"
                ),
                "conversation_id": session_id,
            }

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_mock_reflect):
            retro = await (await self.client.post(f"/api/group-chat/rooms/{sub_rid}/retrospective", headers=hdr, json={
                "emit_message": True,
                "interactive": True,
                "create_subroom": True,
            })).json()

        self.assertTrue(retro["ok"])
        sub_ret_id = retro.get("retro_room_id", "")
        self.assertTrue(sub_ret_id.startswith("ret_"))
        self.assertEqual(retro["host_captain"], "antigravity")
        self.assertEqual(retro["scorecard"]["claude"]["reflection_status"], "acknowledged")
        self.assertEqual(retro["scorecard"]["claude"]["endorsement_status"], "endorsed")
        self.assertEqual(retro["scorecard"]["cursor"]["reflection_status"], "rejected")
        self.assertEqual(retro["scorecard"]["cursor"]["endorsement_status"], "rejected")
        self.assertIn("cursor", retro["reflection_summary"]["unacknowledged_bots"])
        self.assertIn("cursor", retro["reflection_summary"]["unendorsed_bots"])
        self.assertTrue(any(r["from"] == "claude" and r["to"] == "antigravity" for r in retro["topic_response_matrix"]))

        # Verify ret_ child sits directly under sub_rid
        sub_ret_detail = await (await self.client.get(f"/api/group-chat/rooms/{sub_ret_id}", headers=hdr)).json()
        self.assertEqual(sub_ret_detail["room"]["parent_id"], sub_rid)
        self.assertEqual(sub_ret_detail["room"]["kind"], "retro")

    @unittest_run_loop
    async def test_legacy_messages_pairwise_retrospective_fallback(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "历史无events表群聊复盘兼容",
            "members": ["antigravity", "claude", "cursor"],
            "captain": "antigravity",
            "mode": "debate",
            "depth_level": "low",
            "preflight": False,
        })).json()
        rid = cr["room"]["room_id"]
        web_group_bus.append_message(self.root, rid, "antigravity", "主贴：接口返回码应统一为 422。证据：`ui/server.py:1`", msg_kind="debate_turn")
        web_group_bus.append_message(self.root, rid, "claude", "否定 @antigravity：「应统一为 422」；不赞同，因为校验失败与鉴权失败混用；证据：`ui/server.py:2`", msg_kind="rebuttal", at_targets=["antigravity"])
        web_group_bus.append_message(self.root, rid, "cursor", "建议 @antigravity：补充错误码枚举表并肯定分场景区分；证据：`ui/server.py:3`", msg_kind="rebuttal", at_targets=["antigravity"])
        web_group_bus.append_message(self.root, rid, "antigravity", "接受 @claude：已按场景拆分 401/422；不接受 @cursor：保持轻量返回", msg_kind="debate_turn", at_targets=["claude", "cursor"])

        retro = await (await self.client.post(f"/api/group-chat/rooms/{rid}/retrospective", headers=hdr, json={
            "emit_message": True,
        })).json()
        self.assertTrue(retro["ok"])
        mat = {(r["from"], r["to"]): r for r in retro.get("interaction_matrix", [])}
        self.assertIn(("claude", "antigravity"), mat)
        self.assertGreater(mat[("claude", "antigravity")]["rebut"], 0)
        self.assertIn(("cursor", "antigravity"), mat)
        self.assertGreater(mat[("cursor", "antigravity")]["suggest"], 0)
        self.assertGreater(mat[("claude", "antigravity")]["accepted"], 0)
        self.assertGreater(mat[("cursor", "antigravity")]["rejected"], 0)

    @unittest_run_loop
    async def test_bypass_repair_subroom_persistence_and_collab_execution(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "旁路修理子群联动验证",
            "members": ["antigravity", "claude", "cursor"],
            "captain": "antigravity",
            "mode": "debate",
            "depth_level": "low",
            "preflight": False,
        })).json()
        rid = cr["room"]["room_id"]
        room = cr["room"]

        # Fail cursor 3/3 -> marked dead & spawns fast_repair sub-room prioritizing strongest model (antigravity) with NO multi-bot debate
        async def _dead_cursor(root, bot, acct, msg, **kwargs):
            return {"ok": False, "state": "error", "reply": "调用失败: Web 响应超时未完成 (timeout)", "detail": "Web 响应超时未完成 (timeout)"}

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_dead_cursor):
            for _ in range(3):
                ok, _, _ = await web_group_bus._invoke_member(self.root, room, "cursor", "请排查问题")
                self.assertFalse(ok)

        parent_det = await (await self.client.get(f"/api/group-chat/rooms/{rid}", headers=hdr)).json()
        repair_notices = [m for m in parent_det["messages"] if m["msg_kind"] == "repair_notice"]
        self.assertTrue(repair_notices)
        rep_vis = (repair_notices[-1].get("dual") or {}).get("human_visual") or {}
        self.assertEqual(rep_vis.get("kind"), "repair_link")
        rep_rid = rep_vis.get("repair_room_id", "")
        self.assertTrue(rep_rid.startswith("rep_"))
        self.assertEqual(rep_vis.get("mode"), "fast_repair")
        self.assertEqual(rep_vis.get("repair_captain"), "antigravity")
        self.assertEqual(rep_vis.get("members"), ["antigravity"])
        self.assertLessEqual(int(rep_vis.get("budget_sec") or 300), 300)
        self.assertNotIn("cursor", rep_vis.get("members", []))

        # Run fast single-captain repair workflow (single fix -> live probe -> final_report -> retro; ZERO peer-debate messages)
        async def _repair_exec(root, bot, acct, msg, *, project_id="", session_id="", cwd_override="", thread_ts="", **kwargs):
            if "极速单兵修复" in msg:
                self.assertEqual(bot, "antigravity")
                return {"ok": True, "reply": "成果：已重连清理超时卡顿会话，请求复测。证据：`ui/server.py:2`", "conversation_id": session_id}
            if "保活连通性检测" in msg and bot == "cursor":
                return {"ok": True, "reply": "OK", "conversation_id": session_id}
            return {"ok": True, "reply": "OK", "conversation_id": session_id}

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_repair_exec):
            rep_res = await (await self.client.post(f"/api/group-chat/rooms/{rep_rid}/repair", headers=hdr, json={
                "sync": True,
            })).json()

        self.assertTrue(rep_res["ok"])
        self.assertTrue(rep_res["result"]["recovered"])
        self.assertEqual(rep_res["result"]["mode"], "fast_repair")
        self.assertEqual(rep_res["result"]["repair_captain"], "antigravity")
        self.assertLessEqual(float(rep_res["result"]["elapsed_s"]), 300.0)

        # Verify rep_ room persists permanently, contains NO multi-bot chatter (peer_hearing/collab_audit), and finishes cleanly
        rep_det = await (await self.client.get(f"/api/group-chat/rooms/{rep_rid}", headers=hdr)).json()
        self.assertEqual(rep_det["room"]["kind"], "repair")
        self.assertEqual(rep_det["room"]["mode"], "fast_repair")
        self.assertEqual(rep_det["room"]["status"], "done")
        rep_kinds = [m["msg_kind"] for m in rep_det["messages"]]
        for expected_kind in ("repair_brief", "collab_work", "final_report", "retrospective"):
            self.assertIn(expected_kind, rep_kinds)
        for banned_chatter in ("peer_hearing", "collab_audit", "collab_closing"):
            self.assertNotIn(banned_chatter, rep_kinds)
        all_rooms = await (await self.client.get("/api/group-chat/rooms", headers=hdr)).json()
        self.assertIn(rep_rid, [r["room_id"] for r in all_rooms["rooms"]])

        # Also verify manual report consolidation endpoint (/report) enforces Leishen 4-part executive report format
        man_rpt = await (await self.client.post(f"/api/group-chat/rooms/{rid}/report", headers=hdr, json={
            "synthesize": False,
            "refresh": True,
        })).json()
        self.assertTrue(man_rpt["ok"])
        self.assertTrue(man_rpt["report_room_id"].startswith("rpt_"))
        for req_sec in ("1. 完成情况", "2. 要看的文件", "3. 总结", "4. 问题", "签字"):
            self.assertIn(req_sec, man_rpt["final_report"])

    @unittest_run_loop
    async def test_report_synthesis_preserves_final_topic_without_truncation(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "终局议题保留验证",
            "members": ["antigravity", "claude"],
            "captain": "antigravity",
            "mode": "debate",
            "depth_level": "low",
            "preflight": False,
        })).json()
        rid = cr["room"]["room_id"]
        web_group_bus.append_message(
            self.root, rid, "antigravity",
            "1. 议题1背景\n2. 议题2背景\n3. 议题3背景\n4. 议题4最终方案",
            msg_kind="finalized",
        )
        for tidx in (1, 2, 3):
            web_group_bus.append_message(
                self.root, rid, "claude",
                f"背景议题{tidx}长正文 " + ("填充文本" * 450),
                msg_kind="speaker_post", topic_idx=tidx,
            )
        web_group_bus.append_message(
            self.root, rid, "antigravity",
            "【最终治疗方案】瑞巴派特 / 替普瑞酮 / 半夏泻心汤 / 白及散 —— FINAL_TOKEN_XYZ",
            msg_kind="speaker_post", topic_idx=4,
        )
        captured_prompts = []

        async def _capture_synth(root, bot, acct, msg, **kwargs):
            captured_prompts.append(msg)
            return {
                "ok": True,
                "reply": "已完成：测试收口。\n\n1. 完成情况\n- ok\n\n2. 要看的文件\n- none\n\n3. 总结\n- 瑞巴派特 / 半夏泻心汤\n\n4. 问题\n- 无\n\n签字\n- antigravity | ✅ 签字",
                "conversation_id": "conv_cap",
            }

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_capture_synth):
            res = await (await self.client.post(f"/api/group-chat/rooms/{rid}/report", headers=hdr, json={
                "synthesize": True,
                "refresh": True,
            })).json()
        self.assertTrue(res["ok"])
        self.assertTrue(captured_prompts)
        self.assertIn("FINAL_TOKEN_XYZ", captured_prompts[0])
        self.assertIn("禁止元描述占位", captured_prompts[0])
        self.assertIn("汇报执笔授权", captured_prompts[0])
        self.assertNotIn("严禁越权以队长身份", captured_prompts[0])

        # Also verify debate-format chatter in report room is rejected and falls back cleanly without leaving failed stubs
        async def _bad_debate_reply(root, bot, acct, msg, **kwargs):
            return {"ok": True, "reply": "@workbuddy 我作为普通成员不代行队长定案，否定表 C1 成立。", "conversation_id": "conv_bad"}

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_bad_debate_reply):
            res_fb = await (await self.client.post(f"/api/group-chat/rooms/{rid}/report", headers=hdr, json={
                "synthesize": True,
                "refresh": True,
            })).json()
        self.assertTrue(res_fb["ok"])
        for req_sec in ("1. 完成情况", "2. 要看的文件", "3. 总结", "4. 问题", "签字"):
            self.assertIn(req_sec, res_fb["final_report"])
        self.assertIn("FINAL_TOKEN_XYZ", res_fb["final_report"])
        self.assertNotIn("不代行队长定案", res_fb["final_report"])

    @unittest_run_loop
    async def test_executive_solution_first_report_and_quality_gate(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "方案型汇报质量验证",
            "members": ["antigravity", "claude", "geminiweb"],
            "captain": "antigravity",
            "mode": "debate",
            "depth_level": "low",
            "preflight": False,
        })).json()
        rid = cr["room"]["room_id"]
        web_group_bus.append_message(
            self.root, rid, "antigravity",
            "1. 编排控制面选型\n2. GPU 生成骨干选型\n3. 质检闭环与落地方案",
            msg_kind="finalized",
        )
        # Seed rich multi-speaker content with protocol noise & `.json` path trap
        for tidx, (label, spec) in enumerate([
            ("编排架构", "控制面使用 short-drama 五文档 + SQLite DAG 队列，淘汰 ComfyDeploy（GPLv3）。依据 `workspace/group_projects/p1/PROJECT_CONTEXT.json`"),
            ("生成骨干", "推荐 48GB RTX 4090D 跑 Qwen-Image-Edit-2511 + Wan2.2 14B FP8 + MuseTalk 对口型，单镜 3-5s。"),
            ("质检与SLA", "A 轨 ffmpeg 硬门禁 + B 轨 VLM 抽检，OR 门 (R>1.5 OR billed_h>=7.5) 自动熔断。"),
        ], 1):
            web_group_bus.append_message(
                self.root, rid, "claude",
                f"收到 #10 肯定 @antigravity：\n@antigravity @geminiweb\n{label} 建议：{spec}" + (" 补充实测参数。" * 45),
                msg_kind="speaker_post", topic_idx=tidx,
            )
            web_group_bus.append_message(
                self.root, rid, "antigravity",
                f"[V] @claude @geminiweb 已完成 `{label}` 定案。\nTitle: 议题 {tidx} 裁决\n1. **最终采纳定案**：{spec}",
                msg_kind="captain_verdict", topic_idx=tidx, speaker_bot="claude",
            )
            web_group_bus.append_message(
                self.root, rid, "antigravity",
                f"[V] 已核销 geminiweb 在 `{label}` 的许可校验与红线补充。",
                msg_kind="captain_verdict", topic_idx=tidx, speaker_bot="geminiweb",
            )
        web_group_bus.append_message(
            self.root, rid, "antigravity",
            "@antigravity ✅ 签字\n核验：`ui/server.py:10`",
            msg_kind="signoff",
        )
        web_group_bus.append_message(
            self.root, rid, "claude",
            "@antigravity ✅ 签字\n核验：`ui/server.py:20`",
            msg_kind="signoff",
        )

        # 1) Deterministic synthesis (synthesize=False): solution-first + clean table + stripped chatter + no truncated .js
        res_det = await (await self.client.post(f"/api/group-chat/rooms/{rid}/report", headers=hdr, json={
            "synthesize": False,
            "refresh": True,
        })).json()
        self.assertTrue(res_det["ok"])
        rep_txt = res_det["final_report"]
        self.assertIn("# 📋 最终结论与完整解决方案", rep_txt)
        self.assertIn("## 📊 二、各课题定案决策速览表", rep_txt)
        self.assertIn("## 📎 交付核验与协作审计附注", rep_txt)
        # Solution sections MUST appear BEFORE audit appendix
        self.assertLess(rep_txt.index("## 🎯 一、核心最终结论"), rep_txt.index("## 📎 交付核验与协作审计附注"))
        self.assertLess(rep_txt.index("## 📊 二、各课题定案决策速览表"), rep_txt.index("1. 完成情况"))
        # Clean stripped chatter and clean artifact paths
        self.assertNotIn("收到 #10", rep_txt)
        self.assertNotIn("[V] @claude", rep_txt)
        self.assertIn("FINAL_SOLUTION_", res_det["solution_file"])
        self.assertEqual(res_det["artifact_paths"][0], res_det["solution_file"])
        self.assertNotIn("PROJECT_CONTEXT.js", res_det["artifact_paths"])

        # Verify GET /report-file & ?download=1 work and exclude audit footer
        rf = await (await self.client.get(f"/api/group-chat/rooms/{res_det['report_room_id']}/report-file", headers=hdr)).json()
        self.assertTrue(rf["ok"])
        self.assertIn("# 📋 最终结论与完整解决方案", rf["content"])
        self.assertNotIn("交付核验与协作审计附注", rf["content"])
        dl_resp = await self.client.get(f"/api/group-chat/rooms/{res_det['report_room_id']}/report-file?download=1", headers=hdr)
        self.assertEqual(dl_resp.status, 200)
        self.assertIn("attachment; filename=", dl_resp.headers.get("Content-Disposition", ""))

        # 2) LLM synthesis quality gate: strips accidental [V] + bot scorecard tables; rejects raw debate chatter
        async def _synth_with_scorecard(root, bot, acct, msg, **kwargs):
            return {
                "ok": True,
                "reply": (
                    "[V] 已出报告\nTitle: 临时标题\n"
                    "已完成：推荐 48GB 4090D + 三层解耦管线（共 3 项定案）。\n\n"
                    "# 📋 最终结论与完整解决方案\n"
                    "## 🎯 一、核心最终结论（Executive Summary）\n"
                    "📌 **最终结论**：🟢 PASS 选用 Qwen-Image-Edit-2511 + Wan2.2-14B + MuseTalk。\n\n"
                    "| 环节 | 工具 | 取舍 |\n|---|---|---|\n| 编排 | SQLite DAG | 淘汰 ComfyDeploy |\n\n"
                    "📊 **议题/任务 × 每人发言总结与打分**\n"
                    "| 议题 | 成员 | 得分 |\n|---|---|---|\n| 1 | claude | +0.5 |\n\n"
                    "---\n\n## 📎 交付核验与协作审计附注\n"
                    "1. 完成情况\n- ok\n2. 要看的文件\n- a\n3. 总结\n最终结论：ok\n4. 问题\n- 无\n签字\n- antigravity | ✅ 签字"
                ),
                "conversation_id": "conv_rep",
            }

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_synth_with_scorecard):
            res_llm = await (await self.client.post(f"/api/group-chat/rooms/{rid}/report", headers=hdr, json={
                "synthesize": True,
                "refresh": True,
            })).json()
        self.assertTrue(res_llm["ok"])
        self.assertFalse(res_llm["final_report"].startswith("[V]"))
        self.assertNotIn("议题/任务 × 每人发言总结与打分", res_llm["final_report"])
        self.assertIn("Qwen-Image-Edit-2511", res_llm["final_report"])

    @unittest_run_loop
    async def test_report_ignores_placeholder_verdicts_and_rotates_past_broken_captain(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "赚美金",
            "members": ["chatgpt", "claude", "workbuddy"],
            "captain": "chatgpt",
            "mode": "debate",
            "depth_level": "low",
            "preflight": False,
        })).json()
        rid = cr["room"]["room_id"]
        pid = cr["room"]["project_id"]
        web_group_bus.append_message(
            self.root, rid, "human",
            "@chatgpt 我本金<=10美元想最快赚美金，怎么调研与落地？",
            msg_kind="human",
        )
        web_group_bus.append_message(
            self.root, rid, "chatgpt",
            "1. 快速变现渠道筛选与净额门槛\n2. 零预付风控红线与执行 SOP",
            msg_kind="finalized",
        )
        web_group_bus.append_message(
            self.root, rid, "claude",
            "@chatgpt @workbuddy 已逐行复核。\n一、接受 @workbuddy #920：\n## 推荐渠道对比表\n| 渠道 | 起付线 | 周期 | 结论 |\n|---|---|---|---|\n| Fiverr | $1 PayPal | 14天清算 | P0推荐 |\n| UHRS | $10 | 39天锁定 | 淘汰 |",
            msg_kind="speaker_post", topic_idx=1,
        )
        web_group_bus.append_message(
            self.root, rid, "workbuddy",
            "SOP 步骤：1. 先确认所在地区与本人实名 PayPal 账号；2. 优先开通 Fiverr 零成本接单，拒绝先充钱买号。",
            msg_kind="speaker_closing", topic_idx=2,
        )
        # Seed poisoned placeholder outcomes & failed captain + unsigned healthy claude + duplicate noisy rejections
        web_group_bus._sync_project_context(
            self.root, pid,
            topic_outcome=(1, {"title": "渠道筛选", "verdict": "已按讨论定案", "status": "done"}),
        )
        web_group_bus._sync_project_context(
            self.root, pid,
            topic_outcome=(2, {"title": "风控与SOP", "verdict": "已按讨论定案", "status": "done"}),
        )
        doc_p = web_group_bus._room_dir(self.root, pid) / "FILTER_CARD.md"
        doc_p.parent.mkdir(parents=True, exist_ok=True)
        doc_p.write_text("# 过滤卡\n1. 必须先核对本人实名 PayPal 与国家支持清单。\n", encoding="utf-8")
        with web_group_bus._db(self.root) as con:
            con.execute(
                "INSERT INTO interaction_events (room_id, msg_seq, from_bot, to_bot, category, quote_text, detail_text, resolution, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (rid, 952, "claude", "workbuddy", "rebut", "接受 @workbuddy #952 的 C2，撤回 #949 仅写 Ko-fi 的错误结论", "", "rejected", 1.0),
            )
            con.execute(
                "INSERT INTO interaction_events (room_id, msg_seq, from_bot, to_bot, category, quote_text, detail_text, resolution, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (rid, 953, "claude", "workbuddy", "rebut", "接受 @workbuddy #952 的 C2，撤回 #949 仅写 Ko-fi 的错误结论", "", "rejected", 2.0),
            )
        web_group_bus.append_message(
            self.root, rid, "chatgpt",
            "@chatgpt ✅ 签字\n核验：`ui/server.py:1`",
            msg_kind="signoff",
        )
        web_group_bus.append_message(
            self.root, rid, "chatgpt",
            "[调用失败] Your access token could not be refreshed. Please log out and sign in again.",
            msg_kind="system",
        )

        # 1) Deterministic fallback strips "已按讨论定案", dedups rejected lines, removes @bot/#seq debris, and extracts Fiverr/PayPal
        res_det = await (await self.client.post(f"/api/group-chat/rooms/{rid}/report", headers=hdr, json={
            "synthesize": False,
            "refresh": True,
        })).json()
        self.assertTrue(res_det["ok"])
        det_txt = res_det["final_report"]
        self.assertNotIn("已按讨论定案", det_txt)
        self.assertNotIn("@workbuddy", det_txt)
        self.assertNotIn("#952", det_txt)
        self.assertIn("Fiverr", det_txt)
        self.assertIn("PayPal", det_txt)
        self.assertEqual(det_txt.count("仅写 Ko-fi 的错误结论"), 1)

        # 2) Captain token expired -> unsigned healthy `claude` MUST be called to synthesize instead of giving up!
        called_bots = []

        async def _mock_claude_synth(root, bot, acct, msg, **kwargs):
            called_bots.append(bot)
            return {
                "ok": True,
                "reply": (
                    "已完成：本金 <=$10 时以 Fiverr/Gumroad 零成本数字技能接单最快，淘汰 39 天锁定的 UHRS。\n\n"
                    "# 📋 最终结论与完整解决方案\n"
                    "## 🎯 一、核心最终结论（Executive Summary）\n"
                    "📌 **最终结论**：🟢 PASS 优先开通 Fiverr（$1 PayPal 提现）+ Gumroad，严格避开 39 天锁定的 UHRS 与充值刷单。\n\n"
                    "## 📊 二、核心方案对比与选型决策矩阵\n"
                    "| 渠道 | 资金门槛 | 清算周期 | 决策 |\n|---|---|---|---|\n| Fiverr | $0 | 14天 | 推荐 |\n\n"
                    "## 🏗️ 三、完整可落地方案与技术/业务细则\n1. 先核对实名 PayPal；2. 注册零预付平台。\n\n"
                    "## 🚀 四、可执行落地行动清单与待核验边界\n- P0：完成 7 项前置自核。\n\n"
                    "## ⚖️ 五、已否定 / 淘汰路径\n- 淘汰 39 天锁定的 UHRS 与先充钱路径。\n\n"
                    "---\n\n## 📎 交付核验与协作审计附注\n"
                    "1. 完成情况\n- ok\n2. 要看的文件\n- `FILTER_CARD.md`\n3. 总结\n最终结论：推荐零预付渠道。\n4. 问题\n- 无\n签字\n- claude | ✅ 签字"
                ),
                "conversation_id": "conv_claude_ok",
            }

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_mock_claude_synth):
            res_llm = await (await self.client.post(f"/api/group-chat/rooms/{rid}/report", headers=hdr, json={
                "synthesize": True,
                "refresh": True,
            })).json()
        self.assertTrue(res_llm["ok"])
        self.assertEqual(called_bots, ["claude"])
        self.assertIn("Fiverr", res_llm["final_report"])
        self.assertNotIn("已按讨论定案", res_llm["final_report"])


    @unittest_run_loop
    async def test_at_enforcement_glued_mentions_and_restart_recovery(self):
        import asyncio
        import sqlite3
        import time

        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "定向AT与断点续跑验证",
            "members": ["antigravity", "claude", "cursor"],
            "captain": "antigravity",
            "mode": "debate",
            "depth_level": "low",
            "listen_mode": "all_hear_all",
            "preflight": False,
        })).json()
        rid = cr["room"]["room_id"]
        room = cr["room"]

        # 1. _parse_at_targets handles glued CJK mentions, ignores SSH/email strings, and strips sender self-@
        parsed_glued = web_group_bus._parse_at_targets(
            self.root,
            "ssh ubuntu@100.64.0.11 肯定@claude对照，并且建议@cursor",
            room["members"],
        )
        self.assertEqual(parsed_glued, ["claude", "cursor"])
        self.assertNotIn("100.64.0.11", parsed_glued)

        msg_self = web_group_bus.append_message(
            self.root, rid, "claude",
            "@claude 自称而已，其实对 @cursor 有疑问",
            msg_kind="peer_hearing",
        )
        self.assertEqual(msg_self["at_targets"], ["cursor"])

        # 2. _invoke_member(require_at=True) triggers 1-shot retry when bot omits @ or @s itself, preserving structure
        seen_calls = []

        async def _mock_retry_at(root, bot, acct, msg, **kwargs):
            seen_calls.append(msg)
            if "定向 @ 纠偏门禁" in msg:
                return {"ok": True, "reply": "@antigravity", "conversation_id": "c_retry"}
            return {"ok": True, "reply": "观点：采用结构化锁机制\n证据：`ui/server.py:12`", "conversation_id": "c_init"}

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_mock_retry_at):
            ok_r, m_r, _ = await web_group_bus._invoke_member(
                self.root, room, "claude", "请输出观点",
                msg_kind="speaker_post", at_targets=["antigravity"],
                require_at=True, at_hint="@antigravity",
            )
        self.assertTrue(ok_r)
        self.assertEqual(len(seen_calls), 2)
        self.assertTrue(m_r["text"].startswith("@antigravity\n"))
        self.assertIn("观点：采用结构化锁机制", m_r["text"])
        self.assertIn("ui/server.py:12", m_r["text"])

        # 3. CancelledError resets both root & running child subroom; recover_interrupted_rooms ignores old orphans and resumes recent ckpt idempotently
        sub_r = web_group_bus._ensure_topic_subroom(
            self.root, room, tidx=1, item_text="议题一", mode="debate",
            alive_members=room["members"], cap="antigravity", vice="claude",
        )
        sub_rid = sub_r["room_id"]
        # Seed pre-existing private_understanding in sub_rid so resume must skip re-asking those bots
        web_group_bus.append_message(self.root, sub_rid, "antigravity", "@claude 理解：队长已独立完成", msg_kind="private_understanding", topic_idx=1, at_targets=["claude"])
        web_group_bus.append_message(self.root, sub_rid, "claude", "@antigravity 理解：claude已独立完成", msg_kind="private_understanding", topic_idx=1, at_targets=["antigravity"])
        web_group_bus.append_message(self.root, sub_rid, "cursor", "@antigravity 理解：cursor已独立完成", msg_kind="private_understanding", topic_idx=1, at_targets=["antigravity"])
        # Mark antigravity already finished with captain_verdict for tidx=1
        web_group_bus.append_message(self.root, sub_rid, "antigravity", "@all 议题1 antigravity部分已定案", msg_kind="captain_verdict", topic_idx=1, speaker_bot="antigravity", at_targets=["all"])

        ckpt = {
            "task_text": "联合测试续跑",
            "mode": "debate",
            "phase": "debate_speaker",
            "finalized_items": ["议题一"],
            "topic_subrooms": {"1": sub_rid},
            "completed_topics": [],
        }
        with web_group_bus._db(self.root) as con:
            con.execute(
                "UPDATE rooms SET status='running', phase='debate_speaker', progress_json=? WHERE room_id=?",
                (json.dumps({"phase": "debate_speaker", "checkpoint": ckpt, "updated_at": time.time()}), rid),
            )
        rec = web_group_bus.recover_interrupted_rooms(self.root, max_age_sec=3600.0)
        self.assertIn(rid, rec["cleared_running"])
        self.assertIn(sub_rid, rec["cleared_running"])
        self.assertEqual(rec["resume_room_ids"], [rid])

        sub_det_after_rec = await (await self.client.get(f"/api/group-chat/rooms/{sub_rid}", headers=hdr)).json()
        self.assertEqual(sub_det_after_rec["room"]["status"], "idle")
        self.assertEqual(web_group_bus.resolve_resume_root_room(self.root, sub_rid), rid)

        # Execute resume via human "请你继续团队的工作"
        resume_calls = []

        async def _mock_resume(root, bot, acct, msg, **kwargs):
            resume_calls.append((bot, kwargs.get("session_id", ""), msg[:120]))
            if "私下独立理解" in msg:
                raise AssertionError("already completed private_understanding must be skipped on resume!")
            if "队长点名第 1 位发言" in msg:
                raise AssertionError("speaker antigravity already has captain_verdict and must be skipped!")
            if "队长点名第" in msg:
                return {"ok": True, "reply": "@all 观点：续跑发言完成，证据：`ui/server.py:1`", "conversation_id": "sp_res"}
            if "结案签字" in msg:
                return {"ok": True, "reply": "@antigravity ✅ 签字\n核验：`ui/server.py:1`", "conversation_id": "sg_res"}
            if "专用任务汇报群" in msg or "最终汇总汇报" in msg:
                return {"ok": True, "reply": "已完成：续跑闭环完成。", "conversation_id": "rp_res"}
            if "请本人反省" in msg:
                return {"ok": True, "reply": "1. 问题反省与认可：认可自身问题｜ok\n2. 经验总结认可：认可经验总结｜ok\n3. 复盘签字：@antigravity ✅", "conversation_id": "rt_res"}
            return {"ok": True, "reply": "@all 肯定 @claude：同意续跑。", "conversation_id": "ok_res"}

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_mock_resume):
            r_cont = await (await self.client.post(f"/api/group-chat/rooms/{rid}/message", headers=hdr, json={
                "message": "@antigravity 请你继续团队的工作",
                "sync": True,
            })).json()
        self.assertTrue(r_cont["ok"])
        self.assertEqual(r_cont["result"]["kind"], "orchestrate_resume")
        self.assertFalse(any("私下独立理解" in c[2] for c in resume_calls))

    @unittest_run_loop
    async def test_report_preserves_honest_audit_and_artifact_endpoint(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "诚实审计与可直开产物验证",
            "members": ["claude", "geminiweb", "cursor"],
            "captain": "claude",
            "mode": "debate",
            "depth_level": "low",
            "preflight": False,
        })).json()
        rid = cr["room"]["room_id"]
        pid = cr["room"]["project_id"]

        # Mark cursor as dead with concrete failure reason, claude signed with file:line verify, geminiweb unsigned
        with web_group_bus._db(self.root) as con:
            con.execute(
                "UPDATE member_cursors SET status = 'dead', fail_strikes = 3, last_error = ? WHERE room_id = ? AND bot = ?",
                ("ERR_CONNECTION_CLOSED after 90s", rid, "cursor"),
            )
        web_group_bus.append_message(
            self.root, rid, "claude",
            "1. 内核内存页表边界核查与补丁交付",
            msg_kind="finalized",
        )
        web_group_bus.append_message(
            self.root, rid, "claude",
            "核查结论：修复 offset_page 计算边界，证据 `ui/server.py:12` 与 `pytest -q` (exit=0)。" + ("详细实证参数 " * 40),
            msg_kind="captain_verdict", topic_idx=1, speaker_bot="claude",
        )
        web_group_bus.append_message(
            self.root, rid, "claude",
            "@claude ✅ 签字\n核验：`bin/web_group_bus.py:5560` pytest passed exit=0",
            msg_kind="signoff",
        )
        extra_doc = web_group_bus._room_dir(self.root, pid) / "KERNEL_PATCH_NOTES.md"
        extra_doc.parent.mkdir(parents=True, exist_ok=True)
        extra_doc.write_text("# 内核补丁说明\n- 修复页表越界。\n", encoding="utf-8")

        async def _compressed_appendix_llm(root, bot, acct, msg, **kwargs):
            return {
                "ok": True,
                "reply": (
                    "已完成：内核页表边界修复方案定案（共 1 项课题已定案）。\n\n"
                    "# 📋 最终结论与完整解决方案\n"
                    "## 🎯 一、核心最终结论（Executive Summary）\n"
                    "📌 **最终结论**：🟡 WARN — 核心补丁已完成 (`KERNEL_PATCH_NOTES.md`)，cursor 席位失联未签字。\n\n"
                    "| 模块 | 状态 | 依据 |\n|---|---|---|\n| offset_page | 已定案 | bin/web_group_bus.py:5560 |\n\n"
                    "---\n\n## 📎 交付核验与协作审计附注\n"
                    "1. 完成情况\n- ok\n2. 要看的文件\n- a\n3. 总结\n最终结论：ok\n4. 问题\n- 无\n签字\n- claude | ✅ 签字"
                ),
                "conversation_id": "conv_honest",
            }

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_compressed_appendix_llm):
            res = await (await self.client.post(f"/api/group-chat/rooms/{rid}/report", headers=hdr, json={
                "synthesize": True,
                "refresh": True,
            })).json()
        self.assertTrue(res["ok"])
        rpt_rid = res["report_room_id"]
        rep_txt = res["final_report"]
        # Authoritative audit integrity must replace stub "- ok" / "- a" with real verbatim verification & dead disclosure
        self.assertIn("核验：`bin/web_group_bus.py:5560` pytest passed exit=0", rep_txt)
        self.assertIn("cursor | ❌ 未签字/缺席", rep_txt)
        self.assertIn("ERR_CONNECTION_CLOSED after 90s", rep_txt)
        self.assertIn("KERNEL_PATCH_NOTES.md", rep_txt)

        # Room detail exposes artifact_paths for direct clickable UI links
        det = await (await self.client.get(f"/api/group-chat/rooms/{rpt_rid}", headers=hdr)).json()
        self.assertTrue(det["ok"])
        self.assertTrue(any("KERNEL_PATCH_NOTES.md" in p for p in det.get("artifact_paths") or []))
        self.assertTrue(any("FINAL_SOLUTION_" in p for p in det.get("artifact_paths") or []))

        # Artifact preview, raw, download, and path traversal block
        extra_rel = next(p for p in det["artifact_paths"] if "KERNEL_PATCH_NOTES.md" in p)
        art_json = await (await self.client.get(
            f"/api/group-chat/rooms/{rpt_rid}/artifact?path={extra_rel}", headers=hdr
        )).json()
        self.assertTrue(art_json["ok"])
        self.assertEqual(art_json["kind"], "text")
        self.assertIn("内核补丁说明", art_json["content"])

        art_dl = await self.client.get(
            f"/api/group-chat/rooms/{rpt_rid}/artifact?path={extra_rel}&download=1", headers=hdr
        )
        self.assertEqual(art_dl.status, 200)
        self.assertIn("KERNEL_PATCH_NOTES.md", art_dl.headers.get("Content-Disposition", ""))

        for bad_p in ("../../etc/passwd", "../bots.json", "runtime/state/web_group_bus.sqlite"):
            bad_resp = await self.client.get(
                f"/api/group-chat/rooms/{rpt_rid}/artifact?path={bad_p}", headers=hdr
            )
            self.assertEqual(bad_resp.status, 403)

    @unittest_run_loop
    async def test_report_subroom_interactive_dialogue_qa_and_live_revision(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        cr = await (await self.client.post("/api/group-chat/rooms", headers=hdr, json={
            "title": "汇报交互对话与在线修订",
            "members": ["claude", "geminiweb"],
            "captain": "claude",
            "mode": "debate",
            "depth_level": "low",
            "preflight": False,
        })).json()
        rid = cr["room"]["room_id"]
        web_group_bus.append_message(self.root, rid, "claude", "1. 接口协议与缓存设计", msg_kind="finalized")
        web_group_bus.append_message(
            self.root, rid, "claude",
            "建议采用 SQLite WAL + 内存游标缓存 (`bin/web_group_bus.py:100`)。" + ("实证说明 " * 30),
            msg_kind="captain_verdict", topic_idx=1, speaker_bot="claude",
        )
        web_group_bus.append_message(
            self.root, rid, "claude",
            "@claude ✅ 签字\n核验：`bin/web_group_bus.py:100` WAL enabled",
            msg_kind="signoff",
        )
        rep_init = await (await self.client.post(f"/api/group-chat/rooms/{rid}/report", headers=hdr, json={
            "synthesize": False,
            "refresh": True,
        })).json()
        self.assertTrue(rep_init["ok"])
        rpt_rid = rep_init["report_room_id"]

        captured_qa_prompts = []

        async def _mock_qa_and_revise(root, bot, acct, msg, **kwargs):
            captured_qa_prompts.append(msg)
            if "修订并输出更新后的完整任务汇报" in msg:
                return {
                    "ok": True,
                    "reply": (
                        "已完成：已补充 WAL mmap=64MB 参数并更新方案终稿（共 1 项课题已定案）。\n\n"
                        "# 📋 最终结论与完整解决方案\n"
                        "## 🎯 一、核心最终结论（Executive Summary）\n"
                        "📌 **最终结论**：🟢 PASS — 新增 `PRAGMA mmap_size=67108864;` 与 `file:line` 核验。\n\n"
                        "| 配置项 | 设定值 | 依据 |\n|---|---|---|\n| journal_mode | WAL | bin/web_group_bus.py:100 |\n| mmap_size | 64MB | 追问修订 |\n\n"
                        "---\n\n## 📎 交付核验与协作审计附注\n1. 完成情况\n- stub\n2. 要看的文件\n- stub\n3. 总结\n最终结论：ok\n4. 问题\n- 无\n签字\n- claude | ✅ 签字"
                    ),
                    "conversation_id": "conv_rev",
                }
            return {
                "ok": True,
                "reply": "@human 实证核对完毕：WAL 模式位于 `bin/web_group_bus.py:100`，目前尚未启用 mmap_size，建议补充 64MB。",
                "conversation_id": "conv_qa",
            }

        # 1) Q&A dialogue turn inside rpt_* must NOT trigger final_report synthesis constraints
        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_mock_qa_and_revise):
            qa_res = await (await self.client.post(f"/api/group-chat/rooms/{rpt_rid}/message", headers=hdr, json={
                "message": "WAL 模式具体在代码哪一行？需要配 mmap_size 吗？",
                "sync": True,
            })).json()
        self.assertTrue(qa_res["ok"])
        self.assertEqual(qa_res["result"]["mode"], "qa")
        self.assertTrue(captured_qa_prompts)
        self.assertIn("汇报子群交互追问", captured_qa_prompts[0])
        self.assertIn("汇报子群交互对话与核查", captured_qa_prompts[0])
        self.assertNotIn("首行必须是「已完成：", captured_qa_prompts[0])

        det_after_qa = await (await self.client.get(f"/api/group-chat/rooms/{rpt_rid}", headers=hdr)).json()
        chat_msgs = [m for m in det_after_qa["messages"] if m["msg_kind"] == "chat"]
        self.assertTrue(any("mmap_size" in m["text"] and "bin/web_group_bus.py:100" in m["text"] for m in chat_msgs))

        # 2) Live report revision via revise_report=True updates final_report & FINAL_SOLUTION_*.md + preserves signoff verify
        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_mock_qa_and_revise):
            rev_res = await (await self.client.post(f"/api/group-chat/rooms/{rpt_rid}/message", headers=hdr, json={
                "message": "请把 mmap_size=64MB 结论写进最终报告",
                "revise_report": True,
                "sync": True,
            })).json()
        self.assertTrue(rev_res["ok"])
        self.assertEqual(rev_res["result"]["mode"], "revise")
        self.assertTrue(rev_res["result"]["revised"])

        rf_updated = await (await self.client.get(f"/api/group-chat/rooms/{rpt_rid}/report-file", headers=hdr)).json()
        self.assertTrue(rf_updated["ok"])
        self.assertIn("67108864", rf_updated["content"])
        det_after_rev = await (await self.client.get(f"/api/group-chat/rooms/{rpt_rid}", headers=hdr)).json()
        latest_final = [m for m in det_after_rev["messages"] if m["msg_kind"] == "final_report"][-1]["text"]
        self.assertIn("核验：`bin/web_group_bus.py:100` WAL enabled", latest_final)

if __name__ == "__main__":
    unittest.main()

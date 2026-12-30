#!/usr/bin/env python3
"""Unit tests for text_chunking three-tier overflow (no mocks of filesystem)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from text_chunking import (  # noqa: E402
    STAGE_THRESHOLD,
    cdp_file_upload_plan,
    format_tool_reinjection,
    page_file,
    page_lines,
    parse_page_range,
    plan_overflow,
    sha256_text,
    split_chunks,
    stage_overflow,
)


class TestTextChunking(unittest.TestCase):
    def test_inline_under_threshold(self):
        text = "x" * (STAGE_THRESHOLD - 1)
        plan = plan_overflow(text, request_id="t1")
        self.assertEqual(plan.mode, "inline")
        self.assertEqual(plan.inject_text, text)
        self.assertIsNone(plan.stage)

    def test_stage_over_threshold(self):
        with tempfile.TemporaryDirectory() as td:
            text = "A" * (STAGE_THRESHOLD + 500)
            plan = plan_overflow(text, request_id="t2", root=td)
            self.assertEqual(plan.mode, "staged")
            self.assertIsNotNone(plan.stage)
            assert plan.stage is not None
            self.assertTrue(Path(plan.stage.path).is_file())
            self.assertEqual(plan.stage.sha256, sha256_text(text))
            self.assertIn("OVERFLOW_STAGED", plan.inject_text)
            self.assertIn(plan.stage.sha256, plan.inject_text)
            self.assertLess(len(plan.inject_text), len(text))
            # round-trip file content
            self.assertEqual(Path(plan.stage.path).read_text(encoding="utf-8"), text)
            upload = cdp_file_upload_plan(plan.stage)
            self.assertEqual(upload["method"], "set_input_files")
            self.assertEqual(upload["files"], [plan.stage.path])

    def test_force_chunk_50000_chars(self):
        """验收边界：5 万字不整段落进输入框。"""
        with tempfile.TemporaryDirectory() as td:
            text = "B" * 50_000
            plan = plan_overflow(text, request_id="t3", root=td, force_chunk=True)
            self.assertEqual(plan.mode, "chunked")
            self.assertGreater(len(plan.chunks), 1)
            self.assertTrue(all(c.total == len(plan.chunks) for c in plan.chunks))
            joined = "".join(c.text for c in plan.chunks)
            self.assertEqual(joined, text)
            # first inject is only chunk 1
            self.assertIn("CHUNK 1/", plan.inject_text)
            self.assertLess(len(plan.inject_text), 50_000)

    def test_split_chunks_checksum(self):
        text = "hello-world-" * 400
        chunks = split_chunks(text, request_id="c1", chunk_size=100)
        self.assertGreaterEqual(len(chunks), 2)
        self.assertEqual("".join(c.text for c in chunks), text)
        digest = sha256_text(text)
        self.assertTrue(all(c.sha256 == digest for c in chunks))

    def test_page_range_and_lines(self):
        self.assertEqual(parse_page_range("10-20"), (10, 20))
        self.assertEqual(parse_page_range("7"), (7, None))
        body = "\n".join(f"L{i}" for i in range(1, 101))
        page = page_lines(body, 5, 8)
        self.assertEqual(page["start"], 5)
        self.assertEqual(page["end"], 8)
        self.assertEqual(page["text"], "L5\nL6\nL7\nL8")
        page2 = page_lines(body, 1, 50, max_chars=20)
        self.assertTrue(page2["truncated"])
        self.assertLessEqual(len(page2["text"]), 20)

    def test_page_file(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "sample.txt"
            p.write_text("\n".join(f"row{i}" for i in range(1, 31)), encoding="utf-8")
            out = page_file(p, 2, 4)
            self.assertEqual(out["text"], "row2\nrow3\nrow4")
            self.assertEqual(out["total_lines"], 30)

    def test_format_tool_reinjection_stages_large_payload(self):
        with tempfile.TemporaryDirectory() as td:
            big = {"text": "Z" * 3000}
            small = {"text": "ok"}
            inj, plans = format_tool_reinjection(
                [
                    {"name": "read_file", "ok": True, "http_status": 200, "payload": big, "call_id": "a-1"},
                    {"name": "list_files", "ok": True, "http_status": 200, "payload": small, "call_id": "a-2"},
                ],
                request_id="fmt1",
                root=td,
            )
            self.assertEqual(len(plans), 2)
            self.assertEqual(plans[0].mode, "staged")
            self.assertEqual(plans[1].mode, "inline")
            self.assertIn("OVERFLOW_STAGED", inj)
            self.assertIn('"text": "ok"', inj)
            # must not embed the 3000 Z chars literally in inject
            self.assertNotIn("Z" * 500, inj)


    def test_already_staged_reads_never_restage_and_strict_round_cap_holds(self):
        with tempfile.TemporaryDirectory() as td:
            # 15 parallel READs of existing .overflow_stage files must NEVER re-stage into .overflow_stage
            staged_items = [
                {
                    "name": "read_file",
                    "ok": True,
                    "http_status": 200,
                    "call_id": f"st-{idx}",
                    "payload": {
                        "path": f"/home/ubuntu/ai-group-chat/bots/chatgpt-web/.overflow_stage/obs_prev_{idx}.txt",
                        "start": 1,
                        "end": 180,
                        "text": "\n".join(f"line_{idx}_{ln}: code content here" for ln in range(1, 140)),
                    },
                }
                for idx in range(1, 16)
            ]
            inj_st, plans_st = format_tool_reinjection(
                staged_items,
                request_id="stround",
                threshold=12000,
                root=td,
                max_total_chars=11500,
            )
            self.assertLessEqual(len(inj_st), 11500)
            self.assertNotIn("OVERFLOW_STAGED", inj_st)
            self.assertIn("round-budget sliced", inj_st)
            self.assertIn("obs_prev_1.txt", inj_st)
            self.assertTrue(all(p.stage is None for p in plans_st))

            # 15 parallel oversized non-staged reads must stay strictly <= max_total_chars (preventing web PROMPT_CAP chop)
            huge_items = [
                {
                    "name": "read_file",
                    "ok": True,
                    "http_status": 200,
                    "call_id": f"hg-{idx}",
                    "payload": {
                        "path": f"/home/ubuntu/dma_heap/file_{idx}.c",
                        "start": 1,
                        "end": 200,
                        "text": "\n".join(f"int fn_{idx}_{ln}(void) {{ return {ln}; }}" for ln in range(1, 200)),
                    },
                }
                for idx in range(1, 16)
            ]
            inj_hg, _ = format_tool_reinjection(
                huge_items,
                request_id="hground",
                threshold=12000,
                root=td,
                max_total_chars=11500,
            )
            self.assertLessEqual(len(inj_hg), 11500)
            self.assertIn("OVERFLOW_STAGED", inj_hg)


    def test_medium_payloads_stage_multiline_and_waterfill_protects_staged_reads(self):
        with tempfile.TemporaryDirectory() as td:
            # Simulates bridge defaults: threshold=12000, max_total_chars=11500.
            # Medium ~3.8KB read_file/search/run items must stage with real line breaks (never single-line escaped JSON),
            # while waterfill reallocates slack from tiny/staged items into active .overflow_stage READs.
            staged_src = Path(td) / "obs_prev_real.txt"
            staged_txt = "\n".join(f"  {i:>3}\tint fn_line_{i}(int x) {{ return x + {i}; }}" for i in range(1, 140))
            items = [
                {
                    "name": "read_file",
                    "ok": True,
                    "http_status": 200,
                    "call_id": "mid-read",
                    "payload": {
                        "path": "/tmp/medium.c",
                        "start": 1,
                        "end": 100,
                        "text": "\n".join(f"int mid_{ln}(void) {{ return {ln}; }}" for ln in range(1, 110)),
                    },
                },
                {
                    "name": "search",
                    "ok": True,
                    "http_status": 200,
                    "call_id": "mid-grep",
                    "payload": {
                        "root": "/tmp",
                        "total": 90,
                        "hits": [{"path": f"/tmp/f{ln}.c", "line": ln, "text": f"match_symbol_{ln}_abcdef()"} for ln in range(1, 91)],
                    },
                },
                {
                    "name": "run",
                    "ok": True,
                    "http_status": 200,
                    "call_id": "mid-run",
                    "payload": {
                        "cmd": "ls -la",
                        "exit_code": 0,
                        "stdout": "\n".join(f"file_{ln}.c  # line payload" for ln in range(1, 120)),
                    },
                },
                {
                    "name": "read_file",
                    "ok": True,
                    "http_status": 200,
                    "call_id": "cur-stage",
                    "payload": {
                        "path": "/home/ubuntu/ai-group-chat/bots/chatgpt-web/.overflow_stage/obs_prev_real.txt",
                        "start": 1,
                        "end": 139,
                        "text": staged_txt,
                    },
                },
                {"name": "list_files", "ok": True, "http_status": 200, "call_id": "tiny-1", "payload": {"files": ["a.c"]}},
            ]
            inj, plans = format_tool_reinjection(
                items,
                request_id="wf1",
                threshold=12000,
                root=td,
                max_total_chars=11500,
            )
            self.assertLessEqual(len(inj), 11500)
            for idx in (0, 1, 2):
                st = plans[idx].stage
                self.assertIsNotNone(st)
                assert st is not None
                lines = Path(st.path).read_text(encoding="utf-8").splitlines()
                self.assertGreater(len(lines), 50, f"item {idx} staged as collapsed single-line JSON!")
                self.assertNotIn('\\n', lines[1])
            # Active .overflow_stage READ must keep generous lines (>2500 chars) thanks to waterfill!
            self.assertGreater(len(plans[3].inject_text), 2500)

            # Single giant line must never yield empty page_lines output
            one_line_page = page_lines("A" * 5000, 1, None, max_chars=200)
            self.assertEqual(len(one_line_page["text"]), 200)
            self.assertEqual(one_line_page["end"], 1)
            self.assertTrue(one_line_page["truncated"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

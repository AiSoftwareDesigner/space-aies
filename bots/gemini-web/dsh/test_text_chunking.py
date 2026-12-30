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


if __name__ == "__main__":
    unittest.main(verbosity=2)

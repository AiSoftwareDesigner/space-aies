#!/usr/bin/env python3
"""交叉验证测试：ACP Web Project 与主路/旁路多会话隔离引擎.

验证人：WorkBuddy-leishen / ChatGPT-Codex-New 联合交叉质证
核心门禁：
1. 单 Thread 绑定单一 Web Project；
2. 主路稳定复用 Session_Main；
3. 旁路各自物理隔离（Cursor / WorkBuddy 独立会话，与主路互不干扰）；
4. 跨 Thread 物理隔离；
5. 进程重启后状态持久化恢复。
"""
from __future__ import annotations

import pathlib
import shutil
import tempfile
import threading
import unittest

from web_session_router import WebSessionRouter


class TestWebSessionRouterCross(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = pathlib.Path(tempfile.mkdtemp(prefix="test_session_router_"))
        self.store_file = self.tmp_dir / "web_project_sessions.json"
        self.router = WebSessionRouter(store_path=self.store_file)

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_single_thread_project_uniqueness(self):
        """同一个 thread_ts 多次获取返回完全相同的 Project."""
        p1 = self.router.get_or_create_project("1794750384.934579")
        p2 = self.router.get_or_create_project("1794750384.934579")
        self.assertEqual(p1.project_id, p2.project_id)
        self.assertEqual(p1.thread_ts, "1794750384.934579")

    def test_mainline_session_stability(self):
        """主路请求固定路由到 Session_Main，跨轮次保持 session_id 稳定."""
        s1 = self.router.get_or_create_session("1794750384.934579", session_type="main")
        s2 = self.router.get_or_create_session("1794750384.934579", session_type="main")
        self.assertEqual(s1.session_key, "main")
        self.assertEqual(s1.session_id, s2.session_id)
        self.assertEqual(s1.session_type, "main")

    def test_bypass_sessions_physical_isolation(self):
        """主路与各个旁路拥有完全独立的 session_id，物理隔离互不干扰."""
        s_main = self.router.get_or_create_session("1794750384.934579", session_type="main")
        s_cursor = self.router.get_or_create_session("1794750384.934579", session_type="bypass", caller="cursor")
        s_wb = self.router.get_or_create_session("1794750384.934579", session_type="bypass", caller="workbuddy")

        # 校验 session_key 区分清晰
        self.assertEqual(s_main.session_key, "main")
        self.assertEqual(s_cursor.session_key, "bypass:cursor")
        self.assertEqual(s_wb.session_key, "bypass:workbuddy")

        # 核心断言：session_id 互不相同（物理隔离）
        ids = {s_main.session_id, s_cursor.session_id, s_wb.session_id}
        self.assertEqual(len(ids), 3, "主路与各旁路的 session_id 必须互不相同！")

    def test_cross_thread_isolation(self):
        """不同 thread_ts 映射到完全独立的 Project 与会话池."""
        t1 = "1794750384.934579"
        t2 = "1795000000.123456"

        p1, s1_main, _ = self.router.route_turn(t1, is_bypass=False)
        p2, s2_main, _ = self.router.route_turn(t2, is_bypass=False)

        self.assertNotEqual(p1, p2, "不同 thread_ts 必须对应不同 Web Project")
        self.assertNotEqual(s1_main, s2_main, "不同 thread_ts 的主路会话必须独立")

    def test_persistence_across_process_restart(self):
        """模拟服务重启：重新加载磁盘 json，所有 Project 与 Session 完整保留."""
        t = "1794750384.934579"
        p_old, s_main_old, _ = self.router.route_turn(t, is_bypass=False)
        _, s_bp_old, _ = self.router.route_turn(t, is_bypass=True, caller="cursor")
        self.router.bind_web_url(t, "main", "https://chatgpt.com/c/main-uuid-123")

        # 销毁内存对象，新实例化加载磁盘文件
        router_new = WebSessionRouter(store_path=self.store_file)
        p_reloaded = router_new.get_or_create_project(t)
        s_main_reloaded = router_new.get_or_create_session(t, session_type="main")
        s_bp_reloaded = router_new.get_or_create_session(t, session_type="bypass", caller="cursor")

        self.assertEqual(p_reloaded.project_id, p_old)
        self.assertEqual(s_main_reloaded.session_id, s_main_old)
        self.assertEqual(s_main_reloaded.web_url, "https://chatgpt.com/c/main-uuid-123")
        self.assertEqual(s_bp_reloaded.session_id, s_bp_old)

    def test_concurrent_access_safety(self):
        """多线程并发路由安全，无数据竞争与文件损坏."""
        errors = []

        def worker(thread_idx: int):
            try:
                for i in range(20):
                    t = f"1794750384.{thread_idx}"
                    self.router.route_turn(t, is_bypass=(i % 2 == 1), caller=f"bot_{i%3}")
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(5)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()

        self.assertEqual(len(errors), 0, f"并发安全异常: {errors}")


if __name__ == "__main__":
    unittest.main()

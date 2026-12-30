import sys, os, time, unittest, subprocess
from pathlib import Path
from unittest.mock import patch, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import acp_common as ac
sys.path.insert(0, str(ac.ROOT / "chatgpt"))
import pool as cg_pool

class TestSideDeliverFix(unittest.TestCase):
    def setUp(self):
        self.test_dir = Path("/tmp/test_side_deliver_fix")
        self.test_dir.mkdir(parents=True, exist_ok=True)
        self.side_dir = ac.ROOT / "state" / "side"
        self.side_dir.mkdir(parents=True, exist_ok=True)

    def test_stale_running_item_marked_failed(self):
        """Stale running items (>600s ago) must be marked failed immediately and not block."""
        rid = "UTESTBOT1"
        ts = "1799000001.000001"
        mid = "1799000001.000002"
        path = ac._side_path(rid, ts)
        stale_time = time.time() - 700
        path.write_text(f'{{"{mid}": {{"msg": "{mid}", "receiver_id": "{rid}", "thread": "{ts}", "status": "running", "started": {stale_time}}}}}')

        res = ac.side_skip([mid])
        self.assertFalse(res, "side_skip should return False for stale running item")
        found = ac._locate_side(mid)
        self.assertIsNotNone(found)
        self.assertEqual(found[1].get("status"), "failed")

    def test_side_skip_wait_cap_real_timing(self):
        """side_skip must respect wait_cap and fall back to main after elapsed timeout."""
        rid = "UTESTBOT3"
        ts = "1799000003.000001"
        mid = "1799000003.000002"
        path = ac._side_path(rid, ts)
        # Started 597.5s ago -> wait_cap is int(2.5) = 2s
        start_t = time.time() - 597.5
        path.write_text(f'{{"{mid}": {{"msg": "{mid}", "receiver_id": "{rid}", "thread": "{ts}", "status": "running", "started": {start_t}}}}}')

        t0 = time.time()
        res = ac.side_skip([mid])
        elapsed = time.time() - t0

        self.assertFalse(res, "side_skip should return False on wait timeout")
        self.assertGreaterEqual(elapsed, 1.8, "Should have waited for the ~2s window")
        self.assertLessEqual(elapsed, 4.0, "Should NOT have hung beyond the cap")

    def test_deliver_side_exception_resilience(self):
        """deliver_side must catch exceptions from run_side_model and mark failed."""
        rid = "UTESTBOT2"
        ts = "1799000002.000001"
        mid = "1799000002.000002"
        path = ac._side_path(rid, ts)
        path.write_text(f'{{"{mid}": {{"msg": "{mid}", "receiver_id": "{rid}", "thread": "{ts}", "status": "running", "started": {time.time()}}}}}')
        item = {"msg": mid, "receiver_id": rid, "thread": ts}

        with patch("acp_common.run_side_model", side_effect=RuntimeError("ChatGPT 旁路处理超时")):
            # deliver_side must NOT raise!
            ac.deliver_side("chatgpt-bot.token", "dummy-token", item)

        found = ac._locate_side(mid)
        self.assertIsNotNone(found)
        self.assertEqual(found[1].get("status"), "failed")

    def test_run_side_model_account_rotation_on_timeout(self):
        """run_side_model must record timeout error and rotate to the next account."""
        item = {"msg": "test_mid", "thread": "test_thread", "prompt": "ping"}
        mock_names = ["acct_timeout_mock", "acct_success_mock"]

        proc_success = MagicMock()
        proc_success.returncode = 0
        proc_success.stdout = "Hello from acct_success_mock"
        proc_success.stderr = ""

        def fake_subprocess_run(*args, **kwargs):
            if kwargs.get("env", {}).get("CHATGPT_ACCOUNT_NAME") == "acct_timeout_mock":
                raise subprocess.TimeoutExpired(cmd="codex", timeout=kwargs.get("timeout", 90))
            return proc_success

        with patch.object(cg_pool, "pick", return_value=mock_names), \
             patch.object(cg_pool, "pull_auth_from_server", return_value=None), \
             patch.object(cg_pool, "record_error") as mock_record_err, \
             patch.object(cg_pool, "record_ok") as mock_record_ok, \
             patch("subprocess.run", side_effect=fake_subprocess_run):

            result = ac.run_side_model("chatgpt-bot.token", item)

            self.assertEqual(result, "Hello from acct_success_mock")
            mock_record_err.assert_called_once_with("acct_timeout_mock", "timeout")
            mock_record_ok.assert_called_once_with("acct_success_mock", "test_thread")

if __name__ == "__main__":
    unittest.main()

import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if DIR not in sys.path:
    sys.path.insert(0, DIR)
BIN_DIR = os.path.join(os.path.dirname(os.path.dirname(DIR)), "bin")
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

import files
import relay


def test_is_refusal_no_false_positive_on_testcase_prose():
    valid_reply = (
        "补充：\n\n"
        "1. **测试用例质量与可执行性审查**：除功能覆盖外，还应检查每条 Case 是否具备前置条件、"
        "测试数据、操作步骤、预期结果及明确的通过/失败判定标准，避免出现只有功能描述、无法实际执行或无法验收的用例。\n"
        "2. **多维表格状态真实性核验**：识别未落稿、重复录入、已创建但未验证等情况。"
    )
    assert files.is_refusal(valid_reply) is False
    assert files.is_fake_tool_refusal(valid_reply, "请补充") is False
    assert files.is_tool_dodge(valid_reply, "请补充") is False


def test_is_refusal_and_dodge_catch_file_exec_channel_evasion():
    evasion = (
        "当前会话没有可用的本机文件执行通道，不能伪造 `READ` 执行回执。"
        "请提供该文件的完整内容或通过当前会话上传文件，我再按行号核验。"
    )
    task = "workspace/TPSROBOT_COVERAGE_AUDIT_1796615944.md 请各自重新打开核验"
    assert files.is_refusal(evasion) is True
    assert files.is_fake_tool_refusal(evasion, task) is True
    assert files.is_tool_dodge(evasion, task) is True
    assert files.is_dodge(evasion) is True

    dsh_refusal = "当前会话没有连接到你所描述的 DSH 本机命令执行通道，因此我不能声称已经修改了服务器配置。"
    assert files.is_refusal(dsh_refusal) is True
    assert files.is_tool_dodge(dsh_refusal, "帮我修改配置") is True


def test_retry_prompt_preserves_backchannel_and_history_context():
    bc_prompt = (
        "（团队约定：用中文回答）\n\n【全机员工培训记忆库（自动同步）】\n# 全机员工培训记忆库\n> digest…\n\n"
        "【#bot-backchannel 团队协作现场】origin=1796615944.725349 bc_thread_ts=1796622562.358909\n\n"
        "【当前队长拆分清单】\n  1. 子任务1：核对 MD 草稿\n  2. 子任务2：对比官网功能\n\n"
        "[本机权限与自动化工具通道已全开]\n\n"
        "【本轮必须处理的消息（直接执行/回答它，禁止只回「收到」「好的」）】\n"
        "【队长追问·催办】请立即按拆分清单回复「补充：…」或「没问题」！"
    )
    retry_bc = files._build_retry_prompt(
        "（外部系统已实时挂接 DSH）",
        "【队长追问·催办】请立即按拆分清单回复「补充：…」或「没问题」！",
        [],
        bc_prompt,
        orig_prompt=bc_prompt,
    )
    assert "【#bot-backchannel 团队协作现场】" in retry_bc
    assert "子任务1：核对 MD 草稿" in retry_bc
    assert "READ <文件路径>" in retry_bc

    hist_prompt = (
        "（团队约定：用中文回答）\n\n【全机员工培训记忆库（自动同步）】\n# 记忆库\n> digest…\n\n"
        "人类: 请帮我对比三个数据源的测试覆盖率\n\n"
        "WorkBuddy: 已收到，我们按三步拆分核对\n\n"
        "[DSH 本地执行通道已重置就绪]\n"
        "【本轮必须处理的消息（直接执行/回答它，禁止只回「收到」「好的」）】\n"
        "请继续补充第 2 条"
    )
    retry_hist = files._build_retry_prompt(
        "（外部系统已实时挂接 DSH）",
        "请继续补充第 2 条",
        [],
        hist_prompt,
        orig_prompt=hist_prompt,
    )
    assert "人类: 请帮我对比三个数据源的测试覆盖率" in retry_hist
    assert "全机员工培训记忆库" not in retry_hist


def test_nudge_prompt_includes_compact_tool_syntax(tmp_path):
    sent = []
    replies = iter(["收到", "ok 结论已确认"])

    def ask(p, url):
        sent.append(p)
        return "ok", next(replies), "https://chatgpt.com/c/abc"

    cfg = dict(files.DEFAULTS)
    cfg["base"] = str(tmp_path)
    acc = files.Access(cfg, str(tmp_path / "fa.log"))
    prompt = "【本轮必须处理的消息（直接执行/回答它，禁止只回「收到」「好的」）】\n请读取 workspace/a.md"
    st, md, *_ = files.agent(ask, prompt, "https://chatgpt.com/c/abc", acc)
    assert st == "ok" and md == "ok 结论已确认"
    assert len(sent) == 2
    assert "READ <文件路径>" in sent[1]


def test_config_reader_and_relay_resolve_project_key():
    cfg = json.loads(Path(DIR, "config.json").read_text(encoding="utf-8"))
    assert cfg["files"]["reader"] == "chatgpt"
    assert cfg["files"]["base"] == "/home/ubuntu/ai-group-chat"
    assert cfg["files"]["max_rounds"] == 20

    threads = {
        "chatgpt-web1:C0EXAMPLE002:1796615944.725349": {"project_url": "https://chatgpt.com/g/g-p-abc/project"}
    }
    captured = {}

    def fake_origin_ts(ctx):
        captured["ctx"] = ctx
        assert isinstance(ctx, dict)
        return "1796615944.725349"

    with patch.object(relay.ac, "_bc_origin_ts", side_effect=fake_origin_ts):
        pkey = relay._resolve_project_key(threads, relay.lane.BACKCHANNEL_CH, "1796622562.358909", msgs=[])
    assert pkey == "chatgpt-web1:C0EXAMPLE002:1796615944.725349"
    assert captured["ctx"] == {"channel_id": relay.lane.BACKCHANNEL_CH, "thread_ts": "1796622562.358909"}


def test_relay_source_guards_active():
    src = Path(DIR, "relay.py").read_text(encoding="utf-8")
    assert "OPENAB_LEGACY_AGY_READER" in src
    assert "call_prefix = fresh_prefix or" in src
    assert "cur_bp_url, cur_bp_since = tsess.bypass_entry(pinfo, acct, slot_id)" in src


def test_web_disk_full_detection_and_skips_sync_quarantine(tmp_path):
    import errno
    import types
    import pytest
    import web

    assert web.is_disk_full_error(OSError(errno.ENOSPC, "No space left on device")) is True
    assert web.is_disk_full_error(RuntimeError("ENOSPC: no space left on device")) is True
    assert web.is_disk_full_error(RuntimeError("SIGTRAP")) is False

    pdir = tmp_path / "acct_enospc"
    sync_dir = pdir / "Default" / "Sync Data"
    sync_dir.mkdir(parents=True)
    (sync_dir / "CURRENT").write_text("1", encoding="utf-8")

    class _FakeChromium:
        def launch_persistent_context(self, **kwargs):
            raise RuntimeError("ENOSPC: no space left on device, mkdtemp '/tmp/playwright-artifacts-x'")

    class _FakePW:
        chromium = _FakeChromium()
        def stop(self):
            pass

    class _FakeSyncPW:
        def start(self):
            return _FakePW()

    fake_pr_sync = types.SimpleNamespace(sync_playwright=lambda: _FakeSyncPW())
    fake_pr_pkg = types.SimpleNamespace(sync_api=fake_pr_sync)

    drv = web.ChatGPT("acct_enospc", mode="headless")
    try:
        with patch.dict(sys.modules, {"patchright": fake_pr_pkg, "patchright.sync_api": fake_pr_sync}), \
             patch.object(web, "use_donut_browser", return_value=False), \
             patch.object(web, "profile_dir", return_value=str(pdir)), \
             patch.object(web, "cleanup_stale_browser_tmp", return_value=1) as clean_mock, \
             patch.object(web, "disk_free_mb", return_value=12):
            with pytest.raises(RuntimeError, match="ENOSPC"):
                drv.start(headful=False)
        assert clean_mock.called
        assert sync_dir.exists()
        assert not (pdir / "Default" / "Sync Data.bak-sigtrap").exists()
    finally:
        drv.close()


def test_web_pool_health_check_recheck_priority():
    import time
    import web_pool_health_check as wph

    now = time.time()
    # Soft logged_out marked invalid with 6h until should still recheck after 2h!
    row_recheck = {
        "state": "invalid",
        "detail": "logged_out periodic_health_check",
        "until": now + 14400,
        "last_ok": 0,
        "last_error": now - 7500,
    }
    assert wph._should_probe_due({"name": "acct11"}, row_recheck, now, False) == (True, "recheck_logged_out")

    row_recent = dict(row_recheck, last_error=now - 300)
    assert wph._should_probe_due({"name": "acct11"}, row_recent, now, False) == (False, "recent_logged_out")

    row_cf = {
        "state": "cf_wall",
        "detail": "cf_wall periodic_health_check",
        "until": now + 14400,
        "last_ok": 0,
        "last_error": now - 3700,
    }
    assert wph._should_probe_due({"name": "acct2"}, row_cf, now, False) == (True, "recheck_cf_wall")

    row_quota = {
        "state": "quota",
        "detail": "turn",
        "until": now + 3600,
        "last_ok": 0,
        "last_error": now - 100,
    }
    assert wph._should_probe_due({"name": "acct1"}, row_quota, now, False) == (False, "in_cooldown")


def test_relay_external_lock_detection_and_enospc_guards(tmp_path):
    import subprocess
    import web

    lock_file = tmp_path / "acct_locked.lock"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import fcntl, sys; f=open(sys.argv[1],'w'); fcntl.flock(f, fcntl.LOCK_EX); print('LOCKED', flush=True); sys.stdin.read()",
            str(lock_file),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout.readline().strip() == "LOCKED"
        with patch.object(web, "profile_dir", side_effect=lambda a: str(tmp_path / a)):
            assert relay.POOL.is_externally_locked("acct_locked") is True
            relay.POOL._mock_browsers["acct_locked"] = object()
            try:
                assert relay.POOL.is_externally_locked("acct_locked") is False
            finally:
                relay.POOL._mock_browsers.pop("acct_locked", None)
    finally:
        proc.stdin.close()
        proc.wait(timeout=5)

    with patch.object(web, "profile_dir", side_effect=lambda a: str(tmp_path / a)):
        assert relay.POOL.is_externally_locked("acct_locked") is False

    src = Path(DIR, "relay.py").read_text(encoding="utf-8")
    assert "is_externally_locked" in src
    assert 'ev.get("_last_ask_disk_full")' in src
    assert "error_retries >= 3" in src


def test_warm_preferred_does_not_starve_mcp_shared_pool():
    fake_cfg = {
        "warm_slots": 4,
        "bindings": {"chatgpt-web1": ["acct1", "acct4"]},
        "accounts": [
            {"name": "acct1", "enabled": True},
            {"name": "acct4", "enabled": True},
            {"name": "acct13", "enabled": True},
            {"name": "acct21", "enabled": True},
            {"name": "c90", "enabled": True},
        ],
    }
    fake_st = {
        "accounts": {
            "acct1": {"state": "invalid", "until": 9999999999},
            "acct4": {"state": "ok"},
            "acct13": {"state": "ok"},
            "acct21": {"state": "ok"},
            "c90": {"state": "ok"},
        }
    }
    class _FakePool:
        def __init__(self, locked=()):
            self._locked = set(locked)
        def is_externally_locked(self, acct):
            return acct in self._locked

    with patch.object(relay.gpool, "load_config", return_value=fake_cfg), \
         patch.object(relay.gpool, "read_status", return_value=fake_st), \
         patch.object(relay, "APP", "chatgpt-web1"):
        slots = relay._select_warm_slots("chatgpt-web1", _FakePool())
        assert slots == ["acct4"]

        # When zero bound accounts are usable, pick at most 1 unlocked fallback.
        fake_st2 = dict(fake_st, accounts=dict(fake_st["accounts"], acct4={"state": "quota", "until": 9999999999}))
        with patch.object(relay.gpool, "read_status", return_value=fake_st2):
            slots2 = relay._select_warm_slots("chatgpt-web1", _FakePool(locked={"acct13"}))
            assert len(slots2) == 1
            assert slots2[0] in ("acct21", "c90")

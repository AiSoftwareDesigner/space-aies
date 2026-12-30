"""Regression tests for:
1. Gemini-web & ChatGPT-web multi-line RUN + Code-Snippet DOM header parsing (and DSH adapter).
2. Antigravity per-account dynamic model discovery & tier-specific ladders
   (Ultra 27m vs Pro-Plus 23m vs Standard 10m, Claude-only vs Gemini-only quota states).
3. Antigravity pool.py capability preflight & protection against ECS OAuth false-clear.
4. '..' / '··' marker recognition & 'Upgrade your plan to continue' ping-pong suppression.
"""
import importlib.util
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "bin") not in sys.path:
    sys.path.insert(0, str(ROOT / "bin"))


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_gemini_multiline_run_with_code_snippet_header():
    gf = _load("gem_files_t", ROOT / "bots/gemini-web/files.py")
    sample = (
        '@Project Maintainer 回复消息\n'
        'Code-Snippet\n\n'
        '```\n'
        'RUN python3 -c "\n'
        "with open('/home/ubuntu/ai-group-chat/workspace/COLLAB_1795525881.md') as f:\n"
        '    txt = f.read()\n'
        'for i, line in enumerate(txt.splitlines(), 1):\n'
        "    print(f'{i}: {line[:200]}')\n"
        '"\n'
        '```\n'
    )
    cmds = gf.tool_calls(sample)
    assert len(cmds) == 1, cmds
    assert cmds[0].startswith('RUN python3 -c "')
    assert "COLLAB_1795525881.md" in cmds[0]
    assert cmds[0].rstrip().endswith('"')

    dsh = _load("gem_dsh_t", ROOT / "bots/gemini-web/dsh/chatgpt_web_dsh_adapter.py")
    calls = dsh.parse_chatgpt_web_tools(sample)
    assert len(calls) == 1
    assert calls[0].name == "run"
    joined = " ".join(calls[0].arguments["cmd"])
    assert "COLLAB_1795525881.md" in joined and "enumerate" in joined


def test_antigravity_per_account_dynamic_ladders(tmp_path):
    mp = _load("agy_mp_dyn_t", ROOT / "bots/antigravity/model_policy.py")
    cap = tmp_path / "account-capabilities.json"
    cd = tmp_path / "model-cooldown.json"
    now = 1800000000.0

    cap.write_text(json.dumps({
        "accounts": {
            # Ultra 27m: has claude-5-5 & gemini-4-carbon/neon, NO claude-4-6!
            "acct18": {
                "available_models": [
                    "claude-opus-5-5-high", "claude-sonnet-5-5-high",
                    "gemini-4-carbon-high", "gemini-4-neon-high",
                    "gemini-4-argon-high", "gemini-4-hydrogen-high",
                    "gemini-3.8-flash-high", "gpt-oss-120b-medium",
                ],
                "verified_at": now,
            },
            # Pro-Plus 23m: has gemini-4-carbon/neon + claude-4-6, NO claude-5-5
            "acct2": {
                "available_models": [
                    "gemini-4-carbon-high", "gemini-4-neon-high",
                    "gemini-4-argon-high", "gemini-4-hydrogen-high",
                    "claude-opus-4-6-thinking", "claude-sonnet-4-6",
                    "gemini-3.8-flash-high", "gpt-oss-120b-medium",
                ],
                "verified_at": now,
            },
            # Standard 10m: only hydrogen/flash + claude-4-6 + gpt-oss
            "acct3": {
                "available_models": [
                    "gemini-4-hydrogen-high", "gemini-3.8-flash-high",
                    "claude-opus-4-6-thinking", "claude-sonnet-4-6",
                    "gpt-oss-120b-medium",
                ],
                "verified_at": now,
            },
            # Unauthenticated account (0 models)
            "acct15": {
                "available_models": [],
                "verified_at": now,
            },
        }
    }), encoding="utf-8")

    # 1. Ultra acct18 picks claude-opus-5-5-high -> gemini-4-carbon-high, NEVER claude-opus-4-6-thinking!
    lad18 = mp.ladder_for("acct18", cap_path=str(cap))
    assert "claude-opus-4-6-thinking" not in lad18
    assert lad18[:3] == ["claude-opus-5-5-high", "gemini-4-carbon-high", "gemini-4-neon-high"]
    assert mp.choose("acct18", now=now, path=str(cd), cap_path=str(cap)) == "claude-opus-5-5-high"

    # 2. Pro-Plus acct2 picks gemini-4-carbon-high -> neon -> argon -> claude-opus-4-6-thinking
    lad2 = mp.ladder_for("acct2", cap_path=str(cap))
    assert lad2[:4] == [
        "gemini-4-carbon-high", "gemini-4-neon-high",
        "gemini-4-argon-high", "claude-opus-4-6-thinking",
    ]

    # 3. Standard acct3: cool Gemini models -> chooses claude-opus-4-6-thinking -> sonnet -> gpt-oss -> exhausted
    mp.note_quota("acct3", "Individual quota reached.", now=now, path=str(cd), model="gemini-4-hydrogen-high")
    mp.note_quota("acct3", "Individual quota reached.", now=now, path=str(cd), model="gemini-3.8-flash-high")
    assert mp.choose("acct3", now=now, path=str(cd), cap_path=str(cap)) == "claude-opus-4-6-thinking"
    assert mp.has_available_model("acct3", now=now, path=str(cd), cap_path=str(cap)) is True

    nxt1 = mp.next_after_quota("acct3", "claude-opus-4-6-thinking", "Individual quota reached.",
                               now=now, path=str(cd), cap_path=str(cap))
    assert nxt1 == "claude-sonnet-4-6"
    nxt2 = mp.next_after_quota("acct3", "claude-sonnet-4-6", "Individual quota reached.",
                               now=now, path=str(cd), cap_path=str(cap))
    assert nxt2 == "gpt-oss-120b-medium"
    nxt3 = mp.next_after_quota("acct3", "gpt-oss-120b-medium", "Individual quota reached.",
                               now=now, path=str(cd), cap_path=str(cap))
    assert nxt3 is None
    assert mp.has_available_model("acct3", now=now, path=str(cd), cap_path=str(cap)) is False

    # 4. Unauthenticated acct15 has empty ladder & has_available_model False
    assert mp.ladder_for("acct15", cap_path=str(cap)) == []
    assert mp.has_available_model("acct15", now=now, path=str(cd), cap_path=str(cap)) is False


def test_pool_capability_gate_and_no_ecs_false_resurrect(tmp_path):
    ap = _load("agy_pool_dyn_t", ROOT / "bots/antigravity/pool.py")
    now = time.time()
    cap = tmp_path / "account-capabilities.json"
    cd = tmp_path / "model-cooldown.json"
    cap.write_text(json.dumps({
        "accounts": {
            "acct1": {
                "available_models": ["gemini-4-hydrogen-high"],
                "verified_working_models": [],
                "account_ineligible": True,
                "tested_models": {"gemini-4-hydrogen-high": {"ok": False, "error": "Your current account is not eligible for Antigravity"}},
                "verified_at": now,
            },
            "acct15": {"available_models": [], "verified_at": now},
            "acct7": {"available_models": ["gemini-4-hydrogen-high"], "verified_at": now},
        }
    }), encoding="utf-8")
    cd.write_text(json.dumps({
        "accounts": {
            "acct7": {"models": {"gemini-4-hydrogen-high": {"until": now + 3600, "detail": "quota"}}}
        }
    }), encoding="utf-8")

    assert ap.check_antigravity_capability("acct1", cap_path=str(cap), cooldown_path=str(cd), now=now) == (False, "ineligible-for-antigravity")
    assert ap.check_antigravity_capability("acct15", cap_path=str(cap), cooldown_path=str(cd), now=now) == (False, "no-antigravity-models")
    assert ap.check_antigravity_capability("acct7", cap_path=str(cap), cooldown_path=str(cd), now=now) == (False, "all-models-quota-cooled")

    # ECS OAuth `state=ok` must NOT clear local real Antigravity ineligibility!
    local_ineligible = {
        "state": "invalid",
        "until": now + 3600,
        "detail": "real-test ineligible: Your current account is not eligible for Antigravity",
    }
    ecs_ok = {"state": "ok", "until": 0, "last_ok": now}
    assert ap.local_looks_false_invalid(local_ineligible) is False
    assert ap.may_clear_local_against_ecs(local_ineligible, ecs_ok) is False


def test_double_dot_marker_and_upgrade_plan_receipt():
    import acp_common as ac
    assert ac._is_marker("·")
    assert ac._is_marker("··")
    assert ac._is_marker("..")
    assert not ac._is_marker("正常文字..")

    assert ac.is_receipt("<@U0EXAMPLE007> Upgrade your plan to continue")
    assert ac.is_system_status_reply("Upgrade your plan to continue")
    assert ac.is_receipt("♻️ Antigravity 账号 acct7 没有文字回复，自动切换到 acct4 重试这条消息")


def test_tos_violation_and_third_party_quota_classification(tmp_path):
    ap = _load("agy_pool_tos_t", ROOT / "bots/antigravity/pool.py")
    ap.STATUS = str(tmp_path / "accounts-status.json")
    ap.CONFIG = str(tmp_path / "config.json")
    ap.save_config({"accounts": [{"name": "acct99", "enabled": True, "mode": "home"}]})
    now = 1800000000.0

    # 1. Third-party quota with 429 must classify as quota (NOT 10-min rate) and parse weekly reset
    msg_3p = "HTTP 429: Third-party quota reached. Please switch to Gemini models or upgrade your subscription to increase your limits. Resets in 140h0m0s."
    assert ap.verdict(msg_3p) == "quota"
    assert ap.reset_seconds(msg_3p) == 140 * 3600

    # 2. TOS_VIOLATION must quarantine permanently and NEVER be cleared by ECS OAuth ok
    tos_msg = "PERMISSION_DENIED (code 403): This service has been disabled in this account for violation of Terms of Service."
    assert ap.permanent_block_reason(tos_msg) == "tos_violation"
    assert ap.verdict(tos_msg) == "invalid"
    ap.record("acct99", "invalid", tos_msg, c=ap.load_config(), now=now)
    row = ap.read_status()["accounts"]["acct99"]
    assert row["state"] == "invalid"
    assert row["marked_dead_reason"] == "tos_violation"
    assert row["detail"].startswith("DEAD tos_violation:")
    assert row["until"] >= now + 29 * 86400
    assert ap.local_looks_false_invalid(row) is False
    assert ap.may_clear_local_against_ecs(row, {"state": "ok", "until": 0, "last_ok": now + 100}) is False

    # 3. Capability check blocks tos_banned & subscription_required even if available_models non-empty
    cap = tmp_path / "cap.json"
    cap.write_text(json.dumps({
        "accounts": {
            "acct98": {"available_models": ["gemini-4-hydrogen-high"], "tos_banned": True},
            "acct97": {"available_models": ["gemini-3.8-flash-high"], "subscription_required": True},
        }
    }), encoding="utf-8")
    assert ap.check_antigravity_capability("acct98", cap_path=str(cap), now=now) == (False, "tos-banned")
    assert ap.check_antigravity_capability("acct97", cap_path=str(cap), now=now) == (False, "subscription-required")

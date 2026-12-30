#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sync_onboarding.py - 全机员工培训记忆库同步与分发引擎
响应管理员指示：提炼工作记忆，自动将最新的员工培训记忆文件物理同步并注入给全机所有 Bot。
"""

import os
import sys
import json
import shutil
import hashlib
import argparse
from pathlib import Path
from datetime import datetime

ROOT = Path(__file__).resolve().parents[1]
RULES_DIR = ROOT / "rules"
ONBOARDING_FILE = RULES_DIR / "ONBOARDING_MEMORY.md"
WORKSPACE_DIR = ROOT / "workspace"
WORKSPACE_BIN = WORKSPACE_DIR / "bin"
STATE_DIR = ROOT / "state"
SYNC_STATE_FILE = STATE_DIR / "onboarding_sync.json"

REQUIRED_SECTIONS = [
    "模块一：飞书知识库与文档连接体系",
    "模块二：全机 Bot 编制、账号体系、跨机分布与法定队长底账",
    "模块三：基础设施、网络拓扑与本地服务运维规程",
    "模块四：团队核心协同铁律与工作方式",
    "模块五：管理员个人侧写与协作偏好",
]

FEISHU_LINKS = [
    "https://wiki.example.com/wiki/P96gw8z45iHbBqkeuv9cWVEfnyg",
    "https://wiki.example.com/wiki/Y0a1ww9qXiOlqMkAaWccYqu4nGh",
    "https://wiki.example.com/wiki/JmOhwJ2a2icWXVkT5vfc6NhDnGb",
    "https://wiki.example.com/wiki/Ooq8wQaPWiqxWRkSWkLcWntYnlH",
]

BOT_LIST = [
    "antigravity",
    "chatgpt",
    "chatgptweb",
    "geminiweb",
    "claude",
    "cursor",
    "grokbot",
]


def load_memory() -> str:
    if not ONBOARDING_FILE.exists():
        raise FileNotFoundError(f"未找到员工培训记忆文件: {ONBOARDING_FILE}")
    return ONBOARDING_FILE.read_text(encoding="utf-8")


def check_memory(text: str) -> dict:
    results = {"ok": True, "missing_sections": [], "missing_links": []}
    for sec in REQUIRED_SECTIONS:
        if sec not in text:
            results["missing_sections"].append(sec)
            results["ok"] = False
    for link in FEISHU_LINKS:
        if link not in text:
            results["missing_links"].append(link)
            results["ok"] = False
    return results


def check_code_injections() -> dict:
    status = {
        "acp_common": False,
        "chatgptweb": False,
        "geminiweb": False,
        "grokbot": False,
    }
    acp_file = ROOT / "bin" / "acp_common.py"
    if acp_file.exists() and "ONBOARDING_MEMORY.md" in acp_file.read_text(encoding="utf-8"):
        status["acp_common"] = True

    chatgptweb_file = ROOT / "chatgptweb" / "web.py"
    if chatgptweb_file.exists() and "ONBOARDING_MEMORY.md" in chatgptweb_file.read_text(encoding="utf-8"):
        status["chatgptweb"] = True

    geminiweb_file = ROOT / "geminiweb" / "web.py"
    if geminiweb_file.exists() and "ONBOARDING_MEMORY.md" in geminiweb_file.read_text(encoding="utf-8"):
        status["geminiweb"] = True

    grokbot_file = ROOT / "grokbot" / "relay.py"
    if grokbot_file.exists() and "ONBOARDING_MEMORY.md" in grokbot_file.read_text(encoding="utf-8"):
        status["grokbot"] = True

    return status


def test_runtime_injections() -> dict:
    runtime = {
        "acp_rules_block": False,
        "chatgptweb_get_rules": False,
        "geminiweb_get_rules": False,
        "grokbot_get_memory": False,
    }
    sys.path.insert(0, str(ROOT / "bin"))
    try:
        import acp_common
        block = acp_common.rules_block("1792481706.383879", WORKSPACE_DIR)
        if "【全机员工培训记忆库（自动同步全员，每轮必读）】" in block and "模块一：飞书知识库与文档连接体系" in block:
            runtime["acp_rules_block"] = True
    except Exception as e:
        runtime["acp_rules_block_err"] = str(e)

    import importlib.util
    try:
        cweb_path = ROOT / "chatgptweb" / "web.py"
        spec = importlib.util.spec_from_file_location("chatgptweb_web", str(cweb_path))
        cweb = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cweb)
        crules = cweb.get_rules()
        if ("【全机员工培训记忆库（自动同步）】" in crules or "【全机员工培训记忆库（摘要）】" in crules) and "模块一：飞书知识库与文档连接体系" in crules:
            runtime["chatgptweb_get_rules"] = True
    except Exception as e:
        runtime["chatgptweb_get_rules_err"] = str(e)

    try:
        gweb_path = ROOT / "geminiweb" / "web.py"
        spec = importlib.util.spec_from_file_location("geminiweb_web", str(gweb_path))
        gweb = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gweb)
        grules = gweb.get_rules()
        # 测试新会话与续接会话(since存在)两种场景
        fake_thread = [
            {"user": "U12345", "ts": "100.0", "text": "第一条历史消息"},
            {"user": "U12345", "ts": "200.0", "text": "第二条新消息"}
        ]
        prompt_new = gweb.build_prompt(fake_thread, {}, "UBOT", since=None)
        prompt_cont = gweb.build_prompt(fake_thread, {}, "UBOT", since="150.0")
        has_new = "【全机员工培训记忆库（自动同步）】" in prompt_new
        has_cont = "【全机员工培训记忆库（自动同步）】" in prompt_cont
        if "【全机员工培训记忆库（自动同步）】" in grules and has_new and has_cont:
            runtime["geminiweb_get_rules"] = True
        else:
            runtime["geminiweb_get_rules_err"] = f"has_new={has_new}, has_cont={has_cont}"
    except Exception as e:
        runtime["geminiweb_get_rules_err"] = str(e)

    try:
        sys.path.insert(0, str(ROOT / "grokbot"))
        grok_path = ROOT / "grokbot" / "relay.py"
        spec = importlib.util.spec_from_file_location("grokbot_relay", str(grok_path))
        grok = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(grok)
        gmem = grok.get_onboarding_memory()
        if gmem and "模块一：飞书知识库与文档连接体系" in gmem:
            runtime["grokbot_get_memory"] = True
        else:
            runtime["grokbot_get_memory_err"] = f"len={len(gmem)}"
    except Exception as e:
        runtime["grokbot_get_memory_err"] = str(e)

    return runtime


def sync_all() -> dict:
    mem_text = load_memory()
    chk = check_memory(mem_text)
    if not chk["ok"]:
        return {"ok": False, "reason": f"记忆文件内容校验未通过: {chk}"}

    # 1. 物理分发至工作区与各 Bot 运行环境
    copied_files = []
    
    # 复制到 workspace/ONBOARDING_MEMORY.md
    target_ws = WORKSPACE_DIR / "ONBOARDING_MEMORY.md"
    target_ws.write_text(mem_text, encoding="utf-8")
    copied_files.append(str(target_ws))

    # 复制到 workspace/team/onboarding/ONBOARDING_MEMORY.md
    ws_rules = WORKSPACE_DIR / "rules"
    ws_rules.mkdir(parents=True, exist_ok=True)
    target_ws_rules = ws_rules / "ONBOARDING_MEMORY.md"
    target_ws_rules.write_text(mem_text, encoding="utf-8")
    copied_files.append(str(target_ws_rules))

    # 2. 物理同步 bin/ 到 workspace/bin/（确保 Claude 等被限制在 workspace 的 Bot 拥有完全一致的最新二进制）
    WORKSPACE_BIN.mkdir(parents=True, exist_ok=True)
    bin_files_to_sync = [
        "sync_onboarding.py",
        "acp_common.py",
        "debate.py",
        "progress_bar.py",
        "thread_index.py",
    ]
    synced_bin = []
    for fname in bin_files_to_sync:
        src = ROOT / "bin" / fname
        dst = WORKSPACE_BIN / fname
        if src.exists():
            shutil.copy2(src, dst)
            dst.chmod(0o755)
            synced_bin.append(str(dst))

    # 3. 校验全链路代码注入
    code_inj = check_code_injections()
    all_code_injected = all(code_inj.values())

    # 4. 运行时端到端动态注入测试
    runtime_inj = test_runtime_injections()
    all_runtime_ok = all(
        v is True for k, v in runtime_inj.items() if not k.endswith("_err")
    )

    # 5. 守护服务平滑热重载（确保运行中实例 100% 载入最新注入代码）
    reloaded_services = []
    services_to_reload = [
        "openab-grokbot.service",
        "openab-grokbot@pro1.service",
        "openab-grokbot@pro2.service",
        "openab-grokbot@pro3.service",
        "openab-chatgptweb@chatgpt-web1.service",
        "openab-geminiweb@gemini-web1.service",
    ]
    sys_env = os.environ.copy()
    sys_env["XDG_RUNTIME_DIR"] = "/run/user/1000"
    sys_env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/run/user/1000/bus"
    import subprocess
    for svc in services_to_reload:
        chk_cmd = ["systemctl", "--user", "is-active", svc]
        if subprocess.run(chk_cmd, env=sys_env, capture_output=True, text=True).returncode == 0:
            re_cmd = ["systemctl", "--user", "restart", svc]
            if subprocess.run(re_cmd, env=sys_env, capture_output=True).returncode == 0:
                reloaded_services.append(svc)

    # 6. 状态存证记录
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    sha = hashlib.sha256(mem_text.encode("utf-8")).hexdigest()[:16]
    state_payload = {
        "sync_at": datetime.now().isoformat(),
        "memory_sha": sha,
        "memory_file": str(ONBOARDING_FILE),
        "memory_bytes": len(mem_text.encode("utf-8")),
        "copied_targets": copied_files,
        "synced_bin_files": synced_bin,
        "code_injections": code_inj,
        "runtime_injections": runtime_inj,
        "reloaded_services": reloaded_services,
        "covered_bots": BOT_LIST,
        "ok": chk["ok"] and all_code_injected and all_runtime_ok,
    }
    SYNC_STATE_FILE.write_text(json.dumps(state_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    return state_payload


def main():
    parser = argparse.ArgumentParser(description="员工培训记忆库自动同步分发引擎")
    parser.add_argument("--check", action="store_true", help="校验员工培训记忆库内容完整度与注入链路")
    parser.add_argument("--sync", action="store_true", help="执行全员物理同步分发、镜像与生效核验")
    parser.add_argument("--json", action="store_true", help="输出 JSON 格式")
    args = parser.parse_args()

    if args.check:
        try:
            mem = load_memory()
            chk = check_memory(mem)
            code_inj = check_code_injections()
            runtime_inj = test_runtime_injections()
            ok = chk["ok"] and all(code_inj.values()) and all(
                v is True for k, v in runtime_inj.items() if not k.endswith("_err")
            )
            status = {
                "ok": ok,
                "sections_ok": len(chk["missing_sections"]) == 0,
                "links_ok": len(chk["missing_links"]) == 0,
                "code_injections": code_inj,
                "runtime_injections": runtime_inj,
                "missing_sections": chk["missing_sections"],
                "missing_links": chk["missing_links"],
            }
            if args.json:
                print(json.dumps(status, ensure_ascii=False, indent=2))
            else:
                if status["ok"]:
                    print("🟢 员工培训记忆库核验通过（四大核心模块完备，飞书链接完整，全员ACP/Web分流注入链路全部就绪）")
                else:
                    print(f"🔴 员工培训记忆库核验未通过: {status}")
            sys.exit(0 if status["ok"] else 1)
        except Exception as e:
            print(f"🔴 检查失败: {e}", file=sys.stderr)
            sys.exit(1)

    # 默认或 --sync
    res = sync_all()
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        if res["ok"]:
            print("🟢 全机员工培训记忆库已成功完成物理分发与全员同步！")
            print(f"• 权威记忆源: {res['memory_file']} (sha={res['memory_sha']})")
            print(f"• 物理分发目标: {len(res['copied_targets'])} 个文件")
            print(f"• 镜像同步工具: {len(res['synced_bin_files'])} 个脚本")
            print(f"• 全链路注入核验: ACP={res['code_injections']['acp_common']} / ChatGPT-Web={res['code_injections']['chatgptweb']} / Gemini-Web={res['code_injections']['geminiweb']} / Grokbot={res['code_injections']['grokbot']}")
            print(f"• 运行时端到端回测: ACP={res['runtime_injections']['acp_rules_block']} / ChatGPT-Web={res['runtime_injections']['chatgptweb_get_rules']} / Gemini-Web={res['runtime_injections']['geminiweb_get_rules']} / Grokbot={res['runtime_injections']['grokbot_get_memory']}")
            print(f"• 全覆盖 Bot 列表: {', '.join(res['covered_bots'])}")
        else:
            print(f"🔴 同步分发失败: {res}")
    sys.exit(0 if res["ok"] else 1)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Antigravity shared-egress healer.

1. 业务层健康探测：通过真实 Antigravity API 调用判定节点是否被 Google 封锁。
2. 动态节点发现：通过 Clash REST / Unix Socket 动态拉取当前订阅中的实际节点，按延迟优选。
3. 破除死锁：遭遇 location 风控时自动接管坏节点并切换至绿色节点。
4. 闭环解冻：切换成功后自动解除 accounts-status.json 中的 location 假冷却。
"""
from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(os.environ.get("OPENAB_HOME") or "/home/ubuntu/ai-group-chat")
AGY = ROOT / "bots" / "antigravity"
if not (AGY / "pool.py").exists():
    AGY = ROOT / "agy"
STATE_DIR = AGY / "state" / "keepalive"
HEALTH_FILE = STATE_DIR / "egress_health.json"
PIN_FILE = STATE_DIR / "EGRESS_PIN.json"
ACCOUNTS_FILE = AGY / "state" / "accounts-status.json"
LOG_FILE = ROOT / "runtime" / "logs" / "agy-egress-heal.log"

SOCK = Path(
    os.environ.get(
        "MIHOMO_SOCK",
        str(Path.home() / ".local/share/io.github.clash-verge-rev.clash-verge-rev/verge-mihomo.sock"),
    )
)
CLASH_API = os.getenv("CLASH_API", "http://127.0.0.1:9097")
PROXY = os.environ.get("BOTS_PROXY") or os.environ.get("https_proxy") or "http://127.0.0.1:7890"

PROBE_ACCOUNT = os.getenv("AGY_PROBE_ACCOUNT", "acct11")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("agy_egress_heal")


def log(msg: str) -> None:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_FILE, "a", encoding="utf-8") as fh:
        fh.write(time.strftime("%F %T ") + msg + "\n")


def _clash_secret() -> str:
    sec = os.getenv("CLASH_SECRET", "")
    if sec:
        return sec
    cfg = Path.home() / ".local/share/io.github.clash-verge-rev.clash-verge-rev/clash-verge.yaml"
    if cfg.exists():
        try:
            for line in cfg.read_text(encoding="utf-8").splitlines():
                if line.strip().startswith("secret:"):
                    return line.split(":", 1)[1].strip().strip("\"'")
        except Exception:
            pass
    return "set-your-secret"


def http_unix(method: str, path: str, body=None) -> tuple[int, str]:
    sec = _clash_secret()
    # 1. Prefer HTTP endpoint (standard keepalive & non-blocking)
    try:
        url = f"{CLASH_API}{path}"
        data_b = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data_b else {}
        if sec:
            headers["Authorization"] = f"Bearer {sec}"
        req = urllib.request.Request(url, data=data_b, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=3) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, str(e)
    except Exception:
        pass

    # 2. Unix socket fallback
    if SOCK.exists():
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(3)
            s.connect(str(SOCK))
            payload = b"" if body is None else json.dumps(body).encode("utf-8")
            crlf = chr(13) + chr(10)
            req = [f"{method} {path} HTTP/1.1", "Host: localhost", "Connection: close"]
            if sec:
                req.append(f"Authorization: Bearer {sec}")
            if payload:
                req += ["Content-Type: application/json", f"Content-Length: {len(payload)}"]
            s.sendall((crlf.join(req) + crlf + crlf).encode("utf-8") + payload)
            data = b""
            sep = (crlf + crlf).encode("utf-8")
            while True:
                chunk = s.recv(16384)
                if not chunk:
                    break
                data += chunk
                if sep in data:
                    head, body_b = data.split(sep, 1)
                    for h in head.decode(errors="ignore").split(crlf):
                        if h.lower().startswith("content-length:"):
                            try:
                                cl = int(h.split(":")[1].strip())
                                if len(body_b) >= cl:
                                    s.close()
                                    return 200, body_b.decode("utf-8", errors="replace")
                            except Exception:
                                pass
            s.close()
            head, _, body_b = data.partition(sep)
            headers = head.decode(errors="replace").split(crlf)
            status_line = headers[0] if headers else "HTTP/1.1 500 ERR"
            status_code = int(status_line.split()[1]) if len(status_line.split()) > 1 else 500
            return status_code, body_b.decode("utf-8", errors="replace")
        except Exception as e:
            return -1, str(e)
    return -1, "no connection"


def get_current_node() -> str:
    st, data = http_unix("GET", "/proxies/GLOBAL")
    if st == 200:
        try:
            return json.loads(data).get("now", "")
        except Exception:
            pass
    return ""


def switch_node(node: str) -> bool:
    path = "/proxies/" + urllib.parse.quote("GLOBAL", safe="")
    st, resp = http_unix("PUT", path, {"name": node})
    return st in (200, 204)


def probe_ipinfo() -> dict:
    out = {"ok": False, "country": "", "ip": "", "org": "", "city": ""}
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": PROXY, "https": PROXY})
    )
    # Source 1: ipinfo.io
    try:
        with opener.open("https://ipinfo.io/json", timeout=5) as r:
            data = json.loads(r.read().decode("utf-8"))
        if data.get("ip"):
            out.update(
                ok=True,
                country=str(data.get("country") or "").upper(),
                ip=str(data.get("ip") or ""),
                org=str(data.get("org") or ""),
                city=str(data.get("city") or ""),
            )
            return out
    except Exception:
        pass

    # Source 2: ip-api.com
    try:
        with opener.open("http://ip-api.com/json", timeout=5) as r:
            data = json.loads(r.read().decode("utf-8"))
        if data.get("query"):
            out.update(
                ok=True,
                country=str(data.get("countryCode") or "").upper(),
                ip=str(data.get("query") or ""),
                org=str(data.get("org") or data.get("isp") or ""),
                city=str(data.get("city") or ""),
            )
            return out
    except Exception:
        pass

    # Source 3: api.ip.sb/geoip
    try:
        req = urllib.request.Request("https://api.ip.sb/geoip", headers={"User-Agent": "Mozilla/5.0"})
        with opener.open(req, timeout=5) as r:
            data = json.loads(r.read().decode("utf-8"))
        if data.get("ip"):
            out.update(
                ok=True,
                country=str(data.get("country_code") or data.get("country") or "").upper(),
                ip=str(data.get("ip") or ""),
                org=str(data.get("organization") or data.get("isp") or ""),
                city=str(data.get("city") or ""),
            )
            return out
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


_IPV4_RE = re.compile(
    r"^(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)$"
)
_IPV6_RE = re.compile(r"^[0-9a-fA-F:]+$")


def ip_format_ok(ip: str) -> bool:
    ip = (ip or "").strip()
    if not ip:
        return False
    if _IPV4_RE.match(ip):
        return True
    # 粗检 IPv6：至少含一个冒号且字符合法、长度受限
    return (":" in ip) and bool(_IPV6_RE.match(ip)) and 2 <= len(ip) <= 45


def egress_verified_us(ip_info: dict | None) -> bool:
    """本轮出口探测必须 ok + US + 非空且格式有效的 IP。禁止读 EGRESS_PIN 历史 verified。"""
    if not isinstance(ip_info, dict):
        return False
    country = str(ip_info.get("country") or "").upper()
    ip = str(ip_info.get("ip") or "").strip()
    return bool(ip_info.get("ok") is True and country == "US" and ip_format_ok(ip))


def health_doc_fully_verified(doc: dict | None) -> bool:
    """历史 healed/ok 若 egress 空/429，一律不算恢复。"""
    if not isinstance(doc, dict):
        return False
    if doc.get("status") not in ("healed", "ok"):
        return False
    return egress_verified_us(doc.get("egress") or {})


def _egress_public(ip_info: dict) -> dict:
    """stdout / health 对外字段：强制带 ok，供 agy_acp 严格判定。"""
    return {
        "ok": bool(ip_info.get("ok") is True),
        "country": str(ip_info.get("country") or "").upper(),
        "ip": str(ip_info.get("ip") or "").strip(),
        "org": str(ip_info.get("org") or ""),
        "city": str(ip_info.get("city") or ""),
    }


def ensure_probe_auth() -> None:
    pull_script = AGY / "bin" / "pull_auth_from_server.sh"
    if pull_script.exists():
        try:
            subprocess.run([str(pull_script), PROBE_ACCOUNT], capture_output=True, timeout=10)
        except Exception:
            pass


def probe_antigravity(node: str | None = None) -> tuple[bool, str]:
    """真实业务探针：验证当前出口（或指定节点）能否通过 Google Antigravity 资格检验。"""
    if node:
        if not switch_node(node):
            return False, f"switch to {node} failed"
        time.sleep(1.0)

    env = os.environ.copy()
    env["HOME"] = str(AGY / "homes" / PROBE_ACCOUNT)
    env["http_proxy"] = PROXY
    env["https_proxy"] = PROXY

    agy_bin = Path.home() / ".local" / "bin" / "agy"
    if not agy_bin.exists():
        agy_bin = Path("/home/ubuntu/.local/bin/agy")

    try:
        res = subprocess.run([
            str(agy_bin),
            "-p", "Reply 1",
            "--model", "gemini-3.8-flash-high",
            "--disable-slash-commands",
            "--dangerously-skip-permissions"
        ], capture_output=True, text=True, env=env, timeout=30)
        err = (res.stderr or "").strip()
        out = (res.stdout or "").strip()
        if res.returncode == 0 or "1" in out:
            return True, "ok"
        if "Individual quota reached" in err or "quota" in err.lower():
            return True, "ok"
        if "Eligibility check failed" in err or "not eligible for Antigravity" in err:
            return False, "location_blocked"
        if "User location is not supported" in err or "code 400" in err:
            return False, "location_blocked"
        return False, err[:100]
    except subprocess.TimeoutExpired:
        return False, "timeout"
    except Exception as e:
        return False, str(e)


def get_alive_us_candidates() -> list[tuple[str, int]]:
    """从 Clash 中动态发现所有存活的美国节点，并按真实延迟排序。"""
    st, data = http_unix("GET", "/proxies")
    if st != 200:
        return []
    try:
        proxies = json.loads(data).get("proxies", {})
    except Exception:
        return []

    # 优先挑选美国节点（Google Antigravity 最高可用区）
    us_nodes = [
        k for k in proxies.keys()
        if ("美国" in k or "US" in k)
        and proxies[k].get("type") not in ("Selector", "URLTest", "Fallback", "Direct", "Reject")
        and not k.startswith("DIRECT") and not k.startswith("REJECT")
    ]

    candidates = []
    for n in us_nodes:
        enc = urllib.parse.quote(n, safe="")
        url = f"/proxies/{enc}/delay?url=https://www.gstatic.com/generate_204&timeout=2000"
        c_st, c_data = http_unix("GET", url)
        if c_st == 200:
            try:
                d = json.loads(c_data).get("delay", 9999)
                candidates.append((n, d))
            except Exception:
                pass

    # 优先标准倍率/高质节点（排除 0.1 倍限速节点），再按延迟升序
    candidates.sort(key=lambda x: (1 if "0.1" in x[0] else 0, x[1]))
    return candidates[:5]


def _is_egress_location_cool(det: str) -> bool:
    low = str(det or "").lower()
    if "not eligible for antigravity" in low or "real-test ineligible" in low or "ineligible-for-antigravity" in low:
        return False
    return "location" in low or "unsupported_location" in low


def location_cooled_accounts() -> list[str]:
    """读取 accounts-status.json 中真正因出口地区风控处于冷却的账号（排除账号自身无资格）。"""
    if not ACCOUNTS_FILE.exists():
        return []
    try:
        st = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8"))
        now = time.time()
        cooled = []
        for name, s in (st.get("accounts") or {}).items():
            if not isinstance(s, dict):
                continue
            if float(s.get("until") or 0) > now and _is_egress_location_cool(s.get("detail") or ""):
                cooled.append(name)
        return cooled
    except Exception:
        return []


def clear_location_cools() -> list[str]:
    """解除因出口地区风控被误伤的账号冷却：逐号真实发消息拿到模型回复后才允许标回 ok。"""
    candidates = location_cooled_accounts()
    if not candidates:
        return []
    sys.path.insert(0, str(AGY))
    sys.path.insert(0, str(AGY / "bin"))
    try:
        import verify_real_reply as vrr
        cleared = []
        for name in candidates:
            res = vrr.verify_account(name, pull_ecs=False, quick=True)
            if res.get("working_models"):
                cleared.append(name)
        return cleared
    except Exception as e:
        logger.error("clear_location_cools real-verify failed: %s", e)
        return []


def save_pin(
    node: str,
    ip: str = "",
    country: str = "US",
    reason: str = "",
    *,
    verified: bool = False,
) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    doc = {
        "pinned": True,
        "mode": "global",
        "node": node,
        "observed_ip": ip,
        "observed_loc": country,
        "forbid_agy_egress_heal_switch": False,
        "pinned_at": time.time(),
        "pinned_by": "agy_egress_heal",
        "reason": reason or "auto-switched to verified Antigravity US node",
        "verified": bool(verified),
    }
    PIN_FILE.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")



# ---------------------------------------------------------------------------
# Clash Verge auto-update guard: ensure mixed-port=7890 and mode=global
# When Clash Verge reloads a subscription, it may reset mixed-port and mode
# from the remote profile, breaking the local proxy at 127.0.0.1:7890.
# ---------------------------------------------------------------------------

REQUIRED_PORT = int(os.getenv("CLASH_REQUIRED_PORT", "7890"))
REQUIRED_MODE = os.getenv("CLASH_REQUIRED_MODE", "global")


def ensure_clash_port_mode() -> bool:
    """Check and restore mixed-port and mode via Clash REST API.
    Returns True if a fix was applied (or already correct).
    """
    st, data = http_unix("GET", "/configs")
    if st != 200:
        logger.warning("ensure_clash_port_mode: cannot read /configs (status=%s)", st)
        return False
    try:
        cfg = json.loads(data)
    except Exception:
        logger.warning("ensure_clash_port_mode: bad JSON from /configs")
        return False
    cur_port = cfg.get("mixed-port", 0)
    cur_mode = cfg.get("mode", "")
    need_fix = {}
    if cur_port != REQUIRED_PORT:
        need_fix["mixed-port"] = REQUIRED_PORT
    if cur_mode != REQUIRED_MODE:
        need_fix["mode"] = REQUIRED_MODE
    if not need_fix:
        return True
    logger.warning(
        "ensure_clash_port_mode: fixing %s (was port=%s mode=%s)",
        need_fix, cur_port, cur_mode,
    )
    log(f"clash_port_mode_fix applied={need_fix} was_port={cur_port} was_mode={cur_mode}")
    st2, _ = http_unix("PATCH", "/configs", need_fix)
    if st2 not in (200, 204):
        logger.error("ensure_clash_port_mode: PATCH /configs failed (status=%s)", st2)
        return False
    logger.info("ensure_clash_port_mode: restored port=%s mode=%s", REQUIRED_PORT, REQUIRED_MODE)
    return True



HEAL_LOCK = Path("/tmp/agy_egress_heal.lock")


def _heal_locked(force: bool = False) -> bool:
    # First, ensure Clash Verge has not drifted port or mode
    ensure_clash_port_mode()
    now = time.time()
    cur_node = get_current_node()
    loc_cooled = location_cooled_accounts()
    storm = len(loc_cooled) >= 2

    # 如果当前节点没有报错且未强制要求自愈，先测试当前节点
    # 门禁：Antigravity 探针通过 + 出口 IP/国家可观测且为 US，才算健康并允许解冻。
    is_healthy = False
    ip_info_cur: dict = {}
    if cur_node and not storm and not force:
        ok_probe, why = probe_antigravity()
        if ok_probe:
            ip_info_cur = probe_ipinfo()
            if egress_verified_us(ip_info_cur):
                is_healthy = True
            else:
                logger.warning(
                    "Current node [%s] AGY probe ok but egress unverified (%s); will not clear cools",
                    cur_node,
                    ip_info_cur.get("error") or ip_info_cur,
                )
                log(f"egress_unverified cur_node={cur_node} ipinfo={ip_info_cur}")

    if is_healthy:
        logger.info(
            "Current node [%s] is healthy (%s, %s)",
            cur_node,
            ip_info_cur.get("ip"),
            ip_info_cur.get("country"),
        )
        # 先落盘验证通过、cleared=[]；解冻必须是最后一步（议题一）。
        eg_pub = _egress_public(ip_info_cur)
        HEALTH_FILE.write_text(json.dumps({
            "ts": now,
            "status": "ok",
            "node": cur_node,
            "egress": eg_pub,
            "location_cooled": loc_cooled,
            "cleared_accounts": [],
            "gates": {"agy_probe": True, "egress_us": True},
        }, ensure_ascii=False, indent=2))
        cleared: list[str] = []
        if loc_cooled:
            cleared = clear_location_cools()
            HEALTH_FILE.write_text(json.dumps({
                "ts": time.time(),
                "status": "ok",
                "node": cur_node,
                "egress": eg_pub,
                "location_cooled": loc_cooled,
                "cleared_accounts": cleared,
                "gates": {"agy_probe": True, "egress_us": True},
            }, ensure_ascii=False, indent=2))
        print(json.dumps({"status": "healed", "node": cur_node, "cleared": cleared, "egress": eg_pub, "gates": {"agy_probe": True, "egress_us": True}}, ensure_ascii=False))
        return True

    logger.warning("Egress heal triggered: cur_node=%s, storm=%s (cooled=%s), force=%s", cur_node, storm, loc_cooled, force)
    log(f"egress_heal start cur_node={cur_node} storm={storm} cooled={loc_cooled} force={force}")

    ensure_probe_auth()

    # 动态拉取当前订阅中的存活美国节点
    candidates = get_alive_us_candidates()
    if not candidates:
        logger.error("No alive US candidates found in Clash!")
        log("No alive US candidates found in Clash!")
        HEALTH_FILE.write_text(json.dumps({
            "ts": time.time(),
            "status": "failed",
            "reason": "no_alive_us_candidates",
            "node": cur_node,
            "location_cooled": loc_cooled,
        }, ensure_ascii=False, indent=2))
        return False

    # 顺序测试延迟最低的候选节点
    last_unverified: dict | None = None
    for node, delay in candidates:
        logger.info("Testing candidate node [%s] (delay=%dms)...", node, delay)
        ok_test, reason = probe_antigravity(node)
        if not ok_test:
            logger.warning("Candidate node [%s] failed Antigravity check: %s", node, reason)
            continue

        ip_info = probe_ipinfo()
        if not egress_verified_us(ip_info):
            # AGY 探针偶发通过不足以证明出口恢复；禁止写 healed / 禁止解冻。
            logger.warning(
                "Candidate [%s] AGY probe ok but egress unverified (%s); skip clear/healed",
                node,
                ip_info.get("error") or ip_info,
            )
            log(f"probe_ok_egress_unverified node={node} delay={delay}ms ipinfo={ip_info}")
            save_pin(
                node,
                ip=str(ip_info.get("ip") or ""),
                country=str(ip_info.get("country") or "") or "US",
                reason=f"probe ok but egress unverified; from {cur_node}",
                verified=False,
            )
            last_unverified = {
                "ts": time.time(),
                "status": "probe_ok_egress_unverified",
                "switched_to": node,
                "delay_ms": delay,
                "egress": ip_info,
                "cleared_accounts": [],
                "gates": {"agy_probe": True, "egress_us": False},
                "location_cooled": location_cooled_accounts(),
            }
            HEALTH_FILE.write_text(json.dumps(last_unverified, ensure_ascii=False, indent=2))
            print(json.dumps({
                "status": "probe_ok_egress_unverified",
                "node": node,
                "cleared": [],
                "egress": ip_info,
            }, ensure_ascii=False))
            continue

        logger.info("Found fully verified Antigravity US egress node: [%s]!", node)
        eg_pub = _egress_public(ip_info)
        # 钉 pin / 写 health 均在解冻之前；解冻绝对最后（议题一）。
        # 不读取旧 EGRESS_PIN.verified 作为本轮依据。
        save_pin(
            node,
            ip=eg_pub["ip"],
            country="US",
            reason=f"auto heal switched from {cur_node}",
            verified=True,
        )
        HEALTH_FILE.write_text(json.dumps({
            "ts": time.time(),
            "status": "healed",
            "switched_to": node,
            "delay_ms": delay,
            "egress": eg_pub,
            "cleared_accounts": [],
            "gates": {"agy_probe": True, "egress_us": True},
        }, ensure_ascii=False, indent=2))
        # 最后一步才解冻；失败则保持冷却，不清账、不算放行完成。
        cleared = clear_location_cools()
        HEALTH_FILE.write_text(json.dumps({
            "ts": time.time(),
            "status": "healed",
            "switched_to": node,
            "delay_ms": delay,
            "egress": eg_pub,
            "cleared_accounts": cleared,
            "gates": {"agy_probe": True, "egress_us": True},
        }, ensure_ascii=False, indent=2))
        log(f"heal success switched_to={node} delay={delay}ms cleared={cleared} ip={eg_pub.get('ip')}")
        print(json.dumps({
            "status": "healed",
            "node": node,
            "cleared": cleared,
            "egress": eg_pub,
            "gates": {"agy_probe": True, "egress_us": True},
        }, ensure_ascii=False))
        return True

    if last_unverified is not None:
        logger.error("AGY probe passed on some nodes but egress never verified US/IP; not clearing cools")
        log("All candidates: probe_ok_egress_unverified; refused healed/clear")
        print(json.dumps({"status": "probe_ok_egress_unverified", "cleared": []}, ensure_ascii=False))
        return False

    logger.error("All alive candidate nodes failed Antigravity check!")
    log("All alive candidate nodes failed Antigravity check!")
    HEALTH_FILE.write_text(json.dumps({
        "ts": time.time(),
        "status": "failed",
        "reason": "all_candidates_agy_probe_failed",
        "node": cur_node,
        "location_cooled": location_cooled_accounts(),
    }, ensure_ascii=False, indent=2))
    return False



def heal(force: bool = False) -> bool:
    lock_fd = None
    try:
        lock_fd = open(HEAL_LOCK, "w")
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        if HEALTH_FILE.exists():
            try:
                hf = json.loads(HEALTH_FILE.read_text("utf-8"))
                if health_doc_fully_verified(hf) and (time.time() - float(hf.get("ts", 0))) < 25:
                    ok_quick, _ = probe_antigravity()
                    if ok_quick:
                        clear_location_cools()
                        print(json.dumps({
                            "status": "healed",
                            "node": hf.get("switched_to") or hf.get("node"),
                            "cleared": [],
                            "egress": hf.get("egress"),
                            "gates": {"agy_probe": True, "egress_us": True},
                        }, ensure_ascii=False))
                        return True
            except Exception:
                pass
        return _heal_locked(force=force)
    finally:
        if lock_fd:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
                lock_fd.close()
            except Exception:
                pass


if __name__ == "__main__":

    force_run = "--force" in sys.argv
    success = heal(force=force_run)
    sys.exit(0 if success else 1)

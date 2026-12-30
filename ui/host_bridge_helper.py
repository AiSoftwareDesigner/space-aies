#!/usr/bin/env python3
"""Server-side DSH Gateway (:8791) -> ThinkBook Local Host Bridge helpers."""
from __future__ import annotations

import base64
import json
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DSH_GATEWAY_URL = "http://127.0.0.1:8791"
_TB_STATUS_LOCK = threading.Lock()
_TB_STATUS_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_TB_STATUS_TTL = 20.0


def _dsh_post(route: str, payload: dict[str, Any], timeout: float = 10.0) -> dict[str, Any]:
    req = urllib.request.Request(
        f"{DSH_GATEWAY_URL}{route}",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _dsh_get(route: str, timeout: float = 3.0) -> dict[str, Any]:
    with urllib.request.urlopen(f"{DSH_GATEWAY_URL}{route}", timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def dsh_run_thinkbook(cmd: list[str], *, cwd: str = "/home/ubuntu", timeout_sec: float = 25.0) -> dict[str, Any]:
    """Execute argv command on ThinkBook via leishen DSH Gateway :8791 and wait for completion."""
    sub = _dsh_post(
        "/v1/run",
        {"cmd": cmd, "target_host": "thinkbook", "cwd": cwd, "timeout": max(3, int(timeout_sec))},
        timeout=8.0,
    )
    tid = str(sub.get("task_id") or "")
    if not tid:
        raise RuntimeError(f"DSH /v1/run returned no task_id: {sub}")

    deadline = time.time() + timeout_sec + 8.0
    while time.time() < deadline:
        st = _dsh_post("/v1/task_status", {"task_id": tid}, timeout=6.0)
        status = str(st.get("status") or "")
        if status == "done":
            res = st.get("result") or {}
            return {
                "ok": int(res.get("exit_code", 1)) == 0,
                "exit_code": int(res.get("exit_code", 1)),
                "stdout": str(res.get("stdout") or ""),
                "stderr": str(res.get("stderr") or ""),
                "host": str(res.get("host") or "thinkbook"),
                "timeout": bool(res.get("timeout", False)),
            }
        if status in ("error", "cancelled", "interrupted"):
            raise RuntimeError(str(st.get("error") or f"DSH task {status}"))
        time.sleep(0.25)
    raise TimeoutError(f"DSH task timed out on ThinkBook: {tid}")


def _run_thinkbook_py(code: str, *, payload: dict[str, Any] | None = None, timeout_sec: float = 25.0) -> dict[str, Any]:
    b_code = base64.b64encode(code.encode("utf-8")).decode("ascii")
    b_arg = base64.b64encode(json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")).decode("ascii")
    launcher = (
        "PY=$(command -v /home/linuxbrew/.linuxbrew/bin/python3 || command -v python3); "
        f"exec \"$PY\" -c \"import base64; exec(base64.b64decode('{b_code}').decode('utf-8'))\" '{b_arg}'"
    )
    res = dsh_run_thinkbook(["bash", "-lc", launcher], timeout_sec=timeout_sec)
    raw = (res.get("stdout") or "").strip().splitlines()
    last = raw[-1].strip() if raw else ""
    try:
        parsed = json.loads(last) if last else {}
    except json.JSONDecodeError:
        parsed = {}
    if not res.get("ok") and not parsed:
        raise RuntimeError(res.get("stderr") or res.get("stdout") or f"ThinkBook exit {res.get('exit_code')}")
    return parsed if parsed else res


def probe_thinkbook_status(force: bool = False) -> dict[str, Any]:
    """Check DSH :8791 health and query ThinkBook :8046 companion + Chrome profile metadata."""
    now = time.time()
    if not force:
        with _TB_STATUS_LOCK:
            cached = _TB_STATUS_CACHE.get("data")
            if cached is not None and (now - float(_TB_STATUS_CACHE.get("ts") or 0.0)) < _TB_STATUS_TTL:
                return dict(cached, cached=True)

    try:
        h = _dsh_get("/health", timeout=2.0)
        dsh_ok = bool(h.get("ok"))
    except Exception as exc:
        return {"ok": False, "dsh_online": False, "thinkbook_reachable": False, "error": f"DSH :8791 offline: {exc}"}
    if not dsh_ok:
        return {"ok": False, "dsh_online": False, "thinkbook_reachable": False, "error": "DSH :8791 unhealthy"}

    script = """
import json, sys, urllib.request
req_data = {}
info = {"ok": False, "companion_online": False}
try:
    req = urllib.request.Request("http://127.0.0.1:8046/local/agent-info", headers={"X-Local-UI-Request": "1", "Origin": "http://127.0.0.1:8090"})
    with urllib.request.urlopen(req, timeout=2.5) as r:
        info = json.loads(r.read().decode("utf-8"))
        info["companion_online"] = True
except Exception as exc:
    info["companion_error"] = str(exc)
try:
    import os, socket, sys as _s
    for cand_bin in (os.path.expanduser("~/.local/bin"), os.path.expanduser("~/softwares/antigravity-skills/ai-account-vault/bin")):
        if os.path.isdir(cand_bin) and cand_bin not in _s.path:
            _s.path.insert(0, cand_bin)
    import host_companion
    info["hostname"] = socket.gethostname()
    info["platform"] = _s.platform
    info["capabilities"] = host_companion.capabilities_summary()
    info["chrome_profiles"] = host_companion.scan_chrome_profiles()
    apps_snap = host_companion.inspect_all_local_apps()
    info["cockpit_installed"] = bool(apps_snap.get("cockpit_installed"))
    info["apps"] = apps_snap.get("apps") or {}
    info["ok"] = True
except Exception as e2:
    info["fallback_error"] = str(e2)
print(json.dumps(info, ensure_ascii=False))
"""
    try:
        tb = _run_thinkbook_py(script, timeout_sec=15.0)
        result = {
            "ok": True,
            "dsh_online": True,
            "thinkbook_reachable": True,
            "companion_online": bool(tb.get("companion_online")),
            "hostname": tb.get("hostname") or "workstation-01",
            "platform": tb.get("platform") or "linux",
            "capabilities": tb.get("capabilities") or {},
            "chrome_profiles": tb.get("chrome_profiles") or [],
            "live_email": tb.get("live_email") or "",
            "live_logged_in": bool(tb.get("live_logged_in")),
            "cockpit_installed": bool(tb.get("cockpit_installed")),
            "apps": tb.get("apps") or {},
            "companion_error": tb.get("companion_error") or "",
        }
        with _TB_STATUS_LOCK:
            _TB_STATUS_CACHE["ts"] = time.time()
            _TB_STATUS_CACHE["data"] = result
        return result
    except Exception as exc:
        return {
            "ok": False,
            "dsh_online": True,
            "thinkbook_reachable": False,
            "error": str(exc),
        }


def bootstrap_thinkbook_companion(server_origin: str) -> dict[str, Any]:
    """Auto-install/update Companion + Native Messaging Host on ThinkBook via DSH :8791."""
    origin = server_origin.rstrip("/")
    cmd = (
        f"(curl -fsSL '{origin}/api/bootstrap/companion.sh' -o /tmp/agui_companion_install.sh "
        "|| curl -fsSL 'http://100.64.0.10:8090/api/bootstrap/companion.sh' -o /tmp/agui_companion_install.sh) "
        "&& bash /tmp/agui_companion_install.sh"
    )
    res = dsh_run_thinkbook(["bash", "-lc", cmd], timeout_sec=60.0)
    return {
        "ok": bool(res.get("ok")),
        "exit_code": res.get("exit_code"),
        "output": (res.get("stdout") or "")[-2000:],
        "stderr": (res.get("stderr") or "")[-1000:],
    }


def extract_and_import_from_thinkbook(
    *,
    pool: str,
    profile: str,
    email: str,
    note: str,
    account: str,
    server_origin: str,
    ui_token: str,
) -> dict[str, Any]:
    """Ask ThinkBook via DSH to extract Chrome cookies locally and POST directly to master UI without logging secrets."""
    script = """
import base64, json, os, sys, urllib.error, urllib.parse, urllib.request
args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
sys.path.insert(0, os.path.expanduser("~/.local/bin"))
import host_companion

res = host_companion.extract_chrome_cookies(
    args["pool"],
    profile=args.get("profile") or "",
    cookies_path=args.get("cookies_path") or "",
    browser=args.get("browser") or "",
)
payload = {
    "email": (args.get("email") or res.get("email") or "").strip(),
    "account": (args.get("account") or "").strip(),
    "note": (args.get("note") or f"ThinkBook Chrome ({res.get('profile')})").strip(),
    "info_json": res["storage_state"],
    "backup": True,
}
hdrs = {"Content-Type": "application/json"}
if args.get("ui_token"):
    hdrs["Authorization"] = "Bearer " + args["ui_token"]
data_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
imported = None
last_err = ""
for origin in (args["server_origin"].rstrip("/"), "http://100.64.0.10:8090"):
    if args["pool"] == "gmail":
        url = origin + "/api/emails/gmail/import-session"
    else:
        url = origin + "/api/pools/" + urllib.parse.quote(args["pool"]) + "/import-session"
    req = urllib.request.Request(url, data=data_bytes, headers=hdrs, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            imported = json.loads(resp.read().decode("utf-8"))
            break
    except urllib.error.HTTPError as he:
        err_body = he.read().decode("utf-8", errors="replace")
        print(json.dumps({"ok": False, "error": f"Import HTTP {he.code}: {err_body[:300]}"}, ensure_ascii=False))
        sys.exit(1)
    except Exception as exc:
        last_err = f"{origin}: {exc}"
if imported is None:
    print(json.dumps({"ok": False, "error": f"Upload failed: {last_err}"}, ensure_ascii=False))
    sys.exit(1)

print(json.dumps({
    "ok": bool(imported.get("ok", True)),
    "pool": args["pool"],
    "account": imported.get("account"),
    "email": imported.get("email") or payload["email"],
    "profile": res.get("profile"),
    "cookies_count": res.get("cookies_count"),
    "auth_hits": res.get("auth_hits"),
    "output": imported.get("output"),
}, ensure_ascii=False))
"""
    return _run_thinkbook_py(
        script,
        payload={
            "pool": pool,
            "profile": profile,
            "email": email,
            "note": note,
            "account": account,
            "server_origin": server_origin,
            "ui_token": ui_token,
        },
        timeout_sec=45.0,
    )


def dsh_thinkbook_launch_login(payload: dict[str, Any]) -> dict[str, Any]:
    """Forward interactive local browser login launch to ThinkBook :8046 via DSH."""
    script = """
import base64, json, sys, urllib.request
args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
req = urllib.request.Request(
    "http://127.0.0.1:8046/local/web-pool/launch-login",
    data=json.dumps(args, ensure_ascii=False).encode("utf-8"),
    headers={"Content-Type": "application/json", "X-Local-UI-Request": "1", "Origin": "http://127.0.0.1:8090"},
    method="POST",
)
with urllib.request.urlopen(req, timeout=10) as r:
    print(r.read().decode("utf-8"))
"""
    return _run_thinkbook_py(script, payload=payload, timeout_sec=20.0)


def _dsh_thinkbook_web_login_op(job_id: str, op: str, *, method: str = "GET", timeout_sec: float = 15.0) -> dict[str, Any]:
    clean_id = str(job_id or "").strip()
    if not clean_id or not re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", clean_id):
        raise ValueError("Invalid local web login job_id")
    script = """
import base64, json, sys, urllib.error, urllib.parse, urllib.request
args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
jid = urllib.parse.quote(str(args["job_id"]), safe="")
op = str(args["op"])
method = str(args["method"])
url = f"http://127.0.0.1:8046/local/web-pool/{op}/{jid}"
data = b"{}" if method == "POST" else None
hdrs = {"X-Local-UI-Request": "1", "Origin": "http://127.0.0.1:8090"}
if data is not None:
    hdrs["Content-Type"] = "application/json"
req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
try:
    with urllib.request.urlopen(req, timeout=10) as r:
        print(r.read().decode("utf-8"))
except urllib.error.HTTPError as he:
    body = he.read().decode("utf-8", errors="replace")
    print(json.dumps({"ok": False, "status": he.code, "error": body[:400]}, ensure_ascii=False))
"""
    return _run_thinkbook_py(script, payload={"job_id": clean_id, "op": op, "method": method}, timeout_sec=timeout_sec)


def dsh_thinkbook_web_login_status(job_id: str) -> dict[str, Any]:
    """Poll ThinkBook :8046 local browser login job status via DSH."""
    return _dsh_thinkbook_web_login_op(job_id, "login-status", method="GET", timeout_sec=15.0)


def dsh_thinkbook_web_login_capture(job_id: str) -> dict[str, Any]:
    """Trigger capture-now on ThinkBook :8046 local browser login job via DSH."""
    return _dsh_thinkbook_web_login_op(job_id, "capture-login", method="POST", timeout_sec=20.0)


def dsh_thinkbook_web_login_cancel(job_id: str) -> dict[str, Any]:
    """Cancel ThinkBook :8046 local browser login job via DSH."""
    return _dsh_thinkbook_web_login_op(job_id, "cancel", method="POST", timeout_sec=15.0)


def dsh_thinkbook_fs_list(path: str = "~", limit: int = 200) -> dict[str, Any]:
    script = """
import base64, json, os, sys
args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
sys.path.insert(0, os.path.expanduser("~/.local/bin"))
import host_companion
print(json.dumps(host_companion.host_fs_list(args.get("path") or "~", int(args.get("limit") or 200)), ensure_ascii=False))
"""
    return _run_thinkbook_py(script, payload={"path": path, "limit": limit}, timeout_sec=15.0)


def dsh_thinkbook_fs_read(path: str) -> dict[str, Any]:
    script = """
import base64, json, os, sys
args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
sys.path.insert(0, os.path.expanduser("~/.local/bin"))
import host_companion
print(json.dumps(host_companion.host_fs_read(args.get("path") or ""), ensure_ascii=False))
"""
    return _run_thinkbook_py(script, payload={"path": path}, timeout_sec=15.0)


def dsh_thinkbook_fs_write(path: str, content: str, backup: bool = True) -> dict[str, Any]:
    script = """
import base64, json, os, sys
args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
sys.path.insert(0, os.path.expanduser("~/.local/bin"))
import host_companion
print(json.dumps(host_companion.host_fs_write(args.get("path") or "", args.get("content") or "", backup=bool(args.get("backup", True))), ensure_ascii=False))
"""
    return _run_thinkbook_py(script, payload={"path": path, "content": content, "backup": backup}, timeout_sec=15.0)


def dsh_thinkbook_exec(cmd: Any, cwd: str = "~", timeout_sec: int = 30) -> dict[str, Any]:
    if isinstance(cmd, str):
        argv = ["bash", "-lc", cmd]
    elif isinstance(cmd, list) and cmd:
        argv = [str(x) for x in cmd]
    else:
        raise ValueError("cmd must be non-empty string or list")
    work = "/home/ubuntu" if (not cwd or cwd.strip() == "~") else cwd.strip()
    return dsh_run_thinkbook(argv, cwd=work, timeout_sec=float(timeout_sec or 30))


def dsh_thinkbook_apply_switch(bundle: dict[str, Any]) -> dict[str, Any]:
    """Push an app-switch bundle to ThinkBook via :8046 companion or host_companion over DSH :8791."""
    script = """
import base64, json, os, sys, urllib.error, urllib.request
args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
bundle = args.get("bundle") if isinstance(args.get("bundle"), dict) else args
try:
    req = urllib.request.Request(
        "http://127.0.0.1:8046/local/apps/apply",
        data=json.dumps({"bundle": bundle}, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Local-UI-Request": "1", "Origin": "http://127.0.0.1:8090"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        print(r.read().decode("utf-8"))
        sys.exit(0)
except urllib.error.HTTPError as he:
    if he.code == 400:
        print(he.read().decode("utf-8", errors="replace"))
        sys.exit(1)
except Exception:
    pass

for cand_bin in (os.path.expanduser("~/.local/bin"), os.path.expanduser("~/softwares/antigravity-skills/ai-account-vault/bin")):
    if os.path.isdir(cand_bin) and cand_bin not in sys.path:
        sys.path.insert(0, cand_bin)
import host_companion
print(json.dumps(host_companion.apply_app_switch(bundle), ensure_ascii=False))
"""
    res = _run_thinkbook_py(script, payload={"bundle": bundle}, timeout_sec=30.0)
    with _TB_STATUS_LOCK:
        _TB_STATUS_CACHE["ts"] = 0.0
    return res


def build_extension_zip_bytes(root: Path) -> bytes:
    """Package tools/aigroupchat-browser-bridge into an in-memory zip archive."""
    import io
    import zipfile

    ext_dir = root / "tools/aigroupchat-browser-bridge"
    if not ext_dir.is_dir():
        raise FileNotFoundError(f"Extension directory not found: {ext_dir}")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(ext_dir.rglob("*")):
            if p.is_file() and ".git" not in p.parts:
                rel = p.relative_to(ext_dir)
                zf.write(p, arcname=f"aigroupchat-browser-bridge/{rel.as_posix()}")
    return buf.getvalue()


def batch_extract_all_google_from_thinkbook(
    *,
    browser: str = "",
    include_app_cookies: bool = True,
    skip_emails: list[str] | None = None,
) -> dict[str, Any]:
    """Scan & decrypt all Google Chrome profiles on ThinkBook via DSH using zlib compression (<64KB stdout safe)."""
    import zlib as _zlib

    clean_skip = sorted({str(x or "").strip().lower() for x in (skip_emails or []) if str(x or "").strip()})
    script = """
import base64, json, os, sys, zlib
args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
for cand in (os.path.expanduser("~/.local/bin"), os.path.expanduser("~/softwares/antigravity-skills/ai-account-vault/bin")):
    if os.path.isdir(cand) and cand not in sys.path:
        sys.path.insert(0, cand)
import host_companion
skip_list = list(args.get("skip_emails") or []) or None
try:
    res = host_companion.extract_all_google_profiles(
        include_app_cookies=bool(args.get("include_app_cookies", True)),
        browser=str(args.get("browser") or ""),
        compact=True,
        skip_emails=skip_list,
    )
except TypeError:
    try:
        res = host_companion.extract_all_google_profiles(
            include_app_cookies=bool(args.get("include_app_cookies", True)),
            browser=str(args.get("browser") or ""),
            compact=True,
        )
    except TypeError:
        res = host_companion.extract_all_google_profiles(
            include_app_cookies=bool(args.get("include_app_cookies", True)),
            browser=str(args.get("browser") or ""),
        )
raw_bytes = json.dumps(res, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
comp_b64 = base64.b64encode(zlib.compress(raw_bytes, 9)).decode("ascii")
if len(comp_b64) < 58000:
    print(json.dumps({"ok": True, "zlib_b64": comp_b64}, separators=(",", ":")))
else:
    # Ultra-compact drop storage_state duplicates if any older host_companion included them
    if isinstance(res.get("accounts"), list):
        for a in res["accounts"]:
            if isinstance(a, dict):
                a.pop("storage_state", None)
    raw2 = json.dumps(res, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    comp2 = base64.b64encode(zlib.compress(raw2, 9)).decode("ascii")
    print(json.dumps({"ok": True, "zlib_b64": comp2}, separators=(",", ":")))
"""
    raw_res = _run_thinkbook_py(
        script,
        payload={"browser": browser, "include_app_cookies": include_app_cookies, "skip_emails": clean_skip},
        timeout_sec=90.0,
    )
    if isinstance(raw_res, dict) and raw_res.get("zlib_b64"):
        raw_json = _zlib.decompress(base64.b64decode(raw_res["zlib_b64"])).decode("utf-8")
        decoded = json.loads(raw_json)
        if isinstance(decoded, dict):
            return decoded
    return raw_res
def _ensure_thinkbook_wb_client_setup(script_text: str, *, timeout_sec: float = 15.0) -> dict[str, Any]:
    """Ensure ThinkBook wb_client_setup.py matches Leishen SHA-256 without hitting argv E2BIG."""
    import hashlib, zlib
    if not script_text:
        return {"ok": True, "skipped": True}
    expected_sha = hashlib.sha256(script_text.encode("utf-8")).hexdigest()
    chk_script = """
import base64, hashlib, json, pathlib, sys
args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
want = args["sha"]
paths = [
    pathlib.Path.home() / ".local/bin/wb_client_setup.py",
    pathlib.Path.home() / "softwares/antigravity-skills/ai-account-vault/bin/wb_client_setup.py",
]
matches = []
for p in paths:
    if p.is_file():
        matches.append((str(p), hashlib.sha256(p.read_bytes()).hexdigest() == want))
print(json.dumps({"ok": True, "up_to_date": bool(matches) and all(m[1] for m in matches)}))
"""
    chk_res = _run_thinkbook_py(chk_script, payload={"sha": expected_sha}, timeout_sec=8.0)
    if isinstance(chk_res, dict) and chk_res.get("up_to_date"):
        return {"ok": True, "up_to_date": True}

    raw_z = zlib.compress(script_text.encode("utf-8"), level=9)
    b64_z = base64.b64encode(raw_z).decode("ascii")
    chunks = [b64_z[i:i + 40000] for i in range(0, len(b64_z), 40000)]
    if len(chunks) == 1:
        push_script = """
import base64, json, os, pathlib, sys, zlib
args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
raw = zlib.decompress(base64.b64decode(args["z_b64"])).decode("utf-8")
for p in (
    pathlib.Path.home() / "softwares/antigravity-skills/ai-account-vault/bin/wb_client_setup.py",
    pathlib.Path.home() / ".local/bin/wb_client_setup.py",
):
    if p.is_symlink():
        try:
            tgt = p.resolve()
            tgt.parent.mkdir(parents=True, exist_ok=True)
            tgt.write_text(raw, encoding="utf-8")
            os.chmod(tgt, 0o755)
            continue
        except Exception:
            pass
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(raw, encoding="utf-8")
    os.chmod(p, 0o755)
print(json.dumps({"ok": True, "updated": True, "bytes": len(raw)}))
"""
        return _run_thinkbook_py(push_script, payload={"z_b64": chunks[0]}, timeout_sec=timeout_sec)

    tmp_name = f"/tmp/wb_wcs_{expected_sha[:10]}.b64"
    for idx, ch in enumerate(chunks):
        mode = "w" if idx == 0 else "a"
        chunk_script = f"""
import base64, json, sys
args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
with open({tmp_name!r}, {mode!r}, encoding="ascii") as f:
    f.write(args["chunk"])
print(json.dumps({{"ok": True}}))
"""
        _run_thinkbook_py(chunk_script, payload={"chunk": ch}, timeout_sec=timeout_sec)
    fin_script = f"""
import base64, json, os, pathlib, zlib
raw = zlib.decompress(base64.b64decode(pathlib.Path({tmp_name!r}).read_text(encoding="ascii"))).decode("utf-8")
for p in (
    pathlib.Path.home() / "softwares/antigravity-skills/ai-account-vault/bin/wb_client_setup.py",
    pathlib.Path.home() / ".local/bin/wb_client_setup.py",
):
    if p.is_symlink():
        try:
            tgt = p.resolve()
            tgt.parent.mkdir(parents=True, exist_ok=True)
            tgt.write_text(raw, encoding="utf-8")
            os.chmod(tgt, 0o755)
            continue
        except Exception:
            pass
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(raw, encoding="utf-8")
    os.chmod(p, 0o755)
pathlib.Path({tmp_name!r}).unlink(missing_ok=True)
print(json.dumps({{"ok": True, "updated": True, "bytes": len(raw)}}))
"""
    return _run_thinkbook_py(fin_script, payload={}, timeout_sec=timeout_sec)


def dsh_thinkbook_discover_gateway_clients(
    *,
    script_text: str = "",
    peers_spec: list[dict[str, Any]] | None = None,
    api_key: str = "",
    timeout_sec: float = 22.0,
) -> dict[str, Any]:
    """Discover installed AI apps on ThinkBook and ThinkBook-reachable SSH/LAN peers via DSH :8791."""
    try:
        if script_text:
            _ensure_thinkbook_wb_client_setup(script_text, timeout_sec=12.0)
        script = """
import base64, json, pathlib, sys, urllib.request
args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
for d in (
    pathlib.Path.home() / "softwares/antigravity-skills/ai-account-vault/bin",
    pathlib.Path.home() / ".local/bin",
):
    if d.is_dir() and str(d) not in sys.path:
        sys.path.insert(0, str(d))
import wb_client_setup as wcs

cfg_path = pathlib.Path.home() / ".wb-gateway/config.json"
cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {"port": 8046, "api_key": args.get("api_key") or ""}
if args.get("api_key") and not cfg.get("api_key"):
    cfg["api_key"] = args["api_key"]

best_tb_gw = f"http://127.0.0.1:{int(cfg.get('port') or 8046)}"
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
for cand_u in (best_tb_gw, "http://127.0.0.1:28100", "http://127.0.0.1:28102"):
    try:
        with opener.open(urllib.request.Request(cand_u + "/health"), timeout=1.5) as r:
            if r.status == 200:
                best_tb_gw = cand_u
                break
    except Exception:
        pass

tb_res = wcs.discover_local_clients(
    cfg,
    pathlib.Path.home(),
    host_id="thinkbook",
    host_label="ThinkBook 开发主力机",
    gateway_base_url=best_tb_gw,
)
peers_res = wcs.probe_ssh_peers_batch(
    args.get("peers_spec") or [],
    api_key=str(args.get("api_key") or cfg.get("api_key") or ""),
    gateway_candidates=["http://192.168.1.10:8046", "http://100.64.0.10:8046"],
    via_host="thinkbook",
    timeout_sec=9.5,
)
print(json.dumps({"ok": True, "thinkbook": tb_res, "peers": peers_res}, ensure_ascii=False))
"""
        res = _run_thinkbook_py(
            script,
            payload={"peers_spec": peers_spec or [], "api_key": api_key},
            timeout_sec=timeout_sec,
        )
        return res if isinstance(res, dict) else {"ok": False, "error": str(res)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _ensure_thinkbook_wb_client_setup(script_text: str, *, timeout_sec: float = 15.0) -> dict[str, Any]:
    """Ensure ThinkBook wb_client_setup.py matches Leishen SHA-256 without hitting argv E2BIG."""
    import hashlib, zlib
    if not script_text:
        return {"ok": True, "skipped": True}
    expected_sha = hashlib.sha256(script_text.encode("utf-8")).hexdigest()
    chk_script = """
import base64, hashlib, json, pathlib, sys
args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
want = args["sha"]
paths = [
    pathlib.Path.home() / ".local/bin/wb_client_setup.py",
    pathlib.Path.home() / "softwares/antigravity-skills/ai-account-vault/bin/wb_client_setup.py",
]
matches = []
for p in paths:
    if p.is_file():
        matches.append((str(p), hashlib.sha256(p.read_bytes()).hexdigest() == want))
print(json.dumps({"ok": True, "up_to_date": bool(matches) and all(m[1] for m in matches)}))
"""
    chk_res = _run_thinkbook_py(chk_script, payload={"sha": expected_sha}, timeout_sec=8.0)
    if isinstance(chk_res, dict) and chk_res.get("up_to_date"):
        return {"ok": True, "up_to_date": True}

    raw_z = zlib.compress(script_text.encode("utf-8"), level=9)
    b64_z = base64.b64encode(raw_z).decode("ascii")
    chunks = [b64_z[i:i + 40000] for i in range(0, len(b64_z), 40000)]
    if len(chunks) == 1:
        push_script = """
import base64, json, os, pathlib, sys, zlib
args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
raw = zlib.decompress(base64.b64decode(args["z_b64"])).decode("utf-8")
for p in (
    pathlib.Path.home() / "softwares/antigravity-skills/ai-account-vault/bin/wb_client_setup.py",
    pathlib.Path.home() / ".local/bin/wb_client_setup.py",
):
    if p.is_symlink():
        try:
            tgt = p.resolve()
            tgt.parent.mkdir(parents=True, exist_ok=True)
            tgt.write_text(raw, encoding="utf-8")
            os.chmod(tgt, 0o755)
            continue
        except Exception:
            pass
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(raw, encoding="utf-8")
    os.chmod(p, 0o755)
print(json.dumps({"ok": True, "updated": True, "bytes": len(raw)}))
"""
        return _run_thinkbook_py(push_script, payload={"z_b64": chunks[0]}, timeout_sec=timeout_sec)

    tmp_name = f"/tmp/wb_wcs_{expected_sha[:10]}.b64"
    for idx, ch in enumerate(chunks):
        mode = "w" if idx == 0 else "a"
        chunk_script = f"""
import base64, json, sys
args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
with open({tmp_name!r}, {mode!r}, encoding="ascii") as f:
    f.write(args["chunk"])
print(json.dumps({{"ok": True}}))
"""
        _run_thinkbook_py(chunk_script, payload={"chunk": ch}, timeout_sec=timeout_sec)
    fin_script = f"""
import base64, json, os, pathlib, zlib
raw = zlib.decompress(base64.b64decode(pathlib.Path({tmp_name!r}).read_text(encoding="ascii"))).decode("utf-8")
for p in (
    pathlib.Path.home() / "softwares/antigravity-skills/ai-account-vault/bin/wb_client_setup.py",
    pathlib.Path.home() / ".local/bin/wb_client_setup.py",
):
    if p.is_symlink():
        try:
            tgt = p.resolve()
            tgt.parent.mkdir(parents=True, exist_ok=True)
            tgt.write_text(raw, encoding="utf-8")
            os.chmod(tgt, 0o755)
            continue
        except Exception:
            pass
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(raw, encoding="utf-8")
    os.chmod(p, 0o755)
pathlib.Path({tmp_name!r}).unlink(missing_ok=True)
print(json.dumps({{"ok": True, "updated": True, "bytes": len(raw)}}))
"""
    return _run_thinkbook_py(fin_script, payload={}, timeout_sec=timeout_sec)


def dsh_thinkbook_discover_gateway_clients(
    *,
    script_text: str = "",
    peers_spec: list[dict[str, Any]] | None = None,
    api_key: str = "",
    timeout_sec: float = 22.0,
) -> dict[str, Any]:
    """Discover installed AI apps on ThinkBook and ThinkBook-reachable SSH/LAN peers via DSH :8791."""
    try:
        if script_text:
            _ensure_thinkbook_wb_client_setup(script_text, timeout_sec=12.0)
        script = """
import base64, json, pathlib, sys, urllib.request
args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
for d in (
    pathlib.Path.home() / "softwares/antigravity-skills/ai-account-vault/bin",
    pathlib.Path.home() / ".local/bin",
):
    if d.is_dir() and str(d) not in sys.path:
        sys.path.insert(0, str(d))
import wb_client_setup as wcs

cfg_path = pathlib.Path.home() / ".wb-gateway/config.json"
cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {"port": 8046, "api_key": args.get("api_key") or ""}
if args.get("api_key") and not cfg.get("api_key"):
    cfg["api_key"] = args["api_key"]

best_tb_gw = f"http://127.0.0.1:{int(cfg.get('port') or 8046)}"
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
for cand_u in (best_tb_gw, "http://127.0.0.1:28100", "http://127.0.0.1:28102"):
    try:
        with opener.open(urllib.request.Request(cand_u + "/health"), timeout=1.5) as r:
            if r.status == 200:
                best_tb_gw = cand_u
                break
    except Exception:
        pass

tb_res = wcs.discover_local_clients(
    cfg,
    pathlib.Path.home(),
    host_id="thinkbook",
    host_label="ThinkBook 开发主力机",
    gateway_base_url=best_tb_gw,
)
peers_res = wcs.probe_ssh_peers_batch(
    args.get("peers_spec") or [],
    api_key=str(args.get("api_key") or cfg.get("api_key") or ""),
    gateway_candidates=["http://192.168.1.10:8046", "http://100.64.0.10:8046"],
    via_host="thinkbook",
    timeout_sec=9.5,
)
print(json.dumps({"ok": True, "thinkbook": tb_res, "peers": peers_res}, ensure_ascii=False))
"""
        res = _run_thinkbook_py(
            script,
            payload={"peers_spec": peers_spec or [], "api_key": api_key},
            timeout_sec=timeout_sec,
        )
        return res if isinstance(res, dict) else {"ok": False, "error": str(res)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def dsh_thinkbook_sync_gateway_clients(
    *,
    script_text: str = "",
    timeout_sec: float = 25.0,
    targets_by_host: dict[str, list[str]] | None = None,
    include_disabled: bool = False,
    catalog_bundle: dict[str, Any] | None = None,
    peers_spec: list[dict[str, Any]] | None = None,
    api_key: str = "",
    default_model: str = "deepseek-v4.1-flash",
) -> dict[str, Any]:
    """Sync ThinkBook (and optional SSH peers) client model catalogs via DSH :8791."""
    import zlib
    try:
        if script_text:
            _ensure_thinkbook_wb_client_setup(script_text, timeout_sec=12.0)

        if targets_by_host is None:
            script = """
import base64, json, pathlib, sys
for d in (
    pathlib.Path.home() / "softwares/antigravity-skills/ai-account-vault/bin",
    pathlib.Path.home() / ".local/bin",
):
    if d.is_dir() and str(d) not in sys.path:
        sys.path.insert(0, str(d))
import wb_client_setup
cfg_path = pathlib.Path.home() / ".wb-gateway/config.json"
if not cfg_path.is_file():
    print(json.dumps({"ok": False, "error": f"missing {cfg_path}"}, ensure_ascii=False))
    sys.exit(0)
cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
res = wb_client_setup.sync_clients(cfg, pathlib.Path.home())
print(json.dumps(res, ensure_ascii=False))
"""
            res = _run_thinkbook_py(script, payload={}, timeout_sec=timeout_sec)
            if isinstance(res, dict):
                res.setdefault("host", "thinkbook")
                return res
            return {"ok": False, "host": "thinkbook", "error": str(res)}

        models_z = base64.b64encode(
            zlib.compress(json.dumps(catalog_bundle or {}, ensure_ascii=False).encode("utf-8"), level=9)
        ).decode("ascii")
        script = """
import base64, json, pathlib, sys, urllib.request, zlib
from concurrent.futures import ThreadPoolExecutor
args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
for d in (
    pathlib.Path.home() / "softwares/antigravity-skills/ai-account-vault/bin",
    pathlib.Path.home() / ".local/bin",
):
    if d.is_dir() and str(d) not in sys.path:
        sys.path.insert(0, str(d))
import wb_client_setup as wcs

bundle = json.loads(zlib.decompress(base64.b64decode(args["bundle_z"])).decode("utf-8"))
cfg_path = pathlib.Path.home() / ".wb-gateway/config.json"
cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {"port": 8046, "api_key": args.get("api_key") or ""}
if args.get("api_key") and not cfg.get("api_key"):
    cfg["api_key"] = args["api_key"]

tmap = args.get("targets_by_host") or {}
peers_by_id = {str(p.get("host_id") or ""): p for p in (args.get("peers_spec") or []) if isinstance(p, dict)}
out = {}

if "thinkbook" in tmap:
    best_tb_gw = f"http://127.0.0.1:{int(cfg.get('port') or 8046)}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for cand_u in (best_tb_gw, "http://127.0.0.1:28100"):
        try:
            with opener.open(urllib.request.Request(cand_u + "/health"), timeout=1.5) as r:
                if r.status == 200:
                    best_tb_gw = cand_u
                    break
        except Exception:
            pass
    out["thinkbook"] = wcs.sync_clients_selective(
        cfg,
        pathlib.Path.home(),
        target_clients=tmap["thinkbook"],
        base_url_override=best_tb_gw,
        include_disabled=bool(args.get("include_disabled", False)),
        catalog_bundle=bundle,
        host_id="thinkbook",
        host_label="ThinkBook 开发主力机",
    )

remote_ids = [hid for hid in tmap if hid != "thinkbook" and hid in peers_by_id]
if remote_ids:
    rich_models = list(bundle.get("selected_models") or bundle.get("enabled_models") or [])
    with ThreadPoolExecutor(max_workers=min(4, len(remote_ids))) as ex:
        futs = {
            hid: ex.submit(
                wcs.sync_ssh_peer,
                peers_by_id[hid],
                target_clients=tmap[hid],
                api_key=str(args.get("api_key") or cfg.get("api_key") or ""),
                rich_models=rich_models,
                default_model=str(args.get("default_model") or "deepseek-v4.1-flash"),
                timeout_sec=16.0,
            )
            for hid in remote_ids
        }
        for hid, fut in futs.items():
            out[hid] = fut.result()

print(json.dumps({"ok": True, "results_by_host": out}, ensure_ascii=False))
"""
        res = _run_thinkbook_py(
            script,
            payload={
                "targets_by_host": targets_by_host,
                "include_disabled": bool(include_disabled),
                "bundle_z": models_z,
                "peers_spec": peers_spec or [],
                "api_key": api_key,
                "default_model": default_model,
            },
            timeout_sec=timeout_sec,
        )
        return res if isinstance(res, dict) else {"ok": False, "error": str(res)}
    except Exception as exc:
        return {"ok": False, "host": "thinkbook", "error": str(exc)}

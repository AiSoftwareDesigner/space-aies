#!/usr/bin/env python3
"""System-level Android GMS Google Account binding, auto-login state machine, and verification wake engine.

Responsibilities:
1. Bind a Gmail account at the Android OS / GMS AccountManager level (`type=com.google`)
   plus Gmail App (`com.google.android.gm`) + Mobile Chrome session sync so the cloud/physical
   phone becomes a Google trusted device capable of receiving Google Prompt number-tap verification.
2. Automate safe UI steps (`ADD_ACCOUNT_SETTINGS` -> email -> stored password -> live TOTP ->
   Google Terms / Services consent -> `dumpsys account` verification -> snapshot & optional 0-RAM cold stop).
3. Strictly pause (`phase="waiting_human"`) WITHOUT touching any CAPTCHA (`reCAPTCHA` / "I'm not a robot")
   or manual 2SV prompt, automatically resuming once the user completes the check in the live phone UI.
"""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

_THIS_UI_DIR = str(Path(__file__).resolve().parent)
_SHARED_BOTS_DIR = str(Path(__file__).resolve().parent.parent / "bots/shared")
for _p in (_THIS_UI_DIR, _SHARED_BOTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import cred_lookup  # noqa: E402
import google_sso_vault as gsv  # noqa: E402
import seal_targets as _st  # noqa: E402
import social_mobile_pool as _sm  # noqa: E402

try:
    import scrcpy_bridge as _scrcpy  # type: ignore
except Exception:
    _scrcpy = None  # type: ignore


GMAIL_PKG = "com.google.android.gm"
GMAIL_APK_PATH = Path("/data/android/apk/Gmail.apk")
GMS_PKG = "com.google.android.gms"

_JOBS_LOCK = threading.Lock()
_GMS_JOBS: dict[str, dict[str, Any]] = {}

_BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
_GMS_ACCT_RE = re.compile(r"Account\s*\{\s*name=([^,}]+)\s*,\s*type=com\.google\s*\}", re.IGNORECASE)

_CAPTCHA_KEYWORDS: tuple[str, ...] = (
    "recaptcha",
    "i'm not a robot",
    "i\u2019m not a robot",
    "confirm you're not a robot",
    "confirm you\u2019re not a robot",
    "not a robot",
    "进行人机身份验证",
    "我不是机器人",
    "验证您不是机器人",
    "select all images",
    "select all squares",
    "选择所有包含",
    "captcha",
)


def _is_temp_dir(root: Path) -> bool:
    tmp = tempfile.gettempdir()
    try:
        return str(Path(root).resolve()).startswith(str(Path(tmp).resolve()))
    except Exception:
        return str(root).startswith(tmp)


def _escape_adb_text(text: str) -> str:
    return (
        str(text or "")
        .replace("\\", "\\\\")
        .replace(" ", "%s")
        .replace("&", "\\&")
        .replace("<", "\\<")
        .replace(">", "\\>")
        .replace("(", "\\(")
        .replace(")", "\\)")
        .replace("|", "\\|")
        .replace("$", "\\$")
        .replace("`", "\\`")
        .replace("'", "\\'")
        .replace('"', '\\"')
        .replace(";", "\\;")
    )


def _adb_shell(adb_bin: str, serial: str, shell_cmd: str, timeout: float = 10.0) -> tuple[int, str]:
    if not adb_bin or not serial:
        return 1, "missing_adb_or_serial"
    try:
        cp = subprocess.run(
            [adb_bin, "-s", serial, "shell", shell_cmd],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return cp.returncode, (cp.stdout or "") + ("\n" + cp.stderr if cp.stderr else "")
    except Exception as exc:
        return 1, str(exc)


_EMAIL_VALID_RE = re.compile(r"^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$")


def _is_valid_gms_account_email(raw: str) -> bool:
    s = str(raw or "").strip().lower()
    if not s or "@" not in s or not _EMAIL_VALID_RE.match(s):
        return False
    local, dom = s.split("@", 1)
    # Filter Android dumpsys redacted placeholders such as xxxxxxxxxxx@xxxxx.xxx
    if set(local) <= {"x", "*"} or set(dom.replace(".", "")) <= {"x", "*"}:
        return False
    if "xxxxx" in s or "*****" in s:
        return False
    return True


def inspect_device_gms_accounts(adb_bin: str, serial: str) -> list[str]:
    """Return validated canonical/lowercase Google accounts registered in Android AccountManager (`type=com.google`)."""
    rc, out = _adb_shell(adb_bin, serial, "dumpsys account", timeout=10.0)
    if rc != 0 and not out:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for m in _GMS_ACCT_RE.finditer(out):
        raw = str(m.group(1) or "").strip().lower()
        if not _is_valid_gms_account_email(raw):
            continue
        canon, _ = cred_lookup.canonical_email(raw)
        val = canon or raw
        if val and _is_valid_gms_account_email(val) and val not in seen:
            seen.add(val)
            found.append(val)
    return found


def is_play_protect_blocking(adb_bin: str, serial: str) -> bool:
    rc, out = _adb_shell(
        adb_bin,
        serial,
        "dumpsys activity activities | grep -iE 'PlayProtectDialogsActivity|mFocusedApp' | head -n 5",
        timeout=6.0,
    )
    return rc == 0 and "playprotect" in (out or "").lower()


def _parse_adb_port(serial: str) -> int:
    s = str(serial or "").strip()
    if ":" in s:
        try:
            return int(s.rsplit(":", 1)[1])
        except ValueError:
            return 0
    return 0


def inspect_device_health(adb_bin: str, serial: str, *, slot_id: str = "", target_id: str = "") -> dict[str, Any]:
    """Inspect real device identity, lock-screen, Gmail App, Play Protect, and Chrome cookie health."""
    health: dict[str, Any] = {
        "device_model": "",
        "adb_port": _parse_adb_port(serial),
        "screen_lock_secure": False,
        "gmail_app_ready": False,
        "play_protect_blocked": False,
        "chrome_cookie_count": 0,
        "chrome_myaccount_cookie": False,
        "android_id_ssaid": "",
        "gsf_android_id": "",
        "gms_accounts": [],
    }
    if not adb_bin or not serial:
        return health

    health["gms_accounts"] = inspect_device_gms_accounts(adb_bin, serial)
    health["gmail_app_ready"] = is_package_installed(adb_bin, serial, GMAIL_PKG)
    health["play_protect_blocked"] = is_play_protect_blocking(adb_bin, serial)

    rc_p, out_p = _adb_shell(
        adb_bin,
        serial,
        "echo MODEL=$(getprop ro.product.model); "
        "echo SSAID=$(settings get secure android_id 2>/dev/null); "
        "echo LOCKDIS=$(locksettings get-disabled 2>/dev/null); "
        "echo ACK=$(grep acknowledged_secure_lock_state /data/data/com.google.android.gms/shared_prefs/com.google.android.gms.auth.authzen.cryptauth.DeviceStateSyncManager.xml 2>/dev/null); "
        "echo GSF=$(grep android_id /data/data/com.google.android.gms/shared_prefs/Checkin.xml 2>/dev/null)",
        timeout=8.0,
    )
    if rc_p == 0 and out_p:
        for ln in out_p.splitlines():
            if ln.startswith("MODEL="):
                health["device_model"] = ln.split("=", 1)[1].strip()
            elif ln.startswith("SSAID="):
                v = ln.split("=", 1)[1].strip()
                health["android_id_ssaid"] = "" if v == "null" else v
            elif ln.startswith("ACK=") and 'value="true"' in ln.lower():
                health["screen_lock_secure"] = True
            elif ln.startswith("GSF="):
                mg = re.search(r">([0-9]+)<", ln)
                if mg:
                    health["gsf_android_id"] = mg.group(1)

    q_google = "SELECT COUNT(*) FROM cookies WHERE host_key LIKE '%google%';"
    rc_c, out_c = _adb_shell(
        adb_bin,
        serial,
        'sqlite3 /data/data/org.chromium.chrome/app_chrome/Default/Cookies "' + q_google + '" 2>/dev/null',
        timeout=6.0,
    )
    if rc_c == 0 and (out_c or "").strip().splitlines():
        try:
            health["chrome_cookie_count"] = int((out_c or "").strip().splitlines()[0])
        except ValueError:
            pass

    q_myacct = "SELECT COUNT(*) FROM cookies WHERE host_key='myaccount.google.com' AND name='OSID';"
    rc_m, out_m = _adb_shell(
        adb_bin,
        serial,
        'sqlite3 /data/data/org.chromium.chrome/app_chrome/Default/Cookies "' + q_myacct + '" 2>/dev/null',
        timeout=6.0,
    )
    if rc_m == 0 and (out_m or "").strip().splitlines():
        try:
            health["chrome_myaccount_cookie"] = int((out_m or "").strip().splitlines()[0]) > 0
        except ValueError:
            pass

    return health


def is_email_gms_bound(adb_bin: str, serial: str, email_addr: str) -> bool:
    canon, _ = cred_lookup.canonical_email(email_addr)
    if not canon:
        return False
    bound = inspect_device_gms_accounts(adb_bin, serial)
    return canon in bound or email_addr.strip().lower() in bound


def is_package_installed(adb_bin: str, serial: str, pkg: str) -> bool:
    rc, out = _adb_shell(adb_bin, serial, f"pm list packages {pkg}", timeout=8.0)
    return rc == 0 and f"package:{pkg}" in out


def ensure_gmail_app_installed(adb_bin: str, serial: str) -> bool:
    if is_package_installed(adb_bin, serial, GMAIL_PKG):
        return True
    if not GMAIL_APK_PATH.is_file():
        return False
    try:
        _sm.install_apk_or_xapk_sync(adb_bin, serial, [str(GMAIL_APK_PATH)])
    except Exception:
        pass
    # Always verify package existence instead of trusting installer exit code (Play Protect can block old APK)
    if is_package_installed(adb_bin, serial, GMAIL_PKG):
        return True
    try:
        subprocess.run(
            [adb_bin, "-s", serial, "install", "-r", str(GMAIL_APK_PATH)],
            capture_output=True,
            text=True,
            timeout=45.0,
        )
    except Exception:
        pass
    return is_package_installed(adb_bin, serial, GMAIL_PKG)


def prepare_phone_for_gms(adb_bin: str, serial: str, *, set_local_tproxy: bool = False) -> None:
    cmds = [
        "svc power stayon true >/dev/null 2>&1 || true",
        "settings put system screen_off_timeout 1800000 >/dev/null 2>&1 || true",
        "input keyevent 224 >/dev/null 2>&1 || true",
        "wm dismiss-keyguard >/dev/null 2>&1 || true",
        "pm disable-user --user 0 org.chromium.webview_shell >/dev/null 2>&1 || true",
    ]
    if set_local_tproxy:
        cmds.append("settings put global http_proxy 127.0.0.1:7890 >/dev/null 2>&1 || true")
    _adb_shell(adb_bin, serial, "; ".join(cmds), timeout=10.0)


def launch_gms_add_account(adb_bin: str, serial: str) -> bool:
    rc, out = _adb_shell(
        adb_bin,
        serial,
        "input keyevent 224 >/dev/null 2>&1 || true; "
        "wm dismiss-keyguard >/dev/null 2>&1 || true; "
        "am start -a android.settings.ADD_ACCOUNT_SETTINGS --esa account_types com.google",
        timeout=10.0,
    )
    return rc == 0 and "Error:" not in out and "Exception" not in out


def launch_gmail_app(adb_bin: str, serial: str) -> bool:
    if not is_package_installed(adb_bin, serial, GMAIL_PKG):
        if not ensure_gmail_app_installed(adb_bin, serial):
            return False
    rc, _ = _adb_shell(
        adb_bin,
        serial,
        f"monkey -p {GMAIL_PKG} -c android.intent.category.LAUNCHER 1",
        timeout=10.0,
    )
    return rc == 0


def _parse_bounds_center(bounds_str: str) -> tuple[int, int] | None:
    m = _BOUNDS_RE.search(str(bounds_str or ""))
    if not m:
        return None
    x1, y1, x2, y2 = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
    if x2 <= x1 or y2 <= y1:
        return None
    return ((x1 + x2) // 2, (y1 + y2) // 2)


def dump_ui_xml(adb_bin: str, serial: str, *, job_tag: str = "gms") -> str:
    """Dump uncompressed uiautomator XML so GMS MinuteMaid WebView inner nodes are preserved."""
    safe_tag = re.sub(r"[^a-zA-Z0-9_]", "", job_tag)[:16] or "gms"
    remote_path = f"/sdcard/agui_{safe_tag}.xml"
    cmd = (
        f"rm -f {remote_path}; "
        f"uiautomator dump {remote_path} >/dev/null 2>&1 && cat {remote_path}; "
        f"rm -f {remote_path}"
    )
    _, out = _adb_shell(adb_bin, serial, cmd, timeout=14.0)
    idx = out.find("<?xml")
    if idx < 0:
        idx = out.find("<hierarchy")
    return out[idx:].strip() if idx >= 0 else ""


def parse_and_classify_gms_xml(xml_text: str, target_email: str = "") -> dict[str, Any]:
    """Pure XML classifier for Android GMS MinuteMaid sign-in screens."""
    raw = str(xml_text or "").strip()
    if not raw:
        return {"screen": "empty", "needs_human": False}
    try:
        root_el = ET.fromstring(raw)
    except Exception:
        return {"screen": "parse_error", "needs_human": False}

    nodes: list[dict[str, Any]] = []
    texts: list[str] = []
    packages: set[str] = set()

    for el in root_el.iter("node"):
        t = str(el.attrib.get("text") or "").strip()
        desc = str(el.attrib.get("content-desc") or "").strip()
        rid = str(el.attrib.get("resource-id") or "").strip()
        cls = str(el.attrib.get("class") or "").strip()
        pkg = str(el.attrib.get("package") or "").strip()
        bounds = str(el.attrib.get("bounds") or "").strip()
        center = _parse_bounds_center(bounds)
        if pkg:
            packages.add(pkg)
        label = t or desc
        if label:
            texts.append(label)
        nodes.append({
            "text": t,
            "desc": desc,
            "label": label,
            "label_low": f"{t} {desc} {rid}".strip().lower(),
            "rid": rid,
            "class": cls,
            "pkg": pkg,
            "clickable": el.attrib.get("clickable") == "true",
            "enabled": el.attrib.get("enabled", "true") == "true",
            "focused": el.attrib.get("focused") == "true",
            "password": el.attrib.get("password") == "true",
            "bounds": bounds,
            "center": center,
        })

    blob = " | ".join(texts)
    blob_low = (blob + " " + " ".join(n["rid"] for n in nodes if n["rid"])).lower()

    def _find_button(*labels: str) -> dict[str, Any] | None:
        targets = tuple(x.lower() for x in labels)
        for n in nodes:
            if not n["center"] or not n["enabled"]:
                continue
            cand_t = (n["text"] or n["desc"]).strip().lower()
            if cand_t in targets and (n["clickable"] or "Button" in n["class"] or "TextView" in n["class"]):
                return n
        for n in nodes:
            if not n["center"] or not n["enabled"]:
                continue
            cand_t = (n["text"] or n["desc"]).strip().lower()
            if cand_t and any(tg in cand_t for tg in targets) and (n["clickable"] or "Button" in n["class"]):
                return n
        return None

    # 0. STRICT CAPTCHA / Anti-Bot Gate — NEVER touch!
    if any(kw in blob_low for kw in _CAPTCHA_KEYWORDS):
        return {
            "screen": "captcha",
            "needs_human": True,
            "pause_reason": "captcha",
            "hint": "检测到 Google 人机验证（reCAPTCHA），系统已严格暂停自动点击，请在左侧手机画面手动完成验证并点下一步，通过后自动继续。",
        }

    # 1. Fatal account status
    if any(
        kw in blob_low
        for kw in (
            "account has been disabled",
            "account was deleted",
            "couldn't find your google account",
            "找不到您的 google 账号",
            "找不到您的 google 帐号",
            "账号已被停用",
            "帐号已被停用",
        )
    ):
        return {
            "screen": "account_error",
            "needs_human": True,
            "pause_reason": "account_error",
            "hint": "Google 提示该账号不存在、已删除或被停用，请在左侧手机画面核对。",
        }

    # 2. Transient GMS error ("Something went wrong")
    if any(kw in blob_low for kw in ("something went wrong", "出了点问题", "couldn't sign in", "无法登录")):
        retry_btn = _find_button("next", "try again", "下一步", "重试")
        return {
            "screen": "transient_error",
            "needs_human": retry_btn is None,
            "btn_center": retry_btn["center"] if retry_btn else None,
            "hint": "GMS 登录页返回临时网络异常",
        }

    edit_nodes = [n for n in nodes if n["center"] and n["enabled"] and n["class"].endswith("EditText")]
    pw_edits = [n for n in edit_nodes if n["password"]]
    plain_edits = [n for n in edit_nodes if not n["password"]]
    next_btn = _find_button("next", "下一步", "继续", "continue")

    # 3. Post-auth Terms & Google Services consent screens
    agree_btn = _find_button("i agree", "我同意", "agree", "同意")
    if agree_btn and not edit_nodes:
        return {
            "screen": "consent_agree",
            "needs_human": False,
            "btn_center": agree_btn["center"],
            "btn_label": agree_btn["label"] or "I agree",
        }

    accept_btn = _find_button("accept", "接受")
    if accept_btn and not edit_nodes:
        return {
            "screen": "consent_accept",
            "needs_human": False,
            "btn_center": accept_btn["center"],
            "btn_label": accept_btn["label"] or "ACCEPT",
        }

    more_btn = _find_button("more", "更多")
    if more_btn and not edit_nodes and any(
        kw in blob_low for kw in ("google services", "google 服务", "back up", "备份", "play", "drive")
    ):
        return {
            "screen": "consent_more",
            "needs_human": False,
            "btn_center": more_btn["center"],
            "btn_label": more_btn["label"] or "MORE",
        }

    # 4. Password screen
    wrong_pw = any(kw in blob_low for kw in ("wrong password", "密码错误", "密码不正确"))
    if pw_edits or (
        edit_nodes
        and any(kw in blob_low for kw in ("enter your password", "输入您的密码", "forgot password", "忘记密码", "show password", "显示密码"))
    ):
        ed = pw_edits[0] if pw_edits else edit_nodes[0]
        return {
            "screen": "password",
            "needs_human": False,
            "wrong_password": wrong_pw,
            "edit_center": ed["center"],
            "edit_text": ed["text"],
            "next_center": next_btn["center"] if next_btn else None,
        }

    # 5. 2FA TOTP (Google Authenticator 6-digit code) screen
    wrong_code = any(kw in blob_low for kw in ("wrong code", "验证码错误", "验证码有误", "code didn't work"))
    if plain_edits and any(
        kw in blob_low
        for kw in ("google authenticator", "身份验证器", "authenticator app", "6-digit code", "6 位验证码")
    ):
        ed = plain_edits[0]
        return {
            "screen": "totp",
            "needs_human": False,
            "wrong_code": wrong_code,
            "edit_center": ed["center"],
            "edit_text": ed["text"],
            "next_center": next_btn["center"] if next_btn else None,
        }

    # 6. 2SV method chooser where Google Authenticator can be selected
    if not edit_nodes and any(kw in blob_low for kw in ("choose how you want to sign in", "选择登录方式", "2-step verification", "两步验证")):
        auth_opt = _find_button(
            "get a verification code from the google authenticator app",
            "google authenticator",
            "google 身份验证器",
            "身份验证器应用",
        )
        if auth_opt:
            return {
                "screen": "choose_authenticator",
                "needs_human": False,
                "btn_center": auth_opt["center"],
                "btn_label": auth_opt["label"],
            }

    # 7. Manual 2SV / SMS / Phone number / Device prompt challenge
    if any(
        kw in blob_low
        for kw in (
            "2-step verification",
            "两步验证",
            "check your",
            "tap yes",
            "点击“是”",
            "get a verification code",
            "获取验证码",
            "confirm your recovery",
            "确认您的辅助",
            "enter a phone number",
            "输入电话号码",
            "verify it's you",
            "verify it\u2019s you",
            "验证您的身份",
        )
    ) and not any(kw in blob_low for kw in ("forgot email", "忘记了电子邮件地址", "create account", "创建账号")):
        return {
            "screen": "manual_2sv",
            "needs_human": True,
            "pause_reason": "2sv_challenge",
            "hint": "Google 要求两步验证或安全确认，请在左侧手机画面手动确认一次，通过后系统将自动完成 GMS 绑定与快照固化。",
        }

    # 8. Email input screen
    if plain_edits and any(
        kw in blob_low
        for kw in (
            "email or phone",
            "电子邮件地址或电话号码",
            "forgot email",
            "忘记了电子邮件地址",
            "sign in",
            "登录",
            "use your google account",
            "使用您的 google 账号",
        )
    ):
        ed = plain_edits[0]
        return {
            "screen": "email",
            "needs_human": False,
            "edit_center": ed["center"],
            "edit_text": ed["text"],
            "next_center": next_btn["center"] if next_btn else None,
        }

    # 9. Loading / Checking info
    if any(kw in blob_low for kw in ("checking info", "正在核对信息", "just a sec", "请稍候", "signing in", "正在登录")):
        return {"screen": "loading", "needs_human": False}

    # 10. Outside GMS
    if GMS_PKG not in packages and packages:
        return {"screen": "outside_gms", "needs_human": False, "packages": sorted(packages)}

    return {"screen": "unknown", "needs_human": False, "snippet": blob[:160]}


def _append_log(job: dict[str, Any], line: str) -> None:
    ts = time.strftime("%H:%M:%S")
    entry = f"[{ts}] {line}"
    with _JOBS_LOCK:
        logs = job.setdefault("logs", [])
        if not logs or logs[-1] != entry:
            logs.append(entry)
            if len(logs) > 120:
                del logs[:-120]
        job["message"] = line
        job["updated_at"] = time.time()


def _public_job(job: dict[str, Any]) -> dict[str, Any]:
    with _JOBS_LOCK:
        return {
            "job_id": job["job_id"],
            "email": job["email"],
            "target_id": job["target_id"],
            "mode": job["mode"],
            "target": job["target"],
            "slot_id": job["slot_id"],
            "phone_id": job["phone_id"],
            "adb_serial": job["adb_serial"],
            "label": job["label"],
            "short_label": job["short_label"],
            "proxy_port": job["proxy_port"],
            "auto_sleep_cloud": bool(job.get("auto_sleep_cloud", True)),
            "status": job["status"],
            "phase": job["phase"],
            "pause_reason": job.get("pause_reason") or "",
            "last_screen": job.get("last_screen") or "",
            "gms_bound": bool(job.get("gms_bound", False)),
            "gms_accounts": list(job.get("gms_accounts") or []),
            "gmail_app_ready": bool(job.get("gmail_app_ready", False)),
            "play_protect_blocked": bool(job.get("play_protect_blocked", False)),
            "screen_lock_secure": bool(job.get("screen_lock_secure", False)),
            "device_model": str(job.get("device_model") or ""),
            "adb_port": int(job.get("adb_port") or _parse_adb_port(job.get("adb_serial") or "")),
            "chrome_injected": bool(job.get("chrome_injected", False)),
            "chrome_myaccount_cookie": bool(job.get("chrome_myaccount_cookie", False)),
            "cookie_count": int(job.get("cookie_count") or 0),
            "android_id_ssaid": str(job.get("android_id_ssaid") or ""),
            "gsf_android_id": str(job.get("gsf_android_id") or ""),
            "can_receive_google_prompt": bool(job.get("can_receive_google_prompt", False)),
            "seal_tier": job.get("seal_tier") or "",
            "phone_seal": dict(job["phone_seal"]) if isinstance(job.get("phone_seal"), dict) else None,
            "message": job.get("message") or "",
            "logs": list(job.get("logs") or []),
            "has_saved_password": bool(job.get("has_saved_password", False)),
            "has_saved_totp": bool(job.get("has_saved_totp", False)),
            "started_at": job["started_at"],
            "updated_at": job["updated_at"],
        }


def _adb_tap(adb_bin: str, serial: str, center: tuple[int, int]) -> None:
    _adb_shell(adb_bin, serial, f"input tap {int(center[0])} {int(center[1])}", timeout=6.0)


def _adb_fill_and_submit(
    adb_bin: str,
    serial: str,
    *,
    edit_center: tuple[int, int],
    text: str,
    existing_len: int = 0,
    next_center: tuple[int, int] | None = None,
) -> None:
    _adb_tap(adb_bin, serial, edit_center)
    time.sleep(0.35)
    if existing_len > 0:
        del_keys = " ".join(["67"] * min(max(existing_len + 4, 8), 64))
        _adb_shell(adb_bin, serial, f"input keyevent 123; input keyevent {del_keys}", timeout=8.0)
        time.sleep(0.2)
    _adb_shell(adb_bin, serial, f"input text {_escape_adb_text(text)}", timeout=10.0)
    time.sleep(0.35)
    # Always submit via KEYCODE_ENTER (66) after typing into EditText because the soft keyboard
    # covers the bottom [378,798][510,870] NEXT button coordinates from the pre-focus XML dump.
    _adb_shell(adb_bin, serial, "input keyevent 66", timeout=6.0)


def _finalize_gms_phone_seal(
    root: Path,
    job: dict[str, Any],
    *,
    adb_bin: str,
    serial: str,
    gms_bound: bool,
    gms_accounts: list[str],
    auto_sleep_cloud: bool | None = None,
) -> dict[str, Any]:
    import email_directory as _ed  # type: ignore
    import pools_helper as _pools  # type: ignore

    canon = job["email"]
    tid = job["target_id"]
    slot_id = job["slot_id"]
    want_sleep = bool(job.get("auto_sleep_cloud", True)) if auto_sleep_cloud is None else bool(auto_sleep_cloud)
    in_tmp = _is_temp_dir(root)

    with _JOBS_LOCK:
        job["phase"] = "finalizing"
        job["gms_bound"] = bool(gms_bound)
        job["gms_accounts"] = list(gms_accounts)

    gmail_ready = False
    play_protect_blocked = False
    screen_lock_secure = False
    device_model = str(job.get("device_model") or "")
    adb_port = _parse_adb_port(serial)
    android_id_ssaid = ""
    gsf_android_id = ""
    chrome_injected = bool(job.get("chrome_injected", False))
    chrome_myaccount_cookie = False
    cookie_count = int(job.get("cookie_count") or 0)

    if not in_tmp and adb_bin and serial:
        if gms_bound:
            _append_log(job, "📧 正在核验 Gmail App 是否安装可用（不信任未验证的安装退出码）...")
            gmail_ready = launch_gmail_app(adb_bin, serial)
            if gmail_ready:
                time.sleep(1.5)
        if tid == "cloud:isolated" and slot_id and not chrome_injected:
            try:
                inj = _sm.inject_social_slot_gmail(root, slot_id, target_url="")
                chrome_injected = bool(inj.get("ok"))
                cookie_count = int(inj.get("cookie_count") or cookie_count)
            except Exception:
                pass
        elif tid == "cloud:minimal":
            try:
                cap = _pools.android_capture_mobile_session(
                    root,
                    pool="email",
                    email=canon,
                    target_url="https://mail.google.com/mail/u/0/#inbox",
                )
                cookie_count = int(cap.get("cookie_count") or cookie_count)
                chrome_injected = cookie_count > 0 or chrome_injected
            except Exception:
                pass
        hlth = inspect_device_health(adb_bin, serial, slot_id=slot_id, target_id=tid)
        gmail_ready = bool(hlth.get("gmail_app_ready"))
        play_protect_blocked = bool(hlth.get("play_protect_blocked"))
        screen_lock_secure = bool(hlth.get("screen_lock_secure"))
        device_model = str(hlth.get("device_model") or device_model)
        adb_port = int(hlth.get("adb_port") or adb_port)
        android_id_ssaid = str(hlth.get("android_id_ssaid") or "")
        gsf_android_id = str(hlth.get("gsf_android_id") or "")
        if hlth.get("chrome_cookie_count"):
            cookie_count = int(hlth["chrome_cookie_count"])
            chrome_injected = True
        chrome_myaccount_cookie = bool(hlth.get("chrome_myaccount_cookie"))
        if hlth.get("gms_accounts"):
            gms_accounts = list(hlth["gms_accounts"])
            gms_bound = canon in gms_accounts
    else:
        screen_lock_secure = bool(job.get("screen_lock_secure", False))
        gmail_ready = bool(job.get("gmail_app_ready", False))
        play_protect_blocked = bool(job.get("play_protect_blocked", False))

    now = int(time.time())
    seal_tier = "gms_system" if gms_bound else "browser_only"
    prompt_ready = bool(gms_bound and gmail_ready and screen_lock_secure and not play_protect_blocked)
    seal_status = "sealed"
    snapshot_mb = 0.0

    if tid == "cloud:isolated" and slot_id:
        _append_log(job, f"📸 正在为专属云手机 {slot_id} ({device_model or 'SM-S918B'}) 生成持久化快照...")
        snap_res = _sm.snapshot_social_slot(root, slot_id)
        snap_meta = snap_res.get("snapshot") if isinstance(snap_res, dict) else {}
        snapshot_mb = float((snap_meta or {}).get("snapshot_mb") or 0.0)
        if want_sleep:
            _append_log(job, f"❄️ 正在将 {slot_id} 转为冷备省内存态 (0 MB RAM)...")
            _sm.stop_social_slot(root, slot_id)
            seal_status = "sealed_cold"

    clean_gms_accounts = [a for a in gms_accounts if _is_valid_gms_account_email(a)]
    seal_entry: dict[str, Any] = {
        "phone_id": tid,
        "phone_label": str(job.get("short_label") or tid),
        "group": "cloud" if tid.startswith("cloud:") else "physical",
        "slot_id": slot_id,
        "device_model": device_model,
        "adb_port": adb_port,
        "status": seal_status,
        "gms_bound": bool(gms_bound),
        "gms_accounts": clean_gms_accounts,
        "gmail_app_ready": bool(gmail_ready),
        "play_protect_blocked": bool(play_protect_blocked),
        "screen_lock_secure": bool(screen_lock_secure),
        "chrome_injected": bool(chrome_injected),
        "chrome_myaccount_cookie": bool(chrome_myaccount_cookie),
        "cookie_count": cookie_count,
        "android_id_ssaid": android_id_ssaid,
        "gsf_android_id": gsf_android_id,
        "seal_tier": seal_tier,
        "can_receive_google_prompt": prompt_ready,
        "proxy_port": int(job.get("proxy_port") or 0),
        "snapshot_mb": snapshot_mb,
        "sealed_at": now,
    }

    stored = _ed._load_gmail_sessions(root).get(canon) or {}
    phone_seals = dict(stored.get("phone_seals")) if isinstance(stored.get("phone_seals"), dict) else {}
    phone_seals[tid] = seal_entry
    _ed._save_gmail_session_record(root, canon, {"phone_seals": phone_seals})

    if gms_bound and prompt_ready:
        tier_msg = "GMS 已写入且 Gmail/锁屏就绪（注：若已绑真机，Google 仍可能优先弹窗至真机）"
    elif gms_bound:
        warns = []
        if not gmail_ready:
            warns.append("Gmail 未安装/被拦截" if play_protect_blocked else "Gmail App 未安装")
        if not screen_lock_secure:
            warns.append("未设安全锁屏")
        if not chrome_myaccount_cookie:
            warns.append("Chrome myaccount 未登录")
        tier_msg = f"GMS 已写入 AccountManager（{'、'.join(warns) or '弹窗仍可能优先发真机'}）"
    else:
        tier_msg = "仅手机浏览器会话态（未检测到系统级 GMS 账号）"
    sleep_msg = " · 已冷备归档 (0 RAM)" if seal_status == "sealed_cold" else " · 在线待命"
    _append_log(job, f"✅ 手机固化完成：{tier_msg}{sleep_msg}")

    with _JOBS_LOCK:
        job["status"] = "done"
        job["phase"] = "done"
        job["pause_reason"] = ""
        job["gmail_app_ready"] = gmail_ready
        job["play_protect_blocked"] = play_protect_blocked
        job["screen_lock_secure"] = screen_lock_secure
        job["device_model"] = device_model
        job["adb_port"] = adb_port
        job["android_id_ssaid"] = android_id_ssaid
        job["gsf_android_id"] = gsf_android_id
        job["chrome_injected"] = chrome_injected
        job["chrome_myaccount_cookie"] = chrome_myaccount_cookie
        job["cookie_count"] = cookie_count
        job["can_receive_google_prompt"] = prompt_ready
        job["seal_tier"] = seal_tier
        job["phone_seal"] = seal_entry
        job["updated_at"] = time.time()

    return {
        "ok": True,
        "email": canon,
        "target_id": tid,
        "gms_bound": bool(gms_bound),
        "seal_tier": seal_tier,
        "phone_seal": seal_entry,
        "phone_seals": phone_seals,
        "job": _public_job(job),
    }


def _run_gms_worker(root: Path, job: dict[str, Any]) -> None:
    import pools_helper as _pools  # type: ignore

    canon = job["email"]
    tid = job["target_id"]
    in_tmp = _is_temp_dir(root)
    adb_bin = _sm._adb_bin() if not in_tmp else "adb"

    try:
        serial = ""
        slot_id = job["slot_id"]
        proxy_port = int(job.get("proxy_port") or 0)

        if tid == "cloud:isolated":
            _append_log(job, f"🚀 正在拉起专属隔离云手机 {slot_id}（同号同代理 :{proxy_port}）...")
            launch_res = _sm.launch_social_slot(
                root,
                slot_id,
                install_app=False,
                open_app=False,
                auto_inject_gmail=True,
            )
            serial = str(launch_res.get("adb_serial") or "")
            proxy_port = int(launch_res.get("proxy_port") or proxy_port or 0)
            with _JOBS_LOCK:
                job["adb_serial"] = serial
                job["proxy_port"] = proxy_port
                job["chrome_injected"] = bool(launch_res.get("gmail_injected"))
                job["cookie_count"] = int(launch_res.get("gmail_cookie_count") or 0)
            prepare_phone_for_gms(adb_bin, serial, set_local_tproxy=True)
            if ensure_gmail_app_installed(adb_bin, serial):
                with _JOBS_LOCK:
                    job["gmail_app_ready"] = True

        elif tid == "cloud:minimal":
            _append_log(job, f"🚀 正在准备极简云手机 :15556（代理 :{proxy_port or 7890}）...")
            _pools.android_recovery_launch(root, proxy_port=proxy_port or 7890, wait_boot=True, install_numberify=False)
            serial = "127.0.0.1:15556"
            with _JOBS_LOCK:
                job["adb_serial"] = serial
            prepare_phone_for_gms(adb_bin, serial, set_local_tproxy=False)
            try:
                imp = _pools.android_import_account_session(
                    root,
                    pool="email",
                    email=canon,
                    target_url="https://mail.google.com/mail/u/0/#inbox",
                    proxy_port=proxy_port or 0,
                )
                with _JOBS_LOCK:
                    job["chrome_injected"] = True
                    job["cookie_count"] = int(imp.get("cookie_count") or 0)
            except Exception:
                pass

        elif tid.startswith("physical:") or tid.startswith("physical_ts:"):
            serial = str(job.get("adb_serial") or "")
            prepare_phone_for_gms(adb_bin, serial, set_local_tproxy=False)

        if not serial:
            raise RuntimeError("未能获取目标手机的 ADB 连接序列号")

        bound_accts = inspect_device_gms_accounts(adb_bin, serial)
        if canon in bound_accts:
            _append_log(job, f"🎉 检测到该手机系统 AccountManager 已绑定 {canon} (com.google)！")
            _finalize_gms_phone_seal(
                root,
                job,
                adb_bin=adb_bin,
                serial=serial,
                gms_bound=True,
                gms_accounts=bound_accts,
            )
            return

        with _JOBS_LOCK:
            job["phase"] = "running"
        _append_log(job, "🔐 正在打开 Android 系统级 Google 账号绑定向导 (ADD_ACCOUNT_SETTINGS)...")
        launch_gms_add_account(adb_bin, serial)

        creds = cred_lookup.load_credentials_for_account(root, email=canon)
        saved_pw = str(creds.get("password") or "")
        saved_totp = str(creds.get("totp_secret") or "")
        with _JOBS_LOCK:
            job["has_saved_password"] = bool(saved_pw)
            job["has_saved_totp"] = bool(saved_totp)

        state: dict[str, Any] = {
            "last_email_at": 0.0,
            "email_attempts": 0,
            "last_pw_at": 0.0,
            "pw_attempts": 0,
            "last_totp_code": "",
            "totp_attempts": 0,
            "last_consent_at": 0.0,
            "transient_retries": 0,
            "outside_relaunches": 0,
            "last_relaunch_at": time.time(),
        }

        deadline = time.time() + 900.0
        while time.time() < deadline:
            if job.get("_stop"):
                return

            bound_accts = inspect_device_gms_accounts(adb_bin, serial)
            if canon in bound_accts:
                _append_log(job, f"🎉 系统级 GMS 绑定核验通过：{canon} 已写入 Android AccountManager！")
                _finalize_gms_phone_seal(
                    root,
                    job,
                    adb_bin=adb_bin,
                    serial=serial,
                    gms_bound=True,
                    gms_accounts=bound_accts,
                )
                return

            xml_text = dump_ui_xml(adb_bin, serial, job_tag=job["job_id"][-8:])
            cls_res = parse_and_classify_gms_xml(xml_text, target_email=canon)
            scr = str(cls_res.get("screen") or "unknown")
            with _JOBS_LOCK:
                job["last_screen"] = scr

            now = time.time()

            if job.get("phase") == "waiting_human":
                pr = str(job.get("pause_reason") or "")
                auto_resumable = (
                    (pr == "captcha" and scr not in ("captcha", "empty", "parse_error", "loading", "unknown"))
                    or (pr == "need_password" and scr in ("totp", "choose_authenticator", "consent_agree", "consent_more", "consent_accept"))
                    or (pr in ("2sv_challenge", "need_2fa", "wrong_totp") and scr in ("consent_agree", "consent_more", "consent_accept"))
                )
                if auto_resumable:
                    with _JOBS_LOCK:
                        job["phase"] = "running"
                        job["pause_reason"] = ""
                    _append_log(job, f"▶️ 检测到人工步骤已完成（进入 {scr}），自动恢复后续 GMS 绑定流程...")
                else:
                    time.sleep(2.4)
                    continue

            if scr == "captcha":
                with _JOBS_LOCK:
                    job["phase"] = "waiting_human"
                    job["pause_reason"] = "captcha"
                _append_log(job, str(cls_res.get("hint") or "⏸ 检测到 Google 人机验证（reCAPTCHA），请在左侧手机画面手动勾选并点下一步"))
                time.sleep(2.5)
                continue

            if scr == "account_error":
                with _JOBS_LOCK:
                    job["phase"] = "waiting_human"
                    job["pause_reason"] = "account_error"
                _append_log(job, f"⚠️ {cls_res.get('hint')}")
                time.sleep(3.0)
                continue

            if scr == "manual_2sv":
                with _JOBS_LOCK:
                    job["phase"] = "waiting_human"
                    job["pause_reason"] = "2sv_challenge"
                _append_log(job, f"⏸ {cls_res.get('hint')}")
                time.sleep(2.5)
                continue

            if scr == "email":
                cur_txt = str(cls_res.get("edit_text") or "").strip().lower()
                local_part = canon.split("@", 1)[0]
                if now - state["last_email_at"] >= 9.0:
                    if state["email_attempts"] >= 3:
                        with _JOBS_LOCK:
                            job["phase"] = "waiting_human"
                            job["pause_reason"] = "email_retry_limit"
                        _append_log(job, "⏸ 邮箱自动提交已重试 3 次仍停留在登录页，请在左侧手机画面检查或手动点下一步。")
                    elif cur_txt in (canon, local_part):
                        _append_log(job, f"➡️ 邮箱输入框已就绪 ({canon})，正在点击下一步...")
                        if cls_res.get("next_center"):
                            _adb_tap(adb_bin, serial, cls_res["next_center"])
                        else:
                            _adb_shell(adb_bin, serial, "input keyevent 66", timeout=6.0)
                        state["last_email_at"] = now
                        state["email_attempts"] += 1
                    elif cls_res.get("edit_center"):
                        _append_log(job, f"⌨️ 正在自动填入 Gmail 账号：{canon} 并提交下一步...")
                        existing_len = len(cur_txt) if ("@" in cur_txt and "email" not in cur_txt) else 0
                        _adb_fill_and_submit(
                            adb_bin,
                            serial,
                            edit_center=cls_res["edit_center"],
                            text=canon,
                            existing_len=existing_len,
                            next_center=cls_res.get("next_center"),
                        )
                        state["last_email_at"] = now
                        state["email_attempts"] += 1

            elif scr == "password":
                creds = cred_lookup.load_credentials_for_account(root, email=canon)
                saved_pw = str(creds.get("password") or "")
                with _JOBS_LOCK:
                    job["has_saved_password"] = bool(saved_pw)
                if cls_res.get("wrong_password") and state["pw_attempts"] >= 1:
                    with _JOBS_LOCK:
                        job["phase"] = "waiting_human"
                        job["pause_reason"] = "wrong_password"
                    _append_log(job, "⏸ Google 提示已存密码不正确，已停止自动重试以防锁号，请在左侧手机画面手动输入最新密码。")
                elif not saved_pw:
                    with _JOBS_LOCK:
                        job["phase"] = "waiting_human"
                        job["pause_reason"] = "need_password"
                    _append_log(job, "⏸ 凭据库暂无该邮箱密码，请在左侧手机画面手动输入密码并点下一步（后续协议将自动同意并固化）。")
                elif now - state["last_pw_at"] >= 14.0 and state["pw_attempts"] < 2 and cls_res.get("edit_center"):
                    _append_log(job, "🔑 正在自动填入已存密码并提交下一步...")
                    _adb_fill_and_submit(
                        adb_bin,
                        serial,
                        edit_center=cls_res["edit_center"],
                        text=saved_pw,
                        existing_len=0,
                        next_center=cls_res.get("next_center"),
                    )
                    state["last_pw_at"] = now
                    state["pw_attempts"] += 1

            elif scr == "choose_authenticator":
                if cls_res.get("btn_center") and now - state["last_consent_at"] >= 3.0:
                    _append_log(job, "🛡️ 正在选择 Google Authenticator 两步验证方式...")
                    _adb_tap(adb_bin, serial, cls_res["btn_center"])
                    state["last_consent_at"] = now

            elif scr == "totp":
                creds = cred_lookup.load_credentials_for_account(root, email=canon)
                saved_totp = str(creds.get("totp_secret") or "")
                with _JOBS_LOCK:
                    job["has_saved_totp"] = bool(saved_totp)
                code = cred_lookup.compute_totp(saved_totp) if saved_totp else ""
                if cls_res.get("wrong_code") and state["totp_attempts"] >= 2:
                    with _JOBS_LOCK:
                        job["phase"] = "waiting_human"
                        job["pause_reason"] = "wrong_totp"
                    _append_log(job, "⏸ TOTP 验证码未被接受，请在左侧手机画面核对手动输入。")
                elif not code:
                    with _JOBS_LOCK:
                        job["phase"] = "waiting_human"
                        job["pause_reason"] = "need_2fa"
                    _append_log(job, "⏸ 该账号未配置 2FA TOTP 密钥，请在左侧手机画面手动输入 6 位验证码。")
                elif code != state["last_totp_code"] and cls_res.get("edit_center"):
                    _append_log(job, "🛡️ 正在自动计算并填入实时 6 位 2FA TOTP 动态验证码...")
                    _adb_fill_and_submit(
                        adb_bin,
                        serial,
                        edit_center=cls_res["edit_center"],
                        text=code,
                        existing_len=0,
                        next_center=cls_res.get("next_center"),
                    )
                    state["last_totp_code"] = code
                    state["totp_attempts"] += 1

            elif scr in ("consent_agree", "consent_more", "consent_accept"):
                if cls_res.get("btn_center") and now - state["last_consent_at"] >= 2.3:
                    lbl = str(cls_res.get("btn_label") or scr)
                    _append_log(job, f"📜 正在自动确认 Google 服务条款/授权按钮：「{lbl}」...")
                    _adb_tap(adb_bin, serial, cls_res["btn_center"])
                    state["last_consent_at"] = now

            elif scr == "transient_error":
                if cls_res.get("btn_center") and state["transient_retries"] < 1:
                    state["transient_retries"] += 1
                    _append_log(job, "🔄 GMS 返回临时网络波动提示，正在自动重试一次...")
                    _adb_tap(adb_bin, serial, cls_res["btn_center"])
                else:
                    with _JOBS_LOCK:
                        job["phase"] = "waiting_human"
                        job["pause_reason"] = "transient_error"
                    _append_log(job, "⏸ GMS 登录页提示网络/服务异常，请点击右侧「➕ 重新打开 GMS 绑号」或在手机画面点重试。")

            elif scr == "outside_gms":
                if state["outside_relaunches"] < 2 and now - state["last_relaunch_at"] >= 8.0:
                    state["outside_relaunches"] += 1
                    state["last_relaunch_at"] = now
                    _append_log(job, "🔄 检测到画面退回桌面且尚未完成 GMS 绑定，正在重新拉起 Google 绑号向导...")
                    launch_gms_add_account(adb_bin, serial)

            time.sleep(2.2)

        with _JOBS_LOCK:
            if job.get("status") == "running":
                job["phase"] = "waiting_human"
                job["pause_reason"] = "timeout"
        _append_log(job, "⏸ 自动监控已达 15 分钟上限，您仍可在左侧手机画面继续操作并点击「立即核验并固化」。")

    except Exception as exc:
        with _JOBS_LOCK:
            job["status"] = "error"
            job["phase"] = "error"
        _append_log(job, f"❌ 手机 GMS 绑号启动异常：{exc}")


def start_gms_phone_seal_job(
    root: Path,
    email_addr: str,
    *,
    target_id: str = "cloud:isolated",
    auto_sleep_cloud: bool = True,
    run_bg_in_temp: bool = False,
) -> dict[str, Any]:
    """Allocate phone target and start async GMS system-level account binding job."""
    canon, slug = gsv.canonical_email(str(email_addr or "").strip())
    if not canon:
        raise ValueError("请提供有效的 Gmail 地址")
    tid = str(target_id or "cloud:isolated").strip()
    t_meta = _st.resolve_seal_target_meta(root, "phone", tid)
    in_tmp = _is_temp_dir(root)

    with _JOBS_LOCK:
        for old in _GMS_JOBS.values():
            if old.get("email") == canon and old.get("status") == "running":
                old["_stop"] = True
                old["status"] = "cancelled"
                old["phase"] = "cancelled"

    proxy_port = 0
    proxy_node = ""
    if not in_tmp:
        try:
            pin = gsv.resolve_pinned_proxy(root, canon, auto_assign=True)
            proxy_port = int(pin.get("proxy_port") or 0)
            proxy_node = str(pin.get("proxy_node") or "")
        except Exception:
            proxy_port = 0

    mode = "isolated"
    viewer_target = ""
    slot_id = ""
    phone_id = ""
    adb_serial = ""
    label = str(t_meta.get("name") or tid)
    short_label = str(t_meta.get("short_label") or tid)

    if tid == "cloud:isolated":
        mode = "isolated"
        sm_cfg = _sm._load_config(root)
        existing_slot = None
        for a in sm_cfg.get("accounts") or []:
            if not isinstance(a, dict):
                continue
            ce_a, _ = gsv.canonical_email(str(a.get("email") or a.get("sealed_gmail_canonical") or ""))
            if ce_a == canon:
                if a.get("platform") == "multi" or existing_slot is None:
                    existing_slot = a
                    if a.get("platform") == "multi":
                        break
        if existing_slot is not None:
            slot_id = _sm._sanitize_slot_id(str(existing_slot.get("name") or ""))
            proxy_port = int(existing_slot.get("proxy_port") or proxy_port or 0)
        else:
            slot_id = _sm._sanitize_slot_id(f"gmail_{slug or canon.split('@')[0]}")
            _sm.add_social_account(
                root,
                name=slot_id,
                platform="multi",
                handle=canon.split("@", 1)[0],
                email=canon,
                proxy_port=proxy_port,
                proxy_node=proxy_node,
                device_template="samsung_s23u",
                note=f"邮箱固化底座专属 GMS 云手机 ({canon})",
            )
        viewer_target = f"emulator:{slot_id}"
        label = str(t_meta.get("name") or f"专属隔离云手机 ({slot_id})")
        short_label = str(t_meta.get("short_label") or "专属云手机")

    elif tid == "cloud:minimal":
        mode = "minimal"
        viewer_target = "emulator"
        adb_serial = "127.0.0.1:15556"
        proxy_port = proxy_port or 7890
        auto_sleep_cloud = False
        label = str(t_meta.get("name") or "极简恢复手机 (Redroid :15556)")
        short_label = str(t_meta.get("short_label") or "极简手机 :15556")

    elif tid.startswith("physical:") or tid.startswith("physical_ts:"):
        if _scrcpy is None:
            raise RuntimeError("scrcpy_bridge 模块不可用")
        mode = "physical"
        auto_sleep_cloud = False
        if tid.startswith("physical_ts:"):
            ip = tid.split(":", 1)[1].strip()
            conn = _scrcpy.connect_remote_phone(root, host=ip, port=5555)
            phone_id = str((conn.get("phone") or {}).get("id") or conn.get("id") or "")
            adb_serial = str((conn.get("phone") or {}).get("serial") or f"{ip}:5555")
            tid = f"physical:{phone_id}" if phone_id else tid
        else:
            phone_id = tid.split(":", 1)[1].strip()
            _, adb_serial, _ = _scrcpy.resolve_phone_target_serial(root, f"phone:{phone_id}")
        viewer_target = f"phone:{phone_id}"
        label = str(t_meta.get("name") or phone_id)
        short_label = str(t_meta.get("short_label") or phone_id)
    else:
        raise ValueError(f"不支持的手机固化目标: {tid}")

    creds = cred_lookup.load_credentials_for_account(root, email=canon)
    now = time.time()
    job_id = f"gms_{int(now * 1000)}_{uuid.uuid4().hex[:6]}"

    init_msg = (
        f"正在启动 {short_label} 并执行 Android 系统级 GMS 自动绑号（已禁用 WebView Tester · 代理 :{proxy_port}）..."
        if not in_tmp
        else f"测试模式：{short_label} GMS 绑号任务已就绪"
    )

    job: dict[str, Any] = {
        "job_id": job_id,
        "email": canon,
        "target_id": tid,
        "mode": mode,
        "target": viewer_target,
        "slot_id": slot_id,
        "phone_id": phone_id,
        "adb_serial": adb_serial,
        "label": label,
        "short_label": short_label,
        "proxy_port": proxy_port,
        "auto_sleep_cloud": bool(auto_sleep_cloud),
        "status": "running",
        "phase": "booting" if not in_tmp else "waiting_human",
        "pause_reason": "",
        "last_screen": "",
        "gms_bound": False,
        "gms_accounts": [],
        "gmail_app_ready": False,
        "chrome_injected": False,
        "cookie_count": 0,
        "seal_tier": "",
        "phone_seal": None,
        "message": init_msg,
        "logs": [f"[{time.strftime('%H:%M:%S')}] {init_msg}"],
        "has_saved_password": bool(creds.get("password")),
        "has_saved_totp": bool(creds.get("totp_secret")),
        "started_at": now,
        "updated_at": now,
        "_stop": False,
    }
    with _JOBS_LOCK:
        _GMS_JOBS[job_id] = job

    if not in_tmp or run_bg_in_temp:
        th = threading.Thread(target=_run_gms_worker, args=(root, job), daemon=True, name=f"gms-seal-{job_id}")
        th.start()

    return {
        "ok": True,
        "job_id": job_id,
        "email": canon,
        "target_id": tid,
        "mode": mode,
        "target": viewer_target,
        "slot_id": slot_id,
        "phone_id": phone_id,
        "label": label,
        "short_label": short_label,
        "proxy_port": proxy_port,
        "injected": False,
        "cookie_count": 0,
        "auto_sleep_cloud": bool(auto_sleep_cloud),
        "message": init_msg,
        "job": _public_job(job),
    }


def get_gms_phone_seal_job(job_id: str) -> dict[str, Any]:
    with _JOBS_LOCK:
        job = _GMS_JOBS.get(str(job_id or ""))
    if not job:
        raise KeyError(f"GMS 手机固化任务不存在或已过期: {job_id}")
    return {"ok": True, "job": _public_job(job)}


def list_gms_phone_seal_jobs() -> list[dict[str, Any]]:
    with _JOBS_LOCK:
        jobs = list(_GMS_JOBS.values())
    jobs.sort(key=lambda j: float(j.get("started_at") or 0), reverse=True)
    return [_public_job(j) for j in jobs[:30]]


def cancel_gms_phone_seal_job(root: Path, job_id: str) -> dict[str, Any]:
    with _JOBS_LOCK:
        job = _GMS_JOBS.get(str(job_id or ""))
        if not job:
            return {"ok": True, "cancelled": False, "job_id": job_id}
        job["_stop"] = True
        if job.get("status") == "running":
            job["status"] = "cancelled"
            job["phase"] = "cancelled"
    _append_log(job, "⏹ 已关闭手机固化任务面板")
    return {"ok": True, "cancelled": True, "job": _public_job(job)}


def gms_phone_seal_job_action(
    root: Path,
    job_id: str,
    action: str,
    *,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    with _JOBS_LOCK:
        job = _GMS_JOBS.get(str(job_id or ""))
    if not job:
        raise KeyError(f"GMS 手机固化任务不存在: {job_id}")

    act = str(action or "").strip().lower()
    body = payload if isinstance(payload, dict) else {}
    in_tmp = _is_temp_dir(root)
    adb_bin = _sm._adb_bin() if not in_tmp else "adb"
    serial = str(job.get("adb_serial") or "")
    canon = job["email"]

    if "auto_sleep_cloud" in body:
        with _JOBS_LOCK:
            job["auto_sleep_cloud"] = bool(body.get("auto_sleep_cloud"))
        if act == "set_auto_sleep":
            return {"ok": True, "action": act, "job": _public_job(job)}

    if act == "resume_auto":
        with _JOBS_LOCK:
            if job.get("status") == "running":
                job["phase"] = "running"
                job["pause_reason"] = ""
        _append_log(job, "▶️ 已手动触发继续自动 GMS 绑定流程...")
        return {"ok": True, "action": act, "job": _public_job(job)}

    if act == "open_gms_add":
        if not in_tmp and adb_bin and serial:
            prepare_phone_for_gms(adb_bin, serial, set_local_tproxy=(job["target_id"] == "cloud:isolated"))
            launch_gms_add_account(adb_bin, serial)
        with _JOBS_LOCK:
            if job.get("status") == "running":
                job["phase"] = "running"
                job["pause_reason"] = ""
        _append_log(job, "➕ 已在手机拉起 Android 系统级 Google 账号绑定向导")
        return {"ok": True, "action": act, "job": _public_job(job)}

    if act == "open_google_devices":
        if not in_tmp and adb_bin and serial:
            _adb_shell(
                adb_bin,
                serial,
                "am start -a android.intent.action.VIEW -d 'https://myaccount.google.com/device-activity?hl=zh-CN' -p org.chromium.chrome",
                timeout=8.0,
            )
        _append_log(job, "🔍 已在手机 Chrome 打开 Google 您的设备页 (myaccount.google.com/device-activity)")
        return {"ok": True, "action": act, "job": _public_job(job)}

    if act == "open_gmail_app":
        ok_gm = False
        if not in_tmp and adb_bin and serial:
            ok_gm = launch_gmail_app(adb_bin, serial)
        _append_log(job, "📧 已打开手机 Gmail App（可查看收件箱或点击 Google 数字验证通知）" if ok_gm or in_tmp else "⚠️ Gmail App 未安装或启动失败")
        return {"ok": True, "action": act, "launched": ok_gm, "job": _public_job(job)}

    if act == "inject_chrome":
        cnt = 0
        if not in_tmp:
            if job["target_id"] == "cloud:isolated" and job.get("slot_id"):
                inj = _sm.inject_social_slot_gmail(root, str(job["slot_id"]), target_url="https://mail.google.com/mail/u/0/#inbox")
                cnt = int(inj.get("cookie_count") or 0)
            elif job["target_id"] == "cloud:minimal":
                import pools_helper as _pools  # type: ignore
                imp = _pools.android_import_account_session(
                    root,
                    pool="email",
                    email=canon,
                    target_url="https://mail.google.com/mail/u/0/#inbox",
                    proxy_port=int(job.get("proxy_port") or 7890),
                )
                cnt = int(imp.get("cookie_count") or 0)
        with _JOBS_LOCK:
            job["chrome_injected"] = cnt > 0 or job.get("chrome_injected", False)
            job["cookie_count"] = cnt or job.get("cookie_count", 0)
        _append_log(job, f"🌐 已同步注入 {cnt} 条主机 Gmail Cookie 到手机 Chrome")
        return {"ok": True, "action": act, "cookie_count": cnt, "job": _public_job(job)}

    if act == "fill_email":
        if not in_tmp and adb_bin and serial:
            _adb_shell(adb_bin, serial, f"input text {_escape_adb_text(canon)}", timeout=8.0)
        _append_log(job, f"📋 已向当前焦点填入邮箱：{canon}")
        return {"ok": True, "action": act, "job": _public_job(job)}

    if act == "fill_password":
        creds = cred_lookup.load_credentials_for_account(root, email=canon)
        pw = str(creds.get("password") or "")
        if not pw:
            raise ValueError("凭据库中尚未保存该邮箱密码，请直接在手机画面或底部输入框输入")
        if not in_tmp and adb_bin and serial:
            _adb_shell(adb_bin, serial, f"input text {_escape_adb_text(pw)}", timeout=8.0)
        _append_log(job, "🔑 已向当前焦点填入已存密码")
        return {"ok": True, "action": act, "job": _public_job(job)}

    if act == "fill_totp":
        creds = cred_lookup.load_credentials_for_account(root, email=canon)
        sec = str(creds.get("totp_secret") or "")
        code = cred_lookup.compute_totp(sec) if sec else ""
        if not code:
            raise ValueError("该邮箱未配置有效的 2FA TOTP 密钥")
        if not in_tmp and adb_bin and serial:
            _adb_shell(adb_bin, serial, f"input text {_escape_adb_text(code)}", timeout=8.0)
        _append_log(job, "🛡️ 已向当前焦点填入实时 6 位 2FA 验证码")
        return {"ok": True, "action": act, "code": code, "job": _public_job(job)}

    if act in ("press_enter", "phone_back", "phone_home"):
        kc = 66 if act == "press_enter" else (4 if act == "phone_back" else 3)
        if not in_tmp and adb_bin and serial:
            _adb_shell(adb_bin, serial, f"input keyevent {kc}", timeout=6.0)
        lbl = "回车/下一步" if kc == 66 else ("返回键" if kc == 4 else "主页键")
        _append_log(job, f"⌨️ 已发送手机按键：{lbl}")
        return {"ok": True, "action": act, "job": _public_job(job)}

    if act == "complete_now":
        with _JOBS_LOCK:
            job["_stop"] = True
        bound_accts = inspect_device_gms_accounts(adb_bin, serial) if (not in_tmp and adb_bin and serial) else []
        is_bound = (canon in bound_accts) if not in_tmp else bool(body.get("gms_bound", False))
        want_sleep = body.get("auto_sleep_cloud") if "auto_sleep_cloud" in body else None
        return _finalize_gms_phone_seal(
            root,
            job,
            adb_bin=adb_bin,
            serial=serial,
            gms_bound=is_bound,
            gms_accounts=bound_accts,
            auto_sleep_cloud=want_sleep,
        )

    if act == "sleep_now":
        with _JOBS_LOCK:
            job["_stop"] = True
        slot_id = str(job.get("slot_id") or "")
        if job["target_id"] == "cloud:isolated" and slot_id:
            _sm.snapshot_social_slot(root, slot_id)
            _sm.stop_social_slot(root, slot_id)
            import email_directory as _ed  # type: ignore
            stored = _ed._load_gmail_sessions(root).get(canon) or {}
            phone_seals = dict(stored.get("phone_seals")) if isinstance(stored.get("phone_seals"), dict) else {}
            if "cloud:isolated" in phone_seals and isinstance(phone_seals["cloud:isolated"], dict):
                phone_seals["cloud:isolated"] = {**phone_seals["cloud:isolated"], "status": "sealed_cold"}
                _ed._save_gmail_session_record(root, canon, {"phone_seals": phone_seals})
        with _JOBS_LOCK:
            job["status"] = "done"
            job["phase"] = "done"
        _append_log(job, f"❄️ 已将云手机 {slot_id or job['short_label']} 快照并转为冷备省内存态 (0 MB RAM)")
        return {"ok": True, "action": act, "job": _public_job(job)}

    raise ValueError(f"不支持的手机 GMS 任务动作: {action}")


def wake_gms_phone_for_verification(
    root: Path,
    email_addr: str,
    *,
    target_id: str = "cloud:isolated",
) -> dict[str, Any]:
    """Wake a sealed GMS phone so the user can tap Google Prompt verification numbers right in the page."""
    import email_directory as _ed  # type: ignore

    canon, slug = gsv.canonical_email(str(email_addr or "").strip())
    if not canon:
        raise ValueError("请提供有效的 Gmail 地址")
    tid = str(target_id or "cloud:isolated").strip()
    t_meta = _st.resolve_seal_target_meta(root, "phone", tid)
    in_tmp = _is_temp_dir(root)

    stored = _ed._load_gmail_sessions(root).get(canon) or {}
    phone_seals = dict(stored.get("phone_seals")) if isinstance(stored.get("phone_seals"), dict) else {}
    existing_seal = phone_seals.get(tid) if isinstance(phone_seals.get(tid), dict) else {}

    slot_id = str((existing_seal or {}).get("slot_id") or "")
    proxy_port = int((existing_seal or {}).get("proxy_port") or 0)
    adb_serial = ""
    viewer_target = ""

    if tid == "cloud:isolated":
        if not slot_id:
            slot_id = _sm._sanitize_slot_id(f"gmail_{slug or canon.split('@')[0]}")
        viewer_target = f"emulator:{slot_id}"
        if not in_tmp:
            launch_res = _sm.launch_social_slot(
                root,
                slot_id,
                install_app=False,
                open_app=False,
                auto_inject_gmail=False,
            )
            adb_serial = str(launch_res.get("adb_serial") or "")
            proxy_port = int(launch_res.get("proxy_port") or proxy_port or 0)
    elif tid == "cloud:minimal":
        viewer_target = "emulator"
        adb_serial = "127.0.0.1:15556"
        if not in_tmp:
            import pools_helper as _pools  # type: ignore
            _pools.android_recovery_launch(root, proxy_port=proxy_port or 7890, wait_boot=True, install_numberify=False)
    elif tid.startswith("physical:"):
        phone_id = tid.split(":", 1)[1].strip()
        viewer_target = f"phone:{phone_id}"
        if _scrcpy is not None and not in_tmp:
            _, adb_serial, _ = _scrcpy.resolve_phone_target_serial(root, viewer_target)
    else:
        raise ValueError(f"不支持唤醒的手机目标: {tid}")

    gms_bound = bool((existing_seal or {}).get("gms_bound", False))
    gms_accounts: list[str] = list((existing_seal or {}).get("gms_accounts") or [])

    gmail_app_ready = bool((existing_seal or {}).get("gmail_app_ready", False))
    play_protect_blocked = bool((existing_seal or {}).get("play_protect_blocked", False))
    screen_lock_secure = bool((existing_seal or {}).get("screen_lock_secure", False))
    device_model = str((existing_seal or {}).get("device_model") or "")
    adb_port = int((existing_seal or {}).get("adb_port") or _parse_adb_port(adb_serial))
    chrome_cookie_count = int((existing_seal or {}).get("cookie_count") or 0)
    chrome_myaccount_cookie = bool((existing_seal or {}).get("chrome_myaccount_cookie", False))
    android_id_ssaid = str((existing_seal or {}).get("android_id_ssaid") or "")
    gsf_android_id = str((existing_seal or {}).get("gsf_android_id") or "")

    if not in_tmp and adb_serial:
        adb_bin = _sm._adb_bin()
        prepare_phone_for_gms(adb_bin, adb_serial, set_local_tproxy=(tid == "cloud:isolated"))
        hlth = inspect_device_health(adb_bin, adb_serial, slot_id=slot_id, target_id=tid)
        gms_accounts = list(hlth.get("gms_accounts") or [])
        gms_bound = canon in gms_accounts
        gmail_app_ready = bool(hlth.get("gmail_app_ready"))
        play_protect_blocked = bool(hlth.get("play_protect_blocked"))
        screen_lock_secure = bool(hlth.get("screen_lock_secure"))
        device_model = str(hlth.get("device_model") or device_model)
        adb_port = int(hlth.get("adb_port") or adb_port)
        chrome_cookie_count = int(hlth.get("chrome_cookie_count") or chrome_cookie_count)
        chrome_myaccount_cookie = bool(hlth.get("chrome_myaccount_cookie"))
        android_id_ssaid = str(hlth.get("android_id_ssaid") or android_id_ssaid)
        gsf_android_id = str(hlth.get("gsf_android_id") or gsf_android_id)
        if gmail_app_ready:
            launch_gmail_app(adb_bin, adb_serial)
        prompt_ready = bool(gms_bound and gmail_app_ready and screen_lock_secure and not play_protect_blocked)
        if existing_seal:
            phone_seals[tid] = {
                **existing_seal,
                "status": "sealed",
                "gms_bound": gms_bound,
                "gms_accounts": gms_accounts,
                "gmail_app_ready": gmail_app_ready,
                "play_protect_blocked": play_protect_blocked,
                "screen_lock_secure": screen_lock_secure,
                "device_model": device_model,
                "adb_port": adb_port,
                "cookie_count": chrome_cookie_count,
                "chrome_myaccount_cookie": chrome_myaccount_cookie,
                "android_id_ssaid": android_id_ssaid,
                "gsf_android_id": gsf_android_id,
                "can_receive_google_prompt": prompt_ready,
            }
            _ed._save_gmail_session_record(root, canon, {"phone_seals": phone_seals})
    else:
        prompt_ready = bool(gms_bound and gmail_app_ready and screen_lock_secure and not play_protect_blocked)

    now = time.time()
    job_id = f"gms_wake_{int(now * 1000)}_{uuid.uuid4().hex[:5]}"
    short_label = str(t_meta.get("short_label") or (existing_seal or {}).get("phone_label") or tid)
    if gms_bound and prompt_ready:
        msg = f"📲 已唤醒 {short_label} {device_model}（:{adb_port} · GMS 在线）。注：若账号已绑真机，Google 仍可能优先将数字弹窗发给真机。"
    elif gms_bound:
        warns = []
        if not gmail_app_ready:
            warns.append("Gmail 未安装/被拦截" if play_protect_blocked else "Gmail App 未安装")
        if not screen_lock_secure:
            warns.append("未设安全锁屏")
        msg = f"📲 已唤醒 {short_label} {device_model}（:{adb_port} · GMS 已写入，但{'、'.join(warns)}，Google 弹窗可能仍发往真机）。"
    else:
        msg = f"📲 已唤醒 {short_label}（当前尚未检测到 GMS 系统级绑号，可点「➕ 打开 GMS 绑号」补绑）。"

    job: dict[str, Any] = {
        "job_id": job_id,
        "email": canon,
        "target_id": tid,
        "mode": "isolated" if tid == "cloud:isolated" else ("minimal" if tid == "cloud:minimal" else "physical"),
        "target": viewer_target,
        "slot_id": slot_id,
        "phone_id": tid.split(":", 1)[1] if tid.startswith("physical:") else "",
        "adb_serial": adb_serial,
        "label": str(t_meta.get("name") or short_label),
        "short_label": short_label,
        "proxy_port": proxy_port,
        "auto_sleep_cloud": True,
        "status": "running",
        "phase": "awake_verify",
        "pause_reason": "",
        "last_screen": "awake_verify",
        "gms_bound": gms_bound,
        "gms_accounts": gms_accounts,
        "gmail_app_ready": gmail_app_ready,
        "play_protect_blocked": play_protect_blocked,
        "screen_lock_secure": screen_lock_secure,
        "device_model": device_model,
        "adb_port": adb_port,
        "android_id_ssaid": android_id_ssaid,
        "gsf_android_id": gsf_android_id,
        "can_receive_google_prompt": prompt_ready,
        "chrome_injected": bool((existing_seal or {}).get("chrome_injected", False) or chrome_cookie_count > 0),
        "chrome_myaccount_cookie": chrome_myaccount_cookie,
        "cookie_count": chrome_cookie_count,
        "seal_tier": "gms_system" if gms_bound else "browser_only",
        "phone_seal": existing_seal or None,
        "message": msg,
        "logs": [f"[{time.strftime('%H:%M:%S')}] {msg}"],
        "has_saved_password": bool(cred_lookup.load_credentials_for_account(root, email=canon).get("password")),
        "has_saved_totp": bool(cred_lookup.load_credentials_for_account(root, email=canon).get("totp_secret")),
        "started_at": now,
        "updated_at": now,
        "_stop": False,
    }
    with _JOBS_LOCK:
        _GMS_JOBS[job_id] = job

    return {
        "ok": True,
        "job_id": job_id,
        "email": canon,
        "target_id": tid,
        "mode": job["mode"],
        "target": viewer_target,
        "slot_id": slot_id,
        "proxy_port": proxy_port,
        "gms_bound": gms_bound,
        "label": job["label"],
        "short_label": short_label,
        "message": msg,
        "job": _public_job(job),
    }


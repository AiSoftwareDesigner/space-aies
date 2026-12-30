#!/usr/bin/env python3
"""Shared Chrome/Playwright Google SSO + challenge classifier helpers for bots/*.

Never logs plaintext passwords, TOTP seeds, or tokens.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
import json
import urllib.parse
from pathlib import Path
from typing import Any

from cred_lookup import canonical_email, compute_totp

_SHARED_DIR = Path(__file__).resolve().parent
if str(_SHARED_DIR) not in sys.path:
    sys.path.insert(0, str(_SHARED_DIR))
try:
    import google_sso_vault as gsv
except Exception:
    gsv = None

QR_MARKERS = (
    "扫描二维码", "扫码", "二维码", "qr code", "scan the qr",
    "g.co/verify", "send this message without editing", "244444",
    "在手机上打开 google", "open the google app", "tap yes on your phone",
    "check your phone", "use your phone to", "手机上点按", "手机上打开",
    "google prompt", "i'll use my phone", "用手机确认",
    "presiona sí", "toca sí", "revisa tu teléfono", "en tu teléfono",
    "abre la app de google", "notificación de google", "dispositivo google",
)
CAPTCHA_MARKERS = (
    "verify you are human", "just a moment", "请完成人机验证", "确认您是真人",
    "i'm not a robot", "我不是机器人", "unusual traffic", "异常流量", "recaptcha",
    "turnstile", "cloudflare", "verify it's you", "verify it’s you",
    "confirm you're not a robot", "confirm you’re not a robot", "进行人机身份验证",
    "demuestra que no eres un robot", "confirma que no eres un robot", "no soy un robot",
    "tráfico inusual",
)
EMAIL_OTP_MARKERS = (
    "check your inbox", "check your email", "sent a code", "verification code to",
    "one-time code", "发送至", "收件箱", "验证您的邮箱", "enter the code", "输入验证码",
    "código de verificación", "enviamos un código", "revisa tu correo", "ingresa el código",
)
PHONE_MARKERS = (
    "phone number", "get a verification code at", "手机号", "电话号码", "sms", "text message",
    "revisa tu ", "presiona sí", "toca sí", "número de teléfono",
    "mensaje de texto", "enviaremos un código", "código a tu teléfono",
)
CONSENT_BTN_PATTERNS = (
    "Continue", "Allow", "Confirm", "Accept", "I understand",
    "继续", "允许", "确认", "我了解", "跳过", "Not now", "暂不",
    "Continuar", "Permitir", "Confirmar", "Aceptar", "Entiendo", "Omitir", "Ahora no", "Autorizar",
)
TRY_ANOTHER_WAY_SELECTOR = (
    'button:has-text("Try another way"), button:has-text("试试其他方式"), '
    'button:has-text("Más formas de verificación"), button:has-text("Probar otra manera"), '
    'a:has-text("Try another way"), a:has-text("Más formas de verificación")'
)
VERIFY_URL_RE = re.compile(r"(https?://g\.co/verify/[A-Za-z0-9_-]+|g\.co/verify/[A-Za-z0-9_-]+)", re.I)

_CAPTCHA_FRAME_URL_TOKENS = (
    "hcaptcha.com",
    "recaptcha",
    "challenges.cloudflare.com",
    "turnstile",
    "geetest",
    "arkose",
    "funcaptcha",
    "friendlycaptcha",
    "frc-captcha",
    "altcha",
    "datadome",
    "perimeterx",
    "captcha",
)
_UNSAFE_CHECKBOX_TOKENS = (
    "captcha",
    "hcaptcha",
    "recaptcha",
    "g-recaptcha",
    "h-captcha",
    "turnstile",
    "cf-turnstile",
    "ctp-checkbox",
    "challenge-stage",
    "altcha",
    "geetest",
    "arkose",
    "funcaptcha",
    "frc-captcha",
    "friendlycaptcha",
    "i am human",
    "i'm not a robot",
    "i\u2019m not a robot",
    "not a robot",
    "verify you are human",
    "are you human",
    "verify it's you",
    "verify it\u2019s you",
    "confirm you're not a robot",
    "man or robot",
    "人机",
    "机器人",
    "真人",
    "拖动滑块",
    "拼图验证",
    "安全验证",
    "delete account",
    "delete my account",
    "close account",
    "permanently delete",
    "unsubscribe",
    "注销账号",
    "删除账号",
    "永久注销",
)


def is_safe_checkbox_context(ctx_text: str, frame_url: str = "", attr_text: str = "") -> bool:
    """Return True only when a checkbox belongs to safe UI/form/ToS/OAuth flow and NOT CAPTCHA/anti-bot/destructive."""
    fu = str(frame_url or "").lower()
    if fu and any(tok in fu for tok in _CAPTCHA_FRAME_URL_TOKENS):
        return False
    combined = f"{attr_text or ''} {ctx_text or ''}".lower()
    if any(tok in combined for tok in _UNSAFE_CHECKBOX_TOKENS):
        return False
    if "cloudflare" in str(attr_text or "").lower():
        return False
    return True


def auto_check_safe_checkboxes(page: Any, *, max_clicks: int = 8) -> dict[str, Any]:
    """Auto-tick visible unchecked safe form/ToS/OAuth checkboxes while strictly ignoring CAPTCHA/anti-bot widgets."""
    out: dict[str, Any] = {"checked": 0, "labels": [], "skipped_unsafe": 0}
    if page is None:
        return out
    try:
        frames = list(getattr(page, "frames", None) or [])
    except Exception:
        frames = []
    if not frames:
        frames = [page]

    js_discover = r"""(maxCount) => {
        const res = [];
        const captchaFrameRe = /hcaptcha|recaptcha|challenges\.cloudflare|turnstile|geetest|arkose|funcaptcha|frc-captcha|altcha|captcha/i;
        const isVis = (node) => {
            if (!node || !node.getBoundingClientRect) return false;
            const st = window.getComputedStyle(node);
            if (!st || st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
            const r = node.getBoundingClientRect();
            return r.width > 0 && r.height > 0;
        };
        const nodes = Array.from(document.querySelectorAll('input[type="checkbox"], [role="checkbox"]'));
        let seq = 0;
        for (const el of nodes) {
            if (res.length >= maxCount) break;
            if (el.getAttribute('data-agui-autochecked') === '1') continue;
            const isInput = el.tagName === 'INPUT';
            if (isInput && (el.disabled || el.checked)) continue;
            if (!isInput && (el.getAttribute('aria-disabled') === 'true' || String(el.getAttribute('aria-checked') || '').toLowerCase() === 'true')) continue;
            const wrapper = el.closest('label, .ant-checkbox-wrapper, .el-checkbox, mat-checkbox, [role="checkbox"]');
            const clickEl = (wrapper && isVis(wrapper)) ? wrapper : el;
            if (!isVis(clickEl) && !isVis(el)) continue;

            let anc = el;
            const attrParts = [];
            let hasCaptchaIframe = false;
            for (let depth = 0; depth < 6 && anc; depth++) {
                attrParts.push(
                    anc.id || '',
                    anc.name || '',
                    typeof anc.className === 'string' ? anc.className : '',
                    anc.getAttribute ? (anc.getAttribute('aria-label') || '') : '',
                    anc.getAttribute ? (anc.getAttribute('data-testid') || '') : ''
                );
                if (depth < 4 && anc.querySelectorAll) {
                    const frms = anc.querySelectorAll('iframe[src]');
                    for (const fr of frms) {
                        if (captchaFrameRe.test(fr.getAttribute('src') || '')) {
                            hasCaptchaIframe = true;
                            break;
                        }
                    }
                }
                anc = anc.parentElement;
            }
            const lblNode = el.closest('label') || (wrapper && wrapper !== el ? wrapper : el.parentElement);
            const lblTxt = String(
                (lblNode && lblNode.innerText)
                || el.getAttribute('aria-label')
                || el.getAttribute('title')
                || el.name
                || el.id
                || ''
            ).replace(/\s+/g, ' ').trim().slice(0, 180);
            seq += 1;
            const cid = 'agui-cb-' + Date.now() + '-' + seq;
            try { clickEl.setAttribute('data-agui-cb-id', cid); } catch (_) {}
            try { el.setAttribute('data-agui-cb-target', cid); } catch (_) {}
            res.push({
                cid,
                is_input: isInput && isVis(el),
                label: lblTxt,
                attrs: attrParts.join(' ').slice(0, 320),
                has_captcha_iframe: hasCaptchaIframe,
            });
        }
        return res;
    }"""

    js_mark_done = r"""(cid) => {
        const el = document.querySelector('[data-agui-cb-target="' + cid + '"]')
            || document.querySelector('[data-agui-cb-id="' + cid + '"]');
        if (el) el.setAttribute('data-agui-autochecked', '1');
    }"""

    remaining = max(1, int(max_clicks or 8))
    for fr in frames:
        if remaining <= 0:
            break
        try:
            furl = str(getattr(fr, "url", "") or "")
        except Exception:
            furl = ""
        if not is_safe_checkbox_context("", frame_url=furl):
            out["skipped_unsafe"] += 1
            continue
        try:
            items = fr.evaluate(js_discover, remaining * 2) or []
        except Exception:
            continue
        if not isinstance(items, list):
            continue
        for it in items:
            if remaining <= 0:
                break
            if not isinstance(it, dict):
                continue
            if it.get("has_captcha_iframe"):
                out["skipped_unsafe"] += 1
                continue
            lbl = str(it.get("label") or "").strip()
            attrs = str(it.get("attrs") or "").strip()
            if not is_safe_checkbox_context(lbl, frame_url=furl, attr_text=attrs):
                out["skipped_unsafe"] += 1
                continue
            cid = str(it.get("cid") or "").strip()
            if not cid:
                continue
            clicked_ok = False
            try:
                target_sel = f'[data-agui-cb-target="{cid}"]' if it.get("is_input") else f'[data-agui-cb-id="{cid}"]'
                loc = fr.locator(target_sel).first
                if it.get("is_input") and hasattr(loc, "check"):
                    try:
                        loc.check(timeout=1500)
                        clicked_ok = True
                    except Exception:
                        pass
                if not clicked_ok:
                    try:
                        loc.click(timeout=1500)
                        clicked_ok = True
                    except Exception:
                        fallback_loc = fr.locator(f'[data-agui-cb-id="{cid}"]').first
                        fallback_loc.click(timeout=1500)
                        clicked_ok = True
            except Exception:
                clicked_ok = False
            try:
                fr.evaluate(js_mark_done, cid)
            except Exception:
                pass
            if clicked_ok:
                out["checked"] += 1
                remaining -= 1
                if lbl and lbl not in out["labels"]:
                    out["labels"].append(lbl[:64])
    return out


def visible_locator(page: Any, selector: str, timeout_ms: int = 1200) -> Any:
    try:
        loc = page.locator(selector).first
        loc.wait_for(state="visible", timeout=timeout_ms)
        return loc
    except Exception:
        return None


def safe_body_text(page: Any) -> str:
    try:
        return str(page.inner_text("body", timeout=3000) or "")
    except Exception:
        return ""


def clean_chrome_locks(profile_dir: Path) -> None:
    for fn in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        p = profile_dir / fn
        if p.is_symlink() or p.exists():
            try:
                p.unlink()
            except OSError:
                pass


def _collect_descendant_pids(root_pid: int) -> list[int]:
    if root_pid <= 0:
        return []
    seen: list[int] = [int(root_pid)]
    visited = {int(root_pid)}
    idx = 0
    while idx < len(seen) and len(seen) < 256:
        cur = seen[idx]
        idx += 1
        tasks_dir = Path(f"/proc/{cur}/task")
        try:
            if not tasks_dir.is_dir():
                continue
            for tid_dir in tasks_dir.iterdir():
                ch_f = tid_dir / "children"
                try:
                    raw = ch_f.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                for tok in raw.split():
                    if tok.isdigit():
                        cpid = int(tok)
                        if cpid > 0 and cpid not in visited:
                            visited.add(cpid)
                            seen.append(cpid)
        except OSError:
            continue
    return seen


def focus_display_chrome_window(
    display: str,
    profile_dir: Path | str | None = None,
    pid: int = 0,
    wait_sec: float = 0.0,
) -> bool:
    """Raise & X11-focus the exact Chrome window belonging to `profile_dir` / `pid` (never grabs another account's Chrome)."""
    disp = str(display or "").strip()
    if not disp:
        return False
    env = dict(os.environ)
    env["DISPLAY"] = disp
    if disp != ":0" and disp.startswith(":"):
        env.pop("XAUTHORITY", None)
    else:
        xa = Path.home() / ".Xauthority"
        if xa.is_file():
            env.setdefault("XAUTHORITY", str(xa))
    xd = shutil.which("xdotool", path=env.get("PATH"))
    if not xd:
        return False

    prof_cands: list[str] = []
    if profile_dir:
        raw_p = str(profile_dir).strip()
        if raw_p:
            try:
                res_p = str(Path(raw_p).resolve())
                if res_p not in prof_cands:
                    prof_cands.append(res_p)
            except Exception:
                pass
            if raw_p not in prof_cands:
                prof_cands.append(raw_p)

    def _find_wids() -> list[str]:
        for vis_flag in (["--onlyvisible"], []):
            for pc in prof_cands:
                try:
                    cp = subprocess.run(
                        [xd, "search", *vis_flag, "--classname", pc],
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=1.5,
                    )
                    wids = [w.strip() for w in (cp.stdout or "").splitlines() if w.strip() and w.strip() != "0"]
                    if wids:
                        return wids
                except Exception:
                    pass
            if pid > 0:
                for dp in _collect_descendant_pids(pid):
                    try:
                        cp = subprocess.run(
                            [xd, "search", *vis_flag, "--pid", str(dp)],
                            env=env,
                            capture_output=True,
                            text=True,
                            timeout=1.2,
                        )
                        wids = [w.strip() for w in (cp.stdout or "").splitlines() if w.strip() and w.strip() != "0"]
                        if wids:
                            return wids
                    except Exception:
                        pass
        if not prof_cands and pid <= 0:
            try:
                cp = subprocess.run([xd, "search", "--onlyvisible", "--class", "chrome"], env=env, capture_output=True, text=True, timeout=1.5)
                wids = [w.strip() for w in (cp.stdout or "").splitlines() if w.strip() and w.strip() != "0"]
                if wids:
                    return wids
            except Exception:
                pass
        return []

    deadline = time.time() + max(0.0, float(wait_sec or 0.0))
    while True:
        wids = _find_wids()
        if wids:
            wid = wids[-1]
            try:
                subprocess.run([xd, "windowmap", wid], env=env, capture_output=True, timeout=1.2)
                subprocess.run([xd, "windowraise", wid], env=env, capture_output=True, timeout=1.2)
                if disp != ":0" and disp.startswith(":"):
                    subprocess.run([xd, "windowfocus", "--sync", wid], env=env, capture_output=True, timeout=1.5)
                else:
                    rc_a = subprocess.run([xd, "windowactivate", "--sync", wid], env=env, capture_output=True, timeout=1.5).returncode
                    if rc_a != 0:
                        subprocess.run([xd, "windowfocus", "--sync", wid], env=env, capture_output=True, timeout=1.5)
                return True
            except Exception:
                return False
        if time.time() >= deadline:
            return False
        time.sleep(0.2)


def quarantine_sync_data(profile_dir: Path) -> None:
    """Quarantine corrupted Default/Sync Data LevelDB that causes Chrome 145 SIGTRAP."""
    sd = profile_dir / "Default" / "Sync Data"
    if not sd.exists():
        return
    dst = profile_dir / "Default" / "Sync Data.bak-sigtrap"
    try:
        if dst.exists():
            shutil.rmtree(dst, ignore_errors=True)
        shutil.move(str(sd), str(dst))
    except Exception:
        pass


def prune_chrome_profile_bloat(profile_dir: Path) -> int:
    """Remove non-auth telemetry/shader/metric caches that bloat Chrome launch time without touching Cookies or Local Storage."""
    removed = 0
    if not profile_dir.is_dir():
        return 0
    for rel in (
        "BrowserMetrics",
        "ShaderCache",
        "GrShaderCache",
        "GraphiteDawnCache",
        "Crashpad/reports",
        "Default/Code Cache",
        "Default/GPUCache",
        "Default/Sessions",
    ):
        target = profile_dir / rel
        if target.is_dir():
            try:
                shutil.rmtree(target, ignore_errors=True)
                removed += 1
            except Exception:
                pass
    for pma in profile_dir.glob("*.pma"):
        try:
            pma.unlink()
            removed += 1
        except Exception:
            pass
    return removed


def launch_xvfb_or_env(acct: str, headful: bool) -> tuple[dict[str, str], bool, subprocess.Popen[bytes] | None]:
    env = dict(os.environ)
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    uid = os.getuid()
    if not env.get("XDG_RUNTIME_DIR") and os.path.isdir(f"/run/user/{uid}"):
        env["XDG_RUNTIME_DIR"] = f"/run/user/{uid}"
    if not env.get("DBUS_SESSION_BUS_ADDRESS") and os.path.exists(f"/run/user/{uid}/bus"):
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path=/run/user/{uid}/bus"
    if headful:
        env.setdefault("DISPLAY", ":0")
        _gd = str(env.get("DISPLAY") or "").strip()
        if _gd != ":0" and _gd.startswith(":"):
            env.pop("XAUTHORITY", None)
        else:
            xauth = Path.home() / ".Xauthority"
            if xauth.is_file():
                env.setdefault("XAUTHORITY", str(xauth))
        return env, False, None

    base = 150 + (sum(map(ord, acct)) % 50)
    for off in range(10):
        num = base + off
        disp = f":{num}"
        sock_path = Path(f"/tmp/.X11-unix/X{num}")
        lock_path = Path(f"/tmp/.X{num}-lock")
        if lock_path.exists():
            try:
                pid_s = lock_path.read_text(encoding="utf-8", errors="ignore").strip()
                if pid_s.isdigit() and not Path(f"/proc/{pid_s}").exists():
                    lock_path.unlink(missing_ok=True)
                    sock_path.unlink(missing_ok=True)
            except Exception:
                pass
        try:
            proc = subprocess.Popen(
                ["Xvfb", disp, "-screen", "0", "1366x900x24", "-nolisten", "tcp"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            for _ in range(20):
                if proc.poll() is not None:
                    break
                if sock_path.exists():
                    env["DISPLAY"] = disp
                    env.pop("XAUTHORITY", None)
                    return env, False, proc
                time.sleep(0.15)
            if proc.poll() is None:
                proc.terminate()
        except Exception:
            pass
    return env, True, None


def stop_xvfb(proc: subprocess.Popen[bytes] | None) -> None:
    if proc is None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def build_chrome_context(
    pw: Any,
    profile_dir: Path,
    *,
    headless: bool,
    env: dict[str, str],
    proxy_url: str,
    locale: str = "zh-CN",
    timeout_ms: int = 90000,
    block_weixin_localhost: bool = True,
    extra_args: list[str] | None = None,
) -> Any:
    clean_chrome_locks(profile_dir)
    quarantine_sync_data(profile_dir)
    prune_chrome_profile_bloat(profile_dir)
    profile_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    # Purge legacy v11 .chrome marker so bots run unified v10 keychain
    for sidecar in (profile_dir.parent / f"{profile_dir.name}.chrome",):
        try:
            if sidecar.exists():
                sidecar.unlink()
        except Exception:
            pass
    chrome_bin = (
        os.environ.get("CHROME_BIN")
        or shutil.which("google-chrome")
        or shutil.which("chromium")
        or shutil.which("chromium-browser")
    )
    args = [
        "--disable-blink-features=AutomationControlled",
        "--password-store=basic",
        "--use-mock-keychain",
        "--no-first-run",
        "--no-default-browser-check",
        "--hide-crash-restore-bubble",
        "--no-sandbox",
        "--disable-setuid-sandbox",
        "--disable-dev-shm-usage",
        "--disable-gpu",
        "--enable-unsafe-swiftshader",
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-sync",
        "--disable-domain-reliability",
        "--disable-breakpad",
        "--log-level=3",
        "--disable-features=BoundSessionCredentials",
    ]
    if gsv is not None:
        try:
            gsv.ensure_signin_disabled_pref(profile_dir)
        except Exception:
            pass
    if block_weixin_localhost:
        args.append("--host-resolver-rules=MAP localhost.weixin.qq.com ~NOTFOUND")
    _edisp = str(env.get("DISPLAY") or "").strip()
    _ednum = int(_edisp[1:].split(".", 1)[0]) if (_edisp.startswith(":") and _edisp[1:].split(".", 1)[0].isdigit()) else -1
    if not headless and (_edisp == ":98" or 220 <= _ednum <= 239):
        args.extend(["--window-size=1440,900", "--window-position=0,0"])
    for a in (extra_args or ()):
        if a and a not in args:
            args.append(a)
    kw: dict[str, Any] = {
        "user_data_dir": str(profile_dir),
        "headless": headless,
        "env": env,
        "proxy": {"server": proxy_url, "bypass": "127.0.0.1,localhost"} if proxy_url else None,
        "locale": locale,
        "viewport": {"width": 1280, "height": 860},
        "args": args,
        "ignore_default_args": ["--enable-automation"],
        "timeout": max(30000, int(timeout_ms)),
    }
    if kw["proxy"] is None:
        del kw["proxy"]
    if chrome_bin:
        kw["executable_path"] = chrome_bin
    try:
        ctx = pw.chromium.launch_persistent_context(**kw)
    except Exception as exc:
        msg = str(exc)
        if "Timeout" in msg or "Target" in msg or "closed" in msg:
            clean_chrome_locks(profile_dir)
            quarantine_sync_data(profile_dir)
            prune_chrome_profile_bloat(profile_dir)
            time.sleep(1.0)
            ctx = pw.chromium.launch_persistent_context(**kw)
        else:
            raise
    if "patchright" not in type(pw).__module__:
        try:
            ctx.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
                "window.chrome = window.chrome || { runtime: {} };"
            )
        except Exception:
            pass
    disp_ctx = str(env.get("DISPLAY") or "").strip()
    try:
        setattr(ctx, "_aigroupchat_profile_dir", str(profile_dir))
        setattr(ctx, "_aigroupchat_display", disp_ctx)
    except Exception:
        pass
    if not headless and disp_ctx:
        try:
            focus_display_chrome_window(disp_ctx, profile_dir=profile_dir, wait_sec=1.2)
        except Exception:
            pass
    return ctx


def _poll_remail_pickup_otp(
    root: Path,
    email: str,
    *,
    since_ts: float,
    timeout_sec: int = 45,
    exclude: set[str] | None = None,
) -> str:
    """Poll remail.best /v1/pickup JSON endpoint when mail_pickup_url is saved."""
    import datetime, json as _json, re as _re, urllib.request as _ur
    cp = root / "state/ui_credentials.json"
    if not cp.is_file():
        return ""
    try:
        accts = (_json.loads(cp.read_text(encoding="utf-8")) or {}).get("accounts") or {}
        rec = accts.get(str(email or "").strip().lower()) or {}
        murl = str(rec.get("mail_pickup_url") or "").strip()
    except Exception:
        return ""
    if not murl or "remail.best/" not in murl:
        return ""
    api_url = murl.replace("/pickup?", "/v1/pickup?")
    excl = set(exclude or ())
    deadline = time.time() + max(8, min(int(timeout_sec), 50))
    while time.time() < deadline:
        try:
            doc = None
            for _px in ("http://127.0.0.1:7890", None):
                try:
                    _op = _ur.build_opener(*([_ur.ProxyHandler({"http": _px, "https": _px})] if _px else [_ur.ProxyHandler({})]))
                    _req = _ur.Request(api_url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
                    with _op.open(_req, timeout=6) as r:
                        doc = _json.loads(r.read().decode("utf-8", "replace"))
                    if isinstance(doc, dict):
                        break
                except Exception:
                    continue
            if not isinstance(doc, dict):
                raise RuntimeError("remail fetch failed")
            for it in (doc.get("items") or []):
                if not isinstance(it, dict):
                    continue
                recv_raw = str(it.get("receivedAt") or "").strip()
                recv_ts = 0.0
                if recv_raw:
                    try:
                        recv_ts = datetime.datetime.fromisoformat(recv_raw).timestamp()
                    except Exception:
                        recv_ts = 0.0
                if recv_ts and since_ts and recv_ts < (float(since_ts) - 15.0):
                    continue
                code = str(it.get("verificationCode") or "").strip()
                if not code:
                    m = _re.search(r"\b(\d{6})\b", str(it.get("bodyPreview") or ""))
                    if m:
                        code = m.group(1)
                if code and len(code) <= 8 and code not in excl:
                    return code
        except Exception:
            pass
        if time.time() + 4.0 >= deadline:
            break
        time.sleep(3.5)
    return ""


def fetch_email_otp(
    root: Path,
    email: str,
    *,
    since_ts: float,
    timeout_sec: int = 75,
    keyword: str = "",
    exclude: set[str] | None = None,
) -> str:
    """Best-effort email OTP polling via ui/email_directory (IMAP / Graph / Webmail)."""
    remail_code = _poll_remail_pickup_otp(root, email, since_ts=since_ts, timeout_sec=timeout_sec, exclude=exclude)
    if remail_code:
        return remail_code

    ui_dir = root / "ui"
    if not ui_dir.is_dir():
        return ""
    if str(ui_dir) not in sys.path:
        sys.path.insert(0, str(ui_dir))
    try:
        import email_directory as ed  # type: ignore
    except Exception:
        return ""

    if hasattr(ed, "poll_email_code") or hasattr(ed, "fetch_email_verification_code"):
        try:
            fn = getattr(ed, "poll_email_code", None) or getattr(ed, "fetch_email_verification_code", None)
            res = fn(root, email, since_ts=since_ts, timeout_sec=timeout_sec)
            if isinstance(res, dict):
                return str(res.get("code") or res.get("otp") or "").strip()
            return str(res or "").strip()
        except Exception:
            pass

    if not hasattr(ed, "_resolve_email_record") or not hasattr(ed, "_execute_email_code_fetch"):
        return ""

    deadline = time.time() + max(10, int(timeout_sec))
    excl = set(exclude or ())
    while time.time() < deadline:
        try:
            canon, rec, env_meta = ed._resolve_email_record(root, email)
            res = ed._execute_email_code_fetch(
                root,
                canon,
                rec,
                env_meta,
                method="auto",
                keyword=keyword,
                exclude=excl,
            )
            code = str((res or {}).get("latest_code") or "").strip()
            if not code and (res or {}).get("codes"):
                code = str(res["codes"][0].get("code") or "").strip()
            if code and code not in excl:
                return code
        except Exception:
            pass
        if time.time() + 6.0 >= deadline:
            break
        time.sleep(5.0)
    return ""


def is_human_challenge_active(page: Any) -> bool:
    """Return True when page is currently gated on an interactive human challenge (CAPTCHA/Turnstile/QR/Phone).

    Crucially returns False once the user passes CAPTCHA and lands on password, TOTP, email, or consent screens.
    """
    try:
        url = str(getattr(page, "url", "") or "")
    except Exception:
        url = ""
    low_url = url.lower()
    if any(tok in low_url for tok in ("challenge/recaptcha", "challenge/captcha", "/cdn-cgi/challenge")):
        return True

    body = safe_body_text(page)
    low = body.lower()
    try:
        title_low = str(page.title() or "").lower()
    except Exception:
        title_low = ""

    # Visible password / TOTP / email / recovery inputs take precedence over header text ("Verify it's you")
    has_std_input = any(
        visible_locator(page, sel, 120) is not None
        for sel in (
            'input[type="password"], input[name="Passwd"]',
            'input#totpPin, input[name="totpPin"]',
            'input[type="email"], input#identifierId',
            'input#knowledge-preregistered-email-response, input[name="knowledgePreregisteredEmailResponse"]',
        )
    )
    if has_std_input:
        # Only still challenge if image/audio type-text captcha OR Cloudflare/hCaptcha overlay is actively visible
        if any(m in low for m in ("type the text you hear or see", "请输入您听到或看到的文字")):
            return True
        try:
            cf = page.locator('iframe[src*="challenges.cloudflare.com"], iframe[src*="hcaptcha.com"]').first
            if cf.count() > 0 and cf.is_visible(timeout=150):
                return True
        except Exception:
            pass
        return False

    try:
        cf = page.locator('iframe[src*="challenges.cloudflare.com"], iframe[src*="hcaptcha.com"], iframe[src*="recaptcha"][src*="bframe"]').first
        if cf.count() > 0 and cf.is_visible(timeout=150):
            return True
    except Exception:
        pass
    try:
        anc = page.locator('iframe[src*="recaptcha"][src*="anchor"]').first
        if anc.count() > 0 and anc.is_visible(timeout=150) and "accounts.google.com" in low_url:
            return True
    except Exception:
        pass

    if "/challenge/dp" in low_url and "challenge/selection" not in low_url:
        return True
    if VERIFY_URL_RE.search(body) or any(m in low for m in QR_MARKERS):
        return True
    if any(m in low for m in PHONE_MARKERS):
        return True
    if any(m in low or m in title_low for m in CAPTCHA_MARKERS):
        # Allow confirmidentifier/selection screens with Next or Try another way when no captcha widget present
        if "confirmidentifier" in low_url or "challenge/selection" in low_url:
            return False
        return True
    return False


def has_automatable_google_step(page: Any, creds: dict[str, Any], state: dict[str, Any] | None = None) -> bool:
    """Return True when an automatable Google sign-in step can progress right now without spamming rejected secrets."""
    st = state if isinstance(state, dict) else {}
    try:
        low_url = str(getattr(page, "url", "") or "").lower()
    except Exception:
        low_url = ""
    if "accounts.google.com" not in low_url:
        return False
    if is_human_challenge_active(page):
        return False
    pw = str(creds.get("password") or creds.get("password_alt") or "").strip()
    pw_alt = str(creds.get("password_alt") or "").strip()
    totp = str(creds.get("totp_secret") or "").strip()
    totp_old = str(creds.get("totp_secret_old") or "").strip()
    rec = str(creds.get("recovery_email") or "").strip()
    em = str(creds.get("raw_email") or creds.get("email") or "").strip()

    if visible_locator(page, 'input[type="password"], input[name="Passwd"]', 150) is not None:
        max_pw = 2 if (pw_alt and pw_alt != pw) else 1
        return bool(pw) and not st.get("failed_pw") and int(st.get("pwd_attempts") or 0) < max_pw
    if visible_locator(page, 'input#totpPin, input[name="totpPin"], input[type="tel"]', 150) is not None:
        body_low = safe_body_text(page).lower()
        if not any(m in body_low for m in PHONE_MARKERS):
            max_t = 2 if (totp_old and totp_old != totp) else 1
            return bool(totp) and not st.get("failed_totp") and int(st.get("totp_attempts") or 0) < max_t
    if visible_locator(page, 'input[type="email"], input#identifierId', 150) is not None:
        return bool(em)
    if visible_locator(page, 'input#knowledge-preregistered-email-response, input[name="knowledgePreregisteredEmailResponse"]', 150) is not None:
        return bool(rec) and not bool(st.get("rec_filled"))
    if "challenge/selection" in low_url:
        return bool((totp and not st.get("failed_totp")) or (rec and not st.get("rec_filled")))
    if "accountchooser" in low_url or "confirmidentifier" in low_url:
        if em and int(st.get("tile_attempts") or 0) < 3 and (time.time() - float(st.get("tile_click_ts") or 0.0)) >= 12.0:
            canon_t, _ = canonical_email(em)
            tile_l = page.locator(f'[data-identifier="{em}"], [data-email="{em}"], [data-identifier="{canon_t}"]').first
            try:
                if tile_l.count() > 0 and tile_l.is_visible(timeout=120):
                    return True
            except Exception:
                pass
        if not st.get("other_acct_clicked"):
            for txt_other in ("Use another account", "Usar otra cuenta", "使用其他账号"):
                try:
                    ob = page.locator(f':text-is("{txt_other}"), button:has-text("{txt_other}")').first
                    if ob.count() > 0 and ob.is_visible(timeout=120):
                        return True
                except Exception:
                    pass
        return False
    for pat in CONSENT_BTN_PATTERNS:
        try:
            btn = page.locator(f'button:has-text("{pat}")').first
            if btn.count() > 0 and btn.is_visible(timeout=120):
                return True
        except Exception:
            pass
    return False


def step_google_oauth(
    page: Any,
    acct: str,
    creds: dict[str, Any],
    *,
    root: Path,
    timeout_sec: int = 120,
    is_target_ready: Any,
    started_ts: float | None = None,
    pause_on_challenge: bool = False,
    state: dict[str, Any] | None = None,
) -> tuple[bool, int, str]:
    """Drive Google Accounts Sign-In state machine until `is_target_ready(page)` returns True.

    Returns (ok, exit_code, detail).
    Exit codes: 0=ok, 1=failed/timeout, 2=QR/phone challenge, 4=captcha/turnstile paused.
    """
    email = str(creds.get("raw_email") or creds.get("email") or "").strip()
    password = str(creds.get("password") or creds.get("password_alt") or "").strip()
    pw_alt = str(creds.get("password_alt") or "").strip()
    totp_sec = str(creds.get("totp_secret") or "").strip()
    totp_old = str(creds.get("totp_secret_old") or "").strip()
    recovery = str(creds.get("recovery_email") or "").strip()

    st = state if isinstance(state, dict) else {}
    email_filled = bool(st.get("email_filled"))
    tile_attempts = int(st.get("tile_attempts") or (1 if st.get("tile_clicked") else 0))
    tile_click_ts = float(st.get("tile_click_ts") or 0.0)
    other_acct_clicked = bool(st.get("other_acct_clicked"))
    pwd_attempts = int(st.get("pwd_attempts") or 0)
    totp_attempts = int(st.get("totp_attempts") or 0)
    rec_filled = bool(st.get("rec_filled"))
    otp_filled = bool(st.get("otp_filled"))
    sent_ts = float(st.get("sent_ts") or started_ts or time.time())
    st["sent_ts"] = sent_ts

    deadline = time.time() + max(30, timeout_sec)
    while time.time() < deadline:
        if is_target_ready(page):
            return True, 0, "ready"

        url = str(page.url or "")
        low_url = url.lower()
        body = safe_body_text(page)
        try:
            title_low = str(page.title() or "").lower()
        except Exception:
            title_low = ""
        low = body.lower()

        is_dp_url = ("/challenge/dp" in low_url and "challenge/selection" not in low_url)
        has_phone_hit = any(m in low for m in PHONE_MARKERS) or is_dp_url
        m_qr = VERIFY_URL_RE.search(body)
        has_qr_hit = bool(m_qr) or any(m in low for m in QR_MARKERS)

        if (is_dp_url or has_phone_hit or has_qr_hit) and not st.get("dp_alt_clicked"):
            if (totp_sec and totp_attempts == 0) or (recovery and not rec_filled):
                alt_btn = visible_locator(page, TRY_ANOTHER_WAY_SELECTOR, 700)
                if alt_btn is not None:
                    try:
                        alt_btn.click(timeout=2000)
                        st["dp_alt_clicked"] = True
                        page.wait_for_timeout(1500)
                        continue
                    except Exception:
                        pass

        if has_qr_hit or is_dp_url:
            vurl = m_qr.group(1) if m_qr else ""
            if vurl and not vurl.startswith("http"):
                vurl = f"https://{vurl}"
            msg = f"google_qr_verify {vurl}".strip()
            if is_dp_url and not vurl:
                msg = "google_qr_verify (challenge/dp)"
            print(f"[{acct}] {msg}", flush=True)
            return False, 2, msg

        cf_iframe = False
        try:
            loc_cf = page.locator('iframe[src*="challenges.cloudflare.com"], iframe[src*="hcaptcha.com"]').first
            cf_iframe = bool(loc_cf.count() > 0 and loc_cf.is_visible(timeout=200))
        except Exception:
            cf_iframe = False

        if is_human_challenge_active(page) and not has_phone_hit:
            msg = f"needs_human_verification: challenge detected at {url[:90]}"
            print(f"[{acct}] {msg}", flush=True)
            if pause_on_challenge:
                return False, 4, msg
            # Give desktop / solver a brief moment before failing if headless
            page.wait_for_timeout(2000)

        # Choose existing account tile ONLY outside /challenge/* (password/TOTP pages render an email pill with data-identifier!)
        if "accounts.google.com" in low_url:
            if email and "/challenge/" not in low_url and "signin/v2/challenge" not in low_url:
                has_pw_or_em = visible_locator(page, 'input[type="password"], input[name="Passwd"], input[type="email"], input#identifierId', 250)
                if has_pw_or_em is None:
                    canon_target, _ = canonical_email(email)
                    tile = page.locator(f'[data-identifier="{email}"], [data-email="{email}"], [data-identifier="{canon_target}"]')
                    if tile.count() > 0:
                        if tile_attempts < 3 and (time.time() - tile_click_ts) >= 12.0:
                            try:
                                tile.first.click(timeout=2500)
                                tile_attempts += 1
                                tile_click_ts = time.time()
                                st["tile_clicked"] = True
                                st["tile_attempts"] = tile_attempts
                                st["tile_click_ts"] = tile_click_ts
                                page.wait_for_timeout(2200)
                                continue
                            except Exception:
                                pass
                    elif not other_acct_clicked and page.locator('[data-identifier], [data-email]').count() > 0:
                        for txt_other in ("Use another account", "Usar otra cuenta", "使用其他账号"):
                            ob = visible_locator(page, f':text-is("{txt_other}"), button:has-text("{txt_other}")', 300)
                            if ob is not None:
                                try:
                                    ob.click(timeout=2000)
                                    other_acct_clicked = True
                                    st["other_acct_clicked"] = True
                                    page.wait_for_timeout(1500)
                                    break
                                except Exception:
                                    pass

            # Identifier (email)
            em_inp = visible_locator(page, 'input[type="email"], input#identifierId', 800)
            if em_inp is not None:
                if not email:
                    return False, 1, "missing_email"
                if not email_filled:
                    print(f"[{acct}] filling Google email...", flush=True)
                    em_inp.fill(email)
                    email_filled = True; st["email_filled"] = True
                    nxt = visible_locator(page, '#identifierNext button, #identifierNext', 1500)
                    if nxt is not None:
                        nxt.click()
                    else:
                        page.keyboard.press("Enter")
                    page.wait_for_timeout(1800)
                    continue

            # Password
            pw_inp = visible_locator(page, 'input[type="password"], input[name="Passwd"]', 800)
            if pw_inp is not None:
                use_pw = pw_alt if (pwd_attempts == 1 and pw_alt) else password
                if not use_pw:
                    return False, 1, "missing_password"
                max_pw_attempts = 2 if (pw_alt and pw_alt != password) else 1
                if pwd_attempts < max_pw_attempts:
                    print(f"[{acct}] filling Google password...", flush=True)
                    pw_inp.fill(use_pw)
                    pwd_attempts += 1; st["pwd_attempts"] = pwd_attempts
                    nxt = visible_locator(page, '#passwordNext button, #passwordNext', 1500)
                    if nxt is not None:
                        nxt.click()
                    else:
                        page.keyboard.press("Enter")
                    page.wait_for_timeout(2000)
                    continue
                if pause_on_challenge and any(m in low for m in ("wrong password", "密码错误", "try again", "contraseña incorrecta", "vuelve a intentarlo")):
                    st["failed_pw"] = True
                    return False, 1, "wrong_password"

            # Challenge selection -> prefer Authenticator (TOTP) or Recovery Email
            if "challenge/selection" in low_url:
                if totp_sec:
                    btn = page.locator('[data-challengetype="6"], [data-challengeindex] :text-matches("Authenticator|身份验证器|Autenticador", "i")')
                    if btn.count() > 0:
                        btn.first.click()
                        page.wait_for_timeout(1500)
                        continue
                if recovery:
                    btn = page.locator('[data-challengetype="12"], :text-matches("辅助邮箱|recovery email|correo.*recuperaci", "i")')
                    if btn.count() > 0:
                        btn.first.click()
                        page.wait_for_timeout(1500)
                        continue

            # TOTP input
            totp_in = visible_locator(page, 'input#totpPin, input[name="totpPin"], input[type="tel"]', 600)
            if totp_in is not None and not has_phone_hit:
                use_totp = totp_old if (totp_attempts == 1 and totp_old) else totp_sec
                max_totp_attempts = 2 if (totp_old and totp_old != totp_sec) else 1
                if use_totp and totp_attempts < max_totp_attempts:
                    code = compute_totp(use_totp)
                    if code:
                        print(f"[{acct}] filling 6-digit TOTP code...", flush=True)
                        totp_in.fill(code)
                        totp_attempts += 1; st["totp_attempts"] = totp_attempts
                        nxt = visible_locator(page, '#totpNext button, #totpNext, button:has-text("Next"), button:has-text("下一步"), button:has-text("Siguiente"), button:has-text("Continuar")', 1500)
                        if nxt is not None:
                            nxt.click()
                        else:
                            page.keyboard.press("Enter")
                        page.wait_for_timeout(2200)
                        continue
                if pause_on_challenge and any(m in low for m in ("wrong code", "try again", "验证码有误", "验证码不正确", "código incorrecto")):
                    st["failed_totp"] = True
                    return False, 1, "totp_wrong_code"

            # Recovery email confirmation
            rec_in = visible_locator(page, 'input#knowledge-preregistered-email-response, input[name="knowledgePreregisteredEmailResponse"]', 600)
            if rec_in is not None and recovery and not rec_filled:
                print(f"[{acct}] confirming recovery email...", flush=True)
                rec_in.fill(recovery)
                rec_filled = True; st["rec_filled"] = True
                page.keyboard.press("Enter")
                page.wait_for_timeout(2000)
                continue

            # Email OTP fallback
            if not otp_filled and any(m in low for m in EMAIL_OTP_MARKERS):
                otp_in = visible_locator(page, 'input[name="code"], input[autocomplete="one-time-code"], input[type="text"]', 600)
                if otp_in is not None:
                    code = fetch_email_otp(root, email, since_ts=sent_ts, timeout_sec=45)
                    if code:
                        print(f"[{acct}] filling fetched email OTP code...", flush=True)
                        otp_in.fill(code)
                        otp_filled = True; st["otp_filled"] = True
                        page.keyboard.press("Enter")
                        page.wait_for_timeout(2000)
                        continue

            # Try another way if stuck on phone prompt without TOTP already tried
            if has_phone_hit:
                if totp_sec and totp_attempts == 0 and not st.get("dp_alt_clicked"):
                    alt = visible_locator(page, TRY_ANOTHER_WAY_SELECTOR, 800)
                    if alt is not None:
                        alt.click()
                        st["dp_alt_clicked"] = True
                        page.wait_for_timeout(1500)
                        continue
                if pause_on_challenge:
                    return False, 2, "phone verification required"

            # Safe OAuth permission / consent checkboxes (strictly non-CAPTCHA)
            if "accounts.google.com" in low_url:
                try:
                    cb_res = auto_check_safe_checkboxes(page, max_clicks=8)
                    if cb_res.get("checked"):
                        print(f"[{acct}] checked {cb_res['checked']} safe OAuth checkbox(es)", flush=True)
                        page.wait_for_timeout(700)
                except Exception:
                    pass

            # Consent / Continue / Confirm prompts
            for pat in CONSENT_BTN_PATTERNS:
                btn = page.locator(f'button:has-text("{pat}")').first
                try:
                    if btn.is_visible(timeout=200):
                        btn.click()
                        page.wait_for_timeout(1200)
                        break
                except Exception:
                    pass

        page.wait_for_timeout(1200)

    return False, 1, "timeout"


def is_google_mailbox(email: str) -> bool:
    """Return True when `email` belongs to Gmail / Googlemail."""
    canon, _ = canonical_email(email)
    return canon.endswith("@gmail.com") or canon.endswith("@googlemail.com")


def assert_profile_not_agui_locked(
    profile_dir: str | Path,
    *,
    live_pid: int | None = None,
    log: Any = None,
) -> None:
    """Refuse to kill or hijack a profile currently owned by :98 remote desktop login."""
    import fcntl

    pdir = str(profile_dir or "").strip()
    if not pdir:
        return
    agui_lock = os.path.join(pdir, ".agui_login.lock")
    if os.path.exists(agui_lock):
        try:
            with open(agui_lock, "r+", encoding="utf-8") as _lf:
                fcntl.flock(_lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(_lf, fcntl.LOCK_UN)
        except BlockingIOError as exc:
            if log:
                log.warning("profile locked by remote desktop .agui_login.lock: %s", pdir)
            raise RuntimeError(f"Profile locked by remote desktop login (.agui_login.lock): {pdir}") from exc
        except OSError:
            pass
    if live_pid is not None:
        try:
            env_raw = open(f"/proc/{int(live_pid)}/environ", "rb").read()
            nul = bytes([0])
            _protected_disps = [":98"] + [f":{d}" for d in range(220, 240)]
            for _pd in _protected_disps:
                _needle = f"DISPLAY={_pd}".encode("ascii")
                if env_raw.startswith(_needle + nul) or (nul + _needle + nul) in env_raw:
                    if log:
                        log.warning("refusing to terminate %s desktop Chrome pid=%s pdir=%s", _pd, live_pid, pdir)
                    raise RuntimeError(f"Profile open on remote desktop {_pd} (pid={live_pid}): {pdir}")
        except RuntimeError:
            raise
        except OSError:
            pass


def resolve_account_email_hint(root: Path, pool: str, acct_name: str) -> str:
    """Resolve account email preferring accounts.json/config.json over legacy .email sidecars."""
    import json
    base = Path(root) / "bots" / pool
    pdir = base / "profiles" / acct_name
    for cfg in (base / "accounts.json", base / "config.json"):
        try:
            if not cfg.exists():
                continue
            raw = json.loads(cfg.read_text(encoding="utf-8"))
            items = []
            if isinstance(raw, list):
                items = raw
            elif isinstance(raw, dict):
                accts = raw.get("accounts")
                if isinstance(accts, list):
                    items = accts
                elif isinstance(accts, dict) and isinstance(accts.get(acct_name), dict):
                    row = dict(accts[acct_name])
                    row.setdefault("name", acct_name)
                    items = [row]
                elif isinstance(raw.get(acct_name), dict):
                    row = dict(raw[acct_name])
                    row.setdefault("name", acct_name)
                    items = [row]
            for it in items:
                if not isinstance(it, dict):
                    continue
                nm = str(it.get("name") or it.get("acct") or it.get("account") or "").strip()
                if nm != acct_name:
                    continue
                em = canonical_email(
                    it.get("email") or it.get("google_email") or it.get("account_email") or ""
                )[0]
                if "@" in em:
                    return em
        except Exception:
            pass
    for cand in (
        base / "profiles" / f"{acct_name}.email",
        pdir / ".email",
    ):
        try:
            if cand.exists():
                em = canonical_email(cand.read_text(encoding="utf-8", errors="ignore"))[0]
                if "@" in em:
                    return em
        except Exception:
            pass
    return ""


_PROXY_HEALTH_CACHE: dict[tuple[str, str], tuple[float, bool, float]] = {}
_BEST_FALLBACK_CACHE: dict[str, tuple[float, str]] = {}
_ACCOUNT_LAST_PROXY: dict[tuple[str, str], str] = {}


def get_last_proxy_for_account(pool: str, acct_name: str) -> str:
    return _ACCOUNT_LAST_PROXY.get(((pool or "").strip(), (acct_name or "").strip()), "")


def invalidate_proxy_cache(proxy_url: str = "", cooldown_sec: float = 180.0) -> None:
    """Cool down a failing proxy (or clear positive cached picks) after a runtime timeout/stall."""
    u = (proxy_url or "").strip()
    now = time.monotonic()
    if not u:
        for ck, (_, ok, _) in list(_PROXY_HEALTH_CACHE.items()):
            if ok:
                _PROXY_HEALTH_CACHE.pop(ck, None)
        _BEST_FALLBACK_CACHE.clear()
        return
    for kind in ("gemini", "chatgpt", "deepseek", "default"):
        _PROXY_HEALTH_CACHE[(u, kind)] = (now + max(30.0, float(cooldown_sec)), False, 99.0)
    for fk, (_, val) in list(_BEST_FALLBACK_CACHE.items()):
        if val == u:
            _BEST_FALLBACK_CACHE.pop(fk, None)


def _probe_proxy_latency(proxy_url: str, *, pool: str = "") -> tuple[bool, float]:
    u = (proxy_url or "").strip()
    if not u or u.lower() in ("none", "direct", "off"):
        return True, 0.0
    pl = (pool or "").strip().lower()
    kind = (
        "gemini" if "gemini" in pl else (
            "chatgpt" if "chatgpt" in pl else (
                "deepseek" if "deepseek" in pl else "default"
            )
        )
    )
    ck = (u, kind)
    now = time.monotonic()
    hit = _PROXY_HEALTH_CACHE.get(ck)
    if hit is not None and now < hit[0]:
        return hit[1], hit[2]
    import urllib.request as _ureq
    ok = False
    t0 = time.monotonic()
    try:
        opener = _ureq.build_opener(_ureq.ProxyHandler({"http": u, "https": u}))
        if kind == "gemini":
            req = _ureq.Request(
                "https://gemini.google.com/app",
                headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/145.0.0.0 Safari/537.36"},
            )
            with opener.open(req, timeout=2.3) as resp:
                chunk = resp.read(950_000)
                dt = time.monotonic() - t0
                ok = int(getattr(resp, "status", 200) or 200) < 400 and len(chunk) >= 700_000 and dt <= 2.3
        elif kind == "chatgpt":
            # Probe with a 9KB header + >=48KB HTML body read so MTU-blackholed upstream nodes
            # (which pass tiny cdn-cgi/trace packets but stall on ~8KB authenticated Cookie headers) are rejected.
            req = _ureq.Request(
                "https://chatgpt.com/",
                headers={
                    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/145.0.0.0 Safari/537.36",
                    "Accept": "text/html,application/xhtml+xml",
                    "X-Mtu-Probe": "a" * 9000,
                },
            )
            with opener.open(req, timeout=3.2) as resp:
                chunk = resp.read(96_000)
                dt = time.monotonic() - t0
                head_low = chunk[:4096].lower()
                ok = (
                    int(getattr(resp, "status", 200) or 200) < 400
                    and len(chunk) >= 48_000
                    and (b"<html" in head_low or b"<!doctype" in head_low)
                    and dt <= 3.2
                )
        elif kind == "deepseek":
            import urllib.error as _uerr
            req = _ureq.Request(
                "https://chat.deepseek.com/sign_in",
                headers={
                    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/145.0.0.0 Safari/537.36",
                    "Accept-Language": "en-US,en;q=0.9",
                },
            )
            try:
                with opener.open(req, timeout=1.6) as resp:
                    code = int(getattr(resp, "status", 200) or 200)
                    body = resp.read(4096).decode("utf-8", "ignore")
            except _uerr.HTTPError as he:
                code = int(he.code)
                body = he.read(4096).decode("utf-8", "ignore") if code in (200, 202) else ""
            dt = time.monotonic() - t0
            is_cn = ('content="CN"' in body) or ("+86" in body and "Wechat" in body and "google" not in body.lower())
            ok = code in (200, 202) and (not is_cn) and dt <= 1.15
        else:
            with opener.open("https://www.gstatic.com/generate_204", timeout=2.2) as resp:
                dt = time.monotonic() - t0
                ok = int(getattr(resp, "status", 204) or 204) < 400 and dt <= 2.2
    except Exception:
        dt = time.monotonic() - t0
        ok = False
    _PROXY_HEALTH_CACHE[ck] = (now + 90.0, ok, round(dt, 3))
    return ok, round(dt, 3)


def _is_proxy_alive_cached(proxy_url: str, *, pool: str = "") -> bool:
    return _probe_proxy_latency(proxy_url, pool=pool)[0]


def _pick_healthy_fallback_proxy(fallback_proxy: str, *, pool: str = "", exclude_proxy: str = "") -> str:
    pl = (pool or "").strip().lower()
    excl = (exclude_proxy or "").strip().rstrip("/")
    kind = (
        "gemini" if "gemini" in pl else (
            "chatgpt" if "chatgpt" in pl else (
                "deepseek" if "deepseek" in pl else "default"
            )
        )
    )
    now = time.monotonic()
    cached_best = _BEST_FALLBACK_CACHE.get(kind)
    if cached_best is not None and now < cached_best[0] and cached_best[1].rstrip("/") != excl:
        if _is_proxy_alive_cached(cached_best[1], pool=pool):
            return cached_best[1]
    if kind == "deepseek":
        cands_raw = (
            "http://127.0.0.1:17905",
            "http://127.0.0.1:17911",
            "http://127.0.0.1:17918",
            "http://127.0.0.1:17917",
            "http://127.0.0.1:17907",
            "http://127.0.0.1:17914",
            "http://127.0.0.1:17924",
            "http://127.0.0.1:17940",
            "http://127.0.0.1:17903",
            "http://127.0.0.1:17912",
            "http://127.0.0.1:17938",
            "http://127.0.0.1:17908",
            "http://127.0.0.1:17934",
            "http://127.0.0.1:17959",
            fallback_proxy,
            "http://127.0.0.1:7890",
        )
    elif kind == "chatgpt":
        cands_raw = (
            "http://127.0.0.1:7890",
            "http://127.0.0.1:17936",
            "http://127.0.0.1:17909",
            "http://127.0.0.1:17903",
            "http://127.0.0.1:17951",
            "http://127.0.0.1:17950",
            "http://127.0.0.1:17953",
            "http://127.0.0.1:17932",
            "http://127.0.0.1:17943",
            "http://127.0.0.1:17923",
            "http://127.0.0.1:17935",
            "http://127.0.0.1:17915",
            "http://127.0.0.1:17916",
            "http://127.0.0.1:17941",
            "http://127.0.0.1:17925",
            fallback_proxy,
        )
    else:
        cands_raw = (
            "http://127.0.0.1:17903",
            "http://127.0.0.1:17909",
            "http://127.0.0.1:17936",
            "http://127.0.0.1:17951",
            "http://127.0.0.1:17914",
            "http://127.0.0.1:17959",
            "http://127.0.0.1:17905",
            "http://127.0.0.1:17918",
            "http://127.0.0.1:17929",
            "http://127.0.0.1:17913",
            "http://127.0.0.1:17906",
            "http://127.0.0.1:17924",
            "http://127.0.0.1:17917",
            "http://127.0.0.1:17926",
            fallback_proxy,
            "http://127.0.0.1:7890",
        )
    cands: list[str] = []
    seen: set[str] = set()
    for cand in cands_raw:
        c = (cand or "").strip()
        if c and c.rstrip("/") != excl and c not in seen:
            seen.add(c)
            cands.append(c)
    import concurrent.futures as _cf
    with _cf.ThreadPoolExecutor(max_workers=min(8, max(1, len(cands)))) as ex:
        results = list(ex.map(lambda px: (px, *_probe_proxy_latency(px, pool=pool)), cands))
    passing = sorted([r for r in results if r[1]], key=lambda r: r[2])
    if passing:
        best_url = passing[0][0]
        _BEST_FALLBACK_CACHE[kind] = (now + 90.0, best_url)
        return best_url
    return (fallback_proxy or "http://127.0.0.1:7890").strip()


def resolve_proxy_for_pool_account(
    root: Path,
    pool: str,
    acct_name: str,
    *,
    fallback_proxy: str = "",
    email_hint: str = "",
    auto_assign: bool = True,
) -> str:
    """Return unified per-email sticky Clash proxy across ALL pools (with runtime fallback when a pinned upstream node is dead)."""
    import tempfile as _tmpmod
    is_temp_root = str(root).startswith(_tmpmod.gettempdir())

    def _alive(px_url: str) -> bool:
        return True if is_temp_root else _is_proxy_alive_cached(px_url, pool=pool)

    chosen = fallback_proxy
    pl_norm = (pool or "").strip().lower()
    if pl_norm == "deepseek-web":
        try:
            cfg_p = Path(root) / "bots" / pool / "config.json"
            if cfg_p.is_file():
                cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
                for item in cfg.get("accounts") or []:
                    if isinstance(item, dict) and str(item.get("name") or "") == acct_name:
                        pt = int(item.get("proxy_port") or 0)
                        if pt > 0 and pt != 7890:
                            cand = f"http://127.0.0.1:{pt}"
                            if _alive(cand):
                                _ACCOUNT_LAST_PROXY[(pl_norm, (acct_name or "").strip())] = cand
                                return cand
                        break
        except Exception:
            pass
    em = ""
    if gsv is not None:
        em = (canonical_email(email_hint)[0] if email_hint else resolve_account_email_hint(Path(root), pool, acct_name))
        if "@" in em:
            try:
                pin = gsv.resolve_pinned_proxy(Path(root), em, auto_assign=auto_assign)
                url = str(pin.get("proxy_url") or "").strip()
                if url:
                    chosen = url if _alive(url) else _pick_healthy_fallback_proxy(fallback_proxy, pool=pool)
                    _ACCOUNT_LAST_PROXY[((pool or "").strip(), (acct_name or "").strip())] = chosen
                    return chosen
            except Exception:
                pass
    try:
        cfg_p = Path(root) / "bots" / pool / "config.json"
        if cfg_p.is_file():
            cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
            for item in cfg.get("accounts") or []:
                if isinstance(item, dict) and str(item.get("name") or "") == acct_name:
                    pt = int(item.get("proxy_port") or 0)
                    if pt > 0 and pt != 7890:
                        cand = f"http://127.0.0.1:{pt}"
                        chosen = cand if _alive(cand) else _pick_healthy_fallback_proxy(fallback_proxy, pool=pool)
                        _ACCOUNT_LAST_PROXY[((pool or "").strip(), (acct_name or "").strip())] = chosen
                        return chosen
    except Exception:
        pass
    if not is_temp_root and (
        (pl_norm == "deepseek-web" and (not chosen or chosen.rstrip("/").endswith(":7890") or not _alive(chosen)))
        or (pl_norm in ("chatgpt-web", "gemini-web") and (not chosen or not _alive(chosen)))
    ):
        chosen = _pick_healthy_fallback_proxy(fallback_proxy, pool=pool)
    _ACCOUNT_LAST_PROXY[((pool or "").strip(), (acct_name or "").strip())] = chosen
    return chosen


def prepare_v10_profile_cookies(
    root: Path,
    pool: str,
    acct_name: str,
    profile_dir: Path,
    *,
    email_hint: str = "",
    proxy_url: str = "",
    for_oauth_login: bool = False,
) -> list[dict[str, Any]]:
    """Quarantine anonymous/v11 SQLite cookie shells before launch and return Master Vault plaintext cookies to seed."""
    if gsv is None:
        return []
    pdir = Path(profile_dir)
    # Remove .chrome legacy marker (v11 trigger)
    for sidecar in (pdir.parent / f"{pdir.name}.chrome", pdir / ".chrome"):
        try:
            if sidecar.exists():
                sidecar.unlink()
        except Exception:
            pass
    # Clean corrupt/anonymous/v11 SQLite cookie DB unless profile actually holds valid Google or app cookies
    try:
        info = gsv.inspect_chrome_cookies_summary(pdir)
        if info.get("has_db") and info.get("google_total", 0) > 0:
            has_app_auth = gsv._profile_has_any_app_auth(pdir, pool)
            if not info.get("google_root_sid") and not has_app_auth:
                dbp = gsv._resolve_cookies_db_path(pdir)
                if dbp and dbp.exists():
                    for rel in (dbp, dbp.with_name("Cookies-journal"), dbp.with_name("Cookies-wal"), dbp.with_name("Cookies-shm")):
                        try:
                            if rel.exists():
                                rel.unlink()
                        except Exception:
                            pass
    except Exception:
        pass

    try:
        if not gsv._active_chrome_owns_profile(pdir):
            gsv.normalize_chrome_profile_for_launch(pdir, clean_locks=True, reset_crash_state=True)
    except Exception:
        pass
    try:
        gsv.ensure_signin_disabled_pref(pdir)
    except Exception:
        pass
    em = (canonical_email(email_hint)[0] if email_hint else resolve_account_email_hint(Path(root), pool, acct_name))
    if "@" not in em:
        return []
    if pool not in ("gmail", "email") and not is_google_mailbox(em):
        # Non-Gmail third-party accounts (e.g. Outlook/iCloud ChatGPT) must NEVER inherit Gmail SSO cookies.
        try:
            if not gsv._active_chrome_owns_profile(pdir):
                info_ng = gsv.inspect_chrome_cookies_summary(pdir)
                if info_ng.get("google_total", 0) > 0:
                    gsv.wean_third_party_profile_google_cookies(Path(root), pool, pdir, email="", source=f"non_gmail_scrub:{pool}")
        except Exception:
            pass
        return []
    if not for_oauth_login and pool in getattr(gsv, "WEANED_THIRD_PARTY_POOLS", ("chatgpt-web", "deepseek-web", "workbuddy")):
        try:
            if gsv._profile_has_any_app_auth(pdir, pool):
                gsv.wean_third_party_profile_google_cookies(Path(root), pool, pdir, email=em, source=f"runtime_wean:{pool}")
                return []
        except Exception:
            pass
    try:
        vault_cookies = gsv.checkout_latest_google_cookies(
            Path(root),
            em,
            target_profile_dir=(pdir if not gsv.profile_has_valid_google_auth(pdir) else None),
            preserve_app_domains=gsv.APP_COOKIE_DOMAINS.get(pool, ()),
            proxy_url=proxy_url,
            include_live_pools=True,
            flush_sqlite=False,
            acct_name=acct_name,
        )
    except Exception:
        vault_cookies = []
    if not vault_cookies:
        return []
    if pool in ("gemini-web", "google-web", "google-media", "aistudio") and gsv.profile_has_valid_google_auth(pdir):
        try:
            gsv.merge_freshest_google_cookies_into_profile(
                Path(root),
                em,
                pdir,
                preserve_app_domains=gsv.APP_COOKIE_DOMAINS.get(pool, ()),
                proxy_url=proxy_url,
                flush_sqlite=False,
                acct_name=acct_name,
                include_live_pools=True,
            )
        except Exception:
            pass
    return vault_cookies


def _friendly_sso_reason(detail: str, creds: dict[str, Any]) -> str:
    d = str(detail or "")
    low = d.lower()
    if "wrong_password" in low or "wrong password" in low:
        return "密码校验未通过，请在下方输入正确密码"
    if "missing_password" in low:
        return "未配置密码，请在下方输入密码完成登录"
    if "totp_wrong_code" in low:
        return "2FA 动态码校验未通过，请点击验证或切换验证方式"
    if "phone" in low or "qr" in low:
        return "需要手机确认或扫码完成 Google 验证"
    if "captcha" in low or "robot" in low or "challenge" in low or "turnstile" in low:
        return "需要完成人机/安全验证，完成后将自动继续输入密码/2FA"
    return f"自动步骤停在 {d[:70]}，请完成当前页面操作后将自动继续"


HANDOFF_CMD_ENV = "AIGROUPCHAT_HANDOFF_CMD_FILE"
HANDOFF_WAIT_FOREVER_SEC = 7200


def effective_manual_wait_sec(timeout_sec: int, default_min: int = 180) -> int:
    try:
        t = int(timeout_sec or 0)
    except Exception:
        t = 0
    if t <= 0:
        return HANDOFF_WAIT_FOREVER_SEC
    return max(int(default_min or 180), t)


def ensure_google_sso_seeded_into_profile(
    root: Path,
    pool: str,
    slot: str,
    email: str,
    prof_dir: Path,
    *,
    proxy_url: str = "",
    preserve_app_domains: tuple[str, ...] = (),
) -> tuple[bool, list[dict[str, Any]]]:
    if gsv is None or not email or "@" not in email:
        return False, []
    canon_em, _ = canonical_email(email)
    if not canon_em:
        return False, []
    restored = False
    try:
        if gsv.restore_v10_profile_bundle(
            root,
            canon_em,
            prof_dir,
            preserve_app_local_storage=bool(preserve_app_domains),
            clear_v11_chrome_marker=True,
            acct_name=slot,
        ):
            restored = True
    except Exception:
        pass
    try:
        vault_ck = gsv.checkout_latest_google_cookies(
            root,
            canon_em,
            target_profile_dir=(None if restored else prof_dir),
            preserve_app_domains=preserve_app_domains,
            proxy_url=proxy_url,
            include_live_pools=True,
            flush_sqlite=(not restored),
            acct_name=slot,
        )
        if not vault_ck:
            vault_ck, _ = gsv.load_master_vault_cookies(root, canon_em)
        if vault_ck:
            if restored:
                try:
                    gsv.merge_freshest_google_cookies_into_profile(
                        root,
                        canon_em,
                        prof_dir,
                        preserve_app_domains=preserve_app_domains,
                        proxy_url=proxy_url,
                        flush_sqlite=True,
                        acct_name=slot,
                        include_live_pools=True,
                    )
                except Exception:
                    pass
            return True, gsv.sanitize_playwright_cookies(vault_ck)
    except Exception:
        pass
    return restored, []


def warm_sealed_gmail_in_context(
    root: Path,
    ctx: Any,
    page: Any,
    email: str,
    *,
    pool: str,
    acct: str = "",
    timeout_ms: int = 25000,
) -> dict[str, Any]:
    """Gmail-first Single-Writer step: open Gmail Inbox first in `page` to verify/activate Google SSO,
    immediately check in any rotated `__Secure-1PSIDTS`/`SIDCC`/`OSID` to Master Vault, or mark revoked on sign-out."""
    label = acct or email or pool
    canon, _ = canonical_email(email) if (email and "@" in email) else ("", "")
    try:
        g_cks = ctx.cookies(["https://www.google.com", "https://accounts.google.com", "https://mail.google.com"]) or []
    except Exception:
        try:
            g_cks = [c for c in (ctx.cookies() or []) if "google." in str(c.get("domain") or "")]
        except Exception:
            g_cks = []
    has_sid = any(c.get("name") in ("SID", "__Secure-1PSID", "__Secure-3PSID") for c in g_cks)
    if not has_sid:
        return {"attempted": False, "ok": False, "signed_out": False, "url": ""}

    au = 0
    if gsv is not None and canon:
        try:
            au = max(0, int(gsv.get_email_authuser(Path(root), canon)))
        except Exception:
            au = 0
    gmail_url = f"https://mail.google.com/mail/u/{au}/#inbox"
    try:
        page.goto(gmail_url, wait_until="domcontentloaded", timeout=max(12000, int(timeout_ms)))
        page.wait_for_timeout(1800)
    except Exception as exc:
        print(f"[{label}] Gmail 优先预热提示 ({pool}): {type(exc).__name__}", flush=True)
        return {"attempted": True, "ok": False, "signed_out": False, "url": str(getattr(page, "url", "") or "")}

    wu = str(getattr(page, "url", "") or "")
    wlow = wu.lower()
    wt = safe_body_text(page)[:500]
    signed_out = (
        any(m in wt for m in ("已退出账号", "Signed out", "Verify it’s you", "Verify it's you", "验证身份", "验证您的身份"))
        or any(k in wlow for k in ("confirmidentifier", "workspace.google.com", "accountchooser", "/servicelogin", "accounts.google.com/v3/signin"))
    )
    if signed_out:
        print(f"[{label}] ⚠ Gmail 固化会话已失效（已退出账号/需重新验证固化）: {wu[:110]}", flush=True)
        if gsv is not None and canon:
            try:
                gsv.mark_vault_session_revoked(Path(root), canon, f"gmail_warm_signed_out:{pool}")
            except Exception:
                pass
        return {"attempted": True, "ok": False, "signed_out": True, "url": wu}

    if "mail.google.com/mail" in wlow and "accounts.google.com" not in wlow:
        if gsv is not None and canon:
            try:
                gsv.checkin_rotated_google_cookies(
                    Path(root),
                    canon,
                    ctx.cookies() or [],
                    source=f"gmail_warm:{pool}",
                    verified_inbox=True,
                )
            except Exception:
                pass
        print(f"[{label}] 已先打开 Gmail 确认在线并回写 Single-Writer Vault 轮换凭据，继续登录 {pool}…", flush=True)
        return {"attempted": True, "ok": True, "signed_out": False, "url": wu}

    return {"attempted": True, "ok": False, "signed_out": False, "url": wu}


def exec_handoff_dom_command(
    page: Any,
    kind: str,
    creds: dict[str, Any] | None = None,
    state: dict[str, Any] | None = None,
    *,
    target_ready_fn: Any = None,
) -> dict[str, Any]:
    kind_s = str(kind or "").strip().lower()
    cr = creds if isinstance(creds, dict) else {}
    st = state if isinstance(state, dict) else {}
    email_addr = str(cr.get("raw_email") or cr.get("email") or "").strip()
    pw = str(cr.get("password") or cr.get("password_alt") or "")
    pw_alt = str(cr.get("password_alt") or "")
    totp = str(cr.get("totp_secret") or cr.get("2fa_key") or "").strip()
    totp_old = str(cr.get("totp_secret_old") or "").strip()

    def _click_next_safe() -> bool:
        for sel in (
            "#passwordNext button",
            "#passwordNext",
            "#identifierNext button",
            "#identifierNext",
            "#totpNext button",
            "#totpNext",
            "button:has-text('Next')",
            "button:has-text('下一步')",
            "button:has-text('Siguiente')",
            "button:has-text('Continue')",
            "button:has-text('继续')",
            "button:has-text('Continuar')",
            "button:has-text('Authorize')",
            "button:has-text('Autorizar')",
            "button:has-text('Allow')",
            "button:has-text('Permitir')",
            "button:has-text('Confirmar')",
            "button[type='submit']",
        ):
            try:
                loc = page.locator(sel).first
                if loc.count() > 0 and loc.is_visible():
                    loc.click(timeout=3000)
                    return True
            except Exception:
                continue
        return False

    try:
        if kind_s == "complete":
            ready = False
            if callable(target_ready_fn):
                try:
                    ready = bool(target_ready_fn(page))
                    if not ready:
                        for p in list(getattr(page.context, "pages", []) or []):
                            if not p.is_closed() and target_ready_fn(p):
                                ready = True
                                break
                except Exception:
                    ready = False
            cur_u = str(getattr(page, "url", "") or "")[:120]
            if ready:
                return {"ok": True, "completed": True, "via": "playwright_dom", "message": "已确认当前登录完成，正在保存并关闭窗口"}
            return {"ok": False, "completed": False, "via": "playwright_dom", "error": f"当前页面尚未完成登录（{cur_u or '未知页面'}），窗口继续保持为您开启"}

        if kind_s in ("password", "password_only"):
            eff_pw = pw_alt if (int(st.get("pwd_attempts") or 0) == 1 and pw_alt) else (pw or pw_alt)
            if not eff_pw:
                return {"ok": False, "error": "未配置有效密码，请先补充密码或直接在画面输入"}
            pw_in = page.locator("input[type='password']:visible").first
            if pw_in.count() == 0:
                return {"ok": False, "fallback_x11": True, "error": "当前页面未检测到可见密码框"}
            pw_in.click(timeout=2000)
            pw_in.fill("", timeout=2000)
            pw_in.fill(eff_pw, timeout=3000)
            vlen = len(pw_in.input_value() or "")
            if vlen != len(eff_pw):
                pw_in.fill("", timeout=1500)
                pw_in.type(eff_pw, delay=20)
                vlen = len(pw_in.input_value() or "")
            if vlen == 0:
                return {"ok": False, "fallback_x11": True, "error": "密码框填充未生效"}
            if kind_s == "password_only":
                return {"ok": True, "filled": True, "submitted": False, "chars": vlen, "via": "playwright_dom", "message": "已精准填入密码框（未提交）"}
            cap_in = page.locator("input[id='ca']:visible, input[name='ca']:visible, input[aria-label*='Type the text']:visible, input[aria-label*='请输入']:visible").first
            if cap_in.count() > 0:
                try:
                    if not (cap_in.input_value() or "").strip():
                        cap_in.click(timeout=1500)
                        return {
                            "ok": True,
                            "filled": True,
                            "submitted": False,
                            "needs_captcha": True,
                            "chars": vlen,
                            "via": "playwright_dom",
                            "message": "密码已精准填入密码框；同页图片验证码尚空，已聚焦到验证码框，填完后按回车提交",
                        }
                except Exception:
                    pass
            submitted = _click_next_safe()
            if not submitted:
                page.keyboard.press("Enter")
                submitted = True
            return {"ok": True, "filled": True, "submitted": submitted, "chars": vlen, "via": "playwright_dom"}

        if kind_s == "email":
            if not email_addr:
                return {"ok": False, "error": "缺少邮箱地址"}
            em_in = page.locator("input[type='email']:visible, input[name='identifier']:visible, input[name='username']:visible").first
            if em_in.count() == 0:
                return {"ok": False, "fallback_x11": True, "error": "当前页面未检测到邮箱输入框"}
            em_in.click(timeout=2000)
            em_in.fill("", timeout=2000)
            em_in.fill(email_addr, timeout=3000)
            submitted = _click_next_safe()
            if not submitted:
                page.keyboard.press("Enter")
                submitted = True
            return {"ok": True, "filled": True, "submitted": submitted, "via": "playwright_dom"}

        if kind_s == "totp":
            sec = totp_old if (int(st.get("totp_attempts") or 0) == 1 and totp_old) else (totp or totp_old)
            if not sec:
                return {"ok": False, "error": "该邮箱未保存 2FA 密钥"}
            code = compute_totp(sec)
            if not code:
                return {"ok": False, "error": "无法从保存的 2FA 密钥生成验证码"}
            otp_in = page.locator("input#totpPin:visible, input[name='totpPin']:visible, input[autocomplete='one-time-code']:visible, input[name='code']:visible, input[type='tel']:visible, input[inputmode='numeric']:visible").first
            if otp_in.count() == 0:
                return {"ok": False, "fallback_x11": True, "error": "当前页面未检测到 2FA 验证码输入框"}
            otp_in.click(timeout=2000)
            otp_in.fill("", timeout=2000)
            otp_in.fill(code, timeout=3000)
            submitted = _click_next_safe()
            if not submitted:
                page.keyboard.press("Enter")
                submitted = True
            return {"ok": True, "filled": True, "submitted": submitted, "code": code, "via": "playwright_dom"}

        if kind_s == "enter":
            submitted = _click_next_safe()
            if not submitted:
                page.keyboard.press("Enter")
                submitted = True
            return {"ok": True, "submitted": submitted, "via": "playwright_dom"}

        return {"ok": False, "fallback_x11": True, "error": f"Unsupported kind: {kind_s}"}
    except Exception as exc:
        return {"ok": False, "fallback_x11": True, "error": str(exc)[:180]}


def poll_handoff_cmd_file(
    page: Any,
    creds: dict[str, Any] | None = None,
    state: dict[str, Any] | None = None,
    *,
    target_ready_fn: Any = None,
) -> dict[str, Any] | None:
    cmd_path_str = str(os.environ.get(HANDOFF_CMD_ENV) or "").strip()
    if not cmd_path_str:
        return None
    cmd_p = Path(cmd_path_str)
    if not cmd_p.is_file():
        return None
    try:
        doc = json.loads(cmd_p.read_text(encoding="utf-8"))
        cmd_p.unlink(missing_ok=True)
    except Exception:
        return None
    if not isinstance(doc, dict):
        return None
    req_id = str(doc.get("req_id") or "")
    kind_s = str(doc.get("kind") or "")
    active_p = page
    try:
        pgs = [p for p in page.context.pages if not p.is_closed()]
        if pgs:
            active_p = pgs[-1]
    except Exception:
        pass
    res = exec_handoff_dom_command(
        active_p,
        kind_s,
        creds=creds,
        state=state,
        target_ready_fn=target_ready_fn,
    )
    if req_id:
        resp_p = Path(cmd_path_str + ".resp")
        tmp_r = Path(cmd_path_str + ".resp.tmp")
        tmp_r.write_text(json.dumps({"req_id": req_id, **res}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_r, resp_p)
    return res


def run_google_oauth_with_handoff(
    page: Any,
    acct: str,
    creds: dict[str, Any],
    *,
    root: Path,
    timeout_sec: int = 240,
    wait_manual: bool = False,
    is_target_ready: Any,
    started_ts: float | None = None,
    disp: str | None = None,
) -> tuple[bool, int, str]:
    """Run automated Google SSO and, when `wait_manual=True`, pause on human challenges AND automatically resume typing saved password/2FA the moment human verification passes."""
    st: dict[str, Any] = {"sent_ts": started_ts or time.time()}
    first_budget = min(int(timeout_sec or 120), 95) if wait_manual else max(40, int(timeout_sec or 120))
    ok, rc, detail = step_google_oauth(
        page,
        acct,
        creds,
        root=root,
        timeout_sec=first_budget,
        is_target_ready=is_target_ready,
        started_ts=st["sent_ts"],
        pause_on_challenge=True,
        state=st,
    )
    if ok:
        return True, 0, "ready"
    if not wait_manual:
        return False, rc, detail

    disp_str = str(disp or os.environ.get("DISPLAY") or ":0").strip() or ":0"
    try:
        prof_hint = getattr(getattr(page, "context", None), "_aigroupchat_profile_dir", "")
    except Exception:
        prof_hint = ""
    tgt = "recovery" if disp_str == ":98" else "display0"
    wait_budget = effective_manual_wait_sec(timeout_sec, default_min=240)
    deadline = time.time() + wait_budget
    last_announced = ""
    last_resume_fp = ""
    last_resume_ts = 0.0

    def _focus_x11() -> None:
        try:
            focus_display_chrome_window(disp_str, profile_dir=prof_hint or None, pid=os.getpid())
        except Exception:
            pass

    def _emit_required(rs: str) -> None:
        nonlocal last_announced
        _focus_x11()
        rs_clean = str(rs or "请在下方完成最后一步验证").replace("\n", " ")[:140]
        if rs_clean != last_announced:
            last_announced = rs_clean
            print(f"[{acct}] [HANDOFF_REQUIRED] target={tgt} display={disp_str} reason={rs_clean}", flush=True)
            wait_note = "直到登录成功或您手动关闭窗口" if int(timeout_sec or 0) <= 0 else f"最多 {wait_budget}s"
            print(f"[{acct}] 自动步骤停在 {detail}，保持远程桌面 ({disp_str}) 等待人工确认（{wait_note}）…", flush=True)

    _emit_required(_friendly_sso_reason(detail, creds))

    while time.time() < deadline:
        try:
            if page.is_closed():
                return False, rc or 1, "window_closed"
        except Exception:
            return False, rc or 1, "window_closed"

        cmd_res = poll_handoff_cmd_file(page, creds, st, target_ready_fn=is_target_ready)
        if cmd_res and cmd_res.get("completed"):
            return True, 0, "ready"

        if is_target_ready(page):
            return True, 0, "ready"

        if has_automatable_google_step(page, creds, st):
            try:
                cur_u = str(getattr(page, "url", "") or "").split("?", 1)[0]
            except Exception:
                cur_u = ""
            fp = f"{cur_u}|{st.get('pwd_attempts',0)}|{st.get('totp_attempts',0)}|{st.get('email_filled')}"
            if fp != last_resume_fp or (time.time() - last_resume_ts) > 3.0:
                last_resume_fp = fp
                last_resume_ts = time.time()
                print(f"[{acct}] [HANDOFF_RESUMED] 检测到人机验证已通过，正在自动续接填写密码/2FA...", flush=True)
                rem = max(25, int(deadline - time.time()))
                ok, rc, detail = step_google_oauth(
                    page,
                    acct,
                    creds,
                    root=root,
                    timeout_sec=min(45, rem),
                    is_target_ready=is_target_ready,
                    started_ts=st["sent_ts"],
                    pause_on_challenge=True,
                    state=st,
                )
                if ok or is_target_ready(page):
                    return True, 0, "ready"
                _emit_required(_friendly_sso_reason(detail, creds))

        try:
            page.wait_for_timeout(700)
        except Exception:
            time.sleep(0.7)

    return False, rc or 1, detail or "handoff_timeout"


def trim_startup_extra_pages(ctx: Any, *, max_keep: int = 1) -> int:
    """Close excess restored or stray pages right after persistent context startup."""
    try:
        pages = [p for p in (getattr(ctx, "pages", None) or []) if not p.is_closed()]
    except Exception:
        return 0
    keep_n = max(1, int(max_keep))
    if len(pages) <= keep_n:
        return 0
    non_blank = []
    for p in pages:
        try:
            u = str(getattr(p, "url", "") or "").strip().lower()
        except Exception:
            u = ""
        if u and u != "about:blank":
            non_blank.append(p)
    keep_ids = {id(p) for p in (non_blank or pages)[:keep_n]}
    if len(keep_ids) < keep_n:
        for p in pages:
            if id(p) not in keep_ids:
                keep_ids.add(id(p))
                if len(keep_ids) >= keep_n:
                    break
    closed = 0
    for p in pages:
        if id(p) in keep_ids:
            continue
        try:
            p.close()
            closed += 1
        except Exception:
            pass
    return closed

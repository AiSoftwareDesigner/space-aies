"""Channel-isolated account & browser pool wrapping bots/chatgpt-web or bots/gemini-web cleanly."""
from __future__ import annotations

import collections
import concurrent.futures
import fcntl
import json
import logging
import os
import pathlib
import queue
import re
import sys
import threading
import time
from typing import Any, Callable

BRIDGE_DIR = pathlib.Path(__file__).resolve().parent
REPO_ROOT = BRIDGE_DIR.parent
PROVIDERS: dict[str, dict[str, Any]] = {
    "chatgpt": {
        "bot_subdir": "chatgpt-web",
        "pool": "chatgpt-web",
        "state_dir": "state",
        "port": 8795,
        "default_channel": "agy-mcp-1",
        "assistant_role": "chatgpt",
        "display_name": "ChatGPT",
        "driver_cls": "ChatGPT",
        "reserved_default": "acct1,acct2,acct4,acct5",
    },
    "gemini": {
        "bot_subdir": "gemini-web",
        "pool": "gemini-web",
        "state_dir": "state-gemini",
        "port": 8796,
        "default_channel": "agy-mcp-1",
        "assistant_role": "gemini",
        "display_name": "Gemini",
        "driver_cls": "Gemini",
        "reserved_default": "acct1,acct2,acct6,acct12",
    },
    "deepseek": {
        "bot_subdir": "deepseek-web",
        "pool": "deepseek-web",
        "state_dir": "state-deepseek",
        "port": 8797,
        "default_channel": "agy-mcp-1",
        "assistant_role": "deepseek",
        "display_name": "DeepSeek",
        "driver_cls": "DeepSeek",
        "reserved_default": "",
    },
    "google": {
        "bot_subdir": "google-web",
        "pool": "google-web",
        "state_dir": "state-google",
        "port": 8798,
        "default_channel": "agy-mcp-1",
        "assistant_role": "google",
        "display_name": "Google AI",
        "driver_cls": "GoogleAI",
        "reserved_default": "",
    },
}

PROVIDER = (os.environ.get("MCP_BRIDGE_PROVIDER") or "chatgpt").strip().lower()
if PROVIDER not in PROVIDERS:
    raise ValueError(f"Unsupported MCP_BRIDGE_PROVIDER: {PROVIDER!r}")
PROVIDER_META = PROVIDERS[PROVIDER]

BOT_SUBDIR = PROVIDER_META["bot_subdir"]
BOT_DIR = REPO_ROOT / "bots" / BOT_SUBDIR
CHATGPT_WEB_DIR = BOT_DIR  # backward-compatible alias
DEFAULT_STATE_DIR = pathlib.Path(
    os.environ.get("MCP_BRIDGE_STATE_DIR")
    or str(BRIDGE_DIR / PROVIDER_META["state_dir"])
)

def append_account_event(event: dict[str, Any]) -> dict[str, Any]:
    """Append one structured pool-account event without storing prompts or credentials."""
    state_dir = DEFAULT_STATE_DIR
    try:
        shared = (REPO_ROOT / "state").resolve()
        if shared.exists():
            state_dir = shared
    except Exception:
        pass
    path = state_dir / "account-events.jsonl"
    rec: dict[str, Any] = {"ts": time.time(), **event}
    rec.setdefault("pool", PROVIDER_META["pool"])
    for key in ("channel", "account", "session", "state", "error_type", "error"):
        if key in rec and rec[key] is not None:
            rec[key] = str(rec[key])[:240]
    rec["ok"] = bool(rec.get("ok", rec.get("kind") == "call_ok"))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            fh.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    return rec


# Configure browser driver & proxy BEFORE importing bots/<provider>/web.py
if PROVIDER == "gemini":
    os.environ["GEMINIWEB_BROWSER"] = "playwright"
    os.environ.setdefault("GEMINIWEB_PROXY", "http://127.0.0.1:7890")
    os.environ.setdefault("GEMINIWEB_BACKUP_PROXY", "http://127.0.0.1:7890")
elif PROVIDER == "deepseek":
    os.environ.setdefault("DEEPSEEKWEB_BROWSER", "patchright")
    os.environ.setdefault("DEEPSEEKWEB_MODE", "xvfb")
    os.environ.setdefault("DEEPSEEKWEB_PROXY", "http://127.0.0.1:7890")
    os.environ.setdefault("DEEPSEEKWEB_USE_CHROME", "1")
elif PROVIDER == "google":
    os.environ.setdefault("GOOGLEWEB_PROXY", "http://127.0.0.1:7890")
    os.environ.setdefault("GOOGLEWEB_BACKUP_PROXY", "http://127.0.0.1:7890")
else:
    os.environ.setdefault("CHATGPTWEB_BROWSER", "patchright")
    os.environ.setdefault("CHATGPTWEB_MODE", "xvfb")
    os.environ.setdefault("CHATGPTWEB_PROXY", "http://127.0.0.1:7890")
    os.environ.setdefault("CHATGPTWEB_BACKUP_PROXY", "http://127.0.0.1:7890")
    os.environ.setdefault("CHATGPTWEB_HYDRATION_TIMEOUT", "60")
    os.environ.setdefault("CHATGPTWEB_HYDRATION_RETRY_TIMEOUT", "30")

os.environ.setdefault("HTTP_PROXY", "http://127.0.0.1:7890")
os.environ.setdefault("HTTPS_PROXY", "http://127.0.0.1:7890")
os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost,100.64.0.10,100.64.0.11")

if str(BOT_DIR) not in sys.path:
    sys.path.insert(0, str(BOT_DIR))
_DSH_FALLBACK_DIR = REPO_ROOT / "bots" / "chatgpt-web"
if _DSH_FALLBACK_DIR.is_dir() and str(_DSH_FALLBACK_DIR) not in sys.path:
    sys.path.append(str(_DSH_FALLBACK_DIR))

import gpool  # noqa: E402
import web as web_mod  # noqa: E402

chatgpt_web_mod = web_mod  # backward-compatible alias for tests


def _install_prompt_safe_classify() -> None:
    """Prevent words in our prompt or assistant markdown bubble from false-triggering classify()."""
    if getattr(web_mod, "_mcp_classify_wrapped", False):
        return
    orig_classify = web_mod.classify
    orig_wait_done = web_mod.wait_done
    captcha_re = web_mod.CAPTCHA
    html_to_md = web_mod.html_to_md
    _active_prompt = threading.local()

    def _strip_text_chunks(text: str, extra: str) -> str:
        out = text or ""
        if not extra:
            return out
        for line in extra.splitlines():
            s = line.strip()
            if len(s) >= 3:
                out = out.replace(s, " ")
        for chunk in re.split(r"[\s，。！？；：、“”‘’（）()\[\]{}<>`*_]+", extra):
            if len(chunk) >= 3 and captcha_re.search(chunk):
                out = out.replace(chunk, " ")
        return out

    def _safe_classify(snap: dict, has_input: bool = True, **kwargs) -> str:
        st = orig_classify(snap, has_input=has_input, **kwargs)
        cur_prompt = getattr(_active_prompt, "text", "") or ""
        url = (snap or {}).get("url", "") or ""
        if st == "captcha" and cur_prompt and not captcha_re.search(url):
            body = (snap or {}).get("body", "") or ""
            cleaned = _strip_text_chunks(body, cur_prompt)
            asst_html = (snap or {}).get("html", "") or ""
            if asst_html:
                cleaned = _strip_text_chunks(cleaned, html_to_md(asst_html))
            if cleaned != body:
                st2 = orig_classify({**(snap or {}), "body": cleaned}, has_input=has_input, **kwargs)
                if st2 == "captcha":
                    m = captcha_re.search(cleaned)
                    log.warning("real outer-page captcha detected url=%s match=%r", url, m.group(0) if m else "?")
                return st2
        return st

    def _safe_wait_done(page, *args, **kwargs):
        prev = getattr(_active_prompt, "text", "")
        _active_prompt.text = kwargs.get("prompt") or ""
        try:
            return orig_wait_done(page, *args, **kwargs)
        finally:
            _active_prompt.text = prev

    web_mod.classify = _safe_classify
    web_mod.wait_done = _safe_wait_done
    web_mod._mcp_classify_wrapped = True


_install_prompt_safe_classify()

log = logging.getLogger(f"mcp-bridge.{PROVIDER}.pool")


def _default_reserved() -> set[str]:
    default_list = PROVIDER_META["reserved_default"]
    raw = os.environ.get("MCP_BRIDGE_RESERVED_ACCOUNTS", default_list)
    return {x.strip() for x in raw.split(",") if x.strip()}


def _has_profile(acct: str) -> bool:
    pdir = BOT_DIR / "profiles" / acct
    if not pdir.is_dir():
        return False
    if PROVIDER in ("gemini", "google"):
        return (
            (pdir / "Default" / "Cookies").is_file()
            or (pdir / "Cookies").is_file()
            or (pdir / "storage_state.json").is_file()
            or (BOT_DIR / "sessions" / f"{acct}.json").is_file()
        )
    return True


def is_infra_error_text(msg: str) -> str:
    low = (msg or "").lower()
    if "enospc" in low or "no space left on device" in low:
        return "disk_full"
    return ""


def _tmp_free_mb() -> int:
    import shutil
    try:
        return int(shutil.disk_usage("/tmp").free // (1024 * 1024))
    except Exception:
        return -1


def cleanup_stale_browser_tmp(min_age_sec: int = 1800) -> int:
    """Remove old unreferenced Chromium/Playwright temp dirs in /tmp to relieve ENOSPC."""
    import shutil, subprocess
    try:
        proc_out = subprocess.check_output(["ps", "-eo", "args"], text=True, timeout=5)
    except Exception:
        return 0
    prefixes = (
        "playwright-artifacts-",
        "playwright_chromiumdev_profile-",
        "com.google.Chrome.",
        ".org.chromium.Chromium.",
        "org.chromium.Chromium.",
    )
    now = time.time()
    removed = 0
    try:
        entries = list(os.scandir("/tmp"))
    except Exception:
        return 0
    for ent in entries:
        name = ent.name
        if not name.startswith(prefixes):
            continue
        full = ent.path
        try:
            if ent.is_symlink() or not ent.is_dir(follow_symlinks=False):
                continue
            st = os.lstat(full)
            if (now - st.st_mtime) < min_age_sec:
                continue
        except Exception:
            continue
        if name in proc_out or full in proc_out:
            continue
        try:
            shutil.rmtree(full, ignore_errors=True)
            removed += 1
        except Exception:
            pass
    return removed


def _is_externally_locked(acct: str) -> bool:
    """Return True when Slack relay, health checker, or :98 desktop session holds this account's locks/browser."""
    prof_dir = BOT_DIR / "profiles" / acct
    cands = [
        BOT_DIR / "profiles" / f"{acct}.lock",
        BOT_DIR / "profiles" / f"{acct}.turn.lock",
        prof_dir / ".agui_login.lock",
    ]
    for lock_path in cands:
        if not lock_path.exists():
            continue
        try:
            with open(lock_path, "r+", encoding="utf-8") as f:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(f, fcntl.LOCK_UN)
        except BlockingIOError:
            return True
        except OSError:
            continue
    slock = prof_dir / "SingletonLock"
    if slock.is_symlink():
        try:
            m = re.search(r"-(\d+)$", os.readlink(slock))
            if m and os.path.exists(f"/proc/{m.group(1)}"):
                pid_c = int(m.group(1))
                cmd_b = pathlib.Path(f"/proc/{pid_c}/cmdline").read_bytes()
                if f"--user-data-dir={prof_dir.resolve()}".encode() in cmd_b or f"--user-data-dir={prof_dir}".encode() in cmd_b:
                    env_parts = set(pathlib.Path(f"/proc/{pid_c}/environ").read_bytes().split(b"\x00"))
                    if b"DISPLAY=:98" in env_parts or b"DISPLAY=:0" in env_parts or (b"--remote-debugging-port=" in cmd_b and b"--headless" not in cmd_b):
                        return True
        except OSError:
            pass
    return False


class _BrowserOwner:
    """Single-threaded Playwright/Patchright executor per account (mirrors relay._Owner)."""

    def __init__(self, acct: str):
        self.acct = acct
        self.driver: Any = None
        self.q: queue.Queue = queue.Queue()
        self.t = threading.Thread(target=self._loop, daemon=True, name=f"mcp-{PROVIDER}-{acct}")
        self.t.start()

    def _loop(self) -> None:
        while True:
            item = self.q.get()
            if item is None:
                self._close()
                return
            fn, fut = item
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                fut.set_result(fn(self))
            except BaseException as exc:  # noqa: BLE001
                fut.set_exception(exc)

    def browser(self) -> Any:
        if self.driver is None:
            cls = getattr(web_mod, PROVIDER_META["driver_cls"])
            drv = cls(self.acct, log=log).start()
            if PROVIDER == "gemini" and os.environ.get("MCP_BRIDGE_GEMINI_TASK_MODE", "1").strip().lower() not in ("0", "false", "no", "off"):
                import tiers as T
                T.install(drv, log=log)
            if (
                PROVIDER in ("gemini", "chatgpt")
                and os.environ.get("MCP_BRIDGE_AUTO_SYNC_DSH_INSTRUCTIONS", "1").strip().lower() not in ("0", "false", "no", "off")
                and getattr(drv, "page", None) is not None
                and callable(getattr(drv, "ensure_dsh_instructions", None))
            ):
                try:
                    _sync_res = drv.ensure_dsh_instructions()
                    if isinstance(_sync_res, dict) and _sync_res.get("status") not in ("cached_ok", "skipped_cooldown"):
                        log.info("dsh_instructions_sync provider=%s acct=%s res=%s", PROVIDER, self.acct, _sync_res)
                except Exception as _sync_exc:  # noqa: BLE001
                    log.warning("dsh_instructions_sync failed provider=%s acct=%s: %s", PROVIDER, self.acct, _sync_exc)
            self.driver = drv
            log.info("started %s browser acct=%s mode=%s thread=%s", PROVIDER, self.acct, self.driver.mode, self.t.name)
        return self.driver

    def _close(self) -> None:
        if self.driver is not None:
            try:
                self.driver.close()
            except Exception as exc:  # noqa: BLE001
                log.warning("error closing browser acct=%s: %s", self.acct, exc)
            self.driver = None

    def call(self, fn: Callable[[Any], Any], timeout: float | None = None) -> Any:
        fut: concurrent.futures.Future = concurrent.futures.Future()
        self.q.put((fn, fut))
        return fut.result(timeout=timeout)

    def stop(self, wait: float = 8.0) -> bool:
        self.q.put(None)
        self.t.join(timeout=wait)
        if self.t.is_alive():
            import signal
            _pdir = BOT_DIR / "profiles" / self.acct
            _needle = f"--user-data-dir={_pdir}"
            try:
                _sl = _pdir / "SingletonLock"
                _tgt = os.readlink(_sl) if _sl.is_symlink() else ""
                _m = re.search(r"-(\d+)$", _tgt)
                if _m and int(_m.group(1)) != os.getpid():
                    os.kill(int(_m.group(1)), signal.SIGKILL)
            except Exception:
                pass
            try:
                for _ent in os.scandir("/proc"):
                    if not _ent.name.isdigit() or int(_ent.name) == os.getpid():
                        continue
                    try:
                        _cmd = pathlib.Path(_ent.path, "cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "ignore")
                        if _needle in _cmd:
                            os.kill(int(_ent.name), signal.SIGKILL)
                    except Exception:
                        pass
            except Exception:
                pass
            self.t.join(timeout=2.0)
            if self.t.is_alive():
                log.warning("owner thread %s still alive after stop+reap", self.t.name)
        return not self.t.is_alive()


class ChannelAccountPool:
    """Thread-safe account selector, per-channel binding store, strict pin routing, and LRU browser pool."""

    def __init__(self, state_dir: pathlib.Path | None = None):
        self.state_dir = pathlib.Path(state_dir or DEFAULT_STATE_DIR)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.bindings_file = self.state_dir / "channel_bindings.json"
        self.cooldowns_file = self.state_dir / "cooldowns.json"

        self.mu = threading.RLock()
        self.owners: dict[str, _BrowserOwner] = {}
        self.in_flight: dict[str, str] = {}
        self.in_flight_meta: dict[str, dict[str, Any]] = {}
        self.in_flight_counts: dict[str, int] = collections.Counter()
        self.channel_jobs: dict[str, dict[str, Any]] = {}
        self.active_turns: dict[str, int] = collections.Counter()
        self.last_used: dict[str, float] = {}
        self.acct_locks: dict[str, threading.Lock] = collections.defaultdict(threading.Lock)
        self.channel_locks: dict[tuple[str, str], threading.Lock] = collections.defaultdict(threading.Lock)
        self.max_browsers = max(1, int(os.environ.get("MCP_BRIDGE_MAX_BROWSERS", "5")))
        self.idle_ttl_sec = max(60, int(os.environ.get("MCP_BRIDGE_IDLE_TTL_SEC", "3600")))
        self.reserved_accounts = _default_reserved()

        self.bindings: dict[str, dict[str, Any]] = self._load_json(self.bindings_file)
        try:
            self._bindings_mtime: float = self.bindings_file.stat().st_mtime
        except OSError:
            self._bindings_mtime = 0.0
        self.cooldowns: dict[str, dict[str, Any]] = self._load_json(self.cooldowns_file)
        self.low_tier_file = self.state_dir / "low_tier_accounts.json"
        _lt_doc = self._load_json(self.low_tier_file)
        self.low_tier_accounts: set[str] = {
            str(k) for k, v in _lt_doc.items() if k and v
        }
        try:
            self._cooldowns_mtime: float = self.cooldowns_file.stat().st_mtime
        except OSError:
            self._cooldowns_mtime = 0.0
        self._mock_drivers: dict[str, Any] = {}

        self._stop_reaper = threading.Event()
        self._reaper = threading.Thread(target=self._reap_loop, daemon=True, name=f"mcp-{PROVIDER}-reaper")
        self._reaper.start()

    @staticmethod
    def _load_json(path: pathlib.Path) -> dict[str, Any]:
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    @staticmethod
    def _save_json(path: pathlib.Path, data: dict[str, Any]) -> None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    def _reap_loop(self) -> None:
        ticks = 0
        while not self._stop_reaper.wait(30.0):
            self.evict_idle_expired()
            ticks += 1
            if ticks % 60 == 0:
                try:
                    cleaned = cleanup_stale_browser_tmp(min_age_sec=3600)
                    if cleaned:
                        log.info("reaped %d stale Chrome /tmp dirs", cleaned)
                except Exception:
                    pass

    def evict_idle_expired(self, now: float | None = None) -> list[str]:
        cur = now if now is not None else time.monotonic()
        evicted: list[tuple[str, _BrowserOwner]] = []
        with self.mu:
            for acct, owner in list(self.owners.items()):
                idle = cur - self.last_used.get(acct, 0.0)
                if idle >= self.idle_ttl_sec and self.active_turns.get(acct, 0) == 0 and self.acct_locks[acct].acquire(blocking=False):
                    self.acct_locks[acct].release()
                    self.owners.pop(acct, None)
                    self.last_used.pop(acct, None)
                    evicted.append((acct, owner))
        for acct, owner in evicted:
            owner.stop(8.0)
            log.info("reaped idle browser acct=%s", acct)
        return [a for a, _ in evicted]

    def _sync_bindings_from_disk_locked(self) -> None:
        try:
            cur_mt = self.bindings_file.stat().st_mtime
        except OSError:
            if self._bindings_mtime != 0.0:
                self.bindings = {}
                self._bindings_mtime = 0.0
            return
        if cur_mt != self._bindings_mtime:
            self.bindings = self._load_json(self.bindings_file)
            self._bindings_mtime = cur_mt

    def _sync_cooldowns_from_disk_locked(self) -> None:
        try:
            cur_mt = self.cooldowns_file.stat().st_mtime
        except OSError:
            return
        if cur_mt != self._cooldowns_mtime:
            self.cooldowns = self._load_json(self.cooldowns_file)
            self._cooldowns_mtime = cur_mt

    def _sync_cooldowns_from_disk_if_changed(self) -> None:
        try:
            cur_mt = self.cooldowns_file.stat().st_mtime
        except OSError:
            return
        if cur_mt != self._cooldowns_mtime:
            with self.mu:
                self._sync_cooldowns_from_disk_locked()

    def _cooldown_active(self, acct: str, now_wall: float, st: dict) -> tuple[bool, dict[str, Any]]:
        self._sync_cooldowns_from_disk_if_changed()
        cd = self.cooldowns.get(acct, {}) or {}
        until = float(cd.get("until", 0) or 0)
        if until <= now_wall:
            return False, {}
        # Host-level ENOSPC cooldowns from prior incidents auto-expire once /tmp space is back.
        if is_infra_error_text(f"{cd.get('state', '')} {cd.get('detail', '')}") == "disk_full":
            free_mb = _tmp_free_mb()
            if free_mb == -1 or free_mb >= 1024:
                return False, {}
        # If upstream gpool verified a newer ok turn/check AFTER this bridge cooldown was recorded, honor it.
        acct_info = (st.get("accounts", {}) or {}).get(acct, {}) or {}
        last_ok = float(acct_info.get("last_ok", 0) or 0)
        recorded_at = float(cd.get("at", 0) or 0)
        if last_ok > recorded_at and acct_info.get("state") == "ok":
            return False, {}
        return True, cd

    def _is_account_available(self, acct: str, now_wall: float, cfg: dict, st: dict) -> tuple[bool, str]:
        if acct in self.reserved_accounts:
            return False, "reserved_for_slack"
        acct_cfg = next((x for x in cfg.get("accounts", []) if x.get("name") == acct), None)
        if not acct_cfg or not acct_cfg.get("enabled", True):
            return False, "disabled"
        if not _has_profile(acct) and acct not in self._mock_drivers:
            return False, "missing_profile"
        cd_active, cd = self._cooldown_active(acct, now_wall, st)
        if cd_active:
            return False, f"bridge_cooldown:{cd.get('state', '?')}"
        reason = "ok"
        if acct not in self._mock_drivers:
            if not gpool.usable(cfg, st, acct, now_wall):
                return False, "gpool_cooldown"
            acct_info = st.get("accounts", {}).get(acct, {}) or {}
            acct_st = acct_info.get("state", "")
            if acct_st != "ok":
                detail = str(acct_info.get("detail") or "").lower()
                until = float(acct_info.get("until", 0) or 0)
                is_hard_dead = (
                    "logged_out" in detail
                    or "token_revoked" in detail
                    or "deactivated" in detail
                )
                if acct_st in ("quota", "invalid", "cf_wall") and until > 0 and until <= now_wall and not is_hard_dead:
                    reason = "retry_expired"
                else:
                    return False, f"state:{acct_st or 'unknown'}"
        if acct not in self._mock_drivers and acct not in self.owners and _is_externally_locked(acct):
            return False, "external_lock"
        return True, reason

    def explain_account(self, acct: str) -> tuple[bool, str]:
        cfg = gpool.load_config()
        st = gpool.read_status()
        return self._is_account_available(acct, time.time(), cfg, st)

    def record_low_tier_account(self, acct: str, is_low_tier: bool = True) -> None:
        if not acct or acct in self._mock_drivers:
            return
        with self.mu:
            changed = False
            if is_low_tier and acct not in self.low_tier_accounts:
                self.low_tier_accounts.add(acct)
                changed = True
            elif not is_low_tier and acct in self.low_tier_accounts:
                self.low_tier_accounts.discard(acct)
                changed = True
            if changed:
                try:
                    self._save_json(self.low_tier_file, {a: True for a in sorted(self.low_tier_accounts)})
                except Exception:
                    pass

    def _known_paid_gemini_accounts(self, cfg: dict) -> tuple[set[str], set[str]]:
        """Return (paid_pro_accounts, known_free_accounts) cross-referenced from Antigravity/Google capabilities."""
        if PROVIDER != "gemini":
            return set(), set()
        paid_emails: set[str] = set()
        free_emails: set[str] = set()
        try:
            agy_cfg = self._load_json(REPO_ROOT / "bots" / "antigravity" / "config.json")
            agy_caps = self._load_json(REPO_ROOT / "bots" / "antigravity" / "state" / "account-capabilities.json")
            cap_accts = agy_caps.get("accounts") if isinstance(agy_caps.get("accounts"), dict) else {}
            for row in (agy_cfg.get("accounts") or []):
                if not isinstance(row, dict):
                    continue
                an = str(row.get("name") or "").strip()
                cap = cap_accts.get(an) if isinstance(cap_accts.get(an), dict) else {}
                em = str(row.get("email") or cap.get("email") or "").strip().lower()
                tier = str(cap.get("subscription_tier") or cap.get("tier") or "").strip().lower()
                if not em or not tier:
                    continue
                if any(k in tier for k in ("ultra", "pro", "plus")) and "unauthenticated" not in tier:
                    paid_emails.add(em)
                elif "free" in tier or "standard" in tier:
                    free_emails.add(em)
        except Exception:
            pass
        paid_names: set[str] = set()
        free_names: set[str] = set(self.low_tier_accounts)
        pref_set = {str(x) for x in (cfg.get("prefer_accounts") or []) if x}
        for a in (cfg.get("accounts") or []):
            if not isinstance(a, dict) or not a.get("name"):
                continue
            nm = str(a["name"])
            em = str(a.get("email") or "").strip().lower()
            if em and em in paid_emails:
                paid_names.add(nm)
            elif em and em in free_emails:
                free_names.add(nm)
            elif nm in pref_set and nm not in free_names:
                paid_names.add(nm)
        paid_names -= self.low_tier_accounts
        return paid_names, free_names

    def _ordered_candidates_locked(
        self,
        channel: str,
        cfg: dict,
        st: dict,
        now_wall: float,
        *,
        exclude: set[str] | None = None,
        pinned_account: str = "",
        preferred_account: str = "",
        want_pro_tier: bool = False,
    ) -> list[str]:
        skip = set(exclude or ())
        if pinned_account:
            if pinned_account in skip:
                return []
            ok, _ = self._is_account_available(pinned_account, now_wall, cfg, st)
            return [pinned_account] if ok else []

        self._sync_bindings_from_disk_locked()
        bound_acct = (self.bindings.get(channel) or {}).get("account", "")
        claimed_by_others = {
            v.get("account")
            for ch, v in self.bindings.items()
            if ch != channel and isinstance(v, dict) and v.get("account")
        } | {
            acct
            for ch, acct in self.in_flight.items()
            if ch != channel and acct
        } | {
            str(job.get("account") or "")
            for ch, job in self.channel_jobs.items()
            if ch != channel and job.get("account")
        }

        all_names = [a["name"] for a in cfg.get("accounts", []) if a.get("name")]
        for mock_name in self._mock_drivers:
            if mock_name not in all_names:
                all_names.append(mock_name)

        avail_reason: dict[str, str] = {}
        for acct in all_names:
            if acct in skip:
                continue
            ok, rsn = self._is_account_available(acct, now_wall, cfg, st)
            if ok:
                avail_reason[acct] = rsn

        paid_accts, free_accts = self._known_paid_gemini_accounts(cfg) if (want_pro_tier and PROVIDER == "gemini") else (set(), set())

        def _tier_bucket(name: str) -> int:
            if not (want_pro_tier and PROVIDER == "gemini") or name in self._mock_drivers:
                return 0
            if name in self.low_tier_accounts:
                return 2
            if name in paid_accts:
                return 0
            if name in free_accts:
                return 2
            return 1

        ordered: list[str] = []
        deferred_low: list[str] = []
        for tier_target in ("ok", "retry_expired"):
            for priority_acct in (preferred_account, bound_acct):
                if (
                    priority_acct
                    and priority_acct not in ordered
                    and priority_acct not in deferred_low
                    and avail_reason.get(priority_acct) == tier_target
                ):
                    if want_pro_tier and PROVIDER == "gemini" and priority_acct in self.low_tier_accounts:
                        deferred_low.append(priority_acct)
                    else:
                        ordered.append(priority_acct)
            for prefer_unclaimed in (True, False):
                if prefer_unclaimed:
                    pool_seq = sorted(all_names, key=lambda n: (_tier_bucket(n), all_names.index(n)))
                else:
                    pool_seq = sorted(all_names, key=lambda n: (_tier_bucket(n), 0 if n in self.owners else 1, all_names.index(n)))
                for acct in pool_seq:
                    if acct in ordered or acct in deferred_low or avail_reason.get(acct) != tier_target:
                        continue
                    if prefer_unclaimed and acct in claimed_by_others:
                        continue
                    if want_pro_tier and PROVIDER == "gemini" and acct in self.low_tier_accounts:
                        deferred_low.append(acct)
                    else:
                        ordered.append(acct)
        for low_a in deferred_low:
            if low_a not in ordered:
                ordered.append(low_a)
        return ordered

    def candidate_accounts(
        self,
        channel: str,
        exclude: set[str] | None = None,
        pinned_account: str = "",
        preferred_account: str = "",
        want_pro_tier: bool = False,
    ) -> list[str]:
        cfg = gpool.load_config()
        st = gpool.read_status()
        now_wall = time.time()
        with self.mu:
            return self._ordered_candidates_locked(
                channel,
                cfg,
                st,
                now_wall,
                exclude=exclude,
                pinned_account=pinned_account,
                preferred_account=preferred_account,
                want_pro_tier=want_pro_tier,
            )

    def reserve_account(
        self,
        channel: str,
        exclude: set[str] | None = None,
        pinned_account: str = "",
        preferred_account: str = "",
        want_pro_tier: bool = False,
    ) -> str | None:
        """Atomically select and mark an in-flight account for `channel` so concurrent channels do not collide."""
        cfg = gpool.load_config()
        st = gpool.read_status()
        now_wall = time.time()
        with self.mu:
            ordered = self._ordered_candidates_locked(
                channel,
                cfg,
                st,
                now_wall,
                exclude=exclude,
                pinned_account=pinned_account,
                preferred_account=preferred_account,
                want_pro_tier=want_pro_tier,
            )
            if not ordered:
                return None
            chosen = ordered[0]
            self._mark_in_flight_locked(channel, chosen)
            return chosen

    def _mark_in_flight_locked(self, channel: str, acct: str) -> None:
        self.in_flight[channel] = acct
        self.in_flight_counts[channel] += 1
        meta = self.in_flight_meta.get(channel)
        if not meta or meta.get("account") != acct:
            self.in_flight_meta[channel] = {"account": acct, "started_at": time.time()}

    def release_account_claim(self, channel: str, acct: str | None = None) -> None:
        with self.mu:
            cur = self.in_flight.get(channel)
            if cur is not None and (acct is None or cur == acct):
                rem = max(0, self.in_flight_counts.get(channel, 1) - 1)
                if rem == 0:
                    self.in_flight_counts.pop(channel, None)
                    self.in_flight.pop(channel, None)
                    self.in_flight_meta.pop(channel, None)
                else:
                    self.in_flight_counts[channel] = rem

    def mark_channel_job(
        self,
        channel: str,
        job_id: str,
        *,
        account: str = "",
        rounds_executed: int = 0,
        state: str = "running",
        started_at: float | None = None,
    ) -> None:
        """Track an active multi-round async job on `channel` across DSH steps."""
        with self.mu:
            prev = self.channel_jobs.get(channel) or {}
            st_ts = float(started_at or prev.get("started_at") or time.time())
            self.channel_jobs[channel] = {
                "job_id": job_id,
                "account": account or prev.get("account", ""),
                "rounds_executed": int(rounds_executed),
                "state": state,
                "started_at": st_ts,
                "updated_at": time.time(),
            }

    def clear_channel_job(self, channel: str, job_id: str | None = None) -> None:
        """Remove outer job tracking once the job completes or fails."""
        with self.mu:
            cur = self.channel_jobs.get(channel)
            if cur is None:
                return
            if job_id is None or cur.get("job_id") == job_id:
                self.channel_jobs.pop(channel, None)

    def get_channel_binding(self, channel: str) -> dict[str, Any]:
        with self.mu:
            self._sync_bindings_from_disk_locked()
            rec = self.bindings.get(channel)
            return dict(rec) if isinstance(rec, dict) else {}

    def update_channel_binding(self, channel: str, *, account: str, conv_url: str | None) -> dict[str, Any]:
        with self.mu:
            self._sync_bindings_from_disk_locked()
            rec = {
                "account": account,
                "conv_url": conv_url or "",
                "updated_at": time.time(),
            }
            self.bindings[channel] = rec
            self._save_json(self.bindings_file, self.bindings)
            try:
                self._bindings_mtime = self.bindings_file.stat().st_mtime
            except OSError:
                pass
            append_account_event({
                "pool": PROVIDER_META["pool"],
                "kind": "bind",
                "channel": channel,
                "account": account,
                "session": conv_url or "",
            })
            return dict(rec)

    def clear_channel_binding(self, channel: str, *, keep_account: bool = False) -> dict[str, Any]:
        with self.mu:
            self._sync_bindings_from_disk_locked()
            cur = self.bindings.get(channel) or {}
            if keep_account and cur.get("account"):
                self.bindings[channel] = {
                    "account": cur["account"],
                    "conv_url": "",
                    "updated_at": time.time(),
                }
            else:
                self.bindings.pop(channel, None)
            self._save_json(self.bindings_file, self.bindings)
            try:
                self._bindings_mtime = self.bindings_file.stat().st_mtime
            except OSError:
                pass
            append_account_event({
                "pool": PROVIDER_META["pool"],
                "kind": "unbind",
                "channel": channel,
                "account": str(cur.get("account") or ""),
            })
            return dict(self.bindings.get(channel) or {})

    def list_bindings(self) -> dict[str, dict[str, Any]]:
        with self.mu:
            self._sync_bindings_from_disk_locked()
            return {k: dict(v) for k, v in self.bindings.items()}

    def record_cooldown(self, acct: str, state: str, detail: str = "", mins: float | None = None) -> None:
        cfg = gpool.load_config()
        now_wall = time.time()
        if mins is None:
            if state == "quota":
                mins = float(cfg.get("quota_cooldown_min", 180))
            elif state == "cf_wall":
                mins = float(cfg.get("cf_wall_cooldown_min", 5))
            elif state == "unsupported" and PROVIDER == "google":
                mins = float(cfg.get("unsupported_cooldown_min", 5))
            else:
                mins = float(cfg.get("invalid_cooldown_min", 360))
        with self.mu:
            self.cooldowns[acct] = {
                "state": state,
                "until": now_wall + mins * 60.0,
                "detail": detail[:240],
                "at": now_wall,
            }
            self._save_json(self.cooldowns_file, self.cooldowns)
            try:
                self._cooldowns_mtime = self.cooldowns_file.stat().st_mtime
            except OSError:
                pass
        append_account_event({
            "pool": PROVIDER_META["pool"],
            "kind": "cooldown",
            "account": acct,
            "state": state,
            "error": str(detail or "")[:180],
        })
    def _evict_lru_locked(self, exclude: str) -> list[tuple[str, _BrowserOwner]]:
        evicted: list[tuple[str, _BrowserOwner]] = []
        while len(self.owners) >= self.max_browsers:
            cands = sorted((self.last_used.get(a, 0.0), a) for a in self.owners if a != exclude)
            victim = None
            for _, cand in cands:
                if self.active_turns.get(cand, 0) == 0 and self.acct_locks[cand].acquire(blocking=False):
                    self.acct_locks[cand].release()
                    victim = cand
                    break
            if victim is None:
                break
            owner = self.owners.pop(victim, None)
            self.last_used.pop(victim, None)
            if owner is not None:
                evicted.append((victim, owner))
        return evicted

    def _get_owner(self, acct: str) -> _BrowserOwner:
        evicted: list[tuple[str, _BrowserOwner]] = []
        with self.mu:
            owner = self.owners.get(acct)
            self.last_used[acct] = time.monotonic()
            if owner is None:
                evicted = self._evict_lru_locked(acct)
                owner = self.owners[acct] = _BrowserOwner(acct)
        for victim, vo in evicted:
            vo.stop(8.0)
            log.info("LRU evicted browser acct=%s", victim)
        return owner

    def release_account_if_idle(self, acct: str) -> dict[str, Any]:
        """Stop an idle cached browser for `acct` cleanly so :98 desktop login can own the profile."""
        acct = str(acct or "").strip()
        if not acct:
            return {"ok": False, "busy": False, "error": "missing_account"}
        turn_lock = BOT_DIR / "profiles" / f"{acct}.turn.lock"
        if turn_lock.exists():
            try:
                with open(turn_lock, "r+", encoding="utf-8") as f:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(f, fcntl.LOCK_UN)
            except BlockingIOError:
                return {"ok": False, "busy": True, "reason": "turn_lock_busy"}
            except OSError:
                pass
        with self.mu:
            busy_in_flight = any(v == acct for v in self.in_flight.values())
            busy_job = any(str(j.get("account") or "") == acct for j in self.channel_jobs.values())
            if busy_in_flight or busy_job:
                return {"ok": False, "busy": True, "reason": "channel_in_flight"}
            owner = self.owners.pop(acct, None)
            self.last_used.pop(acct, None)
        if owner is not None:
            owner.stop(8.0)
        return {"ok": True, "busy": False, "released": owner is not None, "account": acct}

    def reset_account_browser(self, acct: str) -> None:
        with self.mu:
            owner = self.owners.pop(acct, None)
            self.last_used.pop(acct, None)
        if owner is not None:
            owner.stop(8.0)
        try:
            _sh_dir = str(REPO_ROOT / "bots" / "shared")
            if _sh_dir not in sys.path:
                sys.path.insert(0, _sh_dir)
            import google_web_sso as _gws_rst
            last_px = ""
            if callable(getattr(_gws_rst, "get_last_proxy_for_account", None)):
                last_px = _gws_rst.get_last_proxy_for_account(POOL_NAME, acct)
            if callable(getattr(_gws_rst, "invalidate_proxy_cache", None)):
                _gws_rst.invalidate_proxy_cache(last_px)
        except Exception:
            pass

    def _run_cooperative_turn(
        self,
        call_step: Callable[[Callable[[Any], Any], float], Any],
        start_kw: dict[str, Any],
        timeout: int,
        cancel_event: threading.Event | None = None,
    ) -> tuple[str, str, str | None, dict[str, Any]]:
        """Interleave non-blocking start_turn/poll_turn steps so multiple channels share one browser concurrently."""
        turn_state = None
        completed = False
        cancelled_abort = False
        try:
            if cancel_event is not None and cancel_event.is_set():
                cancelled_abort = True
                return "cancelled", "", None, {}
            early, turn_state = call_step(lambda drv: drv.start_turn(**start_kw), 120.0)
            if early is not None:
                completed = True
                return early[0], early[1], early[2], dict(early[3] if len(early) > 3 else {})
            if cancel_event is not None and cancel_event.is_set():
                cancelled_abort = True
                return "cancelled", "", None, dict((turn_state or {}).get("last_meta", {}))
            deadline = time.monotonic() + float(timeout) + 185.0
            while time.monotonic() < deadline:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled_abort = True
                    return "cancelled", "", None, dict((turn_state or {}).get("last_meta", {}))
                res = call_step(lambda drv: drv.poll_turn(turn_state), 45.0)
                if res is not None:
                    completed = True
                    return res[0], res[1], res[2], dict(res[3] if len(res) > 3 else {})
                step_wait = float((turn_state or {}).get("poll_interval", 0.35))
                if cancel_event is not None:
                    if cancel_event.wait(timeout=step_wait):
                        cancelled_abort = True
                        return "cancelled", "", None, dict((turn_state or {}).get("last_meta", {}))
                else:
                    time.sleep(step_wait)
            return "timeout", "", None, dict((turn_state or {}).get("last_meta", {}))
        finally:
            if turn_state is not None and not completed:
                try:
                    def _fin(drv):
                        if not hasattr(drv, "finish_turn"):
                            return None
                        try:
                            return drv.finish_turn(turn_state, abort=cancelled_abort)
                        except TypeError:
                            return drv.finish_turn(turn_state)
                    call_step(_fin, 5.0)
                except Exception:
                    pass

    def ask_on_account(
        self,
        acct: str,
        *,
        channel: str = "",
        prompt: str,
        url: str | None,
        timeout: int,
        fresh_prefix: str,
        model: str | None,
        think: bool = True,
        level: str | None = None,
        allow_weak_fallback: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> tuple[str, str, str | None, dict[str, Any]]:
        lvl = (level or "").strip() or ("high" if (think and PROVIDER == "chatgpt") else None)
        raw_model = (model or "").strip()
        if PROVIDER == "gemini":
            if raw_model.lower() in ("default", "auto", "none", "默认", "自动"):
                eff_model: str | None = None
            else:
                default_m = os.environ.get("MCP_BRIDGE_GEMINI_MODEL", "4 Neon").strip()
                eff_model = raw_model or (default_m if default_m.lower() not in ("", "default", "auto", "none") else None)
        else:
            eff_model = raw_model or None
        tab_key = channel or "default"
        ask_kw: dict[str, Any] = dict(
            prompt=prompt,
            url=url,
            timeout=timeout,
            fresh_prefix=fresh_prefix,
            model=eff_model,
            level=lvl,
        )
        if PROVIDER in ("chatgpt", "deepseek"):
            ask_kw["think"] = think
        if PROVIDER == "gemini" and not allow_weak_fallback:
            ask_kw["allow_weak_fallback"] = False

        def _note_gemini_tier(st_val: str, meta_val: dict[str, Any]) -> None:
            if PROVIDER != "gemini" or acct in self._mock_drivers:
                return
            sel_d = (meta_val.get("select") or {}) if isinstance(meta_val, dict) else {}
            offered = [str(x).strip().lower() for x in (sel_d.get("models") or []) if str(x).strip()]
            chosen_m = str(sel_d.get("model") or "").strip().lower()
            req_is_carbon = "carbon" in (eff_model or "").lower()
            if offered == ["auto"] or (st_val == "model_select_failed" and not req_is_carbon and (not offered or offered == ["auto"])):
                self.record_low_tier_account(acct, True)
            elif st_val == "ok" and any(k in chosen_m for k in ("neon", "carbon", "helium", "hydrogen", "argon", "pro")):
                self.record_low_tier_account(acct, False)

        if cancel_event is not None and cancel_event.is_set():
            return "cancelled", "", None, {}
        if acct in self._mock_drivers:
            drv = self._mock_drivers[acct]
            if hasattr(drv, "start_turn") and hasattr(drv, "poll_turn"):
                import inspect as _insp_m
                mock_kw = {k: v for k, v in {**ask_kw, "tab_key": tab_key}.items() if k in _insp_m.signature(drv.start_turn).parameters}
                with self.channel_locks[(acct, tab_key)]:
                    with self.mu:
                        self.active_turns[acct] += 1
                    try:
                        def _call_mock(fn, _t):
                            with self.acct_locks[acct]:
                                return fn(drv)
                        return self._run_cooperative_turn(_call_mock, mock_kw, timeout, cancel_event=cancel_event)
                    finally:
                        with self.mu:
                            self.active_turns[acct] = max(0, self.active_turns[acct] - 1)
                            self.last_used[acct] = time.monotonic()
            with self.acct_locks[acct]:
                res = drv.ask(prompt, url=url, timeout=timeout, fresh_prefix=fresh_prefix, model=eff_model, level=lvl) if PROVIDER in ("gemini", "google") else drv.ask(prompt, url=url, timeout=timeout, fresh_prefix=fresh_prefix, model=eff_model, level=lvl, think=think)
                return res[0], res[1], res[2], dict(getattr(drv, "last", {}) or {})

        with self.channel_locks[(acct, tab_key)]:
            with self.mu:
                self.active_turns[acct] += 1
                self.last_used[acct] = time.monotonic()
            try:
                for _attempt in range(2):
                    owner = self._get_owner(acct)
                    try:
                        supports_coop = owner.call(
                            lambda ow: hasattr(ow.browser(), "start_turn") and hasattr(ow.browser(), "poll_turn"),
                            timeout=90.0,
                        )
                        if supports_coop:
                            out_t = self._run_cooperative_turn(
                                lambda fn, step_t: owner.call(lambda ow: fn(ow.browser()), timeout=step_t),
                                {**ask_kw, "tab_key": tab_key},
                                timeout,
                                cancel_event=cancel_event,
                            )
                            _note_gemini_tier(out_t[0], out_t[3])
                            return out_t
                        with self.acct_locks[acct]:
                            def _run(ow: _BrowserOwner):
                                g = ow.browser()
                                st, md, conv = g.ask(**ask_kw)
                                return st, md, conv, dict(getattr(g, "last", {}) or {})
                            out_s = owner.call(_run, timeout=float(timeout) + 210.0)
                            _note_gemini_tier(out_s[0], out_s[3])
                            return out_s
                    except Exception as exc:
                        emsg = f"{type(exc).__name__}: {exc}".lower()
                        is_closed = ("targetclosed" in emsg or "has been closed" in emsg or "broken pipe" in emsg)
                        if _attempt == 0 and is_closed:
                            log.warning("Transient browser closure on %s acct=%s (%s); resetting browser and retrying once", PROVIDER, acct, exc)
                            self.reset_account_browser(acct)
                            time.sleep(0.5)
                            continue
                        raise
            finally:
                with self.mu:
                    self.active_turns[acct] = max(0, self.active_turns[acct] - 1)
                    self.last_used[acct] = time.monotonic()

    def warm_account(self, acct: str, url: str | None = None) -> dict[str, Any]:
        """Pre-launch and hydrate an idle healthy account browser without evicting active/warm slots."""
        target = sanitize_pin(acct)
        if not target:
            return {"ok": False, "reason": "empty_account"}
        ok_a, why = self.explain_account(target)
        if not ok_a:
            return {"ok": False, "account": target, "reason": why}
        with self.mu:
            if target in self.owners:
                self.last_used[target] = time.monotonic()
                return {"ok": True, "account": target, "already_warm": True}
            if len(self.owners) >= self.max_browsers or sum(self.active_turns.values()) >= 2:
                return {"ok": True, "account": target, "skipped": "pool_busy_or_full"}
        try:
            owner = self._get_owner(target)
            res = owner.call(lambda ow: ow.browser().open(url), timeout=40.0)
            st_open = res[0] if isinstance(res, tuple) and res else str(res or "ok")
            return {"ok": st_open == "ok", "account": target, "state": st_open}
        except Exception as exc:  # noqa: BLE001
            log.debug("warm_account failed acct=%s: %s", target, exc)
            return {"ok": False, "account": target, "error": str(exc)[:180]}

    def probe_live_models(self, preferred_account: str = "") -> dict[str, Any]:
        """Non-destructively read live UI model options from an idle warm or healthy account."""
        now_wall = time.time()
        cands = self.candidate_accounts(
            channel=f"model-probe-{PROVIDER}",
            pinned_account=preferred_account,
            preferred_account=preferred_account,
        )
        with self.mu:
            warm_idle = [
                a for a in cands
                if a in self.owners and self.active_turns.get(a, 0) == 0
            ]
            other_cands = [a for a in cands if a not in warm_idle]
        ordered = warm_idle + other_cands
        if not ordered:
            return {
                "ok": False,
                "provider": PROVIDER,
                "pool": PROVIDER_META["pool"],
                "account": preferred_account or "",
                "models": [],
                "levels": [],
                "probed_at": int(now_wall),
                "error": "没有可用或未冷却的健康浏览器账号可用于实时探测",
            }

        def _extract_on_driver(drv: Any) -> dict[str, Any]:
            st_res = drv.open() if hasattr(drv, "open") else "ok"
            open_state = st_res[0] if isinstance(st_res, tuple) and st_res else str(st_res or "ok")
            if open_state in ("logged_out", "captcha", "cf_wall", "error"):
                return {"ok": False, "state": open_state, "error": f"页面状态异常: {open_state}", "models": [], "levels": []}

            page = getattr(drv, "page", None)
            if page is None:
                return {"ok": False, "state": "no_page", "error": "浏览器页面未挂载 (donut/no_page)", "models": [], "levels": []}

            items_out: list[dict[str, Any]] = []
            levels_out: list[str] = []
            cur_model = ""

            if PROVIDER == "gemini":
                import models as g_models  # type: ignore
                st_doc = g_models.read_state(page)
                levels_out = list(st_doc.get("levels") or [])
                cur_model = str(st_doc.get("model") or "")
                try:
                    if g_models._open(page):
                        raw_items = g_models._items(page)
                        for it in raw_items:
                            if not str(it.get("dt") or "").startswith("bard-mode-option"):
                                continue
                            lbl = str(it.get("label") or "").strip()
                            if not lbl:
                                continue
                            locked = bool(it.get("locked"))
                            sel = bool(it.get("selected"))
                            if sel and not cur_model:
                                cur_model = lbl
                            items_out.append({
                                "id": lbl,
                                "label": lbl,
                                "description": str(it.get("text") or lbl)[:160],
                                "locked": locked,
                                "is_free": not locked,
                                "current": sel,
                                "tier": "pro_locked" if locked else "free",
                            })
                        try:
                            page.keyboard.press("Escape")
                        except Exception:
                            pass
                except Exception:
                    for m_lbl in st_doc.get("models") or []:
                        items_out.append({
                            "id": str(m_lbl),
                            "label": str(m_lbl),
                            "locked": False,
                            "is_free": True,
                            "current": str(m_lbl) == cur_model,
                            "tier": "free",
                        })
            elif PROVIDER == "chatgpt":
                import web as cw_web  # type: ignore
                opened = ""
                try:
                    opened = str(page.evaluate("""(sels) => {
                        const vis = e => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
                        const modelish = t => /(^|\\s)(chatgpt|gpt|o3|o4|instant|thinking|auto|自动|模型|model)([\\s\\d.\\-]|$)/i.test(t);
                        const cands = [];
                        for (const s of sels) for (const e of document.querySelectorAll(s)) cands.push(e);
                        for (const e of document.querySelectorAll('header button, [data-testid*="model"] button, button[aria-haspopup="menu"]')) cands.push(e);
                        const uniq = Array.from(new Set(cands));
                        const scored = uniq.map(e => {
                            const r = e.getBoundingClientRect();
                            const t = (e.innerText || '').trim().replace(/\\s+/g, ' ');
                            const a = (e.getAttribute('aria-label') || '');
                            let sc = 0;
                            if (e.matches("[data-testid='model-switcher-dropdown-button']")) sc += 100;
                            if (/(模型|model)/i.test(a)) sc += 70;
                            else if (/(模型|model|gpt)/i.test(t)) sc += 60;
                            else if (modelish(t) && t.length <= 40) sc += 40;
                            if (sc > 0 && r.top >= 0 && r.top < 260) sc += 5;
                            if (e.tagName !== 'BUTTON') sc -= 50;
                            return {e, sc, t};
                        }).filter(x => x.sc > 0 && vis(x.e)).sort((a, b) => b.sc - a.sc);
                        if (!scored.length) return '';
                        scored[0].e.click();
                        return scored[0].t.slice(0, 80);
                    }""", cw_web.MODEL_SWITCH) or "")
                    if opened:
                        time.sleep(0.9)
                        raw_items = drv._model_menu_items() if hasattr(drv, "_model_menu_items") else []
                        if not raw_items:
                            raw_items = page.evaluate("""() => {
                                const vis = e => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
                                return Array.from(document.querySelectorAll('[role="menu"] *, [role="dialog"] *, [role="listbox"] *, [data-radix-popper-content-wrapper] *'))
                                    .filter(e => /^(BUTTON|A|DIV|LI|SPAN)$/.test(e.tagName) && vis(e) && (e.innerText || '').trim().length < 160)
                                    .map((e, i) => ({i, t: (e.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 120),
                                        d: e.getAttribute('aria-disabled') === 'true' || e.disabled === true,
                                        checked: e.getAttribute('aria-checked') || ''}))
                                    .filter(x => x.t && x.t.length > 1)
                                    .slice(0, 80);
                            }""")
                        seen_lbl: set[str] = set()
                        for it in raw_items or []:
                            txt = str(it.get("t") or "").strip()
                            if not txt:
                                continue
                            first_ln = txt.split("\n")[0].strip()
                            if cw_web.model_score(txt) <= 5 and not re.search(r"(gpt|o\d|chatgpt|instant|thinking|pro|auto|mini|模型|legacy)", txt, re.I):
                                continue
                            if first_ln in seen_lbl:
                                continue
                            seen_lbl.add(first_ln)
                            locked = bool(it.get("d")) or bool(cw_web.MODEL_LOCKED.search(txt))
                            checked = str(it.get("checked") or "").lower() == "true"
                            if checked and not cur_model:
                                cur_model = first_ln
                            items_out.append({
                                "id": first_ln,
                                "label": first_ln,
                                "description": txt[:160],
                                "locked": locked,
                                "is_free": not locked,
                                "current": checked,
                                "tier": "plus_or_pro" if locked else "free",
                            })
                    if not items_out:
                        # Free ChatGPT accounts sometimes expose current model label + Thinking pill without dropdown
                        header_info = page.evaluate("""() => {
                            const vis = e => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
                            const hdrBtn = document.querySelector("[data-testid='model-switcher-dropdown-button']");
                            const hdrTxt = hdrBtn && vis(hdrBtn) ? (hdrBtn.innerText || '').trim().replace(/\\s+/g, ' ') : '';
                            const hasThink = Array.from(document.querySelectorAll('button')).some(b => vis(b) && /(Thinking|深度思考|Reason)/i.test(b.innerText || b.getAttribute('aria-label') || ''));
                            return {hdrTxt: hdrTxt.slice(0, 60), hasThink};
                        }""") or {}
                        hdr_lbl = str(header_info.get("hdrTxt") or opened or "ChatGPT Default (Free)").strip()
                        cur_model = hdr_lbl
                        items_out.append({
                            "id": hdr_lbl,
                            "label": hdr_lbl,
                            "description": f"ChatGPT Web 实时页面读取: 顶部模型={hdr_lbl}",
                            "locked": False,
                            "is_free": True,
                            "current": True,
                            "tier": "free",
                        })
                        if header_info.get("hasThink"):
                            items_out.append({
                                "id": "Thinking (推理模式)",
                                "label": "Thinking (推理模式)",
                                "description": "ChatGPT Composer 检测到可用 Thinking 开关",
                                "locked": False,
                                "is_free": True,
                                "current": False,
                                "tier": "free",
                            })
                finally:
                    if opened:
                        try:
                            page.keyboard.press("Escape")
                        except Exception:
                            pass
            elif PROVIDER == "google":
                btn = page.locator("button[aria-label*='select a model']:visible, button[aria-label*='模型']:visible, [data-test-id='model-selector']:visible")
                if btn.count():
                    try:
                        btn.first.click(timeout=3000)
                        time.sleep(0.5)
                        menu_items = page.locator("[role='menuitemradio']:visible, [role='menuitem']:visible, [role='option']:visible")
                        for idx in range(min(30, menu_items.count())):
                            el = menu_items.nth(idx)
                            txt = (el.inner_text() or "").strip().replace("\n", " ")
                            if not txt:
                                continue
                            locked = el.get_attribute("aria-disabled") == "true"
                            sel = el.get_attribute("aria-checked") == "true" or el.get_attribute("aria-selected") == "true"
                            if sel and not cur_model:
                                cur_model = txt
                            items_out.append({
                                "id": txt.split("·")[0].strip()[:64],
                                "label": txt[:80],
                                "description": txt[:160],
                                "locked": locked,
                                "is_free": not locked,
                                "current": sel,
                                "tier": "pro_locked" if locked else "free",
                            })
                    finally:
                        try:
                            page.keyboard.press("Escape")
                        except Exception:
                            pass
                if not items_out:
                    items_out.append({
                        "id": "Google AI Mode (Default)",
                        "label": "Google AI Mode (Default)",
                        "description": "Google Search AI Mode (udm=50) 默认模型直通",
                        "locked": False,
                        "is_free": True,
                        "current": True,
                        "tier": "free",
                    })
                    cur_model = "Google AI Mode (Default)"
            elif PROVIDER == "deepseek":
                toggles = page.evaluate("""() => {
                    const vis = e => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
                    return Array.from(document.querySelectorAll('.ds-toggle-button, button, [role="button"]'))
                        .filter(vis)
                        .map(e => ({
                            t: (e.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 60),
                            cls: String(e.className || ''),
                            pressed: e.getAttribute('aria-pressed') === 'true' || /active|selected|checked/i.test(String(e.className || '')),
                            d: e.disabled === true || e.getAttribute('aria-disabled') === 'true'
                        }))
                        .filter(x => /(DeepThink|深度思考|R1|V3|Search|联网搜索)/i.test(x.t));
                }""") or []
                has_r1 = any(re.search(r"(DeepThink|深度思考|R1)", x.get("t") or "", re.I) for x in toggles)
                items_out.append({
                    "id": "DeepSeek-R1 (深度思考)",
                    "label": "DeepSeek-R1 (深度思考)",
                    "description": "DeepSeek Web DeepThink (R1) 免费直通" + (" · 当前页面按钮已检测到" if has_r1 else ""),
                    "locked": False,
                    "is_free": True,
                    "current": True,
                    "tier": "free",
                })
                items_out.append({
                    "id": "DeepSeek-V3",
                    "label": "DeepSeek-V3 (标准对话)",
                    "description": "DeepSeek V3 标准对话模型 · 免费不限量",
                    "locked": False,
                    "is_free": True,
                    "current": False,
                    "tier": "free",
                })
                cur_model = "DeepSeek-R1 (深度思考)"

            return {
                "ok": len(items_out) > 0,
                "state": open_state,
                "models": items_out,
                "levels": levels_out,
                "current_model": cur_model or (items_out[0]["id"] if items_out else ""),
            }

        last_err = "probe failed"
        for acct in ordered[:3]:
            if not self.acct_locks[acct].acquire(timeout=2.0):
                last_err = f"{acct} 正在执行对话，跳过"
                continue
            try:
                with self.mu:
                    self.active_turns[acct] += 1
                    self.last_used[acct] = time.monotonic()
                try:
                    owner = self._get_owner(acct)
                    res = owner.call(lambda ow: _extract_on_driver(ow.browser()), timeout=35.0)
                    if isinstance(res, dict) and res.get("ok"):
                        if PROVIDER == "gemini":
                            unlocked_ids = [
                                str(m.get("id") or "").strip().lower()
                                for m in (res.get("models") or [])
                                if isinstance(m, dict) and not m.get("locked")
                            ]
                            if unlocked_ids == ["auto"]:
                                self.record_low_tier_account(acct, True)
                            elif any(k in u for u in unlocked_ids for k in ("neon", "carbon", "helium", "hydrogen", "argon", "pro")):
                                self.record_low_tier_account(acct, False)
                        out = {
                            "ok": True,
                            "provider": PROVIDER,
                            "pool": PROVIDER_META["pool"],
                            "account": acct,
                            "models": res["models"],
                            "levels": res.get("levels") or [],
                            "current_model": res.get("current_model") or "",
                            "probed_at": int(time.time()),
                            "source": "web_live",
                            "error": "",
                        }
                        try:
                            cat_path = BOT_DIR / "state" / "models_catalog.json"
                            self._save_json(cat_path, out)
                        except Exception:
                            pass
                        return out
                    last_err = str((res or {}).get("error") or f"{acct} state={(res or {}).get('state')}")
                except Exception as exc:
                    last_err = f"{acct}: {exc}"
                finally:
                    with self.mu:
                        self.active_turns[acct] = max(0, self.active_turns[acct] - 1)
                        self.last_used[acct] = time.monotonic()
            finally:
                self.acct_locks[acct].release()

        return {
            "ok": False,
            "provider": PROVIDER,
            "pool": PROVIDER_META["pool"],
            "account": ordered[0] if ordered else "",
            "models": [],
            "levels": [],
            "probed_at": int(time.time()),
            "source": "web_live_failed",
            "error": last_err[:240],
        }

    def pool_status(self) -> dict[str, Any]:
        cfg = gpool.load_config()
        st = gpool.read_status()
        now_wall = time.time()
        rows = []
        if not self.mu.acquire(timeout=3.0):
            return {
                "ok": False,
                "state": "pool_lock_timeout",
                "error": f"{PROVIDER} pool_status timed out waiting 3.0s for self.mu",
                "provider": PROVIDER,
                "warm_browsers": [],
                "max_browsers": self.max_browsers,
                "disk_free_mb": _tmp_free_mb(),
                "reserved_for_slack": sorted(self.reserved_accounts),
                "in_flight": {},
                "in_flight_count": 0,
                "channel_bindings": {},
                "cooldown_accounts": [],
                "unavailable_summary": {},
                "accounts": [],
            }
        try:
            self._sync_cooldowns_from_disk_locked()
            self._sync_bindings_from_disk_locked()
            warm = sorted(self.owners.keys())
            low_tier_snap = set(self.low_tier_accounts)
            bindings = {k: dict(v) for k, v in self.bindings.items()}
            in_flight_snap = {
                ch: {
                    "account": meta.get("account", self.in_flight.get(ch, "")),
                    "started_at": float(meta.get("started_at", 0.0) or 0.0),
                    "elapsed_sec": round(max(0.0, time.time() - float(meta.get("started_at", 0.0) or 0.0)), 1),
                    "concurrency": int(self.in_flight_counts.get(ch, 1) or 1),
                }
                for ch, meta in self.in_flight_meta.items()
            }
            for ch, acct in self.in_flight.items():
                if ch not in in_flight_snap:
                    in_flight_snap[ch] = {
                        "account": acct,
                        "started_at": 0.0,
                        "elapsed_sec": 0.0,
                        "concurrency": int(self.in_flight_counts.get(ch, 1) or 1),
                    }
            now_snap = time.time()
            for ch, job in self.channel_jobs.items():
                acct = str(job.get("account") or "")
                st_ts = float(job.get("started_at", 0.0) or 0.0)
                base = in_flight_snap.get(ch)
                if base:
                    base["job_id"] = job.get("job_id", "")
                    base["rounds_executed"] = int(job.get("rounds_executed", 0) or 0)
                    base["state"] = job.get("state", "running")
                    if not base.get("account") and acct:
                        base["account"] = acct
                else:
                    in_flight_snap[ch] = {
                        "account": acct,
                        "started_at": st_ts,
                        "elapsed_sec": round(max(0.0, now_snap - st_ts), 1) if st_ts else 0.0,
                        "concurrency": 1,
                        "job_id": job.get("job_id", ""),
                        "rounds_executed": int(job.get("rounds_executed", 0) or 0),
                        "state": job.get("state", "running"),
                    }
        finally:
            self.mu.release()
        for a in cfg.get("accounts", []):
            name = a.get("name", "")
            if not name:
                continue
            ok, reason = self._is_account_available(name, now_wall, cfg, st)
            acct_st = st.get("accounts", {}).get(name, {}) or {}
            raw_state = acct_st.get("state", "unknown")
            cd_active, cd = self._cooldown_active(name, now_wall, st)
            rows.append({
                "account": name,
                "email": a.get("email") or a.get("note") or "",
                "enabled": bool(a.get("enabled", True)),
                "available_for_mcp": ok,
                "reason": reason,
                "pool_state": raw_state,
                "cooldown_rem_min": max(0, int((float(cd.get("until", 0) or 0) - now_wall) / 60)) if cd_active else 0,
                "warm_in_mcp": name in warm,
                "low_tier_auto_only": name in low_tier_snap,
                "externally_locked": (name not in warm) and _is_externally_locked(name),
            })
        cooldown_accounts = [
            {
                "account": r["account"],
                "reason": r["reason"],
                "cooldown_rem_min": r["cooldown_rem_min"],
            }
            for r in rows
            if r["cooldown_rem_min"] > 0 or str(r["reason"]).startswith("bridge_cooldown:")
        ]
        unavailable_summary: dict[str, int] = {}
        for r in rows:
            if r["enabled"] and not r["available_for_mcp"]:
                unavailable_summary[r["reason"]] = unavailable_summary.get(r["reason"], 0) + 1
        return {
            "provider": PROVIDER,
            "warm_browsers": warm,
            "max_browsers": self.max_browsers,
            "disk_free_mb": _tmp_free_mb(),
            "reserved_for_slack": sorted(self.reserved_accounts),
            "in_flight": in_flight_snap,
            "in_flight_count": len(in_flight_snap),
            "channel_bindings": bindings,
            "cooldown_accounts": cooldown_accounts,
            "unavailable_summary": unavailable_summary,
            "accounts": rows,
        }

    def close_all(self) -> None:
        self._stop_reaper.set()
        with self.mu:
            owners = list(self.owners.values())
            self.owners.clear()
        for owner in owners:
            owner.stop(5.0)

    def sync_dsh_instructions_batch(
        self,
        *,
        accounts: list[str] | None = None,
        force: bool = False,
        limit: int = 0,
    ) -> dict[str, Any]:
        """Idempotently sync account-level DSH instructions across idle healthy accounts via owned drivers."""
        if PROVIDER not in ("gemini", "chatgpt"):
            return {"ok": True, "provider": PROVIDER, "status": "unsupported_provider", "results": {}}
        if accounts:
            targets = [str(a).strip() for a in accounts if str(a).strip()]
        else:
            snap = self.pool_status()
            targets = [row["account"] for row in snap.get("accounts", []) if row.get("available_for_mcp")]
        if limit and int(limit) > 0:
            targets = targets[: int(limit)]

        _shared_dir = str(REPO_ROOT / "bots" / "shared")
        if _shared_dir not in sys.path:
            sys.path.insert(0, _shared_dir)
        import dsh_account_instructions as _dai

        results: dict[str, Any] = {}
        summary: dict[str, int] = {}
        for acct in targets:
            pdir = BOT_DIR / "profiles" / acct
            if not force:
                skip, skip_rsn = _dai.should_skip_sync(pdir, force=False)
                if skip:
                    results[acct] = {"ok": skip_rsn == "cached_ok", "status": skip_rsn}
                    summary[skip_rsn] = summary.get(skip_rsn, 0) + 1
                    continue
            lock = self.acct_locks[acct]
            if not lock.acquire(blocking=False):
                results[acct] = {"ok": False, "status": "busy"}
                summary["busy"] = summary.get("busy", 0) + 1
                continue
            try:
                if acct in self._mock_drivers:
                    drv = self._mock_drivers[acct]
                    res = drv.ensure_dsh_instructions(force=force) if callable(getattr(drv, "ensure_dsh_instructions", None)) else {"ok": False, "status": "no_method"}
                else:
                    was_cached_none = _dai.read_sync_record(pdir) is None
                    owner = self._get_owner(acct)
                    def _run_sync(ow: _BrowserOwner) -> dict[str, Any]:
                        drv = ow.browser()
                        if was_cached_none and not force:
                            fresh_rec = _dai.read_sync_record(pdir)
                            if fresh_rec is not None:
                                return fresh_rec
                        fn = getattr(drv, "ensure_dsh_instructions", None)
                        if not callable(fn):
                            return {"ok": False, "status": "no_method"}
                        return fn(force=force)
                    res = owner.call(_run_sync, timeout=75.0)
                if isinstance(res, dict) and res.get("status") == "restricted_or_logged_out":
                    self.record_cooldown(acct, "logged_out", detail=str(res.get("url") or "restricted"), mins=360.0)
                results[acct] = res
                st_lbl = str((res or {}).get("status") or "unknown") if isinstance(res, dict) else "unknown"
                summary[st_lbl] = summary.get(st_lbl, 0) + 1
            except Exception as exc:  # noqa: BLE001
                results[acct] = {"ok": False, "status": "error", "error": f"{type(exc).__name__}: {exc}"}
                summary["error"] = summary.get("error", 0) + 1
            finally:
                lock.release()
        return {
            "ok": True,
            "provider": PROVIDER,
            "attempted": len(targets),
            "summary": summary,
            "results": results,
        }

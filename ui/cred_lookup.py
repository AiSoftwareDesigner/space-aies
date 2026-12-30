#!/usr/bin/env python3
"""Shared credential resolver, quick-line parser, TOTP generator, and bridge cooldown helper.

Kept strictly stdlib-only so standalone bot login scripts (bots/*) and UI backend (ui/pools_helper.py)
share one consistent credential lookup without duplicating parsing or leaking secrets to stdout.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import struct
import time
import urllib.parse
from pathlib import Path
from typing import Any

_DEFAULT_PROD_ROOT = Path("/home/ubuntu/ai-group-chat")
_JWT_RE = re.compile(r"^[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}$")
_BASE32_RE = re.compile(r"^[A-Z2-7=\s-]{12,128}$", re.I)
_PHONE_RE = re.compile(r"^\+?[0-9][0-9\s().-]{5,18}[0-9]$")

WEB_PROVIDER_STATE_DIR: dict[str, str] = {
    "chatgpt-web": "state",
    "gemini-web": "state-gemini",
    "deepseek-web": "state-deepseek",
    "google-web": "state-google",
}


def canonical_slug(local_part: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(local_part or "").lower())


def canonical_email(email: Any) -> tuple[str, str]:
    e = str(email or "").strip().lower()
    if not e:
        return "", ""
    if "@" not in e:
        slug = canonical_slug(e)
        return (f"{slug}@gmail.com", slug) if slug else ("", "")
    local, dom = e.split("@", 1)
    if dom in ("gmail.com", "googlemail.com"):
        clean_local = local.split("+", 1)[0].replace(".", "")
        slug = canonical_slug(clean_local)
        return f"{clean_local}@gmail.com", slug
    return e, canonical_slug(local)


def extract_totp_secret(raw: Any) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    if txt.lower().startswith("otpauth://"):
        parsed = urllib.parse.urlparse(txt)
        qs = urllib.parse.parse_qs(parsed.query)
        txt = str((qs.get("secret") or [""])[0]).strip()
    return re.sub(r"[\s-]+", "", txt).upper()


def compute_totp(secret_or_uri: Any, now: float | None = None, period: int = 30, digits: int = 6) -> str:
    """Return 6-digit RFC 6238 TOTP code or empty string when unavailable."""
    clean = extract_totp_secret(secret_or_uri)
    if not clean:
        return ""
    try:
        pad = "=" * ((8 - len(clean) % 8) % 8)
        key = base64.b32decode(clean + pad, casefold=True)
    except Exception:
        return ""
    ts = float(time.time() if now is None else now)
    counter = int(ts // period)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    off = digest[-1] & 0x0F
    num = (struct.unpack(">I", digest[off : off + 4])[0] & 0x7FFFFFFF) % (10**digits)
    return f"{num:0{digits}d}"


def _looks_like_totp_token(tok: str) -> bool:
    s = tok.strip()
    if s.lower().startswith("otpauth://"):
        return bool(extract_totp_secret(s))
    compact = re.sub(r"[\s-]+", "", s).upper()
    if len(compact) < 16 or "@" in compact:
        return False
    # Base32 secrets never contain 0, 1, 8, 9 (and usually no lowercase mixed punctuation unless spaced)
    if not re.fullmatch(r"[A-Z2-7=]+", compact):
        return False
    return bool(compute_totp(compact))


def _split_quick_fields(line: str) -> list[str]:
    for sep in ("----", "\t", "|", ",", ";"):
        if sep in line:
            parts = [p.strip() for p in line.split(sep)]
            parts = [p for p in parts if p != ""]
            if len(parts) >= 2:
                return parts
    # Fallback whitespace split only if it starts with an email
    ws = [p.strip() for p in line.split() if p.strip()]
    if len(ws) >= 2 and "@" in ws[0]:
        return ws
    return [line.strip()] if line.strip() else []


def parse_quick_account_line(raw: str) -> dict[str, str]:
    """Parse common multi-field account strings into structured credential fields.

    Supported formats (examples):
    - email----password
    - email----password----2fa_secret
    - email----email_password----site_password
    - email----password----2fa_secret----recovery_email----recovery_sms
    - email----WorkosCursorSessionToken(user_xxx::jwt)
    - email----sk-ant-... (or sk-... key)
    """
    text = str(raw or "").strip()
    if not text:
        return {}
    first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    if not first_line:
        return {}
    first_line = re.sub(r"^(?:account|账号)\s*[:：]\s*", "", first_line, flags=re.I)
    parts = _split_quick_fields(first_line)
    if not parts:
        return {}

    out: dict[str, str] = {}
    pw_candidates: list[str] = []

    for tok in parts:
        clean = tok.strip()
        if not clean:
            continue
        low = clean.lower()
        if "@" in clean and " " not in clean and not clean.lower().startswith("otpauth://"):
            if "email" not in out:
                out["email"] = clean
            elif "recovery_email" not in out:
                out["recovery_email"] = clean
            continue
        if "WorkosCursorSessionToken=" in clean or ("::eyJ" in clean and clean.startswith("user_")):
            val = clean.split("WorkosCursorSessionToken=", 1)[-1].strip().strip(";\"")
            out["session_token"] = val
            continue
        if _JWT_RE.match(clean):
            out["session_token"] = clean
            continue
        if clean.startswith(("sk-", "key_")) and len(clean) >= 16:
            out["api_key"] = clean
            continue
        if clean.startswith(("http://", "https://")) and "otpauth" not in low:
            out["base_url"] = clean
            continue
        if _looks_like_totp_token(clean):
            out["totp_secret"] = extract_totp_secret(clean)
            continue
        if _PHONE_RE.match(clean) and not clean.startswith("user_"):
            out["recovery_sms"] = clean
            continue
        pw_candidates.append(clean)

    # Heuristic assignment for passwords:
    # - 1 password -> main password (and email_password/cursor_password kept aligned when domain uses same box)
    # - 2+ passwords -> standard Cursor/batch ordering: [0]=email_password, [1]=service password (Google/Cursor/etc.)
    if len(pw_candidates) == 1:
        out["password"] = pw_candidates[0]
    elif len(pw_candidates) >= 2:
        out["email_password"] = pw_candidates[0]
        out["password"] = pw_candidates[1]
        out["cursor_password"] = pw_candidates[1]
        if len(pw_candidates) >= 3 and "note" not in out:
            out["note"] = " | ".join(pw_candidates[2:])

    return out


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return default


def _allow_home_vault_creds(root: Path) -> bool:
    if os.environ.get("UI_DISABLE_HOME_VAULT_CREDS") == "1":
        return False
    if os.environ.get("UI_ALLOW_HOME_VAULT_CREDS") == "1":
        return True
    try:
        return root.resolve() == _DEFAULT_PROD_ROOT.resolve()
    except Exception:
        return False


def _merge_entry(
    store: dict[str, dict[str, Any]],
    by_slug: dict[str, dict[str, Any]],
    *,
    email: str = "",
    raw_email: str = "",
    slot: str = "",
    data: dict[str, Any],
    mtime: float = 0.0,
) -> None:
    em = str(email or raw_email or data.get("email") or data.get("gmail") or "").strip()
    canon, slug = canonical_email(em)
    if not canon and slot:
        slug = canonical_slug(slot)
    keys = [k for k in (canon, em.lower(), slot.lower(), slug) if k]
    if not keys:
        return

    merged: dict[str, Any] = {}
    for k in keys:
        cur = store.get(k) or by_slug.get(k)
        if cur:
            merged.update(cur)

    field_aliases = {
        "password": ("password", "pwd", "gmail_password", "account_password", "new_password", "pass"),
        "password_alt": ("password_alt", "old_password"),
        "email_password": ("email_password", "mail_password", "outlook_password"),
        "cursor_password": ("cursor_password",),
        "app_password": ("app_password",),
        "imap_host": ("imap_host",),
        "imap_port": ("imap_port",),
        "totp_secret": ("totp_secret", "2fa_key", "2fa_secret", "totp", "2fa", "mfa_secret"),
        "totp_secret_old": ("totp_secret_old", "2fa_old"),
        "recovery_email": ("recovery_email", "recovery"),
        "recovery_sms": ("recovery_sms", "phone", "sms_phone"),
        "note": ("note", "source", "rotate_note"),
    }
    prev_mt = float(merged.get("_mtime") or -1.0)
    prefer_new = mtime >= prev_mt
    for dst, srcs in field_aliases.items():
        for src in srcs:
            val = data.get(src)
            if val is None:
                continue
            s = str(val).strip()
            if not s:
                continue
            if dst not in ("imap_port", "note") and (
                s.lower() in {"none", "null", "n/a", "na", "无", "空", "未设置", "未知", "tbd", "placeholder"}
                or all(ch in "-—–_*/?.·~|\u2014\u2013\u2015\u2212\ufe58" for ch in s)
            ):
                continue
            if dst in ("totp_secret", "totp_secret_old"):
                s = extract_totp_secret(s)
            if prefer_new or not merged.get(dst):
                merged[dst] = s
                break

    if raw_email or em:
        if prefer_new or not merged.get("raw_email"):
            merged["raw_email"] = raw_email or em
    if canon and (prefer_new or not merged.get("email")):
        merged["email"] = canon
    merged["_mtime"] = max(prev_mt, mtime)

    for k in (canon, em.lower(), slot.lower()):
        if k:
            store[k] = merged
    if slug:
        by_slug[slug] = merged


def load_credentials_for_account(
    root: Path,
    *,
    pool: str = "",
    acct: str = "",
    email: str = "",
) -> dict[str, Any]:
    """Lookup merged credentials from UI credential store, vault creds, and pool matrices."""
    root = Path(root)
    store: dict[str, dict[str, Any]] = {}
    by_slug: dict[str, dict[str, Any]] = {}

    sources: list[tuple[Path, float]] = []
    candidate_paths: list[Path] = [
        root / "workspace/NOTION_ACCOUNTS_MATRIX.json",
        root / "workspace/NOTION_ACCOUNTS_FOR_LEISHEN.json",
        root / "workspace/redeemed_accounts_raw.json",
        root / "bots/agy/skills/google-account-matrix/data/google_accounts_database.json",
        root / "bots/agy/state/pending_seed_credentials.json",
        root / "gmail/isolation/home/.gmail_batch_creds.json",
        root / "bots/chatgpt/data/accounts.json",
        root / "bots/email_login_cursor/data/inventory.json",
        root / "bots/email_login_cursor/data/accounts.txt",
    ]
    if _allow_home_vault_creds(root):
        home = Path.home()
        candidate_paths.extend([
            home / ".ai-account-vault/creds/gmail/isolation/home/.gmail_batch_creds.json",
            home / ".ai-account-vault/creds/agy/skills/google-account-matrix/data/google_accounts_database.json",
            home / ".ai-account-vault/creds/agy/state/pending_seed_credentials.json",
            home / ".ai-account-vault/creds/custom_accounts.json",
            home / "openab-scheme1/agy/skills/google-account-matrix/data/google_accounts_database.json",
            home / "openab-scheme1/agy/state/pending_seed_credentials.json",
            home / "softwares/antigravity-skills/platform-pool/credentials/accounts.json",
            home / "softwares/antigravity-skills/email_login_cursor/data/inventory.json",
            home / "softwares/antigravity-skills/email_login_cursor/data/accounts.txt",
        ])
    seen_paths: set[Path] = set()
    for p in candidate_paths:
        try:
            rp = p.resolve()
        except OSError:
            rp = p
        if rp in seen_paths or not p.is_file():
            continue
        seen_paths.add(rp)
        try:
            sources.append((p, p.stat().st_mtime))
        except OSError:
            pass

    ui_cred_path = root / "state/ui_credentials.json"
    if ui_cred_path.is_file():
        try:
            sources.append((ui_cred_path, ui_cred_path.stat().st_mtime + 10_000_000_000.0))
        except OSError:
            pass

    for path, mt in sources:
        if path.suffix.lower() == ".txt":
            try:
                lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
            except Exception:
                lines = []
            for ln in lines:
                s = ln.strip()
                if not s or s.startswith("#"):
                    continue
                parsed = parse_quick_account_line(s)
                if parsed and parsed.get("email"):
                    _merge_entry(store, by_slug, email=parsed["email"], data=parsed, mtime=mt)
            continue

        doc = _read_json(path)
        if isinstance(doc, list):
            for item in doc:
                if isinstance(item, dict):
                    if isinstance(item.get("accounts"), list):
                        for sub in item["accounts"]:
                            if isinstance(sub, dict):
                                _merge_entry(store, by_slug, data=sub, mtime=mt)
                    else:
                        _merge_entry(store, by_slug, data=item, mtime=mt)
        elif isinstance(doc, dict):
            # Support ui_credentials.json {"accounts": {canon_email: rec}}, matrix dicts, and inventory cards
            handled = False
            accts_node = doc.get("accounts")
            if isinstance(accts_node, list):
                handled = True
                for sub in accts_node:
                    if isinstance(sub, dict):
                        _merge_entry(store, by_slug, data=sub, mtime=mt)
            elif isinstance(accts_node, dict):
                handled = True
                for k, v in accts_node.items():
                    if isinstance(v, dict):
                        em = str(v.get("raw_email") or v.get("email") or (k if "@" in k else "")).strip()
                        _merge_entry(store, by_slug, email=em, slot="" if "@" in k else k, data=v, mtime=mt)
            for node_key in ("cards", "session_accounts"):
                extra_node = doc.get(node_key)
                if isinstance(extra_node, list):
                    handled = True
                    for item in extra_node:
                        if isinstance(item, dict):
                            if isinstance(item.get("accounts"), list):
                                for sub in item["accounts"]:
                                    if isinstance(sub, dict):
                                        _merge_entry(store, by_slug, data=sub, mtime=mt)
                            elif item.get("email") or item.get("gmail"):
                                _merge_entry(store, by_slug, data=item, mtime=mt)
                elif isinstance(extra_node, dict):
                    handled = True
                    for k, v in extra_node.items():
                        if isinstance(v, dict):
                            em = str(v.get("raw_email") or v.get("email") or (k if "@" in k else "")).strip()
                            _merge_entry(store, by_slug, email=em, slot="" if "@" in k else k, data=v, mtime=mt)
            if not handled:
                for k, v in doc.items():
                    if isinstance(v, dict) and k not in ("meta", "updated_at", "version", "title", "total_accounts", "saved_at", "platform", "api", "notes"):
                        em = str(v.get("raw_email") or v.get("email") or (k if "@" in k else "")).strip()
                        _merge_entry(store, by_slug, email=em, slot="" if "@" in k else k, data=v, mtime=mt)

    # Also infer email from bots/<pool>/config.json or profiles/<acct>.email when only acct is provided
    resolved_email = str(email or "").strip()
    if not resolved_email and pool and acct:
        cfg = _read_json(root / "bots" / pool / "config.json", {})
        if isinstance(cfg, dict):
            for a in cfg.get("accounts") or []:
                if isinstance(a, dict) and str(a.get("name") or "") == acct:
                    resolved_email = str(a.get("email") or "").strip()
                    break
        if not resolved_email:
            ep = root / "bots" / pool / "profiles" / f"{acct}.email"
            if ep.is_file():
                try:
                    resolved_email = ep.read_text(encoding="utf-8", errors="ignore").strip()
                except Exception:
                    pass

    canon, slug = canonical_email(resolved_email)
    for key in (canon, resolved_email.lower(), acct.lower(), slug):
        if key and key in store:
            res = dict(store[key])
            if resolved_email and not res.get("raw_email"):
                res["raw_email"] = resolved_email
            if canon and not res.get("email"):
                res["email"] = canon
            return res
    if slug and slug in by_slug:
        return dict(by_slug[slug])
    return {"email": canon or resolved_email, "raw_email": resolved_email}


def clear_web_bridge_cooldown(root: Path, pool: str, acct: str) -> bool:
    """Clear mcp-bridge cooldown entry for web pools after successful login/import."""
    state_sub = WEB_PROVIDER_STATE_DIR.get(pool)
    if not state_sub or not acct:
        return False
    cd_path = Path(root) / "mcp-bridge" / state_sub / "cooldowns.json"
    if not cd_path.is_file():
        return False
    try:
        cds = json.loads(cd_path.read_text(encoding="utf-8"))
        if isinstance(cds, dict) and acct in cds:
            cds.pop(acct, None)
            tmp = cd_path.with_suffix(f".tmp.{os.getpid()}")
            tmp.write_text(json.dumps(cds, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, cd_path)
            return True
    except Exception:
        pass
    return False

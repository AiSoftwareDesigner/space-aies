"""Read Mia's NORMAL Chrome (~/.config/google-chrome, never modified): which profile/Google account just
opened Gemini, and that profile's Google session cookies (decrypted with the "Chrome Safe Storage" key from
the GNOME keyring) as Playwright cookies, to seed geminiweb/profiles/<acct> without retyping a password.
Read-only: DB files are copied to a temp dir first."""
from __future__ import annotations

import hashlib, json, os, re, shutil, sqlite3, tempfile, time

CHROME = os.path.expanduser(os.environ.get("GEMINIWEB_CHROME_DIR", "~/.config/google-chrome"))
DOMAINS = ("google.com", "gemini.google.com", "accounts.google.com", "googleusercontent.com", "youtube.com")
EPOCH = 11644473600


def profiles() -> list[dict]:
    """[{dir, name, email}] of the user's Chrome profiles, last-used first."""
    try:
        ls = json.load(open(os.path.join(CHROME, "Local State")))
    except (OSError, ValueError):
        return []
    info = ls.get("profile", {}).get("info_cache", {})
    last = ls.get("profile", {}).get("last_used", "Default")
    out = [{"dir": d, "name": v.get("name", ""), "email": (v.get("user_name") or "").lower()}
           for d, v in info.items() if os.path.isfile(os.path.join(CHROME, d, "Cookies"))]
    return sorted(out, key=lambda p: p["dir"] != last)


def _copy(path):
    td = tempfile.mkdtemp(prefix="gwck-")
    dst = os.path.join(td, os.path.basename(path))
    shutil.copy2(path, dst)
    for ext in ("-journal", "-wal"):
        if os.path.exists(path + ext):
            shutil.copy2(path + ext, dst + ext)
    return td, dst


def recent_gemini(since: float) -> list[dict]:
    """Gemini visits in any Chrome profile after `since` (unix), newest first: {dir, authuser, url, at}."""
    out = []
    for p in profiles():
        h = os.path.join(CHROME, p["dir"], "History")
        if not os.path.isfile(h):
            continue
        td, db = _copy(h)
        try:
            rows = sqlite3.connect(db).execute(
                "select u.url, v.visit_time from visits v join urls u on u.id=v.url "
                "where u.url like 'https://gemini.google.com/%' and v.visit_time > ? order by v.visit_time desc limit 20",
                (int((since + EPOCH) * 1e6),)).fetchall()
        except sqlite3.Error:
            rows = []
        finally:
            shutil.rmtree(td, ignore_errors=True)
        for url, t in rows:
            m = re.search(r"gemini\.google\.com/u/(\d+)/", url)
            out.append({"dir": p["dir"], "email": p["email"], "authuser": int(m.group(1)) if m else 0,
                        "url": url, "at": t / 1e6 - EPOCH})
    return sorted(out, key=lambda r: -r["at"])


def _keys() -> list[bytes]:
    """Candidate AES keys: "Chrome Safe Storage" from the login keyring first, then the v10 default."""
    from Crypto.Protocol.KDF import PBKDF2
    os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{os.getuid()}/bus")
    pws = []
    try:
        import secretstorage
        bus = secretstorage.dbus_init()
        for col in secretstorage.get_all_collections(bus):
            if col.is_locked():
                continue
            for it in col.get_all_items():
                if it.get_label() == "Chrome Safe Storage":
                    pws.insert(0, it.get_secret())
    except Exception:
        pass
    return [PBKDF2(pw, b"saltysalt", 16, 1) for pw in pws + [b"peanuts"]]


def _dec(blob: bytes, keys: list, host: str, meta_v: int) -> str:
    from Crypto.Cipher import AES
    if blob[:3] not in (b"v10", b"v11"):
        return blob.decode("utf-8", "replace")
    for k in keys:
        raw = AES.new(k, AES.MODE_CBC, b" " * 16).decrypt(blob[3:])
        if not 1 <= raw[-1] <= 16:
            continue
        raw = raw[:-raw[-1]]
        if meta_v >= 24:
            if raw[:32] != hashlib.sha256(host.encode()).digest():
                continue
            raw = raw[32:]
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
    raise ValueError("cannot decrypt")


def google_cookies(profile_dir: str) -> list[dict]:
    """Playwright-format cookies for Google domains from one Chrome profile (a dir name under her Chrome,
    or an absolute path to a profile dir such as geminiweb/profiles/acct1/Default)."""
    td, db = _copy(os.path.join(profile_dir if os.path.isabs(profile_dir) else os.path.join(CHROME, profile_dir), "Cookies"))
    try:
        con = sqlite3.connect(db)
        try:
            meta_v = int(con.execute("select value from meta where key='version'").fetchone()[0])
        except Exception:
            meta_v = 0
        rows = con.execute("select host_key,name,value,encrypted_value,path,expires_utc,is_secure,is_httponly,samesite "
                           "from cookies").fetchall()
    finally:
        shutil.rmtree(td, ignore_errors=True)
    key, out, now = _keys(), [], time.time()
    for host, name, val, enc, path, exp, sec, http, ss in rows:
        if not any(host.lstrip(".") == d or host.endswith("." + d) for d in DOMAINS):
            continue
        try:
            v = val or _dec(enc, key, host, meta_v)
        except Exception:
            continue
        expires = exp / 1e6 - EPOCH if exp else -1
        if expires != -1 and expires < now:
            continue
        c = {"name": name, "value": v, "domain": host, "path": path or "/", "expires": expires,
             "httpOnly": bool(http), "secure": bool(sec),
             "sameSite": {0: "None", 1: "Lax", 2: "Strict"}.get(ss, "Lax")}
        if c["sameSite"] == "None" and not c["secure"]:
            c["sameSite"] = "Lax"
        out.append(c)
    return out

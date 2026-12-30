#!/usr/bin/env python3
"""Run agy's interactive first-run login for one isolated account inside a pty, shown live in
Mia's terminal, and help it along:
  * auto-picks "1. Google OAuth" on the "Select login method" menu,
  * agy runs with a fake xdg-open (it can't reach her desktop session from the isolated env);
    the URL it wants opened, or the URL parsed from its screen, is opened with the REAL xdg-open
    on her DISPLAY and printed in a clear banner,
  * stops agy as soon as the token / signed-in email shows up in the account's HOME.
Exit code 0 = logged in, 1 = aborted / not logged in.
usage: login_pty.py <acct>
"""
import os, pty, re, select, signal, struct, subprocess, sys, termios, time, tty, fcntl
import pool as P

ANSI = re.compile(r"\x1b\[[0-9;?<>=]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][A-Z0-9]|\x1b[=>]")
URL_RE = re.compile(r"https://accounts\.google\.com/o/oauth2/[^\s]*")


def valid(url: str) -> bool:
    """One value per OAuth parameter (a garbled screen scrape repeats them -> Google 'invalid_request')."""
    import urllib.parse as up
    if not url.startswith("https://accounts.google.com/o/oauth2/"):
        return False
    q = up.parse_qs(up.urlsplit(url).query)
    return bool(q.get("client_id")) and bool(q.get("state")) and all(len(v) == 1 for v in q.values())


def extract_url(screen: str) -> str:
    """Fallback only: agy hard-wraps the URL over several lines (and redraws). Last copy, validated."""
    t = re.sub(r"\x1b\]8;[^\x1b\x07]*(?:\x1b\\|\x07)", "", screen)
    t = ANSI.sub("", t)
    i = t.rfind("https://accounts.google.com/o/oauth2/")
    if i < 0:
        return ""
    end = t.find("\n\n", i)
    for stop in ("\r\n\n", "\n\n", "\r\n\r\n"):
        j = t.find(stop, i)
        if j >= 0:
            end = j if end < 0 else min(end, j)
    chunk = t[i:end if end > 0 else len(t)]
    url = re.match(r"[A-Za-z0-9%&=?/:._+~-]*", re.sub(r"\s+", "", chunk)).group(0)
    return url if valid(url) else ""


def force_chooser(url: str) -> str:
    """Chrome is already signed in to acct1's Google account; with only prompt=consent Google silently
    reuses it. Add select_account so the account chooser ("使用其他账号") always appears."""
    import urllib.parse as up
    parts = up.urlsplit(url)
    q = up.parse_qsl(parts.query, keep_blank_values=True)
    prompts = {v for k, v in q if k == "prompt" for v in v.split()} | {"select_account", "consent"}
    q = [(k, v) for k, v in q if k != "prompt"] + [("prompt", " ".join(sorted(prompts)))]
    return up.urlunsplit(parts._replace(query=up.urlencode(q, quote_via=up.quote, safe=":/")))


def chrome_code(state: str) -> str:
    """No-terminal fallback: Google redirects to antigravity.google/oauth-callback?state=<ours>&code=...;
    read ONLY that callback URL (matched by our random state) from Chrome's local history."""
    import glob, shutil, sqlite3, tempfile, urllib.parse as up
    if not state:
        return ""
    base = os.path.join(P.REAL_HOME, ".config")
    for hist in glob.glob(os.path.join(base, "google-chrome*", "*", "History")) + \
            glob.glob(os.path.join(base, "chromium", "*", "History")):
        try:
            with tempfile.TemporaryDirectory() as td:
                cp = os.path.join(td, "h"); shutil.copy(hist, cp)
                con = sqlite3.connect(cp)
                # Only a callback from this attempt. A reused OAuth state still matches
                # the previous login's code, and submitting that code gets invalid_grant.
                cutoff = int((time.time() + 11644473600 - 90) * 1_000_000)
                rows = con.execute("SELECT url FROM urls WHERE url LIKE 'https://antigravity.google/oauth-callback%' "
                                   "AND url LIKE ? AND last_visit_time > ? ORDER BY last_visit_time DESC LIMIT 5",
                                   (f"%state={state}%", cutoff)).fetchall()
                con.close()
        except Exception:
            continue
        for (u,) in rows:
            q = up.parse_qs(up.urlsplit(u).query)
            if q.get("state") == [state] and q.get("code"):
                return q["code"][0]
    return ""


def open_real(url: str):
    if os.environ.get("AGY_NO_BROWSER") == "1":
        return False
    url = force_chooser(url)
    env = dict(os.environ)          # the wrapper keeps Mia's real session env (DISPLAY, D-Bus)
    try:
        subprocess.Popen(["xdg-open", url], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        return True
    except OSError:
        return False


def banner(out, url, opened):
    msg = ("\r\n\x1b[1;42;30m 已在浏览器打开谷歌登录页 \x1b[0m" if opened else "\r\n\x1b[1;43;30m 请手动打开下面的登录链接 \x1b[0m")
    msg += ("\r\n如果浏览器没弹出来，复制这个链接到浏览器打开：\r\n\x1b[4m" + force_chooser(url) + "\x1b[0m\r\n"
            "\x1b[1m1) 在「选择账号」页点【使用其他账号】（或选要新增的那个号），不要选已有的号；\r\n"
            "2) 允许授权。通常这里会自动继续，什么都不用做；\r\n"
            "3) 如果网页停在一串授权码、这里过了半分钟还没动：点 Copy to Clipboard，回到这个窗口 Ctrl+Shift+V 粘贴并按回车。\x1b[0m\r\n\r\n")
    os.write(out, msg.encode())


def child_env(acct: str, home: str, fakebin: str) -> dict:
    env = P.env_for(acct, os.environ.copy())
    env["PATH"] = fakebin + ":" + env.get("PATH", "")
    env["BROWSER"] = os.path.join(fakebin, "xdg-open")
    return env


def make_fakebin(home: str) -> tuple[str, str]:
    fakebin = os.path.join(home, ".agy-login-bin")
    os.makedirs(fakebin, exist_ok=True)
    urlf = os.path.join(fakebin, "url.txt")
    script = f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{urlf}"\n'
    for n in ("xdg-open", "sensible-browser", "x-www-browser", "gnome-open", "www-browser"):
        p = os.path.join(fakebin, n)
        with open(p, "w") as f:
            f.write(script)
        os.chmod(p, 0o755)
    for f in (urlf, os.path.join(fakebin, "login-url.txt")):
        try:
            os.remove(f)
        except FileNotFoundError:
            pass
    return fakebin, urlf


def logged_in(acct, t0=0.0) -> bool:
    c = P.load_config()
    acc = P.account(c, acct) or {}
    if acc.get("mode") == "system":
        return bool(P.token_files(acct) or P.detect_email(acct))
    tokens = P.token_files(acct)
    if not tokens:
        return False
    if t0:
        return any(os.path.getmtime(t) >= t0 - 2 for t in tokens)
    return True


def main():
    acct = sys.argv[1]
    start_t = time.time()
    home = P.prepare_home(acct)
    fakebin, urlf = make_fakebin(home)
    env = child_env(acct, home, fakebin)
    agy = os.path.join(P.REAL_HOME, ".local", "bin", "agy")
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(home)
        os.execve(agy, ["agy"], env)
    stdin, stdout = sys.stdin.fileno(), sys.stdout.fileno()
    interactive = os.isatty(stdin)

    def resize(*_):
        try:
            sz = fcntl.ioctl(stdout, termios.TIOCGWINSZ, b"\0" * 8)
        except OSError:
            sz = struct.pack("HHHH", 40, 120, 0, 0)
        fcntl.ioctl(fd, termios.TIOCSWINSZ, sz)
    resize()
    signal.signal(signal.SIGWINCH, resize)
    old = termios.tcgetattr(stdin) if interactive else None
    if interactive:
        tty.setraw(stdin)
    screen, picked, opened_url, ok_at, rc = "", False, "", 0.0, 1
    seen_at, banner_due, opened_ok = 0.0, 0.0, False
    code_sent, last_code_try = False, 0.0
    deadline = time.time() + float(os.environ.get("AGY_LOGIN_TIMEOUT", "0") or 0)
    try:
        while True:
            fds = [fd] + ([stdin] if interactive else [])
            r, _, _ = select.select(fds, [], [], 0.3)
            if fd in r:
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    data = b""
                if not data:
                    break
                os.write(stdout, data)
                screen = (screen + data.decode(errors="replace"))[-20000:]
                if b"\x1b[6n" in data and not interactive:
                    os.write(fd, b"\x1b[1;1R")
                plain = ANSI.sub("", screen)
                if not picked and "Select login method" in plain and "Google OAuth" in plain:
                    picked = True
                    time.sleep(0.3)
                    os.write(fd, b"\r")       # 1. Google OAuth is the highlighted default
                if not opened_url and "accounts.google.com" in plain:
                    seen_at = seen_at or time.time()
            if stdin in r:
                d = os.read(stdin, 1024)
                if not d:
                    break
                os.write(fd, d)
            if not opened_url and os.path.exists(urlf):
                u = next((x for x in open(urlf).read().split() if valid(x)), "")
                if u:
                    opened_url, opened_ok, banner_due = u, open_real(u), time.time() + 1.5
            if not opened_url and seen_at and time.time() - seen_at > 4:
                u = extract_url(screen)
                if u:
                    opened_url, opened_ok, banner_due = u, open_real(u), time.time() + 1.5
            if opened_url and not os.path.exists(os.path.join(fakebin, "login-url.txt")):
                with open(os.path.join(fakebin, "login-url.txt"), "w") as f:
                    f.write(force_chooser(opened_url) + "\n")
            if banner_due and time.time() >= banner_due:   # after agy's screen settled, so it stays visible
                banner_due = 0
                banner(stdout, opened_url, opened_ok)
            if opened_url and not code_sent and time.time() - last_code_try > 3:
                last_code_try = time.time()
                import urllib.parse as up
                st = (up.parse_qs(up.urlsplit(opened_url).query).get("state") or [""])[0]
                code = chrome_code(st)
                cf = os.path.join(fakebin, "code.txt")   # remote fallback: code pasted from another computer
                if not code and os.path.exists(cf):
                    code = open(cf).read().strip()
                    try:
                        os.remove(cf)
                    except OSError:
                        pass
                if code and not logged_in(acct, start_t):
                    code_sent = True
                    os.write(stdout, "\r\n[已从浏览器回调页取得授权码，自动提交]\r\n".encode())
                    os.write(fd, code.encode()); time.sleep(0.3); os.write(fd, b"\r")
            if logged_in(acct, start_t):
                ok_at = ok_at or time.time()
                if time.time() - ok_at > 3:      # let agy finish writing the token
                    rc = 0
                    break
            if deadline > time.time() - 1e9 and os.environ.get("AGY_LOGIN_TIMEOUT") and time.time() > deadline:
                os.write(stdout, b"\r\n[timeout]\r\n"); break
            pid_done, _ = os.waitpid(pid, os.WNOHANG)
            if pid_done:
                break
    finally:
        try:
            os.kill(pid, signal.SIGTERM); time.sleep(0.5); os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass
        if interactive:
            termios.tcsetattr(stdin, termios.TCSADRAIN, old)
        os.write(stdout, b"\x1b[?1049l\x1b[?25h\x1b[<u\x1b[>4;0m\r\n")
    sys.exit(0 if (rc == 0 or logged_in(acct, start_t)) else 1)


if __name__ == "__main__":
    main()

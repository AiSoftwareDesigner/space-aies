"""Regression tests for chatgpt-web automated credential + 2FA login engine."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

import pyotp

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import login_google  # noqa: E402
import web  # noqa: E402


def test_compute_totp_matches_pyotp():
    secret = "JBSW Y3DP EHPK 3PXP"
    ts = 1796980000.0
    expected = pyotp.TOTP("JBSWY3DPEHPK3PXP").at(int(ts))
    assert login_google.compute_totp(secret, now=ts) == expected
    assert login_google.compute_totp("") == ""
    assert login_google.compute_totp("not_valid_base32!!!") == ""


def test_resolve_credentials_acct13_and_outlook_has_no_missing():
    creds13 = login_google.resolve_credentials("acct13", "demopro04@gmail.com")
    assert creds13["email"] == "demopro04@gmail.com"
    assert creds13["password"]
    assert len(login_google.compute_totp(creds13["totp_secret"])) == 6
    assert creds13["recovery_email"]

    creds21 = login_google.resolve_credentials("acct21")
    assert creds21["email"] == "demo.out01@outlook.com"
    assert creds21["password"]


def test_build_launch_kwargs_prefers_system_chrome_never_missing_headless_shell():
    kw = login_google._build_launch_kwargs("acct13", "/tmp/p_acct13", headful=False, env={"DISPLAY": ":142"})
    assert kw["executable_path"] == web.chrome_path()
    assert kw["headless"] is False
    assert kw["proxy"]["server"] == login_google.PROXY


class _FakeLoc:
    def __init__(self, page, selector: str):
        self._page = page
        self._sel = selector

    @property
    def first(self):
        return self

    def count(self) -> int:
        return 1 if self._page._matches(self._sel) else 0

    def is_visible(self) -> bool:
        return self._page._matches(self._sel)

    def wait_for(self, state="visible", timeout=1000):
        if not self._page._matches(self._sel):
            raise TimeoutError(self._sel)

    def click(self, **_kw):
        self._page._on_click(self._sel)

    def fill(self, val: str):
        self._page._typed[self._sel] = val

    def type(self, val: str, delay=0):
        self._page._typed[self._sel] = val

    def press(self, key: str):
        self._page._on_submit(self._sel, key)


class _FakeLoginPage:
    def __init__(self, flow: str):
        self.flow = flow
        self.url = "https://chatgpt.com/auth/login"
        self.step = "landing"
        self.body = "Log in"
        self._typed: dict[str, str] = {}
        self.submitted_values: list[tuple[str, str]] = []
        self._me = {"id": "user-123", "email": "demopro04@gmail.com"}

    def goto(self, url: str, **_kw):
        self.url = url
        if self.flow == "google_full":
            self.step = "chatgpt_login"
            self.body = "Welcome back. Continue with Google"
        elif self.flow == "outlook_email_otp":
            self.step = "openai_email"
            self.body = "Enter your email"
        elif self.flow == "google_qr":
            self.step = "google_qr"
            self.url = "https://accounts.google.com/signin/rejected"
            self.body = "扫描二维码验证 https://g.co/verify/TEST123"
        elif self.flow == "cf_wall":
            self.step = "cf_wall"
            self.body = "Verify you are human"

    def wait_for_timeout(self, _ms: int):
        pass

    def locator(self, selector: str):
        return _FakeLoc(self, selector)

    def inner_text(self, _sel: str) -> str:
        return self.body

    def screenshot(self, **_kw):
        pass

    def title(self) -> str:
        return "Just a moment..." if self.step == "cf_wall" else "ChatGPT"

    def evaluate(self, js: str, _arg=None):
        if "COLLECT" in str(js).upper() or "chromeSel" in str(js):
            return {
                "url": self.url,
                "body": self.body,
                "outer_body": self.body,
                "banner": "",
                "signin": self.step != "done",
                "pagerr": False,
                "switched": False,
                "limit": False,
                "count": 0,
            }
        return self._me if self.step == "done" else None

    @property
    def keyboard(self):
        return self

    def press(self, key: str):
        pass

    def is_closed(self):
        return False

    def _matches(self, sel: str) -> bool:
        if self.step == "done" and "prompt-textarea" in sel:
            return True
        if self.step == "chatgpt_login" and "Google" in sel:
            return True
        if self.step == "google_email" and "identifier" in sel:
            return True
        if self.step == "google_pwd" and ("data-email" in sel or "data-identifier" in sel):
            return True  # Email header pill is always visible on /v3/signin/challenge/pwd!
        if self.step == "google_pwd" and "Passwd" in sel:
            return True
        if self.step == "google_choose" and ("身份验证器" in sel or "Authenticator" in sel):
            return True
        if self.step == "google_totp" and "totpPin" in sel:
            return True
        if self.step == "openai_email" and "username" in sel:
            return True
        if self.step == "openai_pwd" and "input" in sel and "password" in sel:
            return True
        if self.step == "openai_otp" and 'name="code"' in sel:
            return True
        if self.step in ("google_email", "google_pwd", "google_totp", "openai_email", "openai_pwd", "openai_otp") and "submit" in sel:
            return False  # Force keyboard Enter via _on_submit
        return False

    def _on_click(self, sel: str):
        if self.step == "chatgpt_login" and "Google" in sel:
            self.url = "https://accounts.google.com/v3/signin/identifier"
            self.step = "google_email"
            self.body = "Sign in to Google Protected by reCAPTCHA"  # Must NOT false-trigger captcha!
        elif self.step == "google_choose":
            self.step = "google_totp"
            self.url = "https://accounts.google.com/v3/signin/challenge/totp"
            self.body = "Enter 6-digit code from Authenticator"

    def _on_submit(self, sel: str, _key: str):
        val = self._typed.get(sel, "")
        self.submitted_values.append((self.step, val))
        if self.step == "google_email":
            self.step = "google_pwd"
            self.url = "https://accounts.google.com/v3/signin/challenge/pwd"
        elif self.step == "google_pwd":
            self.step = "google_choose"
            self.url = "https://accounts.google.com/v3/signin/challenge/selection"
            self.body = "Choose a way to sign in 身份验证器"
        elif self.step == "google_totp":
            self.step = "done"
            self.body = "今天有什么安排？"
            self.url = "https://chatgpt.com/"
        elif self.step == "openai_email":
            self.step = "openai_pwd"
            self.url = "https://auth.openai.com/log-in/password"
        elif self.step == "openai_pwd":
            self.step = "openai_otp"
            self.url = "https://auth.openai.com/email-verification"
            self.body = "Check your inbox. We emailed a verification code to z@outlook.com"
        elif self.step == "openai_otp":
            self.step = "done"
            self.body = "今天有什么安排？"
            self._me = {"id": "user-outlook", "email": "z@outlook.com"}
            self.url = "https://chatgpt.com/"


def test_run_login_steps_google_oauth_password_and_totp():
    page = _FakeLoginPage("google_full")
    creds = {
        "email": "demopro04@gmail.com",
        "canonical_email": "demopro04@gmail.com",
        "password": "secret-pw",
        "password_alt": "",
        "totp_secret": "JBSWY3DPEHPK3PXP",
        "totp_secret_old": "",
        "recovery_email": "",
        "sources": [],
    }
    ok, rc = login_google._run_login_steps(page, "acct13", creds, max_wait=20, wait_manual=False)
    assert ok is True and rc == 0
    steps = [s for s, _ in page.submitted_values]
    assert steps == ["google_email", "google_pwd", "google_totp"]
    assert page.submitted_values[1][1] == "secret-pw"
    assert len(page.submitted_values[2][1]) == 6


def test_run_login_steps_outlook_password_and_email_otp():
    page = _FakeLoginPage("outlook_email_otp")
    creds = {
        "email": "z@outlook.com",
        "canonical_email": "z@outlook.com",
        "password": "out-pw",
        "password_alt": "",
        "totp_secret": "",
        "totp_secret_old": "",
        "recovery_email": "",
        "sources": [],
    }
    with mock.patch.object(login_google, "_fetch_email_otp", return_value=("654321", "via=ms_graph")):
        ok, rc = login_google._run_login_steps(page, "acct21", creds, max_wait=20, wait_manual=False)
    assert ok is True and rc == 0
    assert page.submitted_values == [
        ("openai_email", "z@outlook.com"),
        ("openai_pwd", "out-pw"),
        ("openai_otp", "654321"),
    ]


def test_run_login_steps_detects_qr_and_cf(capsys):
    creds = {
        "email": "x@gmail.com",
        "canonical_email": "x@gmail.com",
        "password": "p",
        "password_alt": "",
        "totp_secret": "",
        "totp_secret_old": "",
        "recovery_email": "",
        "sources": [],
    }
    p_qr = _FakeLoginPage("google_qr")
    ok_qr, rc_qr = login_google._run_login_steps(p_qr, "acct1", creds, max_wait=5, wait_manual=False)
    assert ok_qr is False and rc_qr == 2
    out_qr = capsys.readouterr().out
    assert "g.co/verify/TEST123" in out_qr

    p_cf = _FakeLoginPage("cf_wall")
    ok_cf, rc_cf = login_google._run_login_steps(p_cf, "acct1", creds, max_wait=5, wait_manual=False)
    assert ok_cf is False and rc_cf == 1
    out_cf = capsys.readouterr().out
    assert "Cloudflare" in out_cf
    assert "needs_human_verification" in out_cf

def test_verify_chatgpt_me_rejects_logged_out_guest_with_ua_id():
    page = _FakeLoginPage("google_full")
    page.url = "https://chatgpt.com/"
    page.body = "登录会话已过期\n请重新登录以继续\n登录"
    page._me = {"id": "ua-320d0a78-ef89-44e1-bee5-b7ed494a4a70", "email": ""}
    # Logged-out shell must NEVER pass _verify_chatgpt_me even if /backend-api/me returns 200 with ua- ID.
    assert login_google._verify_chatgpt_me(page, "demopro05@gmail.com", wait_sec=1.0) is None

def test_parse_openai_auth_error_fast_fail(capsys):
    url = (
        "https://auth.openai.com/error?payload="
        "eyJlcnJvckNvZGUiOiAiYWNjb3VudF9kZWFjdGl2YXRlZCIsICJraW5kIjogIkFjY291bnREZWFjdGl2YXRlZCJ9"
    )
    assert login_google._parse_openai_auth_error(url) == "account_deactivated"
    p = _FakeLoginPage("google_full")
    p.goto = lambda *_a, **_kw: setattr(p, "url", url)
    ok, rc = login_google._run_login_steps(p, "acct11", {
        "email": "a@gmail.com", "canonical_email": "a@gmail.com",
        "password": "p", "password_alt": "", "totp_secret": "", "totp_secret_old": "",
        "recovery_email": "", "sources": [],
    }, max_wait=30, wait_manual=False)
    assert ok is False and rc == 1
    assert "account_deactivated" in capsys.readouterr().out

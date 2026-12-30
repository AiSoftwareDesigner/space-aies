#!/usr/bin/env python3
"""Regression: Wayfern packed argv[0] must be recognized by gemini Donut admission."""
from __future__ import annotations

import os
import sys

sys.path.insert(0, "/home/ubuntu/ai-group-chat/geminiweb")
import donut_runtime as dr  # noqa: E402


PACKED = [
    "/home/ubuntu/.local/share/DonutBrowser/binaries/wayfern/156.0.8078.81/chrome "
    "--no-sandbox --disable-dev-shm-usage --ozone-platform=x11 "
    "--remote-debugging-port=9613 --remote-debugging-address=127.0.0.1 "
    "--remote-allow-origins=* "
    "--user-data-dir=/home/ubuntu/ai-group-chat/geminiweb/geminiweb_donut_profiles/acct13/profile "
    "--no-first-run --wayfern-profile-label=geminiweb-acct13 "
    "https://gemini.google.com/"
]

CHILD = [
    "/home/ubuntu/.local/share/DonutBrowser/binaries/wayfern/156.0.8078.81/chrome "
    "--type=renderer --user-data-dir=/home/ubuntu/ai-group-chat/geminiweb/geminiweb_donut_profiles/acct13/profile "
    "--remote-debugging-port=9613"
]


def test_normalize_packed_argv0():
    norm = dr._normalize_cmdline(PACKED)
    assert norm[0].endswith("/chrome")
    assert os.path.basename(norm[0]) == "chrome"
    assert dr._is_wayfern_chrome(norm)
    assert dr._arg(PACKED, "--remote-debugging-port") == "9613"
    assert dr._arg(PACKED, "--user-data-dir").endswith("/acct13/profile")
    assert dr._is_keep(PACKED, "acct13")
    assert dr._is_product(PACKED)
    assert not dr._is_keep(PACKED, "acct4")


def test_child_has_type_flag_after_normalize():
    norm = dr._normalize_cmdline(CHILD)
    assert any(a.startswith("--type=") for a in norm)


def test_normal_split_argv_still_works():
    args = [
        "/home/ubuntu/.local/share/DonutBrowser/binaries/wayfern/156.0.8078.81/chrome",
        "--user-data-dir=/home/ubuntu/ai-group-chat/geminiweb/geminiweb_donut_profiles/acct4/profile",
        "--wayfern-profile-label=geminiweb-acct4",
        "--remote-debugging-port=9604",
    ]
    assert dr._is_wayfern_chrome(args)
    assert dr._is_keep(args, "acct4")
    assert dr._arg(args, "--remote-debugging-port") == "9604"


if __name__ == "__main__":
    test_normalize_packed_argv0()
    test_child_has_type_flag_after_normalize()
    test_normal_split_argv_still_works()
    print("PASS test_donut_cmdline_normalize")

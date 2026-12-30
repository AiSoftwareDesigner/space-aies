#!/usr/bin/env python3
from __future__ import annotations
import sys
from pathlib import Path

DIR = Path(__file__).resolve().parent
SHARED = DIR.parents[1] / "bots" / "shared"
if str(SHARED) not in sys.path:
    sys.path.insert(0, str(SHARED))

import free_platform_sso as fps  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(fps.run_auto_login_cli('aistudio', DIR))

#!/usr/bin/env python3
"""Read-only: open chatgpt.com Security for one slot and report whether the authenticator switch is on.

Usage: mfa_check_one.py <slot> <port>
"""
import json, os, signal, sys, time, urllib.request
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mfa_rotate_one as mr
rw = mr.rw

slot, port = sys.argv[1], int(sys.argv[2])
acc = rw.load_rot()["accounts"][slot]
proc = rw.launch(slot, port)
state = "unknown"
try:
    for _ in range(75):
        try:
            if any(t.get("type") == "page" and t.get("webSocketDebuggerUrl")
                   for t in json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2))):
                break
        except Exception:
            pass
        time.sleep(0.4)
    cdp = rw.Cdp(port, Path(f"/tmp/mfa_check/{slot}"))
    cdp.call("Emulation.setDeviceMetricsOverride", {"width": 1400, "height": 900, "deviceScaleFactor": 1, "mobile": False})
    time.sleep(6)
    bid = mr.ensure_security_page(cdp, acc)
    state = "no_switch" if not bid else ("mfa_on" if mr.switch_checked(cdp, bid) else "mfa_off")
finally:
    print("MFA_STATE", slot, state, flush=True)
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except Exception:
        pass

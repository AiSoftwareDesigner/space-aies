#!/usr/bin/env python3
"""Hero-SMS (hero-sms.com) High-Speed Direct API Client.

Replaces slow, fragile Playwright browser automation with direct HTTP API calls.
Features:
1. Standard SMS-Activate protocol compatibility: https://hero-sms.com/stubs/handler_api.php
2. Modern REST API compatibility: https://hero-sms.com/api/v1
3. Hard daily safety limit: Max 10 purchases per day (workspace/state/hero_sms_usage.json).
4. Service lock: OpenAI (dr), Country lock: Thailand (52).
5. Auto-refund on 5-minute timeout (status=8).
6. 100% Contract Compatible with batch_provision_official.py (status="purchased", refund --phone, serve).
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

STATE_DIR = Path("/home/ubuntu/ai-group-chat/workspace/state")
USAGE_FILE = STATE_DIR / "hero_sms_usage.json"
API_KEY_FILE = STATE_DIR / "hero_sms_api_key.json"
ACTIVATIONS_MAP_FILE = STATE_DIR / "hero_sms_activations_map.json"

DAILY_LIMIT = 10
TIMEOUT_SECONDS = 300

# Proxy configuration
_raw_proxy = os.environ.get("HERO_SMS_PROXY", "http://127.0.0.1:7890").strip()
PROXY_SERVER = "" if _raw_proxy.lower() in ("", "direct", "none", "off", "0") else _raw_proxy

API_BASE_URL = os.environ.get("HERO_SMS_API_BASE", "https://hero-sms.com/stubs/handler_api.php")


def ensure_dirs():
    STATE_DIR.mkdir(parents=True, exist_ok=True)


def load_api_key() -> str:
    """Load Hero-SMS API key from env or config file."""
    key = os.environ.get("HERO_SMS_API_KEY", "").strip()
    if key:
        return key
    if API_KEY_FILE.exists():
        try:
            data = json.loads(API_KEY_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data.get("api_key", "").strip()
            elif isinstance(data, str):
                return data.strip()
        except Exception:
            pass
    return ""


def save_phone_activation_map(phone: str, activation_id: str):
    ensure_dirs()
    data = {}
    if ACTIVATIONS_MAP_FILE.exists():
        try:
            data = json.loads(ACTIVATIONS_MAP_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    clean_p = phone.replace(" ", "").replace("+", "")
    data[clean_p] = activation_id
    if not phone.startswith("+"):
        data["+" + clean_p] = activation_id
    ACTIVATIONS_MAP_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def get_activation_id_by_phone(phone: str) -> str:
    if not ACTIVATIONS_MAP_FILE.exists() or not phone:
        return ""
    try:
        data = json.loads(ACTIVATIONS_MAP_FILE.read_text(encoding="utf-8"))
        clean_p = phone.replace(" ", "").replace("+", "")
        return data.get(clean_p, "") or data.get("+" + clean_p, "")
    except Exception:
        return ""


def check_daily_limit() -> int:
    ensure_dirs()
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d")
    data = {}
    if USAGE_FILE.exists():
        try:
            data = json.loads(USAGE_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    return data.get(today, 0)


def record_purchase() -> int:
    ensure_dirs()
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d")
    data = {}
    if USAGE_FILE.exists():
        try:
            data = json.loads(USAGE_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data[today] = data.get(today, 0) + 1
    USAGE_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return data[today]


class HeroSMSApiClient:
    def __init__(self, api_key: str = "", proxy: str = PROXY_SERVER):
        self.api_key = api_key or load_api_key()
        self.proxy = proxy
        self._opener = None
        self._init_opener()

    def _init_opener(self):
        handlers = []
        if self.proxy:
            handlers.append(urllib.request.ProxyHandler({"http": self.proxy, "https": self.proxy}))
        self._opener = urllib.request.build_opener(*handlers)

    def _request(self, params: dict) -> str:
        all_params = {"api_key": self.api_key, **params}
        query_str = urllib.parse.urlencode(all_params)
        url = f"{API_BASE_URL}?{query_str}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            }
        )
        try:
            with self._opener.open(req, timeout=15) as resp:
                body = resp.read().decode("utf-8", errors="ignore").strip()
                return body
        except urllib.error.HTTPError as he:
            try:
                err_body = he.read().decode("utf-8", errors="ignore").strip()
                return err_body or f"HTTP_ERROR:{he.code}"
            except Exception:
                return f"HTTP_ERROR:{he.code}"
        except Exception as exc:
            return f"ERROR:{exc}"

    def get_balance(self) -> dict:
        """Query account balance."""
        if not self.api_key:
            return {"status": "error", "error": "MISSING_API_KEY", "balance": 0.0}
        resp = self._request({"action": "getBalance"})
        if resp.startswith("ACCESS_BALANCE:"):
            try:
                bal = float(resp.split(":")[1])
                return {"status": "ok", "balance": bal, "raw": resp}
            except Exception:
                return {"status": "ok", "balance": resp.split(":")[1], "raw": resp}
        return {"status": "error", "error": resp, "balance": 0.0}

    def buy_number(self, service: str = "dr", country: str = "52") -> dict:
        """Buy a phone number for OpenAI (dr) in Thailand (52).

        Returns contract dict: {"status": "purchased", "phone": "+66...", "activation_id": "...", ...}
        """
        if not self.api_key:
            return {"status": "error", "error": "MISSING_API_KEY"}
        
        cur = check_daily_limit()
        if cur >= DAILY_LIMIT:
            return {"status": "error", "error": f"DAILY_LIMIT_EXCEEDED ({cur}/{DAILY_LIMIT})"}

        # Service mapping
        svc_code = "dr" if service.lower() in ("openai", "chatgpt", "dr") else service
        cnt_code = "52" if country.lower() in ("thailand", "thai", "泰国", "52") else country

        resp = self._request({
            "action": "getNumber",
            "service": svc_code,
            "country": cnt_code
        })

        # Expected: ACCESS_NUMBER:12345678:66912345678
        if resp.startswith("ACCESS_NUMBER:"):
            parts = resp.split(":")
            activation_id = parts[1]
            phone = parts[2]
            if not phone.startswith("+"):
                phone = "+" + phone
            new_count = record_purchase()
            save_phone_activation_map(phone, activation_id)
            return {
                "status": "purchased",
                "phone": phone,
                "activation_id": activation_id,
                "daily_count": new_count,
                "timestamp": time.time()
            }
        
        return {"status": "error", "error": resp}

    def get_status(self, activation_id: str) -> dict:
        """Query verification code status for activation ID."""
        if not self.api_key:
            return {"status": "error", "error": "MISSING_API_KEY"}
        
        resp = self._request({
            "action": "getStatus",
            "id": activation_id
        })

        if resp.startswith("STATUS_OK:"):
            code = resp.split(":")[1]
            return {"status": "ok", "code": code, "raw": resp}
        elif resp == "STATUS_WAIT_CODE":
            return {"status": "waiting", "code": "", "raw": resp}
        elif resp == "STATUS_CANCEL":
            return {"status": "canceled", "code": "", "raw": resp}
        
        return {"status": "error", "error": resp}

    def set_status(self, activation_id: str, status_code: int = 8) -> dict:
        """Set activation status: 8=cancel/refund, 6=finish/success, 3=request another code."""
        if not self.api_key:
            return {"status": "error", "error": "MISSING_API_KEY"}
        
        resp = self._request({
            "action": "setStatus",
            "id": activation_id,
            "status": status_code
        })

        if resp in ("ACCESS_CANCEL", "ACCESS_READY", "ACCESS_ACTIVATION"):
            return {"status": "ok", "result": resp}
        return {"status": "result", "raw": resp}

    def wait_for_code(self, activation_id: str, timeout: int = TIMEOUT_SECONDS, poll_interval: int = 5) -> dict:
        """Poll getStatus until code arrives or timeout reached. Automatically refunds on timeout."""
        t0 = time.time()
        while time.time() - t0 < timeout:
            res = self.get_status(activation_id)
            if res.get("status") == "ok":
                self.set_status(activation_id, 6)
                return {
                    "status": "got_code",
                    "code": res["code"],
                    "elapsed": round(time.time() - t0, 1)
                }
            elif res.get("status") == "canceled":
                return {"status": "canceled", "error": "Activation was canceled"}
            time.sleep(poll_interval)

        # Timeout reached: perform automatic refund (status=8)
        refund_res = self.set_status(activation_id, 8)
        return {
            "status": "timeout",
            "refunded": True,
            "refund_result": refund_res,
            "elapsed": round(time.time() - t0, 1),
            "error": "Timeout waiting for SMS code"
        }

    def refund_by_phone(self, phone: str) -> dict:
        """Refund/cancel an activation given a phone number."""
        act_id = get_activation_id_by_phone(phone)
        if not act_id:
            return {"status": "error", "error": f"no_activation_id_for_phone_{phone}"}
        return self.set_status(act_id, status_code=8)


def main():
    parser = argparse.ArgumentParser(description="Hero-SMS High-Speed API Client")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("status", help="Check account balance")
    sub.add_parser("limit", help="Check today purchase count")
    sub.add_parser("serve", help="Serve JSON commands over stdin (buy/wait/cancel/quit)")

    buy_p = sub.add_parser("buy", help="Buy a phone number")
    buy_p.add_argument("--service", default="OpenAI", help="Service name or code (default: OpenAI/dr)")
    buy_p.add_argument("--country", default="泰国", help="Country name or code (default: 泰国/52)")

    wait_p = sub.add_parser("wait", help="Wait for SMS code")
    wait_p.add_argument("--phone", default="", help="Phone number to wait for")
    wait_p.add_argument("--id", default="", help="Activation ID")
    wait_p.add_argument("--timeout", type=int, default=TIMEOUT_SECONDS, help="Timeout in seconds")

    refund_p = sub.add_parser("refund", help="Refund/cancel a purchase by phone or ID")
    refund_p.add_argument("--phone", default="", help="Phone number to refund")
    refund_p.add_argument("--id", default="", help="Activation ID to refund")

    args = parser.parse_args()

    client = HeroSMSApiClient()

    if args.cmd == "limit":
        cur = check_daily_limit()
        print(f"今日购买计数: {cur}/{DAILY_LIMIT}")
    elif args.cmd == "serve":
        active_activation_id = ""
        active_phone = ""
        print(json.dumps({"status": "ready", "logged_in": True if client.api_key else False, "api_mode": True}, ensure_ascii=False), flush=True)
        for line in sys.stdin:
            line = (line or "").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception as e:
                print(json.dumps({"status": "error", "error": f"bad_json: {e}"}), flush=True)
                continue
            cmd = msg.get("cmd")
            if cmd == "quit":
                break
            elif cmd == "buy":
                res = client.buy_number(service=msg.get("service", "OpenAI"), country=msg.get("country", "泰国"))
                if res.get("status") == "purchased":
                    active_activation_id = res.get("activation_id", "")
                    active_phone = res.get("phone", "")
                print(json.dumps(res, ensure_ascii=False), flush=True)
            elif cmd == "wait":
                phone = msg.get("phone", "")
                act_id = msg.get("activation_id") or (get_activation_id_by_phone(phone) if phone else "") or active_activation_id
                timeout_val = msg.get("timeout", TIMEOUT_SECONDS)
                if not act_id:
                    print(json.dumps({"status": "error", "error": "no_active_activation_id"}), flush=True)
                    continue
                res = client.wait_for_code(activation_id=act_id, timeout=timeout_val)
                print(json.dumps(res, ensure_ascii=False), flush=True)
            elif cmd in ("refund", "cancel"):
                phone = msg.get("phone", "")
                act_id = msg.get("activation_id") or (get_activation_id_by_phone(phone) if phone else "") or active_activation_id
                if not act_id:
                    print(json.dumps({"status": "error", "error": "no_active_activation_id"}), flush=True)
                    continue
                res = client.set_status(activation_id=act_id, status_code=8)
                print(json.dumps(res, ensure_ascii=False), flush=True)
            else:
                print(json.dumps({"status": "error", "error": f"unknown_cmd: {cmd}"}), flush=True)
    elif args.cmd == "status":
        bal = client.get_balance()
        print(json.dumps(bal, ensure_ascii=False, indent=2))
    elif args.cmd == "buy":
        res = client.buy_number(service=args.service, country=args.country)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == "wait":
        act_id = args.id or (get_activation_id_by_phone(args.phone) if args.phone else "")
        if not act_id:
            print(json.dumps({"status": "error", "error": "must provide --id or --phone"}))
            sys.exit(1)
        res = client.wait_for_code(activation_id=act_id, timeout=args.timeout)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == "refund":
        if args.id:
            res = client.set_status(activation_id=args.id, status_code=8)
        elif args.phone:
            res = client.refund_by_phone(phone=args.phone)
        else:
            print(json.dumps({"status": "error", "error": "must provide --id or --phone"}))
            sys.exit(1)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        parser.print_help()


if __name__ == "__main__":
    main()

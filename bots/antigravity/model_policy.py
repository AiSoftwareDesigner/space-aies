"""Per-account dynamic model policy for Antigravity.

Each account has a different subscription tier (Ultra 27-model with claude-opus-5-5-high &
gemini-4-carbon/neon, Pro-Plus 23-model, Standard 10-model, Gemini-only free, etc.).
Instead of assuming one fixed global model pair or static ladder, this module:
1. Discovers and caches the exact `agy models` list supported by EACH account in
   `state/account-capabilities.json` (refreshing via `agy models` when missing/stale).
2. Ranks ONLY the models actually supported by that account across distinct model families.
3. Tracks quota cooldown per-(account, model) in `state/model-cooldown.json`, stepping
   through that account's own supported models before ever declaring the account exhausted.
"""
from __future__ import annotations

import fcntl
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

DIR = os.path.dirname(os.path.abspath(__file__))
COOLDOWN = os.path.join(DIR, "state", "model-cooldown.json")
CAPABILITIES = os.path.join(DIR, "state", "account-capabilities.json")
AGY_BIN = os.environ.get("AGY_BIN", "/home/ubuntu/.local/bin/agy")
PROXY = os.environ.get("BOTS_PROXY") or os.environ.get("HTTPS_PROXY") or "http://127.0.0.1:7890"
CAP_TTL_SEC = 12 * 3600

# Legacy constants retained for external callers; per-account ladder_for(acct) governs actual selection.
PRIMARY = "gemini-4-hydrogen-high"
FALLBACK = "claude-opus-4-6-thinking"

# Global quality preference across all known Antigravity model IDs (diverse families).
# For any account, ONLY models present in that account's own `available_models` are selected!
CLI_MODEL_LABELS: dict[str, str] = {
    "gemini-4-neon-high": "Gemini Neon (High)",
    "gemini-4-neon-xhigh": "Gemini Neon (XHigh)",
    "gemini-4-neon-medium": "Gemini Neon (Medium)",
    "gemini-4-neon-low": "Gemini Neon (Low)",
    "gemini-4-carbon-high": "Gemini Carbon (High)",
    "gemini-4-carbon-medium": "Gemini Carbon (Medium)",
    "gemini-4-carbon-low": "Gemini Carbon (Low)",
    "gemini-helium-high": "Gemini Helium (High)",
    "gemini-helium-xhigh": "Gemini Helium (XHigh)",
    "gemini-helium-medium": "Gemini Helium (Medium)",
    "gemini-helium-low": "Gemini Helium (Low)",
    "gemini-4-hydrogen-high": "Gemini Hydrogen (High)",
    "gemini-4-hydrogen-xhigh": "Gemini Hydrogen (XHigh)",
    "gemini-4-hydrogen-medium": "Gemini Hydrogen (Medium)",
    "gemini-4-hydrogen-low": "Gemini Hydrogen (Low)",
    "gemini-pro-orchestrator-neon": "Orchestrator (Neon)",
    "gemini-pro-orchestrator": "Orchestrator (Carbon)",
    "claude-opus-5-5-high": "Claude Opus 5.5 (High)",
    "claude-opus-5-5-medium": "Claude Opus 5.5 (Medium)",
    "claude-opus-5-5-low": "Claude Opus 5.5 (Low)",
    "claude-sonnet-5-5-high": "Claude Sonnet 5.5 (High)",
    "claude-sonnet-5-5-medium": "Claude Sonnet 5.5 (Medium)",
    "claude-sonnet-5-5-low": "Claude Sonnet 5.5 (Low)",
}

_CLOUDCODE_INTERNAL_ONLY = frozenset({
    "gemini-4-hydrogen-sonar",
    "gemini-3.8-flash-tiered",
    "gemini-3-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.1-flash-image",
    "gemini-nano-banana-3",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash-thinking",
    "gemini-2.5-pro",
    "gemini-2.5-flash-image",
    "gemini-3-pro-image",
    "gemini-3.1-pro-high-vertex",
    "gemini-3.1-pro-low",
})

MODEL_PREFERENCE = (
    "claude-opus-5-5-high",
    "gemini-helium-high",
    "gemini-helium-xhigh",
    "gemini-4-carbon-high",
    "gemini-4-neon-high",
    "gemini-4-neon-xhigh",
    "claude-sonnet-5-5-high",
    "gemini-4-hydrogen-high",
    "gemini-4-hydrogen-xhigh",
    "gemini-pro-orchestrator-neon",
    "gemini-pro-orchestrator",
    "claude-opus-5-5-medium",
    "gemini-helium-medium",
    "gemini-4-carbon-medium",
    "gemini-4-neon-medium",
    "claude-sonnet-5-5-medium",
    "gemini-4-hydrogen-medium",
    "claude-opus-5-5-low",
    "claude-sonnet-5-5-low",
    "gemini-helium-low",
    "gemini-4-carbon-low",
    "gemini-4-neon-low",
    "gemini-4-hydrogen-low",
    "gemini-4-hydrogen-sonar",
    "gemini-4-argon-high",
    "claude-opus-4-6-thinking",
    "claude-sonnet-4-6",
    "gemini-3.8-flash-tiered",
    "gemini-3.8-flash-high",
    "gemini-3-flash",
    "gemini-2.5-flash-thinking",
    "gpt-oss-120b-medium",
)

DEFAULT_10M_LADDER = (
    "gemini-helium-high",
    "gemini-4-hydrogen-high",
    "claude-opus-4-6-thinking",
    "claude-sonnet-4-6",
    "gemini-3.8-flash-high",
    "gpt-oss-120b-medium",
)

_EXPLICIT = (
    re.compile(r"individual quota reached", re.I),
    re.compile(r"your ai credits balance is too low to continue", re.I),
    re.compile(r"third-party quota reached", re.I),
    re.compile(r"switch to gemini models", re.I),
)


def explicit_quota_exhausted(text: str) -> bool:
    """True only for an explicit quota/credits-exhausted error."""
    blob = str(text or "")
    if _hit(blob):
        return True
    for raw in _json_chunks(blob):
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if _hit("\n".join(_strings(obj))):
            return True
    return False


def _read_oauth_token(home_dir: str) -> str:
    if not home_dir:
        return ""
    for rel in (
        os.path.join(".gemini", "antigravity-cli", "antigravity-oauth-token"),
        os.path.join(".gemini", "oauth_creds.json"),
    ):
        cand = os.path.join(home_dir, rel)
        if not os.path.isfile(cand):
            continue
        try:
            with open(cand, "r", encoding="utf-8", errors="replace") as fh:
                doc = json.load(fh)
            if isinstance(doc, dict):
                tok_obj = doc.get("token") if isinstance(doc.get("token"), dict) else doc
                tok = str(tok_obj.get("access_token") or tok_obj.get("accessToken") or "").strip()
                if tok:
                    return tok
        except Exception:
            continue
    return ""


def _probe_models_cloudcode(home_dir: str, proxy_url: str = PROXY) -> tuple[list[str], dict]:
    tok = _read_oauth_token(home_dir)
    if not tok:
        return [], {}
    req = urllib.request.Request(
        "https://cloudcode-pa.googleapis.com/v1internal:fetchAvailableModels",
        data=b"{}",
        headers={
            "Authorization": f"Bearer {tok}",
            "Content-Type": "application/json",
            "User-Agent": "antigravity/1.16.5 linux/amd64",
        },
        method="POST",
    )
    handlers = [urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})] if proxy_url else [urllib.request.ProxyHandler({})]
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(req, timeout=15.0) as resp:
            doc = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError:
        raise
    models_map = doc.get("models") if isinstance(doc, dict) else {}
    if not isinstance(models_map, dict) or not models_map:
        return [], {}
    usable: list[str] = []
    disabled: list[str] = []
    details: dict[str, dict] = {}
    for mid, meta in models_map.items():
        if not isinstance(mid, str) or not mid:
            continue
        if mid.startswith("tab_") or mid.startswith("chat_"):
            continue
        m = meta if isinstance(meta, dict) else {}
        qi = m.get("quotaInfo") if isinstance(m.get("quotaInfo"), dict) else {}
        rem = qi.get("remainingFraction")
        details[mid] = {
            "id": mid,
            "display_name": str(m.get("displayName") or mid),
            "recommended": bool(m.get("isRecommended", False)),
            "remaining_fraction": float(rem) if isinstance(rem, (int, float)) else None,
            "reset_time": str(qi.get("resetTime") or ""),
            "disabled": mid.endswith("-disabled"),
        }
        if mid.endswith("-disabled"):
            disabled.append(mid)
        else:
            usable.append(mid)
    return usable, {"disabled_models": sorted(disabled), "details": details}


def is_third_party_model(mid: str) -> bool:
    low = str(mid or "").lower()
    return ("claude" in low) or ("gpt" in low) or ("oss" in low)


def _has_real_cli_gemini_models(models: list[str] | None) -> bool:
    if not isinstance(models, list) or not models:
        return False
    return any(
        isinstance(m, str)
        and m
        and not is_third_party_model(m)
        and m not in _CLOUDCODE_INTERNAL_ONLY
        for m in models
    )


def parse_cli_models_output(stdout: str) -> tuple[list[str], dict[str, str]]:
    ids: list[str] = []
    labels: dict[str, str] = {}
    for ln in (stdout or "").splitlines():
        if "\t" not in ln:
            continue
        parts = ln.split("\t", 1)
        mid = parts[0].strip()
        if not mid or mid in labels:
            continue
        lbl = parts[1].strip() if len(parts) > 1 and parts[1].strip() else CLI_MODEL_LABELS.get(mid, mid)
        ids.append(mid)
        labels[mid] = lbl
    return ids, labels


def discover_models(acct: str, force: bool = False, cap_path: str | None = None) -> list[str]:
    """Return the list of CLI model IDs supported by `acct`, refreshing via `agy models` if stale or polluted by internal IDs."""
    p = cap_path or CAPABILITIES
    now = time.time()
    doc = _read_json(p)
    has_entry = _name(acct) in (doc.get("accounts") or {})
    row = (doc.get("accounts") or {}).get(_name(acct)) or {}
    avail = row.get("available_models")
    cli_cached = row.get("cli_models")
    verified_at = float(row.get("verified_at") or 0)
    cli_verified_at = float(row.get("cli_verified_at") or verified_at or 0)

    if cap_path is not None:
        if isinstance(cli_cached, list) and cli_cached and not force:
            return list(cli_cached)
        if isinstance(avail, list) and not force:
            return list(avail)
        return list(avail) if isinstance(avail, list) and has_entry else list(DEFAULT_10M_LADDER)

    if isinstance(cli_cached, list) and cli_cached and not force and (now - cli_verified_at < CAP_TTL_SEC):
        return list(cli_cached)
    if (
        isinstance(avail, list)
        and not force
        and (now - verified_at < CAP_TTL_SEC)
        and (len(avail) == 0 or _has_real_cli_gemini_models(avail))
    ):
        return list(avail)

    if row.get("tos_banned") or row.get("account_ineligible") or str(row.get("quota_error_code") or "") in (
        "TOS_VIOLATION", "VALIDATION_REQUIRED", "UNSUPPORTED_LOCATION", "INELIGIBLE", "INVALID_GRANT"
    ):
        if isinstance(cli_cached, list) and cli_cached:
            return list(cli_cached)
        if isinstance(avail, list) and has_entry:
            return list(avail)

    try:
        P = _pool()
        c = P.load_config()
        env = P.env_for(acct, dict(os.environ, HTTPS_PROXY=PROXY, HTTP_PROXY=PROXY), c)
        home_dir = str(env.get("HOME") or os.path.join(DIR, "homes", _name(acct)))
        proxy_url = str(env.get("HTTPS_PROXY") or env.get("HTTP_PROXY") or PROXY)
        cli_found: list[str] = []
        cli_labels: dict[str, str] = {}
        try:
            r = subprocess.run(
                [AGY_BIN, "models"],
                env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
            )
            if r.returncode == 0:
                cli_found, cli_labels = parse_cli_models_output(r.stdout or "")
        except Exception:
            cli_found, cli_labels = [], {}
        try:
            found, meta_info = _probe_models_cloudcode(home_dir, proxy_url=proxy_url)
        except Exception:
            found, meta_info = [], {}
        eff_found = cli_found or found
        if eff_found:
            def _save(d: dict):
                accts = d.setdefault("accounts", {})
                cur = accts.get(_name(acct)) if isinstance(accts.get(_name(acct)), dict) else {}
                cur["available_models"] = eff_found
                if cli_found:
                    cur["cli_models"] = cli_found
                    cur["cli_model_labels"] = cli_labels
                    cur["cli_verified_at"] = now
                if found:
                    cur["cloudcode_models"] = found
                if meta_info.get("disabled_models"):
                    cur["disabled_models"] = meta_info.get("disabled_models") or []
                if meta_info.get("details"):
                    cur["model_details"] = meta_info.get("details") or {}
                cur["verified_at"] = now
                cur["probe_source"] = "agy_cli_models" if cli_found else "cloudcode_fetchAvailableModels"
                accts[_name(acct)] = cur
            _mutate(_save, p)
            return eff_found
    except Exception:
        pass
    if isinstance(cli_cached, list) and cli_cached:
        return list(cli_cached)
    if isinstance(avail, list) and has_entry:
        return list(avail)
    return list(DEFAULT_10M_LADDER)


def record_model_verified(acct: str, model: str, *, ok: bool = True, error: str = "", cap_path: str | None = None) -> None:
    """Persist live CLI execution verdict per-(account, model) so PUP/verified status stays accurate."""
    mid = str(model or "").strip()
    if not mid:
        return
    p = cap_path or CAPABILITIES

    def _save(d: dict):
        accts = d.setdefault("accounts", {})
        cur = accts.get(_name(acct)) if isinstance(accts.get(_name(acct)), dict) else {}
        vw = [str(x) for x in (cur.get("verified_working_models") or []) if isinstance(x, str) and x]
        tm = dict(cur.get("tested_models") or {}) if isinstance(cur.get("tested_models"), dict) else {}
        if ok:
            if mid not in vw:
                vw.insert(0, mid)
            tm[mid] = {"ok": True, "reply": "OK", "error": "", "at": time.time()}
        else:
            err_s = " ".join(str(error or "").split())[:240]
            low_e = err_s.lower()
            if "prohibited use policy" in low_e or "content safety filters" in low_e:
                vw = [x for x in vw if x != mid]
                tm[mid] = {"ok": False, "reply": "", "error": err_s, "at": time.time()}
        cur["verified_working_models"] = vw
        cur["tested_models"] = tm
        accts[_name(acct)] = cur

    try:
        _mutate(_save, p)
    except Exception:
        pass


def ladder_for(acct: str, cap_path: str | None = None) -> list[str]:
    """Ordered model ladder tailored to `acct`'s supported CLI models, live quota windows, and PUP/verified status."""
    avail = discover_models(acct, force=False, cap_path=cap_path)
    if not avail:
        return []
    avail_set = set(avail)
    base_ranked = [m for m in MODEL_PREFERENCE if m in avail_set]
    for m in avail:
        if m not in base_ranked and (m.endswith("-high") or m.endswith("-thinking") or m.endswith("-xhigh") or m.endswith("-medium")):
            base_ranked.append(m)
    for m in avail:
        if m not in base_ranked:
            base_ranked.append(m)

    p = cap_path or CAPABILITIES
    row = (_read_json(p).get("accounts") or {}).get(_name(acct)) or {}
    qs = row.get("quota_summary") if isinstance(row.get("quota_summary"), dict) else {}
    c_eff = qs.get("claude_effective")
    c_wk = qs.get("claude_weekly")
    g_eff = qs.get("gemini_effective")
    g_wk = qs.get("gemini_weekly")
    claude_zero = (isinstance(c_eff, (int, float)) and float(c_eff) <= 0) or (isinstance(c_wk, (int, float)) and float(c_wk) <= 0)
    gemini_zero = (isinstance(g_eff, (int, float)) and float(g_eff) <= 0) or (isinstance(g_wk, (int, float)) and float(g_wk) <= 0)

    verified_set = {str(x) for x in (row.get("verified_working_models") or []) if isinstance(x, str) and x}
    tested_map = row.get("tested_models") if isinstance(row.get("tested_models"), dict) else {}
    pup_blocked: set[str] = set()
    for m_id, t_info in tested_map.items():
        if m_id in verified_set or not isinstance(t_info, dict) or t_info.get("ok") is not False:
            continue
        err_low = str(t_info.get("error") or "").lower()
        if "prohibited use policy" in err_low or "content safety filters" in err_low:
            pup_blocked.add(str(m_id))

    tier_verified: list[str] = []
    tier_healthy: list[str] = []
    tier_pup: list[str] = []
    tier_zero_quota: list[str] = []

    for m in base_ranked:
        is_3p = is_third_party_model(m)
        if (is_3p and claude_zero) or ((not is_3p) and gemini_zero):
            tier_zero_quota.append(m)
        elif m in verified_set:
            tier_verified.append(m)
        elif m in pup_blocked:
            tier_pup.append(m)
        else:
            tier_healthy.append(m)

    ordered = tier_verified + tier_healthy + tier_pup + tier_zero_quota
    return ordered or list(avail[:5])


def _cooled_models(row: dict, now: float) -> set[str]:
    cooled: set[str] = set()
    if not isinstance(row, dict):
        return cooled
    legacy_m = row.get("model")
    if legacy_m and float(row.get("until") or 0) > now:
        cooled.add(str(legacy_m))
    models = row.get("models")
    if isinstance(models, dict):
        for m, info in models.items():
            if isinstance(info, dict) and float(info.get("until") or 0) > now:
                cooled.add(str(m))
    return cooled


def has_available_model(acct: str, now: float | None = None,
                        path: str | None = None, cap_path: str | None = None) -> bool:
    """True if `acct` has at least one supported model not currently in quota cooldown."""
    now = time.time() if now is None else now
    lad = ladder_for(acct, cap_path=cap_path)
    if not lad:
        return False
    row = _read(path).get("accounts", {}).get(_name(acct)) or {}
    cooled = _cooled_models(row, now)
    return any(m not in cooled for m in lad)


def choose(acct: str, now: float | None = None, path: str | None = None,
           exclude=(), cap_path: str | None = None) -> str:
    """Best currently un-cooled model supported by `acct`."""
    now = time.time() if now is None else now
    lad = ladder_for(acct, cap_path=cap_path)
    row = _read(path).get("accounts", {}).get(_name(acct)) or {}
    cooled = _cooled_models(row, now) | set(exclude or ())
    for m in lad:
        if m not in cooled:
            return m
    return lad[0] if lad else PRIMARY


def note_quota(acct: str, detail: str, c: dict | None = None, now: float | None = None,
               path: str | None = None, model: str | None = None) -> float:
    """Record quota cooldown for a specific model on `acct`."""
    now = time.time() if now is None else now
    target_m = str(model or PRIMARY)
    until = quota_until(detail, acct, c, now)
    short = " ".join(str(detail or "").split())[:200]

    def fn(data: dict):
        cur = data["accounts"].get(_name(acct))
        if not isinstance(cur, dict):
            cur = {}
        models = cur.get("models")
        if not isinstance(models, dict):
            models = {}
        models[target_m] = {"until": until, "detail": short}
        cur["models"] = models
        if target_m == PRIMARY:
            cur["model"] = PRIMARY
            cur["until"] = until
            cur["detail"] = short
        data["accounts"][_name(acct)] = cur

    _mutate(fn, path)
    return until


def next_after_quota(acct: str, failed_model: str, detail: str, c: dict | None = None,
                     tried=(), now: float | None = None, path: str | None = None,
                     cap_path: str | None = None) -> str | None:
    """Record quota for `failed_model` and return next un-cooled model in `acct`'s own ladder."""
    now = time.time() if now is None else now
    note_quota(acct, detail, c=c, now=now, path=path, model=failed_model)
    lad = ladder_for(acct, cap_path=cap_path)
    row = _read(path).get("accounts", {}).get(_name(acct)) or {}
    skip = _cooled_models(row, now) | set(tried or ()) | {failed_model}
    for m in lad:
        if m not in skip:
            return m
    return None


def note_primary_ok(acct: str, path: str | None = None, model: str | None = None) -> None:
    """Clear cooldown for a model on successful call."""
    target_m = str(model or PRIMARY)

    def fn(data: dict):
        cur = data["accounts"].get(_name(acct))
        if not isinstance(cur, dict):
            return
        if isinstance(cur.get("models"), dict):
            cur["models"].pop(target_m, None)
        if target_m == PRIMARY:
            cur.pop("model", None)
            cur.pop("until", None)
            cur.pop("detail", None)
        if not cur.get("models") and not cur.get("model"):
            data["accounts"].pop(_name(acct), None)

    _mutate(fn, path)


def _pool():
    name = "agy_pool_for_model_policy"
    mod = sys.modules.get(name)
    if mod is not None:
        return mod
    spec = importlib.util.spec_from_file_location(name, os.path.join(DIR, "pool.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def quota_until(detail: str, acct: str, c: dict | None, now: float) -> float:
    P = _pool()
    secs = P.reset_seconds(detail)
    mins = 300
    if c:
        a = P.account(c, acct) or {}
        raw = a.get("quota_cooldown_min", a.get("cooldown_min", 300))
        try:
            mins = float(raw)
        except (TypeError, ValueError):
            mins = 300
    return now + (secs + 60 if secs else mins * 60)


def set_model(cmd: list, model: str) -> list:
    out = list(cmd)
    if "--model" in out:
        i = out.index("--model")
        if i + 1 < len(out):
            out[i + 1] = model
            return out
    out.extend(["--model", model])
    return out


def tool_activity(stdout: str, stderr: str = "") -> str:
    saw_trace = False
    saw_tool = False
    for line in ((stdout or "") + "\n" + (stderr or "")).splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        if obj.get("event") in ("init", "step_update", "result"):
            saw_trace = True
        nodes = [obj]
        for key in ("result", "step_update"):
            if isinstance(obj.get(key), dict):
                nodes.append(obj[key])
        for node in nodes:
            if node.get("step_type") == "tool" or node.get("tool_name") or isinstance(node.get("tool_info"), dict):
                saw_tool = True
            for key in ("steps", "tool_calls", "toolCalls"):
                val = node.get(key)
                if not isinstance(val, list):
                    continue
                saw_trace = True
                if any(_node_is_tool(item) for item in val if isinstance(item, dict)):
                    saw_tool = True
    if saw_tool:
        return "tools"
    if saw_trace:
        return "none"
    return "unknown"


def _node_is_tool(node: dict) -> bool:
    return bool(
        node.get("step_type") == "tool"
        or node.get("type") == "tool"
        or node.get("tool_name")
        or isinstance(node.get("tool_info"), dict)
    )


def delivered_text(stdout: str) -> str:
    raw = (stdout or "").strip()
    if not raw:
        return ""
    chunks = [raw] if raw.startswith("{") else []
    chunks.extend(line.strip() for line in raw.splitlines() if line.strip().startswith("{"))
    for chunk in chunks:
        try:
            obj = json.loads(chunk)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("result"), dict):
            obj = obj["result"]
        if not isinstance(obj, dict):
            continue
        resp = obj.get("response")
        if isinstance(resp, str) and resp.strip():
            return resp.strip()
    return ""


def _hit(text: str) -> bool:
    return any(p.search(text) for p in _EXPLICIT)


def _strings(obj) -> list:
    out = []
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for value in obj.values():
            out.extend(_strings(value))
    elif isinstance(obj, list):
        for value in obj:
            out.extend(_strings(value))
    return out


def _json_chunks(text: str) -> list:
    return re.findall(r"\{.*\}", text, re.S)


def _name(acct: str) -> str:
    return str(acct or "_")


def _read_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError, OSError):
        return {}


def _read(path: str | None) -> dict:
    data = _read_json(path or COOLDOWN)
    data.setdefault("accounts", {})
    return data


def _mutate(fn, path: str | None) -> None:
    p = path or COOLDOWN
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _read_json(p)
        data.setdefault("accounts", {})
        fn(data)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, p)

#!/usr/bin/env python3
"""Antigravity Pool Cockpit+ Capabilities for Leishen AI Group Chat.

Provides capabilities matching and exceeding Cockpit Tools (jlcodes99/cockpit-tools):
  1. Custom Business Groups catalog & batch assignment (`antigravity_groups.json`).
  2. Soft-delete Recycle Bin with full token/state preservation, restore, purge & export.
  3. Quota history ring-buffer & real-time 5h / weekly burn-rate + depletion ETA forecast.
  4. Smart Quota-Aware Pool Router (Gemini/Claude family split, 5h+weekly dual thresholds,
     weekly-trap circuit breaker, and weekly-reset-first expiring-quota prioritization).
  5. Scheduled & manual 5h window Wakeup / Pre-warm engine (isolated `agy --no-server -p`).
  6. Sanitized Switch Audit History (`switch-history.json`).
  7. Cockpit-compatible JSON / Refresh-Token batch import & export.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

ACCT_RE = re.compile(r"^[a-zA-Z0-9._-]{1,64}$")

_AGY_OAUTH_CLIENTS: dict[str, dict[str, str]] = {
    "antigravity_enterprise": {
        "client_id": os.environ.get("AGY_ENT_CLIENT_ID", ""),
        "client_secret": os.environ.get("AGY_ENT_CLIENT_SECRET", ""),
    },
    "antigravity_unified": {
        "client_id": os.environ.get("AGY_UNI_CLIENT_ID", ""),
        "client_secret": os.environ.get("AGY_UNI_CLIENT_SECRET", ""),
    },
}


def _load_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _atomic_save_json(path: Path, data: Any, *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}-{uuid.uuid4().hex[:6]}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, mode)
    except OSError:
        pass
    os.replace(tmp, path)


def _bot_dir(root: Path) -> Path:
    return root / "bots" / "antigravity"


def _state_dir(root: Path) -> Path:
    d = _bot_dir(root) / "state"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _decode_jwt_email(jwt_str: str) -> str:
    if not jwt_str or jwt_str.count(".") < 2:
        return ""
    try:
        b64 = jwt_str.split(".")[1]
        b64 += "=" * (-len(b64) % 4)
        import base64
        obj = json.loads(base64.urlsafe_b64decode(b64.encode("ascii")))
        return str(obj.get("email") or "").strip()
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# 1. Custom Business Groups
# ---------------------------------------------------------------------------
def load_account_group_map(root: Path) -> dict[str, str]:
    gpath = _state_dir(root) / "antigravity_groups.json"
    doc = _load_json(gpath, {})
    raw_map = doc.get("account_groups") if isinstance(doc, dict) and isinstance(doc.get("account_groups"), dict) else {}
    out: dict[str, str] = {}
    for k, v in raw_map.items():
        ks = str(k or "").strip()
        vs = str(v or "").strip()
        if ks and vs:
            out[ks] = vs
    return out


def _save_groups_doc(gpath: Path, groups: list[dict[str, Any]], account_groups: dict[str, str]) -> None:
    clean_groups = [
        {"id": str(g.get("id") or f"grp_{idx}"), "name": str(g["name"]).strip(), "order": int(g.get("order", idx))}
        for idx, g in enumerate(groups)
        if isinstance(g, dict) and str(g.get("name") or "").strip()
    ]
    clean_map = {str(k).strip(): str(v).strip() for k, v in account_groups.items() if str(k).strip() and str(v).strip()}
    payload: dict[str, Any] = {"updated_at": int(time.time()), "groups": clean_groups}
    if clean_map:
        payload["account_groups"] = clean_map
    _atomic_save_json(gpath, payload, mode=0o644)


def _resolve_account_group(acct_cfg: dict[str, Any] | None, acct_map: dict[str, str] | None, name: str) -> str:
    g = str((acct_cfg or {}).get("group") or "").strip()
    if g:
        return g
    if isinstance(acct_map, dict) and name:
        return str(acct_map.get(name) or "").strip()
    return ""


def _is_blocked_group(
    group_name: str,
    blocked_groups: list[Any] | set[str] | tuple[Any, ...] | None,
    allowed_groups: list[Any] | set[str] | tuple[Any, ...] | None = None,
) -> bool:
    grp = str(group_name or "").strip()
    if not grp:
        return False
    allowed_set = {str(g).strip() for g in (allowed_groups or []) if str(g).strip()}
    if grp in allowed_set:
        return False
    blocked_lower = {str(g).strip().lower() for g in (blocked_groups or []) if str(g).strip()}
    g_low = grp.lower()
    if g_low in blocked_lower:
        return True
    if "dead" in g_low:
        return True
    return False


def load_groups(root: Path, valid_names: set[str] | None = None) -> list[dict[str, Any]]:
    gpath = _state_dir(root) / "antigravity_groups.json"
    doc = _load_json(gpath, {})
    raw_groups = doc.get("groups") if isinstance(doc, dict) and isinstance(doc.get("groups"), list) else []
    acct_map = load_account_group_map(root)
    cfg = _load_json(_bot_dir(root) / "config.json", {})
    accounts = [a for a in (cfg.get("accounts") or []) if isinstance(a, dict)]

    by_name: dict[str, dict[str, Any]] = {}
    for idx, g in enumerate(raw_groups):
        if not isinstance(g, dict) or not str(g.get("name") or "").strip():
            continue
        nm = str(g["name"]).strip()
        by_name[nm] = {
            "id": str(g.get("id") or f"grp_{idx}"),
            "name": nm,
            "order": int(g.get("order", idx)),
            "count": 0,
        }

    allowed = set(valid_names) if valid_names is not None else {
        str(a.get("name") or "").strip() for a in accounts if str(a.get("name") or "").strip()
    }

    counted_names: set[str] = set()
    for a in accounts:
        an = str(a.get("name") or "").strip()
        if valid_names is not None and an and an not in allowed:
            continue
        gn = _resolve_account_group(a, acct_map, an)
        if an and gn:
            counted_names.add(an)
        if not gn:
            continue
        if gn not in by_name:
            by_name[gn] = {
                "id": f"grp_auto_{hashlib.sha1(gn.encode('utf-8')).hexdigest()[:8]}",
                "name": gn,
                "order": len(by_name),
                "count": 0,
            }
        by_name[gn]["count"] += 1

    for an, gn in acct_map.items():
        if an in counted_names or not gn or (valid_names is not None and an not in allowed):
            continue
        if gn not in by_name:
            by_name[gn] = {
                "id": f"grp_auto_{hashlib.sha1(gn.encode('utf-8')).hexdigest()[:8]}",
                "name": gn,
                "order": len(by_name),
                "count": 0,
            }
        by_name[gn]["count"] += 1

    out = sorted(by_name.values(), key=lambda x: (x["order"], x["name"]))
    return out


def save_or_update_group(root: Path, payload: dict[str, Any]) -> dict[str, Any]:
    action = str(payload.get("action") or "upsert").strip().lower()
    gpath = _state_dir(root) / "antigravity_groups.json"
    cfg_path = _bot_dir(root) / "config.json"
    cfg = _load_json(cfg_path, {})
    groups = load_groups(root)
    acct_map = load_account_group_map(root)

    if action == "delete":
        target_name = str(payload.get("name") or "").strip()
        if not target_name:
            raise ValueError("缺少分组名称")
        groups = [g for g in groups if g["name"] != target_name]
        changed = 0
        for a in cfg.get("accounts") or []:
            if isinstance(a, dict) and str(a.get("group") or "").strip() == target_name:
                a["group"] = ""
                changed += 1
        for k in [ak for ak, av in acct_map.items() if av == target_name]:
            acct_map.pop(k, None)
            changed += 1
        if changed and cfg.get("accounts"):
            _atomic_save_json(cfg_path, cfg)
        _save_groups_doc(gpath, groups, acct_map)
        return {"ok": True, "deleted": target_name, "cleared_accounts": changed, "groups": load_groups(root)}

    if action == "rename":
        old_name = str(payload.get("old_name") or "").strip()
        new_name = str(payload.get("new_name") or payload.get("name") or "").strip()
        if not old_name or not new_name:
            raise ValueError("重命名分组需提供 old_name 和 new_name")
        deduped: list[dict[str, Any]] = []
        seen_nm: set[str] = set()
        for g in groups:
            nm = new_name if g["name"] == old_name else g["name"]
            if nm in seen_nm:
                continue
            seen_nm.add(nm)
            deduped.append({**g, "name": nm})
        groups = deduped
        changed = 0
        for a in cfg.get("accounts") or []:
            if isinstance(a, dict) and str(a.get("group") or "").strip() == old_name:
                a["group"] = new_name
                changed += 1
        for k, v in list(acct_map.items()):
            if v == old_name:
                acct_map[k] = new_name
                changed += 1
        if changed and cfg.get("accounts"):
            _atomic_save_json(cfg_path, cfg)
        _save_groups_doc(gpath, groups, acct_map)
        return {"ok": True, "renamed": [old_name, new_name], "updated_accounts": changed, "groups": load_groups(root)}

    if action == "assign":
        grp_name = str(payload.get("group") or "").strip()
        acct_names = [str(x).strip() for x in (payload.get("accounts") or []) if str(x).strip()]
        if not acct_names:
            raise ValueError("缺少要分配分组的账号列表")
        target_set = set(acct_names)
        changed = 0
        matched_in_cfg: set[str] = set()
        for a in cfg.get("accounts") or []:
            an = str(a.get("name") or "").strip() if isinstance(a, dict) else ""
            if an and an in target_set:
                a["group"] = grp_name
                matched_in_cfg.add(an)
                if an in acct_map:
                    acct_map.pop(an, None)
                changed += 1
        map_changed = False
        for an in acct_names:
            if an in matched_in_cfg:
                continue
            if grp_name:
                if acct_map.get(an) != grp_name:
                    acct_map[an] = grp_name
                    map_changed = True
                changed += 1
            else:
                if an in acct_map:
                    acct_map.pop(an, None)
                    map_changed = True
                changed += 1
        if matched_in_cfg:
            _atomic_save_json(cfg_path, cfg)
        grp_added = False
        if grp_name and not any(g["name"] == grp_name for g in groups):
            groups.append({"id": f"grp_{int(time.time())}", "name": grp_name, "order": len(groups)})
            grp_added = True
        if grp_added or map_changed or matched_in_cfg:
            _save_groups_doc(gpath, groups, acct_map)
        return {"ok": True, "group": grp_name, "updated_accounts": changed, "groups": load_groups(root)}

    # Default: create / upsert group
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("分组名称不能为空")
    if not any(g["name"] == name for g in groups):
        groups.append({"id": f"grp_{int(time.time())}", "name": name, "order": len(groups)})
        _save_groups_doc(gpath, groups, acct_map)
    return {"ok": True, "name": name, "groups": load_groups(root)}


# ---------------------------------------------------------------------------
# 2. Soft-Delete Recycle Bin
# ---------------------------------------------------------------------------
def _recycle_dir(root: Path) -> Path:
    d = _state_dir(root) / "recycle_bin"
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def list_recycle_bin(root: Path) -> list[dict[str, Any]]:
    idx_p = _recycle_dir(root) / "index.json"
    doc = _load_json(idx_p, {})
    items = doc.get("items") if isinstance(doc, dict) and isinstance(doc.get("items"), list) else []
    items = [x for x in items if isinstance(x, dict) and x.get("recycle_id")]
    items.sort(key=lambda x: int(x.get("deleted_at") or 0), reverse=True)
    return items


def soft_delete_account(root: Path, acct_name: str, *, reason: str = "ui_delete") -> dict[str, Any]:
    if not ACCT_RE.match(acct_name):
        raise ValueError(f"Invalid account name: {acct_name}")
    bdir = _bot_dir(root)
    cfg_p = bdir / "config.json"
    cfg = _load_json(cfg_p, {})
    accounts = cfg.get("accounts") or []
    target = next((a for a in accounts if isinstance(a, dict) and a.get("name") == acct_name), None)
    if target is None:
        raise KeyError(f"账号 '{acct_name}' 不存在于 antigravity")
    if target.get("mode") == "system":
        raise PermissionError(f"{acct_name} 为系统级(keyring)账号，请改用禁用")

    now = int(time.time())
    rid = f"rec_{now}_{acct_name}_{uuid.uuid4().hex[:6]}"
    item_dir = _recycle_dir(root) / rid
    item_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(item_dir, 0o700)

    # Snapshot state & capabilities & token before removal
    st_p = bdir / "state" / "accounts-status.json"
    st_doc = _load_json(st_p, {})
    st_rec = (st_doc.get("accounts") or {}).pop(acct_name, None)

    cap_p = bdir / "state" / "account-capabilities.json"
    cap_doc = _load_json(cap_p, {})
    cap_rec = (cap_doc.get("accounts") or {}).pop(acct_name, None)

    mcd_p = bdir / "state" / "model-cooldown.json"
    mcd_doc = _load_json(mcd_p, {})
    if isinstance(mcd_doc.get("accounts"), dict):
        mcd_doc["accounts"].pop(acct_name, None)
        _atomic_save_json(mcd_p, mcd_doc)

    home_dir = bdir / "homes" / acct_name
    tok_p = home_dir / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    has_token = tok_p.is_file()
    if has_token:
        shutil.copy2(tok_p, item_dir / "antigravity-oauth-token")
        os.chmod(item_dir / "antigravity-oauth-token", 0o600)
    if home_dir.exists():
        shutil.move(str(home_dir), str(item_dir / "home_snapshot"))

    snapshot = {
        "recycle_id": rid,
        "account": acct_name,
        "email": str(target.get("email") or (cap_rec or {}).get("email") or ""),
        "custom_group": _resolve_account_group(target, load_account_group_map(root), acct_name),
        "tier": str((cap_rec or {}).get("subscription_tier") or (cap_rec or {}).get("tier") or ""),
        "note": str(target.get("note") or ""),
        "has_token": has_token,
        "deleted_at": now,
        "reason": reason,
        "config_entry": target,
        "status_entry": st_rec,
        "capability_entry": cap_rec,
    }
    _atomic_save_json(item_dir / "bundle.json", snapshot, mode=0o600)

    # Detach from config.json
    cfg["accounts"] = [a for a in accounts if not (isinstance(a, dict) and a.get("name") == acct_name)]
    if cfg.get("active") == acct_name:
        cfg.pop("active", None)
    for pk in ("prefer_accounts", "shared"):
        if isinstance(cfg.get(pk), list) and acct_name in cfg[pk]:
            cfg[pk] = [x for x in cfg[pk] if x != acct_name]
    _atomic_save_json(cfg_p, cfg)
    if st_rec is not None:
        _atomic_save_json(st_p, st_doc)
    if cap_rec is not None:
        _atomic_save_json(cap_p, cap_doc)

    items = list_recycle_bin(root)
    summary_row = {k: snapshot[k] for k in ("recycle_id", "account", "email", "custom_group", "tier", "note", "has_token", "deleted_at", "reason")}
    items.insert(0, summary_row)
    _atomic_save_json(_recycle_dir(root) / "index.json", {"updated_at": now, "items": items}, mode=0o600)
    return {"ok": True, "pool": "antigravity", "account": acct_name, "recycled": True, "item": summary_row}


def restore_recycled_account(root: Path, recycle_id: str) -> dict[str, Any]:
    if not ACCT_RE.match(recycle_id):
        raise ValueError("Invalid recycle_id")
    item_dir = _recycle_dir(root) / recycle_id
    bundle_p = item_dir / "bundle.json"
    if not bundle_p.is_file():
        raise KeyError(f"回收站记录不存在: {recycle_id}")
    snap = _load_json(bundle_p, {})
    bdir = _bot_dir(root)
    cfg_p = bdir / "config.json"
    cfg = _load_json(cfg_p, {})
    accounts = list(cfg.get("accounts") or [])
    orig_name = str(snap.get("account") or "").strip() or "acct99"
    existing_names = {str(a.get("name")) for a in accounts if isinstance(a, dict)}
    final_name = orig_name
    if final_name in existing_names:
        nums = [int(m.group(1)) for n in existing_names if (m := re.match(r"^acct(\d+)$", n))]
        final_name = f"acct{(max(nums) + 1) if nums else (len(existing_names) + 1)}"

    entry = dict(snap.get("config_entry") or {"name": final_name, "email": snap.get("email") or "", "enabled": True, "mode": "home"})
    entry["name"] = final_name
    accounts.append(entry)
    cfg["accounts"] = accounts
    _atomic_save_json(cfg_p, cfg)

    home_dst = bdir / "homes" / final_name
    snap_home = item_dir / "home_snapshot"
    tok_bak = item_dir / "antigravity-oauth-token"
    if snap_home.is_dir() and not home_dst.exists():
        home_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(snap_home), str(home_dst))
    elif tok_bak.is_file():
        tdst = home_dst / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
        tdst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(tok_bak, tdst)
        os.chmod(tdst, 0o600)

    if isinstance(snap.get("status_entry"), dict):
        st_p = bdir / "state" / "accounts-status.json"
        st_doc = _load_json(st_p, {})
        st_doc.setdefault("accounts", {})[final_name] = snap["status_entry"]
        _atomic_save_json(st_p, st_doc)
    if isinstance(snap.get("capability_entry"), dict):
        cap_p = bdir / "state" / "account-capabilities.json"
        cap_doc = _load_json(cap_p, {})
        cap_doc.setdefault("accounts", {})[final_name] = snap["capability_entry"]
        _atomic_save_json(cap_p, cap_doc)

    shutil.rmtree(item_dir, ignore_errors=True)
    items = [x for x in list_recycle_bin(root) if x.get("recycle_id") != recycle_id]
    _atomic_save_json(_recycle_dir(root) / "index.json", {"updated_at": int(time.time()), "items": items}, mode=0o600)
    return {"ok": True, "restored_account": final_name, "email": snap.get("email") or "", "recycle_id": recycle_id}


def purge_recycled_account(root: Path, recycle_id: str) -> dict[str, Any]:
    if not ACCT_RE.match(recycle_id):
        raise ValueError("Invalid recycle_id")
    item_dir = _recycle_dir(root) / recycle_id
    shutil.rmtree(item_dir, ignore_errors=True)
    items = [x for x in list_recycle_bin(root) if x.get("recycle_id") != recycle_id]
    _atomic_save_json(_recycle_dir(root) / "index.json", {"updated_at": int(time.time()), "items": items}, mode=0o600)
    return {"ok": True, "purged": recycle_id, "remaining": len(items)}


# ---------------------------------------------------------------------------
# 3. Quota History Ring-Buffer & Depletion ETA Forecast
# ---------------------------------------------------------------------------
USAGE_WINDOW_7D_SEC = 7 * 86400
QUOTA_HISTORY_RETENTION_SEC = USAGE_WINDOW_7D_SEC + 7200
MAX_HISTORY_POINTS = 1440
MAX_SWITCH_HISTORY_ITEMS = 2000
_TZ_CST = timezone(timedelta(hours=8))


def _prune_quota_points_7d(arr: list[dict[str, Any]], now: int) -> list[dict[str, Any]]:
    cutoff = now - QUOTA_HISTORY_RETENTION_SEC
    kept = [p for p in arr if isinstance(p, dict) and int(p.get("ts") or 0) >= cutoff]
    if len(kept) > MAX_HISTORY_POINTS:
        kept = kept[-MAX_HISTORY_POINTS:]
    return kept


def record_quota_snapshots(root: Path, cap_accts: dict[str, Any], *, now_ts: float | None = None) -> None:
    now = int(now_ts or time.time())
    hpath = _state_dir(root) / "quota-history.json"
    doc = _load_json(hpath, {})
    raw_map = doc.get("accounts") if isinstance(doc, dict) and isinstance(doc.get("accounts"), dict) else {}
    series_map: dict[str, list[dict[str, Any]]] = {}
    changed = False

    for existing_acct, existing_arr in raw_map.items():
        if isinstance(existing_arr, list):
            pruned = _prune_quota_points_7d(existing_arr, now)
            if len(pruned) != len(existing_arr):
                changed = True
            if pruned:
                series_map[str(existing_acct)] = pruned

    for acct, cap in cap_accts.items():
        if not isinstance(cap, dict) or cap.get("quota_stale"):
            continue
        qs = cap.get("quota_summary") if isinstance(cap.get("quota_summary"), dict) else {}
        if not qs:
            continue
        pt = {
            "ts": int(cap.get("quota_updated_at") or now),
            "g5": qs.get("gemini_5h"),
            "gw": qs.get("gemini_weekly"),
            "c5": qs.get("claude_5h"),
            "cw": qs.get("claude_weekly"),
            "g5_r": qs.get("gemini_5h_reset_at"),
            "gw_r": qs.get("gemini_weekly_reset_at"),
            "c5_r": qs.get("claude_5h_reset_at"),
            "cw_r": qs.get("claude_weekly_reset_at"),
        }
        if all(pt[k] is None for k in ("g5", "gw", "c5", "cw")):
            continue
        if int(pt["ts"]) < now - QUOTA_HISTORY_RETENTION_SEC:
            continue
        arr = list(series_map.get(acct) or [])
        if arr:
            last = arr[-1]
            same_vals = all(last.get(k) == pt[k] for k in ("g5", "gw", "c5", "cw"))
            if int(pt["ts"]) <= int(last.get("ts") or 0):
                continue
            if same_vals and (int(pt["ts"]) - int(last.get("ts") or 0)) < 900:
                continue
        arr.append(pt)
        series_map[acct] = _prune_quota_points_7d(arr, now)
        changed = True

    if changed:
        _atomic_save_json(hpath, {"updated_at": now, "accounts": series_map}, mode=0o644)


def _window_burn_forecast(points: list[dict[str, Any]], val_key: str, rst_key: str, now: int) -> dict[str, Any] | None:
    valid = [p for p in points if isinstance(p.get(val_key), (int, float)) and isinstance(p.get("ts"), (int, float))]
    if not valid:
        return None
    cur = valid[-1]
    cur_pct = float(cur[val_key])
    cur_rst = int(cur.get(rst_key) or 0) or None
    if cur_pct <= 0.0:
        return {
            "current_pct": 0.0,
            "burn_pct_per_hour": 0.0,
            "eta_sec": 0,
            "reset_at": cur_rst,
            "status": "exhausted",
        }
    if len(valid) < 2:
        return {
            "current_pct": round(cur_pct, 1),
            "burn_pct_per_hour": 0.0,
            "eta_sec": None,
            "reset_at": cur_rst,
            "status": "collecting",
        }

    # Walk backward inside the same reset cycle (stop if quota jumped up > 1.5% due to a reset)
    anchor = cur
    for prev in reversed(valid[:-1]):
        if now - int(prev["ts"]) > 48 * 3600:
            break
        p_val = float(prev[val_key])
        if p_val + 1.5 < float(anchor[val_key]):
            # A reset happened between prev and anchor
            break
        if cur_rst and prev.get(rst_key) and abs(int(prev[rst_key]) - cur_rst) > 600:
            break
        anchor = prev

    dt_sec = int(cur["ts"]) - int(anchor["ts"])
    drop = float(anchor[val_key]) - cur_pct
    if dt_sec < 120 or drop <= 0.05:
        return {
            "current_pct": round(cur_pct, 1),
            "burn_pct_per_hour": 0.0,
            "eta_sec": None,
            "reset_at": cur_rst,
            "status": "idle",
        }

    rate_per_hr = drop / (dt_sec / 3600.0)
    eta_sec = int((cur_pct / rate_per_hr) * 3600.0) if rate_per_hr > 0.01 else None
    depletes_before_reset = bool(eta_sec is not None and cur_rst and (now + eta_sec) < cur_rst)
    return {
        "current_pct": round(cur_pct, 1),
        "burn_pct_per_hour": round(rate_per_hr, 2),
        "eta_sec": eta_sec,
        "deplete_at": (now + eta_sec) if eta_sec is not None else None,
        "reset_at": cur_rst,
        "depletes_before_reset": depletes_before_reset,
        "status": "risk_before_reset" if depletes_before_reset else "safe_until_reset",
    }


def _fmt_dur_short(sec: int | None) -> str:
    if sec is None or sec <= 0:
        return "0m"
    if sec >= 86400:
        return f"{sec // 86400}d{(sec % 86400) // 3600}h"
    if sec >= 3600:
        return f"{sec // 3600}h{(sec % 3600) // 60}m"
    return f"{max(1, sec // 60)}m"


def compute_forecasts(root: Path, *, now_ts: float | None = None) -> dict[str, dict[str, Any]]:
    now = int(now_ts or time.time())
    doc = _load_json(_state_dir(root) / "quota-history.json", {})
    series_map = doc.get("accounts") if isinstance(doc, dict) and isinstance(doc.get("accounts"), dict) else {}
    out: dict[str, dict[str, Any]] = {}
    for acct, pts in series_map.items():
        if not isinstance(pts, list) or not pts:
            continue
        g5 = _window_burn_forecast(pts, "g5", "g5_r", now)
        gw = _window_burn_forecast(pts, "gw", "gw_r", now)
        c5 = _window_burn_forecast(pts, "c5", "c5_r", now)
        cw = _window_burn_forecast(pts, "cw", "cw_r", now)
        parts: list[str] = []
        risk = False
        for lbl, wf in (("G·5h", g5), ("G·周", gw), ("C·5h", c5), ("C·周", cw)):
            if not wf or not wf.get("burn_pct_per_hour"):
                continue
            eta_txt = _fmt_dur_short(wf.get("eta_sec"))
            if wf.get("depletes_before_reset"):
                risk = True
                parts.append(f"{lbl} -{wf['burn_pct_per_hour']}%/h (预计 {eta_txt} 耗尽·早于重置)")
            else:
                parts.append(f"{lbl} -{wf['burn_pct_per_hour']}%/h (~{eta_txt}·可撑到重置)")
        out[acct] = {
            "samples": len(pts),
            "risk_before_reset": risk,
            "headline": " | ".join(parts[:2]) if parts else ("采样积累中" if len(pts) < 2 else "近期无明显消耗"),
            "windows": {"gemini_5h": g5, "gemini_weekly": gw, "claude_5h": c5, "claude_weekly": cw},
        }
    return out


# ---------------------------------------------------------------------------
# 4. Automation Config & Smart Quota-Aware Pool Router
# ---------------------------------------------------------------------------
DEFAULT_AUTOMATION_CONFIG: dict[str, Any] = {
    "auto_refresh_enabled": True,
    "auto_refresh_minutes": 30,
    "auto_refresh_scope": "ok_and_cooldown",
    "last_auto_refresh_at": 0,
    "router_policy": {
        "family": "both",
        "allowed_tiers": ["pro_paid"],
        "require_paid_pro_4lines": True,
        "include_ultra": False,
        "gemini_enabled": True,
        "gemini_5h_threshold": 10.0,
        "gemini_weekly_threshold": 5.0,
        "claude_enabled": True,
        "claude_5h_threshold": 10.0,
        "claude_weekly_threshold": 5.0,
        "block_weekly_trap": True,
        "weekly_reset_first": False,
        "allowed_groups": [],
        "blocked_groups": ["dead账号", "需要修复"],
    },
    "auto_switch_policy": {
        "enabled": False,
        "check_interval_minutes": 3,
        "wait_idle": True,
        "on_quota_error": True,
        "resume_interrupted": True,
        "refresh_all_on_switch": True,
        "cooldown_sec": 120,
    },
    "wakeup_policy": {
        "enabled": False,
        "times": ["08:30", "13:45"],
        "on_5h_reset_idle": True,
        "min_weekly_pct": 15.0,
        "target_accounts": [],
        "target_groups": [],
        "prompt": "Reply with the single word OK.",
        "last_slot_fired": "",
    },
}


def _num_or(val: Any, default: float) -> float:
    if val is None or val == "":
        return float(default)
    try:
        return float(val)
    except (TypeError, ValueError):
        return float(default)


def _canonical_email(email: str) -> str:
    raw = str(email or "").strip().lower()
    if "@" not in raw:
        return raw
    local, dom = raw.split("@", 1)
    if dom in ("gmail.com", "googlemail.com"):
        local = local.split("+", 1)[0].replace(".", "")
        dom = "gmail.com"
    return f"{local}@{dom}"


ALLOWED_TIER_KEYS: tuple[str, ...] = ("pro_unpaid", "pro_paid", "ultra")
TIER_LABELS: dict[str, str] = {
    "pro_unpaid": "Pro (unpaid)",
    "pro_paid": "Pro paid",
    "ultra": "Ultra",
    "standard": "Standard / Free",
}


def classify_account_tier(cap: dict[str, Any] | None) -> str:
    """Classify an Antigravity account into pro_unpaid, pro_paid, ultra, or standard."""
    c = cap if isinstance(cap, dict) else {}
    sub_tier = str(c.get("subscription_tier") or "").strip().lower()
    legacy_tier = str(c.get("tier") or "").strip().lower()
    if not sub_tier and legacy_tier:
        sub_tier = legacy_tier
    if not sub_tier:
        return "standard"
    if any(x in sub_tier for x in ("standard", "free", "legacy", "unauthenticated", "disabled")):
        return "standard"
    if "ultra" in sub_tier:
        return "ultra"
    if "pro" in sub_tier or "plus" in sub_tier:
        if "plus" in sub_tier:
            return "pro_unpaid"
        qs = c.get("quota_summary") if isinstance(c.get("quota_summary"), dict) else {}
        has_4 = all(isinstance(qs.get(k), (int, float)) for k in ("gemini_5h", "gemini_weekly", "claude_5h", "claude_weekly"))
        if has_4:
            return "pro_paid"
        if "standard-10m" in legacy_tier or qs.get("has_claude") is False:
            return "pro_unpaid"
        if any(isinstance(qs.get(k), (int, float)) for k in ("gemini_5h", "gemini_weekly")) and not any(
            isinstance(qs.get(k), (int, float)) for k in ("claude_5h", "claude_weekly")
        ):
            return "pro_unpaid"
        avail_cnt = len(c.get("available_models") or [])
        if avail_cnt > 12 or "23m" in legacy_tier:
            return "pro_paid"
        return "pro_unpaid"
    return "standard"


def _normalize_allowed_tiers(pol: dict[str, Any] | None) -> list[str]:
    p = pol if isinstance(pol, dict) else {}
    raw = p.get("allowed_tiers")
    if isinstance(raw, (list, tuple, set)):
        cleaned: list[str] = []
        for x in raw:
            t = str(x or "").strip().lower()
            if t in ALLOWED_TIER_KEYS and t not in cleaned:
                cleaned.append(t)
        return cleaned
    req_pro4 = bool(p.get("require_paid_pro_4lines", True))
    inc_ultra = bool(p.get("include_ultra", False))
    if not req_pro4:
        return ["pro_unpaid", "pro_paid", "ultra"] if inc_ultra else ["pro_unpaid", "pro_paid"]
    return ["pro_paid", "ultra"] if inc_ultra else ["pro_paid"]


def _merge_router_policy(base: dict[str, Any], override: dict[str, Any] | None) -> dict[str, Any]:
    pol = dict(base)
    if isinstance(override, dict):
        pol.update(override)
        if "allowed_tiers" in override and isinstance(override.get("allowed_tiers"), (list, tuple, set)):
            tiers = _normalize_allowed_tiers({"allowed_tiers": override.get("allowed_tiers")})
            pol["allowed_tiers"] = tiers
            pol["include_ultra"] = "ultra" in tiers
            pol["require_paid_pro_4lines"] = bool(tiers) and ("pro_unpaid" not in tiers)
        elif "require_paid_pro_4lines" in override or "include_ultra" in override:
            tiers = _normalize_allowed_tiers({
                "require_paid_pro_4lines": pol.get("require_paid_pro_4lines", True),
                "include_ultra": pol.get("include_ultra", False),
            })
            pol["allowed_tiers"] = tiers
            pol["include_ultra"] = "ultra" in tiers
            pol["require_paid_pro_4lines"] = bool(tiers) and ("pro_unpaid" not in tiers)
        else:
            pol["allowed_tiers"] = _normalize_allowed_tiers(pol)
    else:
        pol["allowed_tiers"] = _normalize_allowed_tiers(pol)
    return pol


def load_automation_config(root: Path) -> dict[str, Any]:
    p = _state_dir(root) / "antigravity_automation.json"
    saved = _load_json(p, {})
    out = json.loads(json.dumps(DEFAULT_AUTOMATION_CONFIG))
    if isinstance(saved, dict):
        for k in ("auto_refresh_enabled", "auto_refresh_minutes", "auto_refresh_scope", "last_auto_refresh_at"):
            if k in saved:
                out[k] = saved[k]
        if isinstance(saved.get("router_policy"), dict):
            out["router_policy"].update(saved["router_policy"])
        if isinstance(saved.get("auto_switch_policy"), dict):
            out["auto_switch_policy"].update(saved["auto_switch_policy"])
        if isinstance(saved.get("wakeup_policy"), dict):
            out["wakeup_policy"].update(saved["wakeup_policy"])
    saved_rpol = (saved.get("router_policy") if isinstance(saved, dict) and isinstance(saved.get("router_policy"), dict) else {})
    if "allowed_tiers" in saved_rpol and isinstance(saved_rpol.get("allowed_tiers"), (list, tuple, set)):
        eff_tiers = _normalize_allowed_tiers({"allowed_tiers": saved_rpol.get("allowed_tiers")})
    else:
        eff_tiers = _normalize_allowed_tiers({
            "require_paid_pro_4lines": out["router_policy"].get("require_paid_pro_4lines", True),
            "include_ultra": out["router_policy"].get("include_ultra", False),
        })
    out["router_policy"]["allowed_tiers"] = eff_tiers
    out["router_policy"]["include_ultra"] = "ultra" in eff_tiers
    out["router_policy"]["require_paid_pro_4lines"] = bool(eff_tiers) and ("pro_unpaid" not in eff_tiers)
    if out["router_policy"].get("allowed_groups") is None:
        out["router_policy"]["allowed_groups"] = []
    if out["router_policy"].get("blocked_groups") is None:
        out["router_policy"]["blocked_groups"] = list(DEFAULT_AUTOMATION_CONFIG["router_policy"]["blocked_groups"])
    out["auto_refresh_minutes"] = max(5, min(720, int(out.get("auto_refresh_minutes") or 30)))
    asw = out["auto_switch_policy"]
    asw["check_interval_minutes"] = max(1, min(60, int(asw.get("check_interval_minutes") or 3)))
    asw["cooldown_sec"] = max(30, min(3600, int(asw.get("cooldown_sec") or 120)))
    return out


def save_automation_config(root: Path, patch: dict[str, Any]) -> dict[str, Any]:
    cur = load_automation_config(root)
    for k in ("auto_refresh_enabled", "auto_refresh_minutes", "auto_refresh_scope", "last_auto_refresh_at"):
        if k in patch:
            cur[k] = patch[k]
    if isinstance(patch.get("router_policy"), dict):
        prp = patch["router_policy"]
        cur["router_policy"].update(prp)
        if "allowed_tiers" in prp and isinstance(prp.get("allowed_tiers"), (list, tuple, set)):
            tiers = _normalize_allowed_tiers({"allowed_tiers": prp.get("allowed_tiers")})
        elif "require_paid_pro_4lines" in prp or "include_ultra" in prp:
            tiers = _normalize_allowed_tiers({
                "require_paid_pro_4lines": cur["router_policy"].get("require_paid_pro_4lines", True),
                "include_ultra": cur["router_policy"].get("include_ultra", False),
            })
        else:
            tiers = _normalize_allowed_tiers(cur["router_policy"])
        cur["router_policy"]["allowed_tiers"] = tiers
        cur["router_policy"]["include_ultra"] = "ultra" in tiers
        cur["router_policy"]["require_paid_pro_4lines"] = bool(tiers) and ("pro_unpaid" not in tiers)
    if isinstance(patch.get("auto_switch_policy"), dict):
        cur["auto_switch_policy"].update(patch["auto_switch_policy"])
    if isinstance(patch.get("wakeup_policy"), dict):
        cur["wakeup_policy"].update(patch["wakeup_policy"])
    cur["auto_refresh_minutes"] = max(5, min(720, int(cur.get("auto_refresh_minutes") or 30)))
    asw = cur["auto_switch_policy"]
    asw["check_interval_minutes"] = max(1, min(60, int(asw.get("check_interval_minutes") or 3)))
    asw["cooldown_sec"] = max(30, min(3600, int(asw.get("cooldown_sec") or 120)))
    cur["updated_at"] = int(time.time())
    _atomic_save_json(_state_dir(root) / "antigravity_automation.json", cur, mode=0o644)
    return cur


def is_paid_pro_4lines_cap(cap: dict[str, Any], *, include_ultra: bool = False) -> tuple[bool, str]:
    """Verify account is a paid Pro (or optionally Ultra) tier with full 4 quota lines (Gemini 5h/wk + Claude 5h/wk)."""
    sub_tier = str(cap.get("subscription_tier") or "").strip().lower()
    legacy_tier = str(cap.get("tier") or "").strip().lower()
    if not sub_tier and legacy_tier:
        sub_tier = legacy_tier
    if not sub_tier:
        return False, "missing_subscription_tier"
    if any(x in sub_tier for x in ("standard", "free", "legacy")):
        return False, f"non_paid_tier:{sub_tier}"
    is_ultra = "ultra" in sub_tier
    is_pro = "pro" in sub_tier
    if is_ultra and not include_ultra:
        return False, f"ultra_excluded:{sub_tier}"
    if not (is_pro or is_ultra):
        return False, f"unsupported_tier:{sub_tier}"

    qs = cap.get("quota_summary") if isinstance(cap.get("quota_summary"), dict) else {}
    g5 = qs.get("gemini_5h")
    gw = qs.get("gemini_weekly")
    c5 = qs.get("claude_5h")
    cw = qs.get("claude_weekly")
    has_4 = all(isinstance(v, (int, float)) for v in (g5, gw, c5, cw))
    if not has_4:
        return False, "missing_4_quota_lines"
    return True, "ok"


def detect_shared_quota_clusters(cap_accts: dict[str, Any]) -> dict[str, list[str]]:
    """Identify enabled accounts sharing exact Google-side reset timestamps (e.g. Google One Family groups)."""
    if not isinstance(cap_accts, dict):
        return {}
    buckets: dict[tuple[int, int, int], list[str]] = {}
    for acct_name, cap in cap_accts.items():
        if not isinstance(cap, dict) or cap.get("enabled") is False:
            continue
        qs = cap.get("quota_summary") if isinstance(cap.get("quota_summary"), dict) else {}
        if not qs:
            continue
        g5_r = int(qs.get("gemini_5h_reset_at") or 0)
        gw_r = int(qs.get("gemini_weekly_reset_at") or 0)
        cw_r = int(qs.get("claude_weekly_reset_at") or 0)
        pos = sum(1 for t in (g5_r, gw_r, cw_r) if t > 0)
        if pos < 2 or gw_r <= 0:
            continue
        sig = (g5_r, gw_r, cw_r)
        buckets.setdefault(sig, []).append(str(acct_name))
    out: dict[str, list[str]] = {}
    for members in buckets.values():
        if len(members) > 1:
            sorted_m = sorted(members)
            for m in sorted_m:
                out[m] = [x for x in sorted_m if x != m]
    return out


def resolve_account_by_identity(root: Path, *, account: str = "", email: str = "") -> str:
    bdir = _bot_dir(root)
    cfg = _load_json(bdir / "config.json", {})
    accounts = [a for a in (cfg.get("accounts") or []) if isinstance(a, dict) and a.get("name")]
    req_acct = str(account or "").strip()
    if req_acct:
        for a in accounts:
            if str(a["name"]) == req_acct:
                return req_acct
    req_ce = _canonical_email(email)
    if req_ce:
        for a in accounts:
            if _canonical_email(str(a.get("email") or "")) == req_ce:
                return str(a["name"])
        cap_accts = (_load_json(bdir / "state" / "account-capabilities.json", {}).get("accounts") or {})
        for a in accounts:
            nm = str(a["name"])
            c_em = str((cap_accts.get(nm) or {}).get("email") or "")
            if _canonical_email(c_em) == req_ce:
                return nm
    return ""


def _evaluate_single_account(
    name: str,
    acct_cfg: dict[str, Any] | None,
    st_rec: dict[str, Any],
    cap: dict[str, Any],
    tok_exists: bool,
    pol: dict[str, Any],
    req_family: str,
    now: float,
    *,
    ignore_allowed_groups: bool = False,
    acct_group: str | None = None,
    active_keep_only: bool = False,
    reject_stale: bool = False,
    max_quota_age_sec: float = 0.0,
) -> dict[str, Any]:
    email = str((acct_cfg or {}).get("email") or cap.get("email") or "")
    cgrp = str(acct_group if acct_group is not None else ((acct_cfg or {}).get("group") or "")).strip()
    tier = str(cap.get("subscription_tier") or cap.get("tier") or "")
    acct_tier_type = classify_account_tier(cap)
    acct_tier_label = TIER_LABELS.get(acct_tier_type, acct_tier_type)
    qs = cap.get("quota_summary") if isinstance(cap.get("quota_summary"), dict) else {}
    g5 = qs.get("gemini_5h")
    gw = qs.get("gemini_weekly")
    c5 = qs.get("claude_5h")
    cw = qs.get("claude_weekly")

    def _fail(reason: str) -> dict[str, Any]:
        return {
            "ok": False,
            "account": name,
            "email": email,
            "custom_group": cgrp,
            "tier": tier,
            "account_tier_type": acct_tier_type,
            "account_tier_label": acct_tier_label,
            "is_paid_pro_4lines": is_paid_pro_4lines_cap(cap, include_ultra=bool(pol.get("include_ultra", False)))[0],
            "gemini_ok": False,
            "claude_ok": False,
            "gemini_5h": g5,
            "gemini_weekly": gw,
            "claude_5h": c5,
            "claude_weekly": cw,
            "reason": reason,
        }

    if not acct_cfg:
        return _fail("not_in_pool")
    if acct_cfg.get("enabled", True) is False:
        return _fail("disabled")
    allowed_groups = {str(g).strip() for g in (pol.get("allowed_groups") or []) if str(g).strip()}
    blocked_groups = pol.get("blocked_groups")
    if blocked_groups is None:
        blocked_groups = DEFAULT_AUTOMATION_CONFIG["router_policy"]["blocked_groups"]
    if not active_keep_only and _is_blocked_group(cgrp, blocked_groups, allowed_groups):
        return _fail(f"blocked_group:{cgrp}")
    if not active_keep_only and not ignore_allowed_groups and allowed_groups:
        in_allowed = (cgrp in allowed_groups) or ("__ungrouped__" in allowed_groups and not cgrp)
        if not in_allowed:
            return _fail(f"group_filtered:{cgrp or '未分组'}")
    if not tok_exists:
        return _fail("missing_token")

    st_state = str(st_rec.get("state") or "ok").lower()
    st_until = float(st_rec.get("until") or 0)
    if st_state in ("invalid", "auth", "banned", "logged_out", "disabled"):
        return _fail(f"state:{st_state}")
    if not active_keep_only and st_until > now and st_state not in ("ok", ""):
        return _fail(f"cooldown:{int(st_until - now)}s")

    err_code = str(cap.get("quota_error_code") or "")
    fatal_err_codes = ("TOS_VIOLATION", "VALIDATION_REQUIRED", "UNSUPPORTED_LOCATION", "INVALID_GRANT", "SUBSCRIPTION_REQUIRED")
    if err_code in fatal_err_codes or (not active_keep_only and cap.get("account_ineligible")):
        return _fail(err_code or "ineligible")
    if active_keep_only and err_code == "INELIGIBLE" and not isinstance(g5, (int, float)) and not isinstance(c5, (int, float)):
        return _fail("INELIGIBLE")
    if reject_stale and not active_keep_only:
        if cap.get("quota_stale"):
            return _fail(f"stale_quota:{cap.get('quota_stale_reason') or 'refresh_failed'}")
        if max_quota_age_sec > 0:
            q_upd = float(cap.get("quota_updated_at") or 0)
            if q_upd <= 0 or (now - q_upd) > max_quota_age_sec:
                return _fail("stale_quota:expired")

    allowed_tiers = _normalize_allowed_tiers(pol)
    inc_ultra = "ultra" in allowed_tiers
    pro4_ok, pro4_why = is_paid_pro_4lines_cap(cap, include_ultra=inc_ultra)
    if not active_keep_only:
        if not allowed_tiers:
            return _fail("no_allowed_tiers")
        if acct_tier_type not in allowed_tiers:
            if not pro4_ok and pro4_why in ("missing_4_quota_lines",) and acct_tier_type == "pro_unpaid":
                return _fail(pro4_why)
            if not pro4_ok and (pro4_why.startswith("non_paid_tier:") or pro4_why.startswith("ultra_excluded:")):
                return _fail(pro4_why)
            return _fail(f"tier_filtered:{acct_tier_type}")

    g_5h_th = _num_or(pol.get("gemini_5h_threshold"), 10.0)
    g_wk_th = _num_or(pol.get("gemini_weekly_threshold"), 5.0)
    c_5h_th = _num_or(pol.get("claude_5h_threshold"), 10.0)
    c_wk_th = _num_or(pol.get("claude_weekly_threshold"), 5.0)
    block_trap = bool(pol.get("block_weekly_trap", True))

    def _fam_ok(p5: Any, pw: Any, th5: float, thw: float) -> bool:
        if not isinstance(p5, (int, float)) and not isinstance(pw, (int, float)):
            return False
        v5 = float(p5 if isinstance(p5, (int, float)) else 100.0)
        vw = float(pw if isinstance(pw, (int, float)) else 100.0)
        if active_keep_only and (v5 <= 0.0 or vw <= 0.0):
            return False
        if block_trap and vw <= 0.0:
            return False
        return v5 >= th5 and vw >= thw

    g_ok = bool(pol.get("gemini_enabled", True)) and _fam_ok(g5, gw, g_5h_th, g_wk_th)
    c_ok = bool(pol.get("claude_enabled", True)) and _fam_ok(c5, cw, c_5h_th, c_wk_th)

    if req_family == "gemini" and not g_ok:
        res = _fail(f"gemini_below_threshold({g5}/{gw})")
        res["claude_ok"] = c_ok
        return res
    if req_family == "claude" and not c_ok:
        res = _fail(f"claude_below_threshold({c5}/{cw})")
        res["gemini_ok"] = g_ok
        return res
    if req_family == "both" and not (g_ok and c_ok):
        res = _fail(f"both_required(G={g_ok}:{g5}/{gw},C={c_ok}:{c5}/{cw})")
        res["gemini_ok"] = g_ok
        res["claude_ok"] = c_ok
        return res
    if req_family == "any" and not (g_ok or c_ok):
        return _fail(f"all_families_below_threshold(G={g5}/{gw},C={c5}/{cw})")

    return {
        "ok": True,
        "account": name,
        "email": email,
        "custom_group": cgrp,
        "tier": tier,
        "account_tier_type": acct_tier_type,
        "account_tier_label": acct_tier_label,
        "is_paid_pro_4lines": pro4_ok,
        "gemini_ok": g_ok,
        "claude_ok": c_ok,
        "gemini_5h": g5,
        "gemini_weekly": gw,
        "claude_5h": c5,
        "claude_weekly": cw,
        "reason": "ok",
    }


def evaluate_account_against_policy(
    root: Path,
    *,
    account: str = "",
    email: str = "",
    family: str = "",
    override_policy: dict[str, Any] | None = None,
    now_ts: float | None = None,
    ignore_allowed_groups: bool = False,
    active_keep_only: bool = False,
) -> dict[str, Any]:
    auto_cfg = load_automation_config(root)
    pol = _merge_router_policy(auto_cfg["router_policy"], override_policy)
    req_family = (family or str(pol.get("family") or "both")).strip().lower()
    if req_family not in ("any", "gemini", "claude", "both"):
        req_family = "both"

    resolved = resolve_account_by_identity(root, account=account, email=email)
    bdir = _bot_dir(root)
    cfg = _load_json(bdir / "config.json", {})
    st_accts = (_load_json(bdir / "state" / "accounts-status.json", {}).get("accounts") or {})
    cap_accts = (_load_json(bdir / "state" / "account-capabilities.json", {}).get("accounts") or {})
    now = float(now_ts or time.time())
    if not resolved:
        return {
            "ok": False,
            "account": account or "",
            "email": email or "",
            "reason": "account_not_found_in_pool",
            "is_paid_pro_4lines": False,
        }
    acct_map = load_account_group_map(root)
    acct_cfg = next((a for a in (cfg.get("accounts") or []) if isinstance(a, dict) and a.get("name") == resolved), None)
    tok_exists = (bdir / "homes" / resolved / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").is_file()
    return _evaluate_single_account(
        resolved,
        acct_cfg,
        st_accts.get(resolved) if isinstance(st_accts.get(resolved), dict) else {},
        cap_accts.get(resolved) if isinstance(cap_accts.get(resolved), dict) else {},
        tok_exists,
        pol,
        req_family,
        now,
        ignore_allowed_groups=ignore_allowed_groups,
        acct_group=_resolve_account_group(acct_cfg, acct_map, resolved),
        active_keep_only=active_keep_only,
    )


def _account_recovery_reset_ts(qs: dict[str, Any], pol: dict[str, Any]) -> tuple[bool, float]:
    """Return (is_currently_zero_blocked, earliest_recovery_reset_ts) for an account under router_policy."""
    req_fam = str(pol.get("family") or "both").strip().lower()
    block_trap = bool(pol.get("block_weekly_trap", True))
    g_5h_th = _num_or(pol.get("gemini_5h_threshold"), 10.0)
    g_wk_th = _num_or(pol.get("gemini_weekly_threshold"), 5.0)
    c_5h_th = _num_or(pol.get("claude_5h_threshold"), 10.0)
    c_wk_th = _num_or(pol.get("claude_weekly_threshold"), 5.0)

    def _fam_need_reset(p5: Any, pw: Any, r5: Any, rw: Any, th5: float, thw: float) -> tuple[bool, float]:
        if not isinstance(p5, (int, float)) or not isinstance(pw, (int, float)):
            return False, 0.0
        v5, vw = float(p5), float(pw)
        ts5 = float(r5) if isinstance(r5, (int, float)) and float(r5) > 0 else 0.0
        tsw = float(rw) if isinstance(rw, (int, float)) and float(rw) > 0 else 0.0
        wk_bad = (vw <= 0.0) if block_trap else (vw < thw)
        h5_bad = (v5 < th5) or (v5 <= 0.0)
        if not wk_bad and not h5_bad:
            return False, 0.0
        if wk_bad and h5_bad:
            return True, max(ts5, tsw)
        if wk_bad:
            return True, tsw
        return True, ts5

    g_blocked, g_rst = _fam_need_reset(
        qs.get("gemini_5h"), qs.get("gemini_weekly"),
        qs.get("gemini_5h_reset_at"), qs.get("gemini_weekly_reset_at"),
        g_5h_th, g_wk_th,
    )
    c_blocked, c_rst = _fam_need_reset(
        qs.get("claude_5h"), qs.get("claude_weekly"),
        qs.get("claude_5h_reset_at"), qs.get("claude_weekly_reset_at"),
        c_5h_th, c_wk_th,
    )
    if req_fam == "gemini":
        return g_blocked, g_rst
    if req_fam == "claude":
        return c_blocked, c_rst
    if req_fam == "any":
        if not (g_blocked and c_blocked):
            return False, 0.0
        cands = [t for t in (g_rst, c_rst) if t > 0]
        return True, (min(cands) if cands else 0.0)
    # req_fam == "both"
    if not (g_blocked or c_blocked):
        return False, 0.0
    needed = []
    if g_blocked and g_rst > 0:
        needed.append(g_rst)
    if c_blocked and c_rst > 0:
        needed.append(c_rst)
    return True, (max(needed) if needed else 0.0)


def compute_next_pool_reset_info(
    root: Path,
    *,
    exclude_accounts: list[str] | None = None,
    override_policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Inspect enabled non-blocked pool accounts to find accounts already past reset time and the earliest upcoming reset."""
    auto_cfg = load_automation_config(root)
    pol = _merge_router_policy(auto_cfg["router_policy"], override_policy)
    excl = set(exclude_accounts or [])
    bdir = _bot_dir(root)
    cfg = _load_json(bdir / "config.json", {})
    acct_map = load_account_group_map(root)
    st_accts = (_load_json(bdir / "state" / "accounts-status.json", {}).get("accounts") or {})
    cap_accts = (_load_json(bdir / "state" / "account-capabilities.json", {}).get("accounts") or {})
    allowed_groups = {str(g).strip() for g in (pol.get("allowed_groups") or []) if str(g).strip()}
    blocked_groups = pol.get("blocked_groups")
    if blocked_groups is None:
        blocked_groups = DEFAULT_AUTOMATION_CONFIG["router_policy"]["blocked_groups"]
    allowed_tiers = _normalize_allowed_tiers(pol)
    now = time.time()

    due_now: list[str] = []
    earliest_ts = 0.0
    earliest_acct = ""

    for a in cfg.get("accounts") or []:
        if not isinstance(a, dict) or not a.get("name"):
            continue
        name = str(a["name"])
        if name in excl or a.get("enabled", True) is False:
            continue
        cgrp = _resolve_account_group(a, acct_map, name)
        if _is_blocked_group(cgrp, blocked_groups, allowed_groups):
            continue
        if allowed_groups:
            in_allowed = (cgrp in allowed_groups) or ("__ungrouped__" in allowed_groups and not cgrp)
            if not in_allowed:
                continue
        st_rec = st_accts.get(name) if isinstance(st_accts.get(name), dict) else {}
        if str(st_rec.get("state") or "ok").lower() in ("banned", "logged_out", "disabled"):
            continue
        cap = cap_accts.get(name) if isinstance(cap_accts.get(name), dict) else {}
        if cap.get("account_ineligible"):
            continue
        if cap and allowed_tiers and classify_account_tier(cap) not in allowed_tiers:
            continue
        qs = cap.get("quota_summary") if isinstance(cap.get("quota_summary"), dict) else {}
        if not qs:
            continue
        is_blocked, rst_ts = _account_recovery_reset_ts(qs, pol)
        if not is_blocked or rst_ts <= 0:
            continue
        if rst_ts <= now + 5.0:
            due_now.append(name)
        elif earliest_ts <= 0 or rst_ts < earliest_ts:
            earliest_ts = rst_ts
            earliest_acct = name

    return {
        "next_reset_at": int(earliest_ts) if earliest_ts > 0 else 0,
        "next_reset_in_sec": max(0, int(earliest_ts - now)) if earliest_ts > 0 else None,
        "next_reset_account": earliest_acct,
        "due_now_accounts": due_now,
    }


def select_smart_refresh_accounts(
    root: Path,
    *,
    exclude_accounts: list[str] | None = None,
    override_policy: dict[str, Any] | None = None,
    skip_fresh_unreset_zero: bool = False,
) -> list[str]:
    """Return enabled, non-blocked, potentially eligible accounts to refresh before smart switching, prioritized by reset readiness."""
    auto_cfg = load_automation_config(root)
    pol = _merge_router_policy(auto_cfg["router_policy"], override_policy)
    excl = set(exclude_accounts or [])

    bdir = _bot_dir(root)
    cfg = _load_json(bdir / "config.json", {})
    acct_map = load_account_group_map(root)
    st_accts = (_load_json(bdir / "state" / "accounts-status.json", {}).get("accounts") or {})
    cap_accts = (_load_json(bdir / "state" / "account-capabilities.json", {}).get("accounts") or {})

    allowed_groups = {str(g).strip() for g in (pol.get("allowed_groups") or []) if str(g).strip()}
    blocked_groups = pol.get("blocked_groups")
    if blocked_groups is None:
        blocked_groups = DEFAULT_AUTOMATION_CONFIG["router_policy"]["blocked_groups"]
    allowed_tiers = _normalize_allowed_tiers(pol)
    now = time.time()

    scored_targets: list[tuple[int, float, int, str]] = []
    for idx, a in enumerate(cfg.get("accounts") or []):
        if not isinstance(a, dict) or not a.get("name"):
            continue
        name = str(a["name"])
        if name in excl or a.get("enabled", True) is False:
            continue
        cgrp = _resolve_account_group(a, acct_map, name)
        if _is_blocked_group(cgrp, blocked_groups, allowed_groups):
            continue
        if allowed_groups:
            in_allowed = (cgrp in allowed_groups) or ("__ungrouped__" in allowed_groups and not cgrp)
            if not in_allowed:
                continue
        tok_p = bdir / "homes" / name / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
        if not tok_p.is_file():
            continue

        cap = cap_accts.get(name) if isinstance(cap_accts.get(name), dict) else {}
        err_code = str(cap.get("quota_error_code") or "")
        st_rec = st_accts.get(name) if isinstance(st_accts.get(name), dict) else {}
        st_state = str(st_rec.get("state") or "ok").lower()
        st_det = str(st_rec.get("detail") or "").lower()
        if st_state in ("banned", "logged_out", "disabled"):
            continue
        if st_state in ("invalid", "auth") and any(
            k in st_det for k in ("invalid_grant", "refresh_token_invalidated", "token_revoked", "tos_violation", "dead", "do_not_enroll", "ineligible")
        ):
            continue
        if err_code in ("TOS_VIOLATION", "VALIDATION_REQUIRED", "UNSUPPORTED_LOCATION", "SUBSCRIPTION_REQUIRED") or cap.get("account_ineligible"):
            continue
        # Only skip INVALID_GRANT if confirmed by Google OAuth refresh recently; never let a stale/false CLI "please sign in" permanently hide a healthy account!
        q_upd = float(cap.get("quota_updated_at") or 0)
        if err_code == "INVALID_GRANT" and bool(cap.get("oauth_refresh_dead")) and (now - q_upd) < 1800.0:
            continue

        qs = cap.get("quota_summary") if isinstance(cap.get("quota_summary"), dict) else {}
        if cap and allowed_tiers:
            c_tier_type = classify_account_tier(cap)
            if (cap.get("subscription_tier") or cap.get("tier")) and c_tier_type not in allowed_tiers:
                continue

        is_blocked, rst_ts = _account_recovery_reset_ts(qs, pol) if qs else (False, 0.0)
        is_stale_or_err = bool(cap.get("quota_stale") or err_code or not qs)
        if (
            skip_fresh_unreset_zero
            and not is_stale_or_err
            and is_blocked
            and rst_ts > (now + 90.0)
            and q_upd > 0
            and (now - q_upd) < 240.0
        ):
            continue

        # Priority: 0 = reset window already due/imminent, 1 = positive/healthy quota, 2 = stale/errored/unprobed, 3 = still-blocked waiting for future reset
        if is_blocked and 0 < rst_ts <= (now + 90.0):
            prio = 0
        elif qs and not is_blocked and not is_stale_or_err:
            prio = 1
        elif is_stale_or_err:
            prio = 2
        else:
            prio = 3
        scored_targets.append((prio, q_upd, idx, name))

    scored_targets.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in scored_targets]


def rank_smart_candidates(
    root: Path,
    *,
    family: str = "",
    exclude_accounts: list[str] | None = None,
    override_policy: dict[str, Any] | None = None,
    prefer_account: str = "",
    reject_stale: bool = False,
    max_quota_age_sec: float = 0.0,
) -> dict[str, Any]:
    """Score & rank eligible Antigravity accounts, prioritizing fullest available quota across required lines."""
    auto_cfg = load_automation_config(root)
    pol = _merge_router_policy(auto_cfg["router_policy"], override_policy)
    req_family = (family or str(pol.get("family") or "both")).strip().lower()
    if req_family not in ("any", "gemini", "claude", "both"):
        req_family = "both"
    excl = set(exclude_accounts or [])

    bdir = _bot_dir(root)
    cfg = _load_json(bdir / "config.json", {})
    acct_map = load_account_group_map(root)
    st_accts = (_load_json(bdir / "state" / "accounts-status.json", {}).get("accounts") or {})
    cap_accts = (_load_json(bdir / "state" / "account-capabilities.json", {}).get("accounts") or {})
    now = time.time()
    shared_clusters = detect_shared_quota_clusters(cap_accts)
    excl_peers: dict[str, str] = {}
    for ex_nm in excl:
        for peer_nm in (shared_clusters.get(ex_nm) or []):
            if peer_nm not in excl:
                excl_peers[peer_nm] = ex_nm

    candidates: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for a in cfg.get("accounts") or []:
        if not isinstance(a, dict) or not a.get("name"):
            continue
        name = str(a["name"])
        if name in excl:
            skipped.append({"account": name, "reason": "excluded"})
            continue
        if name in excl_peers:
            skipped.append({"account": name, "reason": f"shared_quota_peer:{excl_peers[name]}"})
            continue
        tok_p = bdir / "homes" / name / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
        st = st_accts.get(name) if isinstance(st_accts.get(name), dict) else {}
        cap = cap_accts.get(name) if isinstance(cap_accts.get(name), dict) else {}
        ev = _evaluate_single_account(
            name,
            a,
            st,
            cap,
            tok_p.is_file(),
            pol,
            req_family,
            now,
            acct_group=_resolve_account_group(a, acct_map, name),
            reject_stale=reject_stale,
            max_quota_age_sec=max_quota_age_sec,
        )
        if not ev.get("ok"):
            skipped.append({"account": name, "reason": str(ev.get("reason") or "ineligible")})
            continue

        qs = cap.get("quota_summary") if isinstance(cap.get("quota_summary"), dict) else {}
        tier = ev["tier"]
        g5 = ev["gemini_5h"]
        gw = ev["gemini_weekly"]
        c5 = ev["claude_5h"]
        cw = ev["claude_weekly"]
        g_ok = ev["gemini_ok"]
        c_ok = ev["claude_ok"]

        # 1. Fullness-first capacity score (0..100 scale)
        g5_f = float(g5 if isinstance(g5, (int, float)) else 0.0)
        gw_f = float(gw if isinstance(gw, (int, float)) else 0.0)
        c5_f = float(c5 if isinstance(c5, (int, float)) else 0.0)
        cw_f = float(cw if isinstance(cw, (int, float)) else 0.0)

        if req_family == "both" or (g_ok and c_ok and isinstance(c5, (int, float)) and isinstance(cw, (int, float))):
            g_avg = 0.55 * g5_f + 0.45 * gw_f
            c_avg = 0.55 * c5_f + 0.45 * cw_f
            min_all = min(g5_f, gw_f, c5_f, cw_f)
            capacity_score = 0.50 * min(g_avg, c_avg) + 0.30 * ((g_avg + c_avg) / 2.0) + 0.20 * min_all
            if req_family == "any":
                capacity_score += 100.0
            rst_cands = [t for t in (qs.get("gemini_weekly_reset_at"), qs.get("claude_weekly_reset_at")) if isinstance(t, (int, float)) and t > now]
            wk_rst = min(rst_cands) if rst_cands else None
        elif req_family == "claude" or (not g_ok and c_ok):
            capacity_score = 0.45 * c5_f + 0.40 * cw_f + 0.15 * min(c5_f, cw_f)
            wk_rst = qs.get("claude_weekly_reset_at")
        else:
            capacity_score = 0.45 * g5_f + 0.40 * gw_f + 0.15 * min(g5_f, gw_f)
            wk_rst = qs.get("gemini_weekly_reset_at")

        # 2. Gentle tier preference only (never lets empty Ultra beat full Pro)
        c_tier_type = ev.get("account_tier_type") or classify_account_tier(cap)
        tier_bonus = 2.0 if c_tier_type == "ultra" else (1.0 if c_tier_type == "pro_paid" else 0.0)

        # 3. Optional mild weekly-reset-first tie-breaker (max +8 pts so 14% never beats 100%)
        urgency_bonus = 0.0
        rem_to_wk_rst = None
        if isinstance(wk_rst, (int, float)) and wk_rst > now:
            rem_to_wk_rst = int(wk_rst - now)
            if bool(pol.get("weekly_reset_first", False)):
                horizon = 7 * 86400.0
                urgency_frac = max(0.0, min(1.0, (horizon - rem_to_wk_rst) / horizon))
                urgency_bonus = round(urgency_frac * 8.0, 2)

        total_score = round(capacity_score + tier_bonus + urgency_bonus, 2)
        candidates.append({
            "account": name,
            "email": ev["email"],
            "custom_group": ev["custom_group"],
            "tier": tier,
            "account_tier_type": c_tier_type,
            "account_tier_label": ev.get("account_tier_label") or TIER_LABELS.get(c_tier_type, c_tier_type),
            "is_paid_pro_4lines": ev["is_paid_pro_4lines"],
            "score": total_score,
            "gemini_ok": g_ok,
            "claude_ok": c_ok,
            "gemini_5h": g5,
            "gemini_weekly": gw,
            "claude_5h": c5,
            "claude_weekly": cw,
            "weekly_reset_in_sec": rem_to_wk_rst,
            "urgency_bonus": urgency_bonus,
            "shared_quota_peers": shared_clusters.get(name) or [],
        })

    pref = str(prefer_account or "").strip()
    candidates.sort(key=lambda x: (-x["score"], x["weekly_reset_in_sec"] or 99999999, x["account"]))
    if pref and len(candidates) > 1:
        top_score = candidates[0]["score"]
        for idx, c_item in enumerate(candidates):
            if c_item["account"] == pref and (top_score - c_item["score"]) <= 1.0:
                if idx > 0:
                    candidates.insert(0, candidates.pop(idx))
                break

    return {
        "ok": True,
        "family": req_family,
        "policy": pol,
        "recommended": candidates[0] if candidates else None,
        "candidates": candidates,
        "skipped_count": len(skipped),
        "skipped": skipped,
    }


def load_auto_switch_status(root: Path) -> dict[str, Any]:
    doc = _load_json(_state_dir(root) / "auto-switch-status.json", {})
    return doc if isinstance(doc, dict) else {}


def record_auto_switch_status(root: Path, patch: dict[str, Any]) -> dict[str, Any]:
    p = _state_dir(root) / "auto-switch-status.json"
    cur = load_auto_switch_status(root)
    if not isinstance(cur, dict):
        cur = {}
    prev_acct = str(cur.get("active_account") or "").strip()
    history = list(cur.get("events") or []) if isinstance(cur.get("events"), list) else []
    patch_copy = dict(patch)
    ev = patch_copy.pop("append_event", None)
    now_i = int(time.time())
    cur.update(patch_copy)
    _cur_em = str(cur.get("active_email") or "").strip().lower()
    _lq = cur.get("live_quotas")
    if isinstance(_lq, dict) and _lq.get("email") and _cur_em and str(_lq.get("email")).strip().lower() != _cur_em:
        cur["live_quotas"] = {}
    cur["updated_at"] = now_i
    if isinstance(ev, dict):
        ev.setdefault("ts", now_i)
        history.insert(0, ev)
        cur["events"] = history[:40]
    _atomic_save_json(p, cur, mode=0o644)

    new_acct = str(cur.get("active_account") or "").strip()
    d_state = str(cur.get("daemon_state") or "").strip()
    if new_acct and (new_acct != prev_acct or d_state == "apply_failed"):
        sw_items = load_switch_history(root, limit=15)
        latest_client = next(
            (
                it for it in sw_items
                if isinstance(it, dict)
                and it.get("ok", True)
                and str(it.get("target") or "client") in ("", "client", "thinkbook_dsh")
            ),
            None,
        )
        if not latest_client or str(latest_client.get("account") or "") != new_acct:
            ev_ts = int(
                (patch_copy.get("last_check_at") if d_state == "apply_failed" else patch_copy.get("last_switch_at"))
                or patch_copy.get("last_check_at")
                or now_i
            )
            record_switch_history(
                root,
                {
                    "ts": ev_ts if abs(now_i - ev_ts) <= USAGE_WINDOW_7D_SEC else now_i,
                    "account": new_acct,
                    "email": str(cur.get("active_email") or ""),
                    "target": "client",
                    "surface": "both",
                    "reload_mode": "revert" if d_state == "apply_failed" else "detected",
                    "trigger": "ide_active_revert" if d_state == "apply_failed" else "ide_active_sync",
                    "ok": True,
                    "note": "apply_failed_stayed_on_active" if d_state == "apply_failed" else "detected_active_account",
                },
            )
    return cur


# ---------------------------------------------------------------------------
# 5. Scheduled & Manual 5h Wakeup / Pre-Warm Engine
# ---------------------------------------------------------------------------
def load_wakeup_history(root: Path, *, limit: int = 40) -> list[dict[str, Any]]:
    doc = _load_json(_state_dir(root) / "wakeup-history.json", {})
    items = doc.get("items") if isinstance(doc, dict) and isinstance(doc.get("items"), list) else []
    return items[: max(1, limit)]


def _append_wakeup_history(root: Path, entries: list[dict[str, Any]]) -> None:
    if not entries:
        return
    p = _state_dir(root) / "wakeup-history.json"
    doc = _load_json(p, {})
    items = list(doc.get("items") or []) if isinstance(doc, dict) else []
    items = entries + items
    if len(items) > 150:
        items = items[:150]
    _atomic_save_json(p, {"updated_at": int(time.time()), "items": items}, mode=0o644)


def _find_agy_bin() -> str:
    for c in (
        shutil.which("agy"),
        str(Path.home() / ".local/bin/agy"),
        str(Path.home() / ".gemini/bin/agy"),
        "/usr/local/bin/agy",
    ):
        if c and Path(c).is_file():
            return str(c)
    return "agy"


def _wakeup_one_account(
    root: Path,
    acct_name: str,
    prompt: str,
    *,
    trigger: str,
    ensure_fresh_fn: Callable[[Path, str, dict[str, Any] | None], dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    bdir = _bot_dir(root)
    tok_p = bdir / "homes" / acct_name / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    t0 = time.time()
    if not tok_p.is_file():
        return {"account": acct_name, "ok": False, "trigger": trigger, "ts": int(t0), "duration_ms": 0, "error": "missing_oauth_token"}

    tok_doc = _load_json(tok_p, None)
    if ensure_fresh_fn is not None and isinstance(tok_doc, dict):
        tok_doc = ensure_fresh_fn(bdir, acct_name, tok_doc) or tok_doc
    email = str((tok_doc or {}).get("id_token_email") or "")
    agy_bin = _find_agy_bin()
    proxy_url = os.environ.get("BOTS_PROXY") or os.environ.get("HTTPS_PROXY") or "http://127.0.0.1:7890"

    with tempfile.TemporaryDirectory(prefix=f"agy-wake-{acct_name}-") as td:
        tdir = Path(td)
        cdir = tdir / ".gemini" / "antigravity-cli"
        rdir = tdir / "run"
        cdir.mkdir(parents=True, exist_ok=True)
        rdir.mkdir(parents=True, exist_ok=True)
        os.chmod(rdir, 0o700)
        (cdir / "settings.json").write_text(json.dumps({"trustedWorkspaces": [td]}), encoding="utf-8")
        tp = cdir / "antigravity-oauth-token"
        tp.write_text(json.dumps(tok_doc or {}), encoding="utf-8")
        os.chmod(tp, 0o444)

        clean_env = {
            "HOME": td,
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "LANG": os.environ.get("LANG", "C.UTF-8"),
            "XDG_CONFIG_HOME": str(tdir / ".config"),
            "XDG_DATA_HOME": str(tdir / ".local" / "share"),
            "XDG_RUNTIME_DIR": str(rdir),
            "TMPDIR": td,
            "AGY_CLI_DISABLE_AUTO_UPDATE": "true",
            "AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "1",
            "HTTPS_PROXY": proxy_url,
            "HTTP_PROXY": proxy_url,
            "NO_PROXY": "127.0.0.1,localhost",
        }
        try:
            proc = subprocess.run(
                [agy_bin, "--no-server", "-p", prompt or "Reply with the single word OK."],
                cwd=td,
                env=clean_env,
                capture_output=True,
                text=True,
                timeout=42,
            )
            dur_ms = int((time.time() - t0) * 1000)
            out_snip = (proc.stdout or "").strip()[:180]
            err_snip = (proc.stderr or "").strip()[:220]
            ok = proc.returncode == 0 and bool(out_snip)
            return {
                "account": acct_name,
                "email": email,
                "ok": ok,
                "trigger": trigger,
                "ts": int(time.time()),
                "duration_ms": dur_ms,
                "reply": out_snip,
                "error": "" if ok else (err_snip or f"rc={proc.returncode}"),
            }
        except subprocess.TimeoutExpired:
            return {
                "account": acct_name,
                "email": email,
                "ok": False,
                "trigger": trigger,
                "ts": int(time.time()),
                "duration_ms": int((time.time() - t0) * 1000),
                "reply": "",
                "error": "wakeup_timeout_42s",
            }
        except Exception as exc:
            return {
                "account": acct_name,
                "email": email,
                "ok": False,
                "trigger": trigger,
                "ts": int(time.time()),
                "duration_ms": int((time.time() - t0) * 1000),
                "reply": "",
                "error": str(exc)[:200],
            }


def run_wakeup(
    root: Path,
    *,
    accounts: list[str] | None = None,
    trigger: str = "manual",
    prompt: str = "",
    ensure_fresh_fn: Callable[[Path, str, dict[str, Any] | None], dict[str, Any] | None] | None = None,
    refresh_quota_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    auto_cfg = load_automation_config(root)
    wpol = auto_cfg["wakeup_policy"]
    final_prompt = (prompt or str(wpol.get("prompt") or "Reply with the single word OK.")).strip()

    bdir = _bot_dir(root)
    cfg = _load_json(bdir / "config.json", {})
    cap_accts = (_load_json(bdir / "state" / "account-capabilities.json", {}).get("accounts") or {})
    st_accts = (_load_json(bdir / "state" / "accounts-status.json", {}).get("accounts") or {})

    if accounts:
        target_names = [str(x).strip() for x in accounts if ACCT_RE.match(str(x).strip())]
    else:
        acct_map = load_account_group_map(root)
        rpol = auto_cfg.get("router_policy") or {}
        blocked_groups = rpol.get("blocked_groups", DEFAULT_AUTOMATION_CONFIG["router_policy"]["blocked_groups"])
        explicit_targets = [str(x).strip() for x in (wpol.get("target_accounts") or []) if str(x).strip()]
        t_groups = {str(g).strip() for g in (wpol.get("target_groups") or []) if str(g).strip()}
        min_wk = float(wpol.get("min_weekly_pct") or 15.0)
        only_idle = bool(wpol.get("on_5h_reset_idle", True)) and trigger != "manual_all"
        now = time.time()
        target_names = []
        for a in cfg.get("accounts") or []:
            if not isinstance(a, dict) or not a.get("name") or a.get("enabled", True) is False:
                continue
            nm = str(a["name"])
            if explicit_targets and nm not in explicit_targets:
                continue
            grp = _resolve_account_group(a, acct_map, nm)
            if not explicit_targets and _is_blocked_group(grp, blocked_groups, t_groups):
                continue
            if not explicit_targets and t_groups and grp not in t_groups:
                continue
            st_state = str((st_accts.get(nm) or {}).get("state") or "ok").lower()
            if st_state in ("invalid", "auth", "banned", "disabled"):
                continue
            cap = cap_accts.get(nm) or {}
            if cap.get("quota_error_code") or cap.get("account_ineligible"):
                continue
            qs = cap.get("quota_summary") or {}
            gw = float(qs.get("gemini_weekly") if isinstance(qs.get("gemini_weekly"), (int, float)) else 0.0)
            cw = float(qs.get("claude_weekly") if isinstance(qs.get("claude_weekly"), (int, float)) else 0.0)
            if max(gw, cw) < min_wk:
                continue
            if only_idle:
                g5 = float(qs.get("gemini_5h") if isinstance(qs.get("gemini_5h"), (int, float)) else 100.0)
                g5_rst = float(qs.get("gemini_5h_reset_at") or 0)
                # Only wake if 5h window hasn't started ticking yet (100% or reset expired)
                if g5 < 99.5 and g5_rst > now:
                    continue
            target_names.append(nm)

    if not target_names:
        return {"ok": True, "triggered": 0, "results": [], "note": "当前无满足唤醒条件的账号"}

    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
        futs = [
            ex.submit(_wakeup_one_account, root, nm, final_prompt, trigger=trigger, ensure_fresh_fn=ensure_fresh_fn)
            for nm in target_names
        ]
        for fut in concurrent.futures.as_completed(futs):
            results.append(fut.result())

    results.sort(key=lambda x: x["account"])
    _append_wakeup_history(root, results)

    # Refresh quota on woken accounts so the new 5h reset countdown is immediately visible
    if refresh_quota_fn is not None:
        for r in results:
            if r.get("ok"):
                try:
                    refresh_quota_fn(root, account=r["account"])
                except Exception:
                    pass

    return {
        "ok": True,
        "trigger": trigger,
        "triggered": len(results),
        "succeeded": sum(1 for r in results if r.get("ok")),
        "results": results,
    }


# ---------------------------------------------------------------------------
# 6. Sanitized Switch Audit History & 7-Day Personal Usage Analytics
# ---------------------------------------------------------------------------
def _prune_switch_items_7d(items: list[dict[str, Any]], now: int) -> list[dict[str, Any]]:
    cutoff = now - USAGE_WINDOW_7D_SEC
    valid = [it for it in items if isinstance(it, dict) and isinstance(it.get("ts"), (int, float))]
    valid.sort(key=lambda x: int(x.get("ts") or 0), reverse=True)
    kept: list[dict[str, Any]] = []
    anchor_seen: set[str] = set()
    for it in valid:
        ts_i = int(it.get("ts") or 0)
        lane = "server" if str(it.get("target") or "").strip() == "server" else "client"
        if ts_i >= cutoff:
            kept.append(it)
        elif it.get("ok", True) and lane not in anchor_seen:
            # Keep 1 pre-cutoff anchor per lane so active account entering the 7d window is exact
            anchor_seen.add(lane)
            kept.append(it)
        if len(kept) >= MAX_SWITCH_HISTORY_ITEMS:
            break
    return kept


def record_switch_history(root: Path, entry: dict[str, Any]) -> None:
    now_i = int(time.time())
    p = _state_dir(root) / "switch-history.json"
    doc = _load_json(p, {})
    items = list(doc.get("items") or []) if isinstance(doc, dict) else []
    safe_item = {
        "id": f"sw_{int(time.time() * 1000)}_{uuid.uuid4().hex[:5]}",
        "ts": int(entry.get("ts") or now_i),
        "account": str(entry.get("account") or ""),
        "email": str(entry.get("email") or ""),
        "target": str(entry.get("target") or ""),
        "surface": str(entry.get("surface") or "both"),
        "reload_mode": str(entry.get("reload_mode") or ""),
        "trigger": str(entry.get("trigger") or "manual"),
        "ok": bool(entry.get("ok", True)),
        "note": str(entry.get("note") or "")[:180],
    }
    items.insert(0, safe_item)
    items = _prune_switch_items_7d(items, max(now_i, safe_item["ts"]))
    _atomic_save_json(p, {"updated_at": now_i, "items": items}, mode=0o644)


def load_switch_history(root: Path, *, limit: int = 40) -> list[dict[str, Any]]:
    doc = _load_json(_state_dir(root) / "switch-history.json", {})
    items = doc.get("items") if isinstance(doc, dict) and isinstance(doc.get("items"), list) else []
    return items[: max(1, limit)]


def clear_switch_history(root: Path) -> dict[str, Any]:
    _atomic_save_json(_state_dir(root) / "switch-history.json", {"updated_at": int(time.time()), "items": []}, mode=0o644)
    return {"ok": True}


_AGY_CHAT_TURNS_CACHE: dict[str, tuple[float, float, float, dict[str, list[int]]]] = {}
_AGY_CHAT_TURNS_LOCK = threading.Lock()
_AGY_SW_EVENTS_CACHE: dict[str, tuple[float, int, dict[str, list[int]]]] = {}
_AGY_SW_EVENTS_LOCK = threading.Lock()


def _query_agy_server_prepares_7d(root: Path, cut7d: int, now: int) -> dict[str, list[int]]:
    ev_path = _state_dir(root) / "switch-events.jsonl"
    if not ev_path.is_file():
        return {}
    st = ev_path.stat()
    ckey = str(ev_path.resolve())
    with _AGY_SW_EVENTS_LOCK:
        cached = _AGY_SW_EVENTS_CACHE.get(ckey)
        if cached and cached[0] == st.st_mtime and cached[1] == st.st_size:
            return {
                acct: [t for t in ts_list if cut7d <= t <= now]
                for acct, ts_list in cached[2].items()
            }

    by_acct: dict[str, list[int]] = {}
    q_cut = cut7d - 3600
    try:
        with ev_path.open("rb") as fh:
            fh.seek(max(0, st.st_size - 6_000_000))
            raw_lines = fh.read().decode("utf-8", errors="ignore").splitlines()
            if st.st_size > 6_000_000 and raw_lines:
                raw_lines = raw_lines[1:]
        for ln in raw_lines:
            if "model-call" not in ln:
                continue
            try:
                d = json.loads(ln)
            except Exception:
                continue
            if d.get("stage") != "model-call":
                continue
            acct = str(d.get("acct") or "").strip()
            at_str = str(d.get("at") or "").strip()
            if not acct or not at_str:
                continue
            try:
                ts_i = int(datetime.fromisoformat(at_str.replace("Z", "+00:00")).timestamp())
            except Exception:
                continue
            if ts_i >= q_cut:
                arr = by_acct.setdefault(acct, [])
                if not arr or abs(ts_i - arr[-1]) >= 30:
                    arr.append(ts_i)
    except Exception:
        pass

    for acct in by_acct:
        by_acct[acct].sort()
    with _AGY_SW_EVENTS_LOCK:
        _AGY_SW_EVENTS_CACHE[ckey] = (st.st_mtime, st.st_size, by_acct)
    return {acct: [t for t in ts_list if cut7d <= t <= now] for acct, ts_list in by_acct.items()}


def _agy_7d_date_keys(now_ts: float) -> list[str]:
    base_dt = datetime.fromtimestamp(float(now_ts), tz=_TZ_CST)
    return [(base_dt - timedelta(days=offset)).strftime("%Y-%m-%d") for offset in range(6, -1, -1)]


def _merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    clean = sorted((int(s), int(e)) for s, e in intervals if int(e) > int(s))
    if not clean:
        return []
    merged: list[tuple[int, int]] = [clean[0]]
    for s, e in clean[1:]:
        ps, pe = merged[-1]
        if s <= pe:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return merged


def _split_interval_by_cst_day(s: int, e: int, valid_days: set[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    cur = int(s)
    end = int(e)
    while cur < end:
        dt = datetime.fromtimestamp(cur, tz=_TZ_CST)
        day_str = dt.strftime("%Y-%m-%d")
        next_midnight = int(
            datetime(dt.year, dt.month, dt.day, tzinfo=_TZ_CST).timestamp() + 86400
        )
        nxt = min(end, max(cur + 1, next_midnight))
        if day_str in valid_days:
            out[day_str] = out.get(day_str, 0) + (nxt - cur)
        cur = nxt
    return out


def _overlaps_with_grace(
    intervals: list[tuple[int, int]],
    t0: int,
    t1: int,
    *,
    pre_grace: int = 120,
    post_grace: int = 900,
) -> bool:
    for s, e in intervals:
        if not (t1 < (s - pre_grace) or t0 > (e + post_grace)):
            return True
    return False


def _query_agy_chat_turns_7d(root: Path, cut7d: int, now: int) -> dict[str, list[int]]:
    solo_db = root / "state" / "solo_console.sqlite"
    grp_db = root / "state" / "web_group_bus.sqlite"
    m1 = solo_db.stat().st_mtime if solo_db.is_file() else 0.0
    m2 = grp_db.stat().st_mtime if grp_db.is_file() else 0.0
    ckey = str(root.resolve())
    mono = time.monotonic()
    with _AGY_CHAT_TURNS_LOCK:
        cached = _AGY_CHAT_TURNS_CACHE.get(ckey)
        if cached and (mono - cached[0]) < 12.0 and cached[1] == m1 and cached[2] == m2:
            return {
                acct: [t for t in ts_list if cut7d <= t <= now]
                for acct, ts_list in cached[3].items()
            }

    by_acct: dict[str, list[int]] = {}
    q_cut = cut7d - 3600
    if solo_db.is_file() and solo_db.stat().st_size > 0:
        try:
            con = sqlite3.connect(f"file:{solo_db}?mode=ro", uri=True, timeout=0.6)
            try:
                rows = con.execute(
                    "SELECT account, created_at FROM solo_messages "
                    "WHERE bot IN ('antigravity', 'agy') AND role='bot' AND account != '' AND created_at >= ?",
                    (q_cut,),
                ).fetchall()
                for acct, cts in rows:
                    if acct and cts:
                        by_acct.setdefault(str(acct), []).append(int(float(cts)))
            finally:
                con.close()
        except Exception:
            pass

    if grp_db.is_file() and grp_db.stat().st_size > 0:
        try:
            con = sqlite3.connect(f"file:{grp_db}?mode=ro", uri=True, timeout=0.6)
            try:
                rows = con.execute(
                    "SELECT account, created_at FROM messages "
                    "WHERE sender_bot IN ('antigravity', 'agy') AND account != '' AND created_at >= ?",
                    (q_cut,),
                ).fetchall()
                for acct, cts in rows:
                    if acct and cts:
                        by_acct.setdefault(str(acct), []).append(int(float(cts)))
            finally:
                con.close()
        except Exception:
            pass

    for acct in by_acct:
        by_acct[acct].sort()
    with _AGY_CHAT_TURNS_LOCK:
        _AGY_CHAT_TURNS_CACHE[ckey] = (mono, m1, m2, by_acct)
    return {acct: [t for t in ts_list if cut7d <= t <= now] for acct, ts_list in by_acct.items()}


def compute_antigravity_usage_7d(
    root: Path,
    *,
    account_names: list[str] | None = None,
    cap_accts: dict[str, Any] | None = None,
    shared_clusters: dict[str, list[str]] | None = None,
    live_server_acct: str = "",
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Compute strict 7-day personal usage time and quota consumption ratio per Antigravity account."""
    now = int(now_ts if now_ts is not None else time.time())
    cut7d = now - USAGE_WINDOW_7D_SEC
    day_keys = _agy_7d_date_keys(now)
    day_set = set(day_keys)

    if cap_accts is None:
        caps_doc = _load_json(_state_dir(root) / "account-capabilities.json", {})
        cap_accts = caps_doc.get("accounts") if isinstance(caps_doc, dict) and isinstance(caps_doc.get("accounts"), dict) else {}
    if shared_clusters is None:
        shared_clusters = detect_shared_quota_clusters(cap_accts)

    qh_doc = _load_json(_state_dir(root) / "quota-history.json", {})
    qh_map = qh_doc.get("accounts") if isinstance(qh_doc, dict) and isinstance(qh_doc.get("accounts"), dict) else {}

    sw_doc = _load_json(_state_dir(root) / "switch-history.json", {})
    sw_raw = sw_doc.get("items") if isinstance(sw_doc, dict) and isinstance(sw_doc.get("items"), list) else []
    auto_st = load_auto_switch_status(root)
    as_acct = str(auto_st.get("active_account") or "").strip() if str(auto_st.get("daemon_state") or "") != "apply_failed" else ""
    as_upd = int(auto_st.get("updated_at") or auto_st.get("last_check_at") or 0)

    cfg = _load_json(_bot_dir(root) / "config.json", {})
    acct_group_map = load_account_group_map(root)
    cfg_group_by_acct = {
        str(a.get("name")): str(a.get("group") or acct_group_map.get(str(a.get("name"))) or "").strip()
        for a in (cfg.get("accounts") or [])
        if isinstance(a, dict) and a.get("name")
    }
    for k_gm, v_gm in acct_group_map.items():
        cfg_group_by_acct.setdefault(str(k_gm), str(v_gm or "").strip())
    all_accts_order: list[str] = []
    seen_accts: set[str] = set()
    for src_list in (
        account_names or [],
        [str(a.get("name")) for a in (cfg.get("accounts") or []) if isinstance(a, dict) and a.get("name")],
        list(cap_accts.keys()),
        list(qh_map.keys()),
    ):
        for nm in src_list:
            s_nm = str(nm or "").strip()
            if s_nm and s_nm not in seen_accts:
                seen_accts.add(s_nm)
                all_accts_order.append(s_nm)

    # 1. Reconstruct 7-day mounted intervals & switch counts per lane (strictly clipped to [cut7d, now])
    lane_events: dict[str, list[dict[str, Any]]] = {"client": [], "server": []}
    switches_7d_by_acct: dict[str, int] = {}
    auto_sw_7d_by_acct: dict[str, int] = {}
    manual_sw_7d_by_acct: dict[str, int] = {}
    daily_sw_by_acct: dict[str, dict[str, int]] = {}
    last_used_by_acct: dict[str, int] = {}

    for it in sw_raw:
        if not isinstance(it, dict):
            continue
        acct = str(it.get("account") or "").strip()
        if not acct or not isinstance(it.get("ts"), (int, float)):
            continue
        ts_i = int(it["ts"])
        if ts_i > now + 60:
            continue
        if acct not in seen_accts:
            seen_accts.add(acct)
            all_accts_order.append(acct)
        if not it.get("ok", True):
            continue
        lane = "server" if str(it.get("target") or "").strip() == "server" else "client"
        lane_events[lane].append({"ts": min(ts_i, now), "account": acct, "trigger": str(it.get("trigger") or "manual")})
        if ts_i >= cut7d:
            switches_7d_by_acct[acct] = switches_7d_by_acct.get(acct, 0) + 1
            trig = str(it.get("trigger") or "manual")
            if trig.startswith(("auto_guard", "smart_router", "ide_active_sync")):
                auto_sw_7d_by_acct[acct] = auto_sw_7d_by_acct.get(acct, 0) + 1
            else:
                manual_sw_7d_by_acct[acct] = manual_sw_7d_by_acct.get(acct, 0) + 1
            d_str = datetime.fromtimestamp(min(ts_i, now), tz=_TZ_CST).strftime("%Y-%m-%d")
            if d_str in day_set:
                daily_sw_by_acct.setdefault(acct, {})[d_str] = daily_sw_by_acct.get(acct, {}).get(d_str, 0) + 1
            last_used_by_acct[acct] = max(last_used_by_acct.get(acct, 0), min(ts_i, now))

    raw_mounted_by_acct: dict[str, list[tuple[int, int]]] = {}
    currently_active_set: set[str] = set()

    for lane, evs in lane_events.items():
        evs.sort(key=lambda x: x["ts"])
        segments: list[tuple[int, int, str]] = []
        for idx, ev in enumerate(evs):
            t0 = int(ev["ts"])
            acct = ev["account"]
            if idx + 1 < len(evs):
                t1 = int(evs[idx + 1]["ts"])
                segments.append((t0, t1, acct))
            else:
                live_override = as_acct if lane == "client" else str(live_server_acct or "").strip()
                override_ts = as_upd if (lane == "client" and as_upd > t0) else now
                if live_override and live_override != acct and t0 < override_ts <= now:
                    segments.append((t0, override_ts, acct))
                    segments.append((override_ts, now, live_override))
                    currently_active_set.add(live_override)
                else:
                    segments.append((t0, now, acct))
                    currently_active_set.add(acct)
        if not evs:
            if lane == "client" and as_acct and as_upd > 0:
                if as_acct not in seen_accts:
                    seen_accts.add(as_acct)
                    all_accts_order.append(as_acct)
                s0 = max(cut7d, min(as_upd, now))
                if now > s0:
                    segments.append((s0, now, as_acct))
                currently_active_set.add(as_acct)
            elif lane == "server" and live_server_acct:
                lsa = str(live_server_acct).strip()
                if lsa not in seen_accts:
                    seen_accts.add(lsa)
                    all_accts_order.append(lsa)
                currently_active_set.add(lsa)

        for t0, t1, acct in segments:
            s = max(t0, cut7d)
            e = min(t1, now)
            if e > s:
                raw_mounted_by_acct.setdefault(acct, []).append((s, e))
                last_used_by_acct[acct] = max(last_used_by_acct.get(acct, 0), e)

    mounted_by_acct: dict[str, list[tuple[int, int]]] = {
        acct: _merge_intervals(ivs) for acct, ivs in raw_mounted_by_acct.items()
    }

    # 2. Query 7-day Solo / Web Group Chat turns & server-side bot runs for Antigravity
    chat_turns_map = _query_agy_chat_turns_7d(root, cut7d, now)
    srv_prep_map = _query_agy_server_prepares_7d(root, cut7d, now)
    for acct, t_list in chat_turns_map.items():
        if acct not in seen_accts and t_list:
            seen_accts.add(acct)
            all_accts_order.append(acct)
        if t_list:
            last_used_by_acct[acct] = max(last_used_by_acct.get(acct, 0), max(t_list))
    for acct, p_list in srv_prep_map.items():
        if acct not in seen_accts and p_list:
            seen_accts.add(acct)
            all_accts_order.append(acct)
        if p_list:
            last_used_by_acct[acct] = max(last_used_by_acct.get(acct, 0), max(p_list))

    attrib_by_acct: dict[str, list[tuple[int, int]]] = {}
    for acct in all_accts_order:
        turn_ivs = [(max(cut7d, t - 90), min(now, t + 90)) for t in (chat_turns_map.get(acct) or [])]
        prep_ivs = [(max(cut7d, t - 60), min(now, t + 180)) for t in (srv_prep_map.get(acct) or [])]
        attrib_by_acct[acct] = _merge_intervals((mounted_by_acct.get(acct) or []) + turn_ivs + prep_ivs)

    # 3. Replay 7-day quota snapshots and attribute drops (mine vs shared-peer vs external)
    per_acct: dict[str, dict[str, Any]] = {}
    pool_daily: dict[str, dict[str, Any]] = {
        d: {
            "date": d,
            "mounted_sec": 0,
            "active_sec": 0,
            "my_gw_pct": 0.0,
            "my_cw_pct": 0.0,
            "my_g5_pct": 0.0,
            "my_used_pct": 0.0,
            "switches": 0,
            "turns": 0,
        }
        for d in day_keys
    }

    for acct in all_accts_order:
        cap = cap_accts.get(acct) if isinstance(cap_accts.get(acct), dict) else {}
        qs = cap.get("quota_summary") if isinstance(cap.get("quota_summary"), dict) else {}
        has_claude = bool(qs.get("has_claude") or qs.get("claude_weekly") is not None or qs.get("claude_5h") is not None)

        m_ivs = mounted_by_acct.get(acct) or []
        mounted_sec = sum(e - s for s, e in m_ivs)
        daily_map: dict[str, dict[str, Any]] = {
            d: {
                "date": d,
                "mounted_sec": 0,
                "active_sec": 0,
                "my_gw_pct": 0.0,
                "my_cw_pct": 0.0,
                "my_g5_pct": 0.0,
                "my_c5_pct": 0.0,
                "my_used_pct": 0.0,
                "switches": int((daily_sw_by_acct.get(acct) or {}).get(d) or 0),
                "turns": 0,
            }
            for d in day_keys
        }
        for s, e in m_ivs:
            for d_str, sec_part in _split_interval_by_cst_day(s, e, day_set).items():
                daily_map[d_str]["mounted_sec"] += sec_part

        t_list = chat_turns_map.get(acct) or []
        burn_ivs: list[tuple[int, int]] = []
        for t_ts in t_list:
            d_str = datetime.fromtimestamp(t_ts, tz=_TZ_CST).strftime("%Y-%m-%d")
            if d_str in daily_map:
                daily_map[d_str]["turns"] += 1
            burn_ivs.append((max(cut7d, t_ts - 30), min(now, t_ts + 30)))

        raw_pts = [
            p for p in (qh_map.get(acct) or [])
            if isinstance(p, dict) and isinstance(p.get("ts"), (int, float)) and int(p["ts"]) <= now + 60
        ]
        raw_pts.sort(key=lambda p: int(p["ts"]))
        pre_pts = [p for p in raw_pts if (cut7d - 7200) <= int(p["ts"]) < cut7d]
        in_pts = [p for p in raw_pts if int(p["ts"]) >= cut7d]
        pts = (pre_pts[-1:] + in_pts) if pre_pts else in_pts

        my_gw = my_cw = my_g5 = my_c5 = 0.0
        peer_gw = peer_cw = ext_gw = ext_cw = 0.0
        peers = shared_clusters.get(acct) or []

        for idx in range(1, len(pts)):
            p0, p1 = pts[idx - 1], pts[idx]
            t0, t1 = int(p0["ts"]), min(int(p1["ts"]), now)
            if t1 <= cut7d or t1 <= t0:
                continue
            ratio_in_7d = 1.0 if t0 >= cut7d else ((t1 - cut7d) / max(1, (t1 - t0)))
            drops: dict[str, float] = {"gw": 0.0, "cw": 0.0, "g5": 0.0, "c5": 0.0}
            for vk, rk in (("gw", "gw_r"), ("cw", "cw_r"), ("g5", "g5_r"), ("c5", "c5_r")):
                v0, v1 = p0.get(vk), p1.get(vk)
                if not (isinstance(v0, (int, float)) and isinstance(v1, (int, float))):
                    continue
                fv0, fv1 = float(v0), float(v1)
                r0 = int(p0.get(rk) or 0) or None
                d_val = 0.0
                if fv1 < fv0:
                    diff = fv0 - fv1
                    if 0.05 < diff <= 100.0:
                        d_val = diff
                elif fv1 > fv0 + 1.5 and r0 and r0 <= t1 and fv0 < 95.0 and fv1 < 99.0 and (t1 - t0) <= 7200:
                    diff = 100.0 - fv1
                    if 0.05 < diff <= 100.0:
                        d_val = diff
                if d_val > 0:
                    drops[vk] = d_val * ratio_in_7d

            if not any(v > 0.0 for v in drops.values()):
                continue

            if drops["cw"] > 0 or drops["c5"] > 0:
                has_claude = True

            eff_t0 = max(t0, cut7d)
            acct_grp = cfg_group_by_acct.get(acct, "")
            is_own_private = acct_grp in ("自己的账号", "自用", "personal", "mine")
            is_mine = _overlaps_with_grace(attrib_by_acct.get(acct) or [], eff_t0, t1)
            is_peer = (not is_mine) and any(
                _overlaps_with_grace(attrib_by_acct.get(pr) or [], eff_t0, t1) for pr in peers
            )
            if not is_mine and not is_peer and is_own_private:
                is_mine = True
            d_str = datetime.fromtimestamp(t1, tz=_TZ_CST).strftime("%Y-%m-%d")

            if is_mine:
                my_gw += drops["gw"]
                my_cw += drops["cw"]
                my_g5 += drops["g5"]
                my_c5 += drops["c5"]
                if any(v >= 0.1 for v in drops.values()):
                    dur = min(1800, max(60, t1 - eff_t0))
                    burn_ivs.append((max(eff_t0, t1 - dur), t1))
                if d_str in daily_map:
                    daily_map[d_str]["my_gw_pct"] += drops["gw"]
                    daily_map[d_str]["my_cw_pct"] += drops["cw"]
                    daily_map[d_str]["my_g5_pct"] += drops["g5"]
                    daily_map[d_str]["my_c5_pct"] += drops["c5"]
            elif is_peer:
                peer_gw += drops["gw"]
                peer_cw += drops["cw"]
            else:
                ext_gw += drops["gw"]
                ext_cw += drops["cw"]

        merged_burn = _merge_intervals(burn_ivs)
        active_sec = sum(e - s for s, e in merged_burn)
        if mounted_sec > 0 and active_sec > mounted_sec and not t_list:
            active_sec = mounted_sec
        for s, e in merged_burn:
            for d_str, sec_part in _split_interval_by_cst_day(s, e, day_set).items():
                daily_map[d_str]["active_sec"] += sec_part

        gw_cur = qs.get("gemini_weekly")
        cw_cur = qs.get("claude_weekly")
        cycle_gw_used = round(max(0.0, min(100.0, 100.0 - float(gw_cur))), 1) if isinstance(gw_cur, (int, float)) else None
        cycle_cw_used = round(max(0.0, min(100.0, 100.0 - float(cw_cur))), 1) if isinstance(cw_cur, (int, float)) else None

        my_gw_r = round(my_gw, 1)
        my_cw_r = round(my_cw, 1) if has_claude else None
        my_g5_r = round(my_g5, 1)
        my_c5_r = round(my_c5, 1) if has_claude else None
        peer_gw_r = round(peer_gw, 1)
        peer_cw_r = round(peer_cw, 1)
        ext_gw_r = round(ext_gw, 1)
        ext_cw_r = round(ext_cw, 1)

        wk_candidates = [my_gw_r] + ([my_cw_r] if my_cw_r is not None else [])
        wk_peak = round(max(wk_candidates), 1) if wk_candidates else 0.0
        if wk_peak > 0:
            my_used_pct_7d = wk_peak
        elif my_g5_r > 0 or (my_c5_r or 0.0) > 0:
            my_used_pct_7d = round(min(100.0, max(my_g5_r, my_c5_r or 0.0) * 0.2), 1)
        else:
            my_used_pct_7d = 0.0

        cyc_candidates = [x for x in (cycle_gw_used, cycle_cw_used) if x is not None]
        cycle_used_pct = round(max(cyc_candidates), 1) if cyc_candidates else None

        sw_cnt = int(switches_7d_by_acct.get(acct) or 0)
        turns_cnt = len(t_list)
        is_cur_active = acct in currently_active_set
        used_in_7d = bool(
            mounted_sec > 0
            or active_sec > 0
            or sw_cnt > 0
            or turns_cnt > 0
            or my_used_pct_7d > 0
            or my_g5_r > 0
            or (my_c5_r or 0.0) > 0
        )

        daily_list: list[dict[str, Any]] = []
        for d in day_keys:
            dm = daily_map[d]
            d_wk_peak = max(dm["my_gw_pct"], dm["my_cw_pct"])
            d_used = round(d_wk_peak, 1) if d_wk_peak > 0 else (
                round(min(100.0, max(dm["my_g5_pct"], dm["my_c5_pct"]) * 0.2), 1)
                if (dm["my_g5_pct"] > 0 or dm["my_c5_pct"] > 0)
                else 0.0
            )
            d_item = {
                "date": d,
                "mounted_sec": int(dm["mounted_sec"]),
                "active_sec": int(dm["active_sec"]),
                "used_pct": d_used,
                "my_gw_pct": round(dm["my_gw_pct"], 1),
                "my_cw_pct": round(dm["my_cw_pct"], 1),
                "my_g5_pct": round(dm["my_g5_pct"], 1),
                "switches": int(dm["switches"]),
                "turns": int(dm["turns"]),
            }
            daily_list.append(d_item)

            pd = pool_daily[d]
            pd["mounted_sec"] += d_item["mounted_sec"]
            pd["active_sec"] += d_item["active_sec"]
            pd["my_gw_pct"] = round(pd["my_gw_pct"] + dm["my_gw_pct"], 1)
            pd["my_cw_pct"] = round(pd["my_cw_pct"] + dm["my_cw_pct"], 1)
            pd["my_g5_pct"] = round(pd["my_g5_pct"] + dm["my_g5_pct"], 1)
            pd["my_used_pct"] = round(pd["my_used_pct"] + d_used, 1)
            pd["switches"] += d_item["switches"]
            pd["turns"] += d_item["turns"]

        per_acct[acct] = {
            "window_days": 7,
            "kind": "antigravity",
            "used_in_7d": used_in_7d,
            "currently_active": is_cur_active,
            "mounted_sec_7d": int(mounted_sec),
            "active_sec_7d": int(active_sec),
            "time_share_pct_7d": 0.0,
            "switches_7d": sw_cnt,
            "auto_switches_7d": int(auto_sw_7d_by_acct.get(acct) or 0),
            "manual_switches_7d": int(manual_sw_7d_by_acct.get(acct) or 0),
            "turns_7d": turns_cnt,
            "calls_7d": sw_cnt + turns_cnt,
            "last_used_at": int(last_used_by_acct[acct]) if (used_in_7d and last_used_by_acct.get(acct)) else None,
            "used_pct_7d": my_used_pct_7d,
            "quota_share_pct_7d": 0.0,
            "my_gw_used_pct": my_gw_r,
            "my_cw_used_pct": my_cw_r,
            "my_g5_used_pct": my_g5_r,
            "my_c5_used_pct": my_c5_r,
            "peer_gw_used_pct": peer_gw_r,
            "peer_cw_used_pct": peer_cw_r,
            "ext_gw_used_pct": ext_gw_r,
            "ext_cw_used_pct": ext_cw_r,
            "cycle_gw_used_pct": cycle_gw_used,
            "cycle_cw_used_pct": cycle_cw_used,
            "cycle_used_pct_7d": cycle_used_pct,
            "samples_7d": len(in_pts),
            "daily_7d": daily_list,
        }

    total_mounted = sum(v["mounted_sec_7d"] for v in per_acct.values())
    total_active = sum(v["active_sec_7d"] for v in per_acct.values())
    total_my_used = sum(v["used_pct_7d"] for v in per_acct.values())
    total_my_gw = round(sum(v["my_gw_used_pct"] for v in per_acct.values()), 1)
    total_my_cw = round(sum(float(v["my_cw_used_pct"] or 0.0) for v in per_acct.values()), 1)
    total_my_g5 = round(sum(v["my_g5_used_pct"] for v in per_acct.values()), 1)
    total_switches = sum(v["switches_7d"] for v in per_acct.values())
    total_turns = sum(v["turns_7d"] for v in per_acct.values())
    used_accts_cnt = sum(1 for v in per_acct.values() if v["used_in_7d"])

    for v in per_acct.values():
        if total_mounted > 0 and v["mounted_sec_7d"] > 0:
            v["time_share_pct_7d"] = round((v["mounted_sec_7d"] / total_mounted) * 100.0, 1)
        if total_my_used > 0 and v["used_pct_7d"] > 0:
            v["quota_share_pct_7d"] = round((v["used_pct_7d"] / total_my_used) * 100.0, 1)

    summary = {
        "window_days": 7,
        "cutoff_ts": cut7d,
        "updated_at": now,
        "used_accounts_7d": used_accts_cnt,
        "total_accounts": len(per_acct),
        "total_mounted_sec_7d": int(total_mounted),
        "total_active_sec_7d": int(total_active),
        "total_switches_7d": int(total_switches),
        "total_turns_7d": int(total_turns),
        "total_my_used_pct_7d": round(total_my_used, 1),
        "total_my_gw_used_pct_7d": total_my_gw,
        "total_my_cw_used_pct_7d": total_my_cw,
        "total_my_g5_used_pct_7d": total_my_g5,
        "equivalent_weekly_accounts_used": round(max(total_my_gw, total_my_cw) / 100.0, 2),
        "daily_7d": [pool_daily[d] for d in day_keys],
    }
    return {"accounts": per_acct, "summary": summary}


# ---------------------------------------------------------------------------
# 7. Cockpit-Compatible Export & Batch Import
# ---------------------------------------------------------------------------
def export_accounts(
    root: Path,
    *,
    include_tokens: bool = False,
    only_accounts: list[str] | None = None,
) -> dict[str, Any]:
    bdir = _bot_dir(root)
    cfg = _load_json(bdir / "config.json", {})
    cap_accts = (_load_json(bdir / "state" / "account-capabilities.json", {}).get("accounts") or {})
    filter_set = {str(x).strip() for x in (only_accounts or []) if str(x).strip()}
    exported: list[dict[str, Any]] = []

    for a in cfg.get("accounts") or []:
        if not isinstance(a, dict) or not a.get("name"):
            continue
        nm = str(a["name"])
        if filter_set and nm not in filter_set:
            continue
        cap = cap_accts.get(nm) if isinstance(cap_accts.get(nm), dict) else {}
        tok_p = bdir / "homes" / nm / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
        tok_doc = _load_json(tok_p, {}) if tok_p.is_file() else {}
        nested_tok = tok_doc.get("token") if isinstance(tok_doc.get("token"), dict) else {}
        email = str(a.get("email") or tok_doc.get("id_token_email") or cap.get("email") or "")
        cid = str(a.get("cockpit_id") or (f"antigravity_{hashlib.md5(email.lower().encode()).hexdigest()}" if email else nm))

        rec: dict[str, Any] = {
            "id": cid,
            "pool_account": nm,
            "email": email,
            "name": str(a.get("display_name") or a.get("note") or email or nm),
            "custom_group": str(a.get("group") or ""),
            "note": str(a.get("note") or ""),
            "disabled": a.get("enabled", True) is False,
            "has_refresh_token": bool(nested_tok.get("refresh_token")),
            "oauth_client_key": str(tok_doc.get("oauth_client_key") or ""),
            "quota": {
                "subscription_tier": str(cap.get("subscription_tier") or cap.get("tier") or ""),
                "summary": cap.get("quota_summary") or {},
                "groups": cap.get("quota_groups") or [],
                "error_code": str(cap.get("quota_error_code") or ""),
                "updated_at": cap.get("quota_updated_at"),
            },
        }
        if include_tokens and nested_tok.get("refresh_token"):
            rec["token"] = {
                "refresh_token": str(nested_tok.get("refresh_token") or ""),
                "access_token": str(nested_tok.get("access_token") or ""),
                "token_type": str(nested_tok.get("token_type") or "Bearer"),
                "expiry": str(nested_tok.get("expiry") or ""),
                "id_token": str(tok_doc.get("id_token") or ""),
                "oauth_client_key": str(tok_doc.get("oauth_client_key") or ""),
                "unified": bool(tok_doc.get("unified")),
            }
        exported.append(rec)

    return {
        "version": "2.0",
        "format": "leishen-cockpit-compat",
        "exported_at": int(time.time()),
        "include_tokens": include_tokens,
        "count": len(exported),
        "groups": load_groups(root),
        "accounts": exported,
    }


def _exchange_refresh_token(rt: str, proxy_url: str) -> tuple[dict[str, Any] | None, str, str]:
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}) if proxy_url else urllib.request.ProxyHandler({})
    )
    last_err = ""
    for ck in ("antigravity_enterprise", "antigravity_unified"):
        creds = _AGY_OAUTH_CLIENTS[ck]
        form = urllib.parse.urlencode({
            "client_id": creds["client_id"],
            "client_secret": creds["client_secret"],
            "refresh_token": rt,
            "grant_type": "refresh_token",
        }).encode("utf-8")
        req = urllib.request.Request(
            "https://oauth2.googleapis.com/token",
            data=form,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with opener.open(req, timeout=15) as resp:
                body = json.loads(resp.read().decode("utf-8", "replace"))
            if body.get("access_token"):
                return body, ck, ""
        except urllib.error.HTTPError as he:
            txt = he.read().decode("utf-8", "replace")
            last_err = f"HTTP {he.code}: {txt[:160]}"
            if "unauthorized_client" in txt:
                continue
            return None, ck, last_err
        except Exception as exc:
            return None, ck, str(exc)
    return None, "antigravity_enterprise", last_err or "refresh_failed"


def import_accounts_batch(
    root: Path,
    payload: dict[str, Any],
    *,
    import_single_fn: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """Batch-import Cockpit v2 JSON, single token JSON, or newline refresh_token / email----rt text."""
    raw_text = str(payload.get("raw_text") or "").strip()
    default_group = str(payload.get("group") or "").strip()
    items_in: list[dict[str, Any]] = []

    if isinstance(payload.get("accounts"), list):
        items_in = [x for x in payload["accounts"] if isinstance(x, dict)]
    elif raw_text:
        if raw_text.startswith("{") or raw_text.startswith("["):
            parsed = json.loads(raw_text)
            if isinstance(parsed, list):
                items_in = [x for x in parsed if isinstance(x, dict)]
            elif isinstance(parsed, dict) and isinstance(parsed.get("accounts"), list):
                items_in = [x for x in parsed["accounts"] if isinstance(x, dict)]
            elif isinstance(parsed, dict):
                items_in = [parsed]
        else:
            for ln in raw_text.splitlines():
                s = ln.strip()
                if not s or s.startswith("#"):
                    continue
                if "----" in s:
                    em_part, rt_part = s.split("----", 1)
                    items_in.append({"email": em_part.strip(), "refresh_token": rt_part.strip()})
                elif "," in s and "1//" in s:
                    em_part, rt_part = s.split(",", 1)
                    items_in.append({"email": em_part.strip(), "refresh_token": rt_part.strip()})
                else:
                    items_in.append({"refresh_token": s})

    if not items_in:
        raise ValueError("未解析到可导入的账号或 Refresh Token")

    proxy_url = os.environ.get("BOTS_PROXY") or os.environ.get("HTTPS_PROXY") or "http://127.0.0.1:7890"
    imported: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []

    for idx, item in enumerate(items_in):
        tok = item.get("token") if isinstance(item.get("token"), dict) else {}
        rt = str(tok.get("refresh_token") or item.get("refresh_token") or "").strip()
        email = str(item.get("email") or item.get("id_token_email") or "").strip()
        grp = str(item.get("custom_group") or item.get("group") or default_group or "").strip()
        note = str(item.get("note") or item.get("name") or "批量导入").strip()
        if not rt:
            failed.append({"index": idx, "email": email, "error": "缺少 refresh_token"})
            continue

        ex_body, ck, err = _exchange_refresh_token(rt, proxy_url)
        if ex_body is None:
            failed.append({"index": idx, "email": email, "error": err})
            continue
        id_tok = str(ex_body.get("id_token") or tok.get("id_token") or "")
        if not email and id_tok:
            email = _decode_jwt_email(id_tok)
        if not email:
            # Fallback userinfo lookup
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
                req = urllib.request.Request(
                    "https://www.googleapis.com/oauth2/v2/userinfo",
                    headers={"Authorization": f"Bearer {ex_body['access_token']}"},
                )
                uinfo = json.loads(opener.open(req, timeout=10).read().decode("utf-8", "replace"))
                email = str(uinfo.get("email") or "").strip()
            except Exception:
                pass
        if not email:
            failed.append({"index": idx, "email": "", "error": "刷新成功但无法解析邮箱"})
            continue

        exp_in = int(ex_body.get("expires_in") or 3599)
        exp_iso = datetime.fromtimestamp(time.time() + exp_in, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        cli_doc: dict[str, Any] = {
            "token": {
                "access_token": str(ex_body["access_token"]),
                "token_type": str(ex_body.get("token_type") or "Bearer"),
                "refresh_token": rt,
                "expiry": exp_iso,
                "expires_in": exp_in,
            },
            "auth_method": "consumer" if ck == "antigravity_unified" else "oauth",
            "oauth_client_key": ck,
            "id_token_email": email,
            "last_refresh": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        if ck == "antigravity_unified":
            cli_doc["unified"] = True
        if id_tok:
            cli_doc["id_token"] = id_tok

        try:
            res = import_single_fn(
                root,
                "antigravity",
                email=email,
                info_json=cli_doc,
                note=note,
                account=str(item.get("pool_account") or ""),
            )
            acct_nm = str(res.get("account") or "")
            if grp and acct_nm:
                save_or_update_group(root, {"action": "assign", "group": grp, "accounts": [acct_nm]})
            imported.append({"account": acct_nm, "email": email, "oauth_client_key": ck, "group": grp})
        except Exception as exc:
            failed.append({"index": idx, "email": email, "error": str(exc)})

    return {
        "ok": len(imported) > 0 or len(failed) == 0,
        "total": len(items_in),
        "imported_count": len(imported),
        "failed_count": len(failed),
        "imported": imported,
        "failed": failed,
    }


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Antigravity Cockpit+ Smart Router CLI")
    ap.add_argument("cmd", choices=["pick", "groups", "forecasts"])
    ap.add_argument("--root", default="/home/ubuntu/ai-group-chat")
    ap.add_argument("--family", default="any")
    args = ap.parse_args()
    rpath = Path(args.root)
    if args.cmd == "pick":
        print(json.dumps(rank_smart_candidates(rpath, family=args.family), ensure_ascii=False, indent=2))
    elif args.cmd == "groups":
        print(json.dumps(load_groups(rpath), ensure_ascii=False, indent=2))
    elif args.cmd == "forecasts":
        print(json.dumps(compute_forecasts(rpath), ensure_ascii=False, indent=2))

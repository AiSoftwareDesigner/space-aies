#!/usr/bin/env python3
"""Third-Party Plugin Marketplace, Review/Signing Engine, Ed25519 License JWT & Split Ledger (Phase 3).

All private runtime state is stored strictly under `runtime/state/` (gitignored):
- `runtime/state/plugin_marketplace.sqlite` (WAL mode)
- `runtime/state/marketplace_packages/submissions/` & `published/`
- `runtime/state/licenses/<plugin_id>.license.json` (0600)
- `runtime/state/instance_id` (0600)
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import ed25519

import plugin_security as ps

DEFAULT_PLATFORM_FEE_BPS = 2500  # 25% platform / 75% developer
OFFLINE_GRACE_SEC = 7 * 86400
VALID_PRICING_MODELS = ("free", "one_time", "subscription")
VALID_PAYMENT_CHANNELS = ("sandbox", "wechat_pay", "alipay", "stripe")

_DB_LOCK = threading.Lock()
_SCHEMA_READY: set[str] = set()


def db_path(root: Path) -> Path:
    return root / "runtime" / "state" / "plugin_marketplace.sqlite"


def packages_dir(root: Path) -> Path:
    return root / "runtime" / "state" / "marketplace_packages"


def licenses_dir(root: Path) -> Path:
    return root / "runtime" / "state" / "licenses"


def _connect(root: Path) -> sqlite3.Connection:
    fp = db_path(root)
    fp.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(fp), timeout=10.0, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL;")
    con.execute("PRAGMA busy_timeout=5000;")
    key = str(fp.resolve())
    if key not in _SCHEMA_READY:
        with _DB_LOCK:
            if key not in _SCHEMA_READY:
                con.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS submissions (
                        id TEXT PRIMARY KEY,
                        plugin_id TEXT NOT NULL,
                        version TEXT NOT NULL,
                        name TEXT NOT NULL,
                        author TEXT NOT NULL,
                        category TEXT NOT NULL,
                        description TEXT NOT NULL,
                        pricing_model TEXT NOT NULL,
                        price_cents INTEGER NOT NULL,
                        currency TEXT NOT NULL DEFAULT 'CNY',
                        platform_fee_bps INTEGER NOT NULL DEFAULT 2500,
                        manifest_json TEXT NOT NULL,
                        zip_path TEXT NOT NULL,
                        zip_sha256 TEXT NOT NULL,
                        sandbox_safe INTEGER NOT NULL,
                        sandbox_report_json TEXT NOT NULL,
                        status TEXT NOT NULL,
                        review_note TEXT NOT NULL DEFAULT '',
                        created_at INTEGER NOT NULL,
                        reviewed_at INTEGER NOT NULL DEFAULT 0
                    );
                    CREATE TABLE IF NOT EXISTS catalog_listings (
                        plugin_id TEXT PRIMARY KEY,
                        submission_id TEXT NOT NULL,
                        version TEXT NOT NULL,
                        name TEXT NOT NULL,
                        author TEXT NOT NULL,
                        category TEXT NOT NULL,
                        description TEXT NOT NULL,
                        pricing_model TEXT NOT NULL,
                        price_cents INTEGER NOT NULL,
                        currency TEXT NOT NULL DEFAULT 'CNY',
                        platform_fee_bps INTEGER NOT NULL DEFAULT 2500,
                        manifest_json TEXT NOT NULL,
                        signed_zip_path TEXT NOT NULL,
                        signed_sha256 TEXT NOT NULL,
                        signature_fingerprint TEXT NOT NULL,
                        downloads INTEGER NOT NULL DEFAULT 0,
                        published_at INTEGER NOT NULL,
                        updated_at INTEGER NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS orders (
                        order_id TEXT PRIMARY KEY,
                        plugin_id TEXT NOT NULL,
                        buyer_id TEXT NOT NULL,
                        device_fp TEXT NOT NULL,
                        pricing_model TEXT NOT NULL,
                        gross_cents INTEGER NOT NULL,
                        platform_fee_cents INTEGER NOT NULL,
                        developer_payout_cents INTEGER NOT NULL,
                        currency TEXT NOT NULL DEFAULT 'CNY',
                        payment_channel TEXT NOT NULL,
                        status TEXT NOT NULL,
                        license_jwt TEXT NOT NULL DEFAULT '',
                        expires_at INTEGER NOT NULL DEFAULT 0,
                        external_tx_id TEXT NOT NULL DEFAULT '',
                        created_at INTEGER NOT NULL,
                        paid_at INTEGER NOT NULL DEFAULT 0
                    );
                    CREATE TABLE IF NOT EXISTS ledger_entries (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        order_id TEXT NOT NULL,
                        plugin_id TEXT NOT NULL,
                        developer_name TEXT NOT NULL,
                        gross_cents INTEGER NOT NULL,
                        platform_fee_cents INTEGER NOT NULL,
                        developer_payout_cents INTEGER NOT NULL,
                        status TEXT NOT NULL,
                        created_at INTEGER NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_submissions_status ON submissions(status, created_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_orders_plugin ON orders(plugin_id, created_at DESC);
                    """
                )
                _SCHEMA_READY.add(key)
    return con


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(txt: str) -> bytes:
    pad = "=" * ((4 - len(txt) % 4) % 4)
    return base64.urlsafe_b64decode((txt + pad).encode("ascii"))


def format_pricing_label(model: str, price_cents: int, currency: str = "CNY") -> str:
    if model == "free" or price_cents <= 0:
        return "认证免费"
    sym = "¥" if currency.upper() == "CNY" else "$"
    val = price_cents / 100.0
    txt = f"{int(val)}" if price_cents % 100 == 0 else f"{val:.2f}".rstrip("0").rstrip(".")
    return f"{sym}{txt} 买断" if model == "one_time" else f"{sym}{txt}/月"


def get_instance_fingerprint(root: Path) -> str:
    """Stable 24-hex device fingerprint for binding License JWTs to this host."""
    mid = ""
    mid_path = Path("/etc/machine-id")
    if mid_path.is_file():
        try:
            mid = mid_path.read_text(encoding="utf-8").strip()
        except Exception:
            mid = ""
    if not mid:
        id_file = root / "runtime" / "state" / "instance_id"
        id_file.parent.mkdir(parents=True, exist_ok=True)
        if id_file.is_file():
            mid = id_file.read_text(encoding="utf-8").strip()
        else:
            mid = secrets.token_hex(16)
            id_file.write_text(mid + "\n", encoding="utf-8")
            os.chmod(id_file, 0o600)
    raw = f"leishen-lic-v1:{mid}:{root.resolve()}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def issue_license_jwt(
    root: Path,
    *,
    plugin_id: str,
    buyer_id: str,
    device_fp: str,
    pricing_model: str,
    order_id: str,
    duration_days: int = 30,
) -> tuple[str, int]:
    now = int(time.time())
    exp = 0 if pricing_model == "one_time" else now + (max(1, int(duration_days)) * 86400)
    header = {"alg": "EdDSA", "typ": "JWT", "kid": ps.KEY_ID}
    payload = {
        "iss": "leishen-marketplace",
        "sub": str(buyer_id or "local-admin"),
        "plugin_id": str(plugin_id),
        "device_fp": str(device_fp),
        "pricing_model": str(pricing_model),
        "order_id": str(order_id),
        "iat": now,
        "exp": exp,
        "offline_grace_sec": OFFLINE_GRACE_SEC,
    }
    signing_input = f"{_b64url_encode(ps.canonical_json_bytes(header))}.{_b64url_encode(ps.canonical_json_bytes(payload))}"
    priv_key = ps._load_private_key(root)
    sig = priv_key.sign(signing_input.encode("ascii"))
    return f"{signing_input}.{_b64url_encode(sig)}", exp


def verify_license_jwt(
    root: Path,
    token: str,
    plugin_id: str,
    *,
    expected_device_fp: str | None = None,
) -> dict[str, Any]:
    if not token or token.count(".") != 2:
        return {"valid": False, "reason": "License JWT 格式无效", "in_grace_period": False, "payload": None}
    h_b64, p_b64, s_b64 = token.split(".", 2)
    try:
        header = json.loads(_b64url_decode(h_b64).decode("utf-8"))
        payload = json.loads(_b64url_decode(p_b64).decode("utf-8"))
        sig = _b64url_decode(s_b64)
        pub_key, fp = ps._load_public_key(root)
        if header.get("alg") != "EdDSA" or header.get("kid") != ps.KEY_ID:
            return {"valid": False, "reason": "License 签名算法或 kid 不受信任", "in_grace_period": False, "payload": payload}
        pub_key.verify(sig, f"{h_b64}.{p_b64}".encode("ascii"))
    except (InvalidSignature, ValueError, Exception):
        return {"valid": False, "reason": "License Ed25519 数字签名校验失败（伪造或已损坏）", "in_grace_period": False, "payload": None}

    if str(payload.get("plugin_id") or "") != str(plugin_id):
        return {"valid": False, "reason": "License 插件 ID 不匹配", "in_grace_period": False, "payload": payload}

    want_fp = expected_device_fp if expected_device_fp is not None else get_instance_fingerprint(root)
    if str(payload.get("device_fp") or "") != str(want_fp):
        return {"valid": False, "reason": "License 绑定设备指纹与当前主机不匹配", "in_grace_period": False, "payload": payload}

    now = int(time.time())
    exp = int(payload.get("exp") or 0)
    grace = int(payload.get("offline_grace_sec") or OFFLINE_GRACE_SEC)
    if exp == 0:
        return {"valid": True, "reason": "永久买断授权有效", "in_grace_period": False, "expires_at": 0, "fingerprint": fp, "payload": payload}
    if now <= exp:
        return {"valid": True, "reason": "订阅授权有效", "in_grace_period": False, "expires_at": exp, "fingerprint": fp, "payload": payload}
    if now <= exp + grace:
        return {"valid": True, "reason": "订阅已到期（处于 7 天离线宽限期内）", "in_grace_period": True, "expires_at": exp, "fingerprint": fp, "payload": payload}
    return {"valid": False, "reason": "订阅授权已过期（超出 7 天宽限期）", "in_grace_period": False, "expires_at": exp, "fingerprint": fp, "payload": payload}


def save_local_license(root: Path, plugin_id: str, token: str, meta: dict[str, Any] | None = None) -> Path:
    ldir = licenses_dir(root)
    ldir.mkdir(parents=True, exist_ok=True)
    fp = ldir / f"{plugin_id}.license.json"
    doc = {
        "plugin_id": plugin_id,
        "license_jwt": token,
        "saved_at": int(time.time()),
        "meta": meta or {},
    }
    fd, tmp = tempfile.mkstemp(prefix=f".{plugin_id}.", suffix=".tmp", dir=str(ldir))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, fp)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return fp


def get_local_license_status(root: Path, plugin_id: str) -> dict[str, Any]:
    fp = licenses_dir(root) / f"{plugin_id}.license.json"
    if not fp.is_file():
        return {"has_license": False, "valid": False, "reason": "未购买或未导入授权 License", "in_grace_period": False, "expires_at": 0}
    try:
        doc = json.loads(fp.read_text(encoding="utf-8"))
        token = str(doc.get("license_jwt") or "")
        ver = verify_license_jwt(root, token, plugin_id)
        return {"has_license": True, **ver, "order_id": (ver.get("payload") or {}).get("order_id", "")}
    except Exception as exc:
        return {"has_license": True, "valid": False, "reason": f"授权文件读取失败: {exc}", "in_grace_period": False, "expires_at": 0}


def list_local_licenses(root: Path) -> list[dict[str, Any]]:
    ldir = licenses_dir(root)
    out: list[dict[str, Any]] = []
    if not ldir.is_dir():
        return out
    for fp in sorted(ldir.glob("*.license.json")):
        pid = fp.name[: -len(".license.json")]
        st = get_local_license_status(root, pid)
        out.append({"plugin_id": pid, **st})
    return out


def _extract_manifest_and_files(zip_bytes: bytes) -> tuple[dict[str, bytes], dict[str, Any]]:
    files_bytes, err = ps._safe_extract_zip_bytes(zip_bytes)
    if err:
        raise ValueError(err)
    if "plugin.json" not in files_bytes:
        top_dirs = {k.split("/", 1)[0] for k in files_bytes if "/" in k}
        if len(top_dirs) == 1:
            prefix = next(iter(top_dirs)) + "/"
            if all(k.startswith(prefix) for k in files_bytes):
                files_bytes = {k[len(prefix):]: v for k, v in files_bytes.items()}
    if "plugin.json" not in files_bytes:
        raise ValueError("插件包缺少 plugin.json")
    manifest = json.loads(files_bytes["plugin.json"].decode("utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("plugin.json 必须是 JSON 对象")
    missing = [k for k in ps.REQUIRED_MANIFEST_FIELDS if k not in manifest]
    if missing:
        raise ValueError(f"plugin.json 缺少必填字段: {', '.join(missing)}")
    pid = str(manifest["id"]).strip().lower()
    if not ps.PLUGIN_ID_RE.match(pid):
        raise ValueError(f"非法 plugin_id: {pid}")
    if (root_official := Path(__file__).resolve().parent.parent / "plugins" / "platforms" / pid).is_dir():
        raise PermissionError(f"禁止覆盖官方核心插件 ID: {pid}")
    return files_bytes, manifest


def submit_plugin_package(
    root: Path,
    zip_bytes: bytes,
    *,
    author: str = "",
    pricing_model: str = "free",
    price_cents: int = 0,
    platform_fee_bps: int = DEFAULT_PLATFORM_FEE_BPS,
) -> dict[str, Any]:
    files_bytes, manifest = _extract_manifest_and_files(zip_bytes)
    pid = str(manifest["id"]).strip().lower()
    if (root / "plugins" / "platforms" / pid).is_dir():
        raise PermissionError(f"禁止覆盖官方核心插件 ID: {pid}")

    p_meta = manifest.get("pricing") if isinstance(manifest.get("pricing"), dict) else {}
    pm = str(pricing_model or p_meta.get("model") or "free").strip().lower()
    if pm not in VALID_PRICING_MODELS:
        pm = "free"
    pc = 0 if pm == "free" else max(0, int(price_cents if price_cents is not None else p_meta.get("price_cents") or 0))
    fee_bps = max(0, min(5000, int(platform_fee_bps or DEFAULT_PLATFORM_FEE_BPS)))
    eff_author = str(author or manifest.get("author") or "Community Developer").strip() or "Community Developer"
    eff_ver = str(manifest.get("version") or "1.0.0").strip()
    eff_name = str(manifest.get("name") or pid).strip()
    eff_cat = str(manifest.get("category") or "api").strip()
    eff_desc = str(manifest.get("description") or "").strip()

    # AST static security scan on all .py files
    violations: list[str] = []
    py_scanned = 0
    for rel, raw in sorted(files_bytes.items()):
        if rel.endswith(".py"):
            py_scanned += 1
            try:
                src = raw.decode("utf-8")
            except UnicodeDecodeError:
                violations.append(f"{rel}: 无法按 UTF-8 解码")
                continue
            sc = ps.scan_python_source(src, filename=rel)
            if not sc["safe"]:
                violations.extend(sc["violations"])
    sandbox_safe = len(violations) == 0
    sandbox_report = {"safe": sandbox_safe, "py_files_scanned": py_scanned, "violations": violations}
    status = "pending_review" if sandbox_safe else "rejected_ast"
    review_note = "" if sandbox_safe else f"AST 安全扫描自动拦截: {violations[0]}"

    sub_id = f"sub_{int(time.time())}_{secrets.token_hex(4)}"
    sub_dir = packages_dir(root) / "submissions"
    sub_dir.mkdir(parents=True, exist_ok=True)
    sub_zip = sub_dir / f"{sub_id}.agplugin"
    sub_zip.write_bytes(zip_bytes)
    os.chmod(sub_zip, 0o600)
    digest = hashlib.sha256(zip_bytes).hexdigest()
    now = int(time.time())

    manifest["id"] = pid
    manifest["author"] = eff_author
    manifest["pricing"] = {
        "model": pm,
        "price_cents": pc,
        "currency": "CNY",
        "label": format_pricing_label(pm, pc, "CNY"),
    }

    con = _connect(root)
    try:
        con.execute(
            """
            INSERT INTO submissions (
                id, plugin_id, version, name, author, category, description,
                pricing_model, price_cents, currency, platform_fee_bps,
                manifest_json, zip_path, zip_sha256, sandbox_safe, sandbox_report_json,
                status, review_note, created_at, reviewed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'CNY', ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                sub_id, pid, eff_ver, eff_name, eff_author, eff_cat, eff_desc,
                pm, pc, fee_bps,
                json.dumps(manifest, ensure_ascii=False), str(sub_zip), digest,
                1 if sandbox_safe else 0, json.dumps(sandbox_report, ensure_ascii=False),
                status, review_note, now,
            ),
        )
    finally:
        con.close()

    return {
        "ok": True,
        "submission": _get_submission_row(root, sub_id),
    }


def _row_to_submission(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "plugin_id": row["plugin_id"],
        "version": row["version"],
        "name": row["name"],
        "author": row["author"],
        "category": row["category"],
        "description": row["description"],
        "pricing_model": row["pricing_model"],
        "price_cents": int(row["price_cents"]),
        "price_label": format_pricing_label(row["pricing_model"], int(row["price_cents"]), row["currency"]),
        "currency": row["currency"],
        "platform_fee_bps": int(row["platform_fee_bps"]),
        "manifest": json.loads(row["manifest_json"]),
        "zip_sha256": row["zip_sha256"],
        "sandbox_safe": bool(row["sandbox_safe"]),
        "sandbox_report": json.loads(row["sandbox_report_json"]),
        "status": row["status"],
        "review_note": row["review_note"],
        "created_at": int(row["created_at"]),
        "reviewed_at": int(row["reviewed_at"]),
    }


def _get_submission_row(root: Path, sub_id: str) -> dict[str, Any] | None:
    con = _connect(root)
    try:
        row = con.execute("SELECT * FROM submissions WHERE id = ?", (sub_id,)).fetchone()
        return _row_to_submission(row) if row else None
    finally:
        con.close()


def list_submissions(root: Path) -> list[dict[str, Any]]:
    con = _connect(root)
    try:
        rows = con.execute("SELECT * FROM submissions ORDER BY created_at DESC LIMIT 100").fetchall()
        return [_row_to_submission(r) for r in rows]
    finally:
        con.close()


def review_submission(root: Path, submission_id: str, *, decision: str, review_note: str = "") -> dict[str, Any]:
    dec = str(decision or "").strip().lower()
    if dec not in ("approve", "reject"):
        raise ValueError("decision must be 'approve' or 'reject'")
    con = _connect(root)
    try:
        row = con.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,)).fetchone()
        if not row:
            raise KeyError(f"submission not found: {submission_id}")
        now = int(time.time())
        if dec == "reject":
            con.execute(
                "UPDATE submissions SET status = 'rejected', review_note = ?, reviewed_at = ? WHERE id = ?",
                (str(review_note or "管理员驳回"), now, submission_id),
            )
            return {"ok": True, "submission": _get_submission_row(root, submission_id)}

        if not bool(row["sandbox_safe"]):
            raise PermissionError("AST 安全扫描未通过，严禁审核签发高危插件包")

        sub_zip = Path(row["zip_path"])
        if not sub_zip.is_file():
            raise FileNotFoundError("Submission package archive missing")
        raw_bytes = sub_zip.read_bytes()
        files_bytes, manifest = _extract_manifest_and_files(raw_bytes)
        pid = row["plugin_id"]
        ver = row["version"]
        manifest["id"] = pid
        manifest["version"] = ver
        manifest["author"] = row["author"]
        manifest["trust_level"] = "verified"
        manifest["pricing"] = {
            "model": row["pricing_model"],
            "price_cents": int(row["price_cents"]),
            "currency": row["currency"],
            "label": format_pricing_label(row["pricing_model"], int(row["price_cents"]), row["currency"]),
        }
        files_bytes["plugin.json"] = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
        files_bytes.pop(ps.SIGNATURE_FILENAME, None)

        # Stage, sign with official Ed25519 private key, repack, and double-verify
        tmp_dir = Path(tempfile.mkdtemp(prefix=f".sign_{pid}_"))
        try:
            for rel, data in files_bytes.items():
                out_fp = (tmp_dir / rel).resolve()
                out_fp.parent.mkdir(parents=True, exist_ok=True)
                out_fp.write_bytes(data)
            sig_doc = ps.sign_plugin_directory(root, tmp_dir)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
                for rel, data in sorted(files_bytes.items()):
                    zf.writestr(rel, data)
                zf.writestr(ps.SIGNATURE_FILENAME, json.dumps(sig_doc, ensure_ascii=False, indent=2).encode("utf-8"))
            signed_bytes = buf.getvalue()
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

        verify_res = ps.verify_agplugin_bytes(root, signed_bytes)
        if not verify_res.get("ok"):
            raise RuntimeError(f"签发后自校验失败: {verify_res.get('error')}")

        pub_dir = packages_dir(root) / "published" / pid
        pub_dir.mkdir(parents=True, exist_ok=True)
        signed_zip_path = pub_dir / f"{ver}.agplugin"
        signed_zip_path.write_bytes(signed_bytes)
        os.chmod(signed_zip_path, 0o644)
        signed_sha = hashlib.sha256(signed_bytes).hexdigest()
        sig_fp = str((verify_res.get("signature_report") or {}).get("fingerprint") or "")

        con.execute(
            """
            INSERT INTO catalog_listings (
                plugin_id, submission_id, version, name, author, category, description,
                pricing_model, price_cents, currency, platform_fee_bps,
                manifest_json, signed_zip_path, signed_sha256, signature_fingerprint,
                downloads, published_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            ON CONFLICT(plugin_id) DO UPDATE SET
                submission_id=excluded.submission_id,
                version=excluded.version,
                name=excluded.name,
                author=excluded.author,
                category=excluded.category,
                description=excluded.description,
                pricing_model=excluded.pricing_model,
                price_cents=excluded.price_cents,
                currency=excluded.currency,
                platform_fee_bps=excluded.platform_fee_bps,
                manifest_json=excluded.manifest_json,
                signed_zip_path=excluded.signed_zip_path,
                signed_sha256=excluded.signed_sha256,
                signature_fingerprint=excluded.signature_fingerprint,
                updated_at=excluded.updated_at
            """,
            (
                pid, submission_id, ver, row["name"], row["author"], row["category"], row["description"],
                row["pricing_model"], int(row["price_cents"]), row["currency"], int(row["platform_fee_bps"]),
                json.dumps(manifest, ensure_ascii=False), str(signed_zip_path), signed_sha, sig_fp,
                now, now,
            ),
        )
        con.execute(
            "UPDATE submissions SET status = 'approved', review_note = ?, reviewed_at = ? WHERE id = ?",
            (str(review_note or "审核通过并已完成官方 Ed25519 签发上架"), now, submission_id),
        )
    finally:
        con.close()

    return {
        "ok": True,
        "submission": _get_submission_row(root, submission_id),
        "listing": get_catalog_listing(root, pid),
    }


def _row_to_listing(root: Path, row: sqlite3.Row) -> dict[str, Any]:
    pid = row["plugin_id"]
    lic = get_local_license_status(root, pid)
    tp_installed = (root / "plugins" / "third-party" / pid / "plugin.json").is_file()
    return {
        "plugin_id": pid,
        "submission_id": row["submission_id"],
        "version": row["version"],
        "name": row["name"],
        "author": row["author"],
        "category": row["category"],
        "description": row["description"],
        "pricing_model": row["pricing_model"],
        "price_cents": int(row["price_cents"]),
        "price_label": format_pricing_label(row["pricing_model"], int(row["price_cents"]), row["currency"]),
        "currency": row["currency"],
        "platform_fee_bps": int(row["platform_fee_bps"]),
        "developer_share_pct": round((10000 - int(row["platform_fee_bps"])) / 100.0, 1),
        "manifest": json.loads(row["manifest_json"]),
        "signed_sha256": row["signed_sha256"],
        "signature_fingerprint": row["signature_fingerprint"],
        "downloads": int(row["downloads"]),
        "published_at": int(row["published_at"]),
        "updated_at": int(row["updated_at"]),
        "installed": tp_installed,
        "requires_license": row["pricing_model"] != "free" and int(row["price_cents"]) > 0,
        "license_status": lic,
    }


def get_catalog_listing(root: Path, plugin_id: str) -> dict[str, Any] | None:
    con = _connect(root)
    try:
        row = con.execute("SELECT * FROM catalog_listings WHERE plugin_id = ?", (plugin_id,)).fetchone()
        return _row_to_listing(root, row) if row else None
    finally:
        con.close()


def get_marketplace_catalog(root: Path) -> dict[str, Any]:
    con = _connect(root)
    try:
        rows = con.execute("SELECT * FROM catalog_listings ORDER BY updated_at DESC").fetchall()
        items = [_row_to_listing(root, r) for r in rows]
    finally:
        con.close()
    return {
        "ok": True,
        "device_fp": get_instance_fingerprint(root),
        "default_platform_fee_bps": DEFAULT_PLATFORM_FEE_BPS,
        "listings": items,
    }


def create_order(
    root: Path,
    plugin_id: str,
    *,
    buyer_id: str = "local-admin",
    payment_channel: str = "sandbox",
) -> dict[str, Any]:
    ch = str(payment_channel or "sandbox").strip().lower()
    if ch not in VALID_PAYMENT_CHANNELS:
        ch = "sandbox"
    con = _connect(root)
    try:
        listing = con.execute("SELECT * FROM catalog_listings WHERE plugin_id = ?", (plugin_id,)).fetchone()
        if not listing:
            raise KeyError(f"marketplace listing not found: {plugin_id}")
        gross = int(listing["price_cents"])
        fee_bps = int(listing["platform_fee_bps"])
        platform_fee = round(gross * fee_bps / 10000)
        dev_payout = gross - platform_fee
        oid = f"ord_{int(time.time())}_{secrets.token_hex(4)}"
        dev_fp = get_instance_fingerprint(root)
        now = int(time.time())
        con.execute(
            """
            INSERT INTO orders (
                order_id, plugin_id, buyer_id, device_fp, pricing_model,
                gross_cents, platform_fee_cents, developer_payout_cents,
                currency, payment_channel, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
            """,
            (
                oid, plugin_id, str(buyer_id or "local-admin"), dev_fp, listing["pricing_model"],
                gross, platform_fee, dev_payout, listing["currency"], ch, now,
            ),
        )
        row = con.execute("SELECT * FROM orders WHERE order_id = ?", (oid,)).fetchone()
    finally:
        con.close()
    return {"ok": True, "order": dict(row)}


def confirm_order_payment(root: Path, order_id: str, *, external_tx_id: str = "") -> dict[str, Any]:
    con = _connect(root)
    try:
        order = con.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
        if not order:
            raise KeyError(f"order not found: {order_id}")
        if order["status"] == "paid":
            lic_st = get_local_license_status(root, order["plugin_id"])
            return {"ok": True, "order": dict(order), "license_jwt": order["license_jwt"], "license_status": lic_st, "already_paid": True}
        listing = con.execute("SELECT * FROM catalog_listings WHERE plugin_id = ?", (order["plugin_id"],)).fetchone()
        dev_name = str(listing["author"]) if listing else "Developer"
        now = int(time.time())
        lic_jwt, exp = issue_license_jwt(
            root,
            plugin_id=order["plugin_id"],
            buyer_id=order["buyer_id"],
            device_fp=order["device_fp"],
            pricing_model=order["pricing_model"],
            order_id=order_id,
        )
        tx_id = str(external_tx_id or f"tx_{order['payment_channel']}_{secrets.token_hex(4)}")
        con.execute(
            """
            UPDATE orders
            SET status = 'paid', license_jwt = ?, expires_at = ?, external_tx_id = ?, paid_at = ?
            WHERE order_id = ?
            """,
            (lic_jwt, exp, tx_id, now, order_id),
        )
        con.execute(
            """
            INSERT INTO ledger_entries (
                order_id, plugin_id, developer_name, gross_cents,
                platform_fee_cents, developer_payout_cents, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'settled_pending_payout', ?)
            """,
            (
                order_id, order["plugin_id"], dev_name,
                int(order["gross_cents"]), int(order["platform_fee_cents"]),
                int(order["developer_payout_cents"]), now,
            ),
        )
        updated = con.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
    finally:
        con.close()

    save_local_license(root, order["plugin_id"], lic_jwt, {
        "order_id": order_id,
        "pricing_model": order["pricing_model"],
        "expires_at": exp,
        "payment_channel": order["payment_channel"],
    })
    return {
        "ok": True,
        "order": dict(updated),
        "license_jwt": lic_jwt,
        "license_status": get_local_license_status(root, order["plugin_id"]),
    }


def _check_download_license(root: Path, plugin_id: str) -> tuple[sqlite3.Row, Path]:
    con = _connect(root)
    try:
        listing = con.execute("SELECT * FROM catalog_listings WHERE plugin_id = ?", (plugin_id,)).fetchone()
    finally:
        con.close()
    if not listing:
        raise KeyError(f"marketplace listing not found: {plugin_id}")
    if listing["pricing_model"] != "free" and int(listing["price_cents"]) > 0:
        lic = get_local_license_status(root, plugin_id)
        if not lic.get("valid"):
            raise PermissionError(f"PAYMENT_REQUIRED: 此插件为付费认证插件（{format_pricing_label(listing['pricing_model'], int(listing['price_cents']), listing['currency'])}），请先购买获取官方 License 授权（{lic.get('reason')}）")
    zp = Path(listing["signed_zip_path"])
    if not zp.is_file():
        raise FileNotFoundError("Signed marketplace package missing on disk")
    return listing, zp


def get_signed_package_bytes(root: Path, plugin_id: str) -> tuple[str, bytes]:
    listing, zp = _check_download_license(root, plugin_id)
    return f"{plugin_id}-{listing['version']}.agplugin", zp.read_bytes()


def install_from_marketplace(root: Path, plugin_id: str) -> dict[str, Any]:
    listing, zp = _check_download_license(root, plugin_id)
    signed_bytes = zp.read_bytes()
    res = ps.install_verified_agplugin_bytes(root, signed_bytes)
    con = _connect(root)
    try:
        con.execute("UPDATE catalog_listings SET downloads = downloads + 1 WHERE plugin_id = ?", (plugin_id,))
    finally:
        con.close()
    return {**res, "marketplace_listing": get_catalog_listing(root, plugin_id)}


def get_revenue_ledger(root: Path) -> dict[str, Any]:
    con = _connect(root)
    try:
        agg = con.execute(
            """
            SELECT
                COUNT(*) AS paid_orders,
                COALESCE(SUM(gross_cents), 0) AS gmv_cents,
                COALESCE(SUM(platform_fee_cents), 0) AS platform_fee_cents,
                COALESCE(SUM(developer_payout_cents), 0) AS developer_payout_cents
            FROM ledger_entries
            """
        ).fetchone()
        entries = [dict(r) for r in con.execute("SELECT * FROM ledger_entries ORDER BY id DESC LIMIT 100").fetchall()]
        orders = [dict(r) for r in con.execute("SELECT order_id, plugin_id, buyer_id, pricing_model, gross_cents, platform_fee_cents, developer_payout_cents, currency, payment_channel, status, expires_at, created_at, paid_at FROM orders ORDER BY created_at DESC LIMIT 100").fetchall()]
    finally:
        con.close()
    return {
        "ok": True,
        "summary": {
            "paid_orders": int(agg["paid_orders"] or 0),
            "gmv_cents": int(agg["gmv_cents"] or 0),
            "platform_fee_cents": int(agg["platform_fee_cents"] or 0),
            "developer_payout_cents": int(agg["developer_payout_cents"] or 0),
            "default_fee_pct": round(DEFAULT_PLATFORM_FEE_BPS / 100.0, 1),
            "default_developer_pct": round((10000 - DEFAULT_PLATFORM_FEE_BPS) / 100.0, 1),
        },
        "entries": entries,
        "orders": orders,
    }


def create_demo_submission(root: Path, *, kind: str = "paid_safe") -> dict[str, Any]:
    """Generate a clean unsigned demo plugin archive and submit it into the real review queue."""
    pid = "cursor-pro-demo" if kind == "paid_safe" else "community-demo-free"
    pmodel = "subscription" if kind == "paid_safe" else "free"
    price_cents = 1290 if kind == "paid_safe" else 0
    manifest = {
        "schema_version": 2,
        "id": pid,
        "name": "Cursor Pro 极速号池管家（示例）" if kind == "paid_safe" else "Kimi Web 桥接池（示例）",
        "short_label": "Cursor管家(示例)" if kind == "paid_safe" else "Kimi桥接(示例)",
        "category": "cli" if kind == "paid_safe" else "web",
        "description": "第三方合规示例插件：仅通过 PluginContext 沙盒调用声明域名，演示完整提审 → 官方 Ed25519 签名 → 付费 License JWT → 75/25 分账流程。",
        "version": "1.0.0",
        "author": "NebulaDev 工作室",
        "permissions": ["pool.accounts", "sso.delegate"],
        "allowed_domains": ["api2.cursor.sh"] if kind == "paid_safe" else ["kimi.moonshot.cn"],
    }
    adapter_py = (
        "def health_check(ctx):\n"
        f"    ctx.assert_domain_allowed('https://{manifest['allowed_domains'][0]}/health')\n"
        "    return {'ok': True, 'plugin_id': ctx.plugin_id}\n"
    ).encode("utf-8")
    zip_bytes = ps.build_signed_demo_agplugin(root, manifest, extra_files={"adapter.py": adapter_py}, signed=False)
    return submit_plugin_package(root, zip_bytes, author=manifest["author"], pricing_model=pmodel, price_cents=price_cents)

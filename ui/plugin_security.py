#!/usr/bin/env python3
"""Official Ed25519 Plugin Signing, Verification & AST Sandbox (Phase 2).

Security guarantees:
- Private Ed25519 root key lives ONLY in `runtime/state/plugin_signing/official_root_private.pem` (0600, gitignored).
- Public verification key lives in `plugins/trust/official_root_public.pem` (0644, publishable).
- Every official & third-party plugin directory must carry `signature.sig` signed over canonical SHA-256 hashes
  of all files inside the directory (no missing/extra executable files, no tampered bytes).
- All `.py` files inside `.agplugin` packages are statically scanned with Python `ast` before installation.
- Third-party plugins run against `PluginContext`, which scopes storage strictly to `runtime/state/plugin_data/<id>`
  and prevents access to raw passwords, 2FA secrets, or non-whitelisted domains.
"""
from __future__ import annotations

import ast
import base64
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.parse
import zipfile
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

PRIVATE_KEY_REL = Path("runtime/state/plugin_signing/official_root_private.pem")
PUBLIC_KEY_REL = Path("plugins/trust/official_root_public.pem")
KEY_ID = "leishen-official-root-v1"
SIGNATURE_FILENAME = "signature.sig"

MAX_ZIP_BYTES = 5 * 1024 * 1024
MAX_SINGLE_FILE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_UNCOMPRESSED_BYTES = 5 * 1024 * 1024
MAX_ZIP_ENTRIES = 128

PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,48}$")
REQUIRED_MANIFEST_FIELDS = ("id", "name", "version", "category", "permissions")

FORBIDDEN_IMPORTS = frozenset({
    "subprocess",
    "ctypes",
    "pty",
    "shutil",
    "socket",
    "multiprocessing",
})

FORBIDDEN_CALL_NAMES = frozenset({
    "eval",
    "exec",
    "compile",
    "__import__",
})

FORBIDDEN_OS_ATTRS = frozenset({
    "system",
    "popen",
    "spawn",
    "spawnl",
    "spawnle",
    "spawnlp",
    "spawnlpe",
    "spawnv",
    "spawnve",
    "spawnvp",
    "spawnvpe",
    "remove",
    "unlink",
    "rmdir",
    "execv",
    "execl",
    "execve",
    "execle",
    "execvp",
    "execlp",
})

FORBIDDEN_LITERALS = (
    "ui_auth.json",
    "official_root_private.pem",
    "google_sso_vault",
    ".ssh",
    "/etc/shadow",
    "id_ed25519",
)

SANDBOX_RULES: list[str] = [
    "禁止导入高危系统模块（subprocess / ctypes / pty / shutil / socket / multiprocessing）",
    "禁止动态执行与进程/删文件调用（eval / exec / compile / __import__ / os.system / os.popen / os.spawn* / os.remove / os.unlink）",
    "禁止引用敏感凭据路径（ui_auth.json / official_root_private.pem / google_sso_vault / .ssh / /etc/shadow / id_ed25519）",
    "数据目录严格隔离于 runtime/state/plugin_data/<plugin_id>（防目录穿越）",
    "仅允许访问 plugin.json allowed_domains 声明的域名；零明文邮箱密码/2FA 接触",
]

_KEY_LOCK = threading.Lock()
_VERIFY_CACHE: dict[str, tuple[tuple[Any, ...], dict[str, Any]]] = {}


def canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _public_key_fingerprint(pub_pem: bytes) -> str:
    return _sha256_hex(pub_pem)[:16]


def ensure_official_keypair(root: Path) -> str:
    """Create the official Ed25519 root keypair once if missing. Returns public key fingerprint."""
    priv_path = root / PRIVATE_KEY_REL
    pub_path = root / PUBLIC_KEY_REL
    with _KEY_LOCK:
        if priv_path.is_file() and pub_path.is_file():
            return _public_key_fingerprint(pub_path.read_bytes())

        if not priv_path.is_file():
            priv_key = ed25519.Ed25519PrivateKey.generate()
            priv_pem = priv_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
            priv_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".priv.", suffix=".tmp", dir=str(priv_path.parent))
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(priv_pem)
                os.chmod(tmp, 0o600)
                os.replace(tmp, priv_path)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
        else:
            priv_key = serialization.load_pem_private_key(priv_path.read_bytes(), password=None)
            if not isinstance(priv_key, ed25519.Ed25519PrivateKey):
                raise RuntimeError("Existing official private key is not Ed25519")

        pub_pem = priv_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        pub_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".pub.", suffix=".tmp", dir=str(pub_path.parent))
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(pub_pem)
            os.chmod(tmp, 0o644)
            os.replace(tmp, pub_path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        return _public_key_fingerprint(pub_pem)


def _load_private_key(root: Path) -> ed25519.Ed25519PrivateKey:
    ensure_official_keypair(root)
    key = serialization.load_pem_private_key((root / PRIVATE_KEY_REL).read_bytes(), password=None)
    if not isinstance(key, ed25519.Ed25519PrivateKey):
        raise RuntimeError("Official private key is not Ed25519")
    return key


def _load_public_key(root: Path) -> tuple[ed25519.Ed25519PublicKey, str]:
    pub_path = root / PUBLIC_KEY_REL
    if not pub_path.is_file():
        ensure_official_keypair(root)
    pub_pem = pub_path.read_bytes()
    key = serialization.load_pem_public_key(pub_pem)
    if not isinstance(key, ed25519.Ed25519PublicKey):
        raise RuntimeError("Official public key is not Ed25519")
    return key, _public_key_fingerprint(pub_pem)


def get_trust_info(root: Path) -> dict[str, Any]:
    fp = ensure_official_keypair(root)
    pub_pem = (root / PUBLIC_KEY_REL).read_text(encoding="utf-8")
    return {
        "key_id": KEY_ID,
        "algorithm": "ed25519",
        "public_key_fingerprint": fp,
        "public_key_pem": pub_pem,
        "sandbox_rules": list(SANDBOX_RULES),
    }


def _collect_dir_files(plugin_dir: Path) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for p in sorted(plugin_dir.rglob("*")):
        rel = p.relative_to(plugin_dir)
        parts = rel.parts
        if "__pycache__" in parts or any(pt.startswith(".") for pt in parts):
            continue
        if p.is_symlink():
            raise ValueError(f"Symlink not allowed in plugin directory: {rel.as_posix()}")
        if not p.is_file():
            continue
        rel_posix = rel.as_posix()
        if rel_posix == SIGNATURE_FILENAME:
            continue
        files[rel_posix] = p.read_bytes()
    return files


def _build_signature_doc(
    priv_key: ed25519.Ed25519PrivateKey,
    fingerprint: str,
    manifest: dict[str, Any],
    files_bytes: dict[str, bytes],
) -> dict[str, Any]:
    file_hashes = {rel: _sha256_hex(data) for rel, data in sorted(files_bytes.items())}
    signed_payload = {
        "key_id": KEY_ID,
        "plugin_id": str(manifest.get("id") or ""),
        "version": str(manifest.get("version") or ""),
        "files": file_hashes,
    }
    sig_raw = priv_key.sign(canonical_json_bytes(signed_payload))
    return {
        "schema_version": 1,
        "algorithm": "ed25519",
        "key_id": KEY_ID,
        "fingerprint": fingerprint,
        "signed_at": int(time.time()),
        "payload": signed_payload,
        "signature_b64": base64.b64encode(sig_raw).decode("ascii"),
    }


def _verify_files_against_sig_doc(
    root: Path,
    manifest: dict[str, Any],
    files_bytes: dict[str, bytes],
    sig_doc: dict[str, Any],
) -> dict[str, Any]:
    pub_key, fp = _load_public_key(root)
    if not isinstance(sig_doc, dict):
        return {"verified": False, "key_id": "", "fingerprint": fp, "reason": "signature.sig 格式无效", "signed_at": 0, "files_checked": 0}
    if sig_doc.get("algorithm") != "ed25519":
        return {"verified": False, "key_id": str(sig_doc.get("key_id") or ""), "fingerprint": fp, "reason": "仅支持 Ed25519 签名算法", "signed_at": 0, "files_checked": 0}
    payload = sig_doc.get("payload")
    sig_b64 = str(sig_doc.get("signature_b64") or "")
    if not isinstance(payload, dict) or not sig_b64:
        return {"verified": False, "key_id": str(sig_doc.get("key_id") or ""), "fingerprint": fp, "reason": "缺少签名载荷或 signature_b64", "signed_at": 0, "files_checked": 0}
    if payload.get("key_id") != KEY_ID:
        return {"verified": False, "key_id": str(payload.get("key_id") or ""), "fingerprint": fp, "reason": f"未知签名密钥 ID: {payload.get('key_id')}", "signed_at": 0, "files_checked": 0}
    try:
        sig_raw = base64.b64decode(sig_b64.encode("ascii"), validate=True)
        pub_key.verify(sig_raw, canonical_json_bytes(payload))
    except (InvalidSignature, ValueError):
        return {"verified": False, "key_id": KEY_ID, "fingerprint": fp, "reason": "Ed25519 数字签名校验失败（非官方签发或载荷被篡改）", "signed_at": 0, "files_checked": 0}

    expected_files = payload.get("files")
    if not isinstance(expected_files, dict) or "plugin.json" not in expected_files:
        return {"verified": False, "key_id": KEY_ID, "fingerprint": fp, "reason": "签名文件清单缺失 plugin.json", "signed_at": 0, "files_checked": 0}

    actual_hashes = {rel: _sha256_hex(data) for rel, data in sorted(files_bytes.items())}
    if set(actual_hashes.keys()) != set(expected_files.keys()):
        extra = sorted(set(actual_hashes.keys()) - set(expected_files.keys()))
        missing = sorted(set(expected_files.keys()) - set(actual_hashes.keys()))
        detail = []
        if extra:
            detail.append(f"存在未签名附加文件: {extra[:3]}")
        if missing:
            detail.append(f"缺少已签名文件: {missing[:3]}")
        return {"verified": False, "key_id": KEY_ID, "fingerprint": fp, "reason": "; ".join(detail), "signed_at": int(sig_doc.get("signed_at") or 0), "files_checked": len(actual_hashes)}

    for rel, exp_h in expected_files.items():
        if actual_hashes.get(rel) != exp_h:
            return {"verified": False, "key_id": KEY_ID, "fingerprint": fp, "reason": f"文件哈希不匹配（已被篡改）: {rel}", "signed_at": int(sig_doc.get("signed_at") or 0), "files_checked": len(actual_hashes)}

    if str(payload.get("plugin_id") or "") != str(manifest.get("id") or ""):
        return {"verified": False, "key_id": KEY_ID, "fingerprint": fp, "reason": "签名 plugin_id 与 plugin.json 不一致", "signed_at": int(sig_doc.get("signed_at") or 0), "files_checked": len(actual_hashes)}
    if str(payload.get("version") or "") != str(manifest.get("version") or ""):
        return {"verified": False, "key_id": KEY_ID, "fingerprint": fp, "reason": "签名 version 与 plugin.json 不一致", "signed_at": int(sig_doc.get("signed_at") or 0), "files_checked": len(actual_hashes)}

    return {
        "verified": True,
        "key_id": KEY_ID,
        "fingerprint": fp,
        "reason": "Ed25519 官方签名与文件完整性校验通过",
        "signed_at": int(sig_doc.get("signed_at") or 0),
        "files_checked": len(actual_hashes),
    }


def sign_plugin_directory(root: Path, plugin_dir: Path) -> dict[str, Any]:
    priv_key = _load_private_key(root)
    _, fp = _load_public_key(root)
    manifest_path = plugin_dir / "plugin.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing plugin.json in {plugin_dir}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files_bytes = _collect_dir_files(plugin_dir)
    sig_doc = _build_signature_doc(priv_key, fp, manifest, files_bytes)
    sig_path = plugin_dir / SIGNATURE_FILENAME
    sig_path.write_text(json.dumps(sig_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(sig_path, 0o644)
    _VERIFY_CACHE.pop(str(plugin_dir.resolve()), None)
    return sig_doc


def verify_plugin_directory(root: Path, plugin_dir: Path) -> dict[str, Any]:
    cache_key = str(plugin_dir.resolve())
    try:
        pub_path = root / PUBLIC_KEY_REL
        stat_sig = []
        if pub_path.is_file():
            st = pub_path.stat()
            stat_sig.append(("__pub__", st.st_mtime_ns, st.st_size))
        for p in sorted(plugin_dir.rglob("*")):
            if "__pycache__" in p.parts:
                continue
            if p.is_file() or p.is_symlink():
                st = p.lstat()
                stat_sig.append((p.relative_to(plugin_dir).as_posix(), st.st_mtime_ns, st.st_size))
        cache_token = tuple(stat_sig)
        cached = _VERIFY_CACHE.get(cache_key)
        if cached and cached[0] == cache_token:
            return dict(cached[1])
    except Exception:
        cache_token = ()

    manifest_path = plugin_dir / "plugin.json"
    sig_path = plugin_dir / SIGNATURE_FILENAME
    if not manifest_path.is_file():
        return {"verified": False, "key_id": "", "fingerprint": "", "reason": "缺少 plugin.json", "signed_at": 0, "files_checked": 0}
    if not sig_path.is_file():
        return {"verified": False, "key_id": "", "fingerprint": "", "reason": "缺少官方 signature.sig 签名文件", "signed_at": 0, "files_checked": 0}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        sig_doc = json.loads(sig_path.read_text(encoding="utf-8"))
        files_bytes = _collect_dir_files(plugin_dir)
        res = _verify_files_against_sig_doc(root, manifest, files_bytes, sig_doc)
    except Exception as exc:
        res = {"verified": False, "key_id": "", "fingerprint": "", "reason": f"验签异常: {exc}", "signed_at": 0, "files_checked": 0}

    if cache_token:
        _VERIFY_CACHE[cache_key] = (cache_token, dict(res))
    return res


def sign_all_official_manifests(root: Path, *, force: bool = False) -> dict[str, Any]:
    ensure_official_keypair(root)
    base = root / "plugins" / "platforms"
    signed: list[str] = []
    skipped: list[str] = []
    if not base.is_dir():
        return {"signed": signed, "skipped": skipped}
    for d in sorted(base.iterdir()):
        if not d.is_dir() or not (d / "plugin.json").is_file():
            continue
        if force or not (d / SIGNATURE_FILENAME).is_file():
            sign_plugin_directory(root, d)
            signed.append(d.name)
        else:
            skipped.append(d.name)
    return {"signed": signed, "skipped": skipped}


def scan_python_source(code: str, filename: str = "adapter.py") -> dict[str, Any]:
    """Static AST security scanner for plugin Python code."""
    violations: list[str] = []
    try:
        tree = ast.parse(code, filename=filename)
    except SyntaxError as exc:
        return {"safe": False, "violations": [f"{filename}:{exc.lineno}: Python 语法错误: {exc.msg}"]}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = (alias.name or "").split(".", 1)[0]
                if top in FORBIDDEN_IMPORTS:
                    violations.append(f"{filename}:{node.lineno}: 禁止导入高危模块 '{alias.name}'")
        elif isinstance(node, ast.ImportFrom):
            top = (node.module or "").split(".", 1)[0]
            if top in FORBIDDEN_IMPORTS:
                violations.append(f"{filename}:{node.lineno}: 禁止从高危模块 '{node.module}' 导入")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALL_NAMES:
                violations.append(f"{filename}:{node.lineno}: 禁止调用 '{node.func.id}()'")
            elif isinstance(node.func, ast.Attribute):
                attr = node.func.attr
                if isinstance(node.func.value, ast.Name) and node.func.value.id == "os" and attr in FORBIDDEN_OS_ATTRS:
                    violations.append(f"{filename}:{node.lineno}: 禁止调用 'os.{attr}()'")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            low = node.value.lower()
            for lit in FORBIDDEN_LITERALS:
                if lit in low:
                    violations.append(f"{filename}:{node.lineno}: 禁止引用敏感路径/凭据字面量 '{lit}'")

    return {"safe": len(violations) == 0, "violations": violations}


class PluginContext:
    """Restricted runtime sandbox handed to verified third-party plugins."""

    def __init__(self, root: Path, plugin_id: str, manifest: dict[str, Any]) -> None:
        if not PLUGIN_ID_RE.match(plugin_id):
            raise ValueError(f"Invalid plugin_id: {plugin_id}")
        self._root = root.resolve()
        self._plugin_id = plugin_id
        self._manifest = dict(manifest or {})
        base = (self._root / "runtime" / "state" / "plugin_data").resolve()
        data_dir = (base / plugin_id).resolve()
        if base not in data_dir.parents:
            raise PermissionError("Plugin data dir escapes sandbox boundary")
        data_dir.mkdir(parents=True, exist_ok=True)
        self._data_dir = data_dir
        raw_domains = self._manifest.get("allowed_domains") or []
        self._allowed_domains = tuple(
            str(d).strip().lower().lstrip(".") for d in raw_domains if str(d).strip()
        )

    @property
    def plugin_id(self) -> str:
        return self._plugin_id

    @property
    def plugin_data_dir(self) -> Path:
        return self._data_dir

    @property
    def allowed_domains(self) -> tuple[str, ...]:
        return self._allowed_domains

    def assert_domain_allowed(self, url: str) -> str:
        parsed = urllib.parse.urlparse(str(url or "").strip())
        if parsed.scheme not in ("http", "https"):
            raise PermissionError(f"Unsupported URL scheme: {parsed.scheme}")
        host = (parsed.hostname or "").lower()
        if not host:
            raise PermissionError("URL missing hostname")
        if not self._allowed_domains:
            raise PermissionError(f"Plugin '{self._plugin_id}' declared no allowed_domains")
        for dom in self._allowed_domains:
            if host == dom or host.endswith("." + dom):
                return url
        raise PermissionError(f"Domain '{host}' is not in plugin allowed_domains: {self._allowed_domains}")

    def request_delegated_sso(self, email: str, target_url: str) -> dict[str, Any]:
        """Host-mediated SSO delegation stub. Never exposes raw passwords or 2FA secrets."""
        self.assert_domain_allowed(target_url)
        return {
            "ok": False,
            "delegated": True,
            "status": "pending_host_bridge",
            "plugin_id": self._plugin_id,
            "email_hint": str(email or "").strip().lower(),
            "target_url": target_url,
            "note": "宿主仅委托发起 SSO，严禁向插件暴露明文密码或 2FA 密钥",
        }


def _safe_extract_zip_bytes(zip_bytes: bytes) -> tuple[dict[str, bytes], str]:
    if not zip_bytes:
        return {}, "插件包内容为空"
    if len(zip_bytes) > MAX_ZIP_BYTES:
        return {}, f"插件包过大（超过 {MAX_ZIP_BYTES // (1024 * 1024)}MB 限制）"
    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes), mode="r")
    except zipfile.BadZipFile:
        return {}, "无效的 .agplugin / .zip 压缩包"

    files_bytes: dict[str, bytes] = {}
    total_size = 0
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            return {}, f"插件包文件数量超限（>{MAX_ZIP_ENTRIES}）"
        for info in infos:
            name = info.filename.replace("\\", "/")
            if not name or name.endswith("/"):
                continue
            p = Path(name)
            if p.is_absolute() or ".." in p.parts or name.startswith("/"):
                return {}, f"检测到非法压缩路径（zip-slip 防护）: {name}"
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                return {}, f"插件包不允许包含符号链接: {name}"
            if info.file_size > MAX_SINGLE_FILE_BYTES:
                return {}, f"单文件超过 2MB 限制: {name}"
            total_size += info.file_size
            if total_size > MAX_TOTAL_UNCOMPRESSED_BYTES:
                return {}, "解压后总大小超过 5MB 限制"
            rel_parts = [pt for pt in p.parts if pt not in ("", ".")]
            if any(pt == "__pycache__" for pt in rel_parts):
                continue
            rel_posix = "/".join(rel_parts)
            data = zf.read(info.filename)
            if len(data) > MAX_SINGLE_FILE_BYTES:
                return {}, f"单文件读取超限: {name}"
            files_bytes[rel_posix] = data
    return files_bytes, ""


def verify_agplugin_bytes(root: Path, zip_bytes: bytes) -> dict[str, Any]:
    files_bytes, err = _safe_extract_zip_bytes(zip_bytes)
    if err:
        return {
            "ok": False,
            "verified": False,
            "sandbox_safe": False,
            "manifest": None,
            "signature_report": {"verified": False, "reason": err},
            "sandbox_report": {"safe": False, "violations": []},
            "error": err,
        }

    if "plugin.json" not in files_bytes:
        top_dirs = {k.split("/", 1)[0] for k in files_bytes if "/" in k}
        if len(top_dirs) == 1:
            prefix = next(iter(top_dirs)) + "/"
            if all(k.startswith(prefix) for k in files_bytes):
                files_bytes = {k[len(prefix):]: v for k, v in files_bytes.items()}

    if "plugin.json" not in files_bytes:
        msg = "插件包缺少 plugin.json"
        return {"ok": False, "verified": False, "sandbox_safe": False, "manifest": None, "signature_report": {"verified": False, "reason": msg}, "sandbox_report": {"safe": False, "violations": []}, "error": msg}

    try:
        manifest = json.loads(files_bytes["plugin.json"].decode("utf-8"))
    except Exception as exc:
        msg = f"plugin.json 解析失败: {exc}"
        return {"ok": False, "verified": False, "sandbox_safe": False, "manifest": None, "signature_report": {"verified": False, "reason": msg}, "sandbox_report": {"safe": False, "violations": []}, "error": msg}

    if not isinstance(manifest, dict):
        msg = "plugin.json 必须是 JSON 对象"
        return {"ok": False, "verified": False, "sandbox_safe": False, "manifest": None, "signature_report": {"verified": False, "reason": msg}, "sandbox_report": {"safe": False, "violations": []}, "error": msg}

    missing_fields = [k for k in REQUIRED_MANIFEST_FIELDS if k not in manifest]
    if missing_fields:
        msg = f"plugin.json 缺少必填字段: {', '.join(missing_fields)}"
        return {"ok": False, "verified": False, "sandbox_safe": False, "manifest": manifest, "signature_report": {"verified": False, "reason": msg}, "sandbox_report": {"safe": False, "violations": []}, "error": msg}

    pid = str(manifest.get("id") or "").strip().lower()
    if not PLUGIN_ID_RE.match(pid):
        msg = f"非法的插件 ID: {pid}"
        return {"ok": False, "verified": False, "sandbox_safe": False, "manifest": manifest, "signature_report": {"verified": False, "reason": msg}, "sandbox_report": {"safe": False, "violations": []}, "error": msg}

    sig_bytes = files_bytes.get(SIGNATURE_FILENAME)
    files_for_hash = {k: v for k, v in files_bytes.items() if k != SIGNATURE_FILENAME}
    if not sig_bytes:
        fp = _public_key_fingerprint((root / PUBLIC_KEY_REL).read_bytes()) if (root / PUBLIC_KEY_REL).is_file() else ""
        sig_report = {"verified": False, "key_id": "", "fingerprint": fp, "reason": "未持有官方有效 Ed25519 签名（缺少 signature.sig）", "signed_at": 0, "files_checked": len(files_for_hash)}
    else:
        try:
            sig_doc = json.loads(sig_bytes.decode("utf-8"))
            sig_report = _verify_files_against_sig_doc(root, manifest, files_for_hash, sig_doc)
        except Exception as exc:
            sig_report = {"verified": False, "key_id": "", "fingerprint": "", "reason": f"signature.sig 解析失败: {exc}", "signed_at": 0, "files_checked": len(files_for_hash)}

    all_violations: list[str] = []
    py_count = 0
    for rel, raw in sorted(files_for_hash.items()):
        if rel.endswith(".py"):
            py_count += 1
            try:
                src = raw.decode("utf-8")
            except UnicodeDecodeError:
                all_violations.append(f"{rel}: 无法按 UTF-8 解码 Python 源码")
                continue
            scan = scan_python_source(src, filename=rel)
            if not scan["safe"]:
                all_violations.extend(scan["violations"])

    sandbox_report = {
        "safe": len(all_violations) == 0,
        "py_files_scanned": py_count,
        "violations": all_violations,
    }
    verified = bool(sig_report.get("verified"))
    sandbox_safe = bool(sandbox_report["safe"])
    ok = verified and sandbox_safe
    err_msg = ""
    if not verified:
        err_msg = str(sig_report.get("reason") or "未通过官方 Ed25519 签名校验")
    elif not sandbox_safe:
        err_msg = f"AST 安全扫描拦截: {all_violations[0]}"

    return {
        "ok": ok,
        "verified": verified,
        "sandbox_safe": sandbox_safe,
        "manifest": manifest,
        "signature_report": sig_report,
        "sandbox_report": sandbox_report,
        "files": sorted(files_for_hash.keys()),
        "error": err_msg,
    }


def install_verified_agplugin_bytes(root: Path, zip_bytes: bytes) -> dict[str, Any]:
    report = verify_agplugin_bytes(root, zip_bytes)
    if not report["ok"]:
        raise PermissionError(report.get("error") or "Plugin package rejected by security policy")

    files_bytes, _ = _safe_extract_zip_bytes(zip_bytes)
    if "plugin.json" not in files_bytes:
        top_dirs = {k.split("/", 1)[0] for k in files_bytes if "/" in k}
        prefix = next(iter(top_dirs)) + "/"
        files_bytes = {k[len(prefix):]: v for k, v in files_bytes.items()}

    manifest = report["manifest"]
    pid = str(manifest["id"]).strip().lower()
    official_dir = root / "plugins" / "platforms" / pid
    if official_dir.is_dir():
        raise PermissionError(f"不能用第三方插件包覆盖官方核心插件 ID: {pid}")

    tp_root = (root / "plugins" / "third-party").resolve()
    tp_root.mkdir(parents=True, exist_ok=True)
    dest = (tp_root / pid).resolve()
    if tp_root not in dest.parents:
        raise PermissionError("Invalid target extraction path")

    tmp_dir = Path(tempfile.mkdtemp(prefix=f".install_{pid}_", dir=str(tp_root)))
    try:
        for rel, data in files_bytes.items():
            out_fp = (tmp_dir / rel).resolve()
            if tmp_dir.resolve() not in out_fp.parents:
                raise PermissionError(f"Path escape blocked: {rel}")
            out_fp.parent.mkdir(parents=True, exist_ok=True)
            out_fp.write_bytes(data)
            os.chmod(out_fp, 0o644)
        if dest.exists():
            shutil.rmtree(dest)
        os.replace(tmp_dir, dest)
    finally:
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)

    _VERIFY_CACHE.pop(str(dest), None)
    return {
        "ok": True,
        "plugin_id": pid,
        "install_dir": str(dest),
        "manifest": manifest,
        "signature_report": report["signature_report"],
        "sandbox_report": report["sandbox_report"],
    }


def build_signed_demo_agplugin(
    root: Path,
    manifest: dict[str, Any],
    extra_files: dict[str, bytes] | None = None,
    *,
    signed: bool = True,
    tamper_after_sign: bool = False,
) -> bytes:
    """Helper strictly for automated red-team self-tests."""
    files: dict[str, bytes] = {"plugin.json": json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")}
    for rel, raw in (extra_files or {}).items():
        files[rel] = raw

    sig_doc: dict[str, Any] | None = None
    if signed:
        priv_key = _load_private_key(root)
        _, fp = _load_public_key(root)
        sig_doc = _build_signature_doc(priv_key, fp, manifest, files)

    if tamper_after_sign:
        files["plugin.json"] = files["plugin.json"] + b" "

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, data in sorted(files.items()):
            zf.writestr(rel, data)
        if sig_doc is not None:
            zf.writestr(SIGNATURE_FILENAME, json.dumps(sig_doc, ensure_ascii=False, indent=2).encode("utf-8"))
    return buf.getvalue()

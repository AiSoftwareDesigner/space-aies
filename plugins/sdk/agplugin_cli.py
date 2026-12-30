#!/usr/bin/env python3
"""Developer SDK CLI for building and packing Leishen `.agplugin` packages (stdlib-only).

Usage:
  python3 plugins/sdk/agplugin_cli.py init my-plugin --name "My Platform" --category api --price-model free --price-yuan 0
  python3 plugins/sdk/agplugin_cli.py pack ./my-plugin -o ./my-plugin.agplugin
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path

PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,48}$")
VALID_CATEGORIES = ("cli", "web", "media", "api")
VALID_PRICE_MODELS = ("free", "one_time", "subscription")
REQUIRED_FIELDS = ("id", "name", "version", "category", "permissions")


def _pricing_label(model: str, price_cents: int) -> str:
    if model == "free" or price_cents <= 0:
        return "认证免费"
    yuan = price_cents / 100.0
    txt = f"{int(yuan)}" if price_cents % 100 == 0 else f"{yuan:.2f}".rstrip("0").rstrip(".")
    if model == "one_time":
        return f"¥{txt} 买断"
    return f"¥{txt}/月"


def cmd_init(args: argparse.Namespace) -> int:
    pid = str(args.plugin_id or "").strip().lower()
    if not PLUGIN_ID_RE.match(pid):
        print(f"ERROR: invalid plugin_id '{pid}' (must match {PLUGIN_ID_RE.pattern})", file=sys.stderr)
        return 1
    cat = str(args.category or "api").strip().lower()
    if cat not in VALID_CATEGORIES:
        print(f"ERROR: category must be one of {VALID_CATEGORIES}", file=sys.stderr)
        return 1
    pmodel = str(args.price_model or "free").strip().lower()
    if pmodel not in VALID_PRICE_MODELS:
        print(f"ERROR: price-model must be one of {VALID_PRICE_MODELS}", file=sys.stderr)
        return 1
    price_cents = 0 if pmodel == "free" else max(0, int(round(float(args.price_yuan or 0) * 100)))

    out_dir = Path(args.dir or pid).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": 2,
        "id": pid,
        "name": args.name or pid,
        "short_label": args.short_label or args.name or pid,
        "category": cat,
        "description": args.description or f"{args.name or pid} 第三方认证账号池扩展插件",
        "version": args.version or "1.0.0",
        "author": args.author or "Community Developer",
        "trust_level": "community",
        "pricing": {
            "model": pmodel,
            "price_cents": price_cents,
            "currency": "CNY",
            "label": _pricing_label(pmodel, price_cents),
        },
        "permissions": ["pool.accounts", "sso.delegate"],
        "allowed_domains": [d.strip().lower() for d in str(args.domain or "api.example.com").split(",") if d.strip()],
        "gateway_integrated": False,
    }
    (out_dir / "plugin.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    adapter_code = f'''"""Account pool adapter for {manifest["name"]} ({pid}).

Security rules:
- Do NOT import subprocess, ctypes, pty, shutil, socket, multiprocessing.
- Do NOT call eval/exec/compile/__import__ or os.system/os.popen/os.remove.
- Use `ctx` (PluginContext) for isolated storage and delegated SSO only.
"""
from __future__ import annotations

from typing import Any


def health_check(ctx: Any) -> dict[str, Any]:
    return {{
        "ok": True,
        "plugin_id": ctx.plugin_id,
        "allowed_domains": list(ctx.allowed_domains),
    }}


def list_accounts(ctx: Any) -> list[dict[str, Any]]:
    state_file = ctx.plugin_data_dir / "accounts.json"
    if not state_file.is_file():
        return []
    import json
    data = json.loads(state_file.read_text(encoding="utf-8"))
    return data if isinstance(data, list) else []
'''
    (out_dir / "adapter.py").write_text(adapter_code, encoding="utf-8")
    print(f"Created plugin scaffold at {out_dir}")
    print(f"  - {out_dir / 'plugin.json'}")
    print(f"  - {out_dir / 'adapter.py'}")
    print(f"Next: python3 plugins/sdk/agplugin_cli.py pack {out_dir} -o {pid}.agplugin")
    return 0


def cmd_pack(args: argparse.Namespace) -> int:
    src_dir = Path(args.plugin_dir).resolve()
    manifest_path = src_dir / "plugin.json"
    if not manifest_path.is_file():
        print(f"ERROR: missing plugin.json in {src_dir}", file=sys.stderr)
        return 1
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    missing = [k for k in REQUIRED_FIELDS if k not in manifest]
    if missing:
        print(f"ERROR: plugin.json missing required fields: {missing}", file=sys.stderr)
        return 1
    pid = str(manifest["id"]).strip().lower()
    if not PLUGIN_ID_RE.match(pid):
        print(f"ERROR: invalid plugin id '{pid}'", file=sys.stderr)
        return 1

    out_path = Path(args.output or f"{pid}-{manifest['version']}.agplugin").resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with zipfile.ZipFile(out_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(src_dir.rglob("*")):
            rel = p.relative_to(src_dir)
            parts = rel.parts
            if any(pt.startswith(".") or pt in ("__pycache__", ".git") for pt in parts):
                continue
            if not p.is_file():
                continue
            rel_posix = rel.as_posix()
            if rel_posix == "signature.sig":
                continue
            zf.write(p, arcname=rel_posix)
            count += 1

    digest = hashlib.sha256(out_path.read_bytes()).hexdigest()
    print(f"Packed {count} files -> {out_path}")
    print(f"SHA-256: {digest}")
    print("Submit this unsigned .agplugin via WebUI -> 插件生态市场 -> 提审与分账台 (or POST /api/marketplace/submissions)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Leishen Plugin Developer SDK CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Scaffold a new plugin project")
    p_init.add_argument("plugin_id")
    p_init.add_argument("--name", default="")
    p_init.add_argument("--short-label", default="")
    p_init.add_argument("--description", default="")
    p_init.add_argument("--author", default="Community Developer")
    p_init.add_argument("--version", default="1.0.0")
    p_init.add_argument("--category", default="api", choices=VALID_CATEGORIES)
    p_init.add_argument("--price-model", default="free", choices=VALID_PRICE_MODELS)
    p_init.add_argument("--price-yuan", type=float, default=0.0)
    p_init.add_argument("--domain", default="api.example.com", help="Comma-separated allowed_domains")
    p_init.add_argument("--dir", default="")
    p_init.set_defaults(func=cmd_init)

    p_pack = sub.add_parser("pack", help="Pack a plugin directory into an unsigned .agplugin archive")
    p_pack.add_argument("plugin_dir")
    p_pack.add_argument("-o", "--output", default="")
    p_pack.set_defaults(func=cmd_pack)

    args = ap.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

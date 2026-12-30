#!/usr/bin/env python3
"""Idempotently install/patch 9-pool onboarding & auto-login scripts into OPENAB_HOME/bots/.

Used during leishen deployment (preserves existing *.bak backups).
"""
from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

ROOT = Path(os.environ.get("OPENAB_HOME") or "/home/ubuntu/ai-group-chat")
SCRIPTS = Path(__file__).resolve().parent
UI_DIR = SCRIPTS.parent
STAMP = str(int(time.time()))


def _backup_once(path: Path) -> None:
    if path.is_file():
        bak = path.with_name(f"{path.name}.bak-{STAMP}")
        if not bak.exists():
            shutil.copy2(path, bak)


def _install(src: Path, dst: Path, mode: int = 0o755) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    os.chmod(dst, mode)


def patch_gemini_auto_login() -> str:
    p = ROOT / "bots/gemini-web/auto_login_google.py"
    if not p.is_file():
        return "skip missing auto_login_google.py"
    src = p.read_text(encoding="utf-8")
    if "cred_lookup" in src:
        return "gemini-web/auto_login_google.py already patched"
    _backup_once(p)

    # 1. Inject --email CLI flag
    old_arg = '    parser.add_argument("--secret", help="Base32 secret for TOTP")'
    new_arg = (
        '    parser.add_argument("--secret", help="Base32 secret for TOTP")\n'
        '    parser.add_argument("--email", default="", help="Override/explicit email address")'
    )
    if old_arg in src:
        src = src.replace(old_arg, new_arg, 1)

    # 2. Merge unified cred_lookup + clear :8796 cooldown on success
    old_login = '''    if args.cmd == "login":
        if not args.acct:
            sys.exit("请指定要登录的账号，例如 acct12")
        creds = matrix.get(args.acct)
        if not creds:
            sys.exit(f"在矩阵中未找到 {args.acct} 的凭据配置")
        ok = login_google(args.acct, creds, headful=args.headful)
        if ok:
            print(f"✔ {args.acct} 登录成功，正在进行无头探活回读校验...")
            subprocess.run([sys.executable, os.path.join(DIR, "accounts.py"), "reset", args.acct])
            subprocess.run([sys.executable, os.path.join(DIR, "accounts.py"), "check", args.acct])
        else:
            print(f"✖ {args.acct} 登录未完成，请检查截图或日志。")'''
    new_login = '''    if args.cmd == "login":
        if not args.acct:
            sys.exit("请指定要登录的账号，例如 acct12")
        root_dir = os.path.abspath(os.path.join(DIR, "..", ".."))
        shared_dir = os.path.join(root_dir, "bots", "shared")
        if shared_dir not in sys.path:
            sys.path.insert(0, shared_dir)
        creds = dict(matrix.get(args.acct) or {})
        try:
            import cred_lookup  # type: ignore
            from pathlib import Path as _P

            uc = cred_lookup.load_credentials_for_account(_P(root_dir), pool="gemini-web", acct=args.acct, email=args.email)
            for k in ("email", "raw_email", "password", "recovery_email"):
                if uc.get(k) and not creds.get(k):
                    creds[k] = uc[k]
            if uc.get("totp_secret") and not (creds.get("2fa_secret") or creds.get("2fa_key")):
                creds["2fa_secret"] = uc["totp_secret"]
        except Exception:
            pass
        if args.email and not (creds.get("raw_email") or creds.get("email")):
            creds["raw_email"] = args.email
            creds["email"] = args.email
        if not creds or not (creds.get("raw_email") or creds.get("email")) or not creds.get("password"):
            sys.exit(f"在矩阵或 UI 凭据库中未找到 {args.acct} 的完整账号密码配置（请点「桌面交互」 ./login.sh {args.acct} 或补充密码）")
        ok = login_google(args.acct, creds, headful=args.headful)
        if ok:
            print(f"✔ {args.acct} 登录成功，正在进行无头探活回读校验...")
            subprocess.run([sys.executable, os.path.join(DIR, "accounts.py"), "reset", args.acct])
            subprocess.run([sys.executable, os.path.join(DIR, "accounts.py"), "check", args.acct])
            try:
                import cred_lookup  # type: ignore
                from pathlib import Path as _P
                cred_lookup.clear_web_bridge_cooldown(_P(root_dir), "gemini-web", args.acct)
            except Exception:
                pass
        else:
            print(f"✖ {args.acct} 登录未完成，请检查截图或日志。")'''
    if old_login not in src:
        return "warn: login block in auto_login_google.py mismatched"
    src = src.replace(old_login, new_login, 1)
    p.write_text(src, encoding="utf-8")
    return "patched gemini-web/auto_login_google.py"


def patch_claude_pool() -> str:
    p = ROOT / "bots/claude/pool.py"
    if not p.is_file():
        return "skip missing claude/pool.py"
    src = p.read_text(encoding="utf-8")
    if "_probe_oauth" in src:
        return "claude/pool.py already patched"
    _backup_once(p)
    old_fn = '''def probe_account(acct: dict) -> tuple[bool, str]:
    """Test account against gateway /v1/models or Anthropic /v1/messages."""
    key = acct.get("key", "")'''
    new_fn = '''def probe_account(acct: dict) -> tuple[bool, str]:
    """Test account against gateway /v1/models, Anthropic /v1/messages, or isolated OAuth HOME."""
    key = str(acct.get("key") or acct.get("api_key") or "").strip()
    if not key:
        try:
            import claude_login as _cl  # type: ignore
            return _cl._probe_oauth(str(acct.get("name") or ""))
        except Exception:
            pass'''
    if old_fn not in src:
        return "warn: probe_account in claude/pool.py mismatched"
    src = src.replace(old_fn, new_fn, 1)
    p.write_text(src, encoding="utf-8")
    return "patched claude/pool.py"


def patch_agy_relogin_safe() -> str:
    p = ROOT / "bots/antigravity/relogin-safe.sh"
    if not p.is_file():
        return "skip missing antigravity/relogin-safe.sh"
    src = p.read_text(encoding="utf-8")
    if "auto_add_and_seed.py" in src:
        return "antigravity/relogin-safe.sh already patched"
    _backup_once(p)
    old_guard = '''if [ "${AGY_ALLOW_LOCAL_LOGIN:-}" != "1" ]; then
  echo "FORBIDDEN: set AGY_ALLOW_LOCAL_LOGIN=1 for ThinkBook captain login; tokens seed to ECS." >&2
  echo "禁止：雷神禁止本机登录。ThinkBook 队长登录需 AGY_ALLOW_LOCAL_LOGIN=1；票种子写 ECS；勿在 ECS 装浏览器登录。" >&2
  exit 1
fi'''
    new_guard = '''DIR="$(cd "$(dirname "$0")" && pwd)"
if [ "${AGY_ALLOW_LOCAL_LOGIN:-}" != "1" ]; then
  ACCT="${1:-}"
  if [ -n "$ACCT" ] && [ -f "$DIR/bin/auto_add_and_seed.py" ]; then
    exec python3 "$DIR/bin/auto_add_and_seed.py" --acct "$ACCT"
  fi
  echo "FORBIDDEN: set AGY_ALLOW_LOCAL_LOGIN=1 for ThinkBook captain login; tokens seed to ECS." >&2
  echo "禁止：雷神禁止本机登录。ThinkBook 队长登录需 AGY_ALLOW_LOCAL_LOGIN=1；票种子写 ECS；勿在 ECS 装浏览器登录。" >&2
  exit 1
fi'''
    if old_guard not in src:
        return "warn: guard in antigravity/relogin-safe.sh mismatched"
    src = src.replace(old_guard, new_guard, 1)
    p.write_text(src, encoding="utf-8")
    return "patched antigravity/relogin-safe.sh"


def patch_ai_vault_creds() -> str:
    p = Path.home() / ".local/bin/ai_vault.py"
    if not p.is_file():
        return "skip missing ~/.local/bin/ai_vault.py"
    src = p.read_text(encoding="utf-8")
    if "ui_credentials.json" in src:
        return "ai_vault.py already patched"
    _backup_once(p)
    old_blk = '''    sources = [
        cred_root / "agy/skills/google-account-matrix/data/google_accounts_database.json",
        cred_root / "gmail/isolation/home/.gmail_batch_creds.json",
        cred_root / "custom_accounts.json",
    ]'''
    new_blk = '''    sources = [
        cred_root / "agy/skills/google-account-matrix/data/google_accounts_database.json",
        cred_root / "gmail/isolation/home/.gmail_batch_creds.json",
        cred_root / "custom_accounts.json",
        cred_root / "ui_credentials.json",
        Path("/home/ubuntu/ai-group-chat/state/ui_credentials.json"),
    ]'''
    old_map = '''        elif isinstance(d, dict) and isinstance(d.get("accounts"), list):
            items = [(None, x) for x in d["accounts"]]
        elif isinstance(d, dict):
            items = list(d.items())
        for k, v in items:
            if isinstance(v, dict):
                raw_em = v.get("email") or (k if k and "@" in str(k) else (f"{k}@gmail.com" if k else ""))'''
    new_map = '''        elif isinstance(d, dict) and isinstance(d.get("accounts"), list):
            items = [(None, x) for x in d["accounts"]]
        elif isinstance(d, dict) and isinstance(d.get("accounts"), dict):
            items = list(d["accounts"].items())
        elif isinstance(d, dict):
            items = list(d.items())
        for k, v in items:
            if isinstance(v, dict):
                raw_em = v.get("raw_email") or v.get("email") or (k if k and "@" in str(k) else (f"{k}@gmail.com" if k else ""))'''
    old_totp = '''                if v.get("2fa_key") or v.get("totp") or v.get("2fa"):
                    rec["totp"] = str(v.get("2fa_key") or v.get("totp") or v.get("2fa"))'''
    new_totp = '''                if v.get("totp_secret") or v.get("2fa_key") or v.get("totp") or v.get("2fa"):
                    rec["totp"] = str(v.get("totp_secret") or v.get("2fa_key") or v.get("totp") or v.get("2fa"))'''
    if old_blk not in src or old_map not in src or old_totp not in src:
        return "warn: ai_vault.py pattern mismatched"
    src = src.replace(old_blk, new_blk, 1).replace(old_map, new_map, 1).replace(old_totp, new_totp, 1)
    p.write_text(src, encoding="utf-8")
    return "patched ~/.local/bin/ai_vault.py"


def main() -> int:
    _install(UI_DIR / "cred_lookup.py", ROOT / "bots/shared/cred_lookup.py", 0o644)
    _install(SCRIPTS / "google_web_sso.py", ROOT / "bots/shared/google_web_sso.py", 0o644)
    _install(SCRIPTS / "chatgpt_web_auto_login.py", ROOT / "bots/chatgpt-web/login_google.py", 0o755)
    _install(SCRIPTS / "chatgpt_auto_add_and_seed.py", ROOT / "bots/chatgpt/bin/auto_add_and_seed.py", 0o755)
    _install(SCRIPTS / "antigravity_auto_add_and_seed.py", ROOT / "bots/antigravity/bin/auto_add_and_seed.py", 0o755)
    _install(SCRIPTS / "google_web_auto_login.py", ROOT / "bots/google-web/auto_login.py", 0o755)
    _install(SCRIPTS / "deepseek_auto_login.py", ROOT / "bots/deepseek-web/auto_login.py", 0o755)
    _install(SCRIPTS / "claude_login.py", ROOT / "bots/claude/claude_login.py", 0o755)
    _install(SCRIPTS / "cursor_pool.py", ROOT / "bots/cursor/pool.py", 0o755)
    _install(SCRIPTS / "cursor_accounts.py", ROOT / "bots/cursor/accounts.py", 0o755)
    _install(SCRIPTS / "cursor_auto_login.py", ROOT / "bots/cursor/auto_login.py", 0o755)

    for res in (patch_gemini_auto_login(), patch_claude_pool(), patch_agy_relogin_safe(), patch_ai_vault_creds()):
        print(res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

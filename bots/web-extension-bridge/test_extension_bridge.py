#!/usr/bin/env python3
"""Test validation for Web Extension Bridge prototype."""

import json
from pathlib import Path

EXT_DIR = Path(__file__).resolve().parent

def test_manifest():
    manifest_path = EXT_DIR / "manifest.json"
    assert manifest_path.exists(), "manifest.json missing"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert data.get("manifest_version") == 3, "must be MV3"
    assert "https://chatgpt.com/*" in data.get("host_permissions", []), "chatgpt match missing"
    assert "https://gemini.google.com/*" in data.get("host_permissions", []), "gemini match missing"
    print("✓ manifest.json validation passed")

def test_files():
    bg = EXT_DIR / "background.js"
    cs = EXT_DIR / "content.js"
    assert bg.exists() and len(bg.read_text(encoding="utf-8")) > 100, "background.js missing or empty"
    assert cs.exists() and len(cs.read_text(encoding="utf-8")) > 100, "content.js missing or empty"
    print("✓ background.js and content.js presence passed")

if __name__ == "__main__":
    test_manifest()
    test_files()
    print("ALL TESTS PASSED")

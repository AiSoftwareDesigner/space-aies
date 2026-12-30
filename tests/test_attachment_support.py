#!/usr/bin/env python3
"""Test image and attachment support across all bots."""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import slack_attachment


def test_is_image_detection():
    assert slack_attachment.is_image({"mimetype": "image/png"}) is True
    assert slack_attachment.is_image({"mimetype": "image/jpeg"}) is True
    assert slack_attachment.is_image({"filetype": "webp"}) is True
    assert slack_attachment.is_image({"name": "photo.JPG"}) is True
    assert slack_attachment.is_image({"mimetype": "audio/mp4"}) is False
    assert slack_attachment.is_image({"name": "script.py"}) is False


def test_enrich_with_mock_attachment(monkeypatch, tmp_path):
    monkeypatch.setattr(slack_attachment, "WORKSPACE_ATTACHMENTS", str(tmp_path))
    from PIL import Image
    test_img = tmp_path / "1792000000_test.png"
    Image.new("RGB", (10, 20), color="red").save(str(test_img), "PNG")

    mock_files = [{
        "id": "F_TEST",
        "name": "test.png",
        "mimetype": "image/png",
        "url_private_download": "http://mock/download",
    }]
    monkeypatch.setattr(slack_attachment.voice_stt, "_files", lambda ev, bot: mock_files)
    monkeypatch.setattr(slack_attachment.voice_stt, "_download", lambda url, bot: test_img.read_bytes())

    ev = {"channel": "C123", "ts": "1792000000", "text": "请分析这个图"}
    enriched = slack_attachment.enrich(ev, "mock-token")

    assert "【用户上传附件/图片（已自动下载至本机工作区）】" in enriched["text"]
    assert "test.png" in enriched["text"]
    assert len(enriched.get("attachment_files", [])) == 1
    assert enriched["attachment_files"][0]["is_image"] is True
    assert enriched["attachment_files"][0]["dims"] == "10x20"


def test_all_six_bots_stt_configured():
    """Verify STT is configured for all 6 bots."""
    # 4 toml bots
    for b in ("antigravity", "chatgpt", "claude", "cursor"):
        toml_path = ROOT / f"{b}.toml"
        assert toml_path.exists()
        txt = toml_path.read_text(encoding="utf-8")
        assert "[stt]" in txt and "enabled = true" in txt

    # 2 python relays
    grok_relay = (ROOT / "grokbot" / "relay.py").read_text(encoding="utf-8")
    assert "voice_stt.enrich" in grok_relay
    assert "slack_attachment.enrich" in grok_relay

    gemini_relay = (ROOT / "geminiweb" / "relay.py").read_text(encoding="utf-8")
    assert "voice_stt.enrich" in gemini_relay
    assert "slack_attachment.enrich" in gemini_relay


def test_acp_rules_block_has_attachment_hook():
    """Verify rules_block in acp_common has attachment check."""
    acp = (ROOT / "bin" / "acp_common.py").read_text(encoding="utf-8")
    assert "slack_attachment.check_and_download_ctx" in acp

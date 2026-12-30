import asyncio
import base64
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

import pytest
from aiohttp.test_utils import AioHTTPTestCase

UI_DIR = Path(__file__).resolve().parents[1]
if str(UI_DIR) not in sys.path:
    sys.path.insert(0, str(UI_DIR))

import creative_studio_helper as cs  # noqa: E402
import server  # noqa: E402
import solo_helper  # noqa: E402


def _make_png_bytes() -> bytes:
    from PIL import Image
    import io
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (34, 211, 238)).save(buf, format="PNG")
    return buf.getvalue()


class TestCreativeStudio(AioHTTPTestCase):
    async def get_application(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "bots/google-media").mkdir(parents=True, exist_ok=True)
        (self.root / "bots/google-media/config.json").write_text('{"accounts": []}', encoding="utf-8")
        (self.root / "bots.json").write_text('[{"name": "geminiweb", "backend": "geminiweb", "display": "Gemini"}]', encoding="utf-8")
        (self.root / "state").mkdir(parents=True, exist_ok=True)
        self.ui = server.AiGroupChatUiApp(
            self.root,
            override_token="test-ui-pass-123456",
            require_auth=True,
            trust_local=False,
        )
        return self.ui.build_app()

    async def tearDownAsync(self):
        self._tmp.cleanup()

    async def test_sessions_upload_range_and_director_flow(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        r0 = await self.client.get("/api/creative/sessions", headers=hdr)
        assert r0.status == 200
        d0 = await r0.json()
        assert d0["ok"] is True
        assert len(d0["sessions"]) >= 1
        sid = d0["sessions"][0]["session_id"]

        # Create, patch, upload asset, Range download, delete traversal guard
        rc = await self.client.post(
            "/api/creative/sessions",
            headers=hdr,
            json={"title": "赛博测试剧", "mode": "video", "engine": "flow-video", "aspect": "9:16", "duration_sec": 8},
        )
        assert rc.status == 200
        dc = await rc.json()
        sid2 = dc["session"]["session_id"]
        assert dc["session"]["title"] == "赛博测试剧"

        rp = await self.client.patch(f"/api/creative/sessions/{sid2}", headers=hdr, json={"title": "赛博测试剧v2"})
        assert rp.status == 200
        assert (await rp.json())["session"]["title"] == "赛博测试剧v2"

        png_b64 = base64.b64encode(_make_png_bytes()).decode("ascii")
        ru = await self.client.post(
            "/api/creative/upload",
            headers=hdr,
            json={"session_id": sid2, "filename": "hero.png", "mime": "image/png", "data_b64": png_b64, "role_tag": "first_frame"},
        )
        assert ru.status == 200
        du = await ru.json()
        aid = du["asset"]["asset_id"]
        assert du["asset"]["width"] == 64

        ra = await self.client.get(f"/api/creative/assets/{aid}", headers={**hdr, "Range": "bytes=0-15"})
        assert ra.status in (200, 206)
        raw_chunk = await ra.read()
        assert len(raw_chunk) > 0

        rbad = await self.client.get("/api/creative/assets/../../etc/passwd", headers=hdr)
        assert rbad.status in (400, 404)

        # Director auto chat
        async def _fake_solo(*_a, **_kw):
            return {
                "ok": True,
                "account": "acct1",
                "reply": '分镜 1：雨夜追逐。\n```json\n{"recommended_engine":"flow-video","visual_prompt":"cyber rain chase","bgm_prompt":"120bpm synth","aspect":"9:16","duration_sec":8}\n```',
            }

        with mock.patch.object(solo_helper, "execute_solo_chat", side_effect=_fake_solo):
            rchat = await self.client.post(
                "/api/creative/chat",
                headers=hdr,
                json={"session_id": sid2, "prompt": "帮我拆解一场雨夜追逐", "engine": "auto", "attachment_ids": [aid]},
            )
            assert rchat.status == 200
            dchat = await rchat.json()
            jid = dchat["job"]["job_id"]
            for _ in range(30):
                rj = await self.client.get(f"/api/creative/jobs/{jid}", headers=hdr)
                dj = await rj.json()
                if dj["job"]["status"] in ("done", "error"):
                    break
                await asyncio.sleep(0.05)
            assert dj["job"]["status"] == "done"

        rdet = await self.client.get(f"/api/creative/sessions/{sid2}", headers=hdr)
        ddet = await rdet.json()
        assert len(ddet["messages"]) == 2
        assert ddet["messages"][1]["meta"]["trace"]["spec"]["recommended_engine"] == "flow-video"

        rdel = await self.client.delete(f"/api/creative/sessions/{sid}", headers=hdr)
        assert rdel.status == 200

    async def test_compose_ffmpeg_and_video_bases_compat(self):
        hdr = {"Authorization": "Bearer test-ui-pass-123456"}
        rc = await self.client.post("/api/creative/sessions", headers=hdr, json={"title": "合成测试"})
        sid = (await rc.json())["session"]["session_id"]

        png_b64 = base64.b64encode(_make_png_bytes()).decode("ascii")
        u1 = await (await self.client.post("/api/creative/upload", headers=hdr, json={"session_id": sid, "filename": "f1.png", "data_b64": png_b64})).json()
        aid1 = u1["asset"]["asset_id"]

        if shutil.which("ffmpeg"):
            rcomp = await self.client.post(f"/api/creative/sessions/{sid}/compose", headers=hdr, json={"asset_ids": [aid1]})
            assert rcomp.status == 200
            dcomp = await rcomp.json()
            assert dcomp["ok"] is True
            assert dcomp["asset"]["kind"] == "video"
            assert dcomp["asset"]["size_bytes"] > 1000

        # Backward compat: /api/video-bases & free-instance/upsert used by MediaComputeLedger in PoolsTab
        rvb = await self.client.get("/api/video-bases", headers=hdr)
        assert rvb.status == 200
        dvb = await rvb.json()
        assert dvb["ok"] is True
        assert len(dvb["hardware_bases"]) == 5

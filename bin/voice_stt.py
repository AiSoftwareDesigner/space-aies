#!/usr/bin/env python3
"""Slack 语音自动转文字：下载语音附件 -> 本机 openab-stt (127.0.0.1:8791, whisper small, 免费离线) -> 文字并入 ev["text"]。

  import voice_stt; ev = voice_stt.enrich(ev, bot_token, log, echo=True)

语音只在内存里处理、不落盘；残留音频由 bin/voice_cleanup.py（cron 每 10 分钟）兜底删除。

下载时先用该 bot 自己的 token（app 加了 files:read 并重装后自动生效，查看：bin/check_files_scope.py），不行再依次回退到本目录下有该权限的 bot token
（agy / chatgpt / claude / cursor，都是管理员自己的 app）。任何失败都只记日志、原样返回 ev。
"""
import json, os, urllib.request, urllib.parse, uuid

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STT_URL = os.environ.get("OPENAB_STT_URL", "http://127.0.0.1:8791/v1/audio/transcriptions")
FALLBACK = ["agy-bot.token", "chatgpt-bot.token", "claude-bot.token", "cursor-bot.token"]
TAG = "🎙️[语音转写] "
_LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _tok(name):
    try:
        return open(os.path.join(BASE, name)).read().strip()
    except Exception:
        return ""


def is_audio(f):
    mt = str(f.get("mimetype") or "")
    return f.get("subtype") == "slack_audio" or mt.startswith("audio/") or f.get("media_display_type") == "audio"


def _api(method, tok, params):
    req = urllib.request.Request("https://slack.com/api/%s?%s" % (method, urllib.parse.urlencode(params)),
                                 headers={"Authorization": "Bearer " + tok})
    return json.load(urllib.request.urlopen(req, timeout=20))


def _files(ev, bot):
    if ev.get("files"):
        return ev["files"]
    ch, ts = ev.get("channel"), ev.get("ts")
    for tok in [bot] + [_tok(n) for n in FALLBACK]:
        if not tok:
            continue
        try:
            r = _api("conversations.replies", tok, {"channel": ch, "ts": ev.get("thread_ts") or ts,
                                                    "oldest": ts, "latest": ts, "inclusive": "true", "limit": 1})
            for m in r.get("messages", []):
                if m.get("ts") == ts:
                    return m.get("files") or []
            if r.get("ok"):
                return []
        except Exception:
            continue
    return []


def _download(url, bot):
    last = None
    for tok in [bot] + [_tok(n) for n in FALLBACK]:
        if not tok:
            continue
        try:
            resp = urllib.request.urlopen(urllib.request.Request(url, headers={"Authorization": "Bearer " + tok}), timeout=60)
            data = resp.read()
            if data and not str(resp.headers.get("content-type", "")).startswith("text/html"):
                return data
        except Exception as e:
            last = e
    raise RuntimeError("download failed: %s" % last)


def has_audio(ev, bot=None):
    try:
        return any(is_audio(f) for f in _files(ev, bot or ""))
    except Exception:
        return False


def transcribe(data, fname="voice.m4a"):
    b = uuid.uuid4().hex
    body = (("--%s\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\nwhisper-small\r\n"
             "--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\n"
             "Content-Type: application/octet-stream\r\n\r\n") % (b, b, fname)).encode() + data + ("\r\n--%s--\r\n" % b).encode()
    req = urllib.request.Request(STT_URL, data=body, headers={"Content-Type": "multipart/form-data; boundary=" + b})
    return (json.load(_LOCAL.open(req, timeout=45)).get("text") or "").strip()


def enrich(ev, bot, log=None, echo=True, post=None):
    """Return ev with transcripts appended to text (sets _voice_failed=True on failure)."""
    had_audio = False
    try:
        auds = [f for f in _files(ev, bot) if is_audio(f)]
        if not auds:
            return ev
        had_audio = True
        texts = []
        for f in auds[:3]:
            url = f.get("url_private_download") or f.get("url_private")
            if not url:
                continue
            t = transcribe(_download(url, bot), f.get("name") or "voice.m4a")
            if t:
                texts.append(t)
        if not texts:
            if log: log.warning("voice transcribe returned empty for ts=%s", ev.get("ts"))
            try:
                (post or (lambda p: _api_post(bot, p)))({"channel": ev.get("channel"), "thread_ts": ev.get("thread_ts") or ev.get("ts"),
                                                          "text": "⚠️ 语音转写超时或失败，未送入模型，请重发语音或改发文字"})
            except Exception as err:
                if log: log.warning("voice alert post failed: %s", err)
            return dict(ev, _voice_failed=True)
        tr = " / ".join(texts)
        if log: log.info("voice transcribed ts=%s: %s", ev.get("ts"), tr[:120])
        if echo:
            try:
                (post or (lambda p: _api_post(bot, p)))({"channel": ev.get("channel"), "thread_ts": ev.get("thread_ts") or ev.get("ts"),
                                                          "text": "🎙️ 语音识别为：「%s」" % tr})
            except Exception as e:
                if log: log.warning("voice echo failed: %s", e)
        return dict(ev, text=(ev.get("text") or "").rstrip() + "\n" + TAG + tr, voice_transcript=tr)
    except Exception as e:
        if log: log.warning("voice transcribe failed ts=%s: %s", ev.get("ts"), e)
        if had_audio:
            try:
                (post or (lambda p: _api_post(bot, p)))({"channel": ev.get("channel"), "thread_ts": ev.get("thread_ts") or ev.get("ts"),
                                                          "text": "⚠️ 语音转写超时或失败，未送入模型，请重发语音或改发文字"})
            except Exception as err:
                if log: log.warning("voice alert post failed: %s", err)
            return dict(ev, _voice_failed=True)
        return ev


def _api_post(tok, payload):
    req = urllib.request.Request("https://slack.com/api/chat.postMessage", data=json.dumps(payload).encode(),
                                 headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json; charset=utf-8"})
    return json.load(urllib.request.urlopen(req, timeout=20))


if __name__ == "__main__":  # 手动测试：voice_stt.py <channel> <ts> [thread_ts]
    import sys
    ev = {"channel": sys.argv[1], "ts": sys.argv[2], "thread_ts": sys.argv[3] if len(sys.argv) > 3 else None, "text": ""}
    print(enrich(ev, _tok("grokbot/grokbot-bot.token"), echo=False).get("voice_transcript"))

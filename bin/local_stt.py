#!/home/ubuntu/.venvs/asr/bin/python
"""Local, key-free STT for openab: faster-whisper int8 backed (no network, no API key).
openab's [stt] base_url points here."""
import email.parser, email.policy, json, os, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from faster_whisper import WhisperModel

PORT = int(os.environ.get("STT_PORT", "8791"))
MODEL = os.environ.get("STT_MODEL", "small")
model = WhisperModel(MODEL, device="cpu", compute_type="int8")
lock = threading.Lock()

def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)

class H(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self): self._send(200, json.dumps({"ok": True, "model": MODEL, "engine": "faster-whisper"}))
    def do_POST(self):
        if not self.path.rstrip("/").endswith("/audio/transcriptions"):
            return self._send(404, '{"error":"not found"}')
        n = int(self.headers.get("Content-Length", 0)); raw = self.rfile.read(n)
        msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
            b"Content-Type: " + self.headers.get("Content-Type", "").encode() + b"\r\n\r\n" + raw)
        fields, audio, fname = {}, None, "audio"
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if name == "file":
                audio = part.get_payload(decode=True); fname = part.get_filename() or fname
            elif name: fields[name] = part.get_content().strip()
        if not audio: return self._send(400, '{"error":"no file"}')
        suf = os.path.splitext(fname)[1] or ".bin"
        with tempfile.NamedTemporaryFile(suffix=suf) as f:
            f.write(audio); f.flush(); t = time.time()
            try:
                with lock:
                    segments, info = model.transcribe(
                        f.name,
                        language=fields.get("language") or "zh",
                        initial_prompt="以下是普通话的句子，使用简体中文。",
                        beam_size=1,
                        temperature=0.0,
                        condition_on_previous_text=False,
                        vad_filter=True,
                    )
                    text = "".join(s.text for s in segments).strip()
            except Exception as e:  # noqa: BLE001
                log("ERR", fname, e); return self._send(500, json.dumps({"error": str(e)}))
        log(f"ok {fname} {len(audio)}B {time.time()-t:.1f}s: {text[:80]}")
        if fields.get("response_format") == "text": return self._send(200, text, "text/plain; charset=utf-8")
        self._send(200, json.dumps({"text": text}, ensure_ascii=False), "application/json; charset=utf-8")
    def log_message(self, *a): pass

log(f"local STT faster-whisper ({MODEL}, int8) on 127.0.0.1:{PORT}")
ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()

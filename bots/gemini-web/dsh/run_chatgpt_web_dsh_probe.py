#!/usr/bin/env python3
"""Real probe: ChatGPT Web fenced tools → DSH adapter → live Local Agent Gateway.

No mocks. Starts a temporary Gateway on an ephemeral port, runs the adapter,
writes evidence under ../evidence/<stamp>/, and exits non-zero on failure.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
WS = HERE.parent
ROOT = WS.parent  # project-roots/1794750384.934579
GATEWAY_PY = (WS / "gateway_mvp" / "gateway.py") if (WS / "gateway_mvp" / "gateway.py").is_file() else (ROOT / "gateway_mvp" / "gateway.py")
STAMP = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
EVID = WS / "evidence" / f"chatgpt_web_dsh_{STAMP}"
FIXTURE = EVID / "fixture"


def _http_get(url: str) -> tuple[int, str]:
    req = urllib.request.Request(url, method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=5) as resp:
            return int(resp.status), resp.read().decode("utf-8")
    except Exception as e:  # noqa: BLE001
        return 0, str(e)


def main() -> int:
    if not GATEWAY_PY.is_file():
        print(f"missing gateway: {GATEWAY_PY}", file=sys.stderr)
        return 2

    EVID.mkdir(parents=True, exist_ok=True)
    FIXTURE.mkdir(parents=True, exist_ok=True)
    (FIXTURE / "hello.txt").write_text("hello-dsh-probe\n", encoding="utf-8")
    (FIXTURE / "needle.txt").write_text("find-me-please\n", encoding="utf-8")

    port = 18791
    env = os.environ.copy()
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    log_path = EVID / "gateway.log"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-u",
            str(GATEWAY_PY),
            "--root",
            str(FIXTURE),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--audit",
            str(EVID / "audit.jsonl"),
        ],
        stdout=log_path.open("w"),
        stderr=subprocess.STDOUT,
        env=env,
        cwd=str(ROOT),
    )

    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.time() + 8
        while time.time() < deadline:
            st, body = _http_get(base + "/health")
            if st == 200:
                break
            time.sleep(0.15)
        else:
            print("gateway health failed", body, file=sys.stderr)
            return 3

        sys.path.insert(0, str(HERE))
        from chatgpt_web_dsh_adapter import ChatGPTWebDshAdapter, parse_chatgpt_web_tools

        # Unit: parser rejects empty / accepts READ
        calls = parse_chatgpt_web_tools("```tool\nREAD hello.txt\n```")
        assert calls[0].name == "read_file"

        adapter = ChatGPTWebDshAdapter(base, session_id="probe-session")
        results = {}

        # T1 read
        b1 = adapter.handle_provider_text(
            "```tool\nREAD hello.txt\n```",
            request_id="t1-read",
        )
        results["T1-read"] = {
            "ok": b1.results[0].ok,
            "text": (b1.results[0].payload or {}).get("text"),
            "sha256": (b1.results[0].payload or {}).get("sha256"),
        }

        # T2 list
        b2 = adapter.handle_provider_text(
            "```tool\nLIST .\n```",
            request_id="t2-list",
        )
        results["T2-list"] = {
            "ok": b2.results[0].ok,
            "files": (b2.results[0].payload or {}).get("files"),
        }

        # T3 search via GREP
        b3 = adapter.handle_provider_text(
            "```tool\nGREP find-me .\n```",
            request_id="t3-grep",
        )
        results["T3-grep"] = {
            "ok": b3.results[0].ok,
            "hits": (b3.results[0].payload or {}).get("hits"),
        }

        # T4 write via WRITE + EOF
        b4 = adapter.handle_provider_text(
            "```tool\nWRITE written.txt\nfrom-adapter\nEOF\n```",
            request_id="t4-write",
        )
        written = (FIXTURE / "written.txt").read_text(encoding="utf-8") if (FIXTURE / "written.txt").exists() else None
        results["T4-write"] = {
            "ok": b4.results[0].ok,
            "file_text": written,
            "payload": b4.results[0].payload,
        }

        # T5 run allowlisted
        b5 = adapter.handle_provider_text(
            "```tool\nRUN python3 -c 'print(42)'\n```",
            request_id="t5-run",
        )
        run_payload = b5.results[0].payload or {}
        run_result = run_payload.get("result") or {}
        results["T5-run"] = {
            "ok": b5.results[0].ok,
            "exit_code": run_result.get("exit_code"),
            "stdout": (run_result.get("stdout") or "").strip(),
            "status": run_payload.get("status"),
        }

        # T6 policy denial (path escape)
        b6 = adapter.handle_provider_text(
            "```tool\nREAD ../etc/passwd\n```",
            request_id="t6-deny",
        )
        results["T6-deny"] = {
            "ok": b6.results[0].ok,
            "error": b6.results[0].error,
            "http_status": b6.results[0].http_status,
        }

        # T7 idempotency: same request_id returns cached bundle
        b7 = adapter.handle_provider_text(
            "```tool\nREAD hello.txt\n```",
            request_id="t1-read",
        )
        results["T7-idempotent"] = {
            "ok": b7.idempotent_hit is True,
            "idempotent_hit": b7.idempotent_hit,
        }

        # T8 reinjection non-empty
        results["T8-reinjection"] = {
            "ok": bool(b1.reinjection) and "DSH/read_file" in b1.reinjection,
            "sample": b1.reinjection[:240],
        }

        rows = []
        all_ok = True
        for name, rec in results.items():
            passed = bool(rec.get("ok"))
            # T6 expects ok=False but denial success
            if name == "T6-deny":
                passed = (rec.get("ok") is False) and rec.get("http_status") == 403
            if name == "T5-run":
                passed = passed and rec.get("exit_code") == 0 and rec.get("stdout") == "42"
            if name == "T4-write":
                passed = passed and (rec.get("file_text") or "").rstrip("\n") == "from-adapter"
            if name == "T1-read":
                passed = passed and (rec.get("text") or "").startswith("hello-dsh-probe")
            rows.append((name, "PASS" if passed else "FAIL", rec))
            all_ok = all_ok and passed

        tsv = EVID / "results.tsv"
        with tsv.open("w", encoding="utf-8") as f:
            f.write("case\tstatus\tdetail\n")
            for name, status, rec in rows:
                f.write(f"{name}\t{status}\t{json.dumps(rec, ensure_ascii=False)}\n")

        summary = {
            "stamp": STAMP,
            "gateway": base,
            "fixture": str(FIXTURE),
            "adapter": str(HERE / "chatgpt_web_dsh_adapter.py"),
            "pass": sum(1 for _, s, _ in rows if s == "PASS"),
            "fail": sum(1 for _, s, _ in rows if s == "FAIL"),
            "rows": [{"case": n, "status": s} for n, s, _ in rows],
            "events_sample": b1.events,
        }
        (EVID / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if all_ok else 1
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())

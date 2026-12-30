"""三级防溢出：File-Staging → 分块回注 → 智能分页读取。

供 ChatGPT-Web / Gemini-Web → DSH adapter 回注路径使用。
硬约束：网页输入框不塞超长正文；大结果落盘后只注入摘要/URI/分页指引。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

# 台账定稿阈值：>2000 字符触发 File-Staging（COLLAB_1794750384.934579.md:352）
STAGE_THRESHOLD = int(os.environ.get("OPENAB_STAGE_THRESHOLD", "2000"))
# 单块回注上限（低于 DONUT_PROMPT_CAP / build_prompt 预算，留头部空间）
CHUNK_SIZE = int(os.environ.get("OPENAB_CHUNK_SIZE", "3500"))
# 输入框短摘要行预算
SUMMARY_CHARS = int(os.environ.get("OPENAB_SUMMARY_CHARS", "400"))

_DEFAULT_STAGE_ROOT = Path(
    os.environ.get(
        "OPENAB_OVERFLOW_STAGE_DIR",
        str(Path(__file__).resolve().parents[1] / ".overflow_stage"),
    )
)


@dataclass(frozen=True)
class StageRef:
    """本地暂存文件引用，供网页输入框短注入。"""

    path: str
    uri: str
    sha256: str
    size: int
    chars: int
    request_id: str
    created_at: float
    preview: str

    def short_inject(self) -> str:
        return (
            f"[OVERFLOW_STAGED request_id={self.request_id}]\n"
            f"path={self.path}\n"
            f"uri={self.uri}\n"
            f"sha256={self.sha256}\n"
            f"chars={self.chars} bytes={self.size}\n"
            f"preview:\n{self.preview}\n"
            f"HINT: use READ {self.path} <start>-<end> for paged fetch; "
            f"or attach via CDP file upload ({self.uri})."
        )

    def compact_inject(self, max_chars: int = 380) -> str:
        head = (
            f"[OVERFLOW_STAGED path={self.path} chars={self.chars}]\n"
            f"NEXT: READ {self.path} 1-80"
        )
        if max_chars <= len(head) + 28:
            return head[: max(120, max_chars)]
        prev_budget = max(24, max_chars - len(head) - 14)
        prev_oneline = " ".join((self.preview or "").split())[:prev_budget]
        return f"{head}\npreview: {prev_oneline}"


@dataclass
class TextChunk:
    request_id: str
    index: int
    total: int
    sha256: str
    text: str
    path: str | None = None

    def render(self) -> str:
        head = (
            f"[CHUNK {self.index}/{self.total} request_id={self.request_id} "
            f"sha256={self.sha256[:16]}…]"
        )
        if self.path:
            head += f" path={self.path}"
        return f"{head}\n{self.text}"


@dataclass
class OverflowPlan:
    """三级策略决策结果。"""

    mode: str  # inline | staged | chunked | staged+chunked
    inject_text: str
    stage: StageRef | None = None
    chunks: list[TextChunk] = field(default_factory=list)
    upload_hint: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        return d


def sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def preview_text(text: str, limit: int = SUMMARY_CHARS) -> str:
    t = text or ""
    if len(t) <= limit:
        return t
    head = limit // 2
    tail = limit - head - 20
    return t[:head] + "\n…[truncated]…\n" + t[-max(tail, 0) :]


def stage_root(root: str | Path | None = None) -> Path:
    p = Path(root) if root else _DEFAULT_STAGE_ROOT
    p.mkdir(parents=True, exist_ok=True)
    return p


def stage_overflow(
    text: str,
    *,
    request_id: str | None = None,
    root: str | Path | None = None,
    prefix: str = "obs",
) -> StageRef:
    """Tier-1：超长正文落盘，返回短引用。"""
    rid = request_id or uuid.uuid4().hex[:12]
    body = text or ""
    digest = sha256_text(body)
    base = stage_root(root)
    fname = f"{prefix}_{rid}_{digest[:12]}.txt"
    path = base / fname
    path.write_text(body, encoding="utf-8")
    uri = path.resolve().as_uri()
    return StageRef(
        path=str(path.resolve()),
        uri=uri,
        sha256=digest,
        size=path.stat().st_size,
        chars=len(body),
        request_id=rid,
        created_at=time.time(),
        preview=preview_text(body),
    )


def split_chunks(
    text: str,
    *,
    request_id: str | None = None,
    chunk_size: int = CHUNK_SIZE,
    path: str | None = None,
) -> list[TextChunk]:
    """Tier-2：按字符预算切块，带序号/总块数/校验。"""
    rid = request_id or uuid.uuid4().hex[:12]
    body = text or ""
    digest = sha256_text(body)
    size = max(int(chunk_size), 200)
    if not body:
        return [TextChunk(rid, 1, 1, digest, "", path)]
    parts = [body[i : i + size] for i in range(0, len(body), size)]
    total = len(parts)
    return [
        TextChunk(rid, i + 1, total, digest, part, path) for i, part in enumerate(parts)
    ]


_RANGE = re.compile(r"^(\d+)-(\d+)$")


def parse_page_range(spec: str | None) -> tuple[int, int | None]:
    """解析 `start-end` 或单独 start；1-based inclusive。"""
    if not spec:
        return 1, None
    spec = str(spec).strip()
    m = _RANGE.match(spec)
    if m:
        return int(m.group(1)), int(m.group(2))
    if spec.isdigit():
        return int(spec), None
    raise ValueError(f"invalid page range: {spec!r}")


def page_lines(
    text: str,
    start: int = 1,
    end: int | None = None,
    *,
    max_chars: int | None = None,
) -> dict[str, Any]:
    """Tier-3：按行切片；可选再按字符截断并标注 truncated。"""
    lines = (text or "").splitlines()
    start = max(int(start), 1)
    end_i = len(lines) if end is None else min(int(end), len(lines))
    if start > len(lines):
        return {
            "start": start,
            "end": start - 1,
            "total_lines": len(lines),
            "text": "",
            "truncated": False,
        }
    picked = lines[start - 1 : end_i]
    truncated = False
    if max_chars is not None and max_chars > 0:
        out: list[str] = []
        used = 0
        for line in picked:
            add = len(line) + (1 if out else 0)
            if used + add > max_chars:
                if not out and max_chars > 0:
                    out.append(line[:max_chars])
                truncated = True
                break
            out.append(line)
            used += add
        picked = out
    last = start + len(picked) - 1 if picked else start - 1
    return {
        "start": start,
        "end": last,
        "total_lines": len(lines),
        "text": "\n".join(picked),
        "truncated": truncated or (end is not None and end_i < len(lines) and last < end_i),
    }


def page_file(
    path: str | Path,
    start: int = 1,
    end: int | None = None,
    *,
    max_chars: int | None = None,
) -> dict[str, Any]:
    p = Path(path)
    data = p.read_text(encoding="utf-8", errors="replace")
    out = page_lines(data, start, end, max_chars=max_chars)
    out["path"] = str(p.resolve())
    out["sha256"] = sha256_text(data)
    out["chars"] = len(data)
    return out


def cdp_file_upload_plan(
    stage: StageRef,
    *,
    input_selector: str = "input[type=file]",
) -> dict[str, Any]:
    """Tier-1 辅助：给 Playwright/CDP 的文件挂载上传计划（不直接操控浏览器）。

    调用方（relay/Donut）应：
      page.set_input_files(selector, [stage.path])
    或 CDP DOM.setFileInputFiles。网页原生附件绕过纯文本输入框。
    """
    return {
        "method": "set_input_files",
        "selector": input_selector,
        "files": [stage.path],
        "uri": stage.uri,
        "sha256": stage.sha256,
        "request_id": stage.request_id,
        "cdp_fallback": {
            "domain": "DOM",
            "command": "setFileInputFiles",
            "files": [stage.path],
        },
        "note": "Prefer native file upload over keyboard.type for overflow payloads.",
    }


def plan_overflow(
    text: str,
    *,
    request_id: str | None = None,
    threshold: int = STAGE_THRESHOLD,
    chunk_size: int = CHUNK_SIZE,
    root: str | Path | None = None,
    force_chunk: bool = False,
) -> OverflowPlan:
    """统一入口：按长度选择 inline / staged / chunked。"""
    rid = request_id or uuid.uuid4().hex[:12]
    body = text or ""
    if len(body) <= threshold and not force_chunk:
        return OverflowPlan(mode="inline", inject_text=body)

    stage = stage_overflow(body, request_id=rid, root=root)
    upload = cdp_file_upload_plan(stage)
    # 输入框默认只注入短引用；需要多轮粘贴时再取 chunks（对 staging 文件切块）
    chunks = split_chunks(
        body if force_chunk else stage.short_inject(),
        request_id=rid,
        chunk_size=chunk_size,
        path=stage.path,
    )
    if force_chunk:
        # 强制分块回注整文（无上传能力时的降级）
        rendered = "\n\n".join(c.render() for c in chunks)
        return OverflowPlan(
            mode="chunked",
            inject_text=chunks[0].render() if chunks else "",
            stage=stage,
            chunks=chunks,
            upload_hint=upload,
        )
    # 默认：staged 短注入；chunks 仅包装 short_inject（通常 1 块）
    return OverflowPlan(
        mode="staged",
        inject_text=stage.short_inject(),
        stage=stage,
        chunks=chunks,
        upload_hint=upload,
    )


def _format_payload_for_stage(name: str, err: Any, payload: Any) -> str | None:
    """Render structured DSH tool payloads as human-readable multi-line text before staging."""
    if not isinstance(payload, dict):
        return None
    err_prefix = f"ERROR: {err}\n" if err else ""
    if name == "read_file" and isinstance(payload.get("text"), str):
        raw_lines = payload["text"].splitlines()
        p_str = str(payload.get("path") or "")
        p_abs = ("/" + p_str.lstrip("/")) if p_str else ""
        meta = (
            f"path={p_abs} start={payload.get('start', 1)} end={payload.get('end')} "
            f"lines={len(raw_lines)} sha256={payload.get('sha256', '')}"
        )
        numbered = "\n".join(
            f"{idx:>5}\t{ln}"
            for idx, ln in enumerate(raw_lines, int(payload.get("start") or 1))
        )
        return err_prefix + (f"{meta}\n{numbered}" if numbered else meta)
    if (name in ("search", "grep") or isinstance(payload.get("hits"), list)) and isinstance(payload.get("hits"), list):
        hits = payload.get("hits") or []
        hdr = f"root={payload.get('root', '')} total={payload.get('total', len(hits))} truncated={payload.get('truncated', False)}"
        rows = []
        for h in hits:
            if isinstance(h, dict):
                hp = h.get("path", "")
                hl = h.get("line", h.get("line_no", ""))
                ht = str(h.get("text", h.get("line_text", ""))).rstrip("\n")
                rows.append(f"{hp}:{hl}: {ht}")
            else:
                rows.append(str(h))
        return err_prefix + hdr + ("\n" + "\n".join(rows) if rows else "\n(no hits)")
    if name == "list_files" and isinstance(payload.get("files"), list):
        files = [str(f) for f in (payload.get("files") or [])]
        hdr = f"root={payload.get('root', '')} total={payload.get('total', len(files))} truncated={payload.get('truncated', False)}"
        return err_prefix + hdr + ("\n" + "\n".join(files) if files else "\n(empty)")
    if name == "run" and ("stdout" in payload or "stderr" in payload):
        hdr = f"cmd={payload.get('cmd', '')} exit_code={payload.get('exit_code')} cwd={payload.get('cwd', '')}"
        chunks = [hdr]
        if payload.get("stdout"):
            chunks.append("--- STDOUT ---\n" + str(payload["stdout"]).rstrip("\n"))
        if payload.get("stderr"):
            chunks.append("--- STDERR ---\n" + str(payload["stderr"]).rstrip("\n"))
        return err_prefix + "\n".join(chunks)
    return None


def _waterfill_caps(lengths: list[int], total_budget: int, min_cap: int = 240) -> list[int]:
    """Allocate per-item caps so small items keep exact lengths and leftover flows to larger ones."""
    n = len(lengths)
    if n == 0:
        return []
    rem = max(total_budget, n * min_cap)
    caps = [0] * n
    for pos, idx in enumerate(sorted(range(n), key=lambda k: lengths[k])):
        left = n - pos
        share = max(min_cap, rem // left)
        give = min(lengths[idx], share)
        caps[idx] = give
        rem = max(0, rem - give)
    return caps


def _format_staged_read_slice(
    p_abs: str,
    s0: int,
    raw_txt: str,
    eff_body_cap: int,
    *,
    tag: str = "round-budget sliced",
) -> str:
    prefix_worst = (
        f"path={p_abs} lines={s0}-{s0 + 99999} ({tag}; next: READ {p_abs} {s0 + 100000}-{s0 + 100080})\n"
    )
    slice_budget = max(40, eff_body_cap - len(prefix_worst))
    sliced = page_lines(raw_txt, 1, None, max_chars=slice_budget)
    txt_piece = sliced["text"]
    if not txt_piece and raw_txt:
        txt_piece = raw_txt[:slice_budget]
        e0 = s0
    else:
        e0 = s0 + len(txt_piece.splitlines()) - 1 if txt_piece else s0
    head = f"path={p_abs} lines={s0}-{e0} ({tag}; next: READ {p_abs} {e0 + 1}-{e0 + 80})\n"
    avail = max(16, eff_body_cap - len(head))
    if len(txt_piece) > avail:
        txt_piece = txt_piece[:avail]
    return head + txt_piece


def format_tool_reinjection(
    results: Iterable[dict[str, Any] | Any],
    *,
    request_id: str | None = None,
    threshold: int = STAGE_THRESHOLD,
    root: str | Path | None = None,
    max_total_chars: int | None = None,
) -> tuple[str, list[OverflowPlan]]:
    """把多条 tool result 合成回注文本；超长条目走 plan_overflow。

    results 元素可以是 dict（已序列化）或带 ok/error/payload 的对象。
    """
    rid = request_id or uuid.uuid4().hex[:12]
    parts: list[str] = []
    plans: list[OverflowPlan] = []
    # (already_staged, staged_abs_path, start_line, raw_text, stage_body_or_None)
    item_meta: list[tuple[bool, str, int, str, str | None]] = []
    for i, r in enumerate(results, 1):
        if isinstance(r, dict):
            name = r.get("name", "tool")
            ok = r.get("ok")
            http_status = r.get("http_status")
            err = r.get("error")
            payload = r.get("payload")
            call_id = r.get("call_id", f"{rid}-{i}")
        else:
            name = getattr(r, "name", "tool")
            ok = getattr(r, "ok", None)
            http_status = getattr(r, "http_status", None)
            err = getattr(r, "error", None)
            payload = getattr(r, "payload", None)
            call_id = getattr(r, "call_id", f"{rid}-{i}")

        header = f"=== DSH/{name} id={call_id} ok={ok} http={http_status} ==="
        already_staged = (
            name == "read_file"
            and ok
            and isinstance(payload, dict)
            and ".overflow_stage/" in str(payload.get("path", ""))
            and isinstance(payload.get("text"), str)
        )
        if already_staged:
            raw_txt = payload.get("text") or ""
            s0 = int(payload.get("start") or 1)
            p_abs = "/" + str(payload.get("path", "")).lstrip("/")
            cap = max(int(threshold), 3200)
            if len(raw_txt) > cap:
                body = _format_staged_read_slice(p_abs, s0, raw_txt, cap, tag="truncated")
            else:
                body = raw_txt
            plan = OverflowPlan(mode="inline", inject_text=body)
            item_meta.append((True, p_abs, s0, raw_txt, None))
        else:
            stage_body = _format_payload_for_stage(name, err, payload)
            if err:
                body = f"ERROR: {err}\n"
                if payload is not None:
                    body += json.dumps(payload, ensure_ascii=False, indent=2)
            else:
                body = json.dumps(payload, ensure_ascii=False, indent=2)
                if len(body) > threshold and stage_body is not None:
                    # Preserve real line breaks in staged file so READ <stage_path> <start>-<end> pages cleanly.
                    body = stage_body
            plan = plan_overflow(body, request_id=f"{rid}-{i}", threshold=threshold, root=root)
            item_meta.append((False, "", 1, "", stage_body))
        plans.append(plan)
        parts.append(header + "\n" + plan.inject_text.strip())
    joined = "\n\n".join(parts)
    if max_total_chars is not None and int(max_total_chars) > 0 and len(joined) > int(max_total_chars) and parts:
        cap_total = int(max_total_chars)
        n = len(parts)
        sep_cost = 2 * max(n - 1, 0)
        total_budget = max(n * 180, cap_total - sep_cost)
        caps = _waterfill_caps([len(p) for p in parts], total_budget, min_cap=240)

        shrunk_parts: list[str] = list(parts)
        shrunk_plans: list[OverflowPlan] = list(plans)

        # Pass 1: Stage/shrink overflowing non-.overflow_stage items first so reclaimed budget flows to READ slices.
        for idx in range(n):
            is_staged_read, _, _, _, stage_body = item_meta[idx]
            if is_staged_read:
                continue
            part = parts[idx]
            plan = plans[idx]
            if len(part) <= caps[idx]:
                continue
            hdr, _, body_cur = part.partition("\n")
            eff_body_cap = max(140, caps[idx] - len(hdr) - 1)
            compact_cap = min(eff_body_cap, 460) if eff_body_cap >= 240 else eff_body_cap
            if plan.stage is not None:
                compact_txt = plan.stage.compact_inject(max_chars=compact_cap)
                new_plan = OverflowPlan(
                    mode=plan.mode,
                    inject_text=compact_txt,
                    stage=plan.stage,
                    chunks=plan.chunks,
                    upload_hint=plan.upload_hint,
                )
            else:
                src_for_stage = stage_body if stage_body is not None else body_cur
                if len(src_for_stage) <= eff_body_cap and "\n" in src_for_stage and src_for_stage != body_cur:
                    new_plan = OverflowPlan(mode="inline", inject_text=src_for_stage)
                else:
                    st_ref = stage_overflow(src_for_stage, request_id=f"{rid}-sum{idx + 1}", root=root)
                    new_plan = OverflowPlan(
                        mode="staged",
                        inject_text=st_ref.compact_inject(max_chars=compact_cap),
                        stage=st_ref,
                        upload_hint=cdp_file_upload_plan(st_ref),
                    )
            shrunk_plans[idx] = new_plan
            shrunk_parts[idx] = hdr + "\n" + new_plan.inject_text.strip()

        # Pass 2: Allocate all remaining round budget across any .overflow_stage READ items (and oversized residuals).
        staged_indices = [idx for idx, meta in enumerate(item_meta) if meta[0]]
        if staged_indices:
            used_other = sum(len(shrunk_parts[idx]) for idx, meta in enumerate(item_meta) if not meta[0])
            rem_staged = max(len(staged_indices) * 200, total_budget - used_other)
            staged_caps = _waterfill_caps([len(parts[idx]) for idx in staged_indices], rem_staged, min_cap=200)
            for pos, idx in enumerate(staged_indices):
                part = parts[idx]
                _, p_abs, s0, raw_txt, _ = item_meta[idx]
                slot_cap = staged_caps[pos]
                if len(part) <= slot_cap:
                    continue
                hdr, _, _ = part.partition("\n")
                eff_body_cap = max(120, slot_cap - len(hdr) - 1)
                body_sliced = _format_staged_read_slice(p_abs, s0, raw_txt, eff_body_cap)
                new_plan = OverflowPlan(mode="inline", inject_text=body_sliced)
                shrunk_plans[idx] = new_plan
                shrunk_parts[idx] = hdr + "\n" + new_plan.inject_text.strip()

        final_joined = "\n\n".join(shrunk_parts)
        if len(final_joined) > cap_total:
            # Tight second squeeze before ever collapsing the whole batch into one batch file.
            tight_caps = _waterfill_caps([len(p) for p in shrunk_parts], max(n * 140, cap_total - sep_cost), min_cap=140)
            for idx in range(n):
                if len(shrunk_parts[idx]) <= tight_caps[idx]:
                    continue
                hdr, _, _ = shrunk_parts[idx].partition("\n")
                eff_cap = max(90, tight_caps[idx] - len(hdr) - 1)
                is_staged_read, p_abs, s0, raw_txt, _ = item_meta[idx]
                pl = shrunk_plans[idx]
                if is_staged_read:
                    pl = OverflowPlan(mode="inline", inject_text=_format_staged_read_slice(p_abs, s0, raw_txt, eff_cap))
                elif pl.stage is not None:
                    pl = OverflowPlan(
                        mode=pl.mode,
                        inject_text=pl.stage.compact_inject(max_chars=eff_cap),
                        stage=pl.stage,
                        chunks=pl.chunks,
                        upload_hint=pl.upload_hint,
                    )
                shrunk_plans[idx] = pl
                shrunk_parts[idx] = hdr + "\n" + pl.inject_text.strip()
            final_joined = "\n\n".join(shrunk_parts)
        if len(final_joined) > cap_total:
            batch_stage = stage_overflow(joined, request_id=f"{rid}-batch", root=root)
            batch_hdr = f"=== DSH/round_batch id={rid} count={len(parts)} ok=True ==="
            final_joined = batch_hdr + "\n" + batch_stage.compact_inject(max_chars=max(240, cap_total - len(batch_hdr) - 2))
        return final_joined, shrunk_plans
    return joined, plans

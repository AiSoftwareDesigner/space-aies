"""Codex native memories_1.sqlite handoff across CODEX_HOME account switches.

Product feature flag: [features] memories = true (per-home config.toml).
Each CODEX_HOME has its own memories_1.sqlite; OpenAI does not share them.
We keep a pool-level shared DB and merge stage1_outputs into the active home
on every account switch / fresh session, then export back after turns.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import time
from pathlib import Path

SHARED_NAME = "native_memories_shared.sqlite"


def shared_path(pool_dir: Path | None = None) -> Path:
    root = Path(pool_dir or Path(__file__).resolve().parent)
    d = root / "state"
    d.mkdir(parents=True, exist_ok=True)
    return d / SHARED_NAME


def _db(path: Path, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=30)
    con.execute("PRAGMA journal_mode=WAL")
    return con


def _ensure_schema(con: sqlite3.Connection) -> None:
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS stage1_outputs (
          thread_id TEXT NOT NULL,
          source_updated_at INTEGER NOT NULL,
          raw_memory TEXT NOT NULL,
          rollout_summary TEXT NOT NULL,
          rollout_slug TEXT NOT NULL,
          generated_at INTEGER NOT NULL,
          usage_count INTEGER NOT NULL DEFAULT 0,
          last_usage INTEGER DEFAULT NULL,
          selected_for_phase2 INTEGER NOT NULL DEFAULT 0,
          selected_for_phase2_source_updated_at INTEGER DEFAULT NULL,
          PRIMARY KEY (thread_id, rollout_slug)
        );
        CREATE TABLE IF NOT EXISTS consolidation_progress (
          singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
          max_thread_count INTEGER NOT NULL DEFAULT 0
        );
        INSERT OR IGNORE INTO consolidation_progress(singleton, max_thread_count) VALUES (1, 0);
        """
    )
    con.commit()


def _rows(con: sqlite3.Connection) -> list[tuple]:
    try:
        cur = con.execute(
            "SELECT thread_id, source_updated_at, raw_memory, rollout_summary, rollout_slug, "
            "generated_at, usage_count, last_usage, selected_for_phase2, "
            "selected_for_phase2_source_updated_at FROM stage1_outputs"
        )
        return list(cur.fetchall())
    except sqlite3.Error:
        return []


def _upsert_many(con: sqlite3.Connection, rows: list[tuple]) -> int:
    if not rows:
        return 0
    _ensure_schema(con)
    n = 0
    for row in rows:
        # Prefer newer generated_at / source_updated_at
        existing = con.execute(
            "SELECT generated_at, source_updated_at FROM stage1_outputs "
            "WHERE thread_id=? AND rollout_slug=?",
            (row[0], row[4]),
        ).fetchone()
        if existing and (existing[0] or 0) >= (row[5] or 0) and (existing[1] or 0) >= (row[1] or 0):
            continue
        con.execute(
            "INSERT INTO stage1_outputs ("
            "thread_id, source_updated_at, raw_memory, rollout_summary, rollout_slug, "
            "generated_at, usage_count, last_usage, selected_for_phase2, "
            "selected_for_phase2_source_updated_at"
            ") VALUES (?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(thread_id, rollout_slug) DO UPDATE SET "
            "source_updated_at=excluded.source_updated_at, "
            "raw_memory=excluded.raw_memory, "
            "rollout_summary=excluded.rollout_summary, "
            "generated_at=excluded.generated_at, "
            "usage_count=excluded.usage_count, "
            "last_usage=excluded.last_usage, "
            "selected_for_phase2=excluded.selected_for_phase2, "
            "selected_for_phase2_source_updated_at=excluded.selected_for_phase2_source_updated_at",
            row,
        )
        n += 1
    con.commit()
    return n


def home_memories_db(home: Path) -> Path:
    return Path(home) / "memories_1.sqlite"


def export_home_to_shared(home: Path, pool_dir: Path | None = None) -> int:
    """Copy/merge this home's native memories into the pool shared DB."""
    src = home_memories_db(home)
    if not src.exists() or src.stat().st_size < 100:
        return 0
    try:
        scon = _db(src, readonly=True)
        rows = _rows(scon)
        scon.close()
    except sqlite3.Error:
        return 0
    shared = shared_path(pool_dir)
    dcon = _db(shared)
    try:
        return _upsert_many(dcon, rows)
    finally:
        dcon.close()


def import_shared_to_home(home: Path, pool_dir: Path | None = None, extra_homes: list[Path] | None = None) -> int:
    """Merge shared (+ optional previous homes) native memories into active CODEX_HOME."""
    dest = home_memories_db(home)
    # Ensure destination DB exists with schema even if Codex hasn't created it yet
    dcon = _db(dest)
    try:
        _ensure_schema(dcon)
        merged = 0
        shared = shared_path(pool_dir)
        if shared.exists():
            try:
                scon = _db(shared, readonly=True)
                merged += _upsert_many(dcon, _rows(scon))
                scon.close()
            except sqlite3.Error:
                pass
        for h in extra_homes or []:
            src = home_memories_db(h)
            if not src.exists() or src.resolve() == dest.resolve():
                continue
            try:
                scon = _db(src, readonly=True)
                merged += _upsert_many(dcon, _rows(scon))
                scon.close()
            except sqlite3.Error:
                continue
        return merged
    finally:
        dcon.close()


def handoff(prev_home: Path | None, next_home: Path, pool_dir: Path | None = None) -> dict:
    """Full switch handoff: export prev -> shared, import shared(+prev) -> next."""
    out = {"exported": 0, "imported": 0, "prev": str(prev_home or ""), "next": str(next_home)}
    if prev_home and Path(prev_home).exists():
        out["exported"] = export_home_to_shared(Path(prev_home), pool_dir)
    extras = [Path(prev_home)] if prev_home else []
    out["imported"] = import_shared_to_home(Path(next_home), pool_dir, extras)
    out["at"] = time.time()
    return out

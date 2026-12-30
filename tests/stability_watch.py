#!/usr/bin/env python3
"""真跑稳定性（管理员 2026-10-17 方案第 4 条）：连续 N 分钟每 60 秒采样所有 openab 服务的
存活、重启次数、进程树内存(RSS)，写 CSV，结束时输出汇总（内存增长、重启、掉线）。
用法：nohup python3 tests/stability_watch.py --minutes 120 &"""
import csv, subprocess, sys, time
from pathlib import Path
OUT = Path(__file__).resolve().parents[1] / "workspace" / f"STABILITY_{time.strftime('%Y%m%d_%H%M')}.csv"
UNITS = ["openab-agy", "openab-cursor", "openab-claude", "openab-chatgpt", "openab-geminiweb@gemini-web1",
         "openab-grokbot", "openab-progress", "openab-thread-index", "openab-broadcast-fanout"]


def prop(u, k):
    r = subprocess.run(["systemctl", "--user", "show", u, "-p", k, "--value"], capture_output=True, text=True)
    return r.stdout.strip()


def tree_rss_mb(pid):
    if not pid or pid == "0": return 0.0
    r = subprocess.run(["ps", "-eo", "pid,ppid,rss", "--no-headers"], capture_output=True, text=True)
    kids, rss = {}, {}
    for line in r.stdout.split("\n"):
        p = line.split()
        if len(p) == 3:
            kids.setdefault(p[1], []).append(p[0]); rss[p[0]] = int(p[2])
    tot, stack = 0, [pid]
    while stack:
        x = stack.pop(); tot += rss.get(x, 0); stack += kids.get(x, [])
    return round(tot / 1024, 1)


def main():
    minutes = int(sys.argv[sys.argv.index("--minutes") + 1]) if "--minutes" in sys.argv else 120
    first, last = {}, {}
    with open(OUT, "w", newline="") as fh:
        w = csv.writer(fh); w.writerow(["time", "unit", "active", "restarts", "rss_mb"])
        for _ in range(minutes):
            t = time.strftime("%F %T")
            for u in UNITS:
                row = (prop(u, "ActiveState"), prop(u, "NRestarts"), tree_rss_mb(prop(u, "MainPID")))
                first.setdefault(u, row); last[u] = row
                w.writerow([t, u, *row])
            fh.flush(); time.sleep(60)
    summ = OUT.with_suffix(".summary.txt")
    lines = [f"稳定性真跑 {minutes} 分钟，结束于 {time.strftime('%F %T')}"]
    for u in UNITS:
        a, b = first[u], last[u]
        lines.append(f"{u}: 状态 {b[0]}，重启 {a[1]}->{b[1]}，内存 {a[2]}MB->{b[2]}MB")
    summ.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()

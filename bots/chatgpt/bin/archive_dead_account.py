"""Archive account_deactivated slots: drop from config, move homes to orphan-homes-dead-rm-<date>, append dead_emails.
Usage: archive_dead.py <pool_dir> <date> <slot:email> ..."""
import json, os, shutil, sys, time
pool, day, pairs = sys.argv[1], sys.argv[2], [x.split(":", 1) for x in sys.argv[3:]]
slots = {s for s, _ in pairs}
for cfg in (os.path.join(pool, "config.json"),) + tuple(sys.argv[0:0]):
    c = json.load(open(cfg)); n = len(c["accounts"])
    c["accounts"] = [a for a in c["accounts"] if (a.get("name") if isinstance(a, dict) else a) not in slots]
    if len(c["accounts"]) != n:
        shutil.copy(cfg, cfg + ".bak-dead-" + time.strftime("%Y%m%d%H%M%S"))
        json.dump(c, open(cfg, "w"), ensure_ascii=False, indent=2)
    print(cfg, n, "->", len(c["accounts"]))
arch = os.path.join(pool, "state", f"orphan-homes-dead-rm-{day}")
os.makedirs(arch, exist_ok=True)
dead = os.path.join(pool, "state", "dead_emails.txt")
have = set(open(dead).read().split()) if os.path.exists(dead) else set()
with open(dead, "a") as f:
    for slot, email in pairs:
        src = os.path.join(pool, "homes", slot)
        if os.path.isdir(src) and not os.path.islink(src):
            shutil.move(src, os.path.join(arch, slot))
        if email not in have:
            f.write(email + "\n")
print("archived:", sorted(os.listdir(arch)))

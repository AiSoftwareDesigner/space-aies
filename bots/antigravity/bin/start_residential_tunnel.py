import importlib.util, os, time
from pathlib import Path
p = Path("/home/ubuntu/softwares/antigravity-skills/telephone-code/scripts/residential_google_login.py")
spec = importlib.util.spec_from_file_location("rgl", p)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
print("PROXY_PASS", mod.PROXY_PASS, flush=True)
print("rewrite accounts", mod.resolve_connect_target("accounts.google.com", 443), flush=True)
print("rewrite www", mod.resolve_connect_target("www.google.com", 443), flush=True)
t = mod.LocalProxyTunnel(mod.TUNNEL_PORT)
t.start()
print(f"COST_WARNING proxy=iproyal_sticky_rewrite port={mod.TUNNEL_PORT}", flush=True)
open("/tmp/agy-residential-tunnel.pid", "w").write(str(os.getpid()))
while True:
    time.sleep(3600)

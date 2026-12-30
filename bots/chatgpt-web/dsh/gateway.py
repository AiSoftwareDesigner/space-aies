#!/usr/bin/env python3
"""Local Agent Gateway MVP.

A dependency-free, localhost-only JSON HTTP gateway for Web Agent bridges.
The gateway never accepts an arbitrary filesystem path: every path is resolved
under the configured root.  ``--root /`` enables whole-host scope; sensitive
files remain denied unless ``--allow-sensitive`` is explicitly supplied.
"""
from __future__ import annotations
import argparse, collections, fnmatch, hashlib, json, os, pathlib, re, shutil, signal, subprocess, threading, time, urllib.error, urllib.request, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

try:
    from .thinkbook_remote import ThinkBookRemote  # type: ignore
except Exception:  # noqa: BLE001
    from thinkbook_remote import ThinkBookRemote  # type: ignore

SENSITIVE = (".env", ".git", "id_rsa", "id_ed25519", "cookie", "token", "secret", "credentials")
DEFAULT_COMMANDS = {"git", "python", "python3", "pytest", "npm", "pnpm", "yarn", "make", "cargo", "go"}
DSH_TOOLS_URL = os.environ.get("OPENAB_DSH_TOOLS_URL", "http://127.0.0.1:8792").rstrip("/")
LEISHEN_STAGE_PREFIXES = ("/home/ubuntu/ai-group-chat/chatgptweb/.overflow_stage", "/home/ubuntu/ai-group-chat/bots/")
MAX_READ = 256 * 1024
MAX_OUTPUT = 64 * 1024
TEXT_EXT_SKIP = re.compile(r"\.(png|jpe?g|gif|webp|pdf|zip|gz|tgz|xz|bz2|7z|so|o|a|ko|pyc|class|jar|bin|exe|db|sqlite\d?|woff2?|ttf|mp[34]|mov|avi|ico)$", re.I)

class PolicyError(Exception):
    pass

class Gateway:
    def __init__(self, root: pathlib.Path, audit: pathlib.Path, allow_sensitive=False, allow_any_command=False):
        self.root = root.resolve()
        self.audit = audit.resolve()
        self.allow_sensitive = allow_sensitive
        self.allow_any_command = allow_any_command
        self.audit.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.tasks = {}
        self.idem = {}
        self.running_procs = {}
        self.tb = ThinkBookRemote()
        self.dsh_tools_url = DSH_TOOLS_URL
        self.state = self.audit.parent / "tasks.json"
        self.idem_file = self.audit.parent / "idempotency.json"
        self._load_tasks()
        self._load_idem()

    # ---- 任务状态持久化：网关进程重启后不再把旧 task_id 变成 unknown ----
    def _load_tasks(self):
        try:
            data = json.loads(self.state.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(data, dict):
            return
        for tid, rec in data.items():
            if isinstance(rec, dict) and rec.get("status") == "running":
                # 进程已死，执行线程不存在：如实标记为中断，给出可续跑提示
                rec = {"status": "interrupted", "created": rec.get("created"),
                       "error": "gateway restarted while task was running",
                       "resume": "re-submit the same request; task state is not resumable across process restart"}
            self.tasks[tid] = rec

    def _save_tasks(self):
        try:
            tmp = self.state.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.tasks, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.state)
        except Exception as e:
            self._audit("task_state_save_failed", {}, error=str(e))

    def _load_idem(self):
        try:
            data = json.loads(self.idem_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self.idem = data
        except Exception:
            self.idem = {}

    def _save_idem(self):
        try:
            tmp = self.idem_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.idem, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.idem_file)
        except Exception as e:
            self._audit("idem_save_failed", {}, error=str(e))

    def _audit(self, action, payload, result=None, error=None):
        row = {"ts": time.time(), "action": action, "payload": payload}
        if result is not None: row["result"] = result
        if error is not None: row["error"] = error
        with self.audit.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def path(self, raw):
        if not isinstance(raw, str) or not raw:
            raise PolicyError("path is required")
        p = (self.root / raw).resolve() if not os.path.isabs(raw) else pathlib.Path(raw).resolve()
        try: p.relative_to(self.root)
        except ValueError: raise PolicyError("path escapes workspace root")
        rel = p.relative_to(self.root).as_posix()
        low = rel.lower()
        if not self.allow_sensitive and any(part.startswith(s) or s in part for part in low.split("/") for s in SENSITIVE):
            raise PolicyError("path denied by sensitive-file policy")
        return p

    def workspace_info(self):
        return {"root": str(self.root), "git": (self._git_branch()), "tools": ["workspace_info", "list_files", "read_file", "search", "apply_patch", "run", "fast_cli", "dsh_tools", "dsh_spec", "dsh_execute", "task_status", "cancel"]}

    def _git_branch(self):
        try:
            p = subprocess.run(["git", "branch", "--show-current"], cwd=self.root, text=True, capture_output=True, timeout=3)
            return p.stdout.strip() or None
        except Exception: return None

    def _resolve_glob_target(self, glob: str):
        """Parse glob into (base_path, name_pattern, rel_pattern, recursive, is_single_file)."""
        g = (glob or "").strip()
        if g in ("", "**/*", "**", "*"):
            return self.root, None, None, True, False
        # Exact file / directory without wildcards
        if not any(c in g for c in "*?["):
            cand = (self.root / g.lstrip("/")) if os.path.isabs(g) else (self.root / g)
            try:
                cand_res = cand.resolve()
                cand_res.relative_to(self.root)
            except (OSError, ValueError):
                return cand, None, None, True, False
            if cand_res.is_file():
                return cand_res, None, None, False, True
            return cand_res, None, None, True, False

        parts = pathlib.PurePosixPath(g).parts
        static_parts = []
        wild_start = len(parts)
        for idx, part in enumerate(parts):
            if any(c in part for c in "*?["):
                wild_start = idx
                break
            if part != "/":
                static_parts.append(part)
        base = (self.root.joinpath(*static_parts) if static_parts else self.root)
        try:
            base = base.resolve()
            base.relative_to(self.root)
        except (OSError, ValueError):
            pass

        wild_parts = parts[wild_start:]
        tail = "/".join(wild_parts)
        if tail in ("", "**", "**/*"):
            return base, None, None, True, False
        recursive = "**" in wild_parts
        if len(wild_parts) == 1:
            return base, wild_parts[0], None, False, False
        if wild_parts[0] == "**" and len(wild_parts) == 2 and "/" not in wild_parts[1]:
            return base, wild_parts[1], None, True, False
        return base, None, tail, recursive, False

    def _iter_files(self, glob: str = "**/*", file_limit: int = 50000, max_depth: int = 16, time_budget: float = 18.0):
        """Yield safe relative file paths matching glob using bounded BFS (symlink-cycle safe)."""
        base, name_pat, rel_pat, recursive, is_single = self._resolve_glob_target(glob)
        if is_single:
            try:
                rel = str(base.relative_to(self.root))
                self.path(rel)
                yield rel
            except (OSError, ValueError, PolicyError):
                pass
            return
        if not base.is_dir():
            return

        skip_dirs = {
            "proc", "sys", "dev", "run", "snap",
            ".git", "node_modules", "__pycache__", ".venv", "venv", ".cache", ".mypy_cache", ".pytest_cache",
        }
        deadline = time.monotonic() + time_budget
        visited_dirs: set[tuple[int, int]] = set()
        seen_files: set[str] = set()
        q = collections.deque([(base, 0)])
        yielded = 0

        name_pat_low = name_pat.lower() if name_pat else None
        rel_pat_low = rel_pat.lower() if rel_pat else None
        effective_max_depth = max_depth if recursive else 0

        while q and yielded < file_limit and time.monotonic() < deadline:
            d, depth = q.popleft()
            try:
                st_dir = d.stat()
                dir_key = (st_dir.st_dev, st_dir.st_ino)
                if dir_key in visited_dirs:
                    continue
                visited_dirs.add(dir_key)
                entries = sorted(os.scandir(d), key=lambda x: x.name)
            except (PermissionError, OSError):
                continue

            for e in entries:
                if yielded >= file_limit or time.monotonic() >= deadline:
                    break
                try:
                    if e.is_dir(follow_symlinks=True):
                        if not recursive or depth >= effective_max_depth or e.name in skip_dirs:
                            continue
                        p_dir = pathlib.Path(e.path).resolve()
                        p_dir.relative_to(self.root)
                        q.append((p_dir, depth + 1))
                    elif e.is_file(follow_symlinks=True):
                        if name_pat_low and not fnmatch.fnmatch(e.name.lower(), name_pat_low):
                            continue
                        p = pathlib.Path(e.path).resolve()
                        rel = str(p.relative_to(self.root))
                        if rel_pat_low:
                            try:
                                rel_sub = str(pathlib.Path(e.path).relative_to(base)).lower()
                            except ValueError:
                                rel_sub = p.name.lower()
                            if not fnmatch.fnmatch(rel_sub, rel_pat_low) and not fnmatch.fnmatch(p.name.lower(), rel_pat_low):
                                continue
                        if rel in seen_files:
                            continue
                        seen_files.add(rel)
                        if not self.allow_sensitive:
                            self.path(rel)
                        yield rel
                        yielded += 1
                except (OSError, ValueError, PolicyError):
                    continue

    def _scan_files(self, glob, limit):
        out_files = []
        for rel in self._iter_files(glob, file_limit=int(limit) + 1):
            out_files.append(rel)
            if len(out_files) > int(limit):
                break
        return out_files

    def _is_thinkbook(self, target_host="leishen", raw_path=""):
        if (target_host or "").strip().lower() != "thinkbook":
            return False
        s = (raw_path or "").strip()
        if any(s.startswith(p) for p in LEISHEN_STAGE_PREFIXES):
            return False
        return True

    def _check_remote_sensitive(self, raw):
        if not isinstance(raw, str) or not raw:
            raise PolicyError("path is required")
        low = raw.lower()
        if not self.allow_sensitive and any(part.startswith(s) or s in part for part in low.split("/") for s in SENSITIVE):
            raise PolicyError("path denied by sensitive-file policy")

    def dsh_request(self, route, payload=None, method="GET", timeout=95.0):
        url = self.dsh_tools_url + route
        if payload is not None and method == "GET":
            method = "POST"
        if method == "GET":
            req = urllib.request.Request(url, method="GET")
        else:
            body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                return int(resp.status), json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                data = json.loads(raw) if raw else {"error": str(e)}
            except Exception:
                data = {"error": raw or str(e)}
            return int(e.code), data
        except Exception as e:
            return 502, {"ok": False, "error": f"dsh-tools (:8792) unreachable: {e}"}

    def list_files(self, glob="**/*", limit=200, target_host="leishen"):
        if self._is_thinkbook(target_host, glob):
            self._check_remote_sensitive(glob or "**/*")
            return self.tb.list_files(glob, limit)
        limit = min(max(int(limit), 1), 1000)
        try:
            scanned = self._scan_files(glob, limit)
        except Exception:
            scanned = []
        truncated = len(scanned) > limit
        return {"files": scanned[:limit], "truncated": truncated}

    def read_file(self, raw, start=1, end=None, target_host="leishen"):
        if self._is_thinkbook(target_host, raw):
            self._check_remote_sensitive(raw)
            try:
                return self.tb.read_file(raw, start=start, end=end)
            except PermissionError as e:
                raise PolicyError(str(e))
        p=self.path(raw)
        if not p.is_file(): raise PolicyError("file not found")
        size=p.stat().st_size
        start=max(int(start),1); end=None if end is None else int(end)
        if size>MAX_READ:
            # 大文件走区间读：只取请求的行窗口，避免"整文件超限"把分页读取一起拒掉。
            h=hashlib.sha256()
            with p.open("rb") as f:
                for chunk in iter(lambda: f.read(65536), b""):
                    h.update(chunk)
            picked=[]; last=0; got=0; truncated=False
            with p.open("r", encoding="utf-8", errors="replace") as f:
                for n,line in enumerate(f,1):
                    if n<start: continue
                    if end is not None and n>end: break
                    if got+len(line)>MAX_READ:
                        truncated=True; break
                    picked.append(line.rstrip("\n")); got+=len(line); last=n
            if not picked: raise PolicyError("requested line range is empty")
            return {"path":str(p.relative_to(self.root)),"start":start,"end":last,
                    "text":"\n".join(picked),"sha256":h.hexdigest(),
                    "size":size,"truncated":truncated}
        data=p.read_bytes()
        if len(data)>MAX_READ: raise PolicyError("file exceeds read limit")
        lines=data.decode("utf-8", errors="replace").splitlines()
        start=max(int(start),1); end=len(lines) if end is None else min(int(end),len(lines))
        return {"path":str(p.relative_to(self.root)),"start":start,"end":end,"text":"\n".join(lines[start-1:end]),"sha256":hashlib.sha256(data).hexdigest(),"size":size}

    def _fast_grep_search(self, query: str, base: pathlib.Path, lim: int):
        """Use C grep -RnI -P -i on directories (following symlinks) for multi-thousand-file trees; return None to fall back to Python."""
        if not shutil.which("grep") or not base.is_dir():
            return None
        cmd = [
            "grep", "-RnI", "-P", "-i", "--binary-files=without-match", "-m", str(lim),
            "--exclude-dir=.git", "--exclude-dir=node_modules", "--exclude-dir=__pycache__",
            "--exclude-dir=.venv", "--exclude-dir=venv", "--exclude-dir=.cache",
            "--exclude-dir=proc", "--exclude-dir=sys", "--exclude-dir=dev",
            "--", query, str(base),
        ]
        try:
            proc = subprocess.run(cmd, text=True, capture_output=True, timeout=12.0, errors="replace")
        except (subprocess.TimeoutExpired, OSError):
            return None
        if proc.returncode not in (0, 1):
            return None
        hits = []
        truncated = False
        for raw_line in (proc.stdout or "").splitlines():
            # Format with -rn and path arg: /abs/file:123:text
            parts = raw_line.split(":", 2)
            if len(parts) < 3 or not parts[1].isdigit():
                continue
            fpath_s, lno_s, line_txt = parts
            try:
                p_res = pathlib.Path(fpath_s).resolve()
                rel = str(p_res.relative_to(self.root))
                if not self.allow_sensitive:
                    self.path(rel)
            except (OSError, ValueError, PolicyError):
                continue
            hits.append({"path": rel, "line": int(lno_s), "text": line_txt[:500]})
            if len(hits) >= lim:
                truncated = True
                break
        return {"hits": hits, "truncated": truncated}

    def search(self, query, glob="**/*", limit=50, target_host="leishen"):
        if not isinstance(query, str) or not query:
            raise PolicyError("query is required")
        if self._is_thinkbook(target_host, glob):
            self._check_remote_sensitive(glob or "**/*")
            return self.tb.search(query, glob=glob, limit=limit)
        lim = min(max(int(limit), 1), 500)
        rx_text = re.compile(query, re.I | re.M)
        rx_line = re.compile(query, re.I)
        base, name_pat, rel_pat, recursive, is_single = self._resolve_glob_target(glob)
        if recursive and not is_single and not name_pat and not rel_pat and "\n" not in query:
            fast = self._fast_grep_search(query, base, lim)
            if fast is not None:
                return fast
        hits = []
        deadline = time.monotonic() + 18.0
        for raw in self._iter_files(glob, file_limit=60000, max_depth=16, time_budget=18.0):
            if time.monotonic() > deadline:
                return {"hits": hits, "truncated": True}
            if TEXT_EXT_SKIP.search(raw):
                continue
            fp = self.root / raw
            try:
                if fp.stat().st_size > 5_000_000:
                    continue
                with fp.open("rb") as bf:
                    head = bf.read(4096)
                if b"\x00" in head:
                    continue
                text = fp.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            if not rx_text.search(text):
                continue
            for n, line in enumerate(text.splitlines(), 1):
                if rx_line.search(line):
                    hits.append({"path": raw, "line": n, "text": line[:500]})
                    if len(hits) >= lim:
                        return {"hits": hits, "truncated": True}
        return {"hits": hits, "truncated": False}

    def apply_patch(self, raw, content, expected_sha256=None, request_id=None, target_host="leishen"):
        if request_id:
            with self.lock:
                if request_id in self.idem:
                    return self.idem[request_id]
        if self._is_thinkbook(target_host, raw):
            self._check_remote_sensitive(raw)
            try:
                res = self.tb.apply_patch(raw, content, expected_sha256=expected_sha256)
            except PermissionError as e:
                raise PolicyError(str(e))
            self._audit("apply_patch", {"path": raw, "target_host": "thinkbook"}, result=res)
            if request_id:
                with self.lock:
                    self.idem[request_id] = res
                    self._save_idem()
            return res
        p=self.path(raw)
        old=p.read_bytes() if p.exists() else b""
        actual=hashlib.sha256(old).hexdigest()
        if expected_sha256 and expected_sha256 != actual: raise PolicyError("sha256 precondition failed")
        if not isinstance(content,str) or len(content.encode())>MAX_READ: raise PolicyError("content exceeds write limit")
        backup=str(p)+f".gateway-backup-{int(time.time())}"
        if p.exists(): shutil.copy2(p, backup)
        p.parent.mkdir(parents=True, exist_ok=True); p.write_text(content, encoding="utf-8")
        new=hashlib.sha256(p.read_bytes()).hexdigest()
        res={"path":raw,"sha256_before":actual,"sha256_after":new,"backup":os.path.relpath(backup,self.root) if p.exists() and backup else None}
        if request_id:
            with self.lock:
                self.idem[request_id] = res
                self._save_idem()
        return res

    def _cmd_allowed(self, cmd) -> bool:
        """命令白名单。``allow_any_command``（管理员要求全权执行）放开 argv[0] 白名单，
        但仍硬拦「会直接毁掉本机/团队资产」的自杀式命令，避免网页模型幻觉把整机干废。"""
        if not self.allow_any_command:
            return cmd[0] in DEFAULT_COMMANDS
        if not cmd: return False
        exe = os.path.basename(cmd[0])
        if exe in ("rm", "mkfs", "fdisk", "shred"):
            args = [str(a) for a in cmd[1:]]
            targets = [a for a in args if not a.startswith("-")]
            if exe == "rm" and any(t in ("/", "/home", "/home/ubuntu", "/home/ubuntu/ai-group-chat") for t in targets):
                return False
            if exe in ("mkfs", "fdisk", "shred"):
                return False
        if exe in ("dd",):
            args = [str(a) for a in cmd[1:]]
            if any(a.startswith("of=/dev/") for a in args):
                return False
        if exe in ("shutdown", "reboot", "poweroff", "halt"):
            return False
        return True

    def _subprocess_env(self) -> dict[str, str]:
        keep = (
            "PATH", "HOME", "USER", "LOGNAME", "SHELL",
            "LANG", "LC_ALL", "LC_CTYPE",
            "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
            "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
            "http_proxy", "https_proxy", "no_proxy",
            "TERM", "TMPDIR",
        )
        env = {k: os.environ[k] for k in keep if os.environ.get(k)}
        env.setdefault("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
        home = env.get("HOME") or os.path.expanduser("~")
        if home and home != "~":
            env["HOME"] = home
        uid = os.getuid()
        runtime_dir = env.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}"
        if os.path.isdir(runtime_dir):
            env.setdefault("XDG_RUNTIME_DIR", runtime_dir)
            bus_sock = os.path.join(runtime_dir, "bus")
            if os.path.exists(bus_sock):
                env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={bus_sock}")
        env.setdefault("LANG", "C.UTF-8")
        return env

    def _run_async_proc(self, task_id, cmd, cwd, timeout):
        if not isinstance(cmd,list) or not cmd or not all(isinstance(x,str) for x in cmd): raise PolicyError("cmd must be argv list")
        if not self._cmd_allowed(cmd): raise PolicyError("command is not allowlisted")
        work=self.path(cwd or ".")
        if not work.is_dir(): raise PolicyError("cwd is not a directory")
        timeout=min(max(int(timeout or 30),1),300)
        try:
            p = subprocess.Popen(cmd, cwd=work, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 start_new_session=True, env=self._subprocess_env())
            with self.lock:
                self.running_procs[task_id] = p
            try:
                stdout, stderr = p.communicate(timeout=timeout)
                return {"exit_code": p.returncode, "stdout": (stdout or "")[-MAX_OUTPUT:], "stderr": (stderr or "")[-MAX_OUTPUT:], "timeout": False}
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(p.pid), signal.SIGKILL)
                except Exception:
                    p.kill()
                stdout, stderr = p.communicate()
                return {"exit_code": 124, "stdout": (stdout or "")[-MAX_OUTPUT:], "stderr": "timeout", "timeout": True}
        except Exception as e:
            return {"exit_code": 1, "stdout": "", "stderr": str(e), "timeout": False}
        finally:
            with self.lock:
                self.running_procs.pop(task_id, None)

    def _validate_run(self, payload):
        """同步校验，策略拒绝必须在 /v1/run 的 HTTP 状态码上体现（403），不能先 200 再异步报错。"""
        cmd = payload.get("cmd")
        if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd):
            raise PolicyError("cmd must be argv list")
        if not self._cmd_allowed(cmd):
            raise PolicyError("command is not allowlisted")
        th = payload.get("target_host", "leishen")
        cwd = payload.get("cwd", "/home/ubuntu/softwares/antigravity-skills" if self._is_thinkbook(th) else ".")
        if self._is_thinkbook(th, cwd):
            self._check_remote_sensitive(cwd or ".")
            return cwd
        work = self.path(cwd)
        if not work.is_dir():
            raise PolicyError("cwd is not a directory")
        return work

    def run(self, payload):
        self._validate_run(payload)
        th = payload.get("target_host", "leishen")
        is_tb = self._is_thinkbook(th, payload.get("cwd", ""))
        req_id = payload.get("request_id")
        if req_id:
            with self.lock:
                if req_id in self.idem:
                    return self.idem[req_id]
        task_id=uuid.uuid4().hex
        self.tasks[task_id]={"status":"running","created":time.time()}
        with self.lock:
            self._save_tasks()
            if req_id:
                self.idem[req_id] = {"task_id":task_id,"status":"running"}
                self._save_idem()
        def worker():
            try:
                if is_tb:
                    result = self.tb.run_sync(
                        payload.get("cmd"),
                        payload.get("cwd", "/home/ubuntu/softwares/antigravity-skills"),
                        payload.get("timeout", 30),
                    )
                else:
                    result = self._run_async_proc(task_id, payload.get("cmd"), payload.get("cwd", "."), payload.get("timeout", 30))
                with self.lock:
                    if self.tasks.get(task_id,{}).get("status") == "cancelled":
                        self.tasks[task_id]["result"] = result
                    else:
                        self.tasks[task_id]={"status":"done","created":self.tasks[task_id]["created"],"result":result}
                self._audit("run",payload,result=result)
            except Exception as e:
                with self.lock:
                    if self.tasks.get(task_id,{}).get("status") != "cancelled":
                        self.tasks[task_id]={"status":"error","error":str(e)}
                self._audit("run",payload,error=str(e))
            finally:
                with self.lock: self._save_tasks()
        threading.Thread(target=worker,daemon=True).start()
        return {"task_id":task_id,"status":"running"}

    def fast_cli(self, args, cwd=".", target_host="leishen"):
        if not isinstance(args, list) or not args:
            raise PolicyError("args list is required")
        if self._is_thinkbook(target_host, cwd):
            return self.tb.fast_cli([str(a) for a in args], cwd=cwd)
        cmd_name = str(args[0]).lower()
        if cmd_name in ("outline", "quick_outline"):
            st, out = self.dsh_request("/execute", {"name": "mcp__fast__quick_outline", "arguments": {"paths": [str(x) for x in args[1:]], "cwd": str(cwd), "toolSummary": "Outline target files"}}, method="POST")
            return out if st < 400 else {"error": out.get("error", "outline failed"), **out}
        if cmd_name in ("slice", "read_slices"):
            st, out = self.dsh_request("/execute", {"name": "mcp__fast__read_slices", "arguments": {"lineRanges": [str(x) for x in args[1:]], "cwd": str(cwd), "toolSummary": "Read targeted line slices"}}, method="POST")
            return out if st < 400 else {"error": out.get("error", "read_slices failed"), **out}
        raise PolicyError(f"unsupported fast_cli command: {cmd_name}")

    def cancel(self, task_id):
        if not task_id or task_id not in self.tasks:
            return {"status": "unknown", "error": "task not found"}
        with self.lock:
            p = self.running_procs.get(task_id)
            if p:
                try:
                    os.killpg(os.getpgid(p.pid), signal.SIGTERM)
                except Exception:
                    try: p.terminate()
                    except Exception: pass
            t = self.tasks[task_id]
            if t.get("status") == "running":
                t["status"] = "cancelled"
                t["error"] = "cancelled by client"
                self._save_tasks()
                self._audit("cancel", {"task_id": task_id})
                return {"status": "cancelled", "task_id": task_id}
            return {"status": t.get("status"), "task_id": task_id}

    def task_status(self, task_id):
        return self.tasks.get(task_id,{"status":"unknown"})

class Handler(BaseHTTPRequestHandler):
    server_version="LocalAgentGateway/0.1"
    def _json(self,status,obj):
        raw=json.dumps(obj,ensure_ascii=False).encode(); self.send_response(status); self.send_header("Content-Type","application/json; charset=utf-8"); self.send_header("Content-Length",str(len(raw))); self.end_headers(); self.wfile.write(raw)
    def do_GET(self):
        try:
            u = urlparse(self.path)
            if u.path == "/health": return self._json(200,{"ok":True})
            if u.path == "/v1/workspace_info": return self._json(200,self.server.gw.workspace_info())
            if u.path == "/v1/dsh/health":
                st, data = self.server.gw.dsh_request("/health", method="GET", timeout=5.0)
                return self._json(st, data)
            if u.path == "/v1/dsh/tools":
                qs = ("?" + u.query) if u.query else ""
                st, data = self.server.gw.dsh_request("/tools" + qs, method="GET", timeout=10.0)
                return self._json(st, data)
            if u.path == "/v1/dsh/spec":
                qs = ("?" + u.query) if u.query else ""
                st, data = self.server.gw.dsh_request("/tools/spec" + qs, method="GET", timeout=10.0)
                return self._json(st, data)
            raise PolicyError("unknown endpoint")
        except PolicyError as e: self._json(403,{"error":str(e)})
        except Exception as e: self._json(500,{"error":str(e)})
    def do_POST(self):
        try:
            n=int(self.headers.get("Content-Length","0")); body=json.loads(self.rfile.read(n) or b"{}")
            route=urlparse(self.path).path; gw=self.server.gw
            th=body.get("target_host","leishen")
            if route=="/v1/list_files": out=gw.list_files(body.get("glob","**/*"),body.get("limit",200),target_host=th)
            elif route=="/v1/read_file": out=gw.read_file(body.get("path"),body.get("start",1),body.get("end"),target_host=th)
            elif route=="/v1/search": out=gw.search(body.get("query"),body.get("glob","**/*"),body.get("limit",50),target_host=th)
            elif route=="/v1/apply_patch": out=gw.apply_patch(body.get("path"),body.get("content"),body.get("expected_sha256"),body.get("request_id"),target_host=th)
            elif route=="/v1/run": out=gw.run(body)
            elif route=="/v1/task_status": out=gw.task_status(body.get("task_id"))
            elif route=="/v1/cancel": out=gw.cancel(body.get("task_id"))
            elif route=="/v1/fast_cli": out=gw.fast_cli(body.get("args") or [], body.get("cwd","."), target_host=th)
            elif route=="/v1/dsh/execute":
                st, out = gw.dsh_request("/execute", body, method="POST", timeout=max(30.0, float(body.get("timeout_ms", 90000))/1000.0 + 10.0))
                gw._audit("dsh_execute", {"name": body.get("name"), "target_host": th}, result={"ok": out.get("ok"), "is_error": out.get("is_error")})
                return self._json(st, out)
            else: raise PolicyError("unknown endpoint")
            self._json(200,out)
        except PolicyError as e: self._json(403,{"error":str(e)})
        except Exception as e: self._json(400,{"error":str(e)})
    def log_message(self,*args): pass

def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--root",required=True, help="workspace root; use / for whole-host scope"); ap.add_argument("--host",default="127.0.0.1"); ap.add_argument("--port",type=int,default=8787); ap.add_argument("--audit",default=".gateway/audit.jsonl"); ap.add_argument("--allow-sensitive",action="store_true", help="allow credential-like paths; use only with explicit approval"); ap.add_argument("--allow-any-command",action="store_true", help="drop the argv[0] allowlist (管理员要求全权执行); self-destructive commands stay hard-blocked"); a=ap.parse_args()
    root=pathlib.Path(a.root).resolve(); audit=(root/a.audit).resolve() if not os.path.isabs(a.audit) else pathlib.Path(a.audit)
    srv=ThreadingHTTPServer((a.host,a.port),Handler); srv.gw=Gateway(root,audit,a.allow_sensitive,a.allow_any_command); print(f"Local Agent Gateway listening on http://{a.host}:{a.port} root={root} allow_sensitive={a.allow_sensitive} allow_any_command={a.allow_any_command}",flush=True); srv.serve_forever()
if __name__=="__main__": main()

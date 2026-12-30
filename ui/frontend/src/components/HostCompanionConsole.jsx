import React, { useEffect, useState } from 'react';
import {
  CheckCircle2, Download, FileText, FolderOpen, HardDrive, Loader2, Play,
  Plug, RefreshCw, Save, Terminal, Upload, Wifi, XCircle,
} from 'lucide-react';
import { apiFetch } from '../api';
import { ActionBtn, StatusBadge } from './UiPrimitives';
import {
  execLocalCommandSmart,
  fsListSmart,
  fsReadSmart,
  fsWriteSmart,
  pickLocalFileViaFsApi,
  probeAllLocalBridges,
} from '../localBridge';

export default function HostCompanionConsole({ notify }) {
  const [bridges, setBridges] = useState(null);
  const [probing, setProbing] = useState(false);
  const [bootstrapping, setBootstrapping] = useState(false);
  const [transport, setTransport] = useState('auto');

  const [cmdText, setCmdText] = useState('hostname && whoami');
  const [cmdCwd, setCmdCwd] = useState('~');
  const [runningCmd, setRunningCmd] = useState(false);
  const [cmdResult, setCmdResult] = useState(null);

  const [dirPath, setDirPath] = useState('~');
  const [listing, setListing] = useState(null);
  const [loadingFs, setLoadingFs] = useState(false);
  const [filePath, setFilePath] = useState('');
  const [fileContent, setFileContent] = useState('');
  const [fileSource, setFileSource] = useState('');
  const [savingFile, setSavingFile] = useState(false);

  async function refreshBridges() {
    setProbing(true);
    try {
      const b = await probeAllLocalBridges({
        includeDsh: true,
        onFastReady: (fast) => {
          setBridges(fast);
          setProbing(false);
        },
      });
      setBridges(b);
    } catch (e) {
      notify?.(`探测本机桥接通道失败: ${e.message}`, 'error');
    } finally {
      setProbing(false);
    }
  }

  useEffect(() => {
    refreshBridges();
  }, []);

  async function bootstrapThinkBook() {
    setBootstrapping(true);
    try {
      const res = await apiFetch('/api/local-host/bootstrap-companion', { method: 'POST', body: '{}' });
      if (res?.ok) {
        notify?.('ThinkBook 本机 Companion (:8046) 与 Native Messaging Host 已自动部署并启动', 'success');
      } else {
        notify?.(`ThinkBook 自动部署返回异常: ${res?.stderr || res?.output || 'unknown'}`, 'warning');
      }
      await refreshBridges();
    } catch (e) {
      notify?.(`远程安装失败: ${e.message}`, 'error');
    } finally {
      setBootstrapping(false);
    }
  }

  async function runCmd(e) {
    e?.preventDefault();
    if (!cmdText.trim()) return;
    setRunningCmd(true);
    try {
      const res = await execLocalCommandSmart(cmdText.trim(), cmdCwd.trim() || '~', transport);
      setCmdResult(res);
    } catch (err) {
      setCmdResult({ ok: false, exit_code: -1, stderr: err.message, stdout: '', via: transport });
      notify?.(`本机命令执行失败: ${err.message}`, 'error');
    } finally {
      setRunningCmd(false);
    }
  }

  async function listDir(target = dirPath) {
    setLoadingFs(true);
    try {
      const res = await fsListSmart(target || '~', transport);
      setListing(res);
      if (res?.path) setDirPath(res.path);
    } catch (err) {
      notify?.(`读取本机目录失败: ${err.message}`, 'error');
    } finally {
      setLoadingFs(false);
    }
  }

  async function openFile(p) {
    setLoadingFs(true);
    try {
      const res = await fsReadSmart(p, transport);
      setFilePath(res.path || p);
      setFileContent(res.content || '');
      setFileSource(res.via || 'local');
    } catch (err) {
      notify?.(`读取文件失败: ${err.message}`, 'error');
    } finally {
      setLoadingFs(false);
    }
  }

  async function saveFile() {
    if (!filePath.trim()) return;
    setSavingFile(true);
    try {
      const res = await fsWriteSmart(filePath.trim(), fileContent, transport);
      notify?.(`已写入本机文件 ${res.path}（${res.bytes} bytes，via ${res.via}）`, 'success');
    } catch (err) {
      notify?.(`写入文件失败: ${err.message}`, 'error');
    } finally {
      setSavingFile(false);
    }
  }

  async function openViaNativePicker() {
    try {
      const picked = await pickLocalFileViaFsApi();
      setFilePath(picked.name);
      setFileContent(picked.content);
      setFileSource('chrome_fs_api');
      notify?.(`已通过 Chrome 原生 File System Access API 读取 ${picked.name}`, 'success');
    } catch (err) {
      if (err?.name !== 'AbortError') {
        notify?.(`打开本机文件失败: ${err.message}`, 'warning');
      }
    }
  }

  const extOk = Boolean(bridges?.extension?.ok);
  const compOk = Boolean(bridges?.companion?.ok);
  const dshOk = Boolean(bridges?.dsh?.thinkbook_reachable);
  const fsApiOk = Boolean(bridges?.fsAccessApi);

  return (
    <div className="rounded-xl border border-cyan-500/30 bg-[#0e1422] p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-100">
            <HardDrive className="h-4 w-4 text-emerald-400" />
            浏览器 ↔ 本机 4 重穿透底座（Chrome 扩展 · Native Messaging · Companion :8046 · DSH :8791）
          </h3>
          <p className="mt-1 text-[11px] text-slate-400">
            打破纯网页同源沙箱限制：直接从 Web UI 读取本机已登录 Chrome Cookie（含 HttpOnly）、读写本机文件与执行本机终端命令。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <a
            href="/api/bootstrap/browser-bridge-extension.zip"
            download="aigroupchat-browser-bridge.zip"
            className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/45 bg-cyan-500/15 px-2.5 py-1 text-[11px] font-medium text-cyan-200 hover:bg-cyan-500/25"
          >
            <Download className="h-3.5 w-3.5" /> 下载 Chrome 桥接扩展 (.zip)
          </a>
          <ActionBtn
            onClick={() => {
              const cmd = `curl -fsSL "${window.location.origin}/api/bootstrap/companion.sh" | bash`;
              navigator.clipboard?.writeText(cmd);
              notify?.('已复制本机 Companion + Native Host 一键安装命令', 'success');
            }}
          >
            复制安装命令
          </ActionBtn>
          <ActionBtn variant="success" loading={bootstrapping} onClick={bootstrapThinkBook}>
            <Plug className="h-3 w-3" /> 通过 DSH 自动部署到 ThinkBook
          </ActionBtn>
          <ActionBtn onClick={refreshBridges} loading={probing}>
            <RefreshCw className="h-3 w-3" /> 刷新探测
          </ActionBtn>
        </div>
      </div>

      {/* 4-channel status cards */}
      <div className="grid grid-cols-1 gap-2 text-[11px] md:grid-cols-4">
        <div className="rounded-lg border border-slate-800 bg-[#090d16] p-2.5">
          <div className="flex items-center justify-between">
            <span className="font-semibold text-slate-200">1. Chrome Bridge 扩展</span>
            <StatusBadge status={extOk ? 'active' : 'offline'} label={extOk ? '已挂载' : '未安装'} />
          </div>
          <div className="mt-1 text-[10px] text-slate-400">
            {extOk
              ? `ID: ${bridges.extension.extension_id?.slice(0, 14)}… · v${bridges.extension.version}（可直接读当前浏览器 HttpOnly Cookie）`
              : '加载扩展后可直接跨站读任意活动 Chrome 会话 Cookie，并经 Native Messaging 调本机命令'}
          </div>
        </div>

        <div className="rounded-lg border border-slate-800 bg-[#090d16] p-2.5">
          <div className="flex items-center justify-between">
            <span className="font-semibold text-slate-200">2. 本机 Companion (:8046)</span>
            <StatusBadge status={compOk ? 'active' : 'offline'} label={compOk ? 'ONLINE' : 'OFFLINE'} />
          </div>
          <div className="mt-1 text-[10px] text-slate-400">
            {compOk
              ? `${bridges.companion.hostname} · v${bridges.companion.companion_version || '3.0'} · Chrome Profile ${bridges.companion.chrome_profiles?.length || 0} 个`
              : '本机守护 HTTP + PNA 通道（支持直读磁盘 Chrome SQLite、弹窗隔离 Chrome、Shell/文件）'}
          </div>
        </div>

        <div className="rounded-lg border border-slate-800 bg-[#090d16] p-2.5">
          <div className="flex items-center justify-between">
            <span className="font-semibold text-slate-200">3. DSH Gateway (:8791)</span>
            <StatusBadge status={dshOk ? 'active' : 'offline'} label={dshOk ? 'ThinkBook 通' : '未连通'} />
          </div>
          <div className="mt-1 text-[10px] text-slate-400">
            {dshOk
              ? `经 Tailscale SSH 自动控制 ${bridges.dsh.hostname || 'ThinkBook'} · Profile ${bridges.dsh.chrome_profiles?.length || 0} 个`
              : '雷神服务端零 LLM 工具网关 target_host=thinkbook'}
          </div>
        </div>

        <div className="rounded-lg border border-slate-800 bg-[#090d16] p-2.5">
          <div className="flex items-center justify-between">
            <span className="font-semibold text-slate-200">4. File System Access API</span>
            <StatusBadge status={fsApiOk ? 'active' : 'offline'} label={fsApiOk ? '支持' : '不可用'} />
          </div>
          <div className="mt-1 text-[10px] text-slate-400">
            Chrome 原生 <span className="font-mono">showOpenFilePicker()</span>（零插件直选本机文件）
          </div>
        </div>
      </div>

      {/* Transport selector */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800/80 bg-[#090d16] px-3 py-2 text-[11px]">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-slate-400">本机执行通道:</span>
          {[
            ['auto', '自动优选 (扩展Native → :8046 → DSH)'],
            ['extension', 'Chrome 扩展 (Native Messaging)'],
            ['companion', '本机 Companion (:8046)'],
            ['dsh', '服务端 DSH (:8791 ThinkBook)'],
          ].map(([id, lbl]) => (
            <button
              key={id}
              type="button"
              onClick={() => setTransport(id)}
              className={`rounded border px-2 py-0.5 transition ${
                transport === id
                  ? 'border-emerald-500/55 bg-emerald-500/15 text-emerald-200'
                  : 'border-slate-800 text-slate-400 hover:text-slate-200'
              }`}
            >
              {lbl}
            </button>
          ))}
        </div>
        <span className="text-[10px] text-slate-500">所有操作仅向本地回环 / Tailscale 受信任源开放并写入审计日志</span>
      </div>

      {/* Workbench: Command runner + Local filesystem */}
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        {/* Local shell exec */}
        <form onSubmit={runCmd} className="rounded-lg border border-slate-800 bg-[#090d16] p-3 space-y-2 text-[11px]">
          <div className="flex items-center justify-between">
            <span className="flex items-center gap-1.5 font-semibold text-slate-200">
              <Terminal className="h-3.5 w-3.5 text-cyan-400" /> 本机命令执行（网页直驱本机 Shell）
            </span>
            {cmdResult?.via && (
              <span className="rounded border border-slate-700 bg-slate-800/70 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300">
                via {cmdResult.via} · rc={cmdResult.exit_code}
              </span>
            )}
          </div>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
            <input
              type="text"
              value={cmdCwd}
              onChange={(e) => setCmdCwd(e.target.value)}
              placeholder="工作目录 (如 ~)"
              className="rounded border border-slate-700 bg-[#0e1422] px-2 py-1 font-mono text-slate-200 focus:border-cyan-500 focus:outline-none"
            />
            <input
              type="text"
              value={cmdText}
              onChange={(e) => setCmdText(e.target.value)}
              placeholder="输入在本机执行的命令..."
              className="sm:col-span-2 rounded border border-slate-700 bg-[#0e1422] px-2 py-1 font-mono text-slate-100 focus:border-cyan-500 focus:outline-none"
            />
          </div>
          <div className="flex flex-wrap items-center justify-between gap-1.5">
            <div className="flex flex-wrap gap-1">
              {['hostname && uname -a', 'pgrep -af chrome | head -n 5', 'ls -la ~/.config/google-chrome/NativeMessagingHosts'].map((preset) => (
                <button
                  key={preset}
                  type="button"
                  onClick={() => setCmdText(preset)}
                  className="rounded border border-slate-800 bg-[#0e1422] px-1.5 py-0.5 font-mono text-[10px] text-slate-400 hover:text-slate-200"
                >
                  {preset.split(' ')[0]}
                </button>
              ))}
            </div>
            <ActionBtn type="submit" variant="primary" loading={runningCmd}>
              <Play className="h-3 w-3" /> 执行本机命令
            </ActionBtn>
          </div>
          <pre className="max-h-48 min-h-[92px] overflow-auto rounded border border-slate-800 bg-[#050810] p-2.5 font-mono text-[10px] leading-relaxed text-slate-200">
            {cmdResult
              ? `${cmdResult.stdout || ''}${cmdResult.stderr ? `\n[stderr]\n${cmdResult.stderr}` : ''}` || '(无输出)'
              : '点击「执行本机命令」验证网页直接控制 ThinkBook 终端...'}
          </pre>
        </form>

        {/* Local file browser & editor */}
        <div className="rounded-lg border border-slate-800 bg-[#090d16] p-3 space-y-2 text-[11px]">
          <div className="flex flex-wrap items-center justify-between gap-1.5">
            <span className="flex items-center gap-1.5 font-semibold text-slate-200">
              <FolderOpen className="h-3.5 w-3.5 text-amber-400" /> 本机文件读写（网页直访本机磁盘）
            </span>
            <div className="flex items-center gap-1">
              {fsApiOk && (
                <ActionBtn type="button" onClick={openViaNativePicker} title="使用 Chrome 原生 File System Access API 选文件">
                  <Upload className="h-3 w-3" /> 系统选文件
                </ActionBtn>
              )}
              <ActionBtn type="button" onClick={() => listDir(dirPath)} loading={loadingFs}>
                列出目录
              </ActionBtn>
            </div>
          </div>
          <div className="flex gap-1.5">
            <input
              type="text"
              value={dirPath}
              onChange={(e) => setDirPath(e.target.value)}
              placeholder="本机目录路径 (如 ~ 或 ~/Downloads)"
              className="flex-1 rounded border border-slate-700 bg-[#0e1422] px-2 py-1 font-mono text-slate-200 focus:border-cyan-500 focus:outline-none"
            />
            {listing?.parent && (
              <ActionBtn type="button" onClick={() => listDir(listing.parent)}>
                上级
              </ActionBtn>
            )}
          </div>
          {listing?.entries && (
            <div className="max-h-28 overflow-auto rounded border border-slate-800 bg-[#050810] p-1.5 font-mono text-[10px]">
              {listing.entries.slice(0, 60).map((ent) => (
                <button
                  key={ent.path}
                  type="button"
                  onClick={() => (ent.is_dir ? listDir(ent.path) : openFile(ent.path))}
                  className="flex w-full items-center justify-between rounded px-1.5 py-0.5 text-left hover:bg-slate-800/70"
                >
                  <span className={ent.is_dir ? 'text-amber-300' : 'text-slate-200'}>
                    {ent.is_dir ? `📁 ${ent.name}/` : `📄 ${ent.name}`}
                  </span>
                  {!ent.is_dir && <span className="text-slate-500">{ent.size} B</span>}
                </button>
              ))}
            </div>
          )}
          {filePath && (
            <div className="space-y-1.5">
              <div className="flex items-center justify-between gap-2">
                <span className="truncate font-mono text-[10px] text-cyan-300">
                  <FileText className="mr-1 inline h-3 w-3" /> {filePath} ({fileSource})
                </span>
                {fileSource !== 'chrome_fs_api' && (
                  <ActionBtn type="button" variant="success" loading={savingFile} onClick={saveFile}>
                    <Save className="h-3 w-3" /> 保存写回本机
                  </ActionBtn>
                )}
              </div>
              <textarea
                rows={4}
                value={fileContent}
                onChange={(e) => setFileContent(e.target.value)}
                className="w-full rounded border border-slate-700 bg-[#050810] p-2 font-mono text-[10px] text-slate-200 focus:border-cyan-500 focus:outline-none"
              />
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

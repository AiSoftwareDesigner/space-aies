import React, { useEffect, useMemo, useState } from 'react';
import { AlertCircle, Check, ChevronDown, ExternalLink, Filter, Loader2, Package, RefreshCw, Search, Settings2, ShoppingBag, Wrench } from 'lucide-react';
import { apiFetch } from '../api';
import { ActionBtn, StatusBadge } from './UiPrimitives';

const SOURCE_LABELS = {
  official_registry: '官方 Registry',
  awesome_community: '社区精选',
};

const STATUS_FILTERS = [
  { value: 'all', label: '全部' },
  { value: 'installable', label: '可一键安装' },
  { value: 'config', label: '需配置' },
  { value: 'unsupported', label: '暂不支持' },
  { value: 'installed', label: '已安装' },
];

export default function DshMarketplace({ notify, onInstalled }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [query, setQuery] = useState('');
  const [source, setSource] = useState('all');
  const [status, setStatus] = useState('all');
  const [installing, setInstalling] = useState('');
  const [expanded, setExpanded] = useState('');
  const [installedNames, setInstalledNames] = useState(() => new Set());

  async function load(force = false, silent = false) {
    if (!silent) setLoading(true);
    try {
      const [market, dsh] = await Promise.all([
        apiFetch(`/api/dsh/marketplace${force ? '?force=1' : ''}`),
        apiFetch('/api/dsh'),
      ]);
      setData(market);
      const names = new Set((dsh?.mcp_servers || []).map((s) => s.server));
      setInstalledNames(names);
    } catch (e) {
      notify(`读取插件市场失败: ${e.message}`, 'error');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { load(); }, []);

  const items = useMemo(() => {
    const q = query.trim().toLowerCase();
    let list = (data?.items || []);
    if (q) {
      list = list.filter((it) => [it.title, it.name, it.description, it.command_display]
        .some((v) => String(v || '').toLowerCase().includes(q)));
    }
    if (source !== 'all') list = list.filter((it) => it.source === source);
    if (status === 'installable') list = list.filter((it) => it.installable && !it.requires_config && !installedNames.has(it.install_body?.serverName));
    if (status === 'config') list = list.filter((it) => it.installable && it.requires_config);
    if (status === 'unsupported') list = list.filter((it) => !it.installable);
    if (status === 'installed') list = list.filter((it) => installedNames.has(it.install_body?.serverName));
    // installable first, then by name
    return [...list].sort((a, b) => {
      const ai = a.installable && !a.requires_config ? 0 : 1;
      const bi = b.installable && !b.requires_config ? 0 : 1;
      return ai - bi || String(a.name).localeCompare(String(b.name));
    });
  }, [data, query, source, status, installedNames]);

  const counts = useMemo(() => {
    const all = data?.items || [];
    return {
      all: all.length,
      installable: all.filter((it) => it.installable && !it.requires_config && !installedNames.has(it.install_body?.serverName)).length,
      config: all.filter((it) => it.installable && it.requires_config).length,
      unsupported: all.filter((it) => !it.installable).length,
      installed: all.filter((it) => installedNames.has(it.install_body?.serverName)).length,
    };
  }, [data, installedNames]);

  async function doInstall(item) {
    const body = item.install_body;
    if (!body) return;
    if (!window.confirm(`安装 ${item.title}？\n\n命令：${item.command_display}\n\n安装会重启 DSH 工具底座约 2–6 秒。`)) return;
    setInstalling(item.id);
    try {
      const res = await apiFetch('/api/dsh/mcp/install', { method: 'POST', body: JSON.stringify(body) });
      if (res?.verified) {
        notify(`已安装 ${body.serverName}（中断 ${res.downtime_sec}s）`, 'success');
        setInstalledNames((prev) => new Set(prev).add(body.serverName));
      } else {
        notify(`安装已写入但校验未通过，请到 DSH 面板查看`, 'warning');
      }
      onInstalled?.();
      await load(false, true);
    } catch (e) {
      notify(`安装失败: ${e.message}`, 'error');
    } finally {
      setInstalling('');
    }
  }

  return (
    <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-100"><ShoppingBag className="h-4 w-4 text-fuchsia-400" /> DSH 插件市场（MCP Registry + 社区）</h3>
        <div className="flex items-center gap-2">
          <StatusBadge status={data ? 'active' : 'offline'} label={data ? `${data.items?.length ?? 0} 个插件` : '未加载'} />
          <ActionBtn onClick={() => load(true)} loading={loading}><RefreshCw className="h-3 w-3" />刷新目录</ActionBtn>
        </div>
      </div>

      <p className="mt-2 text-[11px] leading-relaxed text-slate-500">
        数据源：官方 <span className="text-slate-300">MCP Registry</span> + 社区 <span className="text-slate-300">awesome-mcp-servers</span>。
        只有无需密钥的 <span className="font-mono text-emerald-300">npx stdio</span> 插件会标记为「可一键安装」；需要 API Key、uvx 或远程 HTTP 的插件仅展示并给出说明。
      </p>

      {data?.warnings?.length > 0 && (
        <div className="mt-2 flex items-start gap-1.5 rounded-lg border border-amber-500/30 bg-amber-500/5 px-2.5 py-2 text-[11px] text-amber-200">
          <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <div>{data.warnings.map((w, i) => <div key={i}>{w}</div>)}</div>
        </div>
      )}

      {/* filters */}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <label className="relative min-w-[200px] flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="搜索插件名称、描述、命令…" className="w-full rounded-lg border border-slate-700 bg-[#090d16] py-1.5 pl-8 pr-2.5 text-xs text-slate-100 outline-none focus:border-cyan-500/60" />
        </label>
        <label className="flex items-center gap-1 text-[11px] text-slate-500"><Filter className="h-3.5 w-3.5" />
          <select value={source} onChange={(e) => setSource(e.target.value)} className="rounded-lg border border-slate-700 bg-[#090d16] px-2 py-1.5 text-[11px] text-slate-200 outline-none">
            <option value="all">全部来源</option>
            <option value="official_registry">官方 Registry</option>
            <option value="awesome_community">社区精选</option>
          </select>
        </label>
        <div className="flex flex-wrap items-center gap-1">
          {STATUS_FILTERS.map((f) => (
            <button key={f.value} onClick={() => setStatus(f.value)} className={`rounded-lg border px-2 py-1.5 text-[11px] transition ${status === f.value ? 'border-cyan-500/50 bg-cyan-500/10 text-cyan-200' : 'border-slate-800 bg-[#090d16] text-slate-400 hover:border-slate-700'}`}>
              {f.label} <span className="opacity-60">{counts[f.value]}</span>
            </button>
          ))}
        </div>
      </div>

      {/* cards */}
      <div className="mt-3 grid grid-cols-1 gap-2 md:grid-cols-2 xl:grid-cols-3">
        {items.map((it) => {
          const isInstalled = installedNames.has(it.install_body?.serverName);
          const canClick = it.installable && !it.requires_config && !isInstalled && installing !== it.id;
          return (
            <div key={it.id} className={`rounded-lg border p-3 transition ${isInstalled ? 'border-emerald-500/30 bg-emerald-500/5' : 'border-slate-800 bg-[#090d16] hover:border-slate-700'}`}>
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="truncate text-xs font-semibold text-slate-100" title={it.title}>{it.title}</div>
                  <div className="mt-0.5 truncate font-mono text-[10px] text-slate-500" title={it.name}>{it.name}</div>
                </div>
                <Package className="h-4 w-4 shrink-0 text-fuchsia-400/70" />
              </div>
              <p className="mt-2 line-clamp-3 text-[11px] leading-relaxed text-slate-400" title={it.description}>{it.description || '（暂无描述）'}</p>
              <div className="mt-2 flex flex-wrap items-center gap-1.5">
                <span className={`rounded border px-1.5 py-0.5 text-[9px] ${it.source === 'official_registry' ? 'border-sky-500/40 bg-sky-500/10 text-sky-300' : 'border-violet-500/40 bg-violet-500/10 text-violet-300'}`}>{SOURCE_LABELS[it.source] || it.source}</span>
                {isInstalled ? (
                  <span className="rounded border border-emerald-500/40 bg-emerald-500/10 px-1.5 py-0.5 text-[9px] text-emerald-300">已安装</span>
                ) : it.installable ? (
                  <span className={`rounded border px-1.5 py-0.5 text-[9px] ${it.requires_config ? 'border-amber-500/40 bg-amber-500/10 text-amber-300' : 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300'}`}>{it.requires_config ? '需配置' : '可一键'}</span>
                ) : (
                  <span className="rounded border border-slate-700 bg-slate-800/50 px-1.5 py-0.5 text-[9px] text-slate-400">仅展示</span>
                )}
              </div>
              <div className="mt-2 flex items-center gap-1">
                <code className="min-w-0 flex-1 truncate rounded bg-black/30 px-1.5 py-1 font-mono text-[10px] text-cyan-300" title={it.command_display}>{it.command_display || '—'}</code>
                <button onClick={() => setExpanded(expanded === it.id ? '' : it.id)} className="rounded p-1 text-slate-500 hover:text-slate-200" title="详情"><ChevronDown className={`h-3.5 w-3.5 transition ${expanded === it.id ? 'rotate-180' : ''}`} /></button>
              </div>
              {expanded === it.id && (
                <div className="mt-2 space-y-1.5 border-t border-slate-800 pt-2 text-[10px]">
                  {it.reason && <div className="flex items-start gap-1 text-amber-200/80"><AlertCircle className="mt-0.5 h-3 w-3 shrink-0" />{it.reason}</div>}
                  {it.repo && <a href={it.repo} target="_blank" rel="noreferrer" className="flex items-center gap-1 text-sky-300 hover:underline"><ExternalLink className="h-3 w-3" />GitHub 仓库</a>}
                  {it.website && <a href={it.website} target="_blank" rel="noreferrer" className="flex items-center gap-1 text-sky-300 hover:underline"><ExternalLink className="h-3 w-3" />项目官网</a>}
                  <div className="font-mono text-slate-500">serverName: {it.install_body?.serverName || '-'}</div>
                </div>
              )}
              <div className="mt-2 flex items-center justify-between gap-2">
                <span className="text-[9px] text-slate-600">{SOURCE_LABELS[it.source] || it.source}</span>
                <ActionBtn variant="primary" disabled={!canClick} loading={installing === it.id} onClick={() => doInstall(it)}>
                  {isInstalled ? <><Check className="h-3 w-3" />已安装</> : it.requires_config ? <><Settings2 className="h-3 w-3" />需配置</> : it.installable ? <><Wrench className="h-3 w-3" />一键安装</> : <><Settings2 className="h-3 w-3" />仅展示</>}
                </ActionBtn>
              </div>
            </div>
          );
        })}
        {loading && !data && <div className="col-span-full flex items-center justify-center gap-2 py-10 text-xs text-slate-500"><Loader2 className="h-4 w-4 animate-spin" />正在从官方和社区源加载插件…</div>}
        {!loading && data && items.length === 0 && <div className="col-span-full py-10 text-center text-xs text-slate-500">没有符合条件的插件</div>}
      </div>
    </div>
  );
}

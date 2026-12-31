import React, { useEffect, useState } from 'react';
import { ArrowUpDown, Book, Cpu, Globe, Link2, Plus, RefreshCw, Search, Terminal, Unlink } from 'lucide-react';
import {
  apiFetch,
  classifyChannelClient,
  fmtTs,
  groupBindingEntries,
  MCP_CHANNEL_PREFIX_PRESETS,
  MCP_CLIENT_META,
  sortBindingEntries,
} from '../api';
import { ActionBtn, StatusBadge } from './UiPrimitives';
import GatewayGraph from './GatewayGraph';
import DshBasePanel from './DshBasePanel';

export function BridgesTab({ bridges: bridgesProp, overviewError = '', loadingOverview = false, pools, onRefresh, notify }) {
  const [sortMode, setSortMode] = useState({ chatgpt: 'group', gemini: 'group', deepseek: 'group', google: 'group' });
  const [bindForm, setBindForm] = useState({ provider: '', channel: '', account: '', conv_url: '', isRebind: false });
  const [savingBind, setSavingBind] = useState(false);
  const [localBridges, setLocalBridges] = useState(null);
  const [localLoading, setLocalLoading] = useState(false);
  const [localError, setLocalError] = useState('');

  const fetchBridges = async (force = false) => {
    setLocalLoading(true);
    try {
      const qs = force ? '?force=1' : '';
      const data = await apiFetch(`/api/bridges${qs}`, { timeoutMs: 30000 });
      setLocalBridges(data);
      setLocalError('');
    } catch (err) {
      setLocalError(err?.message || '加载失败');
    } finally {
      setLocalLoading(false);
    }
  };

  useEffect(() => {
    if (!bridgesProp && !localBridges && !localLoading) {
      fetchBridges(false);
    }
  }, [bridgesProp]); // eslint-disable-line react-hooks/exhaustive-deps

  const bridges = bridgesProp || localBridges;
  const effError = localError || overviewError;
  const effLoading = localLoading || loadingOverview;
  const handleRefresh = () => {
    fetchBridges(true);
    onRefresh?.();
  };

  if (!bridges) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-[#0e1422] p-4 text-xs">
        <span className={effError ? 'text-rose-300' : 'text-slate-300'}>
          {effError ? `MCP 与 DSH 底座加载失败: ${effError}` : '正在按需加载 MCP 与 DSH 底座状态...'}
        </span>
        <ActionBtn variant="primary" loading={effLoading} onClick={handleRefresh}>刷新</ActionBtn>
      </div>
    );
  }
  const {
    chatgpt_mcp: cg,
    gemini_mcp: gm,
    deepseek_mcp: ds,
    google_mcp: gg,
    dsh_tools: dshT,
    dsh_gateway: dshG,
    wb_gateway: wb,
    preview_servers: previews,
  } = bridges;

  function openBindForm(provider, data, ch = '', acct = '', convUrl = '', isRebind = false) {
    const opts = data?.accounts || [];
    const defaultAcct = acct || (opts.find((a) => a.status === 'ok')?.name || opts[0]?.name || '');
    setBindForm({ provider, channel: ch, account: defaultAcct, conv_url: convUrl || '', isRebind });
  }

  async function submitBind(e) {
    e.preventDefault();
    const { provider, channel, account, conv_url, isRebind } = bindForm;
    if (!provider || !channel.trim() || !account.trim()) {
      notify('请填写频道名并选择目标账号', 'error');
      return;
    }
    setSavingBind(true);
    try {
      await apiFetch(`/api/bridges/${provider}/bind`, {
        method: 'POST',
        body: JSON.stringify({ channel: channel.trim(), account: account.trim(), conv_url: conv_url.trim() }),
      });
      notify(`${isRebind ? '已换绑' : '已新增绑定'} ${provider}: ${channel.trim()} → ${account.trim()}`, 'success');
      setBindForm({ provider: '', channel: '', account: '', conv_url: '', isRebind: false });
      fetchBridges(true);
      onRefresh?.();
    } catch (err) {
      notify(`保存绑定失败: ${err.message}`, 'error');
    } finally {
      setSavingBind(false);
    }
  }

  async function unbind(provider, channel) {
    try {
      await apiFetch(`/api/bridges/${provider}/unbind`, { method: 'POST', body: JSON.stringify({ channel }) });
      notify(`已解除 ${provider} 通道 ${channel} 绑定`, 'success');
      fetchBridges(true);
      onRefresh?.();
    } catch (e) {
      notify(`解绑失败: ${e.message}`, 'error');
    }
  }

  const mcpSummary = dshT?.health?.mcp_servers || {};

  return (
    <div className="space-y-5">
      <GatewayGraph bridges={bridges} pools={pools} />

      {/* DSH Tool Runtime + Gateway + WorkBuddy Gateway */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4">
          <div className="flex items-center justify-between">
            <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-100"><Cpu className="h-4 w-4 text-cyan-400" /> DSH Zero-LLM 工具底座 (:8792)</h3>
            <StatusBadge status={dshT?.online ? 'active' : 'offline'} label={dshT?.online ? 'ONLINE' : 'DOWN'} />
          </div>
          <p className="mt-2 text-xs text-slate-400">
            总工具数: <span className="font-semibold text-slate-100">{dshT?.health?.tools_count ?? '-'}</span> · 内置{' '}
            {dshT?.health?.builtin_count ?? '-'} · dsh {dshT?.health?.dsh_pkg || '-'}
          </p>
          <div className="mt-3 flex flex-wrap gap-1.5">
            {Object.entries(mcpSummary).map(([k, cnt]) => (
              <span key={k} className="rounded border border-slate-700 bg-[#090d16] px-2 py-0.5 text-[11px] text-slate-300 tabular-nums">
                {k}: {cnt}
              </span>
            ))}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4">
          <div className="flex items-center justify-between">
            <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-100"><Terminal className="h-4 w-4 text-emerald-400" /> DSH Gateway & Preview</h3>
            <StatusBadge status={dshG?.online ? 'active' : 'offline'} label={dshG?.online ? ':8791 OK' : 'DOWN'} />
          </div>
          <div className="mt-3 space-y-2 text-xs text-slate-300">
            {(previews || []).map((pv) => (
              <div key={pv.port} className="flex items-center justify-between rounded-lg border border-slate-800 bg-[#090d16] px-3 py-2">
                <span>{pv.name} (:{pv.port})</span>
                <span className="font-mono text-[11px] text-slate-400">{pv.root}</span>
              </div>
            ))}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4">
          <div className="flex items-center justify-between">
            <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-100"><Globe className="h-4 w-4 text-indigo-400" /> WorkBuddy Gateway (:8046)</h3>
            <StatusBadge status={wb?.online ? 'active' : 'offline'} label={wb?.online ? 'ONLINE' : 'DOWN'} />
          </div>
          <p className="mt-2 text-xs text-slate-400">默认模型: {wb?.status?.default_model || '-'} · 兜底: {wb?.status?.fallback_model || '-'}</p>
          {wb?.status?.tunnel_url && (
            <p className="mt-2 break-all rounded border border-slate-800 bg-[#090d16] px-2.5 py-1.5 font-mono text-[11px] text-cyan-300">
              {wb.status.tunnel_url}
            </p>
          )}
        </div>
      </div>

      <DshBasePanel notify={notify} onRefresh={onRefresh} />

      {/* 4 Web MCP Channel Bridges (standalone, no Slack dependency) */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        {[
          { key: 'chatgpt', title: 'ChatGPT Web MCP Bridge (:8795)', hint: '如 agy-mcp-7 / cursor-mcp-1 / codex-mcp-1', data: cg },
          { key: 'gemini', title: 'Gemini Web MCP Bridge (:8796)', hint: '如 agy-mcp-7 / cursor-mcp-1 / wb-mcp-1', data: gm },
          { key: 'deepseek', title: 'DeepSeek Web MCP Bridge (:8797)', hint: '如 agy-mcp-1 / cursor-mcp-1 / webui-mcp-acct1', data: ds },
          { key: 'google', title: 'Google AI Mode MCP Bridge (:8798)', hint: '如 agy-mcp-1 / webui-mcp-acct1', data: gg },
        ].map(({ key, title, hint, data }) => {
          const h = data?.health || {};
          const binds = data?.bindings || {};
          const cds = data?.cooldowns || {};
          const reserved = (h.reserved_for_slack || []).filter(Boolean);
          return (
            <div key={key} className="rounded-xl border border-slate-800 bg-[#0e1422] p-4 space-y-3">
              <div className="flex items-center justify-between">
                <div>
                  <h3 className="text-sm font-semibold text-slate-100">{title}</h3>
                  <p className="text-xs text-slate-400 tabular-nums">
                    可用账号 {h.available_accounts_count ?? '-'} · {reserved.length ? `保留 ${reserved.join(', ')}` : '独立 MCP 池'} · 会话 {data?.sessions_count || 0}
                  </p>
                </div>
                <StatusBadge status={data?.online ? 'active' : 'offline'} label={data?.online ? 'ONLINE' : 'DOWN'} />
              </div>

              {h.available_accounts?.length > 0 && (
                <div className="text-xs text-emerald-300">
                  空闲可用: {h.available_accounts.join(', ')}
                </div>
              )}
              {Object.keys(cds).length > 0 && (
                <div className="text-xs text-amber-300">
                  MCP 冷却中: {Object.entries(cds).map(([a, c]) => `${a}(${c.state || 'cooldown'})`).join(' · ')}
                </div>
              )}

              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/80 pt-2.5">
                <div className="flex flex-wrap items-center gap-1">
                  <span className="inline-flex items-center gap-1 text-[11px] text-slate-500">
                    <ArrowUpDown className="h-3 w-3" /> 排序:
                  </span>
                  {[
                    ['group', '分组自然序'],
                    ['account', '按账号'],
                    ['updated', '按活跃时间'],
                  ].map(([mode, lbl]) => (
                    <button
                      key={mode}
                      type="button"
                      onClick={() => setSortMode((p) => ({ ...p, [key]: mode }))}
                      className={`rounded-md border px-2 py-0.5 text-[11px] ${
                        (sortMode[key] || 'group') === mode
                          ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-200'
                          : 'border-slate-800 text-slate-400 hover:text-slate-200'
                      }`}
                    >
                      {lbl}
                    </button>
                  ))}
                </div>
                <ActionBtn variant="primary" onClick={() => openBindForm(key, data, '', '', '', false)}>
                  <Plus className="h-3 w-3" /> 新增绑定
                </ActionBtn>
              </div>

              {bindForm.provider === key && (
                <form onSubmit={submitBind} className="space-y-2 rounded-lg border border-cyan-500/30 bg-[#090d16] p-3 text-xs">
                  {!bindForm.isRebind && (
                    <div className="flex flex-wrap items-center gap-1 text-[10px]">
                      <span className="text-slate-500">前缀:</span>
                      {MCP_CHANNEL_PREFIX_PRESETS.map((p) => (
                        <button
                          key={p.id}
                          type="button"
                          onClick={() => setBindForm((prev) => ({
                            ...prev,
                            channel: `${p.prefix}${prev.channel.replace(/^(?:agy|cursor|codex|wb|vscode|webui)-mcp-/, '') || '1'}`,
                          }))}
                          className={`rounded border px-1.5 py-0.2 ${MCP_CLIENT_META[p.id]?.badgeCls || 'border-slate-700 text-slate-300'}`}
                        >
                          {p.label}
                        </button>
                      ))}
                    </div>
                  )}
                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                    <input
                      type="text"
                      value={bindForm.channel}
                      disabled={bindForm.isRebind}
                      onChange={(e) => setBindForm((p) => ({ ...p, channel: e.target.value }))}
                      placeholder={`频道名 (${hint})`}
                      className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 disabled:opacity-60 focus:border-cyan-500 focus:outline-none"
                    />
                    <select
                      value={bindForm.account}
                      onChange={(e) => setBindForm((p) => ({ ...p, account: e.target.value }))}
                      className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 focus:border-cyan-500 focus:outline-none"
                    >
                      {(data?.accounts || []).map((a) => (
                        <option key={a.name} value={a.name}>
                          {a.name} ({a.status}{a.email && a.email !== '-' ? ` · ${a.email}` : ''})
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <input
                      type="text"
                      value={bindForm.conv_url}
                      onChange={(e) => setBindForm((p) => ({ ...p, conv_url: e.target.value }))}
                      placeholder="可选 conv_url (https://...)"
                      className="min-w-0 flex-1 rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 focus:border-cyan-500 focus:outline-none"
                    />
                    <ActionBtn type="submit" variant="primary" loading={savingBind}>
                      <Link2 className="h-3 w-3" /> {bindForm.isRebind ? '确认换绑' : '保存绑定'}
                    </ActionBtn>
                    <ActionBtn type="button" onClick={() => setBindForm({ provider: '', channel: '', account: '', conv_url: '', isRebind: false })}>
                      取消
                    </ActionBtn>
                  </div>
                </form>
              )}

              <div className="space-y-2">
                {((sortMode[key] || 'group') === 'group'
                  ? groupBindingEntries(binds, 'group').map(({ meta, entries }) => (
                    <div key={meta.id} className="space-y-1">
                      <div className="flex items-center gap-1.5 text-[10px]">
                        <span className={`rounded border px-1.5 py-0.2 font-medium ${meta.badgeCls}`}>{meta.label}</span>
                        <span className="text-slate-500">({entries.length})</span>
                      </div>
                      {entries.map(([ch, info, cmeta]) => {
                        const email = info.account_email || (data?.accounts || []).find((a) => a.name === info.account && a.email && a.email !== '-')?.email || '';
                        return (
                          <div key={ch} className="flex items-center justify-between gap-2 rounded-lg border border-slate-800 bg-[#090d16] px-3 py-2 text-xs">
                            <div className="min-w-0">
                              <div className="flex flex-wrap items-center gap-1.5 font-medium text-slate-200">
                                {cmeta.is_legacy && (
                                  <span className="rounded border border-slate-700 bg-slate-800 px-1 py-0.2 text-[9px] text-slate-400">旧名</span>
                                )}
                                <span className="font-mono">{ch}</span> → <span className="text-cyan-300">{info.account}</span>
                                {email && <span className="text-[11px] font-normal text-slate-400">({email})</span>}
                              </div>
                              {(cmeta.room_title || cmeta.room_id) && (
                                <div className="truncate text-[10px] text-indigo-300">群: {cmeta.room_title || cmeta.room_id}</div>
                              )}
                              <div className="truncate font-mono text-[10px] text-slate-500">{info.conv_url || fmtTs(info.updated_at)}</div>
                            </div>
                            <div className="flex shrink-0 items-center gap-1">
                              <ActionBtn onClick={() => openBindForm(key, data, ch, info.account, info.conv_url || '', true)}>
                                <Link2 className="h-3 w-3" /> 换绑
                              </ActionBtn>
                              <ActionBtn variant="warning" onClick={() => unbind(key, ch)}>
                                <Unlink className="h-3 w-3" /> 解绑
                              </ActionBtn>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  ))
                  : sortBindingEntries(binds, sortMode[key] || 'group').map(([ch, info]) => {
                    const cmeta = classifyChannelClient(ch, info);
                    const email = info.account_email || (data?.accounts || []).find((a) => a.name === info.account && a.email && a.email !== '-')?.email || '';
                    return (
                      <div key={ch} className="flex items-center justify-between gap-2 rounded-lg border border-slate-800 bg-[#090d16] px-3 py-2 text-xs">
                        <div className="min-w-0">
                          <div className="flex flex-wrap items-center gap-1.5 font-medium text-slate-200">
                            <span className={`rounded border px-1.5 py-0.2 text-[10px] ${cmeta.badgeCls}`}>{cmeta.label}</span>
                            <span className="font-mono">{ch}</span> → <span className="text-cyan-300">{info.account}</span>
                            {email && <span className="text-[11px] font-normal text-slate-400">({email})</span>}
                          </div>
                          {(cmeta.room_title || cmeta.room_id) && (
                            <div className="truncate text-[10px] text-indigo-300">群: {cmeta.room_title || cmeta.room_id}</div>
                          )}
                          <div className="truncate font-mono text-[10px] text-slate-500">{info.conv_url || fmtTs(info.updated_at)}</div>
                        </div>
                        <div className="flex shrink-0 items-center gap-1">
                          <ActionBtn onClick={() => openBindForm(key, data, ch, info.account, info.conv_url || '', true)}>
                            <Link2 className="h-3 w-3" /> 换绑
                          </ActionBtn>
                          <ActionBtn variant="warning" onClick={() => unbind(key, ch)}>
                            <Unlink className="h-3 w-3" /> 解绑
                          </ActionBtn>
                        </div>
                      </div>
                    );
                  }))}
                {Object.keys(binds).length === 0 && <p className="text-xs text-slate-500">暂无频道占用记录</p>}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function RulesLogsTab({ notify }) {
  const [sub, setSub] = useState('logs');
  const [docs, setDocs] = useState([]);
  const [selectedDoc, setSelectedDoc] = useState('SYSTEM_ARCHITECTURE');
  const [docContent, setDocContent] = useState('');

  const [logSource, setLogSource] = useState('unit:aigroupchat-agy.service');
  const [availableSources, setAvailableSources] = useState({ units: [], files: [] });
  const [logLinesCount, setLogLinesCount] = useState(150);
  const [logQuery, setLogQuery] = useState('');
  const [logLines, setLogLines] = useState([]);
  const [loadingLogs, setLoadingLogs] = useState(false);

  async function fetchDoc(docId) {
    setSelectedDoc(docId);
    try {
      const idx = await apiFetch('/api/rules');
      setDocs(idx.docs || []);
      const res = await apiFetch(`/api/rules?doc=${encodeURIComponent(docId)}`);
      setDocContent(res.content || '');
    } catch (e) {
      notify(`读取规则文件失败: ${e.message}`, 'error');
    }
  }

  async function fetchLogs(src = logSource, q = logQuery, cnt = logLinesCount) {
    setLoadingLogs(true);
    try {
      const res = await apiFetch(`/api/logs?source=${encodeURIComponent(src)}&lines=${cnt}&q=${encodeURIComponent(q)}`);
      setLogLines(res.lines || []);
      if (res.sources) setAvailableSources(res.sources);
    } catch (e) {
      notify(`读取日志失败: ${e.message}`, 'error');
    } finally {
      setLoadingLogs(false);
    }
  }

  useEffect(() => {
    fetchLogs();
    fetchDoc('SYSTEM_ARCHITECTURE');
  }, []);

  return (
    <div className="space-y-4">
      <div className="flex gap-2">
        <button
          onClick={() => setSub('logs')}
          className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium ${
            sub === 'logs' ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-200' : 'border-slate-800 bg-[#0e1422] text-slate-400'
          }`}
        >
          <Terminal className="h-3.5 w-3.5" /> 服务与适配器日志
        </button>
        <button
          onClick={() => setSub('rules')}
          className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium ${
            sub === 'rules' ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-200' : 'border-slate-800 bg-[#0e1422] text-slate-400'
          }`}
        >
          <Book className="h-3.5 w-3.5" /> 团队规则与架构文档
        </button>
      </div>

      {sub === 'logs' ? (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-800 bg-[#0e1422] p-3">
            <select
              value={logSource}
              onChange={(e) => {
                setLogSource(e.target.value);
                fetchLogs(e.target.value, logQuery, logLinesCount);
              }}
              className="rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-xs text-slate-100"
            >
              <optgroup label="Systemd Units">
                {availableSources.units.map((u) => <option key={u} value={`unit:${u}`}>unit: {u}</option>)}
              </optgroup>
              <optgroup label="Log Files">
                {availableSources.files.map((f) => <option key={f} value={`file:${f}`}>file: {f}</option>)}
              </optgroup>
            </select>
            <select
              value={logLinesCount}
              onChange={(e) => {
                const n = Number(e.target.value);
                setLogLinesCount(n);
                fetchLogs(logSource, logQuery, n);
              }}
              className="rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-xs text-slate-100"
            >
              {[50, 150, 300, 500].map((n) => <option key={n} value={n}>最近 {n} 行</option>)}
            </select>
            <div className="relative flex-1 min-w-44">
              <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
              <input
                type="text"
                placeholder="关键字过滤 (如 error / 429 / socket)..."
                value={logQuery}
                onChange={(e) => setLogQuery(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && fetchLogs(logSource, logQuery, logLinesCount)}
                className="w-full rounded-lg border border-slate-700 bg-[#090d16] py-1.5 pl-8 pr-3 text-xs text-slate-100"
              />
            </div>
            <ActionBtn variant="primary" loading={loadingLogs} onClick={() => fetchLogs(logSource, logQuery, logLinesCount)}>
              <RefreshCw className="h-3.5 w-3.5" /> 刷新日志
            </ActionBtn>
          </div>
          <pre className="max-h-[65vh] overflow-auto whitespace-pre-wrap break-all rounded-xl border border-slate-800 bg-[#070a12] p-4 font-mono text-[11px] leading-relaxed text-slate-300">
            {logLines.length ? logLines.join('\n') : '暂无匹配日志'}
          </pre>
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-4">
          <div className="space-y-1.5 rounded-xl border border-slate-800 bg-[#0e1422] p-3">
            {docs.map((d) => (
              <button
                key={d.id}
                onClick={() => fetchDoc(d.id)}
                className={`flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-xs transition ${
                  selectedDoc === d.id ? 'bg-cyan-500/15 text-cyan-200' : 'text-slate-300 hover:bg-slate-800/50'
                }`}
              >
                <span className="truncate font-medium">{d.id}</span>
                <span className="text-[10px] text-slate-500">{d.size_kb}K</span>
              </button>
            ))}
          </div>
          <pre className="lg:col-span-3 max-h-[70vh] overflow-auto whitespace-pre-wrap break-words rounded-xl border border-slate-800 bg-[#070a12] p-4 font-mono text-xs leading-relaxed text-slate-200">
            {docContent}
          </pre>
        </div>
      )}
    </div>
  );
}
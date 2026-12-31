import React, { useEffect, useMemo, useState } from 'react';
import {
  Activity, AlertTriangle, ArrowRight, Check, CheckCircle2, CheckSquare, ChevronDown, ChevronRight, Coins, Copy, Cpu, Database, Globe, Laptop, Layers, Lock, Monitor, Pencil, Plug, Plus, Power, RefreshCw, RotateCcw, Search, Server, ShieldCheck, SlidersHorizontal, Sparkles, Square, Terminal, Trash2, X,
} from 'lucide-react';
import { apiFetch } from '../api';
import { callCompanion } from '../localBridge';
import { ActionBtn, StatusBadge } from './UiPrimitives';

const PRO_MODEL_SET = new Set([
  'gpt-6.3-astra', 'gpt-6.2-astra', 'gpt-6-astra', 'gpt-6.2-sol', 'gpt-6.1-sol', 'gpt-6-sol',
  'gpt-6.1-terra', 'gpt-6-luna', 'gpt-5.6-sol', 'gpt-5.6-terra', 'gpt-5.6-luna',
  'grok-4.7', 'gemini-3.8-flash', 'gemini-4-hydrogen', 'gemini-4-argon',
  'gemini-4-carbon', 'gemini-4-neon', 'gemini-helium',
  'kimi-k3.1-pro', 'kimi-k3.1-pro-highspeed',
]);

const FREE_POOL_META = {
  onemin: { label: '1min.AI 池 (:8048)', shortLabel: '1min.AI', defaultModel: 'gemini-4-carbon', cls: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200' },
  aistudio: { label: 'AI Studio 池 (:8048)', shortLabel: 'AI Studio', defaultModel: 'gemini-2.5-flash', cls: 'border-sky-500/40 bg-sky-500/15 text-sky-200' },
  apinex: { label: 'APInex 池 (:8048)', shortLabel: 'APInex', defaultModel: 'free/gemini-4-hydrogen', cls: 'border-indigo-500/40 bg-indigo-500/15 text-indigo-200' },
  zemith: { label: 'Zemith 池 (:8048)', shortLabel: 'Zemith', defaultModel: 'gemini-4-hydrogen', cls: 'border-teal-500/40 bg-teal-500/15 text-teal-200' },
  parallax: { label: 'Parallax 池 (:8048)', shortLabel: 'Parallax', defaultModel: 'claude-sonnet-5.5', cls: 'border-violet-500/40 bg-violet-500/15 text-violet-200' },
  overchat: { label: 'Overchat 池 (:8048)', shortLabel: 'Overchat', defaultModel: 'gemini-3.8-flash', cls: 'border-amber-500/40 bg-amber-500/15 text-amber-200' },
};
const FREE_POOL_KEYS = Object.keys(FREE_POOL_META);

const TIER_META = {
  codex_pool: {
    badge: '⚡ Codex 独立池 (:8047)',
    cls: 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200',
    shortNote: '不受 WorkBuddy 11158 限制',
  },
  free_pool: {
    badge: '🆓 多平台免费池 (:8048)',
    cls: 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200',
    shortNote: '固化 Gmail 独立 Clash IP 免费额度',
  },
  free_0cr: {
    badge: '🟢 Free · 0积分直通',
    cls: 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200',
    shortNote: '余额=0 实测 200 OK',
  },
  free_zero_rate: {
    badge: '🩵 x0.00倍率 · 需积分>0',
    cls: 'border-teal-500/45 bg-teal-500/15 text-teal-200',
    shortNote: '不扣分但0分号报14018',
  },
  unavailable: {
    badge: '⚠️ 上游异常 (11102)',
    cls: 'border-amber-500/45 bg-amber-500/15 text-amber-200',
    shortNote: '实测服务未注册/不可用',
  },
  pro_required: {
    badge: '🟣 需正式 Pro / 更高级付费',
    cls: 'border-purple-500/45 bg-purple-500/15 text-purple-200',
    shortNote: 'Free与Trial均实测 11158 拒接',
  },
};

function resolveRouteTier(r) {
  if (r.pool === 'codex') {
    return { tier: 'codex_pool', ...TIER_META.codex_pool };
  }
  if (FREE_POOL_META[r.pool]) {
    return {
      tier: 'free_pool',
      badge: `🆓 ${FREE_POOL_META[r.pool].label}`,
      cls: FREE_POOL_META[r.pool].cls,
      shortNote: r.access_label || TIER_META.free_pool.shortNote,
    };
  }
  const up = String(r.upstream_model || '');
  const tier = r.access_tier || (
    up === 'hy4flash-free' ? 'free_0cr'
      : up === 'deepseek-v4.1-flash' ? 'free_zero_rate'
        : up === 'quick-answer' ? 'unavailable'
          : (r.requires_pro || PRO_MODEL_SET.has(up)) ? 'pro_required' : 'credits'
  );
  if (TIER_META[tier]) {
    return { tier, ...TIER_META[tier] };
  }
  return {
    tier: 'credits',
    badge: `🔵 积分可用 (${r.credits || 'credits'})`,
    cls: 'border-sky-500/40 bg-sky-500/15 text-sky-200',
    shortNote: 'Free/Trial 有积分即 200 OK',
  };
}

function rowIdOf(r) {
  return `${r.route_kind || 'builtin'}:${r.route_key || r.client_model}`;
}

function fmtTs(ts) {
  if (!ts) return '从未调用';
  const d = new Date(Number(ts) * 1000);
  if (Number.isNaN(d.getTime())) return '-';
  const pad = (n) => String(n).padStart(2, '0');
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function fmtDur(sec) {
  const s = Math.max(0, Number(sec || 0));
  if (s >= 86400) return `${Math.floor(s / 86400)}天${Math.floor((s % 86400) / 3600)}时`;
  if (s >= 3600) return `${Math.floor(s / 3600)}时${Math.floor((s % 3600) / 60)}分`;
  if (s >= 60) return `${Math.floor(s / 60)}分`;
  return `${Math.round(s)}秒`;
}

function fmtTokens(n) {
  const v = Number(n || 0);
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(2)}M`;
  if (v >= 1000) return `${(v / 1000).toFixed(1)}k`;
  return String(v);
}

function fmtWindowLabel(sec) {
  const s = Number(sec || 0);
  if (!s) return '配额窗口';
  if (s >= 20 * 86400) return `${Math.round(s / 86400)}天窗口`;
  if (s >= 86400) return `${Math.round(s / 86400)}日窗口`;
  if (s >= 3600) return `${Math.round(s / 3600)}小时窗口`;
  return `${Math.round(s / 60)}分钟窗口`;
}

function CollapsibleMenu({ open, onToggle, icon: Icon, iconCls = 'text-cyan-400', title, subtitle, badges = [], children }) {
  return (
    <div className="rounded-xl border border-slate-800 bg-[#0e1422] overflow-hidden">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={open}
        className="w-full px-4 py-3 flex flex-wrap items-center justify-between gap-2 text-left hover:bg-[#131b2e] transition"
      >
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          <span className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded border border-slate-700 bg-[#090d16] text-cyan-300">
            {open ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
          </span>
          {Icon && <Icon className={`h-4 w-4 shrink-0 ${iconCls}`} />}
          <span className="text-sm font-semibold text-slate-100">{title}</span>
          {badges.filter(Boolean).map((b) => (
            <span
              key={b.text}
              className={`rounded border px-2 py-0.5 text-[11px] font-mono tabular-nums ${b.cls || 'border-slate-700 bg-[#090d16] text-slate-300'}`}
            >
              {b.text}
            </span>
          ))}
          {subtitle && <span className="text-xs text-slate-400 hidden sm:inline">{subtitle}</span>}
        </div>
        <span className="shrink-0 text-xs font-medium text-cyan-300">
          {open ? '点击收起' : '点击展开'}
        </span>
      </button>
      {open && (
        <div className="border-t border-slate-800 bg-[#0a0f1a] p-4 space-y-3">
          {children}
        </div>
      )}
    </div>
  );
}

function EntryCard({ title, titleCls = 'text-slate-200', badge, value, copyLabel, copyValue, foot, onCopy, accentCls = 'border-slate-800 bg-[#090d16]' }) {
  return (
    <div className={`rounded-lg border p-3 space-y-1.5 min-w-0 ${accentCls}`}>
      <div className="flex items-center justify-between gap-2">
        <span className={`font-semibold text-xs ${titleCls}`}>{title}</span>
        <div className="flex items-center gap-1.5 shrink-0">
          {badge && (
            <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">{badge}</span>
          )}
          {copyValue && (
            <button
              type="button"
              onClick={() => onCopy(copyValue, copyLabel || title)}
              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-200 hover:border-cyan-500/50"
            >
              <Copy className="h-3 w-3" /> 复制
            </button>
          )}
        </div>
      </div>
      <div className="font-mono text-xs text-slate-200 break-all">{value}</div>
      {foot && <div className="pt-1 border-t border-slate-800/80 text-[11px] text-slate-400">{foot}</div>}
    </div>
  );
}

/**
 * Paired pool selector + editable upstream model input with real model preset dropdown.
 */
function TargetPoolModelEditor({ pool, upstreamModel, upstreamCatalog, onChangePool, onChangeUpstream, labeled = false }) {
  const options = Array.isArray(upstreamCatalog?.[pool]) ? upstreamCatalog[pool] : [];
  const selectVal = options.some((o) => o.id === upstreamModel) ? upstreamModel : '';

  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {labeled && <span className="text-[11px] text-slate-400">目标账号池:</span>}
      <select
        value={pool}
        onChange={(e) => {
          const nextPool = e.target.value;
          const nextOpts = Array.isArray(upstreamCatalog?.[nextPool]) ? upstreamCatalog[nextPool] : [];
          const nextDefault = nextPool === 'codex'
            ? (nextOpts[0]?.id || 'gpt-6-luna')
            : FREE_POOL_META[nextPool]
              ? (nextOpts[0]?.id || FREE_POOL_META[nextPool].defaultModel)
              : (nextOpts.find((x) => x.id === 'deepseek-v4.1-flash')?.id || nextOpts[0]?.id || 'deepseek-v4.1-flash');
          onChangePool(nextPool, nextDefault);
        }}
        className="rounded border border-slate-700 bg-[#090d16] px-2 py-1 text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
      >
        <option value="workbuddy">WorkBuddy 池 (:8046)</option>
        <option value="codex">Codex 池 (:8047)</option>
        {FREE_POOL_KEYS.filter((pk) => (upstreamCatalog?.[pk]?.length || 0) > 0 || pool === pk).map((pk) => (
          <option key={pk} value={pk}>{FREE_POOL_META[pk].label}</option>
        ))}
      </select>

      {labeled && <span className="text-[11px] text-slate-400">目标模型 ID:</span>}
      <input
        type="text"
        value={upstreamModel}
        onChange={(e) => onChangeUpstream(e.target.value)}
        placeholder="输入真实上游模型 ID..."
        className="w-40 rounded border border-slate-700 bg-[#090d16] px-2 py-1 font-mono text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
      />

      {options.length > 0 && (
        <>
          {labeled && <span className="text-[11px] text-slate-400">或快选:</span>}
          <select
            value={selectVal}
            onChange={(e) => {
              if (e.target.value) onChangeUpstream(e.target.value);
            }}
            className="max-w-[180px] rounded border border-slate-700 bg-[#090d16] px-2 py-1 text-[11px] text-slate-300 focus:border-cyan-500 focus:outline-none"
            title="从当前后端池已知上游模型快速选择"
          >
            <option value="">{labeled ? '从预设列表填入...' : '快速选上游模型...'}</option>
            {options.map((opt) => (
              <option key={opt.id} value={opt.id}>
                {opt.id}{opt.credits && opt.credits !== 'codex-pool' ? ` (${opt.credits})` : ''}
              </option>
            ))}
          </select>
        </>
      )}
    </div>
  );
}

/**
 * AI Gateway routing console view with editable + batch-editable model mapping support.
 */
export default function GatewayTab({ onNavigate, notify }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [routeBusy, setRouteBusy] = useState(false);
  const [openMenus, setOpenMenus] = useState({
    sharedModels: false,
    routes: false,
    rules: false,
    clients: false,
    accounts: false,
  });
  const [sharedPoolKey, setSharedPoolKey] = useState('antigravity');
  const [sharedCatalogMap, setSharedCatalogMap] = useState({});
  const [sharedCatalogBusy, setSharedCatalogBusy] = useState('');
  const [sharedCatalogFilter, setSharedCatalogFilter] = useState('all');

  const [poolFilter, setPoolFilter] = useState('all');
  const [tierFilter, setTierFilter] = useState('all');
  const [query, setQuery] = useState('');
  const [refreshingQuota, setRefreshingQuota] = useState('');
  const [probingModels, setProbingModels] = useState('');
  const [acctPoolFilter, setAcctPoolFilter] = useState('all');
  const [acctUsageFilter, setAcctUsageFilter] = useState('all');
  const [acctQuery, setAcctQuery] = useState('');

  // Mapping editor states
  const [selectedIds, setSelectedIds] = useState(() => new Set());
  const [editingRowId, setEditingRowId] = useState('');
  const [editDraft, setEditDraft] = useState(null);
  const [showAddForm, setShowAddForm] = useState(false);
  const [addDraft, setAddDraft] = useState({
    client_model: '',
    pool: 'workbuddy',
    upstream_model: 'deepseek-v4.1-flash',
    note: '',
  });
  const [batchPool, setBatchPool] = useState('codex');
  const [batchUpstream, setBatchUpstream] = useState('gpt-6-luna');
  const [batchFindPrefix, setBatchFindPrefix] = useState('workbuddy_');
  const [batchReplacePrefix, setBatchReplacePrefix] = useState('');
  const [syncingClients, setSyncingClients] = useState(false);
  const [lastClientSync, setLastClientSync] = useState(null);
  const [showClientSyncModal, setShowClientSyncModal] = useState(false);
  const [discoverLoading, setDiscoverLoading] = useState(false);
  const [clientDiscovery, setClientDiscovery] = useState(null);
  const [selectedTargets, setSelectedTargets] = useState(() => new Set());
  const [syncHostFilter, setSyncHostFilter] = useState('all');
  const [syncIncludeDisabled, setSyncIncludeDisabled] = useState(false);
  const [lastSelectiveSync, setLastSelectiveSync] = useState(null);

  const SHARED_MODEL_POOLS = [
    { id: 'antigravity', label: 'Antigravity (agy)' },
    { id: 'workbuddy', label: 'WorkBuddy (:8046)' },
    { id: 'chatgpt', label: 'Codex / ChatGPT (:8047)' },
    { id: 'gemini-web', label: 'Gemini Web' },
    { id: 'chatgpt-web', label: 'ChatGPT Web' },
    { id: 'deepseek-web', label: 'DeepSeek Web' },
    { id: 'google-web', label: 'Google AI Mode' },
    { id: 'aistudio', label: 'AI Studio' },
    { id: 'apinex', label: 'APInex' },
  ];

  async function loadSharedPoolCatalog(poolId, forceProbe = false) {
    setSharedCatalogBusy(forceProbe ? `probe:${poolId}` : `load:${poolId}`);
    try {
      if (forceProbe) {
        const probeRes = await apiFetch(`/api/pools/${encodeURIComponent(poolId)}/models/probe`, {
          method: 'POST',
          body: '{}',
        });
        setSharedCatalogMap((prev) => ({
          ...prev,
          [poolId]: {
            models: probeRes?.models || probeRes?.shared_models?.models || [],
            probed_at: probeRes?.probed_at || Date.now() / 1000,
            account_used: probeRes?.account_used || '',
            source: probeRes?.source || '',
            gateway_targets: probeRes?.gateway_targets || [],
            added_models: probeRes?.added_models || [],
            sync_notes: probeRes?.sync_notes || [],
            warning: probeRes?.warning || '',
          },
        }));
        notify?.(`已完成 ${poolId} 上游模型探测`, 'success');
      } else {
        const det = await apiFetch(`/api/pools/${encodeURIComponent(poolId)}`);
        const sm = det?.extra?.shared_models;
        const wbModels = det?.extra?.gateway_8046?.models;
        const cxModels = det?.extra?.gateway_8047?.models;
        const models = Array.isArray(sm?.models)
          ? sm.models
          : Array.isArray(wbModels)
            ? wbModels
            : Array.isArray(cxModels)
              ? cxModels
              : [];
        setSharedCatalogMap((prev) => ({
          ...prev,
          [poolId]: {
            models,
            probed_at: sm?.probed_at || 0,
            account_used: sm?.account_used || '',
            source: sm?.source || (wbModels ? ':8046 gateway' : cxModels ? ':8047 gateway' : ''),
            gateway_targets: sm?.gateway_targets || [],
            added_models: sm?.added_models || [],
            sync_notes: sm?.sync_notes || [],
            warning: sm?.warning || '',
            gw_meta: det?.extra?.gateway_8046 || det?.extra?.gateway_8047 || null,
          },
        }));
      }
    } catch (err) {
      notify?.(`读取 ${poolId} 共享模型目录失败: ${err.message}`, 'error');
    } finally {
      setSharedCatalogBusy('');
    }
  }

  function toggleMenu(key) {
    setOpenMenus((prev) => {
      const nextOpen = !prev[key];
      if (key === 'sharedModels' && nextOpen && !sharedCatalogMap[sharedPoolKey]) {
        loadSharedPoolCatalog(sharedPoolKey, false);
      }
      return { ...prev, [key]: nextOpen };
    });
  }

  async function refreshQuotas(targetPool = 'all') {
    setRefreshingQuota(targetPool);
    try {
      const res = await apiFetch('/api/gateway/quotas/refresh', {
        method: 'POST',
        body: JSON.stringify({ pool: targetPool }),
      });
      setData(res);
      const wbRef = res?.refresh?.workbuddy?.refreshed;
      const cxRef = res?.refresh?.codex?.refreshed;
      const fpRef = res?.refresh?.free_pools?.refreshed;
      const parts = [];
      if (wbRef !== undefined) parts.push(`WorkBuddy ${wbRef}个`);
      if (cxRef !== undefined) parts.push(`Codex ${cxRef}个`);
      if (fpRef !== undefined) parts.push(`免费池 ${fpRef}个`);
      notify(`额度已刷新${parts.length ? `（${parts.join(' / ')}）` : ''}`, 'success');
    } catch (err) {
      notify(`刷新账号额度失败: ${err.message}`, 'error');
    } finally {
      setRefreshingQuota('');
    }
  }

  async function refreshGatewayModels(targetPool = 'all') {
    setProbingModels(targetPool);
    try {
      const res = await apiFetch('/api/gateway/models/refresh', {
        method: 'POST',
        body: JSON.stringify({ pool: targetPool }),
      });
      setData(res);
      const cxProbe = res?.models_probe?.codex;
      const wbProbe = res?.models_probe?.workbuddy;
      const added = [
        ...(cxProbe?.added_models || []).map((m) => `codex/${m}`),
        ...(wbProbe?.added_models || []).map((m) => `wb/${m}`),
      ];
      const freeCnt = (wbProbe?.free_count || 0) + (cxProbe?.free_count || 0);
      notify(
        `实时上游模型探测完成 · 已热更新网关路由${freeCnt ? ` (免费模型 ${freeCnt})` : ''}${added.length ? ` · 🆕 新发现: ${added.join(', ')}` : ''}`,
        added.length ? 'success' : 'success',
      );
    } catch (err) {
      notify(`实时探测上游模型失败: ${err.message}`, 'error');
    } finally {
      setProbingModels('');
    }
  }

  async function loadGateway() {
    setLoading(true);
    try {
      const res = await apiFetch('/api/gateway');
      setData(res);
    } catch (err) {
      notify(`加载 AI 网关映射失败: ${err.message}`, 'error');
    } finally {
      setLoading(false);
    }
  }

  function formatClientSyncSummary(syncDoc) {
    if (!syncDoc || typeof syncDoc !== 'object') return '';
    const hosts = [];
    if (syncDoc.thinkbook?.ok) {
      const cnt = (syncDoc.thinkbook.synced || []).length;
      hosts.push(`ThinkBook(${cnt}项)`);
    }
    if (syncDoc.leishen?.ok) {
      const cnt = (syncDoc.leishen.synced || []).length;
      hosts.push(`Leishen(${cnt}项)`);
    }
    return hosts.length ? `已同步客户端目录: ${hosts.join(' + ')}（Codex/Cursor 若已打开请重启刷新列表）` : '';
  }

  async function tryLocalCompanionSync() {
    try {
      const compRes = await callCompanion('/local/gateway/sync-clients', 'POST', {}, 6000);
      return compRes && compRes.ok ? compRes : null;
    } catch {
      return null;
    }
  }

  function targetKey(hostId, clientId) {
    return `${hostId}::${clientId}`;
  }

  function applyDefaultTargetSelection(clientsList) {
    const next = new Set();
    for (const c of (clientsList || [])) {
      if (!c?.syncable) continue;
      const coreDefault = ['cursor', 'vscode', 'codex', 'claude'].includes(c.client_id);
      if (coreDefault || c.configured || c.url_mismatch) {
        next.add(targetKey(c.host_id, c.client_id));
      }
    }
    setSelectedTargets(next);
  }

  async function discoverNetworkClients(forceRefresh = true, nextIncludeDisabled = syncIncludeDisabled) {
    setDiscoverLoading(true);
    try {
      const q = new URLSearchParams({
        include_disabled: nextIncludeDisabled ? '1' : '0',
        refresh: forceRefresh ? '1' : '0',
      });
      const res = await apiFetch(`/api/gateway/clients/discover?${q.toString()}`);
      if (!res?.ok) {
        notify(`探测网络客户端失败: ${res?.error || '未知错误'}`, 'error');
        return null;
      }
      setClientDiscovery(res);
      if (forceRefresh || selectedTargets.size === 0) {
        applyDefaultTargetSelection(res.clients || []);
      }
      return res;
    } catch (err) {
      notify(`探测网络客户端失败: ${err.message}`, 'error');
      return null;
    } finally {
      setDiscoverLoading(false);
    }
  }

  function openClientSyncModal() {
    setShowClientSyncModal(true);
    setLastSelectiveSync(null);
    discoverNetworkClients(true, syncIncludeDisabled);
  }

  function toggleTargetSelection(hostId, clientId) {
    const key = targetKey(hostId, clientId);
    setSelectedTargets((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }

  async function syncSelectedClients() {
    const allClients = Array.isArray(clientDiscovery?.clients) ? clientDiscovery.clients : [];
    const chosen = allClients.filter((c) => c.syncable && selectedTargets.has(targetKey(c.host_id, c.client_id)));
    if (!chosen.length) {
      notify('请先勾选至少一个可自动同步的客户端软件', 'warning');
      return null;
    }
    setSyncingClients(true);
    try {
      const payload = {
        include_disabled: syncIncludeDisabled,
        targets: chosen.map((c) => ({
          host_id: c.host_id,
          client_id: c.client_id,
          gateway_base_url: c.gateway_base_url || '',
        })),
      };
      const res = await apiFetch('/api/gateway/clients/sync', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      setLastSelectiveSync(res);
      setLastClientSync(res);
      const syncedCnt = Number(res?.synced_total || 0);
      const modelCnt = Number(res?.catalog_summary?.selected_count || enabledGatewayTotal);
      if (res?.ok) {
        notify(`已将网关 ${modelCnt} 个模型一键同步到 ${chosen.length} 个客户端（写入 ${syncedCnt} 处配置）`, 'success');
      } else {
        notify(`部分主机同步完成（成功写入 ${syncedCnt} 处，失败主机: ${(res?.failed_hosts || []).join(', ') || '未知'}）`, 'warning');
      }
      await discoverNetworkClients(false, syncIncludeDisabled);
      return res;
    } catch (err) {
      notify(`同步客户端失败: ${err.message}`, 'error');
      return null;
    } finally {
      setSyncingClients(false);
    }
  }

  async function syncClients() {
    openClientSyncModal();
  }

  async function mutateRoutes(payload, successMsg) {
    setRouteBusy(true);
    try {
      const res = await apiFetch('/api/gateway/routes', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      setData(res);
      let mergedSync = res?.client_sync ? { ...res.client_sync } : null;
      const compRes = await tryLocalCompanionSync();
      if (compRes?.ok) {
        mergedSync = { ...(mergedSync || {}), ok: true, thinkbook: { ...compRes, host: 'thinkbook' } };
      }
      if (mergedSync) setLastClientSync(mergedSync);
      if (res?.rename_warning) {
        notify(res.rename_warning, 'warning');
        return res;
      }
      const syncNote = formatClientSyncSummary(mergedSync);
      const warn = res?.gateway_reload_warning ? `（网关热重载提示: ${res.gateway_reload_warning}）` : '';
      notify(`${successMsg}${syncNote ? ` · ${syncNote}` : ''}${warn}`, res?.gateway_reload_warning ? 'warning' : 'success');
      return res;
    } catch (err) {
      notify(`更新路由映射失败: ${err.message}`, 'error');
      return null;
    } finally {
      setRouteBusy(false);
    }
  }

  useEffect(() => {
    loadGateway();
  }, []);

  const allRoutes = Array.isArray(data?.routes) ? data.routes : [];
  const wbRouteCount = useMemo(() => allRoutes.filter((r) => r.pool === 'workbuddy').length, [allRoutes]);
  const cxRouteCount = useMemo(() => allRoutes.filter((r) => r.pool === 'codex').length, [allRoutes]);
  const freePoolsRouteCount = useMemo(() => allRoutes.filter((r) => Boolean(FREE_POOL_META[r.pool])).length, [allRoutes]);
  const customOrEditedCount = useMemo(() => allRoutes.filter((r) => r.is_overridden || r.route_kind === 'custom').length, [allRoutes]);
  const disabledRouteCount = useMemo(() => allRoutes.filter((r) => r.enabled === false).length, [allRoutes]);
  const enabledRouteCount = useMemo(() => allRoutes.filter((r) => r.enabled !== false).length, [allRoutes]);
  const localGpuRouteCount = useMemo(() => (Array.isArray(data?.local_openai_routes) ? data.local_openai_routes.length : 0), [data]);
  const enabledGatewayTotal = enabledRouteCount + localGpuRouteCount;
  const allGatewayTotal = allRoutes.length + localGpuRouteCount;

  const upstreamCatalog = useMemo(() => {
    const raw = data?.upstream_catalog || {};
    const wbOpts = Array.isArray(raw.workbuddy) && raw.workbuddy.length
      ? raw.workbuddy
      : allRoutes.filter((r) => r.default_pool === 'workbuddy' && r.route_kind === 'builtin').map((r) => ({ id: r.default_upstream_model || r.upstream_model, credits: r.credits }));
    const cxOpts = Array.isArray(raw.codex) && raw.codex.length
      ? raw.codex
      : allRoutes.filter((r) => r.default_pool === 'codex' && r.route_kind === 'builtin').map((r) => ({ id: r.default_upstream_model || r.upstream_model, credits: 'codex-pool' }));
    const extraPools = {};
    for (const pk of FREE_POOL_KEYS) {
      extraPools[pk] = Array.isArray(raw[pk]) && raw[pk].length
        ? raw[pk]
        : allRoutes.filter((r) => r.default_pool === pk && r.route_kind === 'builtin').map((r) => ({ id: r.default_upstream_model || r.upstream_model, credits: r.credits }));
    }
    return { workbuddy: wbOpts, codex: cxOpts, ...extraPools };
  }, [data?.upstream_catalog, allRoutes]);

  const tierCounts = useMemo(() => {
    const counts = { all: allRoutes.length, free_0cr: 0, free_zero_rate: 0, free_pool: 0, credits: 0, pro_required: 0, unavailable: 0, codex_pool: 0 };
    for (const r of allRoutes) {
      const meta = resolveRouteTier(r);
      if (counts[meta.tier] !== undefined) counts[meta.tier] += 1;
    }
    return counts;
  }, [allRoutes]);

  const routes = useMemo(() => {
    const q = query.trim().toLowerCase();
    return allRoutes.filter((r) => {
      if (poolFilter === 'custom' && !(r.is_overridden || r.route_kind === 'custom')) return false;
      if (poolFilter === 'enabled' && r.enabled === false) return false;
      if (poolFilter === 'disabled' && r.enabled !== false) return false;
      if (poolFilter === 'free_pools' && !FREE_POOL_META[r.pool]) return false;
      if ((poolFilter === 'workbuddy' || poolFilter === 'codex' || FREE_POOL_META[poolFilter]) && r.pool !== poolFilter) return false;
      const meta = resolveRouteTier(r);
      if (tierFilter !== 'all' && meta.tier !== tierFilter) return false;
      if (!q) return true;
      const hay = `${r.client_model} ${r.upstream_model} ${r.pool} ${r.description} ${r.note || ''} ${meta.badge} ${r.tested_basis || ''} ${(r.aliases || []).join(' ')}`.toLowerCase();
      return hay.includes(q);
    });
  }, [allRoutes, poolFilter, tierFilter, query]);

  const wbPool = data?.pools?.workbuddy || {};
  const cxPool = data?.pools?.codex || {};
  const wbAcctTiers = data?.workbuddy_account_tiers || {};
  const rules = Array.isArray(data?.rules) ? data.rules : [];
  const wbUsageSummary = data?.account_usage?.workbuddy || {};
  const cxUsageSummary = data?.account_usage?.codex || {};

  const freePoolAccountRows = useMemo(() => {
    const out = [];
    for (const pk of FREE_POOL_KEYS) {
      const rows = data?.account_usage?.[pk]?.accounts;
      if (Array.isArray(rows)) out.push(...rows);
    }
    return out;
  }, [data?.account_usage]);

  const allAccountRows = useMemo(() => {
    const wbRows = Array.isArray(wbUsageSummary.accounts) ? wbUsageSummary.accounts : [];
    const cxRows = Array.isArray(cxUsageSummary.accounts) ? cxUsageSummary.accounts : [];
    return [...cxRows, ...freePoolAccountRows, ...wbRows];
  }, [wbUsageSummary, cxUsageSummary, freePoolAccountRows]);

  const usedAccountCount = useMemo(
    () => allAccountRows.filter((row) => Number(row.calls_total || 0) > 0).length,
    [allAccountRows],
  );

  const filteredAccountRows = useMemo(() => {
    const q = acctQuery.trim().toLowerCase();
    return allAccountRows.filter((row) => {
      if (acctPoolFilter === 'free_pools' && !FREE_POOL_META[row.pool]) return false;
      if (acctPoolFilter !== 'all' && acctPoolFilter !== 'free_pools' && row.pool !== acctPoolFilter) return false;
      const used = Number(row.calls_total || 0) > 0;
      const limited = !row.available || Number(row.credits_exhausted_sec || 0) > 0 || Number(row.cooldown_remaining_sec || 0) > 0 || Boolean(row.quota?.limit_reached);
      if (acctUsageFilter === 'used' && !used) return false;
      if (acctUsageFilter === 'unused' && used) return false;
      if (acctUsageFilter === 'limited' && !limited) return false;
      if (!q) return true;
      const hay = `${row.account} ${row.slug} ${row.email} ${row.pool} ${row.proxy_node} ${row.proxy_port} ${row.plan} ${row.last_model} ${row.status}`.toLowerCase();
      return hay.includes(q);
    });
  }, [allAccountRows, acctPoolFilter, acctUsageFilter, acctQuery]);

  function copyText(txt, label) {
    if (navigator.clipboard?.writeText) {
      navigator.clipboard.writeText(txt).catch(() => {});
    }
    notify(`已复制 ${label}`, 'success');
  }

  function jumpToTierRoutes(tierId) {
    setPoolFilter('workbuddy');
    setTierFilter((prev) => (prev === tierId ? 'all' : tierId));
    setOpenMenus((prev) => ({ ...prev, routes: true }));
  }

  function startEditRow(r) {
    setEditingRowId(rowIdOf(r));
    setEditDraft({
      route_kind: r.route_kind || 'builtin',
      route_key: r.route_key || r.client_model,
      client_model: r.client_model || '',
      pool: r.pool || 'workbuddy',
      upstream_model: r.upstream_model || '',
      enabled: r.enabled !== false,
      note: r.note || '',
    });
  }

  function startCloneAlias(r) {
    setShowAddForm(true);
    setAddDraft({
      client_model: `${r.upstream_model}-alias`,
      pool: r.pool || 'workbuddy',
      upstream_model: r.upstream_model || '',
      note: `克隆自 ${r.client_model}`,
    });
  }

  async function saveEditRow() {
    if (!editDraft) return;
    const res = await mutateRoutes({ action: 'save_row', ...editDraft }, `已保存路由 ${editDraft.client_model}`);
    if (res?.saved) {
      setEditingRowId('');
      setEditDraft(null);
    }
  }

  async function saveNewCustomRoute(e) {
    e.preventDefault();
    const res = await mutateRoutes(
      {
        action: 'save_row',
        route_kind: 'custom',
        client_model: addDraft.client_model,
        pool: addDraft.pool,
        upstream_model: addDraft.upstream_model,
        enabled: true,
        note: addDraft.note,
      },
      `已新增自定义映射 ${addDraft.client_model}`,
    );
    if (res?.saved) {
      setShowAddForm(false);
      setAddDraft({ client_model: '', pool: 'workbuddy', upstream_model: 'deepseek-v4.1-flash', note: '' });
    }
  }

  function toggleSelectRow(r) {
    const id = rowIdOf(r);
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function selectFilteredRoutes() {
    const ids = routes.map(rowIdOf).filter((id) => !id.startsWith('legacy:'));
    const allSelected = ids.length > 0 && ids.every((id) => selectedIds.has(id));
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (allSelected) ids.forEach((id) => next.delete(id));
      else ids.forEach((id) => next.add(id));
      return next;
    });
  }

  function selectFreeRoutes() {
    const freeIds = allRoutes
      .filter((r) => r.route_kind !== 'legacy' && ['free_0cr', 'free_zero_rate', 'free_pool'].includes(resolveRouteTier(r).tier))
      .map(rowIdOf);
    setSelectedIds(new Set(freeIds));
    notify(`已勾选 ${freeIds.length} 个 Free 模型（含 0积分直通 + x0.00限时免费），点「仅展示已勾选」即可只给用户展示这些模型`, 'info');
  }

  function selectUsableRoutes() {
    const hasPro = Number(wbAcctTiers?.pro_paid_accounts || 0) > 0;
    const usableIds = allRoutes
      .filter((r) => {
        if (r.route_kind === 'legacy') return false;
        const t = resolveRouteTier(r).tier;
        if (t === 'unavailable') return false;
        if (t === 'pro_required' && !hasPro) return false;
        return true;
      })
      .map(rowIdOf);
    setSelectedIds(new Set(usableIds));
    notify(`已勾选 ${usableIds.length} 个当前池可用模型${hasPro ? '' : '（已自动排除 11158 Pro 与异常项）'}，点「仅展示已勾选」即可生效`, 'info');
  }

  function selectPro11158Routes() {
    const proIds = allRoutes
      .filter((r) => r.route_kind === 'builtin' && resolveRouteTier(r).tier === 'pro_required')
      .map(rowIdOf);
    setSelectedIds(new Set(proIds));
    notify(`已选中 ${proIds.length} 个 WorkBuddy 11158 需Pro模型，可在上方批量重映射或禁用`, 'info');
  }

  function selectedItemsPayload() {
    const byId = new Map(allRoutes.map((r) => [rowIdOf(r), r]));
    const items = [];
    selectedIds.forEach((id) => {
      const r = byId.get(id);
      if (r && r.route_kind !== 'legacy') {
        items.push({ route_kind: r.route_kind || 'builtin', route_key: r.route_key || r.client_model });
      }
    });
    return items;
  }

  async function runBatch(op, extra = {}, msg = '批量更新完成') {
    const items = selectedItemsPayload();
    if (!items.length) {
      notify('请先勾选至少一条路由', 'warning');
      return;
    }
    const res = await mutateRoutes({ action: 'batch', op, items, ...extra }, `${msg}（${items.length} 条）`);
    if (res?.saved && op === 'reset') {
      setSelectedIds(new Set());
    }
  }

  const openaiUrl = data?.openai_base_url || `http://127.0.0.1:${data?.unified_port || 8046}/v1`;
  const anthropicUrl = data?.anthropic_base_url || `http://127.0.0.1:${data?.unified_port || 8046}`;
  const tunnelV1 = data?.tunnel_url ? `${data.tunnel_url}/v1` : '';
  const allFilteredSelected = routes.length > 0 && routes.filter((r) => r.route_kind !== 'legacy').every((r) => selectedIds.has(rowIdOf(r)));

  const selectedRouteObjs = useMemo(() => {
    const byId = new Map(allRoutes.map((r) => [rowIdOf(r), r]));
    const out = [];
    selectedIds.forEach((id) => {
      const r = byId.get(id);
      if (r && r.route_kind !== 'legacy') out.push(r);
    });
    return out;
  }, [allRoutes, selectedIds]);

  const detectedLeftPrefix = useMemo(() => {
    const counts = new Map();
    for (const r of selectedRouteObjs) {
      const cm = String(r.client_model || '');
      const m = cm.match(/^([a-zA-Z0-9-]+[_/])/);
      if (m) {
        counts.set(m[1], (counts.get(m[1]) || 0) + 1);
      }
    }
    let best = '';
    let bestN = 0;
    counts.forEach((n, pref) => {
      if (n > bestN) {
        best = pref;
        bestN = n;
      }
    });
    return best;
  }, [selectedRouteObjs]);

  const prefixPreview = useMemo(() => {
    const sample = selectedRouteObjs[0];
    if (!sample) return null;
    const cm = String(sample.client_model || '');
    const findP = String(batchFindPrefix || '');
    const repP = String(batchReplacePrefix || '');
    let matchedCount = 0;
    for (const r of selectedRouteObjs) {
      const name = String(r.client_model || '');
      if (!findP || name.startsWith(findP)) matchedCount += 1;
    }
    let nextName = cm;
    let changed = false;
    if (!findP && repP) {
      nextName = `${repP}${cm}`;
      changed = true;
    } else if (findP && cm.startsWith(findP)) {
      nextName = `${repP}${cm.slice(findP.length)}`;
      changed = nextName !== cm;
    }
    return { sampleName: cm, nextName, changed, matchedCount, total: selectedRouteObjs.length };
  }, [selectedRouteObjs, batchFindPrefix, batchReplacePrefix]);

  const firstWbClientModel = useMemo(
    () => (allRoutes.find((r) => r.enabled !== false && r.pool === 'workbuddy')?.client_model) || 'wb_deepseek-v4.1-flash',
    [allRoutes],
  );
  const firstCxClientModel = useMemo(
    () => (allRoutes.find((r) => r.enabled !== false && r.pool === 'codex')?.client_model) || 'codex_gpt-6-luna',
    [allRoutes],
  );

  return (
    <div className="space-y-4">
      {/* 1. Unified Gateway Entrypoints */}
      <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4 space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <Globe className="h-4 w-4 text-cyan-400" />
              <h2 className="text-base font-semibold text-slate-100">AI 网关 · 统一反代入口 (:{data?.unified_port || 8046})</h2>
              <StatusBadge status={!data && loading ? 'limited' : (wbPool.online ? 'active' : 'offline')} label={!data && loading ? '检测中...' : (wbPool.online ? '统一入口在线' : '离线')} />
            </div>
            <p className="mt-1 text-xs text-slate-400">
              对外暴露 1 个统一端口与 Key；可在下方「模型路由映射表」内自由编辑、改名、新增或批量重映射左右两侧路由关系并实时热生效。
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <span className="rounded-lg border border-cyan-500/35 bg-cyan-500/10 px-2.5 py-1 text-xs font-mono text-cyan-200 tabular-nums">
              {!data && loading ? '正在加载网关路由...' : `网关模型：可用 ${enabledGatewayTotal} 个 · 总路由 ${allGatewayTotal} 个`}
            </span>
            <ActionBtn
              variant="primary"
              onClick={openClientSyncModal}
              loading={syncingClients || discoverLoading}
              title="自动检测网络主机上安装的 Cursor / VS Code / Codex / Claude / WorkBuddy / Antigravity 等 App，按主机标注并一键同步全部网关模型"
            >
              <Monitor className="h-3.5 w-3.5" /> 检测网络 App · 一键同步 ({enabledGatewayTotal})
            </ActionBtn>
            <ActionBtn onClick={() => refreshGatewayModels('all')} loading={probingModels === 'all'}>
              <Sparkles className="h-3.5 w-3.5" /> 实时探测上游模型
            </ActionBtn>
            <ActionBtn onClick={loadGateway} loading={loading}>
              <RefreshCw className="h-3.5 w-3.5" /> 刷新路由
            </ActionBtn>
          </div>
        </div>
        {(data?.models_probe?.workbuddy?.added_models?.length > 0 || data?.models_probe?.chatgpt?.added_models?.length > 0) && (
          <div className="rounded-lg border border-emerald-500/35 bg-emerald-500/10 px-3 py-1.5 text-xs text-emerald-200 flex flex-wrap items-center gap-2">
            <span>🆕 检测到上游新模型并已同步至路由:</span>
            {[...(data?.models_probe?.workbuddy?.added_models || []), ...(data?.models_probe?.chatgpt?.added_models || [])].map((m) => (
              <span key={m} className="rounded border border-emerald-400/50 bg-emerald-500/20 px-1.5 py-0.5 font-mono text-[11px]">{m}</span>
            ))}
          </div>
        )}

        <div className="grid grid-cols-1 gap-2.5 lg:grid-cols-3">
          <EntryCard
            title="统一 OpenAI 入口"
            titleCls="text-cyan-300"
            value={openaiUrl}
            copyValue={openaiUrl}
            copyLabel="OpenAI Base URL"
            accentCls="border-cyan-500/25 bg-cyan-500/5"
            foot={<span>兼容 <span className="font-mono">/v1/chat/completions</span> · <span className="font-mono">/v1/responses</span></span>}
            onCopy={copyText}
          />
          <EntryCard
            title="统一 Anthropic 入口 &amp; Key"
            badge={data?.api_key_masked || '-'}
            value={anthropicUrl}
            copyValue={anthropicUrl}
            copyLabel="Anthropic Base URL"
            foot={<span>兼容 <span className="font-mono">/v1/messages</span>（Claude Code 等）</span>}
            onCopy={copyText}
          />
          <EntryCard
            title="公网共享隧道"
            titleCls={tunnelV1 ? 'text-emerald-300' : 'text-slate-400'}
            badge={tunnelV1 ? 'TryCloudflare' : '未启用'}
            value={tunnelV1 || '当前未配置公网隧道，仅内网 / Tailscale 可达'}
            copyValue={tunnelV1}
            copyLabel="公网隧道 URL"
            foot={<span>{tunnelV1 ? '供外部客户端或成员直连（注意勿泄露管理员主 Key）' : '如需外部访问请在 leishen 启动持久隧道'}</span>}
            onCopy={copyText}
          />
        </div>
      </div>

      {/* 2. Downstream Routing Channels */}
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        <div className="rounded-xl border border-emerald-500/25 bg-[#0e1422] p-4 flex flex-wrap items-center justify-between gap-3">
          <div className="space-y-1 min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <span className="rounded bg-emerald-500/15 border border-emerald-500/35 px-2 py-0.5 font-mono text-[11px] text-emerald-300">workbuddy_*</span>
              <span className="text-sm font-semibold text-slate-100">WorkBuddy 主池 (:{data?.unified_port || 8046})</span>
              <StatusBadge status={!data && loading ? 'limited' : (wbPool.online ? 'active' : 'offline')} label={!data && loading ? '检测中...' : (wbPool.online ? `在线 ${wbPool.available ?? 0}/${wbPool.total ?? 0}` : '离线')} />
            </div>
            <p className="text-xs text-slate-400 tabular-nums">
              路由模型 {wbRouteCount} 条 · 默认 <code className="font-mono text-slate-200">{wbPool.default_model || '-'}</code> · 累计路由 {wbUsageSummary.total_calls ?? 0} 次
            </p>
          </div>
          <ActionBtn onClick={() => onNavigate?.('pools', 'workbuddy')}>
            <Database className="h-3.5 w-3.5" /> 管理账号池
          </ActionBtn>
        </div>

        <div className="rounded-xl border border-cyan-500/25 bg-[#0e1422] p-4 flex flex-wrap items-center justify-between gap-3">
          <div className="space-y-1 min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <span className="rounded bg-cyan-500/15 border border-cyan-500/35 px-2 py-0.5 font-mono text-[11px] text-cyan-300">codex_*</span>
              <span className="text-sm font-semibold text-slate-100">Codex (ChatGPT) 独立池 (:{data?.codex_port || 8047})</span>
              <StatusBadge status={!data && loading ? 'limited' : (cxPool.online ? 'active' : 'offline')} label={!data && loading ? '检测中...' : (cxPool.online ? `在线 ${cxPool.available ?? 0}/${cxPool.total ?? 0}` : '离线')} />
            </div>
            <p className="text-xs text-slate-400 tabular-nums">
              路由模型 {cxRouteCount} 条 · 默认 <code className="font-mono text-slate-200">{cxPool.default_model || 'gpt-6-luna'}</code>
              {cxPool.vacant_slots > 0 ? ` · 可平替槽位 ${cxPool.vacant_slots}` : ''} · 累计路由 {cxUsageSummary.total_calls ?? 0} 次
            </p>
          </div>
          <ActionBtn onClick={() => onNavigate?.('pools', 'chatgpt')}>
            <Database className="h-3.5 w-3.5" /> 管理账号池
          </ActionBtn>
        </div>
      </div>

      {/* 3. Default-Collapsed Menus */}
      <div className="space-y-2.5">
        {/* Menu 0: Unified Shared Models Catalog & Upstream Probing (migrated from Account Pools!) */}
        <CollapsibleMenu
          open={openMenus.sharedModels}
          onToggle={() => toggleMenu('sharedModels')}
          icon={Sparkles}
          iconCls="text-emerald-400"
          title="各平台共享模型目录 & 上游实时探测"
          subtitle="（已从账号池中心彻底迁入网关统一管理）"
          badges={[
            { text: `${SHARED_MODEL_POOLS.length} 个平台`, cls: 'border-cyan-500/35 bg-cyan-500/10 text-cyan-200' },
            sharedCatalogMap[sharedPoolKey]?.models?.length
              ? { text: `${sharedPoolKey}: ${sharedCatalogMap[sharedPoolKey].models.length} 模型`, cls: 'border-emerald-500/35 bg-emerald-500/10 text-emerald-200' }
              : null,
          ]}
        >
          <div className="space-y-3 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5">
                {SHARED_MODEL_POOLS.map((sp) => (
                  <button
                    key={sp.id}
                    type="button"
                    onClick={() => {
                      setSharedPoolKey(sp.id);
                      if (!sharedCatalogMap[sp.id]) loadSharedPoolCatalog(sp.id, false);
                    }}
                    className={`rounded-lg border px-2.5 py-1 text-[11px] font-medium transition ${
                      sharedPoolKey === sp.id
                        ? 'border-cyan-400/70 bg-cyan-500/20 text-cyan-100'
                        : 'border-slate-800 bg-[#0d1424] text-slate-400 hover:border-slate-600 hover:text-slate-200'
                    }`}
                  >
                    {sp.label}
                  </button>
                ))}
              </div>
              <div className="flex items-center gap-2">
                <ActionBtn
                  size="xs"
                  variant="primary"
                  loading={sharedCatalogBusy === `probe:${sharedPoolKey}`}
                  onClick={() => loadSharedPoolCatalog(sharedPoolKey, true)}
                >
                  <Sparkles className="h-3 w-3" /> 实时探测上游
                </ActionBtn>
                <ActionBtn
                  size="xs"
                  loading={sharedCatalogBusy === `load:${sharedPoolKey}`}
                  onClick={() => loadSharedPoolCatalog(sharedPoolKey, false)}
                >
                  <RefreshCw className="h-3 w-3" /> 刷新
                </ActionBtn>
              </div>
            </div>

            {(() => {
              const cat = sharedCatalogMap[sharedPoolKey];
              const list = Array.isArray(cat?.models) ? cat.models : [];
              const addedSet = new Set(Array.isArray(cat?.added_models) ? cat.added_models : []);
              const isFreeModel = (m) => m.is_free === true || m.access_tier === 'free_0cr' || m.access_tier === 'free_zero_rate' || String(m.description || '').includes('免费') || String(m.description || '').includes('0积分');
              const freeCnt = list.filter(isFreeModel).length;
              const shown = sharedCatalogFilter === 'free'
                ? list.filter(isFreeModel)
                : sharedCatalogFilter === 'new'
                  ? list.filter((m) => addedSet.has(m.id))
                  : list;

              if (sharedCatalogBusy === `load:${sharedPoolKey}` && !cat) {
                return <div className="rounded-lg border border-slate-800 bg-[#090d16] p-4 text-center text-slate-400">正在加载 {sharedPoolKey} 共享模型目录...</div>;
              }
              return (
                <div className="space-y-2.5 rounded-lg border border-slate-800 bg-[#090d16] p-3">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
                    <div className="flex flex-wrap items-center gap-2">
                      <span>收录 <strong className="text-slate-100">{list.length}</strong> 个模型 · 免费/直通 <strong className="text-emerald-300">{freeCnt}</strong></span>
                      {cat?.probed_at > 0 && <span>· 最近探测 {fmtTs(cat.probed_at)}</span>}
                      {cat?.account_used && <span>· 通道 <code className="font-mono text-cyan-300">{cat.account_used}</code></span>}
                      {Array.isArray(cat?.gateway_targets) && cat.gateway_targets.slice(0, 2).map((gt) => (
                        <span key={gt} className="rounded border border-emerald-500/35 bg-emerald-500/10 px-1.5 py-0.5 text-[10px] text-emerald-200">
                          已同步 {gt}
                        </span>
                      ))}
                    </div>
                    <div className="flex items-center gap-1">
                      {[
                        { id: 'all', label: `全部 (${list.length})` },
                        { id: 'free', label: `免费可用 (${freeCnt})` },
                        { id: 'new', label: `新发现 (${addedSet.size})` },
                      ].map((f) => (
                        <button
                          key={f.id}
                          type="button"
                          onClick={() => setSharedCatalogFilter(f.id)}
                          className={`rounded border px-2 py-0.5 text-[10px] transition ${
                            sharedCatalogFilter === f.id
                              ? 'border-cyan-400 bg-cyan-500/20 text-cyan-100'
                              : 'border-slate-700 bg-slate-900 text-slate-400 hover:text-slate-200'
                          }`}
                        >
                          {f.label}
                        </button>
                      ))}
                    </div>
                  </div>
                  {cat?.gw_meta && (
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-slate-800/80 pt-2 text-[10.5px] text-slate-400 font-mono">
                      <span>default: <span className="text-slate-200">{cat.gw_meta.default_model || '-'}</span></span>
                      {cat.gw_meta.worker_mode && <span>mode: {cat.gw_meta.worker_mode}</span>}
                      {cat.gw_meta.tunnel_url && <span className="text-emerald-300">tunnel: {cat.gw_meta.tunnel_url}</span>}
                    </div>
                  )}
                  <div className="flex flex-wrap gap-1.5 pt-1">
                    {shown.length > 0 ? shown.map((m) => {
                      const mid = m.id || m.upstream_model || '';
                      const isNew = addedSet.has(mid);
                      return (
                        <span
                          key={mid}
                          title={m.description || mid}
                          className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 font-mono text-[11px] ${
                            isFreeModel(m)
                              ? 'border-emerald-500/35 bg-emerald-500/10 text-emerald-200'
                              : 'border-slate-700 bg-slate-900/90 text-slate-200'
                          } ${isNew ? 'ring-1 ring-emerald-400' : ''}`}
                        >
                          {isNew ? '🆕 ' : ''}{mid}
                        </span>
                      );
                    }) : (
                      <span className="text-[11px] text-slate-500">当前筛选暂无模型，点击右上角「实时探测上游」刷新最新目录。</span>
                    )}
                  </div>
                </div>
              );
            })()}
          </div>
        </CollapsibleMenu>

        {/* Menu 1: Editable & Batch-Editable Model Routing Mapping Table */}
        <CollapsibleMenu
          open={openMenus.routes}
          onToggle={() => toggleMenu('routes')}
          icon={Layers}
          title="模型路由映射表（支持编辑与批量重映射）"
          badges={[
            { text: `展示中 ${enabledRouteCount}/${allRoutes.length}`, cls: 'border-emerald-500/35 bg-emerald-500/10 text-emerald-200' },
            { text: `WB ${wbRouteCount} / Codex ${cxRouteCount}` },
            customOrEditedCount > 0 ? { text: `已改/自定义 ${customOrEditedCount}`, cls: 'border-amber-500/40 bg-amber-500/10 text-amber-200' } : null,
            disabledRouteCount > 0 ? { text: `已禁用 ${disabledRouteCount}`, cls: 'border-rose-500/35 bg-rose-500/10 text-rose-200' } : null,
          ]}
        >
          {/* Toolbar */}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <div className="flex rounded-lg border border-slate-800 bg-[#090d16] p-0.5 text-xs">
                {[
                  { id: 'all', label: `全部 (${allRoutes.length})` },
                  { id: 'enabled', label: `展示中 (${enabledRouteCount})` },
                  { id: 'workbuddy', label: `WorkBuddy (${wbRouteCount})` },
                  { id: 'codex', label: `Codex (${cxRouteCount})` },
                  { id: 'free_pools', label: `新免费池:8048 (${freePoolsRouteCount})` },
                  ...FREE_POOL_KEYS
                    .map((pk) => ({
                      id: pk,
                      count: allRoutes.filter((r) => r.pool === pk).length,
                    }))
                    .filter((x) => x.count > 0)
                    .map((x) => ({
                      id: x.id,
                      label: `${x.id} (${x.count})`,
                    })),
                  { id: 'custom', label: `已改/自定义 (${customOrEditedCount})` },
                  { id: 'disabled', label: `已禁用 (${disabledRouteCount})` },
                ].map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    onClick={() => {
                      setPoolFilter(opt.id);
                      if (opt.id === 'codex' && tierFilter !== 'all' && tierFilter !== 'codex_pool') setTierFilter('all');
                    }}
                    className={`rounded-md px-2.5 py-1 transition ${
                      poolFilter === opt.id ? 'bg-cyan-500/20 text-cyan-200' : 'text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>

              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
                <input
                  type="text"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="搜左侧模型名 / 右侧上游..."
                  className="w-48 rounded-lg border border-slate-700 bg-[#090d16] pl-8 pr-2.5 py-1 text-xs text-slate-100 placeholder-slate-500 focus:border-cyan-500/60 focus:outline-none"
                />
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={selectFreeRoutes}
                className="inline-flex items-center gap-1 rounded-lg border border-emerald-500/35 bg-emerald-500/10 px-2.5 py-1 text-xs text-emerald-200 hover:bg-emerald-500/20"
                title="勾选 0积分直通 + x0.00限时免费模型（勾选后点「仅展示已勾选」即可只开放 Free 模型）"
              >
                <Sparkles className="h-3.5 w-3.5" /> 选 Free 模型
              </button>
              <button
                type="button"
                onClick={selectUsableRoutes}
                className="inline-flex items-center gap-1 rounded-lg border border-sky-500/35 bg-sky-500/10 px-2.5 py-1 text-xs text-sky-200 hover:bg-sky-500/20"
                title="勾选当前账号池全部实际可用模型（无正式Pro号时自动排除 11158 Pro 与异常项）"
              >
                <ShieldCheck className="h-3.5 w-3.5" /> 选可用(去Pro)
              </button>
              <button
                type="button"
                onClick={selectPro11158Routes}
                className="inline-flex items-center gap-1 rounded-lg border border-purple-500/35 bg-purple-500/10 px-2.5 py-1 text-xs text-purple-200 hover:bg-purple-500/20"
                title="一键勾选所有在 WorkBuddy 报 11158 的 Pro 模型，方便批量重映射或隐藏"
              >
                <SlidersHorizontal className="h-3.5 w-3.5" /> 选11158 Pro项
              </button>
              {selectedIds.size > 0 && (
                <ActionBtn
                  variant="primary"
                  disabled={routeBusy}
                  onClick={() => runBatch('set_only_enabled', {}, '已设置仅展示已勾选模型（其余已隐藏）')}
                  title="只启用你当前勾选的模型，其余全部停用并从 Codex/客户端中隐藏"
                >
                  <Check className="h-3.5 w-3.5" /> 仅展示已勾选 ({selectedIds.size})
                </ActionBtn>
              )}
              {onNavigate && (
                <ActionBtn
                  onClick={() => onNavigate('pools', 'free-plugins')}
                  title="按需安装或卸载 6 个免费额度模型平台插件（AI Studio / 1min.AI / APInex / Zemith / Parallax / Overchat），并一键打开平台网页"
                >
                  <Plug className="h-3.5 w-3.5 text-emerald-300" /> 管理免费额度插件 ({freePoolsRouteCount} 模型)
                </ActionBtn>
              )}
              <ActionBtn onClick={openClientSyncModal} loading={syncingClients || discoverLoading} title="检测各主机上已安装的 AI 客户端并按主机勾选同步模型">
                <Monitor className="h-3.5 w-3.5 text-cyan-300" /> 同步模型到各主机 App ({enabledGatewayTotal})
              </ActionBtn>
              <ActionBtn variant="primary" onClick={() => setShowAddForm((v) => !v)}>
                <Plus className="h-3.5 w-3.5" /> 新增自定义映射
              </ActionBtn>
              {customOrEditedCount > 0 && (
                <ActionBtn
                  disabled={routeBusy}
                  onClick={() => mutateRoutes({ action: 'reset_all', include_custom: false }, '已恢复全部内置默认映射（保留自定义别名）')}
                >
                  <RotateCcw className="h-3.5 w-3.5" /> 还原内置默认
                </ActionBtn>
              )}
            </div>
          </div>

          {/* Add Custom Route Form */}
          {showAddForm && (
            <form onSubmit={saveNewCustomRoute} className="rounded-xl border border-cyan-500/35 bg-[#0e1526] p-3 space-y-2.5 text-xs">
              <div className="flex items-center justify-between">
                <span className="font-semibold text-cyan-200">新增自定义模型映射（左侧为客户可见名，右侧为网关真实转发目标）</span>
                <button type="button" onClick={() => setShowAddForm(false)} className="text-slate-400 hover:text-slate-200">
                  <X className="h-4 w-4" />
                </button>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <input
                  type="text"
                  required
                  value={addDraft.client_model}
                  onChange={(e) => setAddDraft((p) => ({ ...p, client_model: e.target.value }))}
                  placeholder="左侧：客户看到并调用的模型名 (如 gpt-4o / claude-sonnet-4-5)"
                  className="w-72 rounded border border-slate-700 bg-[#090d16] px-2.5 py-1 font-mono text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
                />
                <ArrowRight className="h-3.5 w-3.5 text-slate-500" />
                <TargetPoolModelEditor
                  labeled
                  pool={addDraft.pool}
                  upstreamModel={addDraft.upstream_model}
                  upstreamCatalog={upstreamCatalog}
                  onChangePool={(pool, defUp) => setAddDraft((p) => ({ ...p, pool, upstream_model: defUp }))}
                  onChangeUpstream={(upstream_model) => setAddDraft((p) => ({ ...p, upstream_model }))}
                />
                <input
                  type="text"
                  value={addDraft.note}
                  onChange={(e) => setAddDraft((p) => ({ ...p, note: e.target.value }))}
                  placeholder="备注（可选）"
                  className="w-36 rounded border border-slate-700 bg-[#090d16] px-2 py-1 text-xs text-slate-200 focus:border-cyan-500 focus:outline-none"
                />
                <ActionBtn type="submit" variant="primary" loading={routeBusy}>
                  <Check className="h-3.5 w-3.5" /> 保存映射
                </ActionBtn>
              </div>
            </form>
          )}

          {/* Batch Edit Bar (Shows when >=1 rows selected) */}
          {selectedIds.size > 0 && (
            <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-3 space-y-2.5 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold text-amber-200">批量编辑模式：已勾选 {selectedIds.size} 条路由</span>
                  <button
                    type="button"
                    onClick={() => setSelectedIds(new Set())}
                    className="rounded border border-slate-700 bg-[#090d16] px-2 py-0.5 text-[11px] text-slate-300 hover:text-white"
                  >
                    取消全选
                  </button>
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <ActionBtn
                    variant="primary"
                    disabled={routeBusy}
                    onClick={() => runBatch('set_only_enabled', {}, '已设置仅展示已勾选模型（其余已隐藏）')}
                    title="仅对用户/Codex展示当前勾选的这些模型，未勾选的一律停用隐藏"
                  >
                    <Check className="h-3 w-3" /> 仅展示已勾选（其余停用）
                  </ActionBtn>
                  <ActionBtn disabled={routeBusy} onClick={() => runBatch('set_enabled', { enabled: true }, '已批量启用')}>
                    <Power className="h-3 w-3 text-emerald-300" /> 批量启用
                  </ActionBtn>
                  <ActionBtn disabled={routeBusy} onClick={() => runBatch('set_enabled', { enabled: false }, '已批量禁用（客户端列表已隐藏）')}>
                    <Power className="h-3 w-3 text-rose-300" /> 批量禁用
                  </ActionBtn>
                  <ActionBtn disabled={routeBusy} onClick={() => runBatch('reset', {}, '已批量恢复默认 / 删除选中自定义')}>
                    <RotateCcw className="h-3 w-3" /> 批量还原默认
                  </ActionBtn>
                </div>
              </div>

              <div className="grid grid-cols-1 gap-2 xl:grid-cols-2">
                <div className="flex flex-col gap-1.5 rounded-lg border border-slate-800 bg-[#090d16] p-2.5">
                  <div className="text-[11px] text-slate-200 font-semibold">批量改右侧目标（真实转发到的上游池与模型）:</div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <TargetPoolModelEditor
                      labeled
                      pool={batchPool}
                      upstreamModel={batchUpstream}
                      upstreamCatalog={upstreamCatalog}
                      onChangePool={(pool, defUp) => {
                        setBatchPool(pool);
                        setBatchUpstream(defUp);
                      }}
                      onChangeUpstream={(up) => setBatchUpstream(up)}
                    />
                    <ActionBtn
                      variant="primary"
                      loading={routeBusy}
                      onClick={() => runBatch('set_target', { pool: batchPool, upstream_model: batchUpstream }, `已批量重映射到 ${batchPool} / ${batchUpstream}`)}
                    >
                      应用目标
                    </ActionBtn>
                  </div>
                </div>

                <div className="flex flex-col gap-1.5 rounded-lg border border-slate-800 bg-[#090d16] p-2.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-[11px] text-slate-200 font-semibold">批量改左侧前缀（客户端看到的模型名前缀）:</span>
                    {detectedLeftPrefix && detectedLeftPrefix !== batchFindPrefix && (
                      <button
                        type="button"
                        onClick={() => setBatchFindPrefix(detectedLeftPrefix)}
                        className="rounded border border-cyan-500/40 bg-cyan-500/10 px-1.5 py-0.5 font-mono text-[10px] text-cyan-200 hover:bg-cyan-500/20"
                        title="自动填入当前勾选路由的左侧前缀"
                      >
                        填入当前前缀: {detectedLeftPrefix}
                      </button>
                    )}
                    {batchFindPrefix !== '' && (
                      <button
                        type="button"
                        onClick={() => setBatchFindPrefix('')}
                        className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-300 hover:text-white"
                        title="清空原前缀，直接在模型名最前面加上「修改为」"
                      >
                        清空原前缀（直接加）
                      </button>
                    )}
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <label className="text-[11px] text-slate-300 whitespace-nowrap">原来的左侧前缀:</label>
                    <input
                      type="text"
                      value={batchFindPrefix}
                      onChange={(e) => setBatchFindPrefix(e.target.value)}
                      placeholder="留空=直接加到开头"
                      className="w-36 rounded border border-slate-700 bg-[#0a0f1a] px-2 py-1 font-mono text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
                    />
                    <ArrowRight className="h-3.5 w-3.5 text-slate-500 shrink-0" />
                    <label className="text-[11px] text-slate-300 whitespace-nowrap">修改为:</label>
                    <input
                      type="text"
                      value={batchReplacePrefix}
                      onChange={(e) => setBatchReplacePrefix(e.target.value)}
                      placeholder="如 wb_（留空=删掉原前缀）"
                      className="w-40 rounded border border-slate-700 bg-[#0a0f1a] px-2 py-1 font-mono text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
                    />
                    <ActionBtn
                      variant="primary"
                      loading={routeBusy}
                      onClick={() => runBatch('rename_prefix', { find_prefix: batchFindPrefix, replace_prefix: batchReplacePrefix }, '已批量修改左侧模型名前缀')}
                    >
                      批量改名
                    </ActionBtn>
                  </div>
                  {prefixPreview && (
                    <div className="text-[11px]">
                      {prefixPreview.matchedCount === 0 && batchFindPrefix ? (
                        <span className="text-amber-300">
                          提示：当前勾选的 {prefixPreview.total} 条路由均不以「<code className="font-mono">{batchFindPrefix}</code>」开头（首条为 <code className="font-mono">{prefixPreview.sampleName}</code>），点「批量改名」不会生效
                        </span>
                      ) : (!batchFindPrefix && !batchReplacePrefix) ? (
                        <span className="text-slate-400">
                          说明：「原来的左侧前缀」留空表示直接在开头加前缀；「修改为」留空表示去掉原前缀
                        </span>
                      ) : (
                        <span className="text-emerald-300/90">
                          改名预览（{prefixPreview.matchedCount}/{prefixPreview.total} 条匹配）：<code className="font-mono text-slate-300">{prefixPreview.sampleName}</code> → <code className="font-mono text-emerald-200">{prefixPreview.nextName}</code>
                        </span>
                      )}
                    </div>
                  )}
                </div>
              </div>
              {lastClientSync && (
                <div className="rounded-lg border border-cyan-500/30 bg-[#090d16] px-2.5 py-1.5 text-[11px] text-cyan-200/90">
                  {formatClientSyncSummary(lastClientSync) || '客户端目录同步完成'}
                </div>
              )}
            </div>
          )}

          {/* Tier Filter Chips */}
          <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
            {[
              { id: 'all', label: `全部分级 (${tierCounts.all})`, activeCls: 'border-cyan-400 bg-cyan-500/20 text-cyan-100' },
              { id: 'free_0cr', label: `🟢 Free·0积分 (${tierCounts.free_0cr})`, activeCls: 'border-emerald-400 bg-emerald-500/20 text-emerald-100' },
              { id: 'free_zero_rate', label: `🩵 x0.00需有积分 (${tierCounts.free_zero_rate})`, activeCls: 'border-teal-400 bg-teal-500/20 text-teal-100' },
              { id: 'free_pool', label: `🆓 新免费池:8048 (${tierCounts.free_pool})`, activeCls: 'border-emerald-400 bg-emerald-500/20 text-emerald-100' },
              { id: 'credits', label: `🔵 积分可用 (${tierCounts.credits})`, activeCls: 'border-sky-400 bg-sky-500/20 text-sky-100' },
              { id: 'pro_required', label: `🟣 需Pro/高级付费 (${tierCounts.pro_required})`, activeCls: 'border-purple-400 bg-purple-500/20 text-purple-100' },
              { id: 'unavailable', label: `⚠️ 上游异常 (${tierCounts.unavailable})`, activeCls: 'border-amber-400 bg-amber-500/20 text-amber-100' },
              { id: 'codex_pool', label: `⚡ Codex独立池 (${tierCounts.codex_pool})`, activeCls: 'border-cyan-400 bg-cyan-500/20 text-cyan-100' },
            ].map((opt) => (
              <button
                key={opt.id}
                type="button"
                onClick={() => setTierFilter(opt.id)}
                className={`rounded-md border px-2 py-0.5 transition ${
                  tierFilter === opt.id ? opt.activeCls : 'border-slate-700/80 bg-[#090d16] text-slate-400 hover:text-slate-200'
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>

          <div className="rounded-lg border border-slate-800/80 bg-[#090d16]/70 px-3 py-1.5 text-[11px] text-slate-400">
            💡 用法：勾选左侧复选框（或点上方「选 Free 模型 / 选可用(去Pro)」）→ 点「仅展示已勾选」，即可让网关与 Codex/Cursor 等软件只展示你选中的模型；右侧「停用/启用」可单条开关。
          </div>

          {/* Editable Routes Table */}
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs border-collapse">
              <thead>
                <tr className="border-b border-slate-800 text-[11px] text-slate-400">
                  <th className="py-2 pr-2 w-7">
                    <button
                      type="button"
                      onClick={selectFilteredRoutes}
                      title="全选 / 取消全选当前筛选结果"
                      className="text-slate-400 hover:text-cyan-300"
                    >
                      {allFilteredSelected ? <CheckSquare className="h-4 w-4 text-cyan-300" /> : <Square className="h-4 w-4" />}
                    </button>
                  </th>
                  <th className="py-2 pr-3 font-medium">左侧 · 客户端可见模型名（用户软件中看到）</th>
                  <th className="py-2 px-2 font-medium">右侧 · 路由目标账号池 &amp; 实际发往上游模型</th>
                  <th className="py-2 px-2 font-medium">状态 / 计费门槛</th>
                  <th className="py-2 pl-2 font-medium text-right">编辑与操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {routes.map((r) => {
                  const id = rowIdOf(r);
                  const isEditing = editingRowId === id;
                  const isSelected = selectedIds.has(id);
                  const isCx = r.pool === 'codex';
                  const isDisabled = r.enabled === false;
                  const isLegacy = r.route_kind === 'legacy';
                  const meta = resolveRouteTier(r);
                  return (
                    <tr
                      key={id}
                      className={`hover:bg-slate-900/40 ${isDisabled ? 'opacity-60' : ''} ${isSelected ? 'bg-cyan-500/5' : ''}`}
                      title={r.tested_basis || meta.shortNote}
                    >
                      <td className="py-2 pr-2 align-top">
                        {!isLegacy && (
                          <button
                            type="button"
                            onClick={() => toggleSelectRow(r)}
                            className="mt-0.5 text-slate-400 hover:text-cyan-300"
                          >
                            {isSelected ? <CheckSquare className="h-4 w-4 text-cyan-300" /> : <Square className="h-4 w-4" />}
                          </button>
                        )}
                      </td>

                      <td className="py-2 pr-3 align-top">
                        {isEditing && editDraft ? (
                          <div className="space-y-1">
                            <input
                              type="text"
                              value={editDraft.client_model}
                              onChange={(e) => setEditDraft((p) => ({ ...p, client_model: e.target.value }))}
                              className="w-60 rounded border border-cyan-500/60 bg-[#090d16] px-2 py-1 font-mono text-xs text-slate-100 focus:outline-none"
                            />
                            <input
                              type="text"
                              value={editDraft.note}
                              onChange={(e) => setEditDraft((p) => ({ ...p, note: e.target.value }))}
                              placeholder="可选备注..."
                              className="w-60 rounded border border-slate-700 bg-[#090d16] px-2 py-0.5 text-[11px] text-slate-300 focus:outline-none"
                            />
                          </div>
                        ) : (
                          <div className="space-y-0.5">
                            <div className="flex flex-wrap items-center gap-1.5 font-mono font-medium">
                              <span className={`${isDisabled ? 'line-through text-slate-500' : isCx ? 'text-cyan-300' : 'text-emerald-300'}`}>
                                {r.client_model}
                              </span>
                              {r.route_kind === 'custom' && (
                                <span className="rounded border border-cyan-500/40 bg-cyan-500/15 px-1.5 py-0.2 text-[10px] font-sans text-cyan-200">自定义</span>
                              )}
                              {r.route_kind === 'builtin' && r.is_overridden && (
                                <span className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.2 text-[10px] font-sans text-amber-200">已改映射</span>
                              )}
                              {isDisabled && (
                                <span className="rounded border border-rose-500/40 bg-rose-500/15 px-1.5 py-0.2 text-[10px] font-sans text-rose-200">已禁用</span>
                              )}
                            </div>
                            <div className="text-[10px] text-slate-500 font-mono">
                              {r.default_client_model && r.default_client_model !== r.client_model
                                ? `原名: ${r.default_client_model}`
                                : (r.aliases || []).length > 0 ? `别名: ${(r.aliases || []).join(', ')}` : (r.note || '')}
                            </div>
                          </div>
                        )}
                      </td>

                      <td className="py-2 px-2 align-top">
                        {isEditing && editDraft ? (
                          <TargetPoolModelEditor
                            pool={editDraft.pool}
                            upstreamModel={editDraft.upstream_model}
                            upstreamCatalog={upstreamCatalog}
                            onChangePool={(pool, defUp) => setEditDraft((p) => ({ ...p, pool, upstream_model: defUp }))}
                            onChangeUpstream={(upstream_model) => setEditDraft((p) => ({ ...p, upstream_model }))}
                          />
                        ) : (
                          <div className="space-y-0.5">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] ${
                                isCx
                                  ? 'border-cyan-500/35 bg-cyan-500/10 text-cyan-200'
                                  : FREE_POOL_META[r.pool]
                                    ? FREE_POOL_META[r.pool].cls
                                    : 'border-emerald-500/35 bg-emerald-500/10 text-emerald-200'
                              }`}>
                                {isCx ? 'Codex 池 (:8047)' : (FREE_POOL_META[r.pool]?.label || 'WorkBuddy 池 (:8046)')}
                              </span>
                              <ArrowRight className="h-3 w-3 text-slate-500" />
                              <span className="font-mono text-slate-100">{r.upstream_model}</span>
                            </div>
                            {r.route_kind === 'builtin' && r.is_overridden && (r.default_pool !== r.pool || r.default_upstream_model !== r.upstream_model) && (
                              <div className="text-[10px] text-slate-500 font-mono">
                                原路由: {r.default_pool} → {r.default_upstream_model}
                              </div>
                            )}
                          </div>
                        )}
                      </td>

                      <td className="py-2 px-2 text-[11px] text-slate-300 align-top">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className={`inline-flex items-center rounded border px-1.5 py-0.5 text-[10px] font-medium ${meta.cls}`}>
                            {meta.badge}
                          </span>
                          {r.support_label && (
                            <span className={`inline-flex items-center rounded border px-1.5 py-0.5 text-[10px] font-medium ${
                              r.support_status === 'unsupported' || r.support_status === 'disabled'
                                ? 'border-rose-500/40 bg-rose-500/15 text-rose-200'
                                : r.support_status === 'congested'
                                  ? 'border-amber-500/40 bg-amber-500/15 text-amber-200'
                                  : r.support_status === 'pending_login'
                                    ? 'border-slate-700 bg-slate-900 text-slate-400'
                                    : 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200'
                            }`}>
                              {r.support_label}
                            </span>
                          )}
                          {r.credits && FREE_POOL_META[r.pool] && (
                            <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-emerald-200 tabular-nums">
                              {r.credits}
                            </span>
                          )}
                          <span className="text-[10px] text-slate-500 tabular-nums">{Math.round((r.context_window || 128000) / 1000)}k</span>
                          {r.codex_alternative && r.pool !== 'codex' && (
                            <button
                              type="button"
                              onClick={() => mutateRoutes({
                                action: 'save_row',
                                route_kind: r.route_kind || 'builtin',
                                route_key: r.route_key || r.client_model,
                                client_model: r.client_model,
                                pool: 'codex',
                                upstream_model: r.upstream_model,
                                enabled: true,
                              }, `已将 ${r.client_model} 一键重定向至 Codex 池`)}
                              className="rounded border border-cyan-500/40 bg-cyan-500/10 px-1.5 py-0.5 font-mono text-[10px] text-cyan-200 hover:bg-cyan-500/20"
                              title="点击一键把此模型重定向到 Codex 池 (:8047)"
                            >
                              一键切 Codex
                            </button>
                          )}
                        </div>
                        <div className="mt-0.5 text-[10px] text-slate-500">
                          {r.quota_label ? `${r.quota_label} · ` : ''}{r.note || r.tested_basis || meta.shortNote}
                        </div>
                      </td>

                      <td className="py-2 pl-2 text-right align-top">
                        {isEditing ? (
                          <div className="inline-flex items-center gap-1">
                            <button
                              type="button"
                              disabled={routeBusy}
                              onClick={saveEditRow}
                              className="inline-flex items-center gap-1 rounded border border-emerald-500/50 bg-emerald-500/20 px-2 py-1 text-[10px] font-medium text-emerald-200 hover:bg-emerald-500/30"
                            >
                              <Check className="h-3 w-3" /> 保存
                            </button>
                            <button
                              type="button"
                              onClick={() => { setEditingRowId(''); setEditDraft(null); }}
                              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[10px] text-slate-300 hover:text-white"
                            >
                              <X className="h-3 w-3" /> 取消
                            </button>
                          </div>
                        ) : (
                          <div className="inline-flex flex-wrap items-center justify-end gap-1">
                            {!isLegacy && (
                              <>
                                <button
                                  type="button"
                                  disabled={routeBusy}
                                  onClick={() => mutateRoutes({
                                    action: 'save_row',
                                    route_kind: r.route_kind || 'builtin',
                                    route_key: r.route_key || r.client_model,
                                    client_model: r.client_model,
                                    pool: r.pool,
                                    upstream_model: r.upstream_model,
                                    enabled: isDisabled,
                                    note: r.note || '',
                                  }, isDisabled ? `已启用 ${r.client_model}` : `已禁用 ${r.client_model}`)}
                                  className={`inline-flex items-center gap-0.5 rounded border px-1.5 py-0.5 text-[10px] ${
                                    isDisabled
                                      ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-200'
                                      : 'border-slate-700 bg-slate-900 text-slate-300 hover:border-amber-500/50'
                                  }`}
                                  title={isDisabled ? '点击启用并在 /v1/models 暴露' : '点击禁用并从 /v1/models 隐藏'}
                                >
                                  <Power className="h-2.5 w-2.5" /> {isDisabled ? '启用' : '停用'}
                                </button>
                                <button
                                  type="button"
                                  onClick={() => startEditRow(r)}
                                  className="inline-flex items-center gap-0.5 rounded border border-cyan-500/40 bg-cyan-500/10 px-1.5 py-0.5 text-[10px] text-cyan-200 hover:bg-cyan-500/20"
                                >
                                  <Pencil className="h-2.5 w-2.5" /> 编辑
                                </button>
                                <button
                                  type="button"
                                  onClick={() => startCloneAlias(r)}
                                  className="inline-flex items-center gap-0.5 rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-300 hover:border-cyan-500/50"
                                  title="以此路由的目标为模板，新增一条自定义左侧别名"
                                >
                                  <Plus className="h-2.5 w-2.5" /> 别名
                                </button>
                              </>
                            )}
                            <button
                              type="button"
                              onClick={() => copyText(r.client_model, r.client_model)}
                              className="inline-flex items-center gap-0.5 rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-300 hover:border-cyan-500/50"
                            >
                              <Copy className="h-2.5 w-2.5" /> 复制
                            </button>
                            {r.route_kind === 'custom' && (
                              <button
                                type="button"
                                disabled={routeBusy}
                                onClick={() => mutateRoutes({ action: 'delete_custom', route_key: r.route_key }, `已删除自定义路由 ${r.client_model}`)}
                                className="inline-flex items-center gap-0.5 rounded border border-rose-500/40 bg-rose-500/10 px-1.5 py-0.5 text-[10px] text-rose-200 hover:bg-rose-500/20"
                              >
                                <Trash2 className="h-2.5 w-2.5" /> 删除
                              </button>
                            )}
                            {r.route_kind === 'builtin' && r.is_overridden && (
                              <button
                                type="button"
                                disabled={routeBusy}
                                onClick={() => mutateRoutes({ action: 'reset_row', route_kind: 'builtin', route_key: r.route_key }, `已恢复 ${r.default_client_model || r.route_key} 默认路由`)}
                                className="inline-flex items-center gap-0.5 rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 text-[10px] text-amber-200 hover:bg-amber-500/20"
                              >
                                <RotateCcw className="h-2.5 w-2.5" /> 还原
                              </button>
                            )}
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })}
                {routes.length === 0 && (
                  <tr>
                    <td colSpan={5} className="py-6 text-center text-slate-500">暂无匹配的模型映射记录</td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </CollapsibleMenu>

        {/* Menu 2: Prefix Routing Rules & Model Tier Breakdown */}
        <CollapsibleMenu
          open={openMenus.rules}
          onToggle={() => toggleMenu('rules')}
          icon={ShieldCheck}
          title="前缀分流规则与模型可用分级说明"
          badges={[
            { text: `${rules.length} 条分流规则` },
            { text: '4 级实测门槛' },
            (wbAcctTiers.pro_paid_accounts ?? 0) === 0
              ? { text: '无正式Pro号 (16模型11158)', cls: 'border-purple-500/35 bg-purple-500/10 text-purple-200' }
              : null,
          ]}
        >
          {rules.length > 0 && (
            <div className="space-y-2">
              <div className="text-xs font-semibold text-slate-200">前缀路由与兼容规则</div>
              <div className="grid grid-cols-1 gap-2 md:grid-cols-3 text-xs">
                {rules.map((r) => (
                  <div key={r.pattern} className="rounded-lg border border-slate-800 bg-[#090d16] p-2.5 space-y-1">
                    <div className="font-mono text-cyan-300">{r.pattern}</div>
                    <div className="text-[11px] text-slate-400">{r.desc}</div>
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className="space-y-2 pt-1">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <span className="inline-flex items-center gap-1.5 font-semibold text-slate-200">
                <Sparkles className="h-3.5 w-3.5 text-emerald-400" />
                WorkBuddy 模型等级实测分类（点击卡片直接筛选并展开上方映射表）
              </span>
              <div className="flex flex-wrap items-center gap-1.5 text-[11px] tabular-nums">
                <span className="rounded border border-slate-700 bg-[#090d16] px-2 py-0.5 text-slate-300">
                  Free {wbAcctTiers.free_accounts ?? '-'} · Trial(体验Pro) {wbAcctTiers.trial_accounts ?? '-'} · 正式Pro {wbAcctTiers.pro_paid_accounts ?? 0}
                </span>
                {(wbAcctTiers.pro_paid_accounts ?? 0) === 0 && (
                  <span className="inline-flex items-center gap-1 rounded border border-purple-500/35 bg-purple-500/15 px-2 py-0.5 text-purple-200">
                    <Lock className="h-3 w-3" /> 无正式Pro号：16个Pro模型会报 11158
                  </span>
                )}
              </div>
            </div>

            <div className="grid grid-cols-1 gap-2 md:grid-cols-2 xl:grid-cols-4 text-xs">
              {[
                {
                  id: 'free_0cr',
                  title: '🟢 免费 · 0积分直通',
                  count: tierCounts.free_0cr,
                  cls: 'border-emerald-500/30 text-emerald-300 hover:border-emerald-400/60',
                  activeCls: 'border-emerald-400 bg-emerald-500/15',
                  desc: '仅 hy4flash-free。Free/Trial 0分亦可 200 OK，无积分时网关自动兜底。',
                },
                {
                  id: 'free_zero_rate',
                  title: '🩵 0倍率 · 需余额>0',
                  count: tierCounts.free_zero_rate,
                  cls: 'border-teal-500/30 text-teal-300 hover:border-teal-400/60',
                  activeCls: 'border-teal-400 bg-teal-500/15',
                  desc: 'deepseek-v4.1-flash (x0.00)。不扣积分倍率，0分号会报 14018，需账户余额>0。',
                },
                {
                  id: 'credits',
                  title: '🔵 积分可用 (Free/Trial)',
                  count: tierCounts.credits,
                  cls: 'border-sky-500/30 text-sky-300 hover:border-sky-400/60',
                  activeCls: 'border-sky-400 bg-sky-500/15',
                  desc: 'hy4/minimax/glm/step/kimi-k3/max-model，有积分即可调用。',
                },
                {
                  id: 'pro_required',
                  title: '🟣 需正式 Pro / 付费号',
                  count: tierCounts.pro_required,
                  cls: 'border-purple-500/30 text-purple-300 hover:border-purple-400/60',
                  activeCls: 'border-purple-400 bg-purple-500/15',
                  desc: 'GPT/Gemini/Grok 等在 WorkBuddy 均报 11158；可在映射表中一键或批量切走 codex_*。',
                },
              ].map((card) => (
                <button
                  key={card.id}
                  type="button"
                  onClick={() => jumpToTierRoutes(card.id)}
                  className={`text-left rounded-lg border p-2.5 space-y-1 transition ${
                    tierFilter === card.id ? card.activeCls : `${card.cls} bg-[#090d16]`
                  }`}
                >
                  <div className="flex items-center justify-between">
                    <span className="font-semibold">{card.title}</span>
                    <span className="font-mono">{card.count} 个</span>
                  </div>
                  <p className="text-[11px] text-slate-400">{card.desc}</p>
                </button>
              ))}
            </div>
          </div>
        </CollapsibleMenu>

        {/* Menu 3: Client Setup & One-Click CLI Commands */}
        <CollapsibleMenu
          open={openMenus.clients}
          onToggle={() => toggleMenu('clients')}
          icon={Terminal}
          title="客户端一键接入与 CLI 命令"
          badges={[{ text: 'Codex CLI / Cursor / Claude Code' }]}
        >
          <div className="grid grid-cols-1 gap-2.5 md:grid-cols-3 text-xs">
            <div className="rounded-lg border border-slate-800 bg-[#090d16] p-3 space-y-2">
              <div className="font-semibold text-cyan-300">Codex CLI · 走 Codex 池</div>
              <div className="rounded border border-slate-800 bg-[#060911] px-2.5 py-1.5 font-mono text-slate-200 break-all">
                codex -m {firstCxClientModel}
              </div>
              <button
                type="button"
                onClick={() => copyText(`codex -m ${firstCxClientModel}`, 'Codex 走 Codex池 命令')}
                className="inline-flex items-center gap-1 rounded border border-cyan-500/35 bg-cyan-500/10 px-2 py-1 text-[11px] text-cyan-200 hover:bg-cyan-500/20"
              >
                <Copy className="h-3 w-3" /> 复制命令
              </button>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#090d16] p-3 space-y-2">
              <div className="font-semibold text-emerald-300">Codex CLI · 走 WorkBuddy 池</div>
              <div className="rounded border border-slate-800 bg-[#060911] px-2.5 py-1.5 font-mono text-slate-200 break-all">
                codex -m {firstWbClientModel}
              </div>
              <button
                type="button"
                onClick={() => copyText(`codex -m ${firstWbClientModel}`, 'Codex 走 WorkBuddy池 命令')}
                className="inline-flex items-center gap-1 rounded border border-emerald-500/35 bg-emerald-500/10 px-2 py-1 text-[11px] text-emerald-200 hover:bg-emerald-500/20"
              >
                <Copy className="h-3 w-3" /> 复制命令
              </button>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#090d16] p-3 space-y-2">
              <div className="font-semibold text-slate-200">全网客户端探测与一键同步 ({enabledGatewayTotal}/{allGatewayTotal} 模型)</div>
              <div className="text-[11px] text-slate-400 space-y-1.5">
                <div>支持跨主机探测 ThinkBook、win-omen (Windows)、Leishen、算力机上已安装的 Cursor / VS Code / Codex / Claude Code / WorkBuddy / Antigravity / Cherry Studio，并标明各自所属主机后批量同步。</div>
                <button
                  type="button"
                  onClick={openClientSyncModal}
                  className="inline-flex items-center gap-1 rounded border border-cyan-500/40 bg-cyan-500/15 px-2.5 py-1 text-[11px] font-medium text-cyan-200 hover:bg-cyan-500/25"
                >
                  <Monitor className="h-3 w-3" /> 打开全网 App 探测与同步面板
                </button>
              </div>
            </div>
          </div>
        </CollapsibleMenu>

        {/* Menu 4: Per-Account Quota & Call Usage Details */}
        <CollapsibleMenu
          open={openMenus.accounts}
          onToggle={() => toggleMenu('accounts')}
          icon={Activity}
          title="各账号额度与网关调用明细"
          badges={[
            { text: `共 ${allAccountRows.length} 条记录`, cls: 'border-slate-700 bg-[#090d16] text-slate-200' },
            { text: `已使用 ${usedAccountCount}`, cls: 'border-emerald-500/35 bg-emerald-500/10 text-emerald-200' },
            wbUsageSummary.total_credits_remaining !== undefined
              ? { text: `WB 剩 ${wbUsageSummary.total_credits_remaining}/${wbUsageSummary.total_credits ?? '-'}` }
              : null,
          ]}
          subtitle="（同「账号池中心」，默认收起以免干扰路由视图）"
        >
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="text-slate-400">
              统计每次经 <code className="font-mono text-slate-300">:8046 / :8047</code> 路由的累计调用次数、Token 用量与账号实时额度（WorkBuddy 统计含历史账号）。
            </span>
            <div className="flex flex-wrap items-center gap-2">
              <ActionBtn onClick={() => onNavigate?.('pools', 'workbuddy')}>
                <Database className="h-3.5 w-3.5" /> 前往账号池中心
              </ActionBtn>
              <ActionBtn onClick={() => refreshQuotas('all')} loading={refreshingQuota === 'all'}>
                <Coins className="h-3.5 w-3.5" /> 刷新全部实时额度
              </ActionBtn>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-2.5 md:grid-cols-3 text-xs">
            <div className="rounded-lg border border-emerald-500/25 bg-[#090d16] p-3 flex flex-wrap items-center justify-between gap-2">
              <div className="space-y-1">
                <div className="flex items-center gap-2">
                  <span className="font-semibold text-emerald-300">WorkBuddy 统计账号 &amp; 积分</span>
                  <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[10px] text-emerald-200 tabular-nums">
                    已用到 {wbUsageSummary.used_accounts ?? 0}/{wbUsageSummary.total_accounts ?? 0}（含历史）
                  </span>
                </div>
                <div className="text-[11px] text-slate-400 tabular-nums">
                  累计路由 <strong className="text-slate-200">{wbUsageSummary.total_calls ?? 0}</strong> 次（24h: {wbUsageSummary.calls_24h ?? 0} · 7d: {wbUsageSummary.calls_7d ?? 0}）
                  · 剩余积分 <strong className="text-emerald-300">{wbUsageSummary.total_credits_remaining ?? '-'}</strong> / {wbUsageSummary.total_credits ?? '-'}
                </div>
              </div>
              <button
                type="button"
                onClick={() => refreshQuotas('workbuddy')}
                disabled={Boolean(refreshingQuota)}
                className="rounded border border-emerald-500/35 bg-emerald-500/10 px-2 py-1 text-[11px] text-emerald-200 hover:bg-emerald-500/20 disabled:opacity-50"
              >
                {refreshingQuota === 'workbuddy' ? '刷新中...' : '只刷 WorkBuddy 积分'}
              </button>
            </div>

            <div className="rounded-lg border border-cyan-500/25 bg-[#090d16] p-3 flex flex-wrap items-center justify-between gap-2">
              <div className="space-y-1">
                <div className="flex items-center gap-2">
                  <span className="font-semibold text-cyan-300">Codex 统计账号 &amp; 配额</span>
                  <span className="rounded bg-cyan-500/15 px-1.5 py-0.5 font-mono text-[10px] text-cyan-200 tabular-nums">
                    已用到 {cxUsageSummary.used_accounts ?? 0}/{cxUsageSummary.total_accounts ?? 0} · 未用 {cxUsageSummary.unused_accounts ?? 0}
                  </span>
                </div>
                <div className="text-[11px] text-slate-400 tabular-nums">
                  累计路由 <strong className="text-slate-200">{cxUsageSummary.total_calls ?? 0}</strong> 次（24h: {cxUsageSummary.calls_24h ?? 0} · Token {fmtTokens(cxUsageSummary.total_tokens || 0)}）
                  · 实时配额已查 <strong className="text-cyan-300">{cxUsageSummary.quota_fetched_accounts ?? 0}</strong>/{cxUsageSummary.total_accounts ?? 0}
                </div>
              </div>
              <button
                type="button"
                onClick={() => refreshQuotas('codex')}
                disabled={Boolean(refreshingQuota)}
                className="rounded border border-cyan-500/35 bg-cyan-500/10 px-2 py-1 text-[11px] text-cyan-200 hover:bg-cyan-500/20 disabled:opacity-50"
              >
                {refreshingQuota === 'codex' ? '查询中...' : '只查 Codex 实时配额'}
              </button>
            </div>

            {(() => {
              const fps = data?.account_usage?.free_pools_summary || {};
              const om = data?.account_usage?.onemin || {};
              const ais = data?.account_usage?.aistudio || {};
              return (
                <div className="rounded-lg border border-teal-500/25 bg-[#090d16] p-3 flex flex-wrap items-center justify-between gap-2">
                  <div className="space-y-1">
                    <div className="flex items-center gap-2">
                      <span className="font-semibold text-teal-300">6 个免费池 (:8048) 额度</span>
                      <span className="rounded bg-teal-500/15 px-1.5 py-0.5 font-mono text-[10px] text-teal-200 tabular-nums">
                        就绪 {fps.available_accounts ?? 0}/{fps.total_accounts ?? freePoolAccountRows.length}
                      </span>
                    </div>
                    <div className="text-[11px] text-slate-400 tabular-nums">
                      1min 剩 <strong className="text-emerald-300">{om.total_credits_remaining ?? '-'}</strong>/{om.total_credits ?? '-'}
                      {' · '}AI Studio <strong className="text-sky-300">{ais.accounts_with_quota ?? 0}</strong> Key 有效
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => refreshQuotas('free_pools')}
                    disabled={Boolean(refreshingQuota)}
                    className="rounded border border-teal-500/35 bg-teal-500/10 px-2 py-1 text-[11px] text-teal-200 hover:bg-teal-500/20 disabled:opacity-50"
                  >
                    {refreshingQuota === 'free_pools' ? '刷新中...' : '只刷 6 个免费池'}
                  </button>
                </div>
              );
            })()}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <div className="flex rounded-lg border border-slate-800 bg-[#090d16] p-0.5">
                {[
                  { id: 'all', label: `全部池 (${allAccountRows.length})` },
                  { id: 'codex', label: `Codex (${(cxUsageSummary.accounts || []).length})` },
                  { id: 'free_pools', label: `新免费池:8048 (${freePoolAccountRows.length})` },
                  { id: 'workbuddy', label: `WorkBuddy (${(wbUsageSummary.accounts || []).length})` },
                ].map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    onClick={() => setAcctPoolFilter(opt.id)}
                    className={`rounded-md px-2.5 py-1 transition ${
                      acctPoolFilter === opt.id ? 'bg-cyan-500/20 text-cyan-200' : 'text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>

              <div className="flex flex-wrap gap-1.5">
                {[
                  { id: 'all', label: '全部状态' },
                  { id: 'used', label: '✅ 已用到 (>0次)' },
                  { id: 'unused', label: '⚪ 尚未使用 (0次)' },
                  { id: 'limited', label: '⚠️ 冷却/耗尽/受限' },
                ].map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    onClick={() => setAcctUsageFilter(opt.id)}
                    className={`rounded-md border px-2 py-1 text-[11px] transition ${
                      acctUsageFilter === opt.id
                        ? 'border-cyan-400 bg-cyan-500/15 text-cyan-200'
                        : 'border-slate-700/80 bg-[#090d16] text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
              <input
                type="text"
                value={acctQuery}
                onChange={(e) => setAcctQuery(e.target.value)}
                placeholder="搜账号 / 邮箱 / 节点..."
                className="w-56 rounded-lg border border-slate-700 bg-[#090d16] pl-8 pr-3 py-1.5 text-xs text-slate-200 placeholder-slate-500 focus:border-cyan-500 focus:outline-none"
              />
            </div>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs border-collapse">
              <thead>
                <tr className="border-b border-slate-800 text-[11px] text-slate-400">
                  <th className="py-2 pr-3 font-medium">池 / 账号 &amp; 独立出口</th>
                  <th className="py-2 px-2 font-medium">状态 &amp; 套餐</th>
                  <th className="py-2 px-2 font-medium">真实额度 / 配额窗口</th>
                  <th className="py-2 px-2 font-medium">网关调用次数（是否用到）</th>
                  <th className="py-2 pl-2 font-medium text-right">Token / 最近使用</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {filteredAccountRows.map((row) => {
                  const isCx = row.pool === 'codex';
                  const fpMeta = FREE_POOL_META[row.pool] || null;
                  const isFreePool = Boolean(fpMeta);
                  const cr = row.credits;
                  const q = row.quota;
                  const used = Number(row.calls_total || 0) > 0;
                  const remPct = cr && cr.total > 0 && cr.remaining !== null && cr.remaining !== undefined ? Math.max(0, Math.min(100, (Number(cr.remaining || 0) / Number(cr.total)) * 100)) : 0;
                  const pw = q?.primary_window;
                  const sw = q?.secondary_window;
                  const pwPct = pw && pw.used_percent !== undefined ? Math.max(0, Math.min(100, Number(pw.used_percent))) : null;
                  const swPct = sw && sw.used_percent !== undefined ? Math.max(0, Math.min(100, Number(sw.used_percent))) : null;
                  return (
                    <tr key={`${row.pool}-${row.account}`} className="hover:bg-slate-900/40" title={row.last_error || ''}>
                      <td className="py-2 pr-3">
                        <div className="flex items-center gap-1.5">
                          <span className={`rounded border px-1.5 py-0.5 text-[10px] font-mono ${
                            isCx
                              ? 'border-cyan-500/40 bg-cyan-500/10 text-cyan-200'
                              : isFreePool
                                ? fpMeta.cls
                                : 'border-emerald-500/40 bg-emerald-500/10 text-emerald-200'
                          }`}>
                            {isCx ? 'Codex' : (isFreePool ? fpMeta.shortLabel : 'WorkBuddy')}
                          </span>
                          <span className="font-mono font-semibold text-slate-100">{row.account}</span>
                          {row.proxy_port > 0 && (
                            <span className="rounded bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-slate-400">:{row.proxy_port}</span>
                          )}
                        </div>
                        <div className="mt-0.5 text-[11px] text-slate-400 truncate max-w-[260px]" title={`${row.email} | ${row.proxy_node}`}>
                          {row.email || '-'} {row.proxy_node ? `· ${row.proxy_node}` : ''}
                        </div>
                      </td>

                      <td className="py-2 px-2">
                        <div className="flex flex-wrap items-center gap-1">
                          <StatusBadge
                            status={row.available ? 'active' : (row.status === 'restricted_403' || row.status?.includes('invalid') ? 'offline' : 'cooldown')}
                            label={
                              row.available
                                ? '可用'
                                : row.credits_exhausted_sec > 0
                                  ? `0积分(${fmtDur(row.credits_exhausted_sec)})`
                                  : row.cooldown_remaining_sec > 0
                                    ? `冷却(${fmtDur(row.cooldown_remaining_sec)})`
                                    : (row.status || '不可用')
                            }
                          />
                          {row.plan && (
                            <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-300">
                              {row.plan}
                            </span>
                          )}
                        </div>
                      </td>

                      <td className="py-2 px-2 min-w-[210px]">
                        {isFreePool ? (
                          cr && cr.total > 0 && cr.remaining !== null && cr.remaining !== undefined ? (
                            <div className="space-y-1">
                              <div className="flex items-center justify-between text-[11px] tabular-nums">
                                <span className={Number(cr.remaining || 0) > 0 ? 'font-semibold text-emerald-300' : 'text-amber-300'}>
                                  剩 {Number(cr.remaining).toLocaleString()} / {Number(cr.total).toLocaleString()} {cr.unit || ''}
                                </span>
                                <span className="text-[10px] text-slate-400">
                                  已用 {cr.percent_used ?? '-'}%
                                </span>
                              </div>
                              <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                                <div
                                  className={`h-full rounded-full ${Number(cr.remaining || 0) > 0 ? 'bg-emerald-400' : 'bg-amber-500/70'}`}
                                  style={{ width: `${remPct}%` }}
                                />
                              </div>
                              <div className="text-[10px] text-slate-500">
                                {cr.reset_label || cr.quota_label || '免费额度'}
                              </div>
                            </div>
                          ) : cr && (cr.api_key_valid || cr.quota_label) ? (
                            <div className="space-y-0.5 text-[11px]">
                              <div className={cr.api_key_valid ? 'text-sky-300 font-medium' : 'text-slate-300'}>
                                {cr.api_key_valid
                                  ? `Key 200 有效 · ${cr.live_models_count || '-'} 模型`
                                  : (cr.quota_label || `${row.quota_unit || '每日免费额度'}`)}
                              </div>
                              <div className="text-[10px] text-slate-500 truncate max-w-[220px]" title={cr.reset_label || cr.quota_label}>
                                {cr.reset_label || cr.quota_label || '-'}
                              </div>
                            </div>
                          ) : (
                            <span className="text-[11px] text-slate-500">未获取凭证 / 待人工登录</span>
                          )
                        ) : !isCx ? (
                          cr && cr.total !== undefined && cr.total !== null ? (
                            <div className="space-y-1">
                              <div className="flex items-center justify-between text-[11px] tabular-nums">
                                <span className={Number(cr.remaining || 0) > 0 ? 'font-semibold text-emerald-300' : 'text-amber-300'}>
                                  剩 {cr.remaining} / {cr.total} 积分
                                </span>
                                <span className="text-[10px] text-slate-400">今日-{cr.used_today ?? 0}</span>
                              </div>
                              <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                                <div
                                  className={`h-full rounded-full ${Number(cr.remaining || 0) > 0 ? 'bg-emerald-400' : 'bg-amber-500/70'}`}
                                  style={{ width: `${remPct}%` }}
                                />
                              </div>
                              <div className="text-[10px] text-slate-500">
                                {cr.next_reset_str ? `重置: ${cr.next_reset_str}` : '已读缓存'}
                                {cr.today_checked_in ? ' · 今日已签到' : ''}
                              </div>
                            </div>
                          ) : (
                            <span className="text-[11px] text-slate-500">未拉取积分（点右上刷新）</span>
                          )
                        ) : (
                          q && q.ok ? (
                            <div className="space-y-1">
                              {pwPct !== null && (
                                <div>
                                  <div className="flex items-center justify-between text-[11px] tabular-nums">
                                    <span className={q.limit_reached ? 'text-rose-300 font-semibold' : 'text-cyan-200'}>
                                      {fmtWindowLabel(pw.limit_window_seconds)}：已用 {pwPct}%
                                    </span>
                                    <span className="text-[10px] text-slate-400">
                                      {pw.reset_after_seconds ? `${fmtDur(pw.reset_after_seconds)}后重置` : ''}
                                    </span>
                                  </div>
                                  <div className="mt-0.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                                    <div
                                      className={`h-full rounded-full ${pwPct >= 90 ? 'bg-rose-400' : pwPct >= 60 ? 'bg-amber-400' : 'bg-cyan-400'}`}
                                      style={{ width: `${pwPct}%` }}
                                    />
                                  </div>
                                </div>
                              )}
                              {swPct !== null && (
                                <div className="text-[10px] text-slate-400 tabular-nums">
                                  {fmtWindowLabel(sw.limit_window_seconds)}：已用 {swPct}%
                                  {sw.reset_after_seconds ? `（${fmtDur(sw.reset_after_seconds)}后重置）` : ''}
                                </div>
                              )}
                              {pwPct === null && swPct === null && (
                                <span className="text-[11px] text-cyan-200">{q.allowed ? '配额正常 (allowed)' : '受限'}</span>
                              )}
                            </div>
                          ) : (
                            <span className="text-[11px] text-slate-500" title={q?.last_refresh_error || ''}>
                              {q?.last_refresh_error ? `查询失败: ${q.last_refresh_error.slice(0, 40)}` : '未查实时配额（点「只查 Codex」）'}
                            </span>
                          )
                        )}
                      </td>

                      <td className="py-2 px-2">
                        <div className="flex items-center gap-1.5 tabular-nums">
                          <span className={`inline-flex items-center rounded border px-1.5 py-0.5 text-[11px] font-semibold ${
                            used
                              ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200'
                              : 'border-slate-700 bg-slate-900 text-slate-400'
                          }`}>
                            {used ? `已使用 · ${row.calls_total} 次` : '未使用 · 0 次'}
                          </span>
                        </div>
                        <div className="mt-0.5 text-[10px] text-slate-400 tabular-nums">
                          24h: {row.calls_24h || 0} · 7d: {row.calls_7d || 0} · 错: {row.errors_total || 0} · 429: {row.quota_hits_24h || 0}
                        </div>
                      </td>

                      <td className="py-2 pl-2 text-right tabular-nums">
                        <div className="text-[11px] font-mono text-slate-200" title={`输入 ${row.input_tokens || 0} / 输出 ${row.output_tokens || 0}`}>
                          {Number(row.total_tokens || 0) > 0 ? `${fmtTokens(row.total_tokens)} tok` : '-'}
                        </div>
                        <div className="text-[10px] text-slate-400">
                          {fmtTs(row.last_ok)}{row.last_model ? ` · ${row.last_model}` : ''}
                        </div>
                      </td>
                    </tr>
                  );
                })}
                {filteredAccountRows.length === 0 && (
                  <tr>
                    <td colSpan={5} className="py-6 text-center text-slate-500">暂无匹配的账号调用或额度记录</td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </CollapsibleMenu>
      </div>

      {showClientSyncModal && (() => {
        const hosts = Array.isArray(clientDiscovery?.hosts) ? clientDiscovery.hosts : [];
        const allClients = Array.isArray(clientDiscovery?.clients) ? clientDiscovery.clients : [];
        const summary = clientDiscovery?.catalog_summary || {
          enabled_count: enabledGatewayTotal,
          total_routes_count: allGatewayTotal,
          disabled_count: disabledRouteCount,
          selected_count: syncIncludeDisabled ? allGatewayTotal : enabledGatewayTotal,
          by_pool_enabled: {},
          by_pool_all: {},
        };
        const poolMap = syncIncludeDisabled ? (summary.by_pool_all || {}) : (summary.by_pool_enabled || {});
        const visibleClients = syncHostFilter === 'all'
          ? allClients
          : allClients.filter((c) => c.host_id === syncHostFilter);
        const syncableClients = allClients.filter((c) => c.syncable);
        const needsFixClients = syncableClients.filter((c) => !c.configured || c.url_mismatch);
        const selectedClientsList = syncableClients.filter((c) => selectedTargets.has(targetKey(c.host_id, c.client_id)));
        const selectedHostCount = new Set(selectedClientsList.map((c) => c.host_id)).size;
        const onlineHostCount = hosts.filter((h) => h.online).length;
        const targetSyncModelCount = Number(summary.selected_count ?? (syncIncludeDisabled ? allGatewayTotal : enabledGatewayTotal));

        function hostBadgeIcon(osName) {
          return String(osName || '').toLowerCase() === 'windows'
            ? <Laptop className="h-3.5 w-3.5 text-sky-300" />
            : <Server className="h-3.5 w-3.5 text-cyan-300" />;
        }

        function hostAccent(hid) {
          if (hid === 'thinkbook') return 'border-cyan-500/45 bg-cyan-500/15 text-cyan-200';
          if (hid === 'win-omen') return 'border-sky-500/45 bg-sky-500/15 text-sky-200';
          if (hid === 'leishen') return 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200';
          return 'border-indigo-500/45 bg-indigo-500/15 text-indigo-200';
        }

        return (
          <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-3 sm:p-5 backdrop-blur-sm">
            <div className="flex max-h-[92vh] w-full max-w-5xl flex-col rounded-2xl border border-slate-700 bg-[#0b101d] shadow-2xl overflow-hidden">
              {/* Modal Header */}
              <div className="flex items-start justify-between gap-3 border-b border-slate-800 bg-[#0f1628] px-5 py-4">
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <Monitor className="h-5 w-5 text-cyan-400" />
                    <h3 className="text-base font-semibold text-slate-100">全网客户端发现与网关模型一键同步</h3>
                    <span className="rounded border border-cyan-500/40 bg-cyan-500/15 px-2 py-0.5 font-mono text-[11px] text-cyan-200 tabular-nums">
                      待同步：{targetSyncModelCount} 个模型
                    </span>
                    {hosts.length > 0 && (
                      <span className="rounded border border-emerald-500/35 bg-emerald-500/10 px-2 py-0.5 font-mono text-[11px] text-emerald-200 tabular-nums">
                        主机在线 {onlineHostCount}/{hosts.length} · 发现软件 {allClients.length} 个
                      </span>
                    )}
                  </div>
                  <p className="text-xs text-slate-400">
                    实时探测当前网络可达主机及其已安装的 AI 编程软件/桌面客户端，标明软件所在主机与网关可达地址后一键写入全部模型。
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => setShowClientSyncModal(false)}
                  className="rounded-lg border border-slate-700 bg-slate-900 p-1.5 text-slate-400 hover:text-slate-100"
                  title="关闭弹窗"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>

              {/* Body */}
              <div className="flex-1 overflow-y-auto p-5 space-y-4">
                {/* 1. Gateway Model Inventory + Scope Toggle */}
                <div className="rounded-xl border border-slate-800 bg-[#0f1628] p-3.5 space-y-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2 text-xs">
                      <span className="font-semibold text-slate-200">网关模型清单统计：</span>
                      <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 font-mono text-emerald-200 tabular-nums">
                        已启用可用：{summary.enabled_count ?? enabledGatewayTotal} 个
                      </span>
                      <span className="rounded border border-slate-700 bg-[#090d16] px-2 py-0.5 font-mono text-slate-300 tabular-nums">
                        全路由总计：{summary.total_routes_count ?? allGatewayTotal} 个
                        {(summary.disabled_count ?? disabledRouteCount) > 0 ? `（含 ${summary.disabled_count ?? disabledRouteCount} 个已禁用）` : ''}
                      </span>
                      {Object.entries(poolMap).map(([pname, pcnt]) => (
                        <span key={pname} className="rounded border border-slate-700/80 bg-[#090d16] px-2 py-0.5 font-mono text-[11px] text-slate-300 tabular-nums">
                          {pname}: {pcnt}
                        </span>
                      ))}
                    </div>

                    <div className="flex flex-wrap items-center gap-1.5 text-xs">
                      <button
                        type="button"
                        onClick={() => {
                          setSyncIncludeDisabled(false);
                          discoverNetworkClients(false, false);
                        }}
                        className={`rounded-lg border px-2.5 py-1 transition ${
                          !syncIncludeDisabled
                            ? 'border-cyan-400 bg-cyan-500/20 text-cyan-100 font-medium'
                            : 'border-slate-700 bg-[#090d16] text-slate-400 hover:text-slate-200'
                        }`}
                      >
                        仅同步已启用 ({summary.enabled_count ?? enabledGatewayTotal}个 · 推荐)
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setSyncIncludeDisabled(true);
                          discoverNetworkClients(false, true);
                        }}
                        className={`rounded-lg border px-2.5 py-1 transition ${
                          syncIncludeDisabled
                            ? 'border-amber-400 bg-amber-500/20 text-amber-100 font-medium'
                            : 'border-slate-700 bg-[#090d16] text-slate-400 hover:text-slate-200'
                        }`}
                      >
                        同步全部路由 ({summary.total_routes_count ?? allGatewayTotal}个)
                      </button>
                    </div>
                  </div>
                </div>

                {/* 2. Network Hosts Strip */}
                <div className="space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-slate-300">网络主机探测（按主机筛选）</span>
                    <ActionBtn
                      onClick={() => discoverNetworkClients(true, syncIncludeDisabled)}
                      loading={discoverLoading}
                    >
                      <RefreshCw className="h-3.5 w-3.5 text-cyan-300" /> 重新探测全网主机与 App
                    </ActionBtn>
                  </div>

                  {discoverLoading && !clientDiscovery ? (
                    <div className="rounded-xl border border-slate-800 bg-[#090d16] px-4 py-6 text-center text-xs text-slate-400">
                      正在并行探测 Leishen 控制机、ThinkBook (DSH)、Windows 游戏本及组网主机中的 AI 客户端...
                    </div>
                  ) : (
                    <div className="flex flex-wrap gap-2">
                      <button
                        type="button"
                        onClick={() => setSyncHostFilter('all')}
                        className={`rounded-xl border px-3 py-2 text-left text-xs transition ${
                          syncHostFilter === 'all'
                            ? 'border-cyan-400 bg-cyan-500/15 text-cyan-100'
                            : 'border-slate-800 bg-[#090d16] text-slate-300 hover:border-slate-700'
                        }`}
                      >
                        <div className="font-semibold">全部主机</div>
                        <div className="text-[11px] text-slate-400 tabular-nums">{allClients.length} 个软件 · {syncableClients.length} 个可同步</div>
                      </button>
                      {hosts.map((h) => {
                        const active = syncHostFilter === h.host_id;
                        return (
                          <button
                            key={h.host_id}
                            type="button"
                            onClick={() => setSyncHostFilter(active ? 'all' : h.host_id)}
                            className={`rounded-xl border px-3 py-2 text-left text-xs transition ${
                              active
                                ? 'border-cyan-400 bg-cyan-500/15 text-cyan-100'
                                : h.online
                                  ? 'border-slate-800 bg-[#090d16] text-slate-200 hover:border-slate-700'
                                  : 'border-slate-800/70 bg-[#080b13] text-slate-500'
                            }`}
                            title={h.error || `${h.role} · ${(h.ips || []).join(', ')}`}
                          >
                            <div className="flex items-center gap-1.5">
                              {hostBadgeIcon(h.os)}
                              <span className="font-semibold">{h.host_label}</span>
                              <span className={`inline-block h-2 w-2 rounded-full ${h.online ? 'bg-emerald-400' : 'bg-slate-600'}`} />
                            </div>
                            <div className="mt-0.5 text-[10px] text-slate-400 tabular-nums">
                              {h.online
                                ? `${h.clients_total > 0 ? `${h.clients_total} 个App（${h.syncable_count} 可同步）` : '在线 · 暂无桌面App'} · via ${h.via_host}`
                                : '离线 / 连接超时'}
                            </div>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>

                {/* 3. Discovered Apps Selection Bar & List */}
                <div className="space-y-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-[#0e1422] px-3 py-2 text-xs">
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        onClick={() => setSelectedTargets(new Set(syncableClients.map((c) => targetKey(c.host_id, c.client_id))))}
                        className="rounded border border-cyan-500/35 bg-cyan-500/10 px-2 py-0.5 text-cyan-200 hover:bg-cyan-500/20"
                      >
                        全选可同步 ({syncableClients.length})
                      </button>
                      <button
                        type="button"
                        onClick={() => applyDefaultTargetSelection(allClients)}
                        className="rounded border border-sky-500/35 bg-sky-500/10 px-2 py-0.5 text-sky-200 hover:bg-sky-500/20"
                      >
                        选主力 IDE/CLI
                      </button>
                      {needsFixClients.length > 0 && (
                        <button
                          type="button"
                          onClick={() => setSelectedTargets(new Set(needsFixClients.map((c) => targetKey(c.host_id, c.client_id))))}
                          className="rounded border border-amber-500/35 bg-amber-500/10 px-2 py-0.5 text-amber-200 hover:bg-amber-500/20"
                        >
                          仅选过期/未接入 ({needsFixClients.length})
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => setSelectedTargets(new Set())}
                        className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-slate-300 hover:text-white"
                      >
                        清空勾选
                      </button>
                    </div>
                    <span className="text-[11px] text-slate-400 tabular-nums">
                      显示 {visibleClients.length} 个软件 · 已勾选 {selectedClientsList.length} 个
                    </span>
                  </div>

                  <div className="grid grid-cols-1 gap-2.5">
                    {visibleClients.map((c) => {
                      const k = targetKey(c.host_id, c.client_id);
                      const checked = c.syncable && selectedTargets.has(k);
                      return (
                        <div
                          key={k}
                          onClick={() => { if (c.syncable) toggleTargetSelection(c.host_id, c.client_id); }}
                          className={`rounded-xl border p-3 transition ${
                            c.syncable ? 'cursor-pointer' : 'opacity-90'
                          } ${
                            checked
                              ? 'border-cyan-500/60 bg-cyan-500/10'
                              : 'border-slate-800 bg-[#090d16] hover:border-slate-700'
                          }`}
                        >
                          <div className="flex flex-wrap items-start justify-between gap-2">
                            <div className="flex items-start gap-2.5 min-w-0">
                              <div className="pt-0.5 shrink-0">
                                {c.syncable ? (
                                  checked
                                    ? <CheckSquare className="h-4 w-4 text-cyan-300" />
                                    : <Square className="h-4 w-4 text-slate-500" />
                                ) : (
                                  <Lock className="h-4 w-4 text-slate-500" />
                                )}
                              </div>
                              <div className="space-y-1 min-w-0">
                                <div className="flex flex-wrap items-center gap-2">
                                  <span className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[11px] font-semibold ${hostAccent(c.host_id)}`}>
                                    {hostBadgeIcon(c.host_os)}
                                    {c.host_label}
                                    {c.host_ips?.[0] ? ` (${c.host_ips[0]})` : ''}
                                  </span>
                                  <span className="text-sm font-semibold text-slate-100">{c.client_name}</span>
                                  <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
                                    {c.host_os === 'windows' ? 'Windows' : 'Linux'}
                                  </span>
                                </div>
                                <div className="text-[11px] text-slate-400">{c.note}</div>
                                <div className="flex flex-wrap items-center gap-3 text-[11px] font-mono text-slate-400">
                                  <span>目标网关：<span className="text-cyan-300">{c.target_base_url}</span></span>
                                  {c.config_paths?.[0] && (
                                    <span className="truncate max-w-md" title={c.config_paths.join(', ')}>
                                      配置：{c.config_paths[0]}
                                    </span>
                                  )}
                                </div>
                              </div>
                            </div>

                            <div className="flex flex-col items-end gap-1.5 shrink-0">
                              {c.syncable ? (
                                c.url_mismatch ? (
                                  <span className="inline-flex items-center gap-1 rounded border border-amber-500/50 bg-amber-500/15 px-2 py-0.5 text-[11px] text-amber-200">
                                    <AlertTriangle className="h-3 w-3" /> {c.status_label}
                                  </span>
                                ) : c.configured ? (
                                  <span className="inline-flex items-center gap-1 rounded border border-emerald-500/45 bg-emerald-500/15 px-2 py-0.5 text-[11px] text-emerald-200">
                                    <CheckCircle2 className="h-3 w-3" /> {c.status_label}
                                  </span>
                                ) : (
                                  <span className="inline-flex items-center gap-1 rounded border border-sky-500/40 bg-sky-500/15 px-2 py-0.5 text-[11px] text-sky-200">
                                    可一键同步
                                  </span>
                                )
                              ) : (
                                <span className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] text-slate-300">
                                  {c.status_label}
                                </span>
                              )}

                              {c.copy_config && (
                                <button
                                  type="button"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    copyText(
                                      `Base URL: ${c.copy_config.base_url}
API Key: ${c.copy_config.api_key}`,
                                      `${c.client_name} 接入信息`,
                                    );
                                  }}
                                  className="inline-flex items-center gap-1 rounded border border-cyan-500/40 bg-cyan-500/15 px-2 py-0.5 text-[11px] text-cyan-200 hover:bg-cyan-500/25"
                                >
                                  <Copy className="h-3 w-3" /> 复制 URL 与 Key
                                </button>
                              )}
                            </div>
                          </div>
                        </div>
                      );
                    })}
                    {!discoverLoading && visibleClients.length === 0 && (
                      <div className="rounded-xl border border-slate-800 bg-[#090d16] py-6 text-center text-xs text-slate-500">
                        该主机上未检测到已安装的 AI 桌面端或 CLI 客户端
                      </div>
                    )}
                  </div>
                </div>

                {/* 4. Sync Execution Result Banner */}
                {lastSelectiveSync?.results_by_host && (
                  <div className="rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-3.5 space-y-2 text-xs">
                    <div className="font-semibold text-emerald-200">
                      本次同步结果（目标模型：{lastSelectiveSync.catalog_summary?.selected_count ?? targetSyncModelCount} 个）
                    </div>
                    <div className="space-y-1">
                      {Object.entries(lastSelectiveSync.results_by_host).map(([hid, r]) => (
                        <div key={hid} className="flex flex-wrap items-center justify-between gap-2 rounded border border-emerald-500/25 bg-[#090d16] px-2.5 py-1.5">
                          <span className="font-semibold text-cyan-200">{r?.host_label || hid}</span>
                          <span className={`font-mono text-[11px] ${r?.ok ? 'text-emerald-200' : 'text-amber-300'}`}>
                            {r?.ok
                              ? `成功 (${(r.synced || []).join(', ') || '已确认最新'}) -> ${r.gateway_base_url || ''}`
                              : `异常: ${(r?.errors || []).join('; ') || '未知错误'}`}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>

              {/* Footer */}
              <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-800 bg-[#0f1628] px-5 py-3.5">
                <div className="text-xs text-slate-300 tabular-nums">
                  已选择 <span className="font-semibold text-cyan-300">{selectedClientsList.length}</span> 个软件（覆盖{' '}
                  <span className="font-semibold text-cyan-300">{selectedHostCount}</span> 台主机），每次同步写入{' '}
                  <span className="font-semibold text-emerald-300">{targetSyncModelCount}</span> 个网关模型
                </div>
                <div className="flex items-center gap-2">
                  <ActionBtn onClick={() => setShowClientSyncModal(false)}>关闭</ActionBtn>
                  <ActionBtn
                    variant="primary"
                    onClick={syncSelectedClients}
                    loading={syncingClients}
                    disabled={syncingClients || discoverLoading || selectedClientsList.length === 0}
                  >
                    <Check className="h-3.5 w-3.5" /> 一键同步所选软件 ({selectedClientsList.length})
                  </ActionBtn>
                </div>
              </div>
            </div>
          </div>
        );
      })()}
    </div>
  );
}

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle, Check, ChevronDown, ChevronRight, ChevronUp, Coins, Cpu, Download, ExternalLink,
  Globe, KeyRound, Layers, Monitor, Play, Plug, Power, RefreshCw, Search,
  ShieldCheck, Smartphone, UserPlus,
} from 'lucide-react';
import { apiFetch } from '../api';
import { ActionBtn, DrawerModal, StatusBadge } from './UiPrimitives';

const PLATFORM_LOGO_SRC = {
  antigravity: '/brand-logos/antigravity.png',
  workbuddy: '/brand-logos/workbuddy.png',
  chatgpt: '/brand-logos/chatgpt.png',
  claude: '/brand-logos/claude.png',
  cursor: '/brand-logos/cursor.png',
  'chatgpt-web': '/brand-logos/chatgpt-web.png',
  'gemini-web': '/brand-logos/gemini-web.png',
  'deepseek-web': '/brand-logos/deepseek-web.png',
  'google-web': '/brand-logos/google-web.png',
  'google-media': '/brand-logos/google-media.png',
  aistudio: '/brand-logos/aistudio.png',
  onemin: '/brand-logos/onemin.png',
  apinex: '/brand-logos/apinex.png',
  zemith: '/brand-logos/zemith.png',
  parallax: '/brand-logos/parallax.png',
  overchat: '/brand-logos/overchat.png',
};

const PLATFORM_LOGO_ALT = {
  antigravity: 'Antigravity',
  workbuddy: 'WorkBuddy',
  chatgpt: 'ChatGPT',
  claude: 'Claude',
  cursor: 'Cursor',
  'chatgpt-web': 'ChatGPT Web',
  'gemini-web': 'Gemini',
  'deepseek-web': 'DeepSeek',
  'google-web': 'Google',
  'google-media': 'Google Colab',
  aistudio: 'Google AI Studio',
  onemin: '1min.AI',
  apinex: 'APInex',
  zemith: 'Zemith',
  parallax: 'Parallax',
  overchat: 'Overchat',
  'social-mobile': '社交媒体手机池',
  x: 'X (Twitter)',
};

const LOGO_SIZE_CLASS = {
  xs: 'h-4 w-4 rounded-[4px]',
  sm: 'h-5 w-5 rounded-md',
  md: 'h-8 w-8 rounded-lg',
  lg: 'h-11 w-11 rounded-xl',
  xl: 'h-14 w-14 rounded-2xl',
};

export function PlatformLogo({ id, size = 'sm', className = '' }) {
  if (id === 'x') {
    const svgCls = size === 'lg' ? 'h-6 w-6' : size === 'sm' || size === 'xs' ? 'h-3.5 w-3.5' : 'h-5 w-5';
    return (
      <span
        className={`inline-flex shrink-0 items-center justify-center bg-black text-white ring-1 ring-slate-600/70 ${LOGO_SIZE_CLASS[size] || LOGO_SIZE_CLASS.sm} ${className}`}
        aria-label="X (Twitter)"
      >
        <svg viewBox="0 0 24 24" className={svgCls} fill="currentColor" aria-hidden="true">
          <path d="M18.244 2.25h3.308l-7.227 8.26 8.502 11.24H16.17l-5.214-6.817L4.99 21.75H1.68l7.73-8.835L1.254 2.25H8.08l4.713 6.231zm-1.161 17.52h1.833L7.084 4.126H5.117z" />
        </svg>
      </span>
    );
  }
  if (id === 'social-mobile') {
    const svgCls = size === 'lg' ? 'h-6 w-6' : size === 'sm' || size === 'xs' ? 'h-3.5 w-3.5' : 'h-5 w-5';
    return (
      <span
        className={`inline-flex shrink-0 items-center justify-center bg-gradient-to-br from-emerald-500/25 to-cyan-500/25 text-emerald-300 ring-1 ring-emerald-500/45 ${LOGO_SIZE_CLASS[size] || LOGO_SIZE_CLASS.sm} ${className}`}
        aria-label="社交媒体手机池"
      >
        <Smartphone className={svgCls} />
      </span>
    );
  }
  const src = PLATFORM_LOGO_SRC[id];
  if (!src) {
    const fallbackCls = size === 'lg' ? 'h-6 w-6' : size === 'sm' || size === 'xs' ? 'h-3.5 w-3.5' : 'h-5 w-5';
    return (
      <span
        className={`inline-flex shrink-0 items-center justify-center bg-slate-800 text-cyan-300 border border-slate-700 ${LOGO_SIZE_CLASS[size] || LOGO_SIZE_CLASS.sm} ${className}`}
        aria-hidden="true"
      >
        <Plug className={fallbackCls} />
      </span>
    );
  }
  const lightBg = id === 'apinex' || id === 'zemith' || id === 'parallax';
  return (
    <span
      className={`inline-flex shrink-0 items-center justify-center overflow-hidden ${lightBg ? 'bg-white ring-1 ring-slate-600/60' : 'bg-transparent'} ${LOGO_SIZE_CLASS[size] || LOGO_SIZE_CLASS.sm} ${className}`}
    >
      <img
        src={src}
        alt={PLATFORM_LOGO_ALT[id] || id}
        className="h-full w-full object-contain"
        loading="lazy"
        draggable="false"
      />
    </span>
  );
}

export function PlatformPluginIcon({ id, size = 'md' }) {
  const boxCls = size === 'lg'
    ? 'h-12 w-12 rounded-2xl'
    : size === 'sm'
      ? 'h-7 w-7 rounded-lg'
      : 'h-10 w-10 rounded-xl';
  const innerSize = size === 'lg' ? 'h-8 w-8' : size === 'sm' ? 'h-5 w-5' : 'h-7 w-7';
  return (
    <div className={`${boxCls} shrink-0 flex items-center justify-center border border-slate-700/80 bg-[#090d16] shadow-sm`}>
      <PlatformLogo id={id} size={size === 'lg' ? 'lg' : size === 'sm' ? 'sm' : 'md'} className={innerSize} />
    </div>
  );
}

const SHORT_FALLBACK = {
  aistudio: 'Google 官方免费 API，含 Gemini 4 / 2.5 Pro 等 10 个模型',
  onemin: '⚠️ 极低额度 · 仅够1~3轮（不推荐，无实用意义，已默认卸载）',
  apinex: 'OpenAI 兼容免费网关，Google 登录领每日免费模型额度',
  zemith: '仅限网页对话（无API/无App）：每日 1,100 积分，Gemini 4 / GPT-6',
  parallax: '仅限网页对话（无API/无App）：每日 30 次免费对话，Claude 5.5',
  overchat: '仅限网页对话（无API/无App）：每日 100 积分，Gemini 3.8 / GPT-6',
};

export default function FreePlatformPluginsPane({
  isActive = true,
  onSelectPool,
  onOpenRemoteDesktop,
  onRefreshOverview,
  onNavigateGateway,
  notify,
}) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [query, setQuery] = useState('');
  const [filter, setFilter] = useState('all'); // 'all' | 'api' | 'web_only' | 'installed'
  const [activeId, setActiveId] = useState('');
  const [busyPlugin, setBusyPlugin] = useState('');
  const [openingWebKey, setOpeningWebKey] = useState('');
  const [pickedEmailByPlugin, setPickedEmailByPlugin] = useState({});
  const [autoLoginBusy, setAutoLoginBusy] = useState('');
  const [showManualForm, setShowManualForm] = useState(false);
  const [manualDraft, setManualDraft] = useState({ email: '', apiKey: '', note: '' });
  const [manualSaving, setManualSaving] = useState(false);
  const [showModels, setShowModels] = useState(false);

  const loadPlugins = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const res = await apiFetch('/api/free-plugins');
      setData(res);
    } catch (err) {
      if (notify) notify(`读取平台插件失败: ${err.message}`, 'error');
    } finally {
      setLoading(false);
    }
  }, [notify]);

  useEffect(() => {
    if (!isActive) return;
    loadPlugins(Boolean(data));
    try {
      const pending = sessionStorage.getItem('agui.free_plugin_detail');
      if (pending) {
        sessionStorage.removeItem('agui.free_plugin_detail');
        setActiveId(pending);
      }
    } catch {}
  }, [isActive]); // eslint-disable-line react-hooks/exhaustive-deps

  const plugins = useMemo(() => (Array.isArray(data?.plugins) ? data.plugins : []), [data]);
  const gmails = useMemo(() => (Array.isArray(data?.gmails) ? data.gmails : []), [data]);
  const sealedGmails = useMemo(() => gmails.filter((g) => g.sealed), [gmails]);
  const defaultSealedEmail = sealedGmails[0]?.email || gmails[0]?.email || '';

  const installedCount = useMemo(() => plugins.filter((p) => p.installed).length, [plugins]);
  const apiCapableCount = useMemo(() => plugins.filter((p) => !p.web_only).length, [plugins]);
  const webOnlyCount = useMemo(() => plugins.filter((p) => Boolean(p.web_only)).length, [plugins]);

  const filteredPlugins = useMemo(() => {
    const q = query.trim().toLowerCase();
    return plugins.filter((p) => {
      if (filter === 'installed' && !p.installed) return false;
      if (filter === 'api' && p.web_only) return false;
      if (filter === 'web_only' && !p.web_only) return false;
      if (!q) return true;
      return [p.name, p.id, p.short_desc, p.tagline, p.scheduling_badge, p.app_support_note].some((v) => String(v || '').toLowerCase().includes(q));
    });
  }, [plugins, query, filter]);

  const activePlugin = useMemo(
    () => plugins.find((p) => p.id === activeId) || null,
    [plugins, activeId],
  );

  function getSelectedEmail(pid) {
    if (pickedEmailByPlugin[pid] !== undefined) return pickedEmailByPlugin[pid];
    return defaultSealedEmail;
  }

  function openPluginDetail(plugin) {
    setActiveId(plugin.id);
    setShowManualForm(false);
    setShowModels(false);
    setManualDraft({ email: getSelectedEmail(plugin.id), apiKey: '', note: '' });
  }

  async function toggleInstall(plugin, targetInstalled, e) {
    if (e && e.stopPropagation) e.stopPropagation();
    const pid = plugin.id;
    setBusyPlugin(pid);
    try {
      const ep = targetInstalled
        ? `/api/free-plugins/${encodeURIComponent(pid)}/install`
        : `/api/free-plugins/${encodeURIComponent(pid)}/uninstall`;
      const res = await apiFetch(ep, { method: 'POST', body: '{}' });
      setData((prev) => ({
        ...(prev || {}),
        plugins: res?.plugins || prev?.plugins || [],
        installed_count: (res?.plugins || []).filter((x) => x.installed).length,
      }));
      if (onRefreshOverview) await onRefreshOverview(true);
      if (notify) {
        notify(
          targetInstalled
            ? `已安装「${plugin.name}」到账号池（+${plugin.models_count} 个免费模型已接入网关）`
            : `已从账号池卸载「${plugin.name}」（已存账号凭据保留）`,
          'success',
        );
      }
    } catch (err) {
      if (notify) notify(`${targetInstalled ? '安装' : '卸载'}失败: ${err.message}`, 'error');
    } finally {
      setBusyPlugin('');
    }
  }

  function openBrowserTab(url, label) {
    if (!url) return;
    window.open(url, '_blank', 'noopener,noreferrer');
    if (notify) notify(`已打开 ${label}`, 'info');
  }

  async function refreshPluginCredits(plugin) {
    const pid = plugin.id;
    setBusyPlugin(`quota:${pid}`);
    try {
      const res = await apiFetch(`/api/pools/${encodeURIComponent(pid)}/credits/refresh`, {
        method: 'POST',
        body: '{}',
      });
      await loadPlugins(true);
      if (notify) {
        const rem = res?.total_remaining;
        const cap = res?.total_capacity;
        notify(
          rem !== null && rem !== undefined && cap
            ? `已刷新 ${plugin.name} 实时额度：总剩 ${Number(rem).toLocaleString()} / ${Number(cap).toLocaleString()}`
            : `已刷新 ${plugin.name} ${res?.refreshed || 0} 个账号额度状态`,
          res?.failed && !res?.refreshed ? 'error' : res?.failed ? 'warning' : 'success',
        );
      }
    } catch (err) {
      if (notify) notify(`刷新额度失败: ${err.message}`, 'error');
    } finally {
      setBusyPlugin('');
    }
  }

  async function openInRemoteDesktop(plugin, urlKind = 'home_url', accountName = '', accountEmail = '') {
    const pid = plugin.id;
    const key = `${pid}:${urlKind}:${accountName}`;
    setOpeningWebKey(key);
    try {
      const emailToUse = accountEmail || getSelectedEmail(pid);
      const res = await apiFetch(`/api/free-plugins/${encodeURIComponent(pid)}/open-web`, {
        method: 'POST',
        body: JSON.stringify({
          url_kind: urlKind,
          account: accountName,
          email: emailToUse,
          target: 'recovery',
        }),
      });
      setActiveId('');
      if (onOpenRemoteDesktop) {
        onOpenRemoteDesktop({
          target: res?.target || 'recovery',
          session: res?.session || null,
          flow: res?.flow || null,
          pool: pid,
          account: res?.session?.account || res?.flow?.account || accountName || '_preview',
          platform: res?.flow?.platform || pid,
        });
      }
      if (res?.flow && notify) {
        notify(`已打开 ${plugin.name} (${emailToUse || accountName})：先登录 Gmail -> 打开网页 -> 自动登录并保持开启`, 'success');
      }
    } catch (err) {
      if (notify) notify(`打开网页失败: ${err.message}`, 'error');
    } finally {
      setOpeningWebKey('');
    }
  }

  async function oneClickGmailAutoOnboard(plugin) {
    const pid = plugin.id;
    const email = getSelectedEmail(pid);
    if (!email) {
      if (notify) notify('请先选择一个已固化的 Gmail 邮箱', 'warning');
      return;
    }
    setAutoLoginBusy(pid);
    try {
      if (!plugin.installed) {
        await apiFetch(`/api/free-plugins/${encodeURIComponent(pid)}/install`, { method: 'POST', body: '{}' });
      }
      const addRes = await apiFetch(`/api/pools/${encodeURIComponent(pid)}/accounts`, {
        method: 'POST',
        body: JSON.stringify({ email, note: `plugin_gmail:${email}` }),
      });
      const acct = addRes?.account || addRes?.name || 'acct1';
      const flowRes = await apiFetch('/api/pools/remote-desktop/login-flow/start', {
        method: 'POST',
        body: JSON.stringify({
          pool: pid,
          account: acct,
          platform: pid,
          email,
          target: 'recovery',
        }),
      });
      await loadPlugins(true);
      if (onRefreshOverview) await onRefreshOverview(true);
      setActiveId('');
      if (onOpenRemoteDesktop) {
        onOpenRemoteDesktop({
          target: flowRes?.target || 'recovery',
          session: flowRes?.session || null,
          flow: flowRes?.flow || null,
          pool: pid,
          account: acct,
          platform: pid,
        });
      }
      if (notify) {
        notify(`已启动 ${plugin.name} (${email}) 自动登录，已在当前页打开 :98 远程桌面查看进度`, 'success');
      }
    } catch (err) {
      if (notify) notify(`启动自动登录失败: ${err.message}`, 'error');
    } finally {
      setAutoLoginBusy('');
    }
  }

  async function submitManualAdd(e, plugin) {
    e.preventDefault();
    const pid = plugin.id;
    const email = String(manualDraft.email || '').trim();
    const apiKey = String(manualDraft.apiKey || '').trim();
    const note = String(manualDraft.note || '').trim();
    if (!email && !apiKey) {
      if (notify) notify('请填写邮箱或 API Key', 'warning');
      return;
    }
    setManualSaving(true);
    try {
      const res = await apiFetch(`/api/pools/${encodeURIComponent(pid)}/accounts`, {
        method: 'POST',
        body: JSON.stringify({
          email,
          api_key: apiKey,
          note: note || `manual:${plugin.name}`,
        }),
      });
      setManualDraft({ email: '', apiKey: '', note: '' });
      setShowManualForm(false);
      await loadPlugins(true);
      if (onRefreshOverview) await onRefreshOverview(true);
      if (notify) notify(`已添加账号 ${res?.account || email}`, 'success');
    } catch (err) {
      if (notify) notify(`添加失败: ${err.message}`, 'error');
    } finally {
      setManualSaving(false);
    }
  }

  return (
    <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4 space-y-3.5">
      {/* Clean 1-Line Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2.5">
        <div className="flex items-center gap-2">
          <Plug className="h-4 w-4 text-cyan-400" />
          <h3 className="text-sm font-semibold text-slate-100">免费额度平台插件</h3>
          <span className="rounded-full border border-slate-700 bg-slate-900/90 px-2 py-0.5 text-[11px] text-slate-400 tabular-nums">
            已装 {installedCount}/{plugins.length}
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <label className="relative w-44 sm:w-52">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索平台插件..."
              className="w-full rounded-lg border border-slate-700/90 bg-[#090d16] py-1 pl-8 pr-2.5 text-xs text-slate-100 outline-none focus:border-cyan-500/60"
            />
          </label>
          <div className="inline-flex rounded-lg border border-slate-800 bg-[#090d16] p-0.5 text-xs">
            {[
              { id: 'all', label: `全部 (${plugins.length})` },
              { id: 'api', label: `API 可调度 (${apiCapableCount})` },
              { id: 'web_only', label: `仅限网页 (${webOnlyCount})` },
              { id: 'installed', label: `已安装 (${installedCount})` },
            ].map((t) => (
              <button
                key={t.id}
                type="button"
                onClick={() => setFilter(t.id)}
                className={`rounded-md px-2.5 py-0.5 text-[11px] transition ${
                  filter === t.id
                    ? 'bg-cyan-500/20 font-medium text-cyan-200'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                {t.label}
              </button>
            ))}
          </div>
          <ActionBtn onClick={() => loadPlugins()} loading={loading}>
            <RefreshCw className="h-3.5 w-3.5" />
          </ActionBtn>
        </div>
      </div>

      {/* Scheduling capability quick hint */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800/80 bg-[#090d16] px-3 py-2 text-[11px] text-slate-300">
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-300" />
          <span>
            高消耗/极低额度平台（<strong className="text-rose-200">1min.AI / Zemith / Parallax / Overchat</strong>）单号仅够约 1~3 轮重度对话，没有实用意义，已默认卸载或标记警告；推荐保留 <strong className="text-sky-200">WorkBuddy (:8046) / AI Studio</strong> 等稳定可用通道。
          </span>
        </div>
      </div>

      {/* Plugin Cards */}
      <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
        {filteredPlugins.map((plugin) => {
          const shortDesc = plugin.short_desc || SHORT_FALLBACK[plugin.id] || plugin.tagline;
          return (
            <div
              key={plugin.id}
              role="button"
              tabIndex={0}
              onClick={() => openPluginDetail(plugin)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  openPluginDetail(plugin);
                }
              }}
              className={`group flex items-center gap-3 rounded-xl border p-3.5 text-left transition cursor-pointer ${
                plugin.installed
                  ? (plugin.web_only
                    ? 'border-amber-500/40 bg-[#12101a] hover:border-amber-400/60'
                    : 'border-emerald-500/35 bg-[#0a1220] hover:border-emerald-400/55')
                  : 'border-slate-800/90 bg-[#090d16] hover:border-slate-700 hover:bg-[#0c1220]'
              }`}
            >
              <PlatformPluginIcon id={plugin.id} size="md" />

              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5">
                  <span className="truncate text-xs font-semibold text-slate-100 group-hover:text-white">
                    {plugin.name}
                  </span>
                  <span
                    className={`shrink-0 rounded border px-1.5 py-0.2 text-[10px] ${
                      plugin.low_quota
                        ? 'border-rose-500/45 bg-rose-500/15 text-rose-200'
                        : plugin.web_only
                          ? 'border-amber-500/45 bg-amber-500/15 text-amber-200'
                          : 'border-sky-500/35 bg-sky-500/10 text-sky-200'
                    }`}
                    title={plugin.low_quota_warning || plugin.app_support_note || ''}
                  >
                    {plugin.low_quota ? (plugin.low_quota_badge || '⚠️ 极低额度 · 仅够1~3轮') : (plugin.web_only ? '仅网页 · 无API/无App' : 'API 可调度 · 无App')}
                  </span>
                  {plugin.installed && (
                    <span className="shrink-0 rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.2 text-[10px] text-emerald-300">
                      已安装
                    </span>
                  )}
                  {plugin.credits_summary?.total_remaining !== null && plugin.credits_summary?.total_remaining !== undefined && (
                    <span className="shrink-0 rounded border border-cyan-500/35 bg-cyan-500/10 px-1.5 py-0.2 font-mono text-[10px] text-cyan-200 tabular-nums">
                      剩 {Number(plugin.credits_summary.total_remaining).toLocaleString()}
                    </span>
                  )}
                </div>
                <p className="mt-0.5 line-clamp-1 text-[11px] text-slate-400" title={shortDesc}>
                  {shortDesc}
                </p>
              </div>

              <div className="shrink-0 flex items-center gap-1.5" onClick={(e) => e.stopPropagation()}>
                {plugin.installed ? (
                  <>
                    <button
                      type="button"
                      onClick={() => (onSelectPool ? onSelectPool(plugin.id) : openPluginDetail(plugin))}
                      className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800/80 px-2 py-1 text-[11px] font-medium text-slate-200 hover:border-cyan-500/50 hover:text-cyan-200"
                    >
                      <span>打开池</span>
                      <ChevronRight className="h-3 w-3 opacity-75" />
                    </button>
                    <ActionBtn
                      size="xs"
                      loading={busyPlugin === plugin.id}
                      onClick={(e) => toggleInstall(plugin, false, e)}
                      title={plugin.web_only ? '卸载该仅网页插件（保留已存凭据，可随时重装）' : '从账号池卸载该插件（保留已存凭据）'}
                    >
                      <Power className="h-3 w-3 text-rose-300" /> 卸载
                    </ActionBtn>
                  </>
                ) : (
                  <ActionBtn
                    variant="primary"
                    loading={busyPlugin === plugin.id}
                    onClick={(e) => toggleInstall(plugin, true, e)}
                  >
                    安装
                  </ActionBtn>
                )}
              </div>
            </div>
          );
        })}

        {!loading && filteredPlugins.length === 0 && (
          <div className="col-span-full py-8 text-center text-xs text-slate-500">
            没有匹配的平台插件
          </div>
        )}
      </div>

      {/* Click-In Plugin Detail Drawer */}
      <DrawerModal
        open={Boolean(activePlugin)}
        onClose={() => setActiveId('')}
        maxWidthClass="max-w-xl"
        title={activePlugin ? activePlugin.name : ''}
        subtitle={activePlugin ? (activePlugin.short_desc || SHORT_FALLBACK[activePlugin.id] || '') : ''}
      >
        {activePlugin && (() => {
          const pid = activePlugin.id;
          const urls = activePlugin.urls || {};
          const gi = activePlugin.gmail_import || {};
          const accts = Array.isArray(activePlugin.accounts) ? activePlugin.accounts : [];
          const selectedEmail = getSelectedEmail(pid);

          return (
            <div className="space-y-4 text-xs">
              {/* Header Hero inside Drawer */}
              <div className="flex items-start justify-between gap-3 rounded-xl border border-slate-800 bg-[#0e1422] p-3.5">
                <div className="flex items-center gap-3 min-w-0">
                  <PlatformPluginIcon id={pid} size="lg" />
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-semibold text-slate-100">{activePlugin.name}</span>
                      <span
                        className={`rounded-full border px-2 py-0.5 text-[10px] font-medium ${
                          activePlugin.installed
                            ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200'
                            : 'border-slate-700 bg-slate-900 text-slate-400'
                        }`}
                      >
                        {activePlugin.installed ? '已安装到账号池' : '未安装'}
                      </span>
                    </div>
                    <div className="mt-1 text-[11px] text-slate-400">
                      共享模型：<span className="text-cyan-300 font-mono">{activePlugin.models_count} 个</span>
                      {' · '}
                      已入池账号：<span className="text-emerald-300 font-mono">{activePlugin.accounts_ok}/{activePlugin.accounts_total}</span>
                    </div>
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-1.5 shrink-0">
                  {activePlugin.installed ? (
                    <>
                      {onSelectPool && (
                        <ActionBtn
                          variant="primary"
                          onClick={() => {
                            setActiveId('');
                            onSelectPool(pid);
                          }}
                        >
                          <Layers className="h-3.5 w-3.5" /> 进入账号池
                        </ActionBtn>
                      )}
                      <ActionBtn
                        variant="default"
                        loading={busyPlugin === pid}
                        onClick={(e) => toggleInstall(activePlugin, false, e)}
                      >
                        <Power className="h-3.5 w-3.5 text-rose-300" /> 卸载
                      </ActionBtn>
                    </>
                  ) : (
                    <ActionBtn
                      variant="success"
                      loading={busyPlugin === pid}
                      onClick={(e) => toggleInstall(activePlugin, true, e)}
                    >
                      <Download className="h-3.5 w-3.5" /> 安装插件
                    </ActionBtn>
                  )}
                </div>
              </div>

              {/* 0. Low-Quota Warning Alert */}
              {activePlugin.low_quota && (
                <div className="rounded-xl border border-rose-500/45 bg-rose-500/10 p-3.5 space-y-1.5 text-rose-100">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="flex items-center gap-1.5 font-semibold text-rose-200">
                      <AlertTriangle className="h-4 w-4 text-rose-300 shrink-0" />
                      {activePlugin.low_quota_badge || '⚠️ 极低额度 · 仅够两三轮对话（不推荐）'}
                    </span>
                    {activePlugin.installed && (
                      <ActionBtn
                        size="xs"
                        loading={busyPlugin === pid}
                        onClick={(e) => toggleInstall(activePlugin, false, e)}
                      >
                        <Power className="h-3 w-3 text-rose-300" /> 立即卸载
                      </ActionBtn>
                    )}
                  </div>
                  <p className="text-[11.5px] leading-relaxed text-rose-100/90">
                    {activePlugin.low_quota_warning || '该平台免费额度极低，模型只够两三轮重度对话，没有实用意义。'}
                  </p>
                </div>
              )}

              {/* 0b. Web-Only / App Scheduling Capability Alert */}
              {activePlugin.web_only ? (
                <div className="rounded-xl border border-amber-500/45 bg-amber-500/10 p-3.5 space-y-1.5 text-amber-100">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="flex items-center gap-1.5 font-semibold text-amber-200">
                      <AlertTriangle className="h-4 w-4 text-amber-300 shrink-0" />
                      {activePlugin.scheduling_badge || '仅限网页对话 · 无官方 API / 无独立 App'}
                    </span>
                    {activePlugin.installed && (
                      <ActionBtn
                        size="xs"
                        loading={busyPlugin === pid}
                        onClick={(e) => toggleInstall(activePlugin, false, e)}
                      >
                        <Power className="h-3 w-3 text-rose-300" /> 卸载此仅网页插件
                      </ActionBtn>
                    )}
                  </div>
                  <p className="text-[11.5px] leading-relaxed text-amber-100/90">
                    {activePlugin.app_support_note || '该平台只能基于网页使用，无公开开发者 API，也无厂商桌面 App。'}
                  </p>
                  {activePlugin.web_only_warning && (
                    <p className="text-[11px] leading-relaxed text-amber-200/80">
                      {activePlugin.web_only_warning}
                    </p>
                  )}
                </div>
              ) : (
                <div className="rounded-xl border border-sky-500/35 bg-sky-500/10 p-3 text-[11px] text-sky-100 flex items-start gap-2">
                  <Cpu className="mt-0.5 h-3.5 w-3.5 shrink-0 text-sky-300" />
                  <span>{activePlugin.app_support_note || '支持 HTTP API 接入网关 (:8048 -> :8046)，可调度给本地客户端使用（无平台独立桌面 App）。'}</span>
                </div>
              )}

              {/* 1. Platform Intro & Free Quota */}
              <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-3.5 space-y-2">
                <div className="font-semibold text-slate-200">平台介绍与免费额度</div>
                <p className="text-slate-300 leading-relaxed">{activePlugin.tagline}</p>
                <div className="flex items-start gap-1.5 rounded-lg border border-amber-500/25 bg-amber-500/8 px-2.5 py-2 text-[11px] text-amber-200">
                  <Coins className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-300" />
                  <span>{activePlugin.daily_quota}</span>
                </div>
              </div>

              {/* 2. One-Click Open Platform Webpages */}
              <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-3.5 space-y-2.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-slate-200 flex items-center gap-1.5">
                    <Globe className="h-3.5 w-3.5 text-cyan-400" /> 一键打开平台网页
                  </span>
                  <span className="truncate font-mono text-[10px] text-slate-500 max-w-[240px]">
                    {urls.home_url}
                  </span>
                </div>
                <div className="flex flex-wrap gap-2">
                  <ActionBtn onClick={() => openBrowserTab(urls.home_url, `${activePlugin.name} 官网`)}>
                    <ExternalLink className="h-3.5 w-3.5 text-cyan-300" /> 本机打开官网
                  </ActionBtn>
                  {urls.login_url && urls.login_url !== urls.home_url && (
                    <ActionBtn onClick={() => openBrowserTab(urls.login_url, `${activePlugin.name} 登录页`)}>
                      <ExternalLink className="h-3.5 w-3.5 text-emerald-300" /> 打开登录页
                    </ActionBtn>
                  )}
                  {urls.api_key_url && (
                    <ActionBtn onClick={() => openBrowserTab(urls.api_key_url, `${activePlugin.name} API Key 页`)}>
                      <KeyRound className="h-3.5 w-3.5 text-amber-300" /> 打开 API Key 页
                    </ActionBtn>
                  )}
                  <ActionBtn
                    variant="primary"
                    loading={openingWebKey === `${pid}:home_url:`}
                    onClick={() => openInRemoteDesktop(activePlugin, 'home_url')}
                  >
                    <Monitor className="h-3.5 w-3.5" /> 在 :98 隔离浏览器打开
                  </ActionBtn>
                </div>
              </div>

              {/* 3. Gmail Import & Account Addition */}
              <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-3.5 space-y-3">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-slate-200 flex items-center gap-1.5">
                    <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" /> Gmail 导入与添加账号
                  </span>
                  <span className="rounded border border-emerald-500/35 bg-emerald-500/12 px-2 py-0.5 text-[10px] text-emerald-200">
                    支持已固化 Gmail 导入
                  </span>
                </div>

                <div className="space-y-1 text-[11px] text-slate-400 leading-relaxed">
                  <div><span className="text-slate-300">邮箱要求：</span>{gi.email_restriction}</div>
                  <div><span className="text-slate-300">登录机制：</span>{gi.automation_level}</div>
                  <div><span className="text-slate-300">保存信息：</span>{(activePlugin.account_fields || []).join(' · ')}</div>
                </div>

                {/* One-click Sealed Gmail login bar */}
                <div className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-800 bg-[#090d16] p-2.5">
                  <select
                    value={selectedEmail}
                    onChange={(e) => setPickedEmailByPlugin((p) => ({ ...p, [pid]: e.target.value }))}
                    className="min-w-[190px] flex-1 rounded border border-slate-700 bg-[#0e1422] px-2 py-1.5 font-mono text-[11px] text-slate-200 outline-none focus:border-cyan-500"
                  >
                    <option value="">选择已固化 Gmail...</option>
                    {gmails.map((g) => (
                      <option key={g.email} value={g.email}>
                        {g.sealed ? '[已固化] ' : '[待固化] '}
                        {g.display_email}
                        {g.proxy_port ? ` (:${g.proxy_port})` : ''}
                      </option>
                    ))}
                  </select>
                  <ActionBtn
                    variant="success"
                    loading={autoLoginBusy === pid}
                    onClick={() => oneClickGmailAutoOnboard(activePlugin)}
                  >
                    <Play className="h-3.5 w-3.5" /> 用该 Gmail 一键登录入池
                  </ActionBtn>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <ActionBtn onClick={() => setShowManualForm((v) => !v)}>
                    <UserPlus className="h-3.5 w-3.5" />
                    {showManualForm ? '收起手动添加' : (gi.supports_manual_api_key ? '手动填 API Key / 邮箱' : '手动添加邮箱槽位')}
                  </ActionBtn>
                  {activePlugin.installed && onSelectPool && (
                    <ActionBtn
                      onClick={() => {
                        setActiveId('');
                        onSelectPool(pid);
                      }}
                    >
                      去账号池批量导入多个 Gmail
                    </ActionBtn>
                  )}
                </div>

                {showManualForm && (
                  <form onSubmit={(e) => submitManualAdd(e, activePlugin)} className="space-y-2 rounded-lg border border-slate-700/80 bg-[#090d16] p-3">
                    <input
                      type="email"
                      value={manualDraft.email}
                      onChange={(e) => setManualDraft((p) => ({ ...p, email: e.target.value }))}
                      placeholder="Gmail 邮箱 (如 example@gmail.com)"
                      className="w-full rounded border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-xs text-slate-100 outline-none focus:border-cyan-500"
                    />
                    {gi.supports_manual_api_key && (
                      <input
                        type="password"
                        autoComplete="new-password"
                        value={manualDraft.apiKey}
                        onChange={(e) => setManualDraft((p) => ({ ...p, apiKey: e.target.value }))}
                        placeholder="API Key（可选，留空则稍后用 Gmail 自动提取）"
                        className="w-full rounded border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-xs text-slate-100 outline-none focus:border-cyan-500"
                      />
                    )}
                    <div className="flex justify-end gap-2">
                      <ActionBtn type="button" onClick={() => setShowManualForm(false)}>取消</ActionBtn>
                      <ActionBtn type="submit" variant="success" loading={manualSaving}>
                        <Check className="h-3.5 w-3.5" /> 保存
                      </ActionBtn>
                    </div>
                  </form>
                )}

                {/* Saved Accounts & Live Quota Summary */}
                {(() => {
                  const cs = activePlugin.credits_summary || {};
                  return (
                    <div className="border-t border-slate-800 pt-2.5 space-y-2">
                      <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-emerald-500/20 bg-emerald-500/5 px-2.5 py-1.5 text-[11px]">
                        <div className="flex flex-wrap items-center gap-2 min-w-0 tabular-nums">
                          <Coins className="h-3.5 w-3.5 text-emerald-300 shrink-0" />
                          {cs.total_remaining !== null && cs.total_remaining !== undefined && cs.total_capacity ? (
                            <span className="font-semibold text-emerald-200">
                              总剩 {Number(cs.total_remaining).toLocaleString()} / {Number(cs.total_capacity).toLocaleString()} {cs.unit || '积分'} ({cs.accounts_with_quota || 0}号)
                            </span>
                          ) : (
                            <span className="text-slate-300">
                              {cs.quota_rule || activePlugin.daily_quota} · 就绪 {cs.ready_accounts || 0}/{accts.length} 号
                            </span>
                          )}
                        </div>
                        <ActionBtn
                          size="xs"
                          loading={busyPlugin === `quota:${pid}`}
                          onClick={() => refreshPluginCredits(activePlugin)}
                        >
                          <RefreshCw className="h-3 w-3" /> 刷新额度
                        </ActionBtn>
                      </div>

                      {accts.length > 0 && (
                        <>
                          <div className="text-[11px] font-medium text-slate-300">已保存账号 ({accts.length})</div>
                          <div className="max-h-44 overflow-y-auto divide-y divide-slate-800/70">
                            {accts.map((a) => {
                              const cr = a.credits || null;
                              const hasCrBal = cr && cr.remaining !== null && cr.remaining !== undefined && cr.total;
                              return (
                                <div key={a.name} className="flex items-center justify-between gap-2 py-1.5 text-[11px]">
                                  <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                                    <StatusBadge status={a.state || 'unlogged'} />
                                    <span className="font-mono text-slate-100">{a.name}</span>
                                    {a.email && <span className="truncate font-mono text-slate-400">{a.email}</span>}
                                    {hasCrBal && (
                                      <span className="rounded border border-emerald-500/35 bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[10px] text-emerald-200 tabular-nums">
                                        剩 {Number(cr.remaining).toLocaleString()}/{Number(cr.total).toLocaleString()}
                                      </span>
                                    )}
                                    {!hasCrBal && cr?.api_key_valid === true && (
                                      <span className="rounded border border-sky-500/35 bg-sky-500/15 px-1.5 py-0.5 font-mono text-[10px] text-sky-200">
                                        Key 200 · {cr.live_models_count || '-'} 模型
                                      </span>
                                    )}
                                    {a.api_key_masked && (
                                      <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[10px] text-emerald-200">
                                        {a.api_key_masked}
                                      </span>
                                    )}
                                  </div>
                                  <ActionBtn
                                    loading={openingWebKey === `${pid}:home_url:${a.name}`}
                                    onClick={() => openInRemoteDesktop(activePlugin, 'home_url', a.name, a.email)}
                                    title="先校验/登录绑定 Gmail -> 打开网页 -> 自动登录该账号并保持窗口开启"
                                  >
                                    <Monitor className="h-3 w-3" /> 网页
                                  </ActionBtn>
                                </div>
                              );
                            })}
                          </div>
                        </>
                      )}
                    </div>
                  );
                })()}
              </div>

              {/* 4. Collapsible Free Shared Models */}
              <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-3.5">
                <button
                  type="button"
                  onClick={() => setShowModels((v) => !v)}
                  className="flex w-full items-center justify-between text-left font-semibold text-slate-200 hover:text-cyan-200"
                >
                  <span className="flex items-center gap-1.5">
                    <Cpu className="h-3.5 w-3.5 text-cyan-400" />
                    {activePlugin.web_only ? `网页会话模型（无 API/无 App · ${activePlugin.models_count} 个）` : `网关共享免费模型 (${activePlugin.models_count} 个)`}
                  </span>
                  {showModels ? <ChevronUp className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
                </button>
                {showModels && (
                  <div className="mt-2.5 space-y-1.5">
                    {(Array.isArray(activePlugin.model_quotas) && activePlugin.model_quotas.length > 0
                      ? activePlugin.model_quotas
                      : (activePlugin.free_models || []).map((m) => ({ model: m, client_model: `${pid}_${m}`, support_status: '', support_label: '', quota_label: activePlugin.daily_quota || '' }))
                    ).map((mq) => {
                      const sup = String(mq.support_status || '');
                      const stCls = sup === 'unsupported' || sup === 'disabled'
                        ? 'border-rose-500/35 bg-rose-500/10 text-rose-200'
                        : sup === 'congested'
                          ? 'border-amber-500/35 bg-amber-500/10 text-amber-200'
                          : sup === 'pending_login'
                            ? 'border-slate-700 bg-slate-900 text-slate-400'
                            : 'border-emerald-500/35 bg-emerald-500/10 text-emerald-200';
                      return (
                        <div key={mq.model} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800/80 bg-[#090d16] px-2.5 py-1.5 text-[11px]">
                          <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                            <span className="font-mono font-semibold text-slate-100">{mq.model}</span>
                            {mq.support_label && (
                              <span className={`rounded border px-1.5 py-0.2 text-[10px] ${stCls}`}>
                                {mq.support_label}
                              </span>
                            )}
                          </div>
                          <span className="text-[10.5px] text-slate-400 tabular-nums">{mq.quota_label}</span>
                        </div>
                      );
                    })}
                    {onNavigateGateway && (
                      <button
                        type="button"
                        onClick={() => {
                          setActiveId('');
                          onNavigateGateway();
                        }}
                        className="w-full pt-1 text-left text-[11px] text-cyan-300 hover:underline"
                      >
                        前往 AI 网关 (:8046) 查看路由 →
                      </button>
                    )}
                  </div>
                )}
              </div>
            </div>
          );
        })()}
      </DrawerModal>
    </div>
  );
}

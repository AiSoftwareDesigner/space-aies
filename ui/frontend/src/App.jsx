import React, { Suspense, lazy, useCallback, useEffect, useRef, useState } from 'react';
import {
  Activity, BookOpen, Bot, ChevronDown, ChevronLeft, ChevronRight, Clapperboard, Database, GitBranch, Globe, GripVertical,
  KeyRound, LayoutDashboard, Lock, LogOut, MessageSquare, Monitor, Network, PanelLeftClose, PanelLeftOpen, Plug, Plus, RefreshCw, Server, Smartphone, Users, Waypoints, Wifi,
} from 'lucide-react';
import { apiFetch, fmtUptime } from './api';
import { PlatformLogo } from './components/FreePlatformPluginsPane';

const AgentChatTab = lazy(() => import('./components/AgentChatTab'));
const CreativeStudioTab = lazy(() => import('./components/CreativeStudioTab'));
const GroupChatTab = lazy(() => import('./components/GroupChatTab'));
const BridgesTab = lazy(() => import('./components/BridgesRulesTab').then((m) => ({ default: m.BridgesTab })));
const RulesLogsTab = lazy(() => import('./components/BridgesRulesTab').then((m) => ({ default: m.RulesLogsTab })));
const OrchestrationTab = lazy(() => import('./components/OrchestrationTab'));
const RemoteDesktopTab = lazy(() => import('./components/RemoteDesktopTab'));
const GatewayTab = lazy(() => import('./components/GatewayTab'));
const NetworkTab = lazy(() => import('./components/NetworkTab'));
const PoolsTab = lazy(() => import('./components/PoolsTab'));
const InlineRemoteLoginOverlay = lazy(() => import('./components/InlineRemoteLoginOverlay'));
const StandalonePhonePopup = lazy(() => import('./components/StandalonePhonePopup'));

class TabErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }
  static getDerivedStateFromError(error) {
    return { error };
  }
  render() {
    if (this.state.error) {
      return (
        <div className="rounded-xl border border-rose-500/40 bg-rose-950/30 p-5 text-xs text-rose-100 space-y-2">
          <div className="font-semibold">页面模块加载或渲染失败</div>
          <div className="font-mono text-[11px] text-rose-300">{String(this.state.error?.message || this.state.error)}</div>
          <div className="flex gap-2 pt-1">
            <button
              type="button"
              onClick={() => this.setState({ error: null })}
              className="rounded-lg border border-rose-400/50 bg-rose-500/20 px-3 py-1 hover:bg-rose-500/30"
            >
              重试模块
            </button>
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1 text-slate-200 hover:bg-slate-700"
            >
              整页刷新
            </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}

function TabLoadingFallback() {
  return (
    <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-5 text-xs text-slate-300">
      <div className="flex items-center gap-2">
        <RefreshCw className="h-4 w-4 animate-spin text-cyan-400" />
        <span>正在按需加载控制台模块...</span>
      </div>
    </div>
  );
}

const NAV_GROUPS = [
  {
    group: '工作区 · 创作与对话',
    items: [
      { id: 'creative-studio', label: 'AI 创作工坊', icon: Clapperboard, badge: '对话版' },
      { id: 'agent-chat', label: '智能体对话', icon: MessageSquare },
      { id: 'group-chat', label: '多agent群聊模式', icon: Users },
      { id: 'orchestration', label: '队长与辩论协作', icon: GitBranch },
    ],
  },
  {
    group: '控制面 · 运维底座',
    items: [
      { id: 'pools', label: '账号池中心', icon: Database },
      { id: 'gateway', label: 'AI 网关 · 反代路由', icon: Globe },
      { id: 'remote-desktop', label: '远程桌面', icon: Monitor, badge: '实时流畅' },
      { id: 'network', label: '网络与组网管理', icon: Waypoints, badge: '插件化' },
      { id: 'bridges', label: 'MCP 与 DSH 底座', icon: Network },
      { id: 'rules', label: '规则与日志', icon: BookOpen },
    ],
  },
];

const NAV_ITEMS = NAV_GROUPS.flatMap((g) => g.items);

const NAV_SIDEBAR_STORAGE_KEY = 'agui.nav_sidebar.v1';
const NAV_WIDTH_DEFAULT = 224;
const NAV_WIDTH_MIN = 160;
const NAV_WIDTH_MAX = 420;
const MAIN_CONTENT_MIN = 520;

function loadNavSidebarState() {
  try {
    const raw = JSON.parse(localStorage.getItem(NAV_SIDEBAR_STORAGE_KEY) || 'null') || {};
    const w = Number(raw.width || NAV_WIDTH_DEFAULT);
    return {
      collapsed: Boolean(raw.collapsed),
      width: Number.isFinite(w) ? Math.max(NAV_WIDTH_MIN, Math.min(NAV_WIDTH_MAX, Math.round(w))) : NAV_WIDTH_DEFAULT,
    };
  } catch {
    return { collapsed: false, width: NAV_WIDTH_DEFAULT };
  }
}

function normalizeSavedTab(raw) {
  if (!raw || raw === 'overview' || raw === 'services') return 'pools';
  if (raw === 'video-bases') return 'creative-studio';
  if (raw === 'free-plugins') {
    try { localStorage.setItem('agui.selected_pool.v1', 'plugin-store'); } catch {}
    return 'pools';
  }
  return NAV_ITEMS.some((x) => x.id === raw) ? raw : 'pools';
}

export default function App() {
  const isStandalonePhone = typeof window !== 'undefined' && new URLSearchParams(window.location.search).get('standalone') === 'phone';
  if (isStandalonePhone) {
    return (
      <Suspense fallback={<div className="flex h-screen w-screen items-center justify-center bg-[#04070f] text-xs text-slate-300">正在加载独立手机模拟器...</div>}>
        <StandalonePhonePopup />
      </Suspense>
    );
  }
  const [authChecked, setAuthChecked] = useState(false);
  const [authenticated, setAuthenticated] = useState(false);
  const [authRequired, setAuthRequired] = useState(true);
  const [loginToken, setLoginToken] = useState('');
  const [loginErr, setLoginErr] = useState('');

  const [tab, setTab] = useState(() => {
    try { return normalizeSavedTab(localStorage.getItem('agui.active_tab.v1')); } catch { return 'pools'; }
  });
  const [visitedTabs, setVisitedTabs] = useState(() => new Set([
    (() => { try { return normalizeSavedTab(localStorage.getItem('agui.active_tab.v1')); } catch { return 'pools'; } })(),
  ]));
  const [selectedPool, setSelectedPool] = useState(() => {
    try {
      const saved = localStorage.getItem('agui.selected_pool.v1');
      if (!saved) return 'home';
      if (saved === 'free-plugins') return 'plugin-store';
      return saved;
    } catch { return 'home'; }
  });
  const [poolsTreeOpen, setPoolsTreeOpen] = useState(() => {
    try { return localStorage.getItem('agui.pools_tree_open.v1') !== '0'; } catch { return true; }
  });
  useEffect(() => {
    try { localStorage.setItem('agui.pools_tree_open.v1', poolsTreeOpen ? '1' : '0'); } catch {}
  }, [poolsTreeOpen]);

  const [selectedRemotePlugin, setSelectedRemotePlugin] = useState(() => {
    try { return localStorage.getItem('agui.selected_remote_plugin.v1') || 'home'; } catch { return 'home'; }
  });
  useEffect(() => {
    try { localStorage.setItem('agui.selected_remote_plugin.v1', selectedRemotePlugin); } catch {}
  }, [selectedRemotePlugin]);
  const [remoteTreeOpen, setRemoteTreeOpen] = useState(() => {
    try { return localStorage.getItem('agui.remote_tree_open.v1') !== '0'; } catch { return true; }
  });
  useEffect(() => {
    try { localStorage.setItem('agui.remote_tree_open.v1', remoteTreeOpen ? '1' : '0'); } catch {}
  }, [remoteTreeOpen]);
  const [studioHandoffDraft, setStudioHandoffDraft] = useState(null);
  const [desktopIntent, setDesktopIntent] = useState(null);
  const [inlineDesktopIntent, setInlineDesktopIntent] = useState(null);
  const [poolRefreshTick, setPoolRefreshTick] = useState(0);
  const [navCollapsed, setNavCollapsed] = useState(() => loadNavSidebarState().collapsed);
  const [navWidth, setNavWidth] = useState(() => loadNavSidebarState().width);
  const [draggingNav, setDraggingNav] = useState(false);

  useEffect(() => {
    try {
      localStorage.setItem(NAV_SIDEBAR_STORAGE_KEY, JSON.stringify({ collapsed: navCollapsed, width: navWidth }));
    } catch {}
  }, [navCollapsed, navWidth]);

  const startNavResize = useCallback((e) => {
    if (e.button !== 0 && e.pointerType === 'mouse') return;
    e.preventDefault();
    e.stopPropagation();
    const startX = e.clientX;
    const startW = navWidth;
    const maxByViewport = Math.max(NAV_WIDTH_MIN, (window.innerWidth || 1280) - MAIN_CONTENT_MIN);
    const maxW = Math.min(NAV_WIDTH_MAX, maxByViewport);

    setDraggingNav(true);
    const prevCursor = document.body.style.cursor;
    const prevSelect = document.body.style.userSelect;
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';

    const onMove = (ev) => {
      const nextW = Math.round(Math.max(NAV_WIDTH_MIN, Math.min(maxW, startW + (ev.clientX - startX))));
      setNavWidth(nextW);
    };
    const onUp = () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      window.removeEventListener('pointercancel', onUp);
      document.body.style.cursor = prevCursor;
      document.body.style.userSelect = prevSelect;
      setDraggingNav(false);
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
  }, [navWidth]);

  useEffect(() => {
    const handler = (ev) => {
      const detail = ev?.detail;
      if (detail && detail.prompt) {
        setStudioHandoffDraft({ ...detail, _ts: Date.now() });
        setTab('creative-studio');
      }
    };
    window.addEventListener('agui:send-to-studio', handler);
    return () => window.removeEventListener('agui:send-to-studio', handler);
  }, []);

  useEffect(() => {
    try { localStorage.setItem('agui.active_tab.v1', tab); } catch {}
    setVisitedTabs((prev) => (prev.has(tab) ? prev : new Set([...prev, tab])));
  }, [tab]);

  useEffect(() => {
    try { localStorage.setItem('agui.selected_pool.v1', selectedPool); } catch {}
  }, [selectedPool]);
  const [overview, setOverview] = useState(null);
  const [overviewError, setOverviewError] = useState('');
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [toast, setToast] = useState(null);
  const overviewInflightRef = useRef(false);
  const overviewHasDataRef = useRef(false);
  const overviewQueuedRef = useRef(null);

  const notify = useCallback((msg, type = 'info') => {
    setToast({ msg, type, id: Date.now() });
    setTimeout(() => setToast((cur) => (cur && Date.now() - cur.id >= 3800 ? null : cur)), 4000);
  }, []);

  async function checkSession() {
    try {
      const s = await apiFetch('/api/auth/session', { timeoutMs: 12000 });
      setAuthRequired(s.auth_required !== false);
      setAuthenticated(Boolean(s.authenticated));
    } catch {
      setAuthenticated(false);
    } finally {
      setAuthChecked(true);
    }
  }

  const refreshOverview = useCallback(async (opts = false) => {
    const isEvent = Boolean(opts && typeof opts === 'object' && ('nativeEvent' in opts || typeof opts.preventDefault === 'function'));
    const isPlainOpts = Boolean(opts && typeof opts === 'object' && !isEvent);
    const force = isEvent ? true : (isPlainOpts ? Boolean(opts.force) : opts === true);
    const silent = isPlainOpts && 'silent' in opts ? Boolean(opts.silent) : (!force && overviewHasDataRef.current);
    if (overviewInflightRef.current) {
      const prev = overviewQueuedRef.current;
      overviewQueuedRef.current = {
        force: Boolean(prev?.force || force),
        silent: prev ? Boolean(prev.silent && silent) : silent,
      };
      return;
    }
    overviewInflightRef.current = true;
    setRefreshing(true);
    try {
      const qs = force ? '?force=1' : '';
      const data = await apiFetch(`/api/overview${qs}`, { timeoutMs: 45000 });
      overviewHasDataRef.current = true;
      setOverview(data);
      setOverviewError('');
    } catch (e) {
      if (e.status === 401) {
        setAuthenticated(false);
      } else {
        const msg = e?.message || '请求失败';
        if (!silent || !overviewHasDataRef.current) {
          setOverviewError(msg);
        }
        if (!silent) {
          notify(`刷新失败: ${msg}`, 'error');
        }
      }
    } finally {
      overviewInflightRef.current = false;
      setRefreshing(false);
      const queued = overviewQueuedRef.current;
      if (queued) {
        overviewQueuedRef.current = null;
        queueMicrotask(() => {
          refreshOverview(queued);
        });
      }
    }
  }, [notify]);

  useEffect(() => {
    checkSession();
  }, []);

  useEffect(() => {
    if (!authenticated) return undefined;
    let cancelled = false;
    let timer = null;
    let initTimer = null;
    const schedule = () => {
      if (cancelled || !autoRefresh) return;
      timer = setTimeout(async () => {
        if (!cancelled && document.visibilityState !== 'hidden') {
          await refreshOverview();
        }
        schedule();
      }, 45000);
    };
    const overviewBlockingTabs = new Set(['pools', 'remote-desktop', 'bridges']);
    if (overviewBlockingTabs.has(tab)) {
      refreshOverview().finally(schedule);
    } else {
      initTimer = setTimeout(() => {
        if (!cancelled) refreshOverview().finally(schedule);
      }, 900);
    }
    return () => {
      cancelled = true;
      if (initTimer) clearTimeout(initTimer);
      if (timer) clearTimeout(timer);
    };
  }, [authenticated, autoRefresh, refreshOverview]);

  async function handleLogin(e) {
    e.preventDefault();
    setLoginErr('');
    try {
      await apiFetch('/api/auth/login', { method: 'POST', body: JSON.stringify({ token: loginToken }) });
      setAuthenticated(true);
      setLoginToken('');
    } catch (err) {
      setLoginErr(err.message || '口令验证失败');
    }
  }

  async function handleLogout() {
    await apiFetch('/api/auth/logout', { method: 'POST', body: '{}' }).catch(() => {});
    setAuthenticated(false);
    overviewHasDataRef.current = false;
    setOverview(null);
  }

  function navigateTo(nextTab, poolName) {
    setTab(nextTab);
    if (poolName) setSelectedPool(poolName);
  }

  const openRemoteDesktop = useCallback((intent) => {
    const next = { ...(intent || {}), _ts: Date.now() };
    if (intent?.navigateToTab) {
      setInlineDesktopIntent(null);
      setDesktopIntent(next);
      setTab('remote-desktop');
      return;
    }
    setInlineDesktopIntent(next);
  }, []);

  const openFullRemoteDesktopTab = useCallback((intent) => {
    setInlineDesktopIntent(null);
    setDesktopIntent({ ...(intent || {}), _ts: Date.now() });
    setTab('remote-desktop');
  }, []);

  useEffect(() => {
    if (tab === 'remote-desktop' && inlineDesktopIntent) {
      setInlineDesktopIntent(null);
    }
  }, [tab, inlineDesktopIntent]);

  const handleFlowVerified = useCallback(() => {
    refreshOverview(true);
    setPoolRefreshTick((v) => v + 1);
  }, [refreshOverview]);

  if (!authChecked) {
    return <div className="flex min-h-screen items-center justify-center text-xs text-slate-400">正在检查控制台会话...</div>;
  }

  if (!authenticated) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[#070a12] p-4">
        <form onSubmit={handleLogin} className="w-full max-w-sm rounded-2xl border border-slate-800 bg-[#0e1422] p-6 shadow-2xl">
          <div className="flex items-center gap-2.5 text-slate-100">
            <div className="rounded-lg border border-cyan-500/30 bg-cyan-500/15 p-2 text-cyan-300">
              <Bot className="h-5 w-5" />
            </div>
            <div>
              <h1 className="text-base font-semibold">Space AIES 控制台</h1>
              <p className="text-xs text-slate-400">全功能管理 & 账号池监控台</p>
            </div>
          </div>
          <label className="mt-5 block text-xs text-slate-400">
            访问口令 (`state/ui_auth.json`)
            <div className="relative mt-1.5">
              <KeyRound className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-500" />
              <input
                type="password"
                name="agui_console_token"
                id="agui_console_token"
                autoComplete="off"
                data-lpignore="true"
                data-1p-ignore="true"
                autoFocus
                placeholder="输入 agui-..."
                value={loginToken}
                onChange={(e) => setLoginToken(e.target.value)}
                className="w-full rounded-xl border border-slate-700 bg-[#090d16] py-2 pl-9 pr-3 text-sm text-slate-100 focus:border-cyan-500 focus:outline-none"
              />
            </div>
          </label>
          {loginErr && <p className="mt-2 text-xs text-rose-400">{loginErr}</p>}
          <button
            type="submit"
            className="mt-4 w-full rounded-xl bg-cyan-500 px-4 py-2 text-xs font-semibold text-slate-950 transition hover:bg-cyan-400"
          >
            解锁控制台
          </button>
        </form>
      </div>
    );
  }

  const host = overview?.host || {};

  return (
    <div
      style={{ '--nav-w': `${navWidth}px` }}
      className="flex min-h-screen min-w-0 bg-[#090d16] text-slate-100"
    >
      {/* Sidebar */}
      <aside
        className={`hidden shrink-0 flex-col border-r border-slate-800/90 bg-[#0b101b] md:sticky md:top-0 md:flex md:h-screen ${
          navCollapsed ? 'md:w-14' : 'md:w-[var(--nav-w)]'
        }`}
      >
        <div
          className={`flex items-center border-b border-slate-800/80 ${
            navCollapsed ? 'flex-col gap-2 px-2 py-3' : 'justify-between gap-2 px-3.5 py-3.5'
          }`}
        >
          <div className="flex min-w-0 items-center gap-2.5">
            <div
              title={navCollapsed ? 'Space AIES 控制台' : undefined}
              className="shrink-0 rounded-lg border border-cyan-500/30 bg-cyan-500/15 p-1.5 text-cyan-300"
            >
              <Bot className="h-4 w-4" />
            </div>
            {!navCollapsed && (
              <div className="min-w-0">
                <div className="truncate text-sm font-semibold text-slate-100">Space AIES</div>
                <div className="truncate text-[11px] text-slate-400">主控台</div>
              </div>
            )}
          </div>
          <button
            type="button"
            onClick={() => setNavCollapsed((v) => !v)}
            title={navCollapsed ? '展开左侧主导航栏' : '折叠左侧主导航栏（图标模式）'}
            aria-label={navCollapsed ? '展开左侧主导航栏' : '折叠左侧主导航栏'}
            className="shrink-0 rounded-md border border-slate-800 bg-[#0f1627] p-1 text-slate-400 transition hover:border-cyan-500/50 hover:text-cyan-200"
          >
            {navCollapsed ? <PanelLeftOpen className="h-3.5 w-3.5" /> : <PanelLeftClose className="h-3.5 w-3.5" />}
          </button>
        </div>
        <nav className={`flex-1 overflow-y-auto ${navCollapsed ? 'space-y-3 p-2' : 'space-y-4 p-3'}`}>
          {NAV_GROUPS.map((grp, grpIdx) => (
            <div key={grp.group} className="space-y-1">
              {!navCollapsed ? (
                <div className="truncate px-2.5 pb-1 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                  {grp.group}
                </div>
              ) : grpIdx > 0 ? (
                <div className="mx-1.5 border-t border-slate-800/80" />
              ) : null}
              {grp.items.map(({ id, label, icon: Icon, badge }) => {
                const isPoolsItem = id === 'pools';
                const installedPools = overview?.pools || [];
                const gk = overview?.email_steward?.gmail_keepalive || {};
                const shortName = (p) => String(p?.label || p?.pool || '').replace(/\s*\(\+\s*:\d+\)/g, '').replace(/\s*\(agy\)/g, '').trim();

                if (isPoolsItem && !navCollapsed) {
                  const isPoolsHome = tab === 'pools' && (selectedPool === 'home' || !selectedPool);
                  return (
                    <div key={id} className={`rounded-xl border transition ${tab === 'pools' ? 'border-slate-800/90 bg-[#0f1627]/70 p-1' : 'border-transparent'}`}>
                      <div className="flex items-center gap-1">
                        <button
                          type="button"
                          onClick={() => { setTab('pools'); setSelectedPool('home'); }}
                          className={`flex flex-1 min-w-0 items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-xs font-medium transition ${
                            isPoolsHome
                              ? 'border border-cyan-500/40 bg-cyan-500/15 text-cyan-100'
                              : tab === 'pools'
                              ? 'border border-transparent text-slate-200 hover:bg-slate-800/60'
                              : 'border border-transparent text-slate-400 hover:bg-slate-800/50 hover:text-slate-200'
                          }`}
                        >
                          <span className="flex min-w-0 items-center gap-2.5">
                            <Icon className="h-4 w-4 shrink-0" />
                            <span className="truncate">{label}</span>
                          </span>
                        </button>
                        <button
                          type="button"
                          onClick={(e) => { e.stopPropagation(); setPoolsTreeOpen((v) => !v); }}
                          title={poolsTreeOpen ? '收起已安装平台插件' : '展开已安装平台插件'}
                          className="inline-flex shrink-0 items-center gap-0.5 rounded-md border border-transparent px-1.5 py-1.5 text-[10px] font-mono text-slate-400 hover:border-slate-700 hover:bg-slate-800/70 hover:text-slate-200"
                        >
                          <span>{installedPools.length}</span>
                          {poolsTreeOpen ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
                        </button>
                      </div>

                      {poolsTreeOpen && (
                        <div className="ml-3 mt-1 space-y-0.5 border-l border-slate-800/90 pl-2 pb-1">
                          <button
                            type="button"
                            onClick={() => { setTab('pools'); setSelectedPool('by-email'); }}
                            className={`flex w-full items-center justify-between gap-2 rounded-lg px-2 py-1.5 text-[11.5px] transition ${
                              tab === 'pools' && selectedPool === 'by-email'
                                ? 'bg-emerald-500/15 text-emerald-200 font-medium'
                                : 'text-slate-400 hover:bg-slate-800/50 hover:text-slate-200'
                            }`}
                          >
                            <span className="flex min-w-0 items-center gap-1.5">
                              <Lock className="h-3 w-3 shrink-0 text-emerald-400" />
                              <span className="truncate">邮箱固化底座</span>
                            </span>
                            {Number(gk.total || 0) > 0 && (
                              <span className="shrink-0 font-mono text-[10px] tabular-nums text-emerald-400">
                                {gk.sealed ?? 0}/{gk.total}
                              </span>
                            )}
                          </button>

                          {installedPools.map((p) => {
                            const ok = Number(p?.summary?.ok || 0);
                            const tot = Number(p?.summary?.total || 0);
                            const activeItem = tab === 'pools' && selectedPool === p.pool;
                            return (
                              <button
                                key={p.pool}
                                type="button"
                                onClick={() => { setTab('pools'); setSelectedPool(p.pool); }}
                                className={`flex w-full items-center justify-between gap-1.5 rounded-lg px-2 py-1.5 text-[11.5px] transition ${
                                  activeItem
                                    ? 'border border-cyan-500/35 bg-cyan-500/15 text-cyan-100 font-medium'
                                    : 'border border-transparent text-slate-400 hover:bg-slate-800/50 hover:text-slate-200'
                                }`}
                              >
                                <span className="flex min-w-0 items-center gap-1.5">
                                  <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${ok > 0 ? 'bg-emerald-400' : 'bg-slate-600'}`} />
                                  <PlatformLogo id={p.pool} size="xs" />
                                  <span className="truncate">{shortName(p)}</span>
                                </span>
                                <span className={`shrink-0 font-mono text-[10px] tabular-nums ${ok > 0 ? 'text-slate-300' : 'text-slate-600'}`}>
                                  {ok}/{tot}
                                </span>
                              </button>
                            );
                          })}

                          <button
                            type="button"
                            onClick={() => { setTab('pools'); setSelectedPool('plugin-store'); }}
                            className={`mt-1 flex w-full items-center justify-center gap-1 rounded-lg border border-dashed px-2 py-1.5 text-[11px] font-medium transition ${
                              tab === 'pools' && (selectedPool === 'plugin-store' || selectedPool === 'free-plugins')
                                ? 'border-cyan-400/70 bg-cyan-500/15 text-cyan-100'
                                : 'border-slate-700/80 text-cyan-300/90 hover:border-cyan-500/50 hover:bg-cyan-500/10'
                            }`}
                          >
                            <Plus className="h-3 w-3" />
                            <span>插件生态市场</span>
                          </button>
                        </div>
                      )}
                    </div>
                  );
                }

                const isRemoteItem = id === 'remote-desktop';
                if (isRemoteItem && !navCollapsed) {
                  const installedRemote = (overview?.remote_plugins || []).filter((rp) => rp.installed);
                  const isRemoteHome = tab === 'remote-desktop' && (selectedRemotePlugin === 'home' || !selectedRemotePlugin);
                  const RemoteIconFor = (rpId) => {
                    if (rpId === 'virtual-phone') return Smartphone;
                    if (rpId === 'physical-phone') return Wifi;
                    return Monitor;
                  };
                  return (
                    <div key={id} className={`rounded-xl border transition ${tab === 'remote-desktop' ? 'border-slate-800/90 bg-[#0f1627]/70 p-1' : 'border-transparent'}`}>
                      <div className="flex items-center gap-1">
                        <button
                          type="button"
                          onClick={() => { setTab('remote-desktop'); setSelectedRemotePlugin('home'); }}
                          className={`flex flex-1 min-w-0 items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-xs font-medium transition ${
                            isRemoteHome
                              ? 'border border-cyan-500/40 bg-cyan-500/15 text-cyan-100'
                              : tab === 'remote-desktop'
                              ? 'border border-transparent text-slate-200 hover:bg-slate-800/60'
                              : 'border border-transparent text-slate-400 hover:bg-slate-800/50 hover:text-slate-200'
                          }`}
                        >
                          <span className="flex min-w-0 items-center gap-2.5">
                            <Icon className="h-4 w-4 shrink-0" />
                            <span className="truncate">{label}</span>
                          </span>
                        </button>
                        <button
                          type="button"
                          onClick={(e) => { e.stopPropagation(); setRemoteTreeOpen((v) => !v); }}
                          title={remoteTreeOpen ? '收起远程设备插件' : '展开远程设备插件'}
                          className="inline-flex shrink-0 items-center gap-0.5 rounded-md border border-transparent px-1.5 py-1.5 text-[10px] font-mono text-slate-400 hover:border-slate-700 hover:bg-slate-800/70 hover:text-slate-200"
                        >
                          <span>{installedRemote.length}</span>
                          {remoteTreeOpen ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
                        </button>
                      </div>

                      {remoteTreeOpen && (
                        <div className="ml-3 mt-1 space-y-0.5 border-l border-slate-800/90 pl-2 pb-1">
                          {installedRemote.map((rp) => {
                            const RpIcon = RemoteIconFor(rp.id);
                            const activeRp = tab === 'remote-desktop' && selectedRemotePlugin === rp.id;
                            return (
                              <button
                                key={rp.id}
                                type="button"
                                onClick={() => { setTab('remote-desktop'); setSelectedRemotePlugin(rp.id); }}
                                className={`flex w-full items-center justify-between gap-1.5 rounded-lg px-2 py-1.5 text-[11.5px] transition ${
                                  activeRp
                                    ? 'border border-cyan-500/35 bg-cyan-500/15 text-cyan-100 font-medium'
                                    : 'border border-transparent text-slate-400 hover:bg-slate-800/50 hover:text-slate-200'
                                }`}
                              >
                                <span className="flex min-w-0 items-center gap-1.5">
                                  <RpIcon className="h-3.5 w-3.5 shrink-0 text-cyan-300/90" />
                                  <span className="truncate">{rp.short_label || rp.name}</span>
                                </span>
                              </button>
                            );
                          })}
                          <button
                            type="button"
                            onClick={() => { setTab('remote-desktop'); setSelectedRemotePlugin('store'); }}
                            className={`mt-1 flex w-full items-center justify-center gap-1 rounded-lg border border-dashed px-2 py-1.5 text-[11px] font-medium transition ${
                              tab === 'remote-desktop' && selectedRemotePlugin === 'store'
                                ? 'border-cyan-400/70 bg-cyan-500/15 text-cyan-100'
                                : 'border-slate-700/80 text-cyan-300/90 hover:border-cyan-500/50 hover:bg-cyan-500/10'
                            }`}
                          >
                            <Plus className="h-3 w-3" />
                            <span>远程设备插件</span>
                          </button>
                        </div>
                      )}
                    </div>
                  );
                }

                return (
                  <button
                    key={id}
                    type="button"
                    onClick={() => { setTab(id); if (isPoolsItem) setSelectedPool('home'); if (isRemoteItem) setSelectedRemotePlugin('home'); }}
                    title={navCollapsed ? (badge ? `${label} (${badge})` : label) : undefined}
                    aria-label={label}
                    className={`relative flex w-full items-center rounded-lg text-xs font-medium transition ${
                      navCollapsed ? 'justify-center px-0 py-2' : 'justify-between gap-2 px-3 py-2'
                    } ${
                      tab === id
                        ? 'border border-cyan-500/35 bg-cyan-500/15 text-cyan-200'
                        : 'border border-transparent text-slate-400 hover:bg-slate-800/50 hover:text-slate-200'
                    }`}
                  >
                    {navCollapsed ? (
                      <>
                        <Icon className="h-4 w-4 shrink-0" />
                        {badge && (
                          <span className="absolute right-1.5 top-1.5 h-1.5 w-1.5 rounded-full bg-cyan-400" />
                        )}
                      </>
                    ) : (
                      <>
                        <span className="flex min-w-0 items-center gap-2.5">
                          <Icon className="h-4 w-4 shrink-0" />
                          <span className="truncate">{label}</span>
                        </span>
                        {badge && (
                          <span className="shrink-0 rounded-full border border-cyan-500/35 bg-cyan-500/15 px-1.5 py-0.5 text-[9.5px] font-semibold text-cyan-300">
                            {badge}
                          </span>
                        )}
                      </>
                    )}
                  </button>
                );
              })}
            </div>
          ))}
        </nav>
        <div className={`border-t border-slate-800/80 text-[11px] text-slate-400 ${navCollapsed ? 'flex flex-col items-center gap-2 p-2' : 'space-y-1 p-3'}`}>
          {navCollapsed ? (
            <>
              <div
                title={`Host: ${host.hostname || '-'}\n${host.mesh_label || 'Tailscale'}: ${host.mesh_ip || host.tailscale_ip || '-'}${host.mesh_provider && host.mesh_provider !== 'tailscale' && host.tailscale_ip ? `\nTailscale (备): ${host.tailscale_ip}` : ''}\nUptime: ${fmtUptime(host.uptime_sec)}${authRequired ? '' : '\n本机 / 内网免密直连'}`}
                className="flex h-7 w-7 items-center justify-center rounded-lg border border-emerald-500/25 bg-emerald-500/10"
              >
                <span className="h-2 w-2 rounded-full bg-emerald-400" />
              </div>
              {authRequired && (
                <button
                  type="button"
                  onClick={handleLogout}
                  title="退出登录"
                  aria-label="退出登录"
                  className="flex h-7 w-7 items-center justify-center rounded-lg border border-slate-800 text-slate-400 hover:bg-slate-800 hover:text-slate-200"
                >
                  <LogOut className="h-3.5 w-3.5" />
                </button>
              )}
            </>
          ) : (
            <>
              <div className="flex justify-between gap-2"><span>Host</span><span className="truncate text-slate-200">{host.hostname || '-'}</span></div>
              <div className="flex justify-between gap-2" title={host.tailscale_ip ? `Tailscale 备用IP: ${host.tailscale_ip}` : undefined}>
                <span className={host.mesh_provider && host.mesh_provider !== 'tailscale' ? 'text-cyan-300 font-medium' : ''}>
                  {host.mesh_label || 'Tailscale'}
                </span>
                <span className="truncate font-mono text-slate-200">{host.mesh_ip || host.tailscale_ip || '-'}</span>
              </div>
              <div className="flex justify-between gap-2"><span>Uptime</span><span className="truncate">{fmtUptime(host.uptime_sec)}</span></div>
              {authRequired ? (
                <button
                  type="button"
                  onClick={handleLogout}
                  className="mt-2 flex w-full items-center justify-center gap-1.5 rounded-lg border border-slate-800 py-1.5 text-xs text-slate-400 hover:bg-slate-800 hover:text-slate-200"
                >
                  <LogOut className="h-3.5 w-3.5" /> 退出登录
                </button>
              ) : (
                <div className="mt-2 rounded-lg border border-emerald-500/25 bg-emerald-500/10 py-1 text-center text-[10px] text-emerald-300">
                  本机 / 内网免密直连
                </div>
              )}
            </>
          )}
        </div>
      </aside>

      {/* Main Nav Sidebar Splitter (drag to resize when expanded, click chevron to collapse/expand) */}
      <div
        role={navCollapsed ? undefined : 'separator'}
        aria-orientation={navCollapsed ? undefined : 'vertical'}
        aria-label={navCollapsed ? undefined : '拖动调整主导航栏宽度'}
        tabIndex={navCollapsed ? undefined : 0}
        title={navCollapsed ? undefined : `按住左右拖动调整主导航栏宽度（当前 ${navWidth}px，双击恢复 ${NAV_WIDTH_DEFAULT}px）`}
        onPointerDown={navCollapsed ? undefined : startNavResize}
        onDoubleClick={navCollapsed ? undefined : () => setNavWidth(NAV_WIDTH_DEFAULT)}
        onKeyDown={navCollapsed ? undefined : (e) => {
          if (e.key === 'ArrowLeft') { e.preventDefault(); setNavWidth((w) => Math.max(NAV_WIDTH_MIN, w - 12)); }
          if (e.key === 'ArrowRight') { e.preventDefault(); setNavWidth((w) => Math.min(NAV_WIDTH_MAX, w + 12)); }
        }}
        className={`group relative hidden shrink-0 select-none items-center justify-center focus:outline-none md:sticky md:top-0 md:flex md:h-screen z-30 ${
          navCollapsed ? 'w-0' : 'w-2.5 -mx-1 cursor-col-resize touch-none'
        }`}
      >
        {!navCollapsed && (
          <>
            <div
              className={`h-full w-px transition-colors ${
                draggingNav
                  ? 'bg-cyan-400 shadow-[0_0_8px_rgba(34,211,238,0.65)]'
                  : 'bg-transparent group-hover:bg-cyan-400/80'
              }`}
            />
            <span
              className={`pointer-events-none absolute top-1/2 -translate-y-24 rounded border px-0.5 py-2 transition ${
                draggingNav
                  ? 'border-cyan-400 bg-cyan-950 text-cyan-200'
                  : 'border-slate-700/80 bg-[#0f1627] text-slate-500 opacity-70 group-hover:border-cyan-400/70 group-hover:text-cyan-300 group-hover:opacity-100'
              }`}
            >
              <GripVertical className="h-3.5 w-2.5" />
            </span>
            {draggingNav && (
              <span className="pointer-events-none absolute top-3 left-2.5 z-40 whitespace-nowrap rounded border border-cyan-500/60 bg-[#070b14]/95 px-1.5 py-0.5 font-mono text-[10px] text-cyan-200 shadow-lg">
                {navWidth}px
              </span>
            )}
          </>
        )}
        <button
          type="button"
          onPointerDown={(e) => e.stopPropagation()}
          onClick={(e) => {
            e.stopPropagation();
            setNavCollapsed((v) => !v);
          }}
          title={navCollapsed ? '展开左侧主导航栏' : '折叠左侧主导航栏'}
          aria-label={navCollapsed ? '展开主导航栏' : '折叠主导航栏'}
          className={`absolute top-1/2 z-40 flex h-14 w-4 -translate-y-1/2 items-center justify-center rounded-full border shadow-lg transition ${
            navCollapsed
              ? 'left-0.5 border-cyan-500/60 bg-cyan-950/90 text-cyan-200 hover:border-cyan-400 hover:bg-cyan-900'
              : 'left-1/2 -translate-x-1/2 border-slate-600/90 bg-[#131c31]/95 text-slate-300 hover:border-cyan-400 hover:bg-cyan-950/90 hover:text-cyan-200'
          }`}
        >
          {navCollapsed ? <ChevronRight className="h-3 w-3" /> : <ChevronLeft className="h-3 w-3" />}
        </button>
      </div>

      {/* Main Content */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex flex-wrap items-center justify-between gap-3 border-b border-slate-800/90 bg-[#0b101b]/95 px-5 py-3 backdrop-blur">
          <div className="flex flex-wrap items-center gap-2 md:hidden">
            {NAV_ITEMS.map(({ id, label }) => (
              <button
                key={id}
                onClick={() => {
                  setTab(id);
                  if (id === 'pools') setSelectedPool('home');
                  if (id === 'remote-desktop') setSelectedRemotePlugin('home');
                }}
                className={`rounded-md px-2.5 py-1 text-xs ${tab === id ? 'bg-cyan-500/20 text-cyan-200' : 'text-slate-400'}`}
              >
                {label}
              </button>
            ))}
          </div>
          <div className="hidden items-center gap-4 text-xs text-slate-400 tabular-nums md:flex">
            {navCollapsed && (
              <button
                type="button"
                onClick={() => setNavCollapsed(false)}
                title="展开左侧主导航栏"
                className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-800/80 px-2 py-1 text-[11px] text-cyan-200 hover:border-cyan-500/50 hover:bg-slate-700"
              >
                <PanelLeftOpen className="h-3.5 w-3.5" /> 导航
              </button>
            )}
            <span className="inline-flex items-center gap-1.5 text-slate-200 font-medium">
              <Activity className="h-3.5 w-3.5 text-emerald-400" />
              {NAV_ITEMS.find((n) => n.id === tab)?.label}
            </span>
            <span>CPU Load {(host.loadavg || [])[0] ?? '-'} ({host.cpu_count || '-'}c)</span>
            <span>内存 {host.mem_used_mb || 0}/{host.mem_total_mb || 0} MB</span>
            <span>磁盘空闲 {host.disk_root_free_gb || '-'} GB</span>
            <span className={host.clash_7890_up ? 'text-emerald-400' : 'text-amber-400'}>
              代理:7890 {host.clash_7890_up ? '通' : '直连/未开'}
            </span>
          </div>
          <div className="flex items-center gap-2">
            <label className="flex cursor-pointer items-center gap-1.5 text-xs text-slate-400">
              <input
                type="checkbox"
                checked={autoRefresh}
                onChange={(e) => setAutoRefresh(e.target.checked)}
                className="rounded border-slate-700 bg-slate-900 accent-cyan-500"
              />
              45s 自动刷新
            </label>
            <button
              onClick={() => refreshOverview(true)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-2.5 py-1 text-xs text-slate-200 hover:bg-slate-700"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? 'animate-spin' : ''}`} />
              刷新
            </button>
          </div>
        </header>

        <main className="flex-1 p-5">
          <TabErrorBoundary key={tab}>
            <Suspense fallback={<TabLoadingFallback />}>
              {visitedTabs.has('network') && (
                <div className={tab === 'network' ? '' : 'hidden'}>
                  <NetworkTab isActive={tab === 'network'} onRefreshOverview={refreshOverview} notify={notify} />
                </div>
              )}
              {visitedTabs.has('gateway') && (
                <div className={tab === 'gateway' ? '' : 'hidden'}>
                  <GatewayTab onNavigate={navigateTo} notify={notify} />
                </div>
              )}
              {visitedTabs.has('pools') && (
                <div className={tab === 'pools' ? '' : 'hidden'}>
                  <PoolsTab
                    pools={overview?.pools || []}
                    emailSteward={overview?.email_steward || null}
                    selectedPool={selectedPool}
                    isActive={tab === 'pools'}
                    onSelectPool={setSelectedPool}
                    onNavigateHome={() => setSelectedPool('home')}
                    onOpenRemoteDesktop={openRemoteDesktop}
                    onRefreshOverview={refreshOverview}
                    onNavigate={navigateTo}
                    refreshTick={poolRefreshTick}
                    notify={notify}
                  />
                </div>
              )}
              {visitedTabs.has('remote-desktop') && (
                <div className={tab === 'remote-desktop' ? '' : 'hidden'}>
                  <RemoteDesktopTab
                    isActive={tab === 'remote-desktop'}
                    pools={overview?.pools || []}
                    remotePlugins={overview?.remote_plugins || []}
                    selectedPlugin={selectedRemotePlugin}
                    onSelectPlugin={setSelectedRemotePlugin}
                    onRefreshOverview={refreshOverview}
                    desktopIntent={desktopIntent}
                    onConsumeIntent={() => setDesktopIntent(null)}
                    onNavigatePool={(p) => navigateTo('pools', p)}
                    onFlowVerified={handleFlowVerified}
                    notify={notify}
                  />
                </div>
              )}
              {visitedTabs.has('agent-chat') && (
                <div className={tab === 'agent-chat' ? '' : 'hidden'}>
                  <AgentChatTab isActive={tab === 'agent-chat'} notify={notify} />
                </div>
              )}
              {visitedTabs.has('group-chat') && (
                <div className={tab === 'group-chat' ? '' : 'hidden'}>
                  <GroupChatTab isActive={tab === 'group-chat'} notify={notify} />
                </div>
              )}
              {visitedTabs.has('orchestration') && (
                <div className={tab === 'orchestration' ? '' : 'hidden'}>
                  <OrchestrationTab notify={notify} />
                </div>
              )}
              {visitedTabs.has('creative-studio') && (
                <div className={tab === 'creative-studio' ? '' : 'hidden'}>
                  <CreativeStudioTab
                    notify={notify}
                    onNavigate={navigateTo}
                    handoffDraft={studioHandoffDraft}
                    onConsumeHandoff={() => setStudioHandoffDraft(null)}
                  />
                </div>
              )}
              {visitedTabs.has('bridges') && (
                <div className={tab === 'bridges' ? '' : 'hidden'}>
                  <BridgesTab
                    bridges={overview?.bridges}
                    overviewError={overviewError}
                    loadingOverview={refreshing}
                    pools={overview?.pools || []}
                    onRefresh={refreshOverview}
                    notify={notify}
                  />
                </div>
              )}
              {visitedTabs.has('rules') && (
                <div className={tab === 'rules' ? '' : 'hidden'}>
                  <RulesLogsTab notify={notify} />
                </div>
              )}
            </Suspense>
          </TabErrorBoundary>
        </main>
      </div>

      {inlineDesktopIntent && (
        <Suspense fallback={null}>
          <InlineRemoteLoginOverlay
            intent={inlineDesktopIntent}
            isOnRemoteTab={tab === 'remote-desktop'}
            onClose={() => setInlineDesktopIntent(null)}
            onOpenFullTab={openFullRemoteDesktopTab}
            onFlowVerified={handleFlowVerified}
            notify={notify}
          />
        </Suspense>
      )}

      {toast && (
        <div
          className={`fixed bottom-5 right-5 z-[70] max-w-md rounded-xl border px-4 py-2.5 text-xs shadow-2xl ${
            toast.type === 'error'
              ? 'border-rose-500/40 bg-rose-950/95 text-rose-100'
              : toast.type === 'warning'
              ? 'border-amber-500/40 bg-amber-950/95 text-amber-100'
              : 'border-emerald-500/40 bg-emerald-950/95 text-emerald-100'
          }`}
        >
          {toast.msg}
        </div>
      )}
    </div>
  );
}

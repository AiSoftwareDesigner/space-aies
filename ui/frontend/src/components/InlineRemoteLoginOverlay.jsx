import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle, Bot, CheckCircle2, ChevronDown, ChevronUp, Clock,
  ExternalLink, Globe, KeyRound, Loader2, Lock, Maximize2, Minimize2,
  Monitor, Pause, RefreshCw, Save, ShieldAlert, Smartphone, X, XCircle, Zap,
} from 'lucide-react';
import { apiFetch } from '../api';
import RemoteDesktopViewer from './RemoteDesktopViewer';
import { ActionBtn } from './UiPrimitives';

const LOGIN_HINT_BADGE = {
  page_ready: { label: '已打开目标页 / 可查看状态', cls: 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200' },
  logged_out: { label: '待登录 / 需账号验证', cls: 'border-amber-500/45 bg-amber-500/15 text-amber-200' },
  challenge: { label: '触发人机验证 / Cloudflare', cls: 'border-rose-500/45 bg-rose-500/15 text-rose-200' },
  loaded: { label: '页面已加载', cls: 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200' },
  loading: { label: '启动加载中...', cls: 'border-slate-700 bg-slate-800/80 text-slate-300' },
  closed: { label: '已关闭', cls: 'border-slate-800 bg-slate-900 text-slate-500' },
};

const FLOW_STEPS = [
  { key: 'starting_desktop', label: '1. 拉起桌面' },
  { key: 'auto_stepping', label: '2. 自动步进' },
  { key: 'needs_human', label: '3. 人工接管' },
  { key: 'verifying', label: '4. 自动核验' },
  { key: 'auto_teardown', label: '5. 自动回收' },
];

const REASON_LABELS = {
  phone_verify: '手机号验证',
  sms_otp: 'SMS / 验证码',
  two_factor: '2FA / 两步验证',
  captcha: 'CAPTCHA 人机验证',
  security_challenge: 'Google 安全挑战',
  account_mismatch: '账号不匹配',
  manual_login: '待手动登录',
  account_banned: 'Kaggle 账号已被封禁',
  timeout: '等待超时',
};

const TERMINAL_STATES = new Set(['verified', 'cancelled', 'failed', 'closed']);

const FINISHED_BADGE_MAP = {
  verified: { label: '已登录成功', cls: 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200', cardCls: 'border-emerald-500/35 bg-emerald-950/20' },
  banned: { label: '账号已被封禁', cls: 'border-rose-500/50 bg-rose-500/15 text-rose-200', cardCls: 'border-rose-500/35 bg-rose-950/20' },
  failed: { label: '执行失败', cls: 'border-rose-500/50 bg-rose-500/15 text-rose-200', cardCls: 'border-rose-500/35 bg-rose-950/20' },
  timed_out: { label: '等待超时已回收', cls: 'border-amber-500/45 bg-amber-500/15 text-amber-200', cardCls: 'border-amber-500/30 bg-amber-950/20' },
  cancelled: { label: '已取消', cls: 'border-slate-700 bg-slate-800/80 text-slate-300', cardCls: 'border-slate-800 bg-[#090d16]' },
  closed: { label: '已关闭', cls: 'border-slate-700 bg-slate-800/80 text-slate-400', cardCls: 'border-slate-800 bg-[#090d16]' },
};

const QUICK_URLS_BY_POOL = {
  'google-media': [
    { label: 'Kaggle 验证页', url: 'https://www.kaggle.com/settings/account' },
    { label: 'Kaggle 主页', url: 'https://www.kaggle.com/' },
    { label: 'Colab', url: 'https://colab.research.google.com/?hl=en' },
    { label: 'Flow 创作', url: 'https://labs.google/fx/tools/flow' },
    { label: 'Gmail收件箱', url: 'https://mail.google.com/mail/u/0/#inbox' },
  ],
  'google-web': [
    { label: 'AI Mode', url: 'https://www.google.com/search?udm=50&hl=en' },
    { label: 'Gmail收件箱', url: 'https://mail.google.com/mail/u/0/#inbox' },
  ],
  'gemini-web': [
    { label: 'Gemini 主页', url: 'https://gemini.google.com/app' },
    { label: 'Gmail收件箱', url: 'https://mail.google.com/mail/u/0/#inbox' },
  ],
  'deepseek-web': [
    { label: 'DeepSeek 国际版', url: 'https://chat.deepseek.com/' },
    { label: '登录页', url: 'https://chat.deepseek.com/sign_in' },
  ],
  'chatgpt-web': [
    { label: 'ChatGPT 主页', url: 'https://chatgpt.com/' },
  ],
  chatgpt: [
    { label: 'ChatGPT / Codex', url: 'https://chatgpt.com/' },
  ],
  claude: [
    { label: 'Claude 官网', url: 'https://claude.ai/' },
  ],
  cursor: [
    { label: 'Cursor 控制台', url: 'https://cursor.com/dashboard' },
  ],
  workbuddy: [
    { label: 'WorkBuddy 国际页', url: 'https://www.codebuddy.ai/' },
    { label: 'Gmail收件箱', url: 'https://mail.google.com/mail/u/0/#inbox' },
  ],
  antigravity: [
    { label: 'Google 账号主页', url: 'https://myaccount.google.com/' },
    { label: 'Gmail收件箱', url: 'https://mail.google.com/mail/u/0/#inbox' },
  ],
  aistudio: [
    { label: 'AI Studio Key 页', url: 'https://aistudio.google.com/apikey' },
    { label: 'Gmail收件箱', url: 'https://mail.google.com/mail/u/0/#inbox' },
  ],
  onemin: [
    { label: '1min 主页', url: 'https://app.1min.ai/' },
    { label: 'API Keys 页', url: 'https://app.1min.ai/api' },
    { label: '免费积分页', url: 'https://app.1min.ai/free-credits' },
    { label: 'Gmail收件箱', url: 'https://mail.google.com/mail/u/0/#inbox' },
  ],
  apinex: [
    { label: 'APInex 概览', url: 'https://apinex.bond/overview' },
    { label: 'APInex 登录', url: 'https://apinex.bond/login' },
    { label: 'Gmail收件箱', url: 'https://mail.google.com/mail/u/0/#inbox' },
  ],
  zemith: [
    { label: 'Zemith 应用', url: 'https://www.zemith.com/app' },
    { label: 'Gmail收件箱', url: 'https://mail.google.com/mail/u/0/#inbox' },
  ],
  parallax: [
    { label: 'Parallax 登录', url: 'https://parallax.kr/signin' },
    { label: 'Gmail收件箱', url: 'https://mail.google.com/mail/u/0/#inbox' },
  ],
  overchat: [
    { label: 'Overchat AI', url: 'https://overchat.ai/web/' },
    { label: 'Gmail收件箱', url: 'https://mail.google.com/mail/u/0/#inbox' },
  ],
  email: [
    { label: 'Gmail收件箱', url: 'https://mail.google.com/mail/u/0/#inbox' },
    { label: 'Gemini 主页', url: 'https://gemini.google.com/app' },
    { label: 'Google AI Mode', url: 'https://www.google.com/search?udm=50&hl=en' },
    { label: 'Google 账号主页', url: 'https://myaccount.google.com/' },
  ],
};

function isBannedFlow(fl) {
  return Boolean(fl && (fl.failed_reason_code === 'account_banned' || fl.human_reason_code === 'account_banned'));
}

function isFinishedFlow(fl) {
  if (!fl) return false;
  return TERMINAL_STATES.has(fl.state) || (fl.state === 'needs_human' && fl.human_reason_code === 'account_banned');
}

function getFinishedBadge(fl) {
  if (fl?.state === 'verified') return FINISHED_BADGE_MAP.verified;
  if (isBannedFlow(fl)) return FINISHED_BADGE_MAP.banned;
  if (fl?.state === 'failed') return FINISHED_BADGE_MAP.failed;
  if (fl?.state === 'closed' && fl?.timed_out) return FINISHED_BADGE_MAP.timed_out;
  if (fl?.state === 'cancelled') return FINISHED_BADGE_MAP.cancelled;
  return FINISHED_BADGE_MAP.closed;
}

function fmtCountdown(sec) {
  const n = Math.max(0, Number(sec || 0));
  const m = Math.floor(n / 60);
  const s = Math.floor(n % 60);
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

export default function InlineRemoteLoginOverlay({
  intent,
  isOnRemoteTab = false,
  onClose,
  onOpenFullTab,
  onFlowVerified,
  notify,
}) {
  const [target, setTarget] = useState(intent?.target || 'recovery');
  const [minimized, setMinimized] = useState(false);
  const [loginFlows, setLoginFlows] = useState(() => (intent?.flow ? [intent.flow] : []));
  const [sessions, setSessions] = useState(() => (intent?.session ? [intent.session] : []));
  const [actionBusyId, setActionBusyId] = useState('');
  const [mobileBusy, setMobileBusy] = useState('');
  const [expandedLogIds, setExpandedLogIds] = useState({});
  const [refreshing, setRefreshing] = useState(false);

  const terminalNotifiedRef = useRef(new Set());
  const flowsInitializedRef = useRef(false);
  const loadBusyRef = useRef(false);
  const lastIntentTsRef = useRef(0);

  const loadState = useCallback(async ({ manual = false } = {}) => {
    if (!manual && typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
    if (loadBusyRef.current) return;
    loadBusyRef.current = true;
    if (manual) setRefreshing(true);
    try {
      const [sessSettled, flowSettled] = await Promise.allSettled([
        apiFetch('/api/pools/remote-desktop/sessions', { timeoutMs: 8000 }),
        apiFetch('/api/pools/remote-desktop/login-flows', { timeoutMs: 8000 }),
      ]);
      if (sessSettled.status === 'fulfilled' && Array.isArray(sessSettled.value?.sessions)) {
        setSessions(sessSettled.value.sessions);
      }
      if (flowSettled.status === 'fulfilled' && Array.isArray(flowSettled.value?.flows)) {
        const fls = flowSettled.value.flows;
        setLoginFlows(fls);
        const nowSec = Math.floor(Date.now() / 1000);
        const firstPoll = !flowsInitializedRef.current;
        flowsInitializedRef.current = true;
        for (const fl of fls) {
          if (!fl?.flow_id || !isFinishedFlow(fl) || terminalNotifiedRef.current.has(fl.flow_id)) continue;
          terminalNotifiedRef.current.add(fl.flow_id);
          const finishTs = Number(fl.finished_at || fl.updated_at || 0);
          if (firstPoll && finishTs > 0 && (nowSec - finishTs) > 25) {
            continue;
          }
          if (fl.state === 'verified') {
            notify?.(`自动核验通过: ${fl.pool}/${fl.account} (${fl.platform}) — ${fl.verify_detail || '已写回账号池状态'}`, 'success');
            onFlowVerified?.(fl);
          } else if (fl.state === 'failed' || isBannedFlow(fl)) {
            notify?.(`登录异常/失败: ${fl.pool}/${fl.account} (${fl.platform}) — ${fl.error || fl.human_banner || fl.verify_detail || fl.teardown_reason || '执行失败'}`, 'error');
            onFlowVerified?.(fl);
          } else if (fl.state === 'closed' && fl.timed_out) {
            notify?.(`等待人工接管超时: ${fl.pool}/${fl.account} — ${fl.timed_out_banner || '已自动回收桌面窗口'}`, 'warning');
            onFlowVerified?.(fl);
          }
        }
      }
    } catch {
      // keep existing state on transient error
    } finally {
      loadBusyRef.current = false;
      if (manual) setRefreshing(false);
    }
  }, [notify, onFlowVerified]);

  // Seed immediately when a new intent arrives
  useEffect(() => {
    if (!intent || !intent._ts || intent._ts === lastIntentTsRef.current) return;
    lastIntentTsRef.current = intent._ts;
    setMinimized(false);
    setTarget(intent.target || 'recovery');
    if (intent.flow?.flow_id) {
      setLoginFlows((prev) => [intent.flow, ...prev.filter((f) => f.flow_id !== intent.flow.flow_id)]);
    }
    if (intent.session?.session_id) {
      setSessions((prev) => [intent.session, ...prev.filter((s) => s.session_id !== intent.session.session_id)]);
    }
    loadState();
  }, [intent, loadState]);

  // Poll backend flows & sessions while overlay is open and not on dedicated tab
  useEffect(() => {
    if (!intent || isOnRemoteTab) return undefined;
    const intervalMs = minimized ? 4000 : 2500;
    const timer = setInterval(() => loadState(), intervalMs);
    return () => clearInterval(timer);
  }, [intent, isOnRemoteTab, minimized, loadState]);

  async function runFlowAction(flow, kind, extra = {}) {
    const fid = flow.flow_id;
    setActionBusyId(`${fid}:${kind}`);
    try {
      const res = await apiFetch(`/api/pools/remote-desktop/login-flows/${encodeURIComponent(fid)}/action`, {
        method: 'POST',
        timeoutMs: kind === 'freefall' ? 65000 : 15000,
        body: JSON.stringify({ kind, ...extra }),
      });
      if (res?.dismissed) {
        setLoginFlows((prev) => prev.filter((x) => x.flow_id !== fid));
      } else if (res?.flow) {
        setLoginFlows((prev) => prev.map((x) => (x.flow_id === fid ? res.flow : x)));
      }
      if (kind === 'cancel' || kind === 'close') {
        setSessions((prev) => prev.filter((s) => s.session_id !== flow.session_id));
        notify?.(`已停止并回收 ${flow.pool}/${flow.account} 登录会话`, 'info');
      } else if (res?.message) {
        notify?.(res.message, 'success');
      }
      loadState();
    } catch (err) {
      notify?.(`操作失败: ${err.message}`, 'error');
    } finally {
      setActionBusyId('');
    }
  }

  async function runSessionAction(sess, kind, extra = {}) {
    const sid = sess.session_id;
    setActionBusyId(`${sid}:${kind}`);
    try {
      const res = await apiFetch(`/api/pools/remote-desktop/sessions/${encodeURIComponent(sid)}/action`, {
        method: 'POST',
        body: JSON.stringify({ kind, ...extra }),
      });
      if (kind === 'close') {
        setSessions((prev) => prev.filter((x) => x.session_id !== sid));
        notify?.(`已关闭 ${sess.pool}/${sess.account} 浏览器窗口`, 'info');
      } else {
        if (res?.session) {
          setSessions((prev) => prev.map((x) => (x.session_id === sid ? res.session : x)));
        }
        if (kind === 'save') {
          notify?.(
            `已保存 ${sess.pool}/${sess.account} 会话 (${res?.cookies_count || 0} cookies${res?.sealed_google ? ' · Master Vault 已更新' : ''})`,
            'success',
          );
        } else if (res?.message) {
          notify?.(res.message, 'success');
        }
      }
    } catch (err) {
      notify?.(`操作失败: ${err.message}`, 'error');
    } finally {
      setActionBusyId('');
    }
  }

  async function importToMobileChrome({ pool = '', account = '', email = '', url = '', platform = '', flowId = '', sessionId = '' } = {}) {
    const pName = pool === '__email__' ? 'email' : (pool || (intent?.pool === '__email__' ? 'email' : intent?.pool) || '');
    const aName = account || (pName === 'email' ? '' : (intent?.account || ''));
    const em = email || (pName === 'email' ? (account || intent?.email || intent?.account || '') : (intent?.email || ''));
    if (!aName && !em) {
      notify?.('请先选择要同步到手机 Chrome 的账号', 'warning');
      return;
    }
    setMobileBusy(`import:${pName}:${aName || em}`);
    try {
      const res = await apiFetch('/api/pools/android-recovery/import-session', {
        method: 'POST',
        body: JSON.stringify({
          pool: pName,
          account: aName,
          email: em,
          platform: (platform || '').trim(),
          flow_id: (flowId || '').trim(),
          session_id: (sessionId || '').trim(),
          target_url: (url || '').trim(),
        }),
      });
      setTarget(res?.target || 'emulator');
      const srcTag = res?.from_live_cdp ? '实时采集+' : '';
      const lsTag = res?.origin_count > 0 ? ` + ${res.origin_count} 域存储` : '';
      notify?.(
        `已将 ${res?.email || aName} 登录态（${srcTag}${res?.cookie_count || 0} 条 Cookie${lsTag} · 代理 :${res?.proxy_port || 7890}）同步并固化至手机模拟器`,
        'success',
      );
    } catch (err) {
      notify?.(`同步固化到手机 Chrome 失败: ${err.message}`, 'error');
    } finally {
      setMobileBusy('');
    }
  }

  const flowBySessionId = useMemo(() => {
    const m = new Map();
    for (const s of sessions) {
      if (s?.session_id) m.set(s.session_id, s);
    }
    return m;
  }, [sessions]);

  const intentPoolNorm = intent?.pool === '__email__' ? 'email' : intent?.pool;
  const intentFlowId = intent?.flow?.flow_id || '';
  const intentSessId = intent?.session?.session_id || '';
  const intentStartSec = intent?._ts ? Math.floor(intent._ts / 1000) - 5 : 0;

  const activeFlows = useMemo(() => {
    const list = loginFlows.filter((fl) => fl && !isFinishedFlow(fl));
    const score = (fl) => {
      if (intentFlowId && fl.flow_id === intentFlowId) return 3;
      if (intentPoolNorm && intent?.account && fl.pool === intentPoolNorm && fl.account === intent.account) return 2;
      if (fl.state === 'needs_human') return 1;
      return 0;
    };
    return [...list].sort((a, b) => score(b) - score(a));
  }, [loginFlows, intentFlowId, intentPoolNorm, intent?.account]);

  const recentIntentFinishedFlow = useMemo(() => {
    if (!intent) return null;
    if (activeFlows.some((fl) => (intentFlowId && fl.flow_id === intentFlowId) || (intentPoolNorm && intent?.account && fl.pool === intentPoolNorm && fl.account === intent.account))) {
      return null;
    }
    return loginFlows.find((fl) => {
      if (!fl || !isFinishedFlow(fl)) return false;
      if (intentFlowId && fl.flow_id === intentFlowId) return true;
      if (intentPoolNorm && intent?.account && fl.pool === intentPoolNorm && fl.account === intent.account) {
        const finTs = Number(fl.finished_at || fl.updated_at || 0);
        return finTs >= intentStartSec;
      }
      return false;
    }) || null;
  }, [intent, loginFlows, activeFlows, intentFlowId, intentPoolNorm, intent?.account, intentStartSec]);

  const orderedSessions = useMemo(() => {
    const score = (s) => {
      if (intentSessId && s.session_id === intentSessId) return 3;
      if (intentPoolNorm && (s.pool === intentPoolNorm || (intentPoolNorm === 'email' && s.pool === '__email__'))) {
        if (intent?.account && s.account === intent.account) return 2;
        if (intent?.email && s.email === intent.email) return 2;
      }
      return 0;
    };
    return [...sessions].sort((a, b) => score(b) - score(a));
  }, [sessions, intentSessId, intentPoolNorm, intent?.account, intent?.email]);

  if (!intent || isOnRemoteTab) return null;

  const primaryFlow = activeFlows[0] || recentIntentFinishedFlow || null;
  const primarySess = orderedSessions[0] || null;
  const anyNeedsHuman = activeFlows.some((fl) => fl.state === 'needs_human');
  const intentVerified = Boolean(recentIntentFinishedFlow && recentIntentFinishedFlow.state === 'verified');

  const headerPlatform = primaryFlow?.platform_label || primaryFlow?.platform || intent?.platform || intent?.pool || '远程桌面';
  const headerAccount = primaryFlow?.account || intent?.account || primarySess?.account || intent?.email || target;
  const headerEmail = primaryFlow?.email || intent?.email || primarySess?.email || '';

  const openFullTabWithContext = () => {
    onOpenFullTab?.({
      ...intent,
      target,
      flow: primaryFlow || intent?.flow || null,
      session: primarySess || intent?.session || null,
    });
  };

  if (minimized) {
    const pillBorder = anyNeedsHuman
      ? 'border-amber-400/75 text-amber-100'
      : intentVerified
        ? 'border-emerald-400/70 text-emerald-100'
        : 'border-cyan-500/60 text-slate-100';
    const statusText = anyNeedsHuman
      ? (() => {
          const hf = activeFlows.find((fl) => fl.state === 'needs_human');
          return `需要人工: ${REASON_LABELS[hf?.human_reason_code] || hf?.human_reason_code || '请接管操作'}`;
        })()
      : primaryFlow
        ? (isFinishedFlow(primaryFlow)
            ? getFinishedBadge(primaryFlow).label
            : (FLOW_STEPS.find((s) => s.key === primaryFlow.state)?.label || primaryFlow.state))
        : (primarySess ? (LOGIN_HINT_BADGE[primarySess.login_hint]?.label || '会话运行中') : `目标 ${target}`);

    return (
      <div className={`fixed bottom-5 left-1/2 z-[55] -translate-x-1/2 flex max-w-[92vw] items-center gap-2.5 rounded-full border bg-[#0b101d]/95 px-4 py-2 text-xs shadow-2xl backdrop-blur ${pillBorder}`}>
        {anyNeedsHuman ? (
          <AlertTriangle className="h-4 w-4 shrink-0 animate-pulse text-amber-300" />
        ) : intentVerified ? (
          <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-300" />
        ) : activeFlows.length > 0 ? (
          <Loader2 className="h-4 w-4 shrink-0 animate-spin text-cyan-300" />
        ) : (
          <Monitor className="h-4 w-4 shrink-0 text-cyan-300" />
        )}
        <span className="truncate font-semibold">{headerPlatform} · {headerAccount}</span>
        <span className="hidden sm:inline shrink-0 rounded-full border border-slate-700/80 bg-slate-900/90 px-2 py-0.5 text-[10px] text-slate-200">
          {statusText}
        </span>
        {activeFlows.length > 1 && (
          <span className="shrink-0 rounded-full bg-cyan-500/20 px-1.5 py-0.5 text-[10px] text-cyan-200">
            {activeFlows.length} 任务
          </span>
        )}
        <div className="flex shrink-0 items-center gap-1 pl-1">
          <ActionBtn size="xs" variant="primary" onClick={() => setMinimized(false)}>
            <Maximize2 className="h-3 w-3" /> 展开远程桌面
          </ActionBtn>
          <ActionBtn size="xs" onClick={openFullTabWithContext} title="切换到独立远程桌面页">
            <ExternalLink className="h-3 w-3" /> 独立大屏页
          </ActionBtn>
          <button
            type="button"
            onClick={onClose}
            className="rounded-md p-1 text-slate-400 hover:bg-slate-800 hover:text-white"
            title="关闭浮窗（不中断后台登录流）"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>
    );
  }

  const hasControlStrip = activeFlows.length > 0 || Boolean(recentIntentFinishedFlow) || orderedSessions.length > 0;

  return (
    <div className="fixed inset-0 z-[55] flex items-center justify-center bg-slate-950/75 p-2.5 sm:p-4 backdrop-blur-[2px]">
      <div className="flex h-[93vh] w-[96vw] max-w-[1480px] flex-col overflow-hidden rounded-2xl border border-cyan-500/40 bg-[#0b101d] shadow-2xl">
        {/* Header bar */}
        <div className="shrink-0 flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/90 bg-[#0e1526] px-4 py-2.5">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <Monitor className="h-4 w-4 shrink-0 text-cyan-300" />
            <span className="truncate text-sm font-semibold text-slate-100">
              当前页远程登录 · {headerPlatform} / {headerAccount}
            </span>
            {headerEmail && headerEmail !== headerAccount && (
              <span className="rounded border border-slate-700 bg-slate-900/80 px-2 py-0.5 font-mono text-[11px] text-slate-300">
                {headerEmail}
              </span>
            )}
            <span className="rounded border border-cyan-500/40 bg-cyan-500/10 px-2 py-0.5 font-mono text-[10px] text-cyan-200">
              {target}
            </span>
            {activeFlows.length > 1 && (
              <span className="rounded border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 text-[10px] text-amber-200">
                {activeFlows.length} 个进行中登录流
              </span>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <ActionBtn size="xs" onClick={() => loadState({ manual: true })} loading={refreshing} title="刷新登录流与会话状态">
              <RefreshCw className="h-3 w-3" /> 刷新
            </ActionBtn>
            <ActionBtn
              size="xs"
              onClick={() => setMinimized(true)}
              title="收起到页面底部继续操作当前页，后台登录流不中断"
            >
              <Minimize2 className="h-3 w-3" /> 最小化
            </ActionBtn>
            <ActionBtn
              size="xs"
              onClick={openFullTabWithContext}
              title="切换到独立远程桌面标签页"
            >
              <ExternalLink className="h-3 w-3" /> 独立远程桌面页
            </ActionBtn>
            <ActionBtn
              size="xs"
              variant="danger"
              onClick={onClose}
              title="仅关闭当前弹窗，不中断后台登录流；如需终止请点「取消并关闭」"
            >
              <X className="h-3 w-3" /> 关闭弹窗
            </ActionBtn>
          </div>
        </div>

        {/* Scrollable login-flow & session controls */}
        {hasControlStrip && (
          <div className="shrink-0 max-h-[30vh] overflow-y-auto border-b border-slate-800/80 bg-[#090d16] px-3 py-2.5 space-y-2">
            {recentIntentFinishedFlow && (() => {
              const badge = getFinishedBadge(recentIntentFinishedFlow);
              const isOk = recentIntentFinishedFlow.state === 'verified';
              const isErr = recentIntentFinishedFlow.state === 'failed' || isBannedFlow(recentIntentFinishedFlow);
              return (
                <div className={`flex flex-wrap items-center justify-between gap-2 rounded-xl border px-3 py-2 text-xs ${badge.cardCls}`}>
                  <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
                    {isOk ? (
                      <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-300" />
                    ) : isErr ? (
                      <XCircle className="h-4 w-4 shrink-0 text-rose-300" />
                    ) : (
                      <AlertTriangle className="h-4 w-4 shrink-0 text-amber-300" />
                    )}
                    <span className="font-semibold text-slate-100">
                      {recentIntentFinishedFlow.platform_label || recentIntentFinishedFlow.platform} · {recentIntentFinishedFlow.pool}/{recentIntentFinishedFlow.account}
                    </span>
                    <span className={`rounded border px-1.5 py-0.5 text-[10px] font-medium ${badge.cls}`}>
                      {badge.label}
                    </span>
                    {(recentIntentFinishedFlow.verify_detail || recentIntentFinishedFlow.error || recentIntentFinishedFlow.human_banner) && (
                      <span className="truncate font-mono text-[11px] text-slate-300">
                        {recentIntentFinishedFlow.verify_detail || recentIntentFinishedFlow.error || recentIntentFinishedFlow.human_banner}
                      </span>
                    )}
                  </div>
                  {isOk && (
                    <ActionBtn size="xs" variant="success" onClick={onClose}>
                      <CheckCircle2 className="h-3 w-3" /> 完成并关闭弹窗
                    </ActionBtn>
                  )}
                </div>
              );
            })()}

            {activeFlows.map((fl) => {
              const isHuman = fl.state === 'needs_human';
              const isVerified = fl.state === 'verified';
              const isRunning = fl.state === 'starting_desktop' || fl.state === 'auto_stepping' || fl.state === 'verifying';
              const linkedSess = flowBySessionId.get(fl.session_id) || null;
              const stepIdx = isVerified ? 5 : Number(fl.step_index || 1);
              const showLogs = !!expandedLogIds[fl.flow_id];
              const frameCls = isHuman
                ? 'border-amber-500/65 bg-amber-500/10'
                : isVerified
                  ? 'border-emerald-500/55 bg-emerald-500/10'
                  : 'border-cyan-500/45 bg-cyan-500/5';
              return (
                <div key={fl.flow_id} className={`rounded-xl border p-3 text-xs space-y-2.5 ${frameCls}`}>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      {isHuman ? (
                        <AlertTriangle className="h-4 w-4 shrink-0 text-amber-300" />
                      ) : isVerified ? (
                        <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-300" />
                      ) : (
                        <Loader2 className="h-4 w-4 shrink-0 animate-spin text-cyan-300" />
                      )}
                      <span className="font-semibold text-slate-100">
                        {fl.platform_label || fl.platform} · {fl.pool}/{fl.account}
                      </span>
                      {fl.email && <span className="font-mono text-[11px] text-slate-300">{fl.email}</span>}
                      {fl.gmail_warmup_enabled && (
                        <span className={`rounded border px-1.5 py-0.2 text-[10px] font-medium ${
                          fl.gmail_warmup_done
                            ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200'
                            : 'border-cyan-500/45 bg-cyan-500/15 text-cyan-200'
                        }`}>
                          {fl.gmail_warmup_done ? 'Tab 1 Gmail 在线 → Tab 2 目标页' : 'Tab 1: 校验 Gmail 登录态'}
                        </span>
                      )}
                      {isVerified && fl.keep_open && (
                        <span className="rounded border border-emerald-400/55 bg-emerald-500/20 px-1.5 py-0.2 text-[10px] font-medium text-emerald-200">
                          已完成登录并保持窗口开启（可直接使用）
                        </span>
                      )}
                      {isHuman && fl.human_reason_code && (
                        <span className="rounded border border-amber-400/60 bg-amber-500/20 px-1.5 py-0.2 text-[10px] font-semibold text-amber-100">
                          需要人工: {REASON_LABELS[fl.human_reason_code] || fl.human_reason_code}
                        </span>
                      )}
                      {fl.kaggle_username && (
                        <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.2 font-mono text-[10px] text-cyan-200">
                          @{fl.kaggle_username}{fl.api_token_ok ? ' · API 200' : ''}
                        </span>
                      )}
                      {fl.oauth_status && (
                        <span className={`rounded border px-1.5 py-0.2 font-mono text-[10px] ${
                          fl.oauth_status === 'succeeded' ? 'border-emerald-500/50 bg-emerald-500/15 text-emerald-200'
                            : (fl.oauth_status === 'failed' || fl.oauth_status === 'probe_failed' || fl.oauth_status === 'account_mismatch') ? 'border-rose-500/50 bg-rose-500/15 text-rose-200'
                              : 'border-cyan-500/45 bg-cyan-500/15 text-cyan-200'
                        }`}>
                          OAuth: {
                            fl.oauth_status === 'waiting_oauth' ? '等待授权'
                              : fl.oauth_status === 'exchanging' ? '换票校验中'
                                : fl.oauth_status === 'succeeded' ? '授权且校验通过'
                                  : fl.oauth_status === 'probe_failed' ? `校验未通过${fl.oauth_error_code ? ` (${fl.oauth_error_code})` : ''}`
                                    : fl.oauth_status === 'account_mismatch' ? '账号不匹配'
                                      : fl.oauth_status === 'failed' ? '授权失败' : fl.oauth_status
                          }
                        </span>
                      )}
                      {fl.proxy_url && (
                        <span className="font-mono text-[10px] text-slate-400">
                          代理 {fl.proxy_url.replace('http://127.0.0.1:', ':')}
                        </span>
                      )}
                      {!TERMINAL_STATES.has(fl.state) && (
                        <span className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900/70 px-1.5 py-0.2 font-mono text-[10px] text-slate-300">
                          <Clock className="h-2.5 w-2.5" /> 空闲回收 {fmtCountdown(fl.idle_remaining_sec)}
                        </span>
                      )}
                    </div>
                    <div className="flex flex-wrap items-center gap-1">
                      {!TERMINAL_STATES.has(fl.state) && (
                        <>
                          <ActionBtn
                            size="xs"
                            variant="primary"
                            loading={actionBusyId === `${fl.flow_id}:freefall`}
                            onClick={() => runFlowAction(fl, 'freefall')}
                            title="调用 Freefall v0.5 (Skydive) 视觉代理自动点击当前登录/授权/选号弹窗"
                          >
                            <Zap className="h-3 w-3 text-amber-300" /> Freefall代点
                          </ActionBtn>
                          <ActionBtn size="xs" variant="success" loading={actionBusyId === `${fl.flow_id}:verify_now`} onClick={() => runFlowAction(fl, 'verify_now')}>
                            <CheckCircle2 className="h-3 w-3" /> 我已完成，立即核验
                          </ActionBtn>
                          {isHuman ? (
                            <ActionBtn size="xs" variant="primary" loading={actionBusyId === `${fl.flow_id}:resume`} onClick={() => runFlowAction(fl, 'resume')}>
                              <Bot className="h-3 w-3" /> 继续自动步进
                            </ActionBtn>
                          ) : (
                            <ActionBtn size="xs" loading={actionBusyId === `${fl.flow_id}:pause`} onClick={() => runFlowAction(fl, 'pause')}>
                              <Pause className="h-3 w-3" /> 暂停接管
                            </ActionBtn>
                          )}
                          <ActionBtn size="xs" onClick={() => runFlowAction(fl, 'focus')} loading={actionBusyId === `${fl.flow_id}:focus`}>
                            置顶窗口
                          </ActionBtn>
                          <ActionBtn
                            size="xs"
                            variant="warning"
                            loading={mobileBusy === `import:${fl.pool}:${fl.account || fl.email}`}
                            onClick={() => importToMobileChrome({
                              pool: fl.pool,
                              account: fl.account,
                              email: fl.email || '',
                              platform: fl.platform || '',
                              flowId: fl.flow_id || '',
                              url: (fl.current_url && !fl.current_url.includes('accounts.google.com') && !fl.current_url.includes('mail.google.com')) ? fl.current_url : (fl.target_url || ''),
                            })}
                            title="从当前登录流实时同步 Cookie/存储 并固化到手机模拟器 Chrome"
                          >
                            <Smartphone className="h-3 w-3" /> 手机Chrome
                          </ActionBtn>
                          {fl.platform === 'antigravity' && fl.oauth_auth_url && (
                            <ActionBtn size="xs" variant="primary" onClick={() => runFlowAction(fl, 'navigate', { url: fl.oauth_auth_url })} loading={actionBusyId === `${fl.flow_id}:navigate`}>
                              <ExternalLink className="h-3 w-3" /> 打开 OAuth 授权页
                            </ActionBtn>
                          )}
                          {linkedSess?.email && (
                            <ActionBtn size="xs" onClick={() => runFlowAction(fl, 'email')} loading={actionBusyId === `${fl.flow_id}:email`}>
                              填邮箱
                            </ActionBtn>
                          )}
                          {linkedSess?.has_password && (
                            <ActionBtn size="xs" variant="primary" onClick={() => runFlowAction(fl, 'password')} loading={actionBusyId === `${fl.flow_id}:password`}>
                              <KeyRound className="h-3 w-3" /> 填密码
                            </ActionBtn>
                          )}
                          {linkedSess?.has_totp && (
                            <ActionBtn size="xs" variant="success" onClick={() => runFlowAction(fl, 'totp')} loading={actionBusyId === `${fl.flow_id}:totp`}>
                              <Lock className="h-3 w-3" /> 填2FA
                            </ActionBtn>
                          )}
                          <ActionBtn size="xs" variant="danger" loading={actionBusyId === `${fl.flow_id}:cancel`} onClick={() => runFlowAction(fl, 'cancel')}>
                            <X className="h-3 w-3" /> 取消并关闭
                          </ActionBtn>
                        </>
                      )}
                      <button
                        type="button"
                        onClick={() => setExpandedLogIds((prev) => ({ ...prev, [fl.flow_id]: !prev[fl.flow_id] }))}
                        className="inline-flex items-center gap-0.5 rounded border border-slate-700 bg-slate-900/70 px-1.5 py-0.5 text-[10px] text-slate-300 hover:text-white"
                      >
                        {showLogs ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />} 日志
                      </button>
                    </div>
                  </div>

                  {/* 5-step progress rail */}
                  <div className="flex flex-wrap items-center gap-1.5">
                    {FLOW_STEPS.map((st, idx) => {
                      const pos = idx + 1;
                      const active = !isVerified && fl.state === st.key;
                      const done = isVerified || pos < stepIdx;
                      const cls = active
                        ? (isHuman ? 'border-amber-400 bg-amber-500/25 text-amber-100' : 'border-cyan-400 bg-cyan-500/25 text-cyan-100')
                        : done
                          ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200'
                          : 'border-slate-800 bg-slate-900/60 text-slate-500';
                      return (
                        <span key={st.key} className={`rounded-md border px-2 py-0.5 text-[10px] font-medium ${cls}`}>
                          {(st.key === 'auto_teardown' && fl.keep_open) ? '5. 登录保持开启' : st.label}
                        </span>
                      );
                    })}
                    {fl.current_step_label && <span className="text-[10px] text-slate-300">{fl.current_step_label}</span>}
                    {isRunning && <span className="text-[10px] text-cyan-300">后台自动推进中...</span>}
                  </div>

                  {isHuman && fl.human_banner && (
                    <div className={`rounded-lg border px-3 py-2 text-[11.5px] whitespace-pre-wrap break-words ${fl.oauth_status === 'probe_failed' ? 'border-rose-500/55 bg-rose-950/50 text-rose-100' : 'border-amber-400/50 bg-amber-950/50 text-amber-100'}`}>
                      {fl.human_banner}
                      {(fl.oauth_validation_url || fl.oauth_appeal_url) && (
                        <div className="mt-1.5 flex flex-wrap items-center gap-2">
                          {fl.oauth_validation_url && (
                            <span className="inline-flex items-center gap-1.5">
                              <ActionBtn size="xs" variant="warning" onClick={() => runFlowAction(fl, 'navigate', { url: fl.oauth_validation_url })} loading={actionBusyId === `${fl.flow_id}:navigate`}>
                                在远程桌面打开 Google 验证
                              </ActionBtn>
                              <a href={fl.oauth_validation_url} target="_blank" rel="noreferrer" className="text-[10px] text-slate-400 hover:text-slate-200" title="仅在本地浏览器打开（无服务器登录态/代理）">
                                ↗
                              </a>
                            </span>
                          )}
                          {fl.oauth_appeal_url && (
                            <span className="inline-flex items-center gap-1.5">
                              <ActionBtn size="xs" variant="danger" onClick={() => runFlowAction(fl, 'navigate', { url: fl.oauth_appeal_url })} loading={actionBusyId === `${fl.flow_id}:navigate`}>
                                在远程桌面打开 ToS 申诉
                              </ActionBtn>
                              <a href={fl.oauth_appeal_url} target="_blank" rel="noreferrer" className="text-[10px] text-slate-400 hover:text-slate-200" title="仅在本地浏览器打开（无服务器登录态/代理）">
                                ↗
                              </a>
                            </span>
                          )}
                        </div>
                      )}
                    </div>
                  )}

                  {(fl.verify_detail || fl.error) && (
                    <div className={`text-[11px] font-mono ${isVerified ? 'text-emerald-200' : (fl.error ? 'text-rose-300' : 'text-slate-300')}`}>
                      {fl.verify_detail || fl.error}
                    </div>
                  )}
                  {showLogs && Array.isArray(fl.logs) && fl.logs.length > 0 && (
                    <div className="max-h-36 overflow-y-auto rounded-lg border border-slate-800 bg-[#060911] p-2 font-mono text-[10px] text-slate-300 space-y-0.5">
                      {fl.logs.map((line, i) => (
                        <div key={i}>{line}</div>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}

            {orderedSessions.map((sess) => {
              const badge = LOGIN_HINT_BADGE[sess.login_hint] || LOGIN_HINT_BADGE.loaded;
              const links = QUICK_URLS_BY_POOL[sess.pool] || [];
              return (
                <div
                  key={sess.session_id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-cyan-500/35 bg-[#080d18] px-3 py-2 text-xs"
                >
                  <div className="min-w-0 flex-1 space-y-0.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-cyan-200">{sess.pool} / {sess.account}</span>
                      {sess.email && <span className="font-mono text-[11px] text-slate-300">{sess.email}</span>}
                      <span className={`rounded border px-1.5 py-0.2 text-[10px] font-medium ${sess.verified_open ? 'border-emerald-500/50 bg-emerald-500/20 text-emerald-200' : badge.cls}`}>
                        {sess.verified_open ? '已自动登录并保持开启（可直接使用）' : badge.label}
                      </span>
                      {sess.cloned_readonly && (
                        <span className="inline-flex items-center gap-1 rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.2 text-[10px] text-amber-200">
                          <ShieldAlert className="h-3 w-3" /> 只读镜像预览 (桥接Chrome运行中)
                        </span>
                      )}
                      {sess.proxy_url && (
                        <span className="font-mono text-[10px] text-slate-400">代理: {sess.proxy_url.replace('http://127.0.0.1:', ':')}</span>
                      )}
                    </div>
                    <div className="truncate font-mono text-[10.5px] text-slate-400" title={sess.current_url || sess.url}>
                      当前页: {sess.page_title ? `${sess.page_title} · ` : ''}{sess.current_url || sess.url}
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center gap-1">
                    <ActionBtn size="xs" onClick={() => runSessionAction(sess, 'focus')} loading={actionBusyId === `${sess.session_id}:focus`}>
                      置顶窗口
                    </ActionBtn>
                    <ActionBtn
                      size="xs"
                      variant="warning"
                      loading={mobileBusy === `import:${sess.pool}:${sess.account || sess.email}`}
                      onClick={() => importToMobileChrome({
                        pool: sess.pool,
                        account: sess.account,
                        email: sess.email || '',
                        platform: sess.platform || '',
                        sessionId: sess.session_id || '',
                        url: (sess.current_url && !sess.current_url.includes('accounts.google.com') && !sess.current_url.includes('mail.google.com')) ? sess.current_url : (sess.url || ''),
                      })}
                      title="从当前打开窗口实时同步 Cookie/存储 并固化到手机模拟器 Chrome"
                    >
                      <Smartphone className="h-3 w-3" /> 手机Chrome
                    </ActionBtn>
                    {links.map((lk) => (
                      <ActionBtn
                        key={lk.url}
                        size="xs"
                        onClick={() => runSessionAction(sess, 'navigate', { url: lk.url })}
                        loading={actionBusyId === `${sess.session_id}:navigate`}
                      >
                        <Globe className="h-3 w-3" /> {lk.label}
                      </ActionBtn>
                    ))}
                    {sess.email && (
                      <ActionBtn size="xs" onClick={() => runSessionAction(sess, 'email')} loading={actionBusyId === `${sess.session_id}:email`}>
                        填邮箱
                      </ActionBtn>
                    )}
                    {sess.has_password && (
                      <ActionBtn size="xs" variant="primary" onClick={() => runSessionAction(sess, 'password')} loading={actionBusyId === `${sess.session_id}:password`}>
                        <KeyRound className="h-3 w-3" /> 填密码
                      </ActionBtn>
                    )}
                    {sess.has_totp && (
                      <ActionBtn size="xs" variant="success" onClick={() => runSessionAction(sess, 'totp')} loading={actionBusyId === `${sess.session_id}:totp`}>
                        <Lock className="h-3 w-3" /> 填2FA
                      </ActionBtn>
                    )}
                    {!sess.cloned_readonly && (
                      <ActionBtn size="xs" variant="success" onClick={() => runSessionAction(sess, 'save')} loading={actionBusyId === `${sess.session_id}:save`}>
                        <Save className="h-3 w-3" /> 保存状态
                      </ActionBtn>
                    )}
                    <ActionBtn size="xs" variant="danger" onClick={() => runSessionAction(sess, 'close')} loading={actionBusyId === `${sess.session_id}:close`}>
                      <X className="h-3 w-3" /> 关闭
                    </ActionBtn>
                  </div>
                </div>
              );
            })}
          </div>
        )}

        {/* Live Remote Desktop Viewer */}
        <div className="flex flex-1 min-h-0 flex-col bg-[#070a12] p-2.5">
          <RemoteDesktopViewer
            active={!minimized && !isOnRemoteTab}
            target={target}
            defaultPreset="fast"
            fillHeight
            onTargetChange={setTarget}
            onClose={onClose}
          />
        </div>
      </div>
    </div>
  );
}

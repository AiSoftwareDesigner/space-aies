import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle, ArrowLeft, ArrowRight, Bot, CheckCircle2, ChevronDown, ChevronUp, Clock, Plus,
  ExternalLink, Globe, KeyRound, Loader2, Lock, Monitor, Pause, Play, Power, RefreshCw,
  RotateCw, Save, ShieldAlert, ShieldCheck, Smartphone, Store, Trash2, Wifi, X, XCircle, Zap,
} from 'lucide-react';
import { apiFetch } from '../api';
import RemoteDesktopViewer from './RemoteDesktopViewer';
import BotDesktopMatrixCard from './BotDesktopMatrixCard';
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

function isBannedFlow(fl) {
  return Boolean(fl && (fl.failed_reason_code === 'account_banned' || fl.human_reason_code === 'account_banned'));
}

function isErroredFlow(fl) {
  return Boolean(fl && (fl.state === 'failed' || isBannedFlow(fl) || (fl.state === 'closed' && fl.timed_out)));
}

function isFinishedFlow(fl) {
  if (!fl) return false;
  return TERMINAL_STATES.has(fl.state) || (fl.state === 'needs_human' && fl.human_reason_code === 'account_banned');
}

function fmtFlowTime(ts) {
  const n = Number(ts || 0);
  if (!n) return '';
  try {
    return new Date(n * 1000).toLocaleTimeString('zh-CN', { hour12: false });
  } catch {
    return '';
  }
}

const FINISHED_BADGE_MAP = {
  verified: { label: '已登录成功', cls: 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200', cardCls: 'border-emerald-500/35 bg-emerald-950/15' },
  banned: { label: '账号已被封禁', cls: 'border-rose-500/50 bg-rose-500/15 text-rose-200', cardCls: 'border-rose-500/35 bg-rose-950/15' },
  failed: { label: '执行失败', cls: 'border-rose-500/50 bg-rose-500/15 text-rose-200', cardCls: 'border-rose-500/35 bg-rose-950/15' },
  timed_out: { label: '等待超时已回收', cls: 'border-amber-500/45 bg-amber-500/15 text-amber-200', cardCls: 'border-amber-500/30 bg-amber-950/15' },
  cancelled: { label: '已取消', cls: 'border-slate-700 bg-slate-800/80 text-slate-300', cardCls: 'border-slate-800 bg-[#090d16]' },
  closed: { label: '已关闭', cls: 'border-slate-700 bg-slate-800/80 text-slate-400', cardCls: 'border-slate-800 bg-[#090d16]' },
};

function getFinishedBadge(fl) {
  if (fl?.state === 'verified') return FINISHED_BADGE_MAP.verified;
  if (isBannedFlow(fl)) return FINISHED_BADGE_MAP.banned;
  if (fl?.state === 'failed') return FINISHED_BADGE_MAP.failed;
  if (fl?.state === 'closed' && fl?.timed_out) return FINISHED_BADGE_MAP.timed_out;
  if (fl?.state === 'cancelled') return FINISHED_BADGE_MAP.cancelled;
  return FINISHED_BADGE_MAP.closed;
}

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

function fmtCountdown(sec) {
  const n = Math.max(0, Number(sec || 0));
  const m = Math.floor(n / 60);
  const s = Math.floor(n % 60);
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

export default function RemoteDesktopTab({
  isActive = true,
  pools = [],
  remotePlugins = [],
  selectedPlugin = 'home',
  onSelectPlugin,
  onRefreshOverview,
  desktopIntent = null,
  onConsumeIntent,
  onNavigatePool,
  onFlowVerified,
  notify,
}) {
  const [target, setTarget] = useState('recovery');
  const [sessions, setSessions] = useState([]);
  const [loginFlows, setLoginFlows] = useState([]);
  const [expandedLogIds, setExpandedLogIds] = useState({});
  const [quickPool, setQuickPool] = useState(() => pools?.[0]?.pool || 'google-media');
  const [quickPlatform, setQuickPlatform] = useState('kaggle');
  const [quickAccounts, setQuickAccounts] = useState([]);
  const [quickLoading, setQuickLoading] = useState(false);
  const [quickAcct, setQuickAcct] = useState('');
  const acctCacheRef = useRef({});
  const [quickUrl, setQuickUrl] = useState('');
  const [opening, setOpening] = useState(false);
  const [startingFlow, setStartingFlow] = useState(false);
  const [actionBusyId, setActionBusyId] = useState('');
  const [startingDisplay, setStartingDisplay] = useState(false);
  const [androidStatus, setAndroidStatus] = useState(null);
  const [emulatorTargets, setEmulatorTargets] = useState([]);
  const [phonesData, setPhonesData] = useState(null);
  const [discoveredPhones, setDiscoveredPhones] = useState([]);
  const [lanSubnets, setLanSubnets] = useState([]);
  const [scanningLan, setScanningLan] = useState(false);
  const [phoneBusy, setPhoneBusy] = useState('');
  const [phoneNotice, setPhoneNotice] = useState(null);
  const [phoneForm, setPhoneForm] = useState({
    host: '',
    pairPort: '',
    pairCode: '',
    connectPort: '5555',
    alias: '',
    switchTcpip: false,
  });
  const [mobileBusy, setMobileBusy] = useState('');
  const [historyExpanded, setHistoryExpanded] = useState(false);
  const [clearingFinished, setClearingFinished] = useState(false);
  const [hiddenFinishedIds, setHiddenFinishedIds] = useState({});
  const [activeDevice, setActiveDevice] = useState(null); // { pluginId, target, title, subtitle }
  const [quickLaunchOpen, setQuickLaunchOpen] = useState(false);
  const [remoteStoreData, setRemoteStoreData] = useState(null);
  const [remoteStoreBusy, setRemoteStoreBusy] = useState('');
  const [botDesktopsCount, setBotDesktopsCount] = useState(null);
  const prevPluginRef = useRef(selectedPlugin);

  const openDevice = useCallback((pluginId, tgt, title, subtitle = '') => {
    setTarget(tgt);
    setActiveDevice({ pluginId, target: tgt, title: title || tgt, subtitle });
  }, []);

  const loadRemoteStore = useCallback(async (force = false) => {
    try {
      const qs = force ? '?force=1' : '';
      const res = await apiFetch(`/api/remote-plugins${qs}`);
      if (res?.ok) setRemoteStoreData(res);
    } catch {}
  }, []);

  const toggleRemotePlugin = useCallback(async (pluginId, install) => {
    setRemoteStoreBusy(pluginId);
    try {
      await apiFetch(`/api/remote-plugins/${encodeURIComponent(pluginId)}/${install ? 'install' : 'uninstall'}`, {
        method: 'POST',
        body: '{}',
      });
      notify?.(
        install
          ? `已安装远程设备插件「${pluginId}」`
          : `已卸载远程设备插件「${pluginId}」（设备与容器数据 100% 保留）`,
        'success',
      );
      await loadRemoteStore(true);
      onRefreshOverview?.({ force: true, silent: true });
    } catch (e) {
      notify?.(`插件操作失败: ${e.message}`, 'error');
    } finally {
      setRemoteStoreBusy('');
    }
  }, [loadRemoteStore, notify, onRefreshOverview]);

  useEffect(() => {
    if (prevPluginRef.current !== selectedPlugin) {
      prevPluginRef.current = selectedPlugin;
      setActiveDevice(null);
    }
    if (isActive && selectedPlugin === 'store') {
      loadRemoteStore(false);
    }
  }, [selectedPlugin, isActive, loadRemoteStore]);

  useEffect(() => {
    if (!isActive) return;
    apiFetch('/api/bot-desktops', { timeoutMs: 6500 })
      .then((res) => {
        if (!res?.hosts) return;
        let cnt = 0;
        for (const h of ['thinkbook', 'leishen']) {
          cnt += (res.hosts?.[h]?.active_desktops || res.hosts?.[h]?.active_browsers || []).length;
        }
        setBotDesktopsCount(cnt);
      })
      .catch(() => {});
  }, [isActive, selectedPlugin]);
  const lastIntentTsRef = useRef(0);
  const terminalNotifiedRef = useRef(new Set());
  const flowsInitializedRef = useRef(false);
  const loadSessionsBusyRef = useRef(false);

  const loadSessions = useCallback(async () => {
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
    if (loadSessionsBusyRef.current) return;
    loadSessionsBusyRef.current = true;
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
      loadSessionsBusyRef.current = false;
    }
  }, [notify, onFlowVerified]);

  const loadAndroidStatus = useCallback(async () => {
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
    try {
      const [res, infoRes] = await Promise.all([
        apiFetch('/api/pools/android-recovery/status', { timeoutMs: 8000 }).catch(() => null),
        apiFetch('/api/pools/remote-desktop/info?target=recovery', { timeoutMs: 6000 }).catch(() => null),
      ]);
      if (res?.ok) setAndroidStatus(res);
      if (Array.isArray(infoRes?.emulator_targets)) setEmulatorTargets(infoRes.emulator_targets);
    } catch {
      // ignore transient status poll error
    }
  }, []);

  const loadPhones = useCallback(async ({ includeTailscale = true } = {}) => {
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
    try {
      const res = await apiFetch(`/api/phones?include_tailscale=${includeTailscale ? '1' : '0'}`, { timeoutMs: 8000 });
      if (res?.ok) {
        setPhonesData(res);
        const peers = Array.isArray(res.tailscale_peers) ? res.tailscale_peers : [];
        const preferred = peers.find((p) => p.is_android && p.online) || peers.find((p) => p.is_android);
        if (preferred?.ipv4) {
          setPhoneForm((prev) => (prev.host ? prev : { ...prev, host: preferred.ipv4, alias: prev.alias || preferred.hostname || '' }));
        }
      }
    } catch {
      // ignore transient phone poll error
    }
  }, []);

  useEffect(() => {
    if (!isActive) return undefined;
    loadPhones();
    loadSessions();
    loadAndroidStatus();
    const timer = setInterval(loadSessions, 2500);
    const emuTimer = setInterval(() => {
      if (target === 'emulator' || String(target || '').startsWith('emulator:')) loadAndroidStatus();
    }, 5000);
    return () => {
      clearInterval(timer);
      clearInterval(emuTimer);
    };
  }, [isActive, target, loadSessions, loadAndroidStatus]);

  useEffect(() => {
    if (!quickPool || !isActive) return undefined;
    let cancelled = false;
    const cached = acctCacheRef.current[quickPool];
    if (Array.isArray(cached) && cached.length > 0) {
      setQuickAccounts(cached);
      if (!cached.some((r) => r.name === quickAcct)) setQuickAcct(cached[0].name);
    } else {
      setQuickLoading(true);
    }
    const reqPromise = quickPool === '__email__'
      ? apiFetch('/api/emails?scope=all', { timeoutMs: 30000 }).then((res) => {
          const items = Array.isArray(res?.emails) ? res.emails : (Array.isArray(res?.items) ? res.items : []);
          const ranked = items
            .filter((r) => r?.canonical_email && (r.provider === 'gmail' || r.gmail_session?.has_persistent_profile || r.gmail_session?.seal_level === 'sealed'))
            .sort((a, b) => {
              const sa = (a.gmail_session?.seal_level === 'sealed' ? 4 : (a.gmail_session?.seal_level === 'staged' ? 2 : 0))
                + (a.gmail_session?.status === 'logged_in' ? 2 : 0)
                + (a.gmail_session?.has_persistent_profile ? 1 : 0);
              const sb = (b.gmail_session?.seal_level === 'sealed' ? 4 : (b.gmail_session?.seal_level === 'staged' ? 2 : 0))
                + (b.gmail_session?.status === 'logged_in' ? 2 : 0)
                + (b.gmail_session?.has_persistent_profile ? 1 : 0);
              if (sb !== sa) return sb - sa;
              return String(a.canonical_email).localeCompare(String(b.canonical_email));
            })
            .map((r) => ({
              name: r.canonical_email,
              email: r.gmail_session?.seal_label || r.gmail_session?.seal_level || '',
              status: r.gmail_session?.status || r.gmail_session?.seal_level || '-',
            }));
          return { accounts: ranked };
        })
      : apiFetch(`/api/pools/${encodeURIComponent(quickPool)}`, { timeoutMs: 30000 });
    reqPromise
      .then((res) => {
        if (cancelled) return;
        const rows = Array.isArray(res?.accounts) ? res.accounts : [];
        acctCacheRef.current[quickPool] = rows;
        setQuickAccounts(rows);
        if (rows.length > 0 && !rows.some((r) => r.name === quickAcct)) {
          setQuickAcct(rows[0].name);
        } else if (rows.length === 0) {
          setQuickAcct('');
        }
      })
      .catch(() => {
        if (!cancelled && !acctCacheRef.current[quickPool]) setQuickAccounts([]);
      })
      .finally(() => {
        if (!cancelled) setQuickLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [quickPool, isActive]);

  useEffect(() => {
    if (!desktopIntent || !desktopIntent._ts || desktopIntent._ts === lastIntentTsRef.current) return;
    lastIntentTsRef.current = desktopIntent._ts;
    if (desktopIntent.target) {
      const t = String(desktopIntent.target);
      const pid = t.startsWith('emulator') ? 'virtual-phone' : t.startsWith('phone:') ? 'physical-phone' : 'cloud-desktop';
      setTarget(t);
      setActiveDevice({ pluginId: pid, target: t, title: desktopIntent.title || t, subtitle: desktopIntent.pool ? `${desktopIntent.pool}${desktopIntent.account ? ' / ' + desktopIntent.account : ''}` : '' });
      onSelectPlugin?.(pid);
    }
    if (desktopIntent.pool) {
      setQuickPool(desktopIntent.pool === 'email' ? '__email__' : desktopIntent.pool);
    }
    if (desktopIntent.platform) setQuickPlatform(desktopIntent.platform);
    if (desktopIntent.email || desktopIntent.account) {
      setQuickAcct(desktopIntent.email || desktopIntent.account);
    }
    if (desktopIntent.session) {
      setSessions((prev) => {
        const rest = prev.filter((s) => s.session_id !== desktopIntent.session.session_id);
        return [desktopIntent.session, ...rest];
      });
    }
    if (desktopIntent.flow) {
      setLoginFlows((prev) => [desktopIntent.flow, ...prev.filter((f) => f.flow_id !== desktopIntent.flow.flow_id)]);
    }
    loadSessions();
    if (onConsumeIntent) onConsumeIntent();
  }, [desktopIntent, loadSessions, onConsumeIntent]);

  async function handlePairPhone(e) {
    e?.preventDefault?.();
    if (!phoneForm.host.trim() || !phoneForm.pairPort.trim() || !phoneForm.pairCode.trim()) {
      notify?.('请填写手机 Tailscale IP、配对端口与 6 位配对码', 'warning');
      return;
    }
    setPhoneBusy('pair');
    setPhoneNotice(null);
    try {
      const res = await apiFetch('/api/phones/pair', {
        method: 'POST',
        body: JSON.stringify({
          host: phoneForm.host.trim(),
          port: phoneForm.pairPort.trim(),
          pairing_code: phoneForm.pairCode.trim(),
        }),
      });
      if (res?.ok) {
        const msg = `配对成功 (${res.host}:${res.port})！请接着在上方填入「无线调试」主界面的连接端口并点击连接。`;
        setPhoneNotice({ ok: true, text: msg });
        notify?.(msg, 'success');
        setPhoneForm((prev) => ({ ...prev, pairCode: '' }));
      } else {
        const msg = res?.error || '无线配对失败';
        setPhoneNotice({ ok: false, text: msg });
        notify?.(msg, 'error');
      }
    } catch (err) {
      setPhoneNotice({ ok: false, text: err.message });
      notify?.(`配对失败: ${err.message}`, 'error');
    } finally {
      setPhoneBusy('');
    }
  }

  async function handleConnectPhone(e) {
    e?.preventDefault?.();
    if (!phoneForm.host.trim()) {
      notify?.('请先选择或填写手机 Tailscale IP', 'warning');
      return;
    }
    setPhoneBusy('connect');
    setPhoneNotice(null);
    try {
      const res = await apiFetch('/api/phones/connect', {
        method: 'POST',
        body: JSON.stringify({
          host: phoneForm.host.trim(),
          port: phoneForm.connectPort.trim() || '5555',
          alias: phoneForm.alias.trim(),
          switch_tcpip: phoneForm.switchTcpip,
        }),
      });
      await loadPhones({ includeTailscale: false });
      if (res?.ok && res?.target) {
        setTarget(res.target);
        const msg = `手机已连接 (${res.serial})${res.note ? ` · ${res.note}` : ''}`;
        setPhoneNotice({ ok: true, text: msg });
        notify?.(msg, 'success');
      } else {
        const msg = res?.error || '连接手机失败';
        setPhoneNotice({ ok: false, text: msg });
        notify?.(msg, 'error');
      }
    } catch (err) {
      setPhoneNotice({ ok: false, text: err.message });
      notify?.(`连接失败: ${err.message}`, 'error');
    } finally {
      setPhoneBusy('');
    }
  }

  async function scanLanPhones() {
    setScanningLan(true);
    setPhoneNotice(null);
    try {
      const res = await apiFetch('/api/phones/discover', { timeoutMs: 12000 });
      const items = Array.isArray(res?.discovered) ? res.discovered : [];
      setDiscoveredPhones(items);
      setLanSubnets(Array.isArray(res?.lan_subnets) ? res.lan_subnets : []);
      const usbWarns = Array.isArray(res?.usb_warnings) ? res.usb_warnings : [];
      if (items.length === 0 && usbWarns.length > 0) {
        setPhoneNotice({ ok: false, text: usbWarns.join('；') });
        notify?.(usbWarns[0], 'warning');
      } else if (items.length === 0) {
        setPhoneNotice({
          ok: true,
          text: '局域网 mDNS / 5555 与本机/ThinkBook USB 未扫到新手机：请确认手机在同 Wi-Fi 下开启「无线调试」；若插 USB 请开启「USB 调试」与「仅充电模式下允许 ADB 调试」。',
        });
      } else {
        const first = items[0];
        setPhoneForm((prev) => ({
          ...prev,
          host: first.wlan_ip || first.host || prev.host,
          pairPort: first.pair_port ? String(first.pair_port) : prev.pairPort,
          connectPort: first.connect_port ? String(first.connect_port) : prev.connectPort,
          alias: first.model || first.label || prev.alias,
        }));
        const msg = `已在局域网 / USB 发现 ${items.length} 台安卓设备，已自动填入连接参数`;
        setPhoneNotice({ ok: true, text: msg });
        notify?.(msg, 'success');
      }
    } catch (err) {
      setPhoneNotice({ ok: false, text: `扫描失败: ${err.message}` });
      notify?.(`扫描失败: ${err.message}`, 'error');
    } finally {
      setScanningLan(false);
    }
  }

  async function connectDiscoveredPhone(item, { installTailscale = false, switchTcpip = false } = {}) {
    const busyKey = `disc:${item.key}:${installTailscale ? 'ts' : 'conn'}`;
    setPhoneBusy(busyKey);
    setPhoneNotice(null);
    try {
      const payload = {
        host: item.wlan_ip || item.host || '',
        port: item.connect_port || (item.tcp5555_open ? 5555 : 5555),
        serial: item.kind === 'usb' ? item.usb_serial : '',
        host_node: item.host_node || '',
        alias: item.model || item.label || '',
        switch_tcpip: switchTcpip,
      };
      const res = await apiFetch('/api/phones/connect', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      await loadPhones({ includeTailscale: false });
      if (!res?.ok) {
        const msg = res?.error || '连接设备失败';
        setPhoneNotice({ ok: false, text: msg });
        notify?.(msg, 'error');
        return;
      }
      if (res?.target) setTarget(res.target);
      if (installTailscale) {
        const tsRes = await apiFetch('/api/phones/install-tailscale', {
          method: 'POST',
          body: JSON.stringify({ target: res.target }),
          timeoutMs: 120000,
        });
        const msg = tsRes?.message || 'Tailscale 已自动安装并打开，请在手机屏幕登录同号';
        setPhoneNotice({ ok: true, text: msg });
        notify?.(msg, 'success');
        await loadPhones({ includeTailscale: true });
      } else {
        const msg = `已连接 ${res.serial}${res.note ? ` · ${res.note}` : ''}`;
        setPhoneNotice({ ok: true, text: msg });
        notify?.(msg, 'success');
      }
    } catch (err) {
      setPhoneNotice({ ok: false, text: err.message });
      notify?.(`操作失败: ${err.message}`, 'error');
    } finally {
      setPhoneBusy('');
    }
  }

  async function installTailscaleDirectly(serial, hostNode = '') {
    setPhoneBusy(`ts:${serial}`);
    setPhoneNotice(null);
    try {
      const res = await apiFetch('/api/phones/install-tailscale', {
        method: 'POST',
        body: JSON.stringify({ serial, host_node: hostNode }),
        timeoutMs: 120000,
      });
      const msg = res?.message || 'Tailscale 已安装并拉起';
      setPhoneNotice({ ok: true, text: msg });
      notify?.(msg, 'success');
      await scanLanPhones();
    } catch (err) {
      setPhoneNotice({ ok: false, text: err.message });
      notify?.(`自动安装 Tailscale 失败: ${err.message}`, 'error');
    } finally {
      setPhoneBusy('');
    }
  }

  async function runPhoneAction(phone, action) {
    const busyKey = `${phone.id}:${action}`;
    setPhoneBusy(busyKey);
    try {
      const res = await apiFetch(`/api/phones/${encodeURIComponent(phone.id)}/action`, {
        method: 'POST',
        body: JSON.stringify({ action }),
      });
      await loadPhones({ includeTailscale: false });
      if (action === 'remove' && target === phone.target) {
        setTarget('recovery');
      } else if ((action === 'reconnect' || action === 'tcpip' || action === 'reset_stream') && res?.ok) {
        setTarget(phone.target);
      }
      if (res?.ok === false) {
        const msg = res?.error || `操作失败: ${action}`;
        setPhoneNotice({ ok: false, text: msg });
        notify?.(msg, 'warning');
      } else {
        const labelMap = {
          reconnect: '重连成功',
          tcpip: '已固化 5555 端口',
          reset_stream: '已重置 scrcpy 视频流',
          screen_off: '已发送息屏指令（手机熄屏但继续受控）',
          screen_on: '已唤醒手机屏幕',
          rotate: '已切换横竖屏',
          install_tailscale: '已安装/打开手机端 Tailscale，请在手机屏幕点击 Sign in 登录同号',
          enable_wireless: '已开启无线调试 (:5555)，可拔线使用',
          disconnect: '已断开 ADB 连接',
          remove: '已移除手机记录',
        };
        const msg = (action === 'install_tailscale' && res?.message)
          ? res.message
          : `${phone.label}: ${labelMap[action] || action}`;
        setPhoneNotice({ ok: true, text: msg });
        notify?.(msg, 'success');
      }
    } catch (err) {
      notify?.(`操作失败: ${err.message}`, 'error');
    } finally {
      setPhoneBusy('');
    }
  }

  async function startDisplay98() {
    setStartingDisplay(true);
    try {
      const res = await apiFetch('/api/pools/remote-desktop/start-display', { method: 'POST', body: '{}' });
      setTarget('recovery');
      notify?.(res?.started_new ? '已启动 :98 虚拟桌面' : ':98 虚拟桌面已在运行', 'success');
    } catch (err) {
      notify?.(`启动 :98 失败: ${err.message}`, 'error');
    } finally {
      setStartingDisplay(false);
    }
  }

  async function launchMinimalPhone() {
    setMobileBusy('launch');
    try {
      const res = await apiFetch('/api/pools/android-recovery/launch', {
        method: 'POST',
        body: JSON.stringify({ proxy_port: 7890 }),
      });
      if (res?.status) setAndroidStatus(res.status);
      setTarget('emulator');
      notify?.(
        res?.started_new
          ? '已快速启动极简手机 (Redroid 13)，已自动切换至手机画面'
          : '极简手机已在线并挂载 Clash 代理',
        'success',
      );
    } catch (err) {
      notify?.(`启动极简手机失败: ${err.message}`, 'error');
    } finally {
      setMobileBusy('');
    }
  }

  async function stopMinimalPhone() {
    setMobileBusy('stop');
    try {
      const res = await apiFetch('/api/pools/android-recovery/stop', {
        method: 'POST',
        body: '{}',
      });
      if (res?.status) setAndroidStatus(res.status);
      notify?.('已停机极简手机容器，释放内存至 0 MB', 'info');
    } catch (err) {
      notify?.(`停机极简手机失败: ${err.message}`, 'error');
    } finally {
      setMobileBusy('');
    }
  }

  async function launchAndroidApp(appName) {
    setMobileBusy(`app:${appName}`);
    try {
      const pName = quickPool === '__email__' ? 'email' : quickPool;
      const aName = pName === 'email' ? '' : quickAcct;
      const em = pName === 'email' ? quickAcct : '';
      const res = await apiFetch('/api/pools/android-recovery/launch-app', {
        method: 'POST',
        body: JSON.stringify({ app: appName, pool: pName, account: aName, email: em }),
      });
      if (res?.status) setAndroidStatus(res.status);
      setTarget('emulator');
      const label = appName === 'add_google_account' ? 'Google 系统账号登录' : (appName === 'gmail' ? 'Gmail App' : appName);
      notify?.(`已在安卓手机中打开 ${label}（代理 :${res?.proxy_port || 7890}）`, 'success');
    } catch (err) {
      notify?.(`打开手机应用失败: ${err.message}`, 'error');
    } finally {
      setMobileBusy('');
    }
  }

  async function importToMobileChrome({ pool = '', account = '', email = '', url = '', platform = '', flowId = '', sessionId = '' } = {}) {
    const pName = pool === '__email__' ? 'email' : (pool || (quickPool === '__email__' ? 'email' : quickPool));
    const aName = account || (pName === 'email' ? '' : quickAcct);
    const em = email || (pName === 'email' ? (account || quickAcct) : '');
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
          target_url: (url || quickUrl || '').trim(),
        }),
      });
      if (res?.status) setAndroidStatus(res.status);
      setTarget('emulator');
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

  async function restoreMobileSession(key) {
    if (!key) return;
    setMobileBusy(`restore:${key}`);
    try {
      const res = await apiFetch('/api/pools/android-recovery/restore-session', {
        method: 'POST',
        body: JSON.stringify({ key }),
      });
      if (res?.status) setAndroidStatus(res.status);
      setTarget('emulator');
      notify?.(`已恢复固化账号 ${res?.email || res?.account || key}（:${res?.proxy_port || 7890}）`, 'success');
    } catch (err) {
      notify?.(`恢复手机固化账号失败: ${err.message}`, 'error');
    } finally {
      setMobileBusy('');
    }
  }

  async function captureMobileSession() {
    setMobileBusy('capture');
    try {
      const res = await apiFetch('/api/pools/android-recovery/capture-session', {
        method: 'POST',
        body: JSON.stringify({}),
      });
      if (res?.status) setAndroidStatus(res.status);
      notify?.(
        `已固化手机当前登录态：${res?.email || res?.account || res?.key}（${res?.cookie_count || 0} 条 Cookie${res?.synced_host ? ' · 已回写主机库' : ''}）`,
        'success',
      );
    } catch (err) {
      notify?.(`固化手机当前登录态失败: ${err.message}`, 'error');
    } finally {
      setMobileBusy('');
    }
  }

  async function openQuickAccount() {
    if (!quickPool || !quickAcct) {
      notify?.('请先选择账号池与账号', 'warning');
      return;
    }
    setOpening(true);
    try {
      const body = { target, raw_only: true };
      if (quickUrl.trim()) body.url = quickUrl.trim();
      const isEmailPool = quickPool === '__email__';
      const endpoint = isEmailPool
        ? '/api/emails/open-desktop'
        : `/api/pools/${encodeURIComponent(quickPool)}/account/${encodeURIComponent(quickAcct)}/open`;
      const reqBody = isEmailPool ? { ...body, email: quickAcct } : body;
      const res = await apiFetch(endpoint, { method: 'POST', body: JSON.stringify(reqBody) });
      if (res?.target) setTarget(res.target);
      if (res?.session) {
        setSessions((prev) => [res.session, ...prev.filter((s) => s.session_id !== res.session.session_id)]);
      }
      notify?.(
        `已在远程桌面打开 ${quickPool}/${quickAcct}${res?.session?.cloned_readonly ? '（只读镜像预览，原桥接Chrome运行中）' : ''}`,
        'success',
      );
    } catch (err) {
      notify?.(`打开账号失败: ${err.message}`, 'error');
    } finally {
      setOpening(false);
    }
  }

  async function startQuickAutoLogin() {
    if (!quickPool || !quickAcct) {
      notify?.('请先选择账号池与账号', 'warning');
      return;
    }
    setStartingFlow(true);
    try {
      const isEmailPool = quickPool === '__email__';
      const poolName = isEmailPool ? 'email' : quickPool;
      const payload = {
        pool: poolName,
        account: quickAcct,
        target,
        platform: poolName === 'google-media' ? quickPlatform : poolName,
      };
      if (isEmailPool) payload.email = quickAcct;
      if (quickUrl.trim()) payload.url = quickUrl.trim();
      const res = await apiFetch('/api/pools/remote-desktop/login-flow/start', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      if (res?.target) setTarget(res.target);
      if (res?.session) {
        setSessions((prev) => [res.session, ...prev.filter((s) => s.session_id !== res.session.session_id)]);
      }
      if (res?.flow) {
        setLoginFlows((prev) => [res.flow, ...prev.filter((f) => f.flow_id !== res.flow.flow_id)]);
      }
      notify?.(`已启动自动登录流: ${poolName}/${quickAcct} (${payload.platform})`, 'success');
    } catch (err) {
      notify?.(`启动自动登录流失败: ${err.message}`, 'error');
    } finally {
      setStartingFlow(false);
    }
  }

  async function runFlowAction(flow, kind, extra = {}) {
    const fid = flow.flow_id;
    setActionBusyId(`${fid}:${kind}`);
    try {
      const res = await apiFetch(`/api/pools/remote-desktop/login-flows/${encodeURIComponent(fid)}/action`, {
        method: 'POST',
        body: JSON.stringify({ kind, ...extra }),
      });
      if (res?.dismissed) {
        setHiddenFinishedIds((prev) => ({ ...prev, [fid]: true }));
        setLoginFlows((prev) => prev.filter((x) => x.flow_id !== fid));
      } else if (res?.flow) {
        setLoginFlows((prev) => prev.map((x) => (x.flow_id === fid ? res.flow : x)));
      }
      if (kind === 'cancel' || kind === 'close') {
        setSessions((prev) => prev.filter((s) => s.session_id !== flow.session_id));
        notify?.(`已停止并回收 ${flow.pool}/${flow.account} 登录会话`, 'info');
      } else if (kind === 'dismiss') {
        notify?.(`已移除历史记录: ${flow.pool}/${flow.account}`, 'info');
      } else if (res?.message) {
        notify?.(res.message, 'success');
      }
      loadSessions();
    } catch (err) {
      if (kind === 'dismiss') {
        setHiddenFinishedIds((prev) => ({ ...prev, [fid]: true }));
        setLoginFlows((prev) => prev.filter((x) => x.flow_id !== fid));
        notify?.(`已移除历史记录: ${flow.pool}/${flow.account}`, 'info');
      } else {
        notify?.(`操作失败: ${err.message}`, 'error');
      }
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

  async function clearFinishedFlows() {
    setClearingFinished(true);
    const hideMap = {};
    for (const f of finishedFlows) {
      if (f?.flow_id) hideMap[f.flow_id] = true;
    }
    try {
      const res = await apiFetch('/api/pools/remote-desktop/login-flows/clear-finished', {
        method: 'POST',
        body: '{}',
      });
      if (Array.isArray(res?.flows)) {
        setLoginFlows(res.flows);
      } else {
        setHiddenFinishedIds((prev) => ({ ...prev, ...hideMap }));
      }
      setHistoryExpanded(false);
      notify?.(`已清空 ${res?.cleared ?? finishedFlows.length} 条已结束任务记录`, 'info');
    } catch {
      setHiddenFinishedIds((prev) => ({ ...prev, ...hideMap }));
      setHistoryExpanded(false);
      notify?.(`已清空 ${finishedFlows.length} 条已结束任务记录`, 'info');
    } finally {
      setClearingFinished(false);
    }
  }

  const poolOptions = useMemo(() => (Array.isArray(pools) ? pools : []), [pools]);
  const activeFlows = useMemo(
    () => loginFlows.filter((f) => f && !isFinishedFlow(f)).slice(0, 6),
    [loginFlows],
  );
  const finishedFlows = useMemo(
    () => loginFlows.filter((f) => isFinishedFlow(f) && !hiddenFinishedIds[f.flow_id]).slice(0, 20),
    [loginFlows, hiddenFinishedIds],
  );
  const finishedStats = useMemo(() => {
    let ok = 0;
    let err = 0;
    let other = 0;
    for (const f of finishedFlows) {
      if (f.state === 'verified') ok += 1;
      else if (isErroredFlow(f)) err += 1;
      else other += 1;
    }
    return { ok, err, other };
  }, [finishedFlows]);
  const flowBySessionId = useMemo(() => {
    const mp = new Map();
    for (const f of loginFlows) {
      if (f?.session_id) mp.set(f.session_id, f);
    }
    return mp;
  }, [loginFlows]);

  const effRemotePlugins = useMemo(() => {
    const src = (remoteStoreData?.plugins && remoteStoreData.plugins.length > 0)
      ? remoteStoreData.plugins
      : (Array.isArray(remotePlugins) && remotePlugins.length > 0 ? remotePlugins : [
          { id: 'virtual-phone', name: '虚拟手机 (Redroid 容器池)', short_label: '虚拟手机', description: '极简恢复手机 (:15556) 与隔离社媒云手机矩阵', version: '1.4.0', installed: true },
          { id: 'physical-phone', name: '个人真机 (局域网 / Tailscale)', short_label: '个人真机', description: '局域网 / USB 自动发现 + Tailscale 异地直连 + scrcpy 投屏', version: '1.3.0', installed: true },
          { id: 'cloud-desktop', name: '云主机与虚拟桌面', short_label: '云主机/桌面', description: '账号恢复桌面 (:98)、物理桌面 (:0) 与双机 Bot 虚拟桌面导航', version: '2.0.0', installed: true },
        ]);
    return src;
  }, [remoteStoreData, remotePlugins]);

  const installedRemotePlugins = useMemo(() => effRemotePlugins.filter((x) => x.installed !== false), [effRemotePlugins]);
  const isStoreView = selectedPlugin === 'store';
  const isViewerMode = !isStoreView && Boolean(activeDevice?.target);
  const isPluginListView = !isStoreView && !isViewerMode && Boolean(selectedPlugin && selectedPlugin !== 'home');
  const isHomeView = !isStoreView && !isViewerMode && !isPluginListView;

  const connectedPhones = Array.isArray(phonesData?.phones) ? phonesData.phones : [];
  const tsPeers = Array.isArray(phonesData?.tailscale_peers) ? phonesData.tailscale_peers : [];
  const vphoneTotalOnline = (androidStatus?.emulator_online ? 1 : 0) + emulatorTargets.length;
  const activePluginMeta = effRemotePlugins.find((x) => x.id === (activeDevice?.pluginId || selectedPlugin)) || null;
  const goRemoteHome = () => {
    setActiveDevice(null);
    onSelectPlugin?.('home');
  };

  return (
    <div className="space-y-4">
      {/* Shared Quick Launch Drawer (toggled cleanly on demand — never permanently stacked!) */}
      {quickLaunchOpen && !isStoreView && (
        <div className="rounded-2xl border border-cyan-500/35 bg-[#0e1526] p-4 space-y-2.5 shadow-lg">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-xs font-semibold text-cyan-200">
              <Zap className="h-3.5 w-3.5" />
              快速发起账号登录 / 打开浏览器窗口
            </div>
            <button type="button" onClick={() => setQuickLaunchOpen(false)} className="text-slate-400 hover:text-white">
              <X className="h-4 w-4" />
            </button>
          </div>
        {/* Quick Open / Auto-Login Any Pool Account */}
        <div className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-800/90 bg-[#090e1a] p-2.5 text-xs">
          <span className="text-[11px] font-medium text-cyan-300 shrink-0">快速发起:</span>
          <select
            value={quickPool}
            onChange={(e) => setQuickPool(e.target.value)}
            className="rounded-lg border border-slate-700 bg-[#0e1422] px-2.5 py-1 text-xs text-slate-100 focus:border-cyan-400 focus:outline-none"
          >
            {poolOptions.map((p) => (
              <option key={p.pool} value={p.pool}>
                {p.label} ({p.summary?.ok ?? 0}/{p.summary?.total ?? 0})
              </option>
            ))}
            <option value="__email__">邮箱总账 · 已固化 Gmail 浏览器直开</option>
          </select>
          {quickPool === 'google-media' && (
            <select
              value={quickPlatform}
              onChange={(e) => setQuickPlatform(e.target.value)}
              className="rounded-lg border border-amber-500/45 bg-[#0e1422] px-2 py-1 text-xs text-amber-200 focus:border-amber-400 focus:outline-none"
            >
              <option value="kaggle">Kaggle 登录</option>
              <option value="colab">Colab 登录/GPU 核验</option>
              <option value="flow">Google Flow 登录</option>
            </select>
          )}
          <select
            value={quickAcct}
            onChange={(e) => setQuickAcct(e.target.value)}
            className="min-w-[200px] max-w-[320px] rounded-lg border border-slate-700 bg-[#0e1422] px-2.5 py-1 text-xs text-slate-100 focus:border-cyan-400 focus:outline-none"
          >
            {quickAccounts.length === 0 && <option value="">{quickLoading ? '正在加载账号列表...' : '当前池暂无账号'}</option>}
            {quickAccounts.map((a) => (
              <option key={a.name} value={a.name}>
                {a.name}{a.email ? ` · ${a.email}` : ''} [{a.status || '-'}]
              </option>
            ))}
          </select>
          <input
            type="text"
            value={quickUrl}
            onChange={(e) => setQuickUrl(e.target.value)}
            placeholder="可选自定义网址 (留空按目标平台默认)"
            className="min-w-[180px] flex-1 rounded-lg border border-slate-700 bg-[#0e1422] px-2.5 py-1 text-xs text-slate-100 placeholder:text-slate-500 focus:border-cyan-400 focus:outline-none"
          />
          <ActionBtn size="xs" variant="primary" loading={startingFlow} onClick={startQuickAutoLogin}>
            <Zap className="h-3.5 w-3.5" /> 登录 / 去验证
          </ActionBtn>
          <ActionBtn size="xs" variant="success" loading={opening} onClick={openQuickAccount}>
            <ExternalLink className="h-3.5 w-3.5" /> 仅打开窗口
          </ActionBtn>
          <ActionBtn
            size="xs"
            variant="warning"
            loading={mobileBusy.startsWith('import:')}
            onClick={() => importToMobileChrome({ pool: quickPool, account: quickAcct, url: quickUrl })}
            title="将所选账号当前的登录 Cookie 与固定代理直接导入到极简手机 Chrome 浏览器"
          >
            <Smartphone className="h-3.5 w-3.5" /> 导入到手机Chrome
          </ActionBtn>
        </div>


        </div>
      )}

      {/* VIEW 1: Remote Desktop Home (Installed Remote Device Plugins Apple Bento Grid) */}
      {isHomeView && (
        <div className="mx-auto max-w-6xl space-y-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h1 className="text-xl font-semibold tracking-tight text-slate-100">远程桌面中心</h1>
              <p className="mt-0.5 text-xs text-slate-400">
                已安装 {installedRemotePlugins.length} 个远程设备插件 · 先选设备类型，再选择具体设备进入实时画面
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={() => setQuickLaunchOpen((v) => !v)}
                className="inline-flex items-center gap-1.5 rounded-xl border border-cyan-500/40 bg-cyan-500/15 px-3 py-1.5 text-xs font-medium text-cyan-100 hover:bg-cyan-500/25"
              >
                <Zap className="h-3.5 w-3.5" />
                快速发起登录
              </button>
              <button
                type="button"
                onClick={() => onSelectPlugin?.('store')}
                className="inline-flex items-center gap-1.5 rounded-xl bg-cyan-500 px-3.5 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
              >
                <Store className="h-3.5 w-3.5" />
                远程设备插件
              </button>
            </div>
          </div>

          {/* Urgent Human Takeover Strip (only rendered when flows are actively running!) */}
          {activeFlows.length > 0 && (
            <div className="rounded-2xl border border-amber-500/50 bg-amber-950/25 p-4 flex flex-wrap items-center justify-between gap-3">
              <div className="flex items-center gap-3 min-w-0">
                <AlertTriangle className="h-5 w-5 shrink-0 text-amber-300 animate-pulse" />
                <div className="min-w-0">
                  <div className="text-xs font-semibold text-amber-100">
                    当前有 {activeFlows.length} 个自动登录任务进行中（点击右侧直接进入画面接管）
                  </div>
                  <div className="truncate text-[11px] text-amber-200/80">
                    {activeFlows.map((f) => `${f.pool}/${f.account} (${f.state})`).join(' · ')}
                  </div>
                </div>
              </div>
              <button
                type="button"
                onClick={() => openDevice('cloud-desktop', activeFlows[0]?.target || 'recovery', '账号恢复桌面 (:98)', `${activeFlows[0]?.pool}/${activeFlows[0]?.account}`)}
                className="inline-flex shrink-0 items-center gap-1.5 rounded-xl bg-amber-400 px-3.5 py-1.5 text-xs font-semibold text-slate-950 hover:bg-amber-300"
              >
                立即进入画面接管 <ArrowRight className="h-3.5 w-3.5" />
              </button>
            </div>
          )}

          {/* Installed Remote Device Plugin Bento Grid */}
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
            {installedRemotePlugins.map((rp) => {
              const isVPhone = rp.id === 'virtual-phone';
              const isPPhone = rp.id === 'physical-phone';
              const isCloud = rp.id === 'cloud-desktop';
              const IconComp = isVPhone ? Smartphone : isPPhone ? Wifi : Monitor;
              const statPill = isVPhone
                ? `${vphoneTotalOnline} 台在线`
                : isPPhone
                  ? `${connectedPhones.length} 已连 / ${tsPeers.length} 节点`
                  : `${2 + (botDesktopsCount ?? 0)} 个桌面`;
              const subMetric = isVPhone
                ? `极简手机 ${androidStatus?.emulator_online ? '在线' : '休眠'} · 社媒云手机 ${emulatorTargets.length} 台`
                : isPPhone
                  ? `scrcpy ${phonesData?.scrcpy_available ? (phonesData?.scrcpy_version || '5.2') + ' 就绪' : '待安装'} · 局域网/USB/Tailscale`
                  : `恢复桌面 :98 · 物理桌面 :0 · ${sessions.length} 个会话`;

              return (
                <div
                  key={rp.id}
                  role="button"
                  tabIndex={0}
                  onClick={() => onSelectPlugin?.(rp.id)}
                  onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onSelectPlugin?.(rp.id); } }}
                  className="group flex cursor-pointer flex-col justify-between gap-4 rounded-2xl border border-slate-800/90 bg-[#0d1424] p-5 shadow-sm transition hover:border-cyan-500/55 hover:bg-[#10192d]"
                >
                  <div className="space-y-3">
                    <div className="flex items-start justify-between gap-3">
                      <div className={`flex h-12 w-12 shrink-0 items-center justify-center rounded-2xl border ${
                        isVPhone ? 'border-amber-500/40 bg-amber-500/15 text-amber-300'
                          : isPPhone ? 'border-cyan-500/40 bg-cyan-500/15 text-cyan-300'
                            : 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                      }`}>
                        <IconComp className="h-5 w-5" />
                      </div>
                      <span className="shrink-0 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-0.5 font-mono text-[11px] font-medium text-emerald-300 tabular-nums">
                        {statPill}
                      </span>
                    </div>
                    <div>
                      <h3 className="text-base font-semibold text-slate-100">{rp.short_label || rp.name}</h3>
                      <p className="mt-1 text-xs leading-relaxed text-slate-400">{rp.description}</p>
                    </div>
                  </div>

                  <div className="flex items-center justify-between gap-2 border-t border-slate-800/80 pt-3 text-[11.5px]">
                    <span className="truncate text-slate-400">{subMetric}</span>
                    <span className="shrink-0 font-semibold text-cyan-300 transition group-hover:translate-x-0.5">
                      查看设备 →
                    </span>
                  </div>
                </div>
              );
            })}

            {/* Extensible Plugin Slot Card */}
            <button
              type="button"
              onClick={() => onSelectPlugin?.('store')}
              className="flex min-h-[196px] flex-col items-center justify-center gap-2 rounded-2xl border border-dashed border-slate-700/80 bg-transparent p-5 text-center transition hover:border-cyan-500/50 hover:bg-[#0d1424]/70"
            >
              <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-slate-800/80 text-cyan-300">
                <Plus className="h-5 w-5" />
              </div>
              <div className="text-sm font-semibold text-slate-200">管理 / 拓展远程设备插件</div>
              <div className="text-[11px] text-slate-400">支持按插件插拔虚拟手机、真机、云主机与后续 RDP/VNC 协议</div>
            </button>
          </div>

      {/* Collapsible Finished / Errored Login History at Bottom */}
      {finishedFlows.length > 0 && (
        <div className="rounded-xl border border-slate-800/90 bg-[#0b101b]">
          <div
            role="button"
            tabIndex={0}
            onClick={() => setHistoryExpanded((v) => !v)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                setHistoryExpanded((v) => !v);
              }
            }}
            className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 text-xs cursor-pointer select-none hover:bg-slate-900/40 rounded-xl transition"
          >
            <div className="flex flex-wrap items-center gap-2">
              {historyExpanded ? (
                <ChevronUp className="h-3.5 w-3.5 text-slate-400 shrink-0" />
              ) : (
                <ChevronDown className="h-3.5 w-3.5 text-slate-400 shrink-0" />
              )}
              <span className="font-medium text-slate-200">
                已结束桌面任务记录 ({finishedFlows.length})
              </span>
              {finishedStats.ok > 0 && (
                <span className="rounded border border-emerald-500/45 bg-emerald-500/15 px-1.5 py-0.2 text-[10px] font-medium text-emerald-200">
                  成功 {finishedStats.ok}
                </span>
              )}
              {finishedStats.err > 0 && (
                <span className="rounded border border-rose-500/50 bg-rose-500/15 px-1.5 py-0.2 text-[10px] font-medium text-rose-200">
                  异常/失败 {finishedStats.err}
                </span>
              )}
              {finishedStats.other > 0 && (
                <span className="rounded border border-slate-700 bg-slate-800/80 px-1.5 py-0.2 text-[10px] text-slate-300">
                  已关闭/取消 {finishedStats.other}
                </span>
              )}
              <span className="text-[10.5px] text-slate-500">
                已完成或失败项自动移至此折叠区，保持上方桌面整洁
              </span>
            </div>
            <div className="flex items-center gap-2" onClick={(e) => e.stopPropagation()}>
              <ActionBtn
                size="xs"
                loading={clearingFinished}
                onClick={clearFinishedFlows}
                title="清空所有已结束的历史记录"
              >
                <Trash2 className="h-3 w-3" /> 清空记录
              </ActionBtn>
              <button
                type="button"
                onClick={() => setHistoryExpanded((v) => !v)}
                className="rounded border border-slate-700 bg-slate-900/70 px-2 py-0.5 text-[10.5px] text-slate-300 hover:text-white"
              >
                {historyExpanded ? '收起' : '展开查看'}
              </button>
            </div>
          </div>

          {historyExpanded && (
            <div className="border-t border-slate-800/80 px-4 py-3 space-y-2">
              {finishedFlows.map((fl) => {
                const badge = getFinishedBadge(fl);
                const showLogs = !!expandedLogIds[fl.flow_id];
                const detailText = fl.state === 'verified'
                  ? (fl.verify_detail || '已核验并写回账号池')
                  : (fl.error || fl.timed_out_banner || fl.human_banner || fl.verify_detail || (fl.teardown_reason ? `结束原因: ${fl.teardown_reason}` : ''));
                const doneTime = fmtFlowTime(fl.finished_at || fl.updated_at);
                return (
                  <div key={fl.flow_id} className={`rounded-lg border px-3 py-2 text-xs space-y-1.5 ${badge.cardCls}`}>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2 min-w-0">
                        {fl.state === 'verified' ? (
                          <CheckCircle2 className="h-3.5 w-3.5 text-emerald-300 shrink-0" />
                        ) : isErroredFlow(fl) ? (
                          <XCircle className="h-3.5 w-3.5 text-rose-300 shrink-0" />
                        ) : (
                          <AlertTriangle className="h-3.5 w-3.5 text-slate-400 shrink-0" />
                        )}
                        <span className="font-semibold text-slate-200">
                          {fl.platform_label || fl.platform} · {fl.pool}/{fl.account}
                        </span>
                        {fl.email && <span className="font-mono text-[10.5px] text-slate-400">{fl.email}</span>}
                        <span className={`rounded border px-1.5 py-0.2 text-[10px] font-medium ${badge.cls}`}>
                          {badge.label}
                        </span>
                        {fl.kaggle_username && (
                          <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.2 font-mono text-[10px] text-cyan-200">
                            @{fl.kaggle_username}{fl.api_token_ok ? ' · API 200' : ''}
                          </span>
                        )}
                        {doneTime && (
                          <span className="font-mono text-[10px] text-slate-500">{doneTime}</span>
                        )}
                      </div>
                      <div className="flex flex-wrap items-center gap-1">
                        {onNavigatePool && (
                          <ActionBtn size="xs" onClick={() => onNavigatePool(fl.pool)}>
                            <ArrowLeft className="h-3 w-3" /> 返回 {fl.pool}
                          </ActionBtn>
                        )}
                        {Array.isArray(fl.logs) && fl.logs.length > 0 && (
                          <button
                            type="button"
                            onClick={() => setExpandedLogIds((prev) => ({ ...prev, [fl.flow_id]: !prev[fl.flow_id] }))}
                            className="inline-flex items-center gap-0.5 rounded border border-slate-700 bg-slate-900/70 px-1.5 py-0.5 text-[10px] text-slate-300 hover:text-white"
                          >
                            {showLogs ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />} 日志
                          </button>
                        )}
                        <ActionBtn
                          size="xs"
                          loading={actionBusyId === `${fl.flow_id}:dismiss`}
                          onClick={() => runFlowAction(fl, 'dismiss')}
                          title="从列表中移除此记录"
                        >
                          <X className="h-3 w-3" /> 移除
                        </ActionBtn>
                      </div>
                    </div>
                    {detailText && (
                      <div className={`text-[11px] font-mono break-words ${fl.state === 'verified' ? 'text-emerald-200/90' : (isErroredFlow(fl) ? 'text-rose-200/90' : 'text-slate-400')}`}>
                        {detailText}
                      </div>
                    )}
                    {showLogs && Array.isArray(fl.logs) && fl.logs.length > 0 && (
                      <div className="max-h-32 overflow-y-auto rounded-lg border border-slate-800 bg-[#060911] p-2 font-mono text-[10px] text-slate-300 space-y-0.5">
                        {fl.logs.map((line, i) => (
                          <div key={i}>{line}</div>
                        ))}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}
        </div>
      )}

      {/* VIEW 2: Device List Under Selected Remote Plugin */}
      {isPluginListView && (
        <div className="mx-auto max-w-6xl space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800/90 pb-3">
            <div className="flex flex-wrap items-center gap-2.5 min-w-0">
              <button
                type="button"
                onClick={goRemoteHome}
                className="inline-flex items-center gap-1.5 rounded-xl border border-slate-700/80 bg-[#0f1627] px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-cyan-500/50 hover:bg-slate-800/80"
              >
                <ArrowLeft className="h-3.5 w-3.5" />
                返回远程桌面主页
              </button>
              <span className="hidden text-xs text-slate-500 sm:inline">远程桌面 /</span>
              <span className="text-sm font-semibold text-slate-100">{activePluginMeta?.short_label || selectedPlugin}</span>
              <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[10px] text-emerald-300">
                <ShieldCheck className="h-3 w-3" /> 官方插件
              </span>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {selectedPlugin === 'cloud-desktop' && (
                <>
                  <ActionBtn size="xs" variant="primary" loading={startingDisplay} onClick={startDisplay98}>
                    <Play className="h-3 w-3" /> 确保 :98 桌面就绪
                  </ActionBtn>
                  <ActionBtn size="xs" onClick={() => setQuickLaunchOpen((v) => !v)}>
                    <Zap className="h-3 w-3 text-cyan-300" /> 快速发起登录
                  </ActionBtn>
                  <ActionBtn size="xs" onClick={loadSessions}>
                    <RefreshCw className="h-3 w-3" /> 刷新会话 ({sessions.length})
                  </ActionBtn>
                </>
              )}
              {selectedPlugin === 'virtual-phone' && (
                <ActionBtn size="xs" onClick={loadAndroidStatus}>
                  <RefreshCw className="h-3 w-3" /> 刷新虚拟手机
                </ActionBtn>
              )}
              {selectedPlugin === 'physical-phone' && (
                <ActionBtn size="xs" onClick={() => loadPhones(true)}>
                  <RefreshCw className="h-3 w-3" /> 刷新真机
                </ActionBtn>
              )}
            </div>
          </div>

          {/* 2A: Virtual Phones List */}
          {selectedPlugin === 'virtual-phone' && (
            <div className="space-y-4">
              <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
                {/* Primary Minimal Recovery Redroid Phone Card */}
                <div className="flex flex-col justify-between gap-4 rounded-2xl border border-amber-500/35 bg-[#0d1424] p-4">
                  <div className="space-y-2">
                    <div className="flex items-start justify-between gap-2">
                      <div className="flex items-center gap-2.5">
                        <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-amber-500/40 bg-amber-500/15 text-amber-300">
                          <Smartphone className="h-5 w-5" />
                        </div>
                        <div>
                          <div className="text-sm font-semibold text-slate-100">极简手机 (Redroid 13)</div>
                          <div className="font-mono text-[10.5px] text-slate-400">:15556 · 恢复/Gmail专用</div>
                        </div>
                      </div>
                      <span className={`rounded-full border px-2 py-0.5 text-[10px] font-medium ${
                        androidStatus?.emulator_online ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300' : 'border-slate-700 bg-slate-900 text-slate-400'
                      }`}>
                        {androidStatus?.emulator_online ? `在线 · ${androidStatus.anon_mb || androidStatus.memory_mb || 0}MB` : '休眠中'}
                      </span>
                    </div>
                    {androidStatus?.active_chrome_session?.email && (
                      <div className="truncate rounded-lg border border-slate-800 bg-[#080d18] px-2.5 py-1.5 font-mono text-[11px] text-emerald-300">
                        当前固化: {androidStatus.active_chrome_session.email}
                      </div>
                    )}
                  </div>
                  <div className="flex items-center justify-between gap-2 border-t border-slate-800/80 pt-3">
                    <span className="text-[11px] text-slate-400">已存快照 {(androidStatus?.saved_chrome_sessions || []).length} 个</span>
                    <button
                      type="button"
                      onClick={() => openDevice('virtual-phone', 'emulator', '极简手机 (Redroid 13)', ':15556')}
                      className="inline-flex items-center gap-1 rounded-xl bg-cyan-500 px-3 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
                    >
                      进入远程画面 →
                    </button>
                  </div>
                </div>

                {/* Social Cloud Phone Container Cards */}
                {emulatorTargets.map((et) => (
                  <div key={et.target} className="flex flex-col justify-between gap-4 rounded-2xl border border-emerald-500/30 bg-[#0d1424] p-4">
                    <div className="space-y-2">
                      <div className="flex items-start justify-between gap-2">
                        <div className="flex items-center gap-2.5 min-w-0">
                          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-emerald-500/40 bg-emerald-500/15 text-emerald-300">
                            <Smartphone className="h-5 w-5" />
                          </div>
                          <div className="min-w-0">
                            <div className="truncate text-sm font-semibold text-slate-100">{et.name}</div>
                            <div className="font-mono text-[10.5px] text-slate-400">{et.platform_label || et.platform} · 代理 :{et.proxy_port}</div>
                          </div>
                        </div>
                        <span className={`shrink-0 rounded-full border px-2 py-0.5 text-[10px] font-medium ${
                          et.container_state === 'paused' ? 'border-amber-500/40 bg-amber-500/15 text-amber-200' : 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                        }`}>
                          {et.container_state === 'paused' ? '已冻结' : `在线 · ${et.memory_mb || 0}MB`}
                        </span>
                      </div>
                      {et.handle && (
                        <div className="truncate text-[11px] text-slate-400">账号标识: <span className="text-slate-200">{et.handle}</span></div>
                      )}
                    </div>
                    <div className="flex items-center justify-between gap-2 border-t border-slate-800/80 pt-3">
                      <span className="font-mono text-[10.5px] text-slate-500">ADB :{et.adb_port || '-'}</span>
                      <button
                        type="button"
                        onClick={() => openDevice('virtual-phone', et.target, et.name, `${et.platform_label || et.platform} · :${et.proxy_port}`)}
                        className="inline-flex items-center gap-1 rounded-xl bg-cyan-500 px-3 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
                      >
                        进入远程画面 →
                      </button>
                    </div>
                  </div>
                ))}
              </div>

              {/* Keep full existing Minimal Android quick operations bar */}
        {/* Minimal Android (Redroid 13) Status & Controls */}
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800/80 bg-[#080d18] px-3 py-2 text-[11px]">
          <div className="flex flex-wrap items-center gap-2">
            <Smartphone className="h-3.5 w-3.5 text-amber-300 shrink-0" />
            <span className="font-medium text-slate-200">极简手机 (Redroid 13)</span>
            <span className={`rounded border px-1.5 py-0.5 ${androidStatus?.emulator_online ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-300' : 'border-slate-700 bg-slate-900 text-slate-400'}`}>
              {androidStatus?.emulator_online
                ? `在线 · ${androidStatus.anon_mb ? `${androidStatus.anon_mb}MB` : `${androidStatus.memory_mb || 0}MB`} 内存`
                : '已停机 (0MB 内存)'}
            </span>
            <span className={`rounded border px-1.5 py-0.5 ${androidStatus?.chrome_installed ? 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200' : 'border-slate-700 bg-slate-900 text-slate-400'}`}>
              手机Chrome: {androidStatus?.chrome_installed ? '已就绪' : (androidStatus?.emulator_online ? '待安装' : '停机待启')}
            </span>
            <span className={`rounded border px-1.5 py-0.5 ${androidStatus?.gms_installed && androidStatus?.gmail_installed ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200' : (androidStatus?.gms_installed ? 'border-amber-500/40 bg-amber-500/15 text-amber-200' : 'border-slate-700 bg-slate-900 text-slate-400')}`}>
              GMS+Gmail: {androidStatus?.gms_installed && androidStatus?.gmail_installed ? '已就绪' : (androidStatus?.gms_installed ? 'GMS就绪' : (androidStatus?.emulator_online ? '待安装' : '停机待启'))}
            </span>
            {(androidStatus?.active_chrome_session?.email || androidStatus?.active_chrome_session?.account) && (
              <span className="rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 font-mono text-[10px] text-amber-200">
                已固化手机态: {androidStatus.active_chrome_session.email || `${androidStatus.active_chrome_session.pool}/${androidStatus.active_chrome_session.account}`} (:{androidStatus.active_chrome_session.proxy_port || 7890})
              </span>
            )}
            {Array.isArray(androidStatus?.saved_chrome_sessions) && androidStatus.saved_chrome_sessions.length > 0 && (
              <div className="flex flex-wrap items-center gap-1">
                <span className="text-[10px] text-slate-400">切换已固化:</span>
                {androidStatus.saved_chrome_sessions.slice(0, 6).map((sv) => {
                  const isAct = androidStatus?.active_chrome_session?.key === sv.key;
                  const lbl = sv.email || (sv.pool ? `${sv.pool}/${sv.account}` : sv.account) || sv.key;
                  return (
                    <button
                      key={sv.key}
                      type="button"
                      disabled={Boolean(mobileBusy)}
                      onClick={() => restoreMobileSession(sv.key)}
                      title={`恢复固化账号 ${lbl} (${sv.cookie_count || 0} Cookie · :${sv.proxy_port || 7890})`}
                      className={`rounded border px-1.5 py-0.5 font-mono text-[10px] transition ${
                        isAct
                          ? 'border-emerald-400/70 bg-emerald-500/20 text-emerald-100'
                          : 'border-slate-700 bg-slate-900 text-slate-300 hover:border-amber-400/60 hover:text-amber-100'
                      }`}
                    >
                      {mobileBusy === `restore:${sv.key}` ? '切换中...' : lbl}
                    </button>
                  );
                })}
              </div>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            {!androidStatus?.emulator_online ? (
              <ActionBtn size="xs" variant="primary" loading={mobileBusy === 'launch'} onClick={launchMinimalPhone}>
                <Play className="h-3 w-3" /> 启动极简手机
              </ActionBtn>
            ) : (
              <>
                <ActionBtn size="xs" onClick={() => setTarget('emulator')}>
                  <Smartphone className="h-3 w-3" /> 切到手机画面
                </ActionBtn>
                <ActionBtn size="xs" variant="warning" loading={mobileBusy === 'capture'} onClick={captureMobileSession} title="采集当前手机 Chrome 里的登录 Cookie 与存储并永久固化保存">
                  <Save className="h-3 w-3" /> 固化当前手机
                </ActionBtn>
                <ActionBtn size="xs" variant="success" loading={mobileBusy === 'app:gmail'} onClick={() => launchAndroidApp('gmail')} title="在容器手机里打开官方 Gmail App">
                  <Globe className="h-3 w-3" /> 打开 Gmail
                </ActionBtn>
                <ActionBtn size="xs" variant="primary" loading={mobileBusy === 'app:add_google_account'} onClick={() => launchAndroidApp('add_google_account')} title="在容器手机里通过 GMS 登录 Google 系统账号（可接 Google Prompt 推送）">
                  <KeyRound className="h-3 w-3" /> 添加Google账号
                </ActionBtn>
                <ActionBtn size="xs" variant="danger" loading={mobileBusy === 'stop'} onClick={stopMinimalPhone} title="停机前自动刷盘固化 Chrome 数据并释放内存">
                  <Power className="h-3 w-3" /> 停机省内存
                </ActionBtn>
              </>
            )}
            <ActionBtn size="xs" onClick={loadAndroidStatus}>
              <RefreshCw className="h-3 w-3" />
            </ActionBtn>
          </div>
        </div>

            </div>
          )}

          {/* 2B: Physical Phones List & Pairing Controls */}
          {selectedPlugin === 'physical-phone' && (
            <div className="space-y-4">
              {connectedPhones.length > 0 && (
                <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
                  {connectedPhones.map((ph) => (
                    <div key={ph.id} className="flex flex-col justify-between gap-3 rounded-2xl border border-cyan-500/35 bg-[#0d1424] p-4">
                      <div className="space-y-1">
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate text-sm font-semibold text-slate-100">{ph.alias || ph.model || ph.id}</span>
                          <span className="rounded-full border border-emerald-500/35 bg-emerald-500/15 px-2 py-0.5 text-[10px] text-emerald-300">已连接</span>
                        </div>
                        <div className="font-mono text-[11px] text-slate-400">{ph.serial || ph.id}</div>
                      </div>
                      <button
                        type="button"
                        onClick={() => openDevice('physical-phone', ph.target || `phone:${ph.id}`, ph.alias || ph.model || ph.id, ph.serial || '')}
                        className="inline-flex w-full items-center justify-center gap-1 rounded-xl bg-cyan-500 px-3 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
                      >
                        进入远程投屏 →
                      </button>
                    </div>
                  ))}
                </div>
              )}
        {/* Personal Phone Direct Control (Tailscale Wireless Debugging + scrcpy + scrcpy-mcp) */}
        <div className="rounded-lg border border-cyan-500/25 bg-[#080f1d] p-3 text-[11px] space-y-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <Wifi className="h-3.5 w-3.5 text-cyan-400 shrink-0" />
              <span className="font-semibold text-slate-100">个人真机直连 (局域网自动发现 + Tailscale 异地 + scrcpy)</span>
              <span className={`rounded border px-1.5 py-0.5 text-[10px] ${phonesData?.scrcpy_available ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200' : 'border-amber-500/40 bg-amber-500/15 text-amber-200'}`}>
                {phonesData?.scrcpy_available ? `scrcpy ${phonesData?.scrcpy_version || '5.2'} 就绪` : 'scrcpy-server 缺失'}
              </span>
              <span className={`rounded border px-1.5 py-0.5 text-[10px] ${phonesData?.dsh_scrcpy_mcp?.configured ? 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200' : 'border-slate-700 bg-slate-900 text-slate-400'}`}>
                DSH scrcpy-mcp: {phonesData?.dsh_scrcpy_mcp?.configured ? '已挂载 (:8792)' : '未配置'}
              </span>
              {phonesData?.tailscale_account?.login_name && (
                <span className="rounded border border-violet-500/40 bg-violet-500/15 px-1.5 py-0.5 font-mono text-[10px] text-violet-200" title="手机 Tailscale 需登录此同一账号以支持异地穿透">
                  Tailscale 账号: {phonesData.tailscale_account.login_name}
                </span>
              )}
              <span className={`rounded border px-1.5 py-0.5 text-[10px] ${phonesData?.tailscale_account?.apk_ready ? 'border-emerald-500/35 bg-emerald-500/10 text-emerald-200' : 'border-slate-700 bg-slate-900 text-slate-400'}`}>
                {phonesData?.tailscale_account?.apk_ready ? `Tailscale APK 已缓存 (${phonesData.tailscale_account.apk_size_mb}MB)` : 'Tailscale APK 按需下载'}
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <ActionBtn size="xs" variant="primary" loading={scanningLan} onClick={scanLanPhones} title="通过 mDNS 无线调试广播、5555端口与 USB 自动扫描局域网安卓手机">
                <Wifi className="h-3 w-3" /> 扫描局域网/USB手机
              </ActionBtn>
              <ActionBtn size="xs" onClick={() => loadPhones({ includeTailscale: true })}>
                <RefreshCw className="h-3 w-3" /> 刷新真机
              </ActionBtn>
            </div>
          </div>

          <div className="rounded border border-slate-800/80 bg-[#060a14] px-2.5 py-1.5 text-[10px] text-slate-400 flex flex-wrap items-center justify-between gap-2">
            <span>
              <strong className="text-slate-200">同 Wi-Fi 最快上手：</strong>
              手机开启「开发者选项 → 无线调试」→ 点右上角 <strong className="text-cyan-300">「扫描局域网/USB手机」</strong> 自动带出 IP 与端口 → 连接后点 <strong className="text-emerald-300">「自动装 Tailscale」</strong>，再点 Sign in 登录同一账号即可异地使用。
            </span>
            {lanSubnets.length > 0 && (
              <span className="font-mono text-slate-500">网段: {lanSubnets.map((s) => s.cidr).join(', ')}</span>
            )}
          </div>

          {discoveredPhones.length > 0 && (
            <div className="space-y-1.5 rounded border border-emerald-500/35 bg-emerald-950/15 p-2">
              <div className="text-[10px] font-semibold text-emerald-300">
                已自动发现局域网 / USB 安卓手机 ({discoveredPhones.length}):
              </div>
              {discoveredPhones.map((item) => (
                <div key={item.key} className="flex flex-wrap items-center justify-between gap-2 rounded border border-emerald-500/25 bg-[#070d19] px-2.5 py-1.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <Smartphone className="h-3.5 w-3.5 text-emerald-400" />
                    <span className="font-semibold text-slate-100">{item.label || item.host}</span>
                    <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.2 font-mono text-[10px] text-cyan-200">
                      {item.kind === 'usb' ? `USB: ${item.usb_serial}` : item.host}
                    </span>
                    {item.pair_port && (
                      <span className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.2 font-mono text-[10px] text-amber-200">
                        配对端口: {item.pair_port}
                      </span>
                    )}
                    {item.connect_port && (
                      <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.2 font-mono text-[10px] text-emerald-200">
                        调试端口: {item.connect_port}
                      </span>
                    )}
                    {item.wlan_ip && item.kind === 'usb' && (
                      <span className="font-mono text-[10px] text-slate-400">Wi-Fi IP: {item.wlan_ip}</span>
                    )}
                    {item.tailscale_installed && (
                      <span className="rounded border border-violet-500/40 bg-violet-500/15 px-1.5 py-0.2 text-[10px] text-violet-200">
                        已装 Tailscale
                      </span>
                    )}
                  </div>
                  <div className="flex flex-wrap items-center gap-1">
                    {item.pair_port && (
                      <ActionBtn
                        size="xs"
                        variant="warning"
                        onClick={() => setPhoneForm((prev) => ({
                          ...prev,
                          host: item.host,
                          pairPort: String(item.pair_port),
                          connectPort: item.connect_port ? String(item.connect_port) : prev.connectPort,
                          alias: item.model || item.label || prev.alias,
                        }))}
                      >
                        填入配对端口
                      </ActionBtn>
                    )}
                    {(item.kind === 'usb' || item.connect_port) && (
                      <>
                        <ActionBtn
                          size="xs"
                          variant="primary"
                          loading={phoneBusy === `disc:${item.key}:conn`}
                          onClick={() => connectDiscoveredPhone(item, { switchTcpip: item.kind === 'usb' })}
                        >
                          {item.kind === 'usb' ? '直连并转无线投屏' : '一键连接看屏'}
                        </ActionBtn>
                        <ActionBtn
                          size="xs"
                          variant="success"
                          loading={phoneBusy === `disc:${item.key}:ts` || phoneBusy === `ts:${item.usb_serial || `${item.host}:${item.connect_port}`}`}
                          onClick={() => item.kind === 'usb'
                            ? installTailscaleDirectly(item.usb_serial, item.host_node || '')
                            : connectDiscoveredPhone(item, { installTailscale: true })
                          }
                        >
                          自动安装 Tailscale
                        </ActionBtn>
                      </>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}

          {Array.isArray(phonesData?.tailscale_peers) && phonesData.tailscale_peers.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[10px] text-slate-400">Tailscale 节点:</span>
              {phonesData.tailscale_peers.slice(0, 8).map((peer) => (
                <button
                  key={peer.id || peer.ipv4}
                  type="button"
                  onClick={() => setPhoneForm((prev) => ({ ...prev, host: peer.ipv4, alias: prev.alias || peer.hostname || peer.display_name || '' }))}
                  className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[10px] transition ${
                    phoneForm.host === peer.ipv4
                      ? 'border-cyan-400/70 bg-cyan-500/20 text-cyan-100'
                      : peer.is_android
                      ? 'border-emerald-500/35 bg-emerald-950/20 text-emerald-200 hover:border-cyan-500/50'
                      : 'border-slate-700 bg-slate-900/70 text-slate-400 hover:text-slate-200'
                  }`}
                >
                  <span className={`h-1.5 w-1.5 rounded-full ${peer.online ? 'bg-emerald-400' : 'bg-slate-600'}`} />
                  <span>{peer.display_name || peer.hostname}</span>
                  <span className="font-mono text-slate-400">{peer.ipv4}</span>
                  {peer.os && <span className="text-slate-500">({peer.os})</span>}
                </button>
              ))}
            </div>
          )}

          <div className="grid grid-cols-1 gap-2 xl:grid-cols-2">
            <form onSubmit={handlePairPhone} className="flex flex-wrap items-center gap-1.5 rounded border border-slate-800 bg-[#070b15] px-2.5 py-2">
              <span className="text-[10px] font-medium text-amber-300 shrink-0">首次配对 (adb pair):</span>
              <input
                type="text"
                value={phoneForm.host}
                onChange={(e) => setPhoneForm((prev) => ({ ...prev, host: e.target.value }))}
                placeholder="Tailscale IP (100.x.x.x)"
                className="w-[132px] rounded border border-slate-700 bg-[#0e1422] px-2 py-1 font-mono text-[11px] text-slate-100 placeholder:text-slate-500 focus:border-cyan-400 focus:outline-none"
              />
              <input
                type="text"
                value={phoneForm.pairPort}
                onChange={(e) => setPhoneForm((prev) => ({ ...prev, pairPort: e.target.value }))}
                placeholder="配对端口"
                className="w-[84px] rounded border border-slate-700 bg-[#0e1422] px-2 py-1 font-mono text-[11px] text-slate-100 placeholder:text-slate-500 focus:border-cyan-400 focus:outline-none"
              />
              <input
                type="text"
                value={phoneForm.pairCode}
                onChange={(e) => setPhoneForm((prev) => ({ ...prev, pairCode: e.target.value }))}
                placeholder="6位配对码"
                className="w-[86px] rounded border border-slate-700 bg-[#0e1422] px-2 py-1 font-mono text-[11px] text-slate-100 placeholder:text-slate-500 focus:border-cyan-400 focus:outline-none"
              />
              <ActionBtn type="submit" size="xs" variant="warning" loading={phoneBusy === 'pair'}>
                1. 配对
              </ActionBtn>
            </form>

            <form onSubmit={handleConnectPhone} className="flex flex-wrap items-center gap-1.5 rounded border border-slate-800 bg-[#070b15] px-2.5 py-2">
              <span className="text-[10px] font-medium text-cyan-300 shrink-0">连接投屏 (adb connect):</span>
              <input
                type="text"
                value={phoneForm.connectPort}
                onChange={(e) => setPhoneForm((prev) => ({ ...prev, connectPort: e.target.value }))}
                placeholder="调试端口 (如 5555)"
                className="w-[110px] rounded border border-slate-700 bg-[#0e1422] px-2 py-1 font-mono text-[11px] text-slate-100 placeholder:text-slate-500 focus:border-cyan-400 focus:outline-none"
              />
              <input
                type="text"
                value={phoneForm.alias}
                onChange={(e) => setPhoneForm((prev) => ({ ...prev, alias: e.target.value }))}
                placeholder="备注名称 (可选)"
                className="min-w-[110px] flex-1 rounded border border-slate-700 bg-[#0e1422] px-2 py-1 text-[11px] text-slate-100 placeholder:text-slate-500 focus:border-cyan-400 focus:outline-none"
              />
              <label className="inline-flex cursor-pointer items-center gap-1 text-[10px] text-slate-400 select-none" title="连上后执行 adb tcpip 5555，锁定为固定端口直到手机重启">
                <input
                  type="checkbox"
                  checked={phoneForm.switchTcpip}
                  onChange={(e) => setPhoneForm((prev) => ({ ...prev, switchTcpip: e.target.checked }))}
                  className="h-3 w-3 accent-cyan-500"
                />
                固定5555
              </label>
              <ActionBtn type="submit" size="xs" variant="primary" loading={phoneBusy === 'connect'}>
                2. 连接并看屏
              </ActionBtn>
            </form>
          </div>

          {phoneNotice?.text && (
            <div className={`rounded border px-2.5 py-1.5 text-[11px] ${phoneNotice.ok ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-200' : 'border-rose-500/45 bg-rose-500/10 text-rose-200'}`}>
              {phoneNotice.text}
            </div>
          )}

          {Array.isArray(phonesData?.phones) && phonesData.phones.length > 0 && (
            <div className="space-y-1.5">
              {phonesData.phones.map((ph) => {
                const isViewing = target === ph.target;
                return (
                  <div
                    key={ph.id}
                    className={`flex flex-wrap items-center justify-between gap-2 rounded-lg border px-2.5 py-1.5 ${isViewing ? 'border-cyan-500/60 bg-cyan-950/20' : 'border-slate-800 bg-[#070b15]'}`}
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <Smartphone className={`h-3.5 w-3.5 ${ph.online ? 'text-cyan-400' : 'text-slate-500'}`} />
                      <span className="font-semibold text-slate-100">{ph.label}</span>
                      <span className="font-mono text-[10px] text-slate-400">{ph.serial}</span>
                      {ph.model && <span className="text-[10px] text-slate-400">{ph.model}{ph.android_version ? ` · Android ${ph.android_version}` : ''}</span>}
                      <span className={`rounded border px-1.5 py-0.2 text-[10px] ${ph.online ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200' : 'border-slate-700 bg-slate-900 text-slate-400'}`}>
                        {ph.online ? (ph.stream_backend === 'scrcpy' ? `scrcpy 实时${ph.fps > 0 ? ` · ${ph.fps}fps` : ''}` : 'ADB 在线') : ph.adb_state || '离线'}
                      </span>
                      {ph.tailscale?.conn_label && (
                        <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.2 text-[10px] text-slate-300">
                          {ph.tailscale.conn_label}
                        </span>
                      )}
                    </div>
                    <div className="flex flex-wrap items-center gap-1">
                      <ActionBtn size="xs" variant={isViewing ? 'success' : 'primary'} onClick={() => setTarget(ph.target)}>
                        <Smartphone className="h-3 w-3" /> {isViewing ? '当前观看中' : '切到真机画面'}
                      </ActionBtn>
                      <ActionBtn size="xs" loading={phoneBusy === `${ph.id}:reconnect`} onClick={() => runPhoneAction(ph, 'reconnect')}>
                        <RefreshCw className="h-3 w-3" /> 重连
                      </ActionBtn>
                      {ph.online && (
                        <>
                          {ph.port !== 5555 && (
                            <ActionBtn size="xs" loading={phoneBusy === `${ph.id}:tcpip`} onClick={() => runPhoneAction(ph, 'tcpip')}>
                              固化5555
                            </ActionBtn>
                          )}
                          <ActionBtn size="xs" loading={phoneBusy === `${ph.id}:reset_stream`} onClick={() => runPhoneAction(ph, 'reset_stream')} title="如与 DSH scrcpy-mcp 抢占编码器，可一键重建画面流">
                            <RotateCw className="h-3 w-3" /> 重建视频流
                          </ActionBtn>
                          <ActionBtn size="xs" loading={phoneBusy === `${ph.id}:screen_off`} onClick={() => runPhoneAction(ph, 'screen_off')}>
                            息屏控机
                          </ActionBtn>
                          <ActionBtn size="xs" loading={phoneBusy === `${ph.id}:screen_on`} onClick={() => runPhoneAction(ph, 'screen_on')}>
                            亮屏
                          </ActionBtn>
                          <ActionBtn
                            size="xs"
                            variant="success"
                            loading={phoneBusy === `${ph.id}:install_tailscale`}
                            onClick={() => runPhoneAction(ph, 'install_tailscale')}
                            title="自动通过 ADB 给手机推送安装官方 Tailscale APK 并拉起登录页"
                          >
                            装/打开 Tailscale
                          </ActionBtn>
                          {ph.is_usb && (
                            <ActionBtn
                              size="xs"
                              variant="warning"
                              loading={phoneBusy === `${ph.id}:enable_wireless`}
                              onClick={() => runPhoneAction(ph, 'enable_wireless')}
                              title="开启 5555 无线调试，之后可拔掉数据线"
                            >
                              转无线Wi-Fi
                            </ActionBtn>
                          )}
                        </>
                      )}
                      <ActionBtn size="xs" loading={phoneBusy === `${ph.id}:disconnect`} onClick={() => runPhoneAction(ph, 'disconnect')}>
                        断开
                      </ActionBtn>
                      <ActionBtn size="xs" variant="danger" loading={phoneBusy === `${ph.id}:remove`} onClick={() => runPhoneAction(ph, 'remove')}>
                        <Trash2 className="h-3 w-3" />
                      </ActionBtn>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>


            </div>
          )}

          {/* 2C: Cloud Host & Bot Virtual Desktops List */}
          {selectedPlugin === 'cloud-desktop' && (
            <div className="space-y-4">
              <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                <div className="flex flex-col justify-between gap-3 rounded-2xl border border-emerald-500/35 bg-[#0d1424] p-4">
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-3">
                      <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-emerald-500/40 bg-emerald-500/15 text-emerald-300">
                        <Monitor className="h-5 w-5" />
                      </div>
                      <div>
                        <div className="text-sm font-semibold text-slate-100">账号恢复桌面 (:98)</div>
                        <div className="text-[11px] text-slate-400">Chromium + Automa 自动登录与 2FA 接管桌面</div>
                      </div>
                    </div>
                    <span className="rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[10px] text-emerald-300">
                      {sessions.length} 会话 · {activeFlows.length} 任务
                    </span>
                  </div>
                  <div className="flex justify-end border-t border-slate-800/80 pt-3">
                    <button
                      type="button"
                      onClick={() => openDevice('cloud-desktop', 'recovery', '账号恢复桌面 (:98)', '自动登录与人工接管')}
                      className="inline-flex items-center gap-1 rounded-xl bg-cyan-500 px-3.5 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
                    >
                      进入远程桌面 →
                    </button>
                  </div>
                </div>

                <div className="flex flex-col justify-between gap-3 rounded-2xl border border-slate-800 bg-[#0d1424] p-4">
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-3">
                      <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-slate-700 bg-slate-800/80 text-slate-200">
                        <Monitor className="h-5 w-5" />
                      </div>
                      <div>
                        <div className="text-sm font-semibold text-slate-100">雷神物理桌面 (:0)</div>
                        <div className="text-[11px] text-slate-400">直接查看与操作雷神主机真实物理屏幕</div>
                      </div>
                    </div>
                  </div>
                  <div className="flex justify-end border-t border-slate-800/80 pt-3">
                    <button
                      type="button"
                      onClick={() => openDevice('cloud-desktop', 'display0', '雷神物理桌面 (:0)', '主机真实屏幕')}
                      className="inline-flex items-center gap-1 rounded-xl bg-cyan-500 px-3.5 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
                    >
                      进入物理桌面 →
                    </button>
                  </div>
                </div>
              </div>

              <BotDesktopMatrixCard
                isActive={isActive && isPluginListView}
                currentTarget={target}
                onSelectTarget={(t) => openDevice('cloud-desktop', t, t, 'Bot 虚拟桌面')}
                notify={notify}
              />

              {(activeFlows.length > 0 || sessions.length > 0) && (
                <div className="space-y-3 rounded-2xl border border-slate-800 bg-[#0e1422] p-4">
        {/* Active 5-step Auto-Login Flows & Human Takeover Banners */}
        {activeFlows.length > 0 && (
          <div className="space-y-2.5">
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
                        <AlertTriangle className="h-4 w-4 text-amber-300 shrink-0" />
                      ) : isVerified ? (
                        <CheckCircle2 className="h-4 w-4 text-emerald-300 shrink-0" />
                      ) : (
                        <Loader2 className="h-4 w-4 animate-spin text-cyan-300 shrink-0" />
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
                      {isVerified && onNavigatePool && (
                        <ActionBtn size="xs" variant="success" onClick={() => onNavigatePool(fl.pool)}>
                          <ArrowLeft className="h-3 w-3" /> 返回 {fl.pool}
                        </ActionBtn>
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
          </div>
        )}

        {/* Active Opened Account Sessions */}
        {sessions.length > 0 && (
          <div className="space-y-2">
            {sessions.map((sess) => {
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
                    {onNavigatePool && (
                      <ActionBtn size="xs" onClick={() => onNavigatePool(sess.pool)}>
                        <ArrowLeft className="h-3 w-3" /> 返回 {sess.pool}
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

                </div>
              )}
            </div>
          )}

      {/* Collapsible Finished / Errored Login History at Bottom */}
      {finishedFlows.length > 0 && (
        <div className="rounded-xl border border-slate-800/90 bg-[#0b101b]">
          <div
            role="button"
            tabIndex={0}
            onClick={() => setHistoryExpanded((v) => !v)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                setHistoryExpanded((v) => !v);
              }
            }}
            className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 text-xs cursor-pointer select-none hover:bg-slate-900/40 rounded-xl transition"
          >
            <div className="flex flex-wrap items-center gap-2">
              {historyExpanded ? (
                <ChevronUp className="h-3.5 w-3.5 text-slate-400 shrink-0" />
              ) : (
                <ChevronDown className="h-3.5 w-3.5 text-slate-400 shrink-0" />
              )}
              <span className="font-medium text-slate-200">
                已结束桌面任务记录 ({finishedFlows.length})
              </span>
              {finishedStats.ok > 0 && (
                <span className="rounded border border-emerald-500/45 bg-emerald-500/15 px-1.5 py-0.2 text-[10px] font-medium text-emerald-200">
                  成功 {finishedStats.ok}
                </span>
              )}
              {finishedStats.err > 0 && (
                <span className="rounded border border-rose-500/50 bg-rose-500/15 px-1.5 py-0.2 text-[10px] font-medium text-rose-200">
                  异常/失败 {finishedStats.err}
                </span>
              )}
              {finishedStats.other > 0 && (
                <span className="rounded border border-slate-700 bg-slate-800/80 px-1.5 py-0.2 text-[10px] text-slate-300">
                  已关闭/取消 {finishedStats.other}
                </span>
              )}
              <span className="text-[10.5px] text-slate-500">
                已完成或失败项自动移至此折叠区，保持上方桌面整洁
              </span>
            </div>
            <div className="flex items-center gap-2" onClick={(e) => e.stopPropagation()}>
              <ActionBtn
                size="xs"
                loading={clearingFinished}
                onClick={clearFinishedFlows}
                title="清空所有已结束的历史记录"
              >
                <Trash2 className="h-3 w-3" /> 清空记录
              </ActionBtn>
              <button
                type="button"
                onClick={() => setHistoryExpanded((v) => !v)}
                className="rounded border border-slate-700 bg-slate-900/70 px-2 py-0.5 text-[10.5px] text-slate-300 hover:text-white"
              >
                {historyExpanded ? '收起' : '展开查看'}
              </button>
            </div>
          </div>

          {historyExpanded && (
            <div className="border-t border-slate-800/80 px-4 py-3 space-y-2">
              {finishedFlows.map((fl) => {
                const badge = getFinishedBadge(fl);
                const showLogs = !!expandedLogIds[fl.flow_id];
                const detailText = fl.state === 'verified'
                  ? (fl.verify_detail || '已核验并写回账号池')
                  : (fl.error || fl.timed_out_banner || fl.human_banner || fl.verify_detail || (fl.teardown_reason ? `结束原因: ${fl.teardown_reason}` : ''));
                const doneTime = fmtFlowTime(fl.finished_at || fl.updated_at);
                return (
                  <div key={fl.flow_id} className={`rounded-lg border px-3 py-2 text-xs space-y-1.5 ${badge.cardCls}`}>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2 min-w-0">
                        {fl.state === 'verified' ? (
                          <CheckCircle2 className="h-3.5 w-3.5 text-emerald-300 shrink-0" />
                        ) : isErroredFlow(fl) ? (
                          <XCircle className="h-3.5 w-3.5 text-rose-300 shrink-0" />
                        ) : (
                          <AlertTriangle className="h-3.5 w-3.5 text-slate-400 shrink-0" />
                        )}
                        <span className="font-semibold text-slate-200">
                          {fl.platform_label || fl.platform} · {fl.pool}/{fl.account}
                        </span>
                        {fl.email && <span className="font-mono text-[10.5px] text-slate-400">{fl.email}</span>}
                        <span className={`rounded border px-1.5 py-0.2 text-[10px] font-medium ${badge.cls}`}>
                          {badge.label}
                        </span>
                        {fl.kaggle_username && (
                          <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.2 font-mono text-[10px] text-cyan-200">
                            @{fl.kaggle_username}{fl.api_token_ok ? ' · API 200' : ''}
                          </span>
                        )}
                        {doneTime && (
                          <span className="font-mono text-[10px] text-slate-500">{doneTime}</span>
                        )}
                      </div>
                      <div className="flex flex-wrap items-center gap-1">
                        {onNavigatePool && (
                          <ActionBtn size="xs" onClick={() => onNavigatePool(fl.pool)}>
                            <ArrowLeft className="h-3 w-3" /> 返回 {fl.pool}
                          </ActionBtn>
                        )}
                        {Array.isArray(fl.logs) && fl.logs.length > 0 && (
                          <button
                            type="button"
                            onClick={() => setExpandedLogIds((prev) => ({ ...prev, [fl.flow_id]: !prev[fl.flow_id] }))}
                            className="inline-flex items-center gap-0.5 rounded border border-slate-700 bg-slate-900/70 px-1.5 py-0.5 text-[10px] text-slate-300 hover:text-white"
                          >
                            {showLogs ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />} 日志
                          </button>
                        )}
                        <ActionBtn
                          size="xs"
                          loading={actionBusyId === `${fl.flow_id}:dismiss`}
                          onClick={() => runFlowAction(fl, 'dismiss')}
                          title="从列表中移除此记录"
                        >
                          <X className="h-3 w-3" /> 移除
                        </ActionBtn>
                      </div>
                    </div>
                    {detailText && (
                      <div className={`text-[11px] font-mono break-words ${fl.state === 'verified' ? 'text-emerald-200/90' : (isErroredFlow(fl) ? 'text-rose-200/90' : 'text-slate-400')}`}>
                        {detailText}
                      </div>
                    )}
                    {showLogs && Array.isArray(fl.logs) && fl.logs.length > 0 && (
                      <div className="max-h-32 overflow-y-auto rounded-lg border border-slate-800 bg-[#060911] p-2 font-mono text-[10px] text-slate-300 space-y-0.5">
                        {fl.logs.map((line, i) => (
                          <div key={i}>{line}</div>
                        ))}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}
        </div>
      )}

      {/* VIEW 3: Focused Single-Device Live Remote Stream (Maximum Screen Space!) */}
      {isViewerMode && (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2.5 border-b border-slate-800/90 pb-2.5">
            <div className="flex flex-wrap items-center gap-2 min-w-0">
              <button
                type="button"
                onClick={() => setActiveDevice(null)}
                className="inline-flex items-center gap-1.5 rounded-xl border border-slate-700/80 bg-[#0f1627] px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-cyan-500/50 hover:bg-slate-800/80"
              >
                <ArrowLeft className="h-3.5 w-3.5" />
                返回{activePluginMeta?.short_label || '设备'}列表
              </button>
              <button
                type="button"
                onClick={goRemoteHome}
                className="rounded-xl border border-slate-800 px-2.5 py-1.5 text-xs text-slate-400 hover:border-slate-700 hover:text-slate-200"
              >
                主页
              </button>
              <span className="truncate text-sm font-semibold text-slate-100">{activeDevice?.title || target}</span>
              <code className="rounded bg-slate-900 px-2 py-0.5 font-mono text-[10.5px] text-cyan-200">{target}</code>
            </div>
            <div className="flex items-center gap-2">
              {activeDevice?.pluginId === 'cloud-desktop' && (
                <ActionBtn size="xs" onClick={() => setQuickLaunchOpen((v) => !v)}>
                  <Zap className="h-3 w-3 text-cyan-300" /> 快速发起
                </ActionBtn>
              )}
              <ActionBtn size="xs" onClick={loadSessions}>
                <RefreshCw className="h-3 w-3" /> 刷新会话
              </ActionBtn>
            </div>
          </div>

          {activeDevice?.pluginId === 'virtual-phone' && target === 'emulator' && (
            <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-2">
        {/* Minimal Android (Redroid 13) Status & Controls */}
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800/80 bg-[#080d18] px-3 py-2 text-[11px]">
          <div className="flex flex-wrap items-center gap-2">
            <Smartphone className="h-3.5 w-3.5 text-amber-300 shrink-0" />
            <span className="font-medium text-slate-200">极简手机 (Redroid 13)</span>
            <span className={`rounded border px-1.5 py-0.5 ${androidStatus?.emulator_online ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-300' : 'border-slate-700 bg-slate-900 text-slate-400'}`}>
              {androidStatus?.emulator_online
                ? `在线 · ${androidStatus.anon_mb ? `${androidStatus.anon_mb}MB` : `${androidStatus.memory_mb || 0}MB`} 内存`
                : '已停机 (0MB 内存)'}
            </span>
            <span className={`rounded border px-1.5 py-0.5 ${androidStatus?.chrome_installed ? 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200' : 'border-slate-700 bg-slate-900 text-slate-400'}`}>
              手机Chrome: {androidStatus?.chrome_installed ? '已就绪' : (androidStatus?.emulator_online ? '待安装' : '停机待启')}
            </span>
            <span className={`rounded border px-1.5 py-0.5 ${androidStatus?.gms_installed && androidStatus?.gmail_installed ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200' : (androidStatus?.gms_installed ? 'border-amber-500/40 bg-amber-500/15 text-amber-200' : 'border-slate-700 bg-slate-900 text-slate-400')}`}>
              GMS+Gmail: {androidStatus?.gms_installed && androidStatus?.gmail_installed ? '已就绪' : (androidStatus?.gms_installed ? 'GMS就绪' : (androidStatus?.emulator_online ? '待安装' : '停机待启'))}
            </span>
            {(androidStatus?.active_chrome_session?.email || androidStatus?.active_chrome_session?.account) && (
              <span className="rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 font-mono text-[10px] text-amber-200">
                已固化手机态: {androidStatus.active_chrome_session.email || `${androidStatus.active_chrome_session.pool}/${androidStatus.active_chrome_session.account}`} (:{androidStatus.active_chrome_session.proxy_port || 7890})
              </span>
            )}
            {Array.isArray(androidStatus?.saved_chrome_sessions) && androidStatus.saved_chrome_sessions.length > 0 && (
              <div className="flex flex-wrap items-center gap-1">
                <span className="text-[10px] text-slate-400">切换已固化:</span>
                {androidStatus.saved_chrome_sessions.slice(0, 6).map((sv) => {
                  const isAct = androidStatus?.active_chrome_session?.key === sv.key;
                  const lbl = sv.email || (sv.pool ? `${sv.pool}/${sv.account}` : sv.account) || sv.key;
                  return (
                    <button
                      key={sv.key}
                      type="button"
                      disabled={Boolean(mobileBusy)}
                      onClick={() => restoreMobileSession(sv.key)}
                      title={`恢复固化账号 ${lbl} (${sv.cookie_count || 0} Cookie · :${sv.proxy_port || 7890})`}
                      className={`rounded border px-1.5 py-0.5 font-mono text-[10px] transition ${
                        isAct
                          ? 'border-emerald-400/70 bg-emerald-500/20 text-emerald-100'
                          : 'border-slate-700 bg-slate-900 text-slate-300 hover:border-amber-400/60 hover:text-amber-100'
                      }`}
                    >
                      {mobileBusy === `restore:${sv.key}` ? '切换中...' : lbl}
                    </button>
                  );
                })}
              </div>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            {!androidStatus?.emulator_online ? (
              <ActionBtn size="xs" variant="primary" loading={mobileBusy === 'launch'} onClick={launchMinimalPhone}>
                <Play className="h-3 w-3" /> 启动极简手机
              </ActionBtn>
            ) : (
              <>
                <ActionBtn size="xs" onClick={() => setTarget('emulator')}>
                  <Smartphone className="h-3 w-3" /> 切到手机画面
                </ActionBtn>
                <ActionBtn size="xs" variant="warning" loading={mobileBusy === 'capture'} onClick={captureMobileSession} title="采集当前手机 Chrome 里的登录 Cookie 与存储并永久固化保存">
                  <Save className="h-3 w-3" /> 固化当前手机
                </ActionBtn>
                <ActionBtn size="xs" variant="success" loading={mobileBusy === 'app:gmail'} onClick={() => launchAndroidApp('gmail')} title="在容器手机里打开官方 Gmail App">
                  <Globe className="h-3 w-3" /> 打开 Gmail
                </ActionBtn>
                <ActionBtn size="xs" variant="primary" loading={mobileBusy === 'app:add_google_account'} onClick={() => launchAndroidApp('add_google_account')} title="在容器手机里通过 GMS 登录 Google 系统账号（可接 Google Prompt 推送）">
                  <KeyRound className="h-3 w-3" /> 添加Google账号
                </ActionBtn>
                <ActionBtn size="xs" variant="danger" loading={mobileBusy === 'stop'} onClick={stopMinimalPhone} title="停机前自动刷盘固化 Chrome 数据并释放内存">
                  <Power className="h-3 w-3" /> 停机省内存
                </ActionBtn>
              </>
            )}
            <ActionBtn size="xs" onClick={loadAndroidStatus}>
              <RefreshCw className="h-3 w-3" />
            </ActionBtn>
          </div>
        </div>

            </div>
          )}

          {activeDevice?.pluginId === 'cloud-desktop' && (activeFlows.length > 0 || sessions.length > 0) && (
            <div className="space-y-2">
        {/* Active 5-step Auto-Login Flows & Human Takeover Banners */}
        {activeFlows.length > 0 && (
          <div className="space-y-2.5">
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
                        <AlertTriangle className="h-4 w-4 text-amber-300 shrink-0" />
                      ) : isVerified ? (
                        <CheckCircle2 className="h-4 w-4 text-emerald-300 shrink-0" />
                      ) : (
                        <Loader2 className="h-4 w-4 animate-spin text-cyan-300 shrink-0" />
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
                      {isVerified && onNavigatePool && (
                        <ActionBtn size="xs" variant="success" onClick={() => onNavigatePool(fl.pool)}>
                          <ArrowLeft className="h-3 w-3" /> 返回 {fl.pool}
                        </ActionBtn>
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
          </div>
        )}

        {/* Active Opened Account Sessions */}
        {sessions.length > 0 && (
          <div className="space-y-2">
            {sessions.map((sess) => {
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
                    {onNavigatePool && (
                      <ActionBtn size="xs" onClick={() => onNavigatePool(sess.pool)}>
                        <ArrowLeft className="h-3 w-3" /> 返回 {sess.pool}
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

            </div>
          )}

          <RemoteDesktopViewer
            active={isActive && isViewerMode}
            target={target}
            defaultPreset="fast"
            tall
            onTargetChange={(nextT) => {
              setTarget(nextT);
              setActiveDevice((prev) => prev ? { ...prev, target: nextT, title: nextT } : { pluginId: 'cloud-desktop', target: nextT, title: nextT });
            }}
          />
        </div>
      )}

      {/* VIEW S: Remote Device Plugin Store & Extensibility */}
      {isStoreView && (
        <div className="mx-auto max-w-6xl space-y-5">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800/90 pb-3.5">
            <div className="flex flex-wrap items-center gap-3">
              <button
                type="button"
                onClick={goRemoteHome}
                className="inline-flex items-center gap-1.5 rounded-xl border border-slate-700/80 bg-[#0f1627] px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-cyan-500/50 hover:bg-slate-800/80"
              >
                <ArrowLeft className="h-3.5 w-3.5" />
                返回远程桌面主页
              </button>
              <div>
                <h1 className="text-base font-semibold text-slate-100">远程设备插件管理与拓展</h1>
                <p className="text-[11px] text-slate-400">与账号池采用同一套 Ed25519 验签插件底座（卸载仅隐藏入口，容器与设备数据 100% 保留）</p>
              </div>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
            {effRemotePlugins.map((rp) => {
              const isVPhone = rp.id === 'virtual-phone';
              const isPPhone = rp.id === 'physical-phone';
              const IconComp = isVPhone ? Smartphone : isPPhone ? Wifi : Monitor;
              const sigOk = rp.signature_verification ? Boolean(rp.signature_verification.verified) : true;
              const busy = remoteStoreBusy === rp.id;
              return (
                <div key={rp.id} className="flex flex-col justify-between gap-4 rounded-2xl border border-slate-800 bg-[#0e1526] p-4">
                  <div className="space-y-2.5">
                    <div className="flex items-start justify-between gap-2">
                      <div className="flex items-center gap-3">
                        <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-cyan-500/35 bg-cyan-500/15 text-cyan-300">
                          <IconComp className="h-5 w-5" />
                        </div>
                        <div>
                          <div className="text-sm font-semibold text-slate-100">{rp.short_label || rp.name}</div>
                          <div className="font-mono text-[10.5px] text-slate-400">v{rp.version || '1.0.0'} · {rp.extensible_protocol || 'remote'}</div>
                        </div>
                      </div>
                      <span className="rounded-full border border-slate-700 bg-slate-900 px-2 py-0.5 text-[10px] text-slate-300">
                        {rp.pricing?.label || '官方免费'}
                      </span>
                    </div>
                    <p className="text-xs text-slate-400">{rp.description}</p>
                    <div className="inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] border-emerald-500/30 bg-emerald-500/10 text-emerald-300">
                      <ShieldCheck className="h-3 w-3" />
                      {sigOk ? 'Ed25519 官方验签通过' : '待验签'}
                    </div>
                  </div>
                  <div className="flex items-center gap-2 border-t border-slate-800/80 pt-3">
                    {rp.installed ? (
                      <>
                        <button
                          type="button"
                          onClick={() => onSelectPlugin?.(rp.id)}
                          className="flex-1 rounded-xl border border-cyan-500/40 bg-cyan-500/15 py-1.5 text-xs font-semibold text-cyan-100 hover:bg-cyan-500/25"
                        >
                          查看设备 →
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => toggleRemotePlugin(rp.id, false)}
                          className="rounded-xl border border-slate-700 px-3 py-1.5 text-xs text-slate-400 hover:border-rose-500/40 hover:text-rose-200 disabled:opacity-50"
                        >
                          {busy ? '处理中' : '卸载'}
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => toggleRemotePlugin(rp.id, true)}
                        className="w-full rounded-xl bg-cyan-500 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400 disabled:opacity-50"
                      >
                        {busy ? '安装中...' : '一键安装插件'}
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>

          <div className="rounded-2xl border border-dashed border-slate-800 bg-[#0b1120] p-4 space-y-2">
            <div className="text-xs font-semibold text-slate-200">后续可拓展的第三方远程设备插件方向（复用同一 `.agplugin` 市场与签名规范）</div>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4 text-[11px] text-slate-400">
              <div className="rounded-xl border border-slate-800 bg-[#0e1526] p-3"><strong className="text-slate-200">Windows RDP 池</strong><div className="mt-0.5">云端 Win 开发机 / 游戏本一键直连</div></div>
              <div className="rounded-xl border border-slate-800 bg-[#0e1526] p-3"><strong className="text-slate-200">macOS Screen Sharing</strong><div className="mt-0.5">Xcode / iOS 打包机 VNC 低延迟操控</div></div>
              <div className="rounded-xl border border-slate-800 bg-[#0e1526] p-3"><strong className="text-slate-200">Linux WebTerminal / GPU</strong><div className="mt-0.5">AutoDL / Kaggle / 内网训练机终端</div></div>
              <div className="rounded-xl border border-slate-800 bg-[#0e1526] p-3"><strong className="text-slate-200">云手机 SaaS 接入</strong><div className="mt-0.5">第三方商业云手机 API 聚合投屏</div></div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

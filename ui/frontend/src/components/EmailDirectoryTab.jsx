import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowUpDown,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  Copy,
  Edit3,
  ExternalLink,
  Eye,
  EyeOff,
  FolderOpen,
  Globe,
  Inbox,
  KeyRound,
  Layers,
  Lock,
  Mail,
  MailCheck,
  MailOpen,
  Monitor,
  Play,
  Plus,
  RefreshCw,
  Save,
  Search,
  Shield,
  ShieldCheck,
  Smartphone,
  Sparkles,
  Star,
  Terminal,
  Trash2,
} from 'lucide-react';
import { apiFetch, fmtTs, naturalCompare } from '../api';
import { batchExtractAllGoogleSmart, callCompanion, extractBrowserCookiesSmart } from '../localBridge';
import RemoteDesktopViewer from './RemoteDesktopViewer';
import RecoveryQueueBanner from './RecoveryQueueBanner';
import { ActionBtn, DrawerModal, StatusBadge } from './UiPrimitives';

const LS_EMAIL_FILTER_KEY = 'agui.email_directory.filters.v1';

const SEAL_LEVEL_META = {
  sealed: { label: '已永久固化', cls: 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200', icon: '🔒' },
  staged: { label: '待固化', cls: 'border-amber-500/45 bg-amber-500/15 text-amber-200', icon: '🟡' },
  unsealed: { label: '未固化', cls: 'border-slate-700 bg-slate-900/90 text-slate-400', icon: '⚪' },
};

const SEAL_POOL_TAGS = [
  ['gemini-web', 'Gemini'],
  ['google-web', 'Google AI'],
  ['chatgpt-web', 'ChatGPT'],
  ['deepseek-web', 'DeepSeek'],
  ['aistudio', 'AI Studio'],
  ['onemin', '1min.AI'],
  ['apinex', 'APInex'],
  ['zemith', 'Zemith'],
  ['parallax', 'Parallax'],
  ['overchat', 'Overchat'],
];

const GMAIL_STATUS_META = {
  logged_in: { label: 'Gmail 在线(保持)', cls: 'border-emerald-500/40 bg-emerald-500/12 text-emerald-200', dot: 'bg-emerald-400' },
  needs_refresh: { label: '已同步(待保活)', cls: 'border-cyan-500/40 bg-cyan-500/12 text-cyan-200', dot: 'bg-cyan-400' },
  seed_available: { label: '可同步池会话', cls: 'border-sky-500/40 bg-sky-500/12 text-sky-200', dot: 'bg-sky-400' },
  ready_auto_login: { label: '可账密自动登录', cls: 'border-amber-500/40 bg-amber-500/12 text-amber-200', dot: 'bg-amber-400' },
  needs_manual_login: { label: '需人工登录', cls: 'border-rose-500/40 bg-rose-500/12 text-rose-200', dot: 'bg-rose-400' },
  logged_out: { label: '会话已失效', cls: 'border-rose-500/40 bg-rose-500/12 text-rose-200', dot: 'bg-rose-400' },
  error: { label: '保活异常', cls: 'border-rose-500/40 bg-rose-500/12 text-rose-200', dot: 'bg-rose-400' },
};

const INBOX_FOLDERS = [
  { id: 'inbox', label: '收件箱', icon: Inbox },
  { id: 'all', label: '全部邮件', icon: FolderOpen },
  { id: 'sent', label: '已发送', icon: Mail },
  { id: 'starred', label: '星标', icon: Star },
  { id: 'spam', label: '垃圾箱', icon: Trash2 },
];

function fmtAgo(ts) {
  const n = Number(ts || 0);
  if (!n) return '-';
  const diff = Math.max(0, Math.floor(Date.now() / 1000) - n);
  if (diff < 60) return '刚刚';
  if (diff < 3600) return `${Math.floor(diff / 60)}分钟前`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}小时前`;
  return `${Math.floor(diff / 86400)}天前`;
}

const PROVIDER_BADGE = {
  gmail: 'border-emerald-500/35 bg-emerald-500/12 text-emerald-200',
  outlook: 'border-sky-500/35 bg-sky-500/12 text-sky-200',
  icloud: 'border-violet-500/35 bg-violet-500/12 text-violet-200',
  other: 'border-slate-700 bg-slate-800/80 text-slate-300',
};

const POOL_SHORT_LABEL = {
  antigravity: 'Antigravity',
  workbuddy: 'WorkBuddy',
  chatgpt: 'ChatGPT/Codex',
  claude: 'Claude',
  cursor: 'Cursor',
  'chatgpt-web': 'ChatGPT Web',
  'gemini-web': 'Gemini Web',
  'deepseek-web': 'DeepSeek Web',
  'google-web': 'Google AI Mode',
  aistudio: 'AI Studio',
  onemin: '1min.AI',
  apinex: 'APInex',
  zemith: 'Zemith',
  parallax: 'Parallax',
  overchat: 'Overchat',
};

const METHOD_BADGE = {
  ms_graph: 'border-sky-500/40 bg-sky-500/10 text-sky-300',
  imap: 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300',
  star_query: 'border-cyan-500/40 bg-cyan-500/10 text-cyan-300',
  outlook_web: 'border-indigo-500/40 bg-indigo-500/10 text-indigo-300',
  gmail_web: 'border-amber-500/40 bg-amber-500/10 text-amber-200',
};

function loadSavedFilters() {
  try {
    const raw = localStorage.getItem(LS_EMAIL_FILTER_KEY);
    return raw ? JSON.parse(raw) : {};
  } catch {
    return {};
  }
}

function fmtTotp(code) {
  const s = String(code || '').trim();
  if (!s) return '------';
  if (s.length === 6) return `${s.slice(0, 3)} ${s.slice(3)}`;
  return s;
}

function AutoScrollPre({ text, className }) {
  const preRef = useRef(null);
  useEffect(() => {
    if (preRef.current) {
      preRef.current.scrollTop = preRef.current.scrollHeight;
    }
  }, [text]);
  return (
    <pre ref={preRef} className={className}>
      {text}
    </pre>
  );
}

const ONBOARD_POOL_LABELS = {
  workbuddy: 'WorkBuddy',
  'gemini-web': 'Gemini Web',
  'google-web': 'Google AI Mode',
  'google-media': 'Colab / Flow / Kaggle',
  'chatgpt-web': 'ChatGPT Web',
  'deepseek-web': 'DeepSeek Web',
  chatgpt: 'Codex (ChatGPT CLI)',
  antigravity: 'Antigravity',
  aistudio: 'Google AI Studio (:8048)',
  onemin: '1min.AI 免费池 (:8048)',
  apinex: 'APInex 免费池 (:8048)',
  zemith: 'Zemith 免费池 (:8048)',
  parallax: 'Parallax 免费池 (:8048)',
  overchat: 'Overchat 免费池 (:8048)',
};

function PlatformOnboardSummaryBoard({
  title,
  subtitle,
  platformSummary = [],
  googleMediaSplit = null,
  onRetryPlatform,
  onOpenPool,
  onClose,
  compact = false,
}) {
  if (!Array.isArray(platformSummary) || platformSummary.length === 0) return null;
  const totalOk = platformSummary.reduce((acc, p) => acc + Number(p.ok_count || 0), 0);
  const totalFail = platformSummary.reduce((acc, p) => acc + Number(p.failed_count || 0), 0);
  const totalHuman = platformSummary.reduce((acc, p) => acc + Number(p.needs_human_count || 0), 0);
  return (
    <div className={`rounded-xl border border-cyan-500/35 bg-[#090e1a] ${compact ? 'p-2.5' : 'p-3.5'} space-y-2.5 text-[11px]`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <Layers className="h-3.5 w-3.5 text-cyan-300" />
          <span className="font-semibold text-slate-100">{title || '全平台导入成功 / 失败账号明细汇总'}</span>
          <span className="rounded bg-emerald-500/15 px-2 py-0.5 text-[10px] font-medium text-emerald-300 tabular-nums">
            成功 {totalOk}
          </span>
          <span className={`rounded px-2 py-0.5 text-[10px] font-medium tabular-nums ${totalFail > 0 ? 'bg-rose-500/15 text-rose-300' : 'bg-slate-800 text-slate-400'}`}>
            失败/待处理 {totalFail}
          </span>
          {totalHuman > 0 && (
            <span className="rounded bg-amber-500/15 px-2 py-0.5 text-[10px] font-medium text-amber-300 tabular-nums">
              需人工远程桌面 {totalHuman}
            </span>
          )}
          {subtitle && <span className="text-[10px] text-slate-400">{subtitle}</span>}
        </div>
        {onClose && (
          <button
            type="button"
            onClick={onClose}
            className="rounded px-2 py-0.5 text-[10px] text-slate-400 hover:bg-slate-800 hover:text-slate-100"
          >
            收起矩阵
          </button>
        )}
      </div>
      <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
        {platformSummary.map((ps) => {
          const okList = Array.isArray(ps.ok_accounts) ? ps.ok_accounts : [];
          const failList = Array.isArray(ps.failed_accounts) ? ps.failed_accounts : [];
          const poolId = ps.pool;
          const poolLabel = ONBOARD_POOL_LABELS[poolId] || poolId;
          const failEmails = failList.filter((f) => !f.provider_banned && f.email).map((f) => f.email);
          return (
            <div key={poolId} className="rounded-lg border border-slate-800/90 bg-[#0d1322] p-2.5 space-y-1.5">
              <div className="flex flex-wrap items-center justify-between gap-1.5">
                <div className="flex items-center gap-1.5">
                  <span className="font-semibold text-slate-100">{poolLabel}</span>
                  <span className="font-mono text-[10px] text-slate-500">({poolId})</span>
                  <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-300 tabular-nums">
                    成功 {ps.ok_count || 0}
                  </span>
                  <span className={`rounded px-1.5 py-0.5 text-[10px] tabular-nums ${(ps.failed_count || 0) > 0 ? 'bg-rose-500/15 text-rose-300' : 'bg-slate-800/80 text-slate-500'}`}>
                    失败 {ps.failed_count || 0}
                  </span>
                  {poolId === 'google-media' && googleMediaSplit?.colab && googleMediaSplit?.kaggle && (
                    <>
                      <span className="rounded border border-sky-500/35 bg-sky-500/10 px-1.5 py-0.5 text-[10px] text-sky-200 tabular-nums">
                        Colab: 成{googleMediaSplit.colab.ok_count}/待{googleMediaSplit.colab.failed_count}
                      </span>
                      <span className="rounded border border-amber-500/35 bg-amber-500/10 px-1.5 py-0.5 text-[10px] text-amber-200 tabular-nums">
                        Kaggle: GPU{googleMediaSplit.kaggle.ok_count}/待{googleMediaSplit.kaggle.failed_count}
                      </span>
                    </>
                  )}
                </div>
                <div className="flex items-center gap-1">
                  {failEmails.length > 0 && onRetryPlatform && (
                    <ActionBtn
                      size="xs"
                      variant="primary"
                      onClick={() => onRetryPlatform(poolId, failEmails)}
                      title="仅对该平台的失败账号发起带 :98 远程桌面接管的导入重试"
                    >
                      <Monitor className="h-3 w-3" /> 远程桌面补登失败 ({failEmails.length})
                    </ActionBtn>
                  )}
                  {onOpenPool && (
                    <button
                      type="button"
                      onClick={() => onOpenPool(poolId)}
                      className="rounded border border-slate-700/80 px-1.5 py-0.5 text-[10px] text-slate-300 hover:border-cyan-500/50 hover:text-cyan-200"
                    >
                      进池查看
                    </button>
                  )}
                </div>
              </div>
              {okList.length > 0 && (
                <details open={failList.length === 0 && okList.length <= 8}>
                  <summary className="cursor-pointer text-[10px] text-emerald-300/90 select-none">
                    成功账号 ({okList.length})：{okList.slice(0, 3).map((a) => (a.slot ? `${a.email} [${a.slot}]` : a.email)).join('、')}{okList.length > 3 ? ` 等` : ''}
                  </summary>
                  <div className="mt-1 flex flex-wrap gap-1 max-h-28 overflow-auto pr-1">
                    {okList.map((a) => (
                      <span
                        key={`ok-${poolId}-${a.email}-${a.slot}`}
                        title={a.detail || '已登录并持久化'}
                        className="inline-flex items-center gap-1 rounded border border-emerald-500/30 bg-emerald-950/25 px-1.5 py-0.5 font-mono text-[10px] text-emerald-200"
                      >
                        <span>{a.email}</span>
                        {a.slot && <span className="text-emerald-400/80">({a.slot})</span>}
                      </span>
                    ))}
                  </div>
                </details>
              )}
              {failList.length > 0 && (
                <details open>
                  <summary className="cursor-pointer text-[10px] text-rose-300 select-none">
                    失败 / 待人工验证账号 ({failList.length})
                  </summary>
                  <div className="mt-1 space-y-1 max-h-36 overflow-auto pr-1">
                    {failList.map((f) => (
                      <div
                        key={`fail-${poolId}-${f.email}-${f.slot}`}
                        className={`flex flex-wrap items-center justify-between gap-1 rounded border px-1.5 py-1 text-[10px] ${
                          f.needs_human
                            ? 'border-amber-500/35 bg-amber-950/20 text-amber-100'
                            : 'border-rose-500/30 bg-rose-950/20 text-rose-100'
                        }`}
                      >
                        <div className="min-w-0 flex-1 break-all">
                          <span className="font-mono font-medium">{f.email}</span>
                          {f.slot && <span className="ml-1 font-mono text-slate-400">({f.slot})</span>}
                          <span className={`ml-1.5 rounded px-1 py-0.2 font-mono ${f.needs_human ? 'bg-amber-500/20 text-amber-200' : 'bg-rose-500/20 text-rose-200'}`}>
                            {f.state}
                          </span>
                          {f.detail && (
                            <div className="mt-0.5 text-[10px] text-slate-300/85 line-clamp-2 break-words">{f.detail}</div>
                          )}
                        </div>
                        {!f.provider_banned && f.email && onRetryPlatform && (
                          <button
                            type="button"
                            onClick={() => onRetryPlatform(poolId, [f.email])}
                            className="shrink-0 rounded border border-cyan-500/45 bg-cyan-500/15 px-1.5 py-0.5 text-[10px] text-cyan-200 hover:bg-cyan-500/25"
                            title="单账号重试并在遇到验证时直接展开远程桌面"
                          >
                            远程桌面登录
                          </button>
                        )}
                      </div>
                    ))}
                  </div>
                </details>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

export default function EmailDirectoryTab({ isActive = true, onSwitchPool, onOpenRemoteDesktop, onRefreshOverview, notify }) {
  const [openingDesktopEmail, setOpeningDesktopEmail] = useState('');
  const initFilters = useMemo(() => loadSavedFilters(), []);
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);

  const [scopeFilter, setScopeFilter] = useState(initFilters.scopeFilter || 'pooled');
  const [providerFilter, setProviderFilter] = useState(initFilters.providerFilter || 'all');
  const [capFilter, setCapFilter] = useState(initFilters.capFilter || 'all');
  const [search, setSearch] = useState(initFilters.search || '');
  const [sortBy, setSortBy] = useState(initFilters.sortBy || 'default');
  const [nowSec, setNowSec] = useState(() => Math.floor(Date.now() / 1000));
  const [copiedId, setCopiedId] = useState('');

  // Slide-over drawer state for full email details, reveal, edit & live verification code reader
  const [drawer, setDrawer] = useState({
    open: false,
    email: '',
    loading: false,
    detail: null,
    error: '',
    section: 'overview', // 'overview' | 'edit' | 'otp'
  });

  // Revealed secrets (auto-hide after 60s)
  const [revealState, setRevealState] = useState({
    loading: false,
    secrets: null,
    leftSec: 0,
    error: '',
  });

  // Inline credential/IMAP editor
  const [editForm, setEditForm] = useState({
    raw_email: '',
    password: '',
    email_password: '',
    cursor_password: '',
    totp_secret: '',
    app_password: '',
    imap_host: '',
    imap_port: '993',
    recovery_email: '',
    recovery_sms: '',
    note: '',
    saving: false,
  });

  // Live email verification code fetcher
  const [mailFetch, setMailFetch] = useState({
    method: 'auto',
    keyword: '',
    starting: false,
    job: null,
    error: '',
  });

  // Batch Gmail keepalive + profile sync controller
  const [gmailBatch, setGmailBatch] = useState({
    running: false,
    job: null,
    error: '',
    syncing: false,
    savingCfg: false,
    batchHarvesting: false,
    sealingAll: false,
    sealingEmail: '',
  });
  const [showMoreGmailTools, setShowMoreGmailTools] = useState(false);
  const [onboardMatrix, setOnboardMatrix] = useState({ open: false, loading: false, data: null });

  const loadOnboardMatrix = useCallback(async ({ openPanel = false, silent = false } = {}) => {
    if (!silent) setOnboardMatrix((p) => ({ ...p, loading: true, ...(openPanel ? { open: true } : {}) }));
    try {
      const res = await apiFetch('/api/emails/gmail/onboard-status');
      if (res?.ok) {
        setOnboardMatrix((p) => ({ open: openPanel ? true : p.open, loading: false, data: res }));
      } else {
        setOnboardMatrix((p) => ({ ...p, loading: false }));
      }
    } catch (err) {
      setOnboardMatrix((p) => ({ ...p, loading: false }));
      if (!silent) notify(`加载全平台入池汇总失败: ${err.message}`, 'error');
    }
  }, [notify]);
  const [quickSealModal, setQuickSealModal] = useState({
    open: false,
    email: '',
    password: '',
    totpSecret: '',
    recoveryEmail: '',
    batchText: '',
  });
  const [addEmailModal, setAddEmailModal] = useState({
    open: false,
    email: '',
    password: '',
    email_password: '',
    cursor_password: '',
    totp_secret: '',
    app_password: '',
    imap_host: '',
    imap_port: '993',
    recovery_email: '',
    recovery_sms: '',
    note: '',
    batchText: '',
    saving: false,
  });
  const [sealJobs, setSealJobs] = useState([]);
  const [dropInv, setDropInv] = useState({ open: true, loading: false, data: null });
  const loadDropInvestigations = useCallback(async () => {
    setDropInv((p) => ({ ...p, loading: true }));
    try {
      const res = await apiFetch('/api/emails/steward/investigations');
      if (res?.ok) {
        setDropInv((p) => ({ ...p, loading: false, data: res }));
        return;
      }
    } catch {}
    setDropInv((p) => ({ ...p, loading: false }));
  }, []);

  useEffect(() => {
    const applyJump = (cap) => {
      if (!cap) return;
      setScopeFilter('all');
      setProviderFilter('gmail');
      if (cap === 'gmail_dropped_investigate') {
        setCapFilter('gmail_dropped_7d');
        setDropInv((p) => ({ ...p, open: true }));
        loadDropInvestigations();
      } else {
        setCapFilter(cap);
      }
    };
    try {
      const pending = window.sessionStorage.getItem('agui_email_cap_jump');
      if (pending) {
        window.sessionStorage.removeItem('agui_email_cap_jump');
        applyJump(pending);
      }
    } catch {}
    const onJump = (ev) => applyJump(ev?.detail);
    window.addEventListener('agui-email-cap-jump', onJump);
    return () => window.removeEventListener('agui-email-cap-jump', onJump);
  }, [loadDropInvestigations]);

  const dropped7dCountSignal = Number(data?.summary?.gmail_keepalive?.dropped_7d_count || 0);
  useEffect(() => {
    if (isActive) {
      loadDropInvestigations();
    }
  }, [isActive, dropped7dCountSignal, loadDropInvestigations]);
  const sealPanelRef = useRef(null);
  const sealHandoffNotifiedRef = useRef("");
  const upsertSealJob = useCallback((jobObj) => {
    if (!jobObj?.job_id) return;
    setSealJobs((prev) => {
      const idx = prev.findIndex((x) => x.job_id === jobObj.job_id);
      if (idx >= 0) {
        const next = [...prev];
        next[idx] = jobObj;
        return next;
      }
      return [jobObj, ...prev].slice(0, 12);
    });
  }, []);
  const runningSealEmails = useMemo(() => {
    const out = new Set();
    sealJobs.forEach((sj) => {
      if (sj?.status === 'running') {
        if (sj.handoff_email) out.add(sj.handoff_email);
        if (Array.isArray(sj._target_emails)) sj._target_emails.forEach((e) => out.add(e));
      }
    });
    return out;
  }, [sealJobs]);

  // Full Webmail inbox + email body reader inside drawer
  const [inbox, setInbox] = useState({
    folder: 'inbox',
    keyword: '',
    loading: false,
    job: null,
    messages: [],
    codes: [],
    unreadCount: null,
    usedMethod: '',
    fetchedAt: 0,
    error: '',
    selectedId: '',
    selectedMessage: null,
    loadingMessage: false,
  });

  // Single Gmail session keepalive & local/desktop interactive login recovery
  const [gmailRecovery, setGmailRecovery] = useState({
    keepaliveBusy: false,
    localBusy: false,
    localPopupJob: null,
    deskBusy: false,
    deskJob: null,
    showDesktop: false,
    desktopTarget: 'display0',
    error: '',
  });

  const [acctOps, setAcctOps] = useState({
    busy: false,
    job: null,
    newPassword: '',
    newRecoveryEmail: '',
    currentTotpInput: '',
    liveCodeInput: '',
    sendingInput: false,
    showInlineDesktop: false,
    rotate2fa: false,
    error: '',
  });

  const lastBoundaryRefreshRef = useRef(0);
  const drawerEmailRef = useRef('');
  const localPopupImportingRef = useRef('');
  const dirInFlightRef = useRef(null);
  const totpInFlightRef = useRef(false);
  const dataRef = useRef(null);
  const silentFailCountRef = useRef(0);
  drawerEmailRef.current = drawer.open ? drawer.email : '';
  dataRef.current = data;

  useEffect(() => {
    try {
      localStorage.setItem(
        LS_EMAIL_FILTER_KEY,
        JSON.stringify({ scopeFilter, providerFilter, capFilter, search, sortBy })
      );
    } catch {}
  }, [scopeFilter, providerFilter, capFilter, search, sortBy]);

  const loadDirectory = useCallback(async ({ silent = false } = {}) => {
    if (silent && dirInFlightRef.current) {
      return dirInFlightRef.current;
    }
    if (silent) setRefreshing(true);
    else setLoading(true);
    const run = (async () => {
      try {
        let res = null;
        let lastErr = null;
        for (let attempt = 0; attempt < 3; attempt++) {
          try {
            res = await apiFetch('/api/emails?scope=all', { timeoutMs: 25000 });
            lastErr = null;
            break;
          } catch (err) {
            lastErr = err;
            const msg = String(err?.message || '');
            const isTransient = err?.name === 'TypeError' || /NetworkError|Failed to fetch|Load failed|fetch|请求超时/i.test(msg);
            if (!isTransient || attempt >= 2) throw err;
            await new Promise((r) => setTimeout(r, attempt === 0 ? 800 : 1600));
          }
        }
        if (lastErr) throw lastErr;
        silentFailCountRef.current = 0;
        setData(res);
        setNowSec(Math.floor(Date.now() / 1000));
        // Sync open drawer metadata silently if open
        const curEm = drawerEmailRef.current;
        if (curEm && Array.isArray(res?.emails)) {
          const updatedRow = res.emails.find((r) => r.canonical_email === curEm);
          if (updatedRow) {
            setDrawer((prev) => (prev.open && prev.email === curEm ? { ...prev, detail: updatedRow } : prev));
          }
        }
      } catch (err) {
        silentFailCountRef.current += 1;
        const hasCachedData = Boolean(dataRef.current?.emails?.length);
        if (!silent || !hasCachedData || silentFailCountRef.current >= 2) {
          notify(`加载邮箱分类总账失败: ${err.message}`, 'error');
        }
      } finally {
        setLoading(false);
        setRefreshing(false);
        dirInFlightRef.current = null;
      }
    })();
    dirInFlightRef.current = run;
    return run;
  }, [notify]);

  const refreshTotps = useCallback(async () => {
    if (totpInFlightRef.current) return;
    totpInFlightRef.current = true;
    try {
      const res = await apiFetch('/api/emails/totp', { timeoutMs: 8000 });
      const tmap = res?.totps;
      if (!tmap || typeof tmap !== 'object') return;
      setData((prev) => {
        if (!prev || !Array.isArray(prev.emails)) return prev;
        let changed = false;
        const nextEmails = prev.emails.map((row) => {
          const upd = tmap[row.canonical_email];
          if (!upd) return row;
          if (
            row.totp?.code === upd.totp?.code
            && row.totp?.generated_at === upd.totp?.generated_at
            && row.totp_old?.code === upd.totp_old?.code
          ) {
            return row;
          }
          changed = true;
          return {
            ...row,
            has_totp: Boolean(upd.has_totp),
            totp: upd.totp,
            has_totp_old: Boolean(upd.has_totp_old),
            totp_old: upd.totp_old,
          };
        });
        return changed ? { ...prev, emails: nextEmails } : prev;
      });
      setNowSec(Math.floor(Date.now() / 1000));
      const curEm = drawerEmailRef.current;
      if (curEm && tmap[curEm]) {
        const upd = tmap[curEm];
        setDrawer((prev) => (
          prev.open && prev.email === curEm && prev.detail
            ? {
                ...prev,
                detail: {
                  ...prev.detail,
                  has_totp: Boolean(upd.has_totp),
                  totp: upd.totp,
                  has_totp_old: Boolean(upd.has_totp_old),
                  totp_old: upd.totp_old,
                },
              }
            : prev
        ));
      }
    } catch (err) {
      if (/404|Not found/i.test(String(err?.message || ''))) {
        loadDirectory({ silent: true });
      }
    } finally {
      totpInFlightRef.current = false;
    }
  }, [loadDirectory]);

  useEffect(() => {
    loadDirectory();
  }, [loadDirectory]);

  useEffect(() => {
    const jobId = acctOps.job?.job_id;
    const st = acctOps.job?.status;
    if (!jobId || (st !== 'running' && st !== 'waiting_input')) return undefined;
    const t = setInterval(async () => {
      try {
        const res = await apiFetch(`/api/emails/gmail/account-ops/${encodeURIComponent(jobId)}`);
        setAcctOps((p) => ({
          ...p,
          job: res,
          busy: res.status === 'running' || res.status === 'waiting_input',
          showInlineDesktop: (res.status === 'running' || res.status === 'waiting_input') ? p.showInlineDesktop : false,
          error: res.error || '',
        }));
        if (res.status === 'succeeded') {
          const ch = (res.changed_fields || []).join(', ') || '身份已核验';
          notify(`Google 远程修改并回读同步完成 (${ch})`, 'success');
          setAcctOps((p) => ({ ...p, currentTotpInput: '', liveCodeInput: '', showInlineDesktop: false }));
          const nextRow = res.detail?.email || res.detail;
          if (nextRow) {
            setDrawer((p) => (p.open && p.email === res.email ? { ...p, detail: nextRow } : p));
            populateEditForm(nextRow);
          }
          await loadDirectory({ silent: true });
        } else if (res.status === 'needs_manual' || res.status === 'failed') {
          const nextRow = res.detail?.email || res.detail;
          if (nextRow) {
            setDrawer((p) => (p.open && p.email === res.email ? { ...p, detail: nextRow } : p));
            populateEditForm(nextRow);
          }
          notify(res.error || 'Google 账号实操未完成', 'warning');
          await loadDirectory({ silent: true });
        }
      } catch (err) {
        setAcctOps((p) => ({ ...p, busy: false, error: err.message }));
      }
    }, 1500);
    return () => clearInterval(t);
  }, [acctOps.job?.job_id, acctOps.job?.status, loadDirectory, notify]);

  // Global 1s clock ONLY runs while 按邮箱分类 tab is actively visible
  useEffect(() => {
    if (!isActive) return undefined;
    const timer = setInterval(() => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
      const cur = Math.floor(Date.now() / 1000);
      setNowSec(cur);
      setRevealState((prev) => {
        if (!prev.secrets || prev.leftSec <= 0) return prev;
        if (prev.leftSec <= 1) return { loading: false, secrets: null, leftSec: 0, error: '' };
        return { ...prev, leftSec: prev.leftSec - 1 };
      });
    }, 1000);
    return () => clearInterval(timer);
  }, [isActive]);

  // Re-fetch backend 2FA codes cleanly once every 30s period boundary passes ONLY when tab visible
  useEffect(() => {
    if (!isActive) return;
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
    const emails = data?.emails || [];
    if (!emails.length) return;
    const anyExpired = emails.some((r) => {
      if (!r.has_totp || !r.totp?.available) return false;
      const genAt = Number(r.totp.generated_at || 0);
      const rem = Number(r.totp.remaining_sec || 0);
      if (!genAt) return false;
      return rem - (nowSec - genAt) <= 0;
    });
    if (anyExpired && nowSec - lastBoundaryRefreshRef.current >= 10) {
      lastBoundaryRefreshRef.current = nowSec;
      refreshTotps();
    }
  }, [isActive, nowSec, data, refreshTotps]);

  // Poll live mail verification code job
  useEffect(() => {
    const jobId = mailFetch.job?.job_id;
    const st = mailFetch.job?.status;
    if (!jobId || st !== 'running') return undefined;
    let cancelled = false;
    const timer = setInterval(async () => {
      try {
        const res = await apiFetch(`/api/emails/fetch-code/${encodeURIComponent(jobId)}`);
        if (cancelled) return;
        const j = res?.job;
        if (j) {
          setMailFetch((prev) => (prev.job?.job_id === jobId ? { ...prev, job: j } : prev));
          if (j.status !== 'running') {
            clearInterval(timer);
            if (j.status === 'done') {
              if (j.latest_code) {
                notify(`已获取到验证码 ${j.latest_code} (${j.used_method || j.method})`, 'success');
              } else {
                notify(`已读取 ${(j.messages || []).length} 封邮件摘要`, 'info');
              }
              loadDirectory({ silent: true });
            } else if (j.status === 'error') {
              notify(`读取邮箱失败: ${j.error}`, 'error');
            }
          }
        }
      } catch {
        // retry on next tick
      }
    }, 1000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [mailFetch.job?.job_id, mailFetch.job?.status, loadDirectory, notify]);

  // Poll batch Gmail keepalive job
  useEffect(() => {
    const jobId = gmailBatch.job?.job_id;
    const st = gmailBatch.job?.status;
    if (!jobId || st !== 'running') return undefined;
    let cancelled = false;
    const timer = setInterval(async () => {
      try {
        const res = await apiFetch(`/api/emails/gmail/keepalive/${encodeURIComponent(jobId)}`);
        if (cancelled) return;
        const j = res?.job;
        if (j) {
          setGmailBatch((prev) => (prev.job?.job_id === jobId ? { ...prev, job: j, running: j.status === 'running' } : prev));
          if (j.status !== 'running') {
            clearInterval(timer);
            notify(
              j.status === 'done'
                ? `Gmail 保活完成：在线 ${j.logged_in_count}/${j.total}，需人工 ${j.needs_manual_count}`
                : `Gmail 批量保活失败: ${j.error || 'unknown'}`,
              j.status === 'done' ? (j.error_count > 0 || j.needs_manual_count > 0 ? 'warning' : 'success') : 'error'
            );
            loadDirectory({ silent: true });
          }
        }
      } catch {
        // retry on next tick
      }
    }, 1200);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [gmailBatch.job?.job_id, gmailBatch.job?.status, loadDirectory, notify]);

  // Poll Webmail full inbox fetch job
  useEffect(() => {
    const jobId = inbox.job?.job_id;
    const st = inbox.job?.status;
    if (!jobId || st !== 'running') return undefined;
    let cancelled = false;
    const timer = setInterval(async () => {
      try {
        const res = await apiFetch(`/api/emails/inbox/fetch/${encodeURIComponent(jobId)}`);
        if (cancelled) return;
        const j = res?.job;
        if (j) {
          if (j.status === 'done') {
            clearInterval(timer);
            const msgs = j.messages || [];
            setInbox((prev) => {
              if (prev.job?.job_id !== jobId) return prev;
              const keepSel = prev.selectedId && msgs.find((m) => m.id === prev.selectedId);
              return {
                ...prev,
                loading: false,
                job: j,
                messages: msgs,
                codes: j.codes || [],
                unreadCount: j.unread_count ?? prev.unreadCount,
                usedMethod: j.used_method || prev.usedMethod,
                fetchedAt: j.finished_at || Math.floor(Date.now() / 1000),
                error: '',
                selectedId: keepSel ? keepSel.id : (msgs[0]?.id || ''),
                selectedMessage: keepSel || (msgs[0] || null),
              };
            });
            notify(`已加载 ${msgs.length} 封邮件 (${j.used_method || j.folder})`, 'success');
            loadDirectory({ silent: true });
          } else if (j.status === 'error') {
            clearInterval(timer);
            setInbox((prev) => (prev.job?.job_id === jobId ? { ...prev, loading: false, job: j, error: j.error || '打开邮箱失败' } : prev));
            notify(`打开邮箱失败: ${j.error}`, 'error');
          } else {
            setInbox((prev) => (prev.job?.job_id === jobId ? { ...prev, job: j } : prev));
          }
        }
      } catch {
        // retry
      }
    }, 1000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [inbox.job?.job_id, inbox.job?.status, loadDirectory, notify]);

  // Poll server desktop interactive Gmail login (:0 / :98)
  useEffect(() => {
    const jobId = gmailRecovery.deskJob?.job_id;
    const st = gmailRecovery.deskJob?.status;
    if (!jobId || st !== 'waiting_login') return undefined;
    let cancelled = false;
    const timer = setInterval(async () => {
      try {
        const res = await apiFetch(`/api/emails/gmail/interactive-login/${encodeURIComponent(jobId)}`);
        if (cancelled) return;
        const j = res?.job;
        if (j) {
          setGmailRecovery((prev) => (prev.deskJob?.job_id === jobId ? { ...prev, deskJob: j } : prev));
          if (j.status !== 'waiting_login') {
            clearInterval(timer);
            if (j.status === 'succeeded') {
              notify(`✅ ${j.email} 已在服务端桌面登录 Gmail 并保存持久化会话`, 'success');
              setGmailRecovery((prev) => ({ ...prev, showDesktop: false }));
              await loadDirectory({ silent: true });
              if (drawerEmailRef.current === j.email) {
                const det = await apiFetch(`/api/emails/detail?email=${encodeURIComponent(j.email)}`).catch(() => null);
                if (det?.email) setDrawer((p) => (p.open && p.email === j.email ? { ...p, detail: det.email } : p));
                fetchInboxMessages(j.email, inbox.folder, inbox.keyword);
              }
            } else if (j.error) {
              notify(`桌面登录结束: ${j.error}`, 'warning');
            }
          }
        }
      } catch {
        // retry
      }
    }, 1500);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [gmailRecovery.deskJob?.job_id, gmailRecovery.deskJob?.status, loadDirectory, notify, inbox.folder, inbox.keyword]);

  // Poll ALL concurrent async Gmail seal / ThinkBook batch capture jobs
  const runningSealSig = sealJobs.filter((j) => j?.status === 'running').map((j) => j.job_id).join(',');
  useEffect(() => {
    if (!runningSealSig) return undefined;
    let cancelled = false;
    const pollAllSeals = async () => {
      const runningList = sealJobs.filter((j) => j?.status === 'running');
      if (!runningList.length) return;
      const settled = await Promise.all(
        runningList.map(async (orig) => {
          try {
            const ep = orig.mode === 'account_steward'
              ? `/api/emails/steward/status/${encodeURIComponent(orig.job_id)}`
              : orig.mode === 'platform_onboard'
              ? `/api/emails/gmail/onboard-platforms/${encodeURIComponent(orig.job_id)}`
              : `/api/emails/gmail/seal-job/${encodeURIComponent(orig.job_id)}`;
            return { orig, res: await apiFetch(ep), err: null };
          } catch (err) {
            return { orig, res: null, err };
          }
        })
      );
      if (cancelled) return;
      let anyDone = false;
      for (const entry of settled) {
        const { orig, res, err } = entry;
        if (err) {
          if (err?.status === 404) {
            const lostMsg = '后台服务已重启，该固化任务及 :98 窗口已重置，请重新发起';
            upsertSealJob({
              ...orig,
              status: 'error',
              handoff_required: false,
              handoff_phase: 'done',
              error: lostMsg,
              logs: [...(orig.logs || []), `⚠️ ${lostMsg}`],
            });
            anyDone = true;
            notify(`⚠️ ${lostMsg}`, 'warning');
          }
          continue;
        }
        if (!res?.job) continue;
        const j = { ...res.job, _target_emails: orig._target_emails };
        upsertSealJob(j);
        if (j.status === 'running' && j.handoff_phase === 'queued') {
          sealHandoffNotifiedRef.current = '';
        }
        if (j.status === 'running' && j.handoff_required && (j.handoff_phase || 'waiting_human') === 'waiting_human') {
          const hk = `${j.job_id}:${j.handoff_reason}`;
          if (sealHandoffNotifiedRef.current !== hk) {
            sealHandoffNotifiedRef.current = hk;
            setTimeout(() => {
              const el = document.getElementById(`seal-job-${j.job_id}`) || sealPanelRef.current;
              el?.scrollIntoView({ behavior: 'smooth', block: 'center' });
            }, 80);
            notify(`👇 ${j.handoff_email || '账号'} 需要最后一步确认：${j.handoff_reason || '请在下方画面点击或输入'}`, 'warning');
          }
        }
        if (j.status !== 'running') {
          anyDone = true;
          if (j.status === 'done') {
            if (j.mode === 'account_steward') {
              const r = j.result || {};
              const healExtra = (Number(r.auto_recovered || 0) > 0 || Number(r.auto_supplemented || 0) > 0)
                ? `，自动自愈找回 ${r.auto_recovered || 0}，备用号自动替补 ${r.auto_supplemented || 0}`
                : '';
              notify(
                `✅ 账号管家巡检完成：ThinkBook导入 ${r.harvest_imported ?? 0}，本机Chrome导入 ${r.harvest_local_imported ?? 0}，HTTP秒固化 ${r.http_promoted ?? 0}${healExtra}，当前永久固化 ${r.sealed_total ?? 0}/${r.gmail_total ?? 0}`,
                'success'
              );
              loadDropInvestigations();
            } else if (j.mode === 'thinkbook_batch') {
              const r = j.result || {};
              const impCnt = Number(r.imported_count ?? j.imported_count ?? 0);
              const cleaned = Number(r.shells_cleaned ?? 0);
              notify(
                `✅ ThinkBook Chrome 采集固化完成：扫描 ${r.total_scanned ?? 0} 轮廓 · 提取 ${r.extracted_count ?? impCnt} 账号 · 导入/保留 ${impCnt} 个，清理空壳 ${cleaned} 个`,
                'success'
              );
            } else if (j.mode === 'platform_onboard') {
              notify(
                `✅ 全平台 Google SSO 自动登录入池完成：成功 ${j.ok_count || 0}/${j.done_count || 0} 项`,
                (j.failed_count || 0) > 0 && (j.ok_count || 0) === 0 ? 'warning' : 'success'
              );
            } else if ((j.sealed_count || 0) > 0 && (j.error_count || 0) === 0) {
              notify(
                `✅ 永久固化同步完成：已固化 ${j.sealed_count || 0}/${j.total || 0} 个 · 清理空壳 ${j.result?.shells_cleaned ?? 0} 个`,
                'success'
              );
            } else {
              notify(
                `❌ 验证固化未成功（${j.sealed_count || 0}/${j.total || 0}）：${j.error || '请查看下方最终状态与日志'}`,
                'error'
              );
            }
          } else {
            notify(`执行失败: ${j.error || '未知错误'}`, 'error');
          }
        }
      }
      if (anyDone) {
        setGmailBatch((p) => ({ ...p, batchHarvesting: false, sealingAll: false, sealingEmail: '' }));
        onRefreshOverview?.(true);
        await loadDirectory({ silent: true });
        if (drawer.open && drawerEmailRef.current) {
          const det = await apiFetch(`/api/emails/detail?email=${encodeURIComponent(drawerEmailRef.current)}`).catch(() => null);
          if (det?.email) setDrawer((p) => ({ ...p, detail: det.email }));
        }
      }
    };
    const timer = setInterval(pollAllSeals, 500);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [runningSealSig, sealJobs, drawer.open, loadDirectory, notify, onRefreshOverview, upsertSealJob]);

  // Poll local ThinkBook popup Chrome login -> auto import cookies into persistent Gmail profile
  useEffect(() => {
    const jobId = gmailRecovery.localPopupJob?.job_id;
    const st = gmailRecovery.localPopupJob?.status;
    if (!jobId || ['succeeded', 'failed', 'cancelled'].includes(st)) return undefined;
    let cancelled = false;
    const timer = setInterval(async () => {
      try {
        const stRes = await callCompanion(`/local/web-pool/login-status/${encodeURIComponent(jobId)}`, 'GET', null, 8000);
        if (cancelled) return;
        const j = stRes?.job;
        if (!j) return;
        setGmailRecovery((prev) => (prev.localPopupJob?.job_id === jobId ? { ...prev, localPopupJob: { ...prev.localPopupJob, ...j } } : prev));
        if (j.status === 'succeeded' && j.storage_state && localPopupImportingRef.current !== jobId) {
          localPopupImportingRef.current = jobId;
          clearInterval(timer);
          const targetEm = drawerEmailRef.current || j.email;
          let imp = null;
          let lastImpErr = null;
          for (let att = 0; att < 3; att += 1) {
            try {
              imp = await apiFetch('/api/emails/gmail/import-session', {
                method: 'POST',
                timeoutMs: 120000,
                body: JSON.stringify({
                  email: targetEm,
                  info_json: j.storage_state,
                  proxy_port: Number(j.proxy_port || 0),
                  proxy_node: String(j.proxy_node || ''),
                  note: 'ThinkBook 隔离 Chrome 弹窗登录采集',
                  verify: true,
                }),
              });
              lastImpErr = null;
              break;
            } catch (err) {
              lastImpErr = err;
              if (att >= 2) break;
              await new Promise((r) => setTimeout(r, 1500 * (att + 1)));
            }
          }
          if (lastImpErr) {
            localPopupImportingRef.current = '';
            notify(`Gmail 已采集但入池失败: ${lastImpErr.message}`, 'error');
            setGmailRecovery((prev) => ({ ...prev, localBusy: false, error: lastImpErr.message, localPopupJob: { ...j, status: 'failed', error: lastImpErr.message } }));
          } else {
            notify(`✅ 已采集并验证 ${imp.email || targetEm} 会话（${imp.applied_cookies || 0} 条 Cookie）`, imp.verified_logged_in ? 'success' : 'info');
            setGmailRecovery((prev) => ({ ...prev, localPopupJob: null, localBusy: false }));
            await loadDirectory({ silent: true });
            if (drawerEmailRef.current === targetEm) {
              if (imp?.detail) setDrawer((p) => (p.open && p.email === targetEm ? { ...p, detail: imp.detail } : p));
              fetchInboxMessages(targetEm, inbox.folder, inbox.keyword);
            }
          }
        } else if (['failed', 'cancelled'].includes(j.status)) {
          clearInterval(timer);
          if (j.error) notify(`本机弹窗登录未完成: ${j.error}`, 'warning');
          setGmailRecovery((prev) => ({ ...prev, localBusy: false }));
        }
      } catch {
        // retry
      }
    }, 1200);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [gmailRecovery.localPopupJob?.job_id, gmailRecovery.localPopupJob?.status, loadDirectory, notify, inbox.folder, inbox.keyword]);

  async function copyValue(key, text, label = '内容') {
    const val = String(text || '').trim();
    if (!val) return;
    try {
      await navigator.clipboard.writeText(val);
      setCopiedId(key);
      setTimeout(() => setCopiedId((cur) => (cur === key ? '' : cur)), 1800);
      notify(`已复制${label}`, 'success');
    } catch {
      notify('复制失败，请手动选中复制', 'error');
    }
  }

  function populateEditForm(row) {
    setEditForm({
      raw_email: row?.display_email || row?.canonical_email || '',
      password: '',
      email_password: '',
      cursor_password: '',
      totp_secret: '',
      app_password: '',
      imap_host: row?.imap_host || (row?.provider === 'icloud' ? 'imap.mail.me.com' : (row?.provider === 'gmail' ? 'imap.gmail.com' : '')),
      imap_port: String(row?.imap_port || 993),
      recovery_email: row?.recovery_email || '',
      recovery_sms: row?.recovery_sms || '',
      note: row?.note || '',
      saving: false,
    });
  }

  async function fetchInboxMessages(targetEmail, folder = 'inbox', keyword = '') {
    const canon = targetEmail || drawer.email;
    if (!canon) return;
    setInbox((prev) => ({ ...prev, folder, keyword, loading: true, error: '' }));
    try {
      const res = await apiFetch('/api/emails/inbox/fetch', {
        method: 'POST',
        body: JSON.stringify({
          email: canon,
          folder,
          keyword,
          limit: 25,
        }),
      });
      setInbox((prev) => ({ ...prev, loading: true, job: res?.job || null, error: '' }));
    } catch (err) {
      setInbox((prev) => ({ ...prev, loading: false, error: err.message }));
      notify(`打开邮箱失败: ${err.message}`, 'error');
    }
  }

  async function openMessageDetail(msg, { forceRefresh = false } = {}) {
    const canon = drawer.email;
    if (!canon || !msg) return;
    setInbox((prev) => ({
      ...prev,
      selectedId: msg.id,
      selectedMessage: msg,
      loadingMessage: forceRefresh || !msg.body_loaded,
    }));
    if (!forceRefresh && msg.body_loaded && msg.body_text) {
      return;
    }
    try {
      const res = await apiFetch('/api/emails/message/read', {
        method: 'POST',
        body: JSON.stringify({
          email: canon,
          message_id: msg.id,
          thread_id: msg.thread_id || '',
          legacy_thread_id: msg.legacy_thread_id || '',
          subject: msg.subject || '',
          folder: inbox.folder || 'inbox',
          force_refresh: forceRefresh,
        }),
      });
      const fullMsg = res?.message;
      if (fullMsg && drawerEmailRef.current === canon) {
        setInbox((prev) => ({
          ...prev,
          loadingMessage: false,
          selectedId: fullMsg.id || msg.id,
          selectedMessage: fullMsg,
          messages: prev.messages.map((m) => (m.id === msg.id ? fullMsg : m)),
        }));
      }
    } catch (err) {
      setInbox((prev) => ({ ...prev, loadingMessage: false, error: err.message }));
      notify(`加载邮件正文失败: ${err.message}`, 'error');
    }
  }

  async function openEmailDrawer(row, { focusSection = 'overview', autoFetch = false } = {}) {
    const canon = row?.canonical_email || '';
    if (!canon) return;
    setDrawer({ open: true, email: canon, loading: true, detail: row, error: '', section: focusSection });
    setRevealState({ loading: false, secrets: null, leftSec: 0, error: '' });
    populateEditForm(row);
    setMailFetch({
      method: row?.otp_capabilities?.preferred_method || 'auto',
      keyword: '',
      starting: false,
      job: null,
      error: '',
    });
    setInbox({
      folder: 'inbox',
      keyword: '',
      loading: false,
      job: null,
      messages: [],
      codes: [],
      unreadCount: row?.gmail_session?.unread_count ?? row?.last_mail_fetch?.unread_count ?? null,
      usedMethod: '',
      fetchedAt: 0,
      error: '',
      selectedId: '',
      selectedMessage: null,
      loadingMessage: false,
    });
    setGmailRecovery((prev) => ({ ...prev, keepaliveBusy: false, localBusy: false, error: '' }));
    setAcctOps({
      busy: false,
      job: null,
      newPassword: '',
      newRecoveryEmail: row?.recovery_email || '',
      currentTotpInput: '',
      liveCodeInput: '',
      sendingInput: false,
      showInlineDesktop: false,
      rotate2fa: Boolean(row?.gmail_session?.totp_mismatch),
      error: '',
    });

    let cachedHit = null;
    if (focusSection === 'inbox') {
      try {
        const cRes = await apiFetch(`/api/emails/inbox/cached?email=${encodeURIComponent(canon)}`);
        cachedHit = cRes?.cached || null;
        if (cachedHit && drawerEmailRef.current === canon) {
          const cMsgs = cachedHit.messages || [];
          setInbox((prev) => ({
            ...prev,
            folder: cachedHit.folder || 'inbox',
            messages: cMsgs,
            codes: cachedHit.codes || [],
            unreadCount: cachedHit.unread_count ?? prev.unreadCount,
            usedMethod: cachedHit.used_method || '',
            fetchedAt: cachedHit.finished_at || 0,
            selectedId: cMsgs[0]?.id || '',
            selectedMessage: cMsgs[0] || null,
          }));
        }
      } catch {
        // fallback below
      }
    }

    try {
      const detRes = await apiFetch(`/api/emails/detail?email=${encodeURIComponent(canon)}`);
      const det = detRes?.email || row;
      setDrawer((prev) => (prev.open && prev.email === canon ? { ...prev, loading: false, detail: det } : prev));
      populateEditForm(det);
      const cached = cachedHit || det?.recent_mail_result;
      if (cached) {
        const msgs = cached.messages || [];
        setMailFetch((prev) => ({
          ...prev,
          job: {
            job_id: 'cached',
            email: canon,
            status: 'done',
            used_method: cached.used_method,
            codes: cached.codes || [],
            latest_code: cached.latest_code || '',
            messages: msgs,
            logs: [],
          },
        }));
        if (!cachedHit) {
          setInbox((prev) => ({
            ...prev,
            folder: cached.folder || 'inbox',
            messages: msgs,
            codes: cached.codes || [],
            unreadCount: cached.unread_count ?? prev.unreadCount,
            usedMethod: cached.used_method || '',
            fetchedAt: cached.finished_at || 0,
            selectedId: msgs[0]?.id || '',
            selectedMessage: msgs[0] || null,
          }));
        }
      }
      if (focusSection === 'inbox' && (!cached || !(cached.messages || []).length)) {
        if (det?.otp_capabilities?.ready || det?.gmail_session?.has_persistent_profile || det?.gmail_session?.has_seed_source || det?.gmail_session?.can_auto_login) {
          fetchInboxMessages(canon, 'inbox', '');
        }
      } else if (autoFetch && det?.otp_capabilities?.ready) {
        triggerFetchCode(canon, { method: det?.otp_capabilities?.preferred_method || 'auto', keyword: '' });
      }
    } catch (err) {
      setDrawer((prev) => (prev.open && prev.email === canon ? { ...prev, loading: false, error: err.message } : prev));
    }
  }

  function closeDrawer() {
    setDrawer({ open: false, email: '', loading: false, detail: null, error: '', section: 'overview' });
    setRevealState({ loading: false, secrets: null, leftSec: 0, error: '' });
    setGmailRecovery((prev) => ({ ...prev, showDesktop: false, error: '' }));
  }

  async function syncGmailProfilesOnly() {
    setGmailBatch((p) => ({ ...p, syncing: true }));
    try {
      const res = await apiFetch('/api/emails/gmail/sync-profiles', {
        method: 'POST',
        body: JSON.stringify({ overwrite_stale: true }),
      });
      notify(
        `多源 Cookie 同步完成：新导入 ${res.synced_count || 0} 个，已有持久化 ${res.already_ready_count || 0} 个，待账密/人工 ${res.no_source_count || 0} 个`,
        'success'
      );
      await loadDirectory({ silent: true });
    } catch (err) {
      notify(`同步 Gmail Cookie 失败: ${err.message}`, 'error');
    } finally {
      setGmailBatch((p) => ({ ...p, syncing: false }));
    }
  }

  async function batchHarvestThinkbookChrome() {
    setGmailBatch((p) => ({ ...p, batchHarvesting: true }));
    try {
      const skipSealed = (data?.emails || [])
        .filter((r) => r?.provider === 'gmail' && r?.gmail_session?.seal_level === 'sealed' && r?.gmail_session?.status === 'logged_in')
        .map((r) => r.canonical_email)
        .filter(Boolean);
      const res = await batchExtractAllGoogleSmart({
        includeAppCookies: true,
        verifyOnline: true,
        propagatePools: true,
        cleanShells: true,
        autoOnboardPlatforms: true,
        skipEmails: skipSealed,
        asyncJob: true,
      });
      if (res?.job?.job_id) {
        upsertSealJob(res.job);
        notify(`已启动 ThinkBook Chrome 批量采集固化 (${res?.via || 'auto'})，可在下方查看实时日志`, 'info');
        return;
      }
      const impCnt = Number(res?.imported_count ?? (res?.imported || []).length ?? 0);
      const cleaned = Number(res?.shells_cleaned ?? res?.shell_cleanup?.cleaned_count ?? 0);
      notify(`✅ 批量采自 ThinkBook Chrome：导入 ${impCnt} 个 · 清理空壳 ${cleaned} 个`, 'success');
      setGmailBatch((p) => ({ ...p, batchHarvesting: false }));
      await loadDirectory({ silent: true });
    } catch (err) {
      setGmailBatch((p) => ({ ...p, batchHarvesting: false }));
      notify(`批量采集 ThinkBook Chrome 失败: ${err.message}`, 'error');
    }
  }

  async function sealAndSyncGmails(emailsList = null, { verifyOnline = true } = {}) {
    const isSingle = Array.isArray(emailsList) && emailsList.length === 1;
    setGmailBatch((p) => ({
      ...p,
      sealingAll: !isSingle,
      sealingEmail: isSingle ? emailsList[0] : '',
    }));
    try {
      const res = await apiFetch('/api/emails/gmail/seal-job', {
        method: 'POST',
        body: JSON.stringify({
          mode: 'seal_and_sync',
          ...(emailsList ? { emails: emailsList } : {}),
          verify_online: verifyOnline,
          propagate_pools: true,
          clean_shells: true,
          auto_login: true,
          interactive_handoff: true,
          manual_wait_sec: 0,
        }),
      });
      if (res?.job?.job_id) {
        upsertSealJob({ ...res.job, _target_emails: emailsList || [] });
        setGmailBatch((p) => ({ ...p, sealingAll: false, sealingEmail: '' }));
        setTimeout(() => {
          const el = document.getElementById(`seal-job-${res.job.job_id}`) || sealPanelRef.current;
          el?.scrollIntoView({ behavior: 'smooth', block: 'center' });
        }, 80);
        notify(isSingle ? `已启动 ${emailsList[0]} 智能登录与固化（若停在最后验证将自动展开画面）` : '已启动批量永久固化任务（见下方实时日志）', 'info');
        return;
      }
      setGmailBatch((p) => ({ ...p, sealingAll: false, sealingEmail: '' }));
      await loadDirectory({ silent: true });
    } catch (err) {
      setGmailBatch((p) => ({ ...p, sealingAll: false, sealingEmail: '' }));
      notify(`启动永久固化失败: ${err.message}`, 'error');
    }
  }

  async function onboardAllGooglePlatforms(emailsList = null, { forceRetry = true, platforms = null, interactiveHandoff = true } = {}) {
    try {
      const res = await apiFetch('/api/emails/gmail/onboard-platforms', {
        method: 'POST',
        body: JSON.stringify({
          ...(emailsList ? { emails: emailsList } : {}),
          ...(Array.isArray(platforms) && platforms.length ? { platforms } : {}),
          only_sealed: true,
          include_staged: false,
          force_retry: forceRetry,
          interactive_handoff: interactiveHandoff,
          trigger: 'ui_manual',
        }),
      });
      if (res?.job?.job_id) {
        upsertSealJob({ ...res.job, mode: 'platform_onboard', _target_emails: emailsList || [] });
        setTimeout(() => {
          const el = document.getElementById(`seal-job-${res.job.job_id}`) || sealPanelRef.current;
          el?.scrollIntoView({ behavior: 'smooth', block: 'center' });
        }, 80);
        notify('已启动全平台 Google SSO 自动登录入池（遇到验证码/2FA/授权将自动展开 :98 远程桌面供您操作，完成后输出各平台成功与失败明细）', 'info');
      }
    } catch (err) {
      notify(`启动全平台 SSO 登录入池失败: ${err.message}`, 'error');
    }
  }

  async function sendHandoffInputToDesktop(kind, emailAddr, target = 'recovery', jobId = '') {
    try {
      const isPlaceholder = (v) => {
        const t = String(v || '').trim();
        return !t || /^[—–\-*/?.·~|]+$/.test(t) || /^(none|null|n\/a|na|无|空|未设置|未知|tbd)$/i.test(t);
      };
      if (jobId) {
        const matchedJob = sealJobs.find((x) => x.job_id === jobId);
        const isOnboardJob = matchedJob?.mode === 'platform_onboard' || String(jobId).startsWith('g-onboard-');
        const actionEp = isOnboardJob
          ? `/api/emails/gmail/onboard-platforms/${encodeURIComponent(jobId)}/handoff-action`
          : `/api/emails/gmail/seal-job/${encodeURIComponent(jobId)}/handoff-action`;
        const domRes = await apiFetch(actionEp, {
          method: 'POST',
          body: JSON.stringify({ kind }),
        });
        if (kind === 'extend_timeout') {
          if (domRes?.ok) notify(domRes.message || '已延长确认倒计时 +5 分钟', 'success');
          else notify(domRes?.error || '延长倒计时失败', 'warning');
          return;
        }
        if (kind === 'skip_and_next' || kind === 'ban_and_next') {
          if (domRes?.ok) {
            notify(domRes.message || '已跳过当前项并继续下一个', kind === 'ban_and_next' ? 'warning' : 'info');
          } else {
            notify(domRes?.error || '跳过当前项失败', 'error');
          }
          return;
        }
        if (domRes?.ok) {
          if (domRes.message) {
            notify(domRes.message, domRes.needs_captcha ? 'warning' : 'success');
          } else if (kind === 'enter') {
            notify('已提交下一步/回车', 'success');
          } else if (kind === 'password_only') {
            notify('✅ 已精准填入密码框（未提交）', 'success');
          } else {
            notify(`✅ 已精准填入${kind === 'password' ? '密码' : kind === 'totp' ? ` 2FA (${domRes.code || ''})` : '邮箱'}并提交`, 'success');
          }
          return;
        }
        if (kind === 'complete') {
          notify(domRes?.error || '尚未检测到登录完成，交互窗口继续保持为您开启', 'warning');
          return;
        }
        if (domRes && domRes.ok === false && !domRes.fallback_x11) {
          throw new Error(domRes.error || '浏览器 DOM 填充失败');
        }
      }

      if (kind === 'enter') {
        const r = await apiFetch('/api/pools/remote-desktop/input', {
          method: 'POST',
          body: JSON.stringify({ target, event: { type: 'key', key: 'Return' } }),
        });
        if (r && r.ok === false) throw new Error(r.error || '发送回车失败');
        notify('已发送回车键', 'success');
        return;
      }
      let text = '';
      if (kind === 'email') {
        text = String(emailAddr || '').trim();
      } else if (kind === 'password' || kind === 'password_only') {
        const rev = await apiFetch('/api/emails/reveal', { method: 'POST', body: JSON.stringify({ email: emailAddr }) });
        const cand = String(rev?.secrets?.password || rev?.secrets?.password_alt || '');
        text = isPlaceholder(cand) ? '' : cand;
      } else if (kind === 'totp') {
        const det = await apiFetch(`/api/emails/detail?email=${encodeURIComponent(emailAddr)}`);
        text = String(det?.email?.totp?.code || '').trim();
      }
      if (!text) {
        notify(`未找到该账号有效的${(kind === 'password' || kind === 'password_only') ? '密码' : kind === 'totp' ? '2FA 动态码' : '邮箱'}（占位符已拦截）`, 'warning');
        return;
      }
      const pressEnter = kind !== 'password_only';
      const inpRes = await apiFetch('/api/pools/remote-desktop/input', {
        method: 'POST',
        body: JSON.stringify({ target, event: { type: 'type_exact', text, press_enter: pressEnter } }),
      });
      if (inpRes && inpRes.ok === false) {
        throw new Error(inpRes.error || '远端桌面输入未生效');
      }
      notify(
        kind === 'password_only'
          ? '✅ 已填入密码（未回车）'
          : `✅ 已自动填入${kind === 'password' ? '密码' : kind === 'totp' ? ` 2FA (${text})` : '邮箱'}并回车`,
        'success'
      );
    } catch (err) {
      notify(`自动填入失败: ${err.message}`, 'error');
    }
  }

  const [preemptingSealJobId, setPreemptingSealJobId] = useState('');

  async function preemptSealHandoffJob(jobId, mode = 'preempt') {
    if (!jobId) return;
    setPreemptingSealJobId(jobId);
    try {
      const res = await apiFetch('/api/pools/recovery-handoff/preempt', {
        method: 'POST',
        body: JSON.stringify({ job_id: jobId, mode }),
      });
      if (res?.already_active) {
        notify('当前任务已经在使用 :98 交互画面', 'info');
      } else if (mode === 'cancel_holder') {
        notify('🛑 已强制结束前方占用任务，正在释放 :98 给当前任务...', 'warning');
      } else if (res?.holder_saving) {
        notify('⏳ 已提至队首！前方任务正在写入固化（约 1~3 秒），完成后将立即弹出本任务画面', 'info');
      } else {
        notify('⚡ 已直接插队！前方任务已安全让出 :98 并退回排队，马上切换为本任务画面...', 'success');
      }
    } catch (err) {
      notify(`插队失败: ${err.message}`, 'error');
    } finally {
      setPreemptingSealJobId('');
    }
  }

  async function cancelSealJob(jobId, modeHint = '') {
    if (!jobId) return;
    try {
      const matchedJob = sealJobs.find((x) => x.job_id === jobId);
      const isOnboardJob = modeHint === 'platform_onboard' || matchedJob?.mode === 'platform_onboard' || String(jobId).startsWith('g-onboard-');
      const ep = isOnboardJob
        ? `/api/emails/gmail/onboard-platforms/${encodeURIComponent(jobId)}/cancel`
        : `/api/emails/gmail/seal-job/${encodeURIComponent(jobId)}/cancel`;
      const res = await apiFetch(ep, {
        method: 'POST',
        body: '{}',
      });
      if (res?.job) upsertSealJob({ ...res.job, ...(isOnboardJob ? { mode: 'platform_onboard' } : {}) });
    } catch {}
  }

  async function runBatchGmailKeepalive({ onlyStale = false, emails = null } = {}) {
    setGmailBatch((p) => ({ ...p, running: true, error: '' }));
    try {
      const res = await apiFetch('/api/emails/gmail/keepalive', {
        method: 'POST',
        body: JSON.stringify({
          emails: emails || undefined,
          only_stale: onlyStale,
          auto_login: true,
          sync_first: true,
          overwrite_stale: true,
        }),
      });
      setGmailBatch((p) => ({ ...p, running: true, job: res?.job || null, error: '' }));
      notify(`已启动 Gmail 批量保活任务（目标 ${res?.job?.total || 0} 个）`, 'info');
    } catch (err) {
      setGmailBatch((p) => ({ ...p, running: false, error: err.message }));
      notify(`启动批量保活失败: ${err.message}`, 'error');
    }
  }

  async function saveKeepaliveConfig(patch) {
    setGmailBatch((p) => ({ ...p, savingCfg: true }));
    try {
      const res = await apiFetch('/api/emails/gmail/keepalive-config', {
        method: 'POST',
        body: JSON.stringify(patch),
      });
      setData((prev) => (prev ? { ...prev, keepalive_config: res?.config || prev.keepalive_config } : prev));
      onRefreshOverview?.(true);
      notify('已更新账号管家定时自动化策略', 'success');
    } catch (err) {
      notify(`保存保活设置失败: ${err.message}`, 'error');
    } finally {
      setGmailBatch((p) => ({ ...p, savingCfg: false }));
    }
  }

  async function runAccountSteward() {
    try {
      const res = await apiFetch('/api/emails/steward/run', {
        method: 'POST',
        body: JSON.stringify({ force: true }),
      });
      if (res?.job?.job_id) {
        upsertSealJob({ ...res.job, mode: 'account_steward', _target_emails: [] });
        setTimeout(() => sealPanelRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 80);
        notify('🤖 已启动账号管家：自动采集 Chrome → HTTP/凭据固化 → 已固化账号导入全平台', 'info');
      }
    } catch (err) {
      notify(`启动账号管家失败: ${err.message}`, 'error');
    }
  }

  async function runDropAutoHeal(emailsList = null) {
    try {
      const res = await apiFetch('/api/emails/steward/auto-heal', {
        method: 'POST',
        body: JSON.stringify({
          force_auto_heal: true,
          ...(Array.isArray(emailsList) && emailsList.length > 0 ? { emails: emailsList } : {}),
        }),
      });
      if (res?.job?.job_id) {
        upsertSealJob({ ...res.job, mode: 'account_steward', _target_emails: emailsList || [] });
        setTimeout(() => sealPanelRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 80);
        notify('⚡ 已启动掉固化自动自愈 & 备用库存自动替补（自动同国代理账密+2FA重登 + 待固化库存晋升入池）', 'info');
      }
    } catch (err) {
      notify(`启动掉固化自动自愈失败: ${err.message}`, 'error');
    }
  }


  async function runDecoupleSharedSessions(emailsList = null) {
    try {
      const res = await apiFetch('/api/emails/steward/decouple-sessions', {
        method: 'POST',
        body: JSON.stringify({
          force: true,
          max_accounts: Array.isArray(emailsList) && emailsList.length > 0 ? emailsList.length : 6,
          ...(Array.isArray(emailsList) && emailsList.length > 0 ? { emails: emailsList } : {}),
        }),
      });
      if (res?.job?.job_id) {
        upsertSealJob({ ...res.job, mode: 'account_steward', _target_emails: emailsList || [] });
        setTimeout(() => sealPanelRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 80);
        notify('🔗 已启动无损影子会话脱钩：在隔离沙箱签发服务端独立设备 SID（原在线会话零风险，脱钩后本地 Chrome 退出登录永不连坐）', 'info');
      }
    } catch (err) {
      notify(`启动独立会话脱钩失败: ${err.message}`, 'error');
    }
  }

  async function runProvisionAppPassword(emailAddr) {
    if (!emailAddr) return;
    try {
      notify(`🔑 正在为 ${emailAddr} 自动签发 Google 16 位应用专用密码并校验 IMAP 993...`, 'info');
      const res = await apiFetch('/api/emails/gmail/account-ops', {
        method: 'POST',
        body: JSON.stringify({ email: emailAddr, op: 'provision_app_password' }),
      });
      const jobId = res?.job?.job_id;
      if (!jobId) throw new Error('未能启动应用密码签发任务');
      for (let i = 0; i < 65; i += 1) {
        await new Promise((r) => setTimeout(r, 1200));
        const st = await apiFetch(`/api/emails/gmail/account-ops/${encodeURIComponent(jobId)}`);
        const j = st?.job;
        if (j && j.status !== 'running') {
          if (j.result?.ok) {
            notify(`✅ ${emailAddr} 已签发并绑定 IMAP 993 应用专用密码（此后免浏览器 0.4s 直收验证码，免疫网页退登与跨区 IP）`, 'success');
            loadEmails(true);
            loadDropInvestigations();
          } else {
            notify(`⚠️ ${emailAddr} 签发应用密码受阻: ${j.result?.error || j.error || '需先开启 2FA 或人工确认'}`, 'warning');
          }
          return;
        }
      }
    } catch (err) {
      notify(`签发应用密码失败: ${err.message}`, 'error');
    }
  }

  async function runSingleGmailKeepalive(emailAddr) {
    const canon = emailAddr || drawer.email;
    if (!canon) return;
    setGmailRecovery((p) => ({ ...p, keepaliveBusy: true, error: '' }));
    try {
      const res = await apiFetch('/api/emails/gmail/keepalive', {
        method: 'POST',
        body: JSON.stringify({ emails: [canon], auto_login: true, sync_first: true }),
      });
      const jobId = res?.job?.job_id;
      if (!jobId) throw new Error('未能创建保活任务');
      let finalJob = res.job;
      for (let i = 0; i < 45; i += 1) {
        await new Promise((r) => setTimeout(r, 1000));
        const stRes = await apiFetch(`/api/emails/gmail/keepalive/${encodeURIComponent(jobId)}`);
        finalJob = stRes?.job;
        if (!finalJob || finalJob.status !== 'running') break;
      }
      const item = (finalJob?.results || [])[0];
      if (item?.ok) {
        notify(`✅ ${canon} Gmail 保活/登录成功（未读 ${item.unread_count ?? '?'}）`, 'success');
        const det = await apiFetch(`/api/emails/detail?email=${encodeURIComponent(canon)}`).catch(() => null);
        if (det?.email && drawerEmailRef.current === canon) {
          setDrawer((p) => ({ ...p, detail: det.email }));
        }
        await loadDirectory({ silent: true });
        if (drawer.section === 'inbox') {
          fetchInboxMessages(canon, inbox.folder, inbox.keyword);
        }
      } else {
        throw new Error(item?.error || finalJob?.error || '保活未完成');
      }
    } catch (err) {
      setGmailRecovery((p) => ({ ...p, error: err.message }));
      notify(`Gmail 保活失败: ${err.message}`, 'error');
    } finally {
      setGmailRecovery((p) => ({ ...p, keepaliveBusy: false }));
    }
  }

  async function importLocalChromeGmail(emailAddr) {
    const canon = emailAddr || drawer.email;
    if (!canon) return;
    setGmailRecovery((p) => ({ ...p, localBusy: true, error: '' }));
    try {
      const res = await extractBrowserCookiesSmart('gmail', {
        email: canon,
        note: 'ThinkBook 本机 Chrome 直采 Gmail',
        mode: 'auto',
      });
      if (res?.via === 'dsh_imported') {
        notify(`✅ 已通过 DSH 从 ThinkBook Chrome 导入 ${canon}`, 'success');
      } else {
        const imp = await apiFetch('/api/emails/gmail/import-session', {
          method: 'POST',
          body: JSON.stringify({
            email: canon,
            info_json: res.storage_state,
            note: res.via === 'extension' ? '本机 Chrome 扩展直采 Gmail' : '本机 Companion 提取 Gmail Cookie',
            verify: true,
          }),
        });
        notify(
          `✅ 已导入 ${imp.applied_cookies || 0} 条 Google Cookie 到 ${canon} 持久化配置 (${imp.verified_logged_in ? '已验证登录收件箱' : '已写入待刷新'})`,
          imp.verified_logged_in ? 'success' : 'info'
        );
        if (imp?.detail && drawerEmailRef.current === canon) {
          setDrawer((p) => ({ ...p, detail: imp.detail }));
        }
      }
      await loadDirectory({ silent: true });
      if (drawer.section === 'inbox') {
        fetchInboxMessages(canon, inbox.folder, inbox.keyword);
      }
    } catch (err) {
      setGmailRecovery((p) => ({ ...p, error: err.message }));
      notify(`采集本机 Chrome Gmail 失败: ${err.message}`, 'error');
    } finally {
      setGmailRecovery((p) => ({ ...p, localBusy: false }));
    }
  }

  async function launchLocalGmailPopup(emailAddr) {
    const canon = emailAddr || drawer.email;
    if (!canon) return;
    setGmailRecovery((p) => ({ ...p, localBusy: true, error: '' }));
    try {
      const prep = await apiFetch('/api/pools/gmail/prepare-login-proxy', {
        method: 'POST',
        timeoutMs: 12000,
        body: JSON.stringify({ email: canon }),
      }).catch(() => null);
      const payload = {
        pool: 'gmail',
        email: canon,
        account: '',
        note: 'ThinkBook 隔离登录 Gmail',
        ...(prep?.proxy_node ? { proxy_node: prep.proxy_node } : {}),
        ...(prep?.proxy_port ? { proxy_port: prep.proxy_port } : {}),
      };
      let res = null;
      try {
        res = await callCompanion('/local/web-pool/launch-login', 'POST', payload, 15000);
      } catch (compErr) {
        if (String(compErr?.message || '').includes('安全拦截')) throw compErr;
        res = await apiFetch('/api/local-host/launch-web-login', { method: 'POST', body: JSON.stringify(payload) });
      }
      if (!res?.ok || !res?.job?.job_id) throw new Error(res?.error || '无法打开本机隔离 Chrome');
      setGmailRecovery((p) => ({ ...p, localPopupJob: res.job, localBusy: true }));
      notify(`已在 ThinkBook 打开隔离 Chrome 登录 ${canon}，请完成登录后点击采集或直接关闭窗口`, 'info');
    } catch (err) {
      setGmailRecovery((p) => ({ ...p, localBusy: false, error: err.message }));
      notify(`启动本机隔离登录失败: ${err.message}`, 'error');
    }
  }

  async function captureLocalGmailPopupNow() {
    const jobId = gmailRecovery.localPopupJob?.job_id;
    if (!jobId) return;
    try {
      await callCompanion(`/local/web-pool/capture-login/${encodeURIComponent(jobId)}`, 'POST', {}, 8000);
      notify('已触发立即采集 ThinkBook Chrome 登录会话...', 'info');
    } catch (err) {
      notify(`触发采集失败: ${err.message}`, 'error');
    }
  }

  async function cancelLocalGmailPopup() {
    const jobId = gmailRecovery.localPopupJob?.job_id;
    if (jobId) {
      try {
        await callCompanion(`/local/web-pool/cancel/${encodeURIComponent(jobId)}`, 'POST', {}, 5000);
      } catch {}
    }
    setGmailRecovery((p) => ({ ...p, localPopupJob: null, localBusy: false }));
  }

  async function syncGmailToMobileChrome(emailAddr) {
    const canon = String(emailAddr || drawer.email || '').trim();
    if (!canon) return;
    setGmailRecovery((p) => ({ ...p, mobileBusy: true }));
    try {
      const res = await apiFetch('/api/pools/android-recovery/import-session', {
        method: 'POST',
        body: JSON.stringify({
          pool: 'email',
          email: canon,
          target_url: 'https://mail.google.com/mail/u/0/#inbox',
        }),
      });
      const srcTag = res?.from_live_cdp ? '实时采集+' : '';
      notify(
        `已将 ${res?.email || canon} 登录态（${srcTag}${res?.cookie_count || 0} 条 Cookie · 代理 :${res?.proxy_port || 7890}）同步并固化至手机模拟器`,
        'success',
      );
    } catch (err) {
      notify(`同步固化到手机 Chrome 失败: ${err.message}`, 'error');
    } finally {
      setGmailRecovery((p) => ({ ...p, mobileBusy: false }));
    }
  }

  async function openEmailInRemoteDesktop(emailAddr, { target = 'recovery', url = '' } = {}) {
    const canon = String(emailAddr || drawer.email || '').trim();
    if (!canon) return;
    setOpeningDesktopEmail(canon);
    try {
      const body = { email: canon, target };
      if (url && String(url).trim()) body.url = String(url).trim();
      const res = await apiFetch('/api/emails/open-desktop', {
        method: 'POST',
        body: JSON.stringify(body),
      });
      const sess = res?.session || null;
      const modeTxt = res?.open_mode === 'readonly_clone' ? '只读隔离副本' : '实时持久化窗口';
      const hintTxt = sess?.login_hint === 'page_ready'
        ? `身份已核验 (${canon})`
        : (sess?.login_hint === 'account_mismatch'
          ? `⚠️ 账号不匹配：当前 Chrome 为 ${sess?.verified_email || '其他账号'}，未误判登录！`
          : (sess?.login_hint === 'identity_unavailable'
            ? '页面已开，待确认已登录账号身份'
            : (sess?.login_hint === 'logged_out' ? '页面提示待确认密码/验证' : '已启动真实浏览器')));
      notify(
        `已在远程桌面 (${res?.display || ':98'}) 打开 ${canon} [${modeTxt}] · ${hintTxt}`,
        ['logged_out', 'account_mismatch', 'challenge', 'identity_unavailable'].includes(sess?.login_hint) ? 'warning' : 'success',
      );
      if (onOpenRemoteDesktop) {
        onOpenRemoteDesktop({
          target: res?.target || target,
          pool: '__email__',
          account: canon,
          email: canon,
          session: sess,
        });
      } else {
        setGmailRecovery((p) => ({
          ...p,
          showDesktop: true,
          desktopTarget: res?.target || target,
        }));
      }
    } catch (err) {
      notify(`打开远端浏览器失败: ${err.message}`, 'error');
    } finally {
      setOpeningDesktopEmail('');
    }
  }

  async function startDesktopInteractiveGmail(emailAddr, display = ':0') {
    const canon = emailAddr || drawer.email;
    if (!canon) return;
    setGmailRecovery((p) => ({ ...p, deskBusy: true, error: '' }));
    try {
      const res = await apiFetch('/api/emails/gmail/interactive-login', {
        method: 'POST',
        body: JSON.stringify({ email: canon, display }),
      });
      setGmailRecovery((p) => ({
        ...p,
        deskBusy: false,
        deskJob: res?.job || null,
        showDesktop: true,
        desktopTarget: res?.job?.target_host_tab || 'display0',
      }));
      notify(`已在服务端 ${res?.job?.display || ':0'} 打开真实 Chrome 登录 ${canon}，请在下方远程桌面完成验证`, 'info');
    } catch (err) {
      setGmailRecovery((p) => ({ ...p, deskBusy: false, error: err.message }));
      notify(`启动服务端桌面登录失败: ${err.message}`, 'error');
    }
  }

  async function startGmailAccountOp(emailAddr, opts = {}) {
    const canon = String(emailAddr || drawer.email || '').trim();
    if (!canon) return;
    setAcctOps((p) => ({ ...p, busy: true, error: '' }));
    try {
      const payload = {
        email: canon,
        op: opts.op || 'verify_session',
        interactive_handoff: true,
      };
      if (opts.new_password) payload.new_password = opts.new_password;
      if (opts.new_recovery_email) payload.new_recovery_email = opts.new_recovery_email;
      if (opts.rotate_2fa) payload.rotate_2fa = true;
      const totpRaw = String(opts.current_totp ?? acctOps.currentTotpInput ?? '').trim();
      if (totpRaw) {
        const totpCompact = totpRaw.replace(/[\s-]+/g, '');
        if (/^\d{6}$/.test(totpCompact)) {
          payload.current_totp_code = totpCompact;
        } else {
          payload.current_totp_secret = totpRaw;
        }
      }
      const res = await apiFetch('/api/emails/gmail/account-ops', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      setAcctOps((p) => ({
        ...p,
        busy: res.status === 'running' || res.status === 'waiting_input',
        job: res,
        liveCodeInput: '',
        error: res.error || '',
      }));
      notify(`已启动 Gmail 实操任务 (${payload.op})`, 'info');
    } catch (err) {
      setAcctOps((p) => ({ ...p, busy: false, error: err.message }));
      notify(`启动 Gmail 实操任务失败: ${err.message}`, 'error');
    }
  }

  async function submitGmailAccountOpInput(actionOrOpts = {}) {
    const jobId = acctOps.job?.job_id;
    if (!jobId) return;
    const body = typeof actionOrOpts === 'string'
      ? { action: actionOrOpts }
      : { input: String(actionOrOpts.input ?? acctOps.liveCodeInput ?? '').trim() };
    if (!body.action && !body.input) {
      notify('请先输入 6 位动态验证码或新 Base32 密钥', 'warning');
      return;
    }
    setAcctOps((p) => ({ ...p, sendingInput: true }));
    try {
      await apiFetch(`/api/emails/gmail/account-ops/${encodeURIComponent(jobId)}/input`, {
        method: 'POST',
        body: JSON.stringify(body),
      });
      setAcctOps((p) => ({ ...p, sendingInput: false, liveCodeInput: body.action ? p.liveCodeInput : '' }));
      notify(body.action === 'continue' ? '已通知后台继续检测并执行修改...' : '已提交验证码，正在自动验证并继续后续修改...', 'info');
    } catch (err) {
      setAcctOps((p) => ({ ...p, sendingInput: false }));
      notify(`提交失败: ${err.message}`, 'error');
    }
  }

  async function cancelGmailAccountOp() {
    const jobId = acctOps.job?.job_id;
    if (!jobId) return;
    try {
      const res = await apiFetch(`/api/emails/gmail/account-ops/${encodeURIComponent(jobId)}/cancel`, {
        method: 'POST',
        body: '{}',
      });
      setAcctOps((p) => ({ ...p, busy: false, showInlineDesktop: false, job: res }));
      notify('已取消当前 Google 实操任务', 'info');
    } catch (err) {
      notify(`取消失败: ${err.message}`, 'error');
    }
  }

  async function stopDesktopInteractiveGmail() {
    const jobId = gmailRecovery.deskJob?.job_id;
    if (jobId) {
      try {
        await apiFetch(`/api/emails/gmail/interactive-login/${encodeURIComponent(jobId)}/stop`, { method: 'POST', body: '{}' });
      } catch {}
    }
    setGmailRecovery((p) => ({ ...p, deskJob: null, showDesktop: false }));
    await loadDirectory({ silent: true });
    if (drawer.email) {
      const det = await apiFetch(`/api/emails/detail?email=${encodeURIComponent(drawer.email)}`).catch(() => null);
      if (det?.email) setDrawer((p) => ({ ...p, detail: det.email }));
    }
  }

  async function handleRevealAll() {
    const canon = drawer.email;
    if (!canon) return;
    setRevealState((p) => ({ ...p, loading: true, error: '' }));
    try {
      const res = await apiFetch('/api/emails/reveal', {
        method: 'POST',
        body: JSON.stringify({ email: canon }),
      });
      setRevealState({
        loading: false,
        secrets: res?.secrets || {},
        leftSec: Number(res?.auto_hide_sec || 60),
        error: '',
      });
    } catch (err) {
      setRevealState({ loading: false, secrets: null, leftSec: 0, error: err.message });
    }
  }

  async function handleSaveEdit(e) {
    e.preventDefault();
    const canon = drawer.email;
    if (!canon) return;
    const _isUiToken = (v) => /^agui-[0-9a-f]{16,}$/i.test(String(v || '').trim());
    if ([editForm.password, editForm.email_password, editForm.cursor_password, editForm.app_password, editForm.totp_secret].some(_isUiToken)) {
      notify('检测到控制台访问令牌 (agui-...) 被浏览器误填进密码栏，已拦截保存，请重新输入真实密码', 'error');
      return;
    }
    setEditForm((p) => ({ ...p, saving: true }));
    try {
      const payload = {
        email: canon,
        raw_email: editForm.raw_email.trim() || canon,
        imap_host: editForm.imap_host.trim(),
        imap_port: Number(editForm.imap_port || 993),
        recovery_email: editForm.recovery_email.trim(),
        recovery_sms: editForm.recovery_sms.trim(),
        note: editForm.note.trim(),
      };
      if (editForm.password.trim()) payload.password = editForm.password;
      if (editForm.email_password.trim()) payload.email_password = editForm.email_password;
      if (editForm.cursor_password.trim()) payload.cursor_password = editForm.cursor_password;
      if (editForm.app_password.trim()) payload.app_password = editForm.app_password;
      if (editForm.totp_secret.trim()) payload.totp_secret = editForm.totp_secret.trim();

      const res = await apiFetch('/api/emails/credentials', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      const det = res?.email;
      if (det) {
        setDrawer((prev) => ({ ...prev, detail: det, section: 'overview' }));
        populateEditForm(det);
      }
      notify(`已保存 ${canon} 凭证与配置`, 'success');
      await loadDirectory({ silent: true });
    } catch (err) {
      notify(`保存失败: ${err.message}`, 'error');
    } finally {
      setEditForm((p) => ({ ...p, saving: false }));
    }
  }

  async function handleCreateEmail({ sealAfter = false } = {}) {
    const rows = [];
    for (const raw of String(addEmailModal.batchText || '').split(/\r?\n/)) {
      const ln = raw.trim();
      if (!ln || ln.startsWith('#')) continue;
      const parts = ln.includes('----')
        ? ln.split('----').map((s) => s.trim())
        : ln.split(/[\t,|]+/).map((s) => s.trim());
      if (parts[0] && parts[0].includes('@')) {
        const rec = { email: parts[0] };
        if (parts[1]) rec.password = parts[1];
        if (parts[2]) rec.totp_secret = parts[2].replace(/\s+/g, '');
        if (parts[3]) rec.recovery_email = parts[3];
        if (parts[4]) rec.note = parts[4];
        rows.push(rec);
      }
    }
    const singleEm = addEmailModal.email.trim();
    if (rows.length === 0) {
      if (!singleEm || !singleEm.includes('@')) {
        notify('请填写有效邮箱地址或批量导入行', 'warning');
        return;
      }
      const single = {
        email: singleEm,
        imap_port: Number(addEmailModal.imap_port || 993),
      };
      if (addEmailModal.password.trim()) single.password = addEmailModal.password;
      if (addEmailModal.email_password.trim()) single.email_password = addEmailModal.email_password;
      if (addEmailModal.cursor_password.trim()) single.cursor_password = addEmailModal.cursor_password;
      if (addEmailModal.totp_secret.trim()) single.totp_secret = addEmailModal.totp_secret.replace(/\s+/g, '');
      if (addEmailModal.app_password.trim()) single.app_password = addEmailModal.app_password;
      if (addEmailModal.imap_host.trim()) single.imap_host = addEmailModal.imap_host.trim();
      if (addEmailModal.recovery_email.trim()) single.recovery_email = addEmailModal.recovery_email.trim();
      if (addEmailModal.recovery_sms.trim()) single.recovery_sms = addEmailModal.recovery_sms.trim();
      if (addEmailModal.note.trim()) single.note = addEmailModal.note.trim();
      rows.push(single);
    }

    const _isUiToken = (v) => /^agui-[0-9a-f]{16,}$/i.test(String(v || '').trim());
    if (rows.some((r) => [r.password, r.email_password, r.cursor_password, r.app_password, r.totp_secret].some(_isUiToken))) {
      notify('检测到控制台访问令牌 (agui-...) 被浏览器误填进账号密码栏，已拦截保存，请重新输入真实密码', 'error');
      return;
    }
    setAddEmailModal((p) => ({ ...p, saving: true }));
    const savedEmails = [];
    try {
      for (const payload of rows) {
        const res = await apiFetch('/api/emails/credentials', {
          method: 'POST',
          body: JSON.stringify({ ...payload, defer_auto_seal: sealAfter }),
        });
        const canon = res?.email?.canonical_email || payload.email.trim().toLowerCase();
        if (canon && !savedEmails.includes(canon)) savedEmails.push(canon);
      }
      setAddEmailModal({
        open: false,
        email: '',
        password: '',
        email_password: '',
        cursor_password: '',
        totp_secret: '',
        app_password: '',
        imap_host: '',
        imap_port: '993',
        recovery_email: '',
        recovery_sms: '',
        note: '',
        batchText: '',
        saving: false,
      });
      setScopeFilter('all');
      setProviderFilter('all');
      setCapFilter('all');
      if (savedEmails.length === 1) {
        setSearch(savedEmails[0]);
      } else {
        setSearch('');
      }
      await loadDirectory({ silent: true });
      notify(`已新增并保存 ${savedEmails.length} 个邮箱至总账（已自动切至全部邮箱视图）`, 'success');

      if (sealAfter) {
        const gmailTargets = savedEmails.filter((e) => e.endsWith('@gmail.com') || e.endsWith('@googlemail.com'));
        if (gmailTargets.length === 0) {
          notify('非 Gmail 邮箱已直接入库保存；仅 Gmail 支持自动浏览器登录固化', 'info');
        } else {
          await sealAndSyncGmails(gmailTargets, { verifyOnline: true });
        }
      }
    } catch (err) {
      setAddEmailModal((p) => ({ ...p, saving: false }));
      notify(`新增邮箱失败: ${err.message}`, 'error');
    }
  }

  async function triggerFetchCode(targetEmail, { method, keyword } = {}) {
    const canon = targetEmail || drawer.email;
    if (!canon) return;
    const useMethod = method ?? mailFetch.method ?? 'auto';
    const useKeyword = keyword ?? mailFetch.keyword ?? '';
    setMailFetch((prev) => ({ ...prev, starting: true, error: '' }));
    try {
      const res = await apiFetch('/api/emails/fetch-code', {
        method: 'POST',
        body: JSON.stringify({
          email: canon,
          method: useMethod,
          keyword: useKeyword,
        }),
      });
      setMailFetch((prev) => ({ ...prev, starting: false, job: res?.job || null, error: '' }));
    } catch (err) {
      setMailFetch((prev) => ({ ...prev, starting: false, error: err.message }));
      notify(`启动收码失败: ${err.message}`, 'error');
    }
  }

  const allEmails = data?.emails || [];
  const summary = data?.summary || { total: 0, pooled: 0, unpooled: 0, with_2fa: 0, with_password: 0, otp_ready: 0, by_provider: {}, gmail_keepalive: {} };
  const gmailSummary = summary?.gmail_keepalive || {};
  const keepaliveConfig = data?.keepalive_config || { enabled: true, interval_min: 30, auto_login_on_keepalive: true };

  const scopedEmails = useMemo(() => {
    if (scopeFilter === 'pooled') return allEmails.filter((r) => r.in_pool);
    if (scopeFilter === 'unpooled') return allEmails.filter((r) => !r.in_pool);
    return allEmails;
  }, [allEmails, scopeFilter]);

  const scopedCounts = useMemo(() => {
    const prov = { all: scopedEmails.length, gmail: 0, outlook: 0, icloud: 0, other: 0 };
    let twofa = 0;
    let otp = 0;
    let abnormal = 0;
    let gmailOnline = 0;
    let gmailNeedManual = 0;
    let gmailSealed = 0;
    let gmailUnsealed = 0;
    let gmailSealed7d = 0;
    let gmailDropped7d = 0;
    for (const r of scopedEmails) {
      prov[r.provider in prov ? r.provider : 'other'] += 1;
      if (r.has_totp) twofa += 1;
      if (r.otp_capabilities?.ready) otp += 1;
      if (r.overall_health === 'invalid' || r.overall_health === 'mixed') abnormal += 1;
      if (r.provider === 'gmail' && r.gmail_session) {
        if (r.gmail_session.status === 'logged_in') gmailOnline += 1;
        if (['needs_manual_login', 'logged_out', 'error'].includes(r.gmail_session.status)) gmailNeedManual += 1;
        if (r.gmail_session.seal_level === 'sealed') gmailSealed += 1;
        else gmailUnsealed += 1;
        if (r.gmail_session.sealed_7d || r.gmail_session.seal_level === 'sealed') gmailSealed7d += 1;
        if (r.gmail_session.dropped_7d) gmailDropped7d += 1;
      }
    }
    return { prov, twofa, otp, abnormal, gmailOnline, gmailNeedManual, gmailSealed, gmailUnsealed, gmailSealed7d, gmailDropped7d };
  }, [scopedEmails]);

  const filteredEmails = useMemo(() => {
    const q = search.trim().toLowerCase();
    const list = scopedEmails.filter((r) => {
      if (providerFilter !== 'all' && r.provider !== providerFilter) return false;
      if (capFilter === 'has_2fa' && !r.has_totp) return false;
      if (capFilter === 'no_2fa' && r.has_totp) return false;
      if (capFilter === 'otp_ready' && !r.otp_capabilities?.ready) return false;
      if (capFilter === 'has_pw' && !r.has_password && !r.has_email_password && !r.has_cursor_password) return false;
      if (capFilter === 'abnormal' && r.overall_health !== 'invalid' && r.overall_health !== 'mixed') return false;
      if (capFilter === 'gmail_logged_in' && !(r.provider === 'gmail' && r.gmail_session?.status === 'logged_in')) return false;
      if (capFilter === 'gmail_need_manual' && !(r.provider === 'gmail' && ['needs_manual_login', 'logged_out', 'error'].includes(r.gmail_session?.status))) return false;
      if (capFilter === 'gmail_sealed' && !(r.provider === 'gmail' && r.gmail_session?.seal_level === 'sealed')) return false;
      if (capFilter === 'gmail_unsealed' && !(r.provider === 'gmail' && r.gmail_session?.seal_level !== 'sealed')) return false;
      if (capFilter === 'gmail_sealed_7d' && !(r.provider === 'gmail' && (r.gmail_session?.sealed_7d || r.gmail_session?.seal_level === 'sealed'))) return false;
      if (capFilter === 'gmail_dropped_7d' && !(r.provider === 'gmail' && r.gmail_session?.dropped_7d)) return false;
      if (!q) return true;
      const hay = [
        r.canonical_email,
        r.display_email,
        ...(r.raw_emails || []),
        r.recovery_email,
        r.note,
        ...(r.sources || []),
        ...((r.bindings || []).map((b) => `${b.pool} ${b.account} ${b.note} ${b.status}`)),
      ]
        .join(' ')
        .toLowerCase();
      return hay.includes(q);
    });

    if (sortBy === 'default') return list;
    const copy = [...list];
    copy.sort((a, b) => {
      if (sortBy === 'email') return naturalCompare(a.canonical_email, b.canonical_email);
      if (sortBy === 'pools_desc') return (b.bound_count - a.bound_count) || naturalCompare(a.canonical_email, b.canonical_email);
      if (sortBy === '2fa_first') return (Number(b.has_totp) - Number(a.has_totp)) || naturalCompare(a.canonical_email, b.canonical_email);
      if (sortBy === 'turns_desc') return (b.turns_24h - a.turns_24h) || naturalCompare(a.canonical_email, b.canonical_email);
      if (sortBy === 'provider') return naturalCompare(a.provider, b.provider) || naturalCompare(a.canonical_email, b.canonical_email);
      return 0;
    });
    return copy;
  }, [scopedEmails, providerFilter, capFilter, search, sortBy]);

  function getLiveTotp(row) {
    const t = row?.totp;
    if (!t || !t.available) return null;
    const period = Number(t.period || 30);
    const genAt = Number(t.generated_at || 0);
    const rem = genAt ? Math.max(0, Number(t.remaining_sec || 0) - Math.max(0, nowSec - genAt)) : Number(t.remaining_sec || 0);
    const pct = Math.max(0, Math.min(100, (rem / period) * 100));
    return { code: String(t.code || ''), rem, period, pct };
  }

  const drawerDetail = drawer.detail;
  const drawerTotp = getLiveTotp(drawerDetail);

  return (
    <div className="space-y-4">
      {/* Header & Summary */}
      <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4 space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <Mail className="h-4 w-4 text-cyan-300" />
              <h2 className="text-base font-semibold text-slate-100">按邮箱分类总账 · Gmail 持久化保活与收件箱</h2>
              <span className="rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[11px] text-emerald-300 tabular-nums">
                2FA 已配 {summary.with_2fa}
              </span>
              <span className="rounded-md border border-cyan-500/30 bg-cyan-500/10 px-2 py-0.5 text-[11px] text-cyan-300 tabular-nums">
                可在线取码 {summary.otp_ready}
              </span>
              {gmailSummary.total > 0 && (
                <span className="rounded-md border border-emerald-500/35 bg-emerald-500/12 px-2 py-0.5 text-[11px] text-emerald-200 tabular-nums">
                  Gmail 持久在线 {gmailSummary.logged_in || 0}/{gmailSummary.total}
                </span>
              )}
            </div>
            <p className="mt-1 text-xs text-slate-400">
              按规范邮箱聚合跨 8 个账号池及 Vault 凭据；自动同步 Gemini/Google/ChatGPT Web 已有会话到持久化 Chrome 目录并定时保活，支持直接在 WebUI 打开任意邮箱查看完整邮件正文。
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <ActionBtn onClick={() => loadDirectory({ silent: false })} loading={loading || refreshing}>
              <RefreshCw className="h-3.5 w-3.5" /> 刷新全量邮箱
            </ActionBtn>
          </div>
        </div>

        {/* Gmail Persistent Keepalive & Multi-Source Sync Bar */}
        <div className="rounded-xl border border-emerald-500/25 bg-[#090d16] p-3 space-y-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="inline-flex items-center gap-1.5 font-semibold text-emerald-200">
                <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" /> 账号管家 · 自动采集、永久固化与全平台导入
              </span>
              <span className="rounded border border-emerald-500/35 bg-emerald-500/10 px-2 py-0.5 text-[11px] text-emerald-200 tabular-nums">
                在线保持 {gmailSummary.logged_in || 0}
              </span>
              <span className="rounded border border-emerald-400/45 bg-emerald-500/15 px-2 py-0.5 text-[11px] text-emerald-200 tabular-nums">
                🔒 已永久固化 {gmailSummary.sealed || 0}
              </span>
              {(gmailSummary.sealed_7d_total || 0) > 0 && (
                <button
                  type="button"
                  onClick={() => {
                    setScopeFilter('all');
                    setProviderFilter('gmail');
                    setCapFilter(capFilter === 'gmail_sealed_7d' ? 'all' : 'gmail_sealed_7d');
                  }}
                  className="rounded border border-cyan-400/45 bg-cyan-500/15 px-2 py-0.5 text-[11px] text-cyan-100 hover:bg-cyan-500/25 tabular-nums"
                  title="管家 7 天记忆账本：近 7 天内已永久固化过的全部 Gmail 账号（点击筛选）"
                >
                  📅 7天已固化 {gmailSummary.sealed_7d_total}
                </button>
              )}
              {(gmailSummary.dropped_7d_count || 0) > 0 ? (
                <button
                  type="button"
                  onClick={() => {
                    setScopeFilter('all');
                    setProviderFilter('gmail');
                    setCapFilter(capFilter === 'gmail_dropped_7d' ? 'all' : 'gmail_dropped_7d');
                  }}
                  className="rounded border border-rose-500/65 bg-rose-500/20 px-2 py-0.5 text-[11px] font-semibold text-rose-100 hover:bg-rose-500/30 tabular-nums"
                  title={`近 7 天曾固化但掉线的账号：${(gmailSummary.dropped_7d_emails || []).join(', ')}`}
                >
                  ⚠️ 7天掉固化 {gmailSummary.dropped_7d_count} →
                </button>
              ) : (gmailSummary.sealed_7d_total || 0) > 0 ? (
                <span className="rounded border border-emerald-500/35 bg-emerald-500/10 px-2 py-0.5 text-[11px] text-emerald-300 tabular-nums">
                  ✅ 7天零掉固化
                </span>
              ) : null}
              {(gmailSummary.staged || 0) > 0 && (
                <span className="rounded border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 text-[11px] text-amber-200 tabular-nums">
                  🟡 待固化 {gmailSummary.staged}
                </span>
              )}
              <span className="rounded border border-cyan-500/35 bg-cyan-500/10 px-2 py-0.5 text-[11px] text-cyan-200 tabular-nums">
                可同步/待刷新 {(gmailSummary.seed_available || 0) + (gmailSummary.needs_refresh || 0)}
              </span>
              <span className="rounded border border-amber-500/35 bg-amber-500/10 px-2 py-0.5 text-[11px] text-amber-200 tabular-nums">
                可账密自动登录 {gmailSummary.ready_auto_login || 0}
              </span>
              {(gmailSummary.needs_manual_login || 0) + (gmailSummary.logged_out || 0) + (gmailSummary.error || 0) > 0 && (
                <button
                  type="button"
                  onClick={() => {
                    setScopeFilter('all');
                    setProviderFilter('gmail');
                    setCapFilter('gmail_need_manual');
                  }}
                  className="rounded border border-rose-500/40 bg-rose-500/15 px-2 py-0.5 text-[11px] text-rose-200 hover:bg-rose-500/25 tabular-nums"
                >
                  需人工/重登 {(gmailSummary.needs_manual_login || 0) + (gmailSummary.logged_out || 0) + (gmailSummary.error || 0)} →
                </button>
              )}
              {keepaliveConfig?.last_tick_at > 0 && (
                <span className="text-[11px] text-slate-500">
                  上次自动巡检: {fmtAgo(keepaliveConfig.last_tick_at)}
                </span>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <ActionBtn
                variant="success"
                onClick={batchHarvestThinkbookChrome}
                loading={gmailBatch.batchHarvesting || sealJobs.some((j) => j.mode === 'thinkbook_batch' && j.status === 'running')}
                title="读取 ThinkBook 本机 Chrome 所有已登录的 Google 账号及 Web Cookie（优先本机 :8046 直连，回退 DSH 压缩通道），自动保留服务端已在线的永久固化主会话，下方实时输出执行日志"
              >
                <Sparkles className="h-3.5 w-3.5" /> 扫描 ThinkBook Chrome
              </ActionBtn>

              <ActionBtn
                variant="success"
                onClick={() =>
                  setAddEmailModal({
                    open: true,
                    email: '',
                    password: '',
                    email_password: '',
                    cursor_password: '',
                    totp_secret: '',
                    app_password: '',
                    imap_host: '',
                    imap_port: '993',
                    recovery_email: '',
                    recovery_sms: '',
                    note: '',
                    batchText: '',
                    saving: false,
                  })
                }
                title="新增任意邮箱（Gmail / Outlook / iCloud / 自定义域名）并保存密码、2FA、IMAP 与备注到总账，不强制立即拉起浏览器"
              >
                <Plus className="h-3.5 w-3.5" /> 新增邮箱
              </ActionBtn>

              <ActionBtn
                variant="success"
                onClick={() => setQuickSealModal({ open: true, email: '', password: '', totpSecret: '', recoveryEmail: '', batchText: '' })}
                title="直接填写或批量粘贴 Gmail 邮箱 + 密码 + 2FA 密钥，立即自动登录并永久固化"
              >
                <KeyRound className="h-3.5 w-3.5" /> Gmail 账密2FA登录固化
              </ActionBtn>

              <ActionBtn
                variant="primary"
                onClick={() => onboardAllGooglePlatforms(null, { forceRetry: true, interactiveHandoff: true })}
                loading={sealJobs.some((j) => j.mode === 'platform_onboard' && j.status === 'running')}
                title="严格仅使用「已永久固化」的 Gmail 账号自动登录全部 8 个平台；遇到 Cloudflare/hCaptcha/2FA/OAuth 确认自动拉起 :98 远程桌面供人工操作，实时及完成后输出每个平台的成功与失败账号明细"
              >
                <Globe className="h-3.5 w-3.5" /> 已固化号登录全平台
              </ActionBtn>

              <ActionBtn
                onClick={() => {
                  if (onboardMatrix.open) {
                    setOnboardMatrix((p) => ({ ...p, open: false }));
                  } else {
                    loadOnboardMatrix({ openPanel: true });
                  }
                }}
                loading={onboardMatrix.loading}
                title="查看当前所有已永久固化 Gmail 在 8 个平台的成功账号、失败账号与原因汇总，支持按平台或单账号一键拉起远程桌面补登"
              >
                <Layers className="h-3.5 w-3.5" /> 全平台入池汇总
              </ActionBtn>

              <ActionBtn
                variant="primary"
                onClick={() => sealAndSyncGmails(null, { verifyOnline: true })}
                loading={gmailBatch.sealingAll || sealJobs.some((j) => j.mode === 'seal_and_sync' && j.status === 'running' && (!j._target_emails || j._target_emails.length !== 1))}
                title="清理 4 池里的匿名 NID 空壳 Cookie，校验并永久固化全部有效 Gmail 到 Master Vault（v10 明文包 + 存活代理端口 + 4 池同步），下方输出实时日志"
              >
                <Lock className="h-3.5 w-3.5" /> 全部固化并同步 4 池
              </ActionBtn>

              <ActionBtn
                variant="primary"
                onClick={() => runBatchGmailKeepalive({ onlyStale: false })}
                loading={gmailBatch.running}
                title="对全部 Gmail 持久化目录发起保活探测（含自动账密/2FA 登录兜底），保持收件箱长期在线"
              >
                <ShieldCheck className="h-3.5 w-3.5" /> 全员保活 Gmail
              </ActionBtn>

              <ActionBtn
                variant="primary"
                onClick={runAccountSteward}
                loading={sealJobs.some((j) => j.mode === 'account_steward' && j.status === 'running')}
                title="立即运行账号管家：同步 4 池会话 + 采集 ThinkBook 与雷神本机 Chrome + HTTP 秒固化有效待固化 Gmail + 自动将已固化 Gmail 导入各平台（遇人机/手机确认安全停等）"
              >
                <Sparkles className="h-3.5 w-3.5" /> 立即运行管家巡检
              </ActionBtn>

              <ActionBtn
                onClick={() => setShowMoreGmailTools((v) => !v)}
                title="展开或收起低频维护选项（仅同步池 Cookie、仅补齐未登录）"
              >
                {showMoreGmailTools ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />} 更多工具
              </ActionBtn>
            </div>
          </div>

          {/* Always-visible Account Steward Automation Rules */}
          <div className="flex flex-wrap items-center gap-2 rounded-lg border border-emerald-500/25 bg-[#0d1422] px-3 py-2 text-[11px]">
            <span className="font-semibold text-emerald-300">🤖 定时管家策略:</span>
            <label
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-[#090d16] px-2.5 py-1 text-slate-200 cursor-pointer"
              title="开启后服务器将按设定间隔后台自动执行采集、固化、保活与全平台导入"
            >
              <input
                type="checkbox"
                checked={Boolean(keepaliveConfig.enabled)}
                disabled={gmailBatch.savingCfg}
                onChange={(e) => saveKeepaliveConfig({ enabled: e.target.checked })}
                className="rounded border-slate-600 bg-slate-900 accent-emerald-500"
              />
              <span>定时执行</span>
            </label>

            <select
              value={String(keepaliveConfig.interval_min || 30)}
              disabled={gmailBatch.savingCfg}
              onChange={(e) => saveKeepaliveConfig({ interval_min: Number(e.target.value) })}
              className="rounded-lg border border-slate-700 bg-[#090d16] px-2 py-1 text-slate-200 focus:border-cyan-500 focus:outline-none"
              title="设定定时管家的自动巡检周期"
            >
              <option value="5">每 5 分钟</option>
              <option value="15">每 15 分钟</option>
              <option value="30">每 30 分钟</option>
              <option value="60">每 1 小时</option>
              <option value="180">每 3 小时</option>
            </select>

            <label
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-[#090d16] px-2.5 py-1 text-slate-300 cursor-pointer"
              title="定期通过 DSH 抽取 ThinkBook 本机 Chrome 已登录 Google 账号（跳过已永久固化）"
            >
              <input
                type="checkbox"
                checked={keepaliveConfig.auto_harvest_thinkbook !== false}
                disabled={gmailBatch.savingCfg}
                onChange={(e) => saveKeepaliveConfig({ auto_harvest_thinkbook: e.target.checked })}
                className="rounded border-slate-600 bg-slate-900 accent-emerald-500"
              />
              <span>采集 ThinkBook Chrome</span>
            </label>

            <label
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-[#090d16] px-2.5 py-1 text-slate-300 cursor-pointer"
              title="定期自动扫描雷神服务器本机 Chrome 多轮廓中的已登录 Google 账号"
            >
              <input
                type="checkbox"
                checked={keepaliveConfig.auto_harvest_local_chrome !== false}
                disabled={gmailBatch.savingCfg}
                onChange={(e) => saveKeepaliveConfig({ auto_harvest_local_chrome: e.target.checked })}
                className="rounded border-slate-600 bg-slate-900 accent-emerald-500"
              />
              <span>采集雷神本机 Chrome</span>
            </label>

            <label
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-[#090d16] px-2.5 py-1 text-slate-300 cursor-pointer"
              title="对识别出的待固化账号优先走零浏览器 HTTP 校验，有效会话直接升格为已永久固化；有账密/2FA 则自动补登"
            >
              <input
                type="checkbox"
                checked={keepaliveConfig.auto_seal_staged !== false}
                disabled={gmailBatch.savingCfg}
                onChange={(e) => saveKeepaliveConfig({ auto_seal_staged: e.target.checked })}
                className="rounded border-slate-600 bg-slate-900 accent-amber-500"
              />
              <span>自动固化待完成账号</span>
            </label>

            <label
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-[#090d16] px-2.5 py-1 text-slate-300 cursor-pointer"
              title="已永久固化的 Gmail 账号自动派发登录并导入全部支持的 AI 平台账号池"
            >
              <input
                type="checkbox"
                checked={keepaliveConfig.auto_onboard_platforms !== false}
                disabled={gmailBatch.savingCfg}
                onChange={(e) => saveKeepaliveConfig({ auto_onboard_platforms: e.target.checked })}
                className="rounded border-slate-600 bg-slate-900 accent-cyan-500"
              />
              <span>已固化自动导入全平台</span>
            </label>
          </div>

          <div className="rounded-lg border border-emerald-500/20 bg-[#070b13] px-3 py-2 text-[10px] text-slate-300 space-y-1.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="font-semibold text-emerald-300">🛡️ 永不掉固化 & 人机双端零连坐护盾：</span>
                <span className="rounded border border-emerald-500/30 bg-emerald-500/10 px-1.5 py-0.5 text-emerald-200">1. 同国IP锁+代理时区指纹对齐</span>
                <span className="rounded border border-cyan-500/30 bg-cyan-500/10 px-1.5 py-0.5 text-cyan-200">2. 12h真实浏览器轮换+人机并发礼让</span>
                <span className="rounded border border-amber-500/30 bg-amber-500/10 px-1.5 py-0.5 text-amber-200">3. 无头OAuth风控熔断</span>
                <span className="rounded border border-teal-500/35 bg-teal-500/10 px-1.5 py-0.5 text-teal-200">
                  4. 独立SID脱钩 {dropInv.data?.coexistence_stats ? `${dropInv.data.coexistence_stats.independent_sid_count}/${dropInv.data.coexistence_stats.sealed_active_count}` : '已开启'} (防本地退登连坐)
                </span>
                <span className="rounded border border-indigo-500/35 bg-indigo-500/10 px-1.5 py-0.5 text-indigo-200">
                  5. 改密新旧双存 + ThinkBook免密回采
                </span>
                <span className="rounded border border-violet-500/30 bg-violet-500/10 px-1.5 py-0.5 text-violet-200">
                  6. IMAP应用密码直通 {dropInv.data?.coexistence_stats ? `(${dropInv.data.coexistence_stats.app_password_count}个)` : ''}
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                {(dropInv.data?.coexistence_stats?.shared_sid_count || 0) > 0 && (
                  <ActionBtn
                    size="xs"
                    variant="default"
                    loading={sealJobs.some((j) => j.mode === 'account_steward' && j.status === 'running')}
                    onClick={() => runDecoupleSharedSessions()}
                    title="对从本地 Chrome 导入的共享 SID 账号在隔离沙箱静默签发服务端独立 SID（失败自动丢弃沙箱，原在线会话零风险；成功后本地点退出登录也不影响服务器）"
                  >
                    🔗 无损脱钩共享SID ({dropInv.data.coexistence_stats.shared_decouple_ready_count || dropInv.data.coexistence_stats.shared_sid_count})
                  </ActionBtn>
                )}
                {(dropInv.data?.supplemented_emails || []).length > 0 && (
                  <span className="text-emerald-300">
                    🔄 已自动替补: {(dropInv.data.supplemented_emails || []).slice(-3).join(', ')}
                  </span>
                )}
              </div>
            </div>
          </div>

          {(gmailSummary.dropped_7d_count || 0) > 0 && (
            <div className="rounded-lg border border-rose-500/45 bg-rose-950/25 px-3 py-2.5 text-[11px] space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2 text-rose-100">
                  <AlertTriangle className="h-3.5 w-3.5 text-rose-400 shrink-0" />
                  <span className="font-semibold">
                    7天固化保护告警 & 根因调查工单：近 7 天累计固化 {gmailSummary.sealed_7d_total || 0} 个，当前在线保持 {gmailSummary.sealed_7d_active ?? gmailSummary.sealed ?? 0} 个，检测到 {gmailSummary.dropped_7d_count} 个掉出固化
                  </span>
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <ActionBtn
                    size="xs"
                    variant="default"
                    loading={dropInv.loading}
                    onClick={() => {
                      const nextOpen = !dropInv.open;
                      setDropInv((p) => ({ ...p, open: nextOpen }));
                      if (nextOpen) loadDropInvestigations();
                    }}
                  >
                    <Search className="h-3 w-3" /> {dropInv.open ? '收起根因调查' : '展开根因调查'}
                  </ActionBtn>
                  <ActionBtn
                    size="xs"
                    variant="default"
                    onClick={() => {
                      setScopeFilter('all');
                      setProviderFilter('gmail');
                      setCapFilter(capFilter === 'gmail_dropped_7d' ? 'all' : 'gmail_dropped_7d');
                    }}
                  >
                    {capFilter === 'gmail_dropped_7d' ? '显示全部邮箱' : `仅看掉固化 (${gmailSummary.dropped_7d_count})`}
                  </ActionBtn>
                  <ActionBtn
                    size="xs"
                    variant="success"
                    loading={sealJobs.some((j) => j.mode === 'account_steward' && j.status === 'running')}
                    onClick={() => runDropAutoHeal(gmailSummary.dropped_7d_emails || [])}
                    title="对具备账密+2FA的掉线号执行受控同国代理自动重登；若仍缺口则自动晋升待固化备用库存补充入池"
                  >
                    <Sparkles className="h-3 w-3" /> ⚡ 自动自愈 + 备用号替补
                  </ActionBtn>
                  <ActionBtn
                    size="xs"
                    variant="primary"
                    onClick={() => sealAndSyncGmails(gmailSummary.dropped_7d_emails || [], { verifyOnline: true })}
                    title="按顺序在远程桌面 (:98) 打开并重新验证/固化全部 7 天内掉线账号（自动预填密码/2FA）"
                  >
                    <Monitor className="h-3 w-3" /> 🖥 批量接入 :98 恢复 ({gmailSummary.dropped_7d_count})
                  </ActionBtn>
                </div>
              </div>

              {dropInv.open && Array.isArray(dropInv.data?.active_investigations) && dropInv.data.active_investigations.length > 0 ? (
                <div className="grid grid-cols-1 gap-2 lg:grid-cols-2">
                  {dropInv.data.active_investigations.map((inv) => (
                    <div key={inv.email} className="rounded-lg border border-rose-500/35 bg-[#090d16] p-2.5 space-y-1.5">
                      <div className="flex flex-wrap items-center justify-between gap-1.5">
                        <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                          <span className="font-mono font-semibold text-rose-100">{inv.email}</span>
                          <span className="rounded border border-amber-500/45 bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-medium text-amber-200">
                            {inv.root_cause_label || 'Google 会话需重验'}
                          </span>
                          {inv.pinned_proxy_port > 0 && (
                            <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-slate-300" title={inv.proxy_node}>
                              :{inv.pinned_proxy_port}{inv.original_country ? ` (${inv.original_country}锁)` : ''}
                            </span>
                          )}
                          <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-300">
                            {inv.has_password ? '有密码' : '缺密码'} · {inv.has_totp ? '有2FA' : '无2FA'}
                          </span>
                        </div>
                        <div className="flex items-center gap-1">
                          {inv.has_password && (
                            <ActionBtn
                              size="xs"
                              variant="default"
                              onClick={() => runDropAutoHeal([inv.email])}
                              title="对此账号单独尝试一次后台同国代理账密+2FA自动重登"
                            >
                              自动自愈
                            </ActionBtn>
                          )}
                          <ActionBtn
                            size="xs"
                            variant="primary"
                            onClick={() => sealAndSyncGmails([inv.email], { verifyOnline: true })}
                            title="立即弹出 :98 远程桌面画面，自动填好已存密码/2FA，您点一下人机/确认即永久恢复"
                          >
                            <Monitor className="h-3 w-3" /> 接入:98恢复
                          </ActionBtn>
                        </div>
                      </div>
                      <div className="text-[10px] text-slate-300 leading-relaxed">
                        <span className="text-rose-300 font-medium">取证诊断：</span>{inv.diagnosis}
                      </div>
                      {Array.isArray(inv.risk_platforms) && inv.risk_platforms.length > 0 && (
                        <div className="text-[10px] text-amber-200/90">
                          关联触发平台：{inv.risk_platforms.join(' · ')}
                        </div>
                      )}
                      {inv.auto_heal_last_at > 0 && (
                        <div className="text-[10px] text-cyan-200/90">
                          最近自动自愈 ({fmtAgo(inv.auto_heal_last_at)})：{inv.auto_heal_status === 'blocked_human_challenge' ? '停在 Google 人机/扫码确认，已保护性熔断等待 :98 人工点一次' : (inv.auto_heal_detail || inv.auto_heal_status)}
                        </div>
                      )}
                      <div className="text-[10px] text-emerald-300/95">
                        👉 建议处理：{inv.recommended_action}
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <div className="flex flex-wrap gap-1.5">
                  {(gmailSummary.dropped_7d_items || []).map((it) => (
                    <button
                      key={it.email}
                      type="button"
                      onClick={() => sealAndSyncGmails([it.email], { verifyOnline: true })}
                      className="inline-flex items-center gap-1 rounded border border-rose-500/40 bg-[#0c101b] px-2 py-0.5 text-[10px] text-rose-200 hover:border-amber-400/70 hover:text-amber-100 transition"
                      title={`上次固化: ${it.last_sealed_at ? fmtAgo(it.last_sealed_at) : '7天内'} · 原因: ${it.drop_reason || 'Google 后端会话过期/需在 :98 点一次确认'}（点击立即弹出远程桌面重固化）`}
                    >
                      <span>⚠️ {it.email}</span>
                      {it.last_sealed_at > 0 && <span className="text-slate-400">({fmtAgo(it.last_sealed_at)}固化)</span>}
                      <span className="text-cyan-300 font-medium">接入:98重固化→</span>
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}

          {showMoreGmailTools && (
            <div className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-800/90 bg-[#0d1320] px-3 py-2">
              <ActionBtn
                onClick={syncGmailProfilesOnly}
                loading={gmailBatch.syncing}
                title="把 Gemini Web / Google AI Mode / ChatGPT Web 已有目录 Cookie 反向同步到 Gmail 持久化配置（仅同步文件，不启动浏览器）"
              >
                <Layers className="h-3.5 w-3.5" /> 同步池 Cookie
              </ActionBtn>

              <ActionBtn
                variant="success"
                onClick={() => runBatchGmailKeepalive({ onlyStale: true })}
                loading={gmailBatch.running}
                title="仅对当前未在线/已过期的 Gmail 尝试复用 Cookie + 账密/2FA 自动重登，不碰已在线账号"
              >
                <Play className="h-3.5 w-3.5" /> 一键补齐未登录
              </ActionBtn>
            </div>
          )}

          {addEmailModal.open && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
          onClick={(e) => {
            if (e.target === e.currentTarget && !addEmailModal.saving) setAddEmailModal((p) => ({ ...p, open: false }));
          }}
        >
          <div className="w-full max-w-2xl rounded-xl border border-emerald-500/45 bg-[#090d16] p-5 text-xs space-y-3 shadow-2xl max-h-[90vh] overflow-y-auto">
            <div className="flex items-center justify-between border-b border-slate-800 pb-2.5">
              <div className="flex items-center gap-2 font-semibold text-sm text-slate-100">
                <Plus className="h-4 w-4 text-emerald-400" /> 新增邮箱到总账与凭证库（支持 Gmail / Outlook / iCloud / 自定义）
              </div>
              <button
                type="button"
                disabled={addEmailModal.saving}
                onClick={() => setAddEmailModal((p) => ({ ...p, open: false }))}
                className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
              >
                ✕
              </button>
            </div>
            <form
              className="space-y-3"
              onSubmit={(e) => {
                e.preventDefault();
                handleCreateEmail({ sealAfter: false });
              }}
            >
              <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
                <label className="space-y-1 md:col-span-2">
                  <span className="text-[11px] text-slate-400">邮箱地址（必填；若使用下方批量框可留空）</span>
                  <input
                    type="email"
                    value={addEmailModal.email}
                    onChange={(e) => setAddEmailModal((p) => ({ ...p, email: e.target.value }))}
                    placeholder="user@gmail.com / user@outlook.com / user@icloud.com"
                    className="w-full rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                  />
                </label>
                <label className="space-y-1">
                  <span className="text-[11px] text-slate-400">主登录密码 (Google / 账号通用)</span>
                  <input
                    type="password"
                    name="email_add_primary_password"
                    autoComplete="new-password"
                    data-lpignore="true"
                    data-1p-ignore="true"
                    value={addEmailModal.password}
                    onChange={(e) => setAddEmailModal((p) => ({ ...p, password: e.target.value }))}
                    placeholder="可选"
                    className="w-full rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                  />
                </label>
                <label className="space-y-1">
                  <span className="text-[11px] text-slate-400">邮箱独立密码 (如 Outlook 邮箱密码)</span>
                  <input
                    type="password"
                    name="email_add_mailbox_password"
                    autoComplete="new-password"
                    data-lpignore="true"
                    data-1p-ignore="true"
                    value={addEmailModal.email_password}
                    onChange={(e) => setAddEmailModal((p) => ({ ...p, email_password: e.target.value }))}
                    placeholder="可选"
                    className="w-full rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                  />
                </label>
                <label className="space-y-1">
                  <span className="text-[11px] text-slate-400">2FA TOTP 密钥 (Base32)</span>
                  <input
                    type="text"
                    value={addEmailModal.totp_secret}
                    onChange={(e) => setAddEmailModal((p) => ({ ...p, totp_secret: e.target.value }))}
                    placeholder="如 JBSWY3DPEHPK3PXP（自动生成实时 6 位动态码）"
                    className="w-full rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                  />
                </label>
                <label className="space-y-1">
                  <span className="text-[11px] text-slate-400">IMAP 应用专用密码 (用于直连收码)</span>
                  <input
                    type="password"
                    name="email_add_app_password"
                    autoComplete="new-password"
                    data-lpignore="true"
                    data-1p-ignore="true"
                    value={addEmailModal.app_password}
                    onChange={(e) => setAddEmailModal((p) => ({ ...p, app_password: e.target.value }))}
                    placeholder="可选（Apple/Google 16 位专用密码）"
                    className="w-full rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                  />
                </label>
                <label className="space-y-1">
                  <span className="text-[11px] text-slate-400">IMAP 主机 (可选)</span>
                  <input
                    type="text"
                    value={addEmailModal.imap_host}
                    onChange={(e) => setAddEmailModal((p) => ({ ...p, imap_host: e.target.value }))}
                    placeholder="imap.gmail.com / outlook.office365.com / imap.mail.me.com"
                    className="w-full rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                  />
                </label>
                <label className="space-y-1">
                  <span className="text-[11px] text-slate-400">IMAP SSL 端口</span>
                  <input
                    type="number"
                    value={addEmailModal.imap_port}
                    onChange={(e) => setAddEmailModal((p) => ({ ...p, imap_port: e.target.value }))}
                    className="w-full rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-slate-100 focus:border-emerald-500 focus:outline-none"
                  />
                </label>
                <label className="space-y-1">
                  <span className="text-[11px] text-slate-400">辅助验证邮箱 (可选)</span>
                  <input
                    type="text"
                    value={addEmailModal.recovery_email}
                    onChange={(e) => setAddEmailModal((p) => ({ ...p, recovery_email: e.target.value }))}
                    placeholder="可选"
                    className="w-full rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                  />
                </label>
                <label className="space-y-1">
                  <span className="text-[11px] text-slate-400">备注</span>
                  <input
                    type="text"
                    value={addEmailModal.note}
                    onChange={(e) => setAddEmailModal((p) => ({ ...p, note: e.target.value }))}
                    placeholder="管理备注"
                    className="w-full rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                  />
                </label>
              </div>
              <label className="block space-y-1">
                <span className="text-[11px] text-slate-400">或批量录入（每行一条：邮箱----密码----2FA密钥----辅助邮箱----备注）</span>
                <textarea
                  rows={3}
                  value={addEmailModal.batchText}
                  onChange={(e) => setAddEmailModal((p) => ({ ...p, batchText: e.target.value }))}
                  placeholder="user1@outlook.com----pass1----TOTP1----rec@example.com----备注&#10;user2@gmail.com----pass2----TOTP2"
                  className="w-full rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-[11px] text-slate-200 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                />
              </label>
              <div className="flex flex-wrap justify-end gap-2 pt-1">
                <ActionBtn type="button" disabled={addEmailModal.saving} onClick={() => setAddEmailModal((p) => ({ ...p, open: false }))}>
                  取消
                </ActionBtn>
                <ActionBtn type="submit" variant="success" loading={addEmailModal.saving}>
                  <Save className="h-3.5 w-3.5" /> 仅保存新增邮箱
                </ActionBtn>
                <ActionBtn
                  type="button"
                  variant="primary"
                  loading={addEmailModal.saving}
                  onClick={() => handleCreateEmail({ sealAfter: true })}
                  title="先保存凭证，并针对其中 Gmail 立即启动浏览器自动登录与永久固化"
                >
                  <Lock className="h-3.5 w-3.5" /> 保存并登录固化 (Gmail)
                </ActionBtn>
              </div>
            </form>
          </div>
        </div>
      )}

          {quickSealModal.open && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
          onClick={(e) => {
            if (e.target === e.currentTarget) setQuickSealModal((p) => ({ ...p, open: false }));
          }}
        >
          <div className="w-full max-w-2xl rounded-xl border border-emerald-500/45 bg-[#090d16] p-5 text-xs space-y-3 shadow-2xl">
            <div className="flex items-center justify-between border-b border-slate-800 pb-2.5">
              <div className="flex items-center gap-2 font-semibold text-sm text-slate-100">
                <KeyRound className="h-4 w-4 text-emerald-400" /> 输入 Gmail + 密码 + 2FA 自动登录并永久固化
              </div>
              <button
                type="button"
                onClick={() => setQuickSealModal((p) => ({ ...p, open: false }))}
                className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
              >
                ✕
              </button>
            </div>
            <form
              className="space-y-2.5"
              onSubmit={async (e) => {
                e.preventDefault();
                const batchRows = [];
                for (const raw of String(quickSealModal.batchText || '').split(/\r?\n/)) {
                  const ln = raw.trim();
                  if (!ln || ln.startsWith('#')) continue;
                  const parts = ln.includes('----')
                    ? ln.split('----').map((s) => s.trim())
                    : ln.split(/[\t,|]+/).map((s) => s.trim());
                  if (parts[0] && parts[0].includes('@')) {
                    batchRows.push({
                      email: parts[0],
                      password: parts[1] || '',
                      totp_secret: (parts[2] || '').replace(/\s+/g, ''),
                      recovery_email: parts[3] || '',
                    });
                  }
                }
                const em = quickSealModal.email.trim();
                if (!em && batchRows.length === 0) {
                  notify('请填写 Gmail 邮箱或批量行', 'warning');
                  return;
                }
                const _isUiToken = (v) => /^agui-[0-9a-f]{16,}$/i.test(String(v || '').trim());
                if (_isUiToken(quickSealModal.password) || batchRows.some((r) => _isUiToken(r.password))) {
                  notify('检测到控制台访问令牌 (agui-...) 被浏览器误填进 Google 密码栏，已拦截，请重新输入真实密码', 'error');
                  return;
                }
                const emails = batchRows.length > 0 ? batchRows.map((r) => r.email) : [em];
                setQuickSealModal((p) => ({ ...p, open: false }));
                try {
                  const res = await apiFetch('/api/emails/gmail/seal-job', {
                    method: 'POST',
                    body: JSON.stringify({
                      mode: 'seal_and_sync',
                      emails,
                      verify_online: true,
                      propagate_pools: true,
                      clean_shells: true,
                      auto_login: true,
                      interactive_handoff: true,
                      manual_wait_sec: 0,
                      ...(quickSealModal.password ? { password: quickSealModal.password } : {}),
                      ...(quickSealModal.totpSecret.trim() ? { totp_secret: quickSealModal.totpSecret.trim() } : {}),
                      ...(quickSealModal.recoveryEmail.trim() ? { recovery_email: quickSealModal.recoveryEmail.trim() } : {}),
                      ...(batchRows.length > 0 ? { gmail_accounts: batchRows } : {}),
                    }),
                  });
                  if (res?.job?.job_id) {
                    upsertSealJob({ ...res.job, _target_emails: emails });
                    notify(`已启动 ${emails.join(', ')} 账密+2FA 自动登录与固化（遇验证将打开 :98 并保持开启）`, 'info');
                  }
                } catch (err) {
                  notify(`启动 Gmail 登录固化失败: ${err.message}`, 'error');
                }
              }}
            >
              <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                <input
                  type="email"
                  value={quickSealModal.email}
                  onChange={(e) => setQuickSealModal((p) => ({ ...p, email: e.target.value }))}
                  placeholder="Gmail 邮箱 (如 user@gmail.com)"
                  className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                />
                <input
                  type="password"
                  name="quick_seal_google_password"
                  autoComplete="new-password"
                  data-lpignore="true"
                  data-1p-ignore="true"
                  value={quickSealModal.password}
                  onChange={(e) => setQuickSealModal((p) => ({ ...p, password: e.target.value }))}
                  placeholder="Google 密码"
                  className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                />
                <input
                  type="text"
                  value={quickSealModal.totpSecret}
                  onChange={(e) => setQuickSealModal((p) => ({ ...p, totpSecret: e.target.value }))}
                  placeholder="2FA TOTP 密钥 (Base32)"
                  className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                />
                <input
                  type="text"
                  value={quickSealModal.recoveryEmail}
                  onChange={(e) => setQuickSealModal((p) => ({ ...p, recoveryEmail: e.target.value }))}
                  placeholder="辅助验证邮箱 (可选)"
                  className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                />
              </div>
              <textarea
                rows={3}
                value={quickSealModal.batchText}
                onChange={(e) => setQuickSealModal((p) => ({ ...p, batchText: e.target.value }))}
                placeholder="或批量每行一条：邮箱----密码----2FA密钥----辅助邮箱"
                className="w-full rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-[11px] text-slate-200 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
              />
              <div className="flex justify-end gap-2">
                <ActionBtn type="submit" variant="success">
                  <Lock className="h-3.5 w-3.5" /> 立即自动登录并永久固化
                </ActionBtn>
                <ActionBtn type="button" onClick={() => setQuickSealModal((p) => ({ ...p, open: false }))}>
                  取消
                </ActionBtn>
              </div>
            </form>
          </div>
        </div>
      )}

      {onboardMatrix.open && onboardMatrix.data?.platform_summary && (
        <PlatformOnboardSummaryBoard
          title={`全平台固化 Gmail 入池总览（已永久固化 ${onboardMatrix.data.sealed_emails_count || 0} 个 Gmail × ${(onboardMatrix.data.platforms || []).length} 个平台）`}
          platformSummary={onboardMatrix.data.platform_summary}
          googleMediaSplit={onboardMatrix.data.google_media_split}
          onRetryPlatform={(poolId, emails) => onboardAllGooglePlatforms(emails, { forceRetry: true, platforms: [poolId], interactiveHandoff: true })}
          onOpenPool={onSwitchPool}
          onClose={() => setOnboardMatrix((p) => ({ ...p, open: false }))}
        />
      )}

      {sealJobs.length > 0 && (
            <div ref={sealPanelRef} id="gmail-seal-job-panel" className="space-y-2.5">
              {sealJobs.length > 1 && (
                <div className="flex items-center justify-between px-1 text-[11px] text-slate-400">
                  <span>
                    并发固化任务 ({sealJobs.filter((x) => x.status === 'running').length} 个运行中 / 共 {sealJobs.length} 个)
                  </span>
                  {sealJobs.some((x) => x.status !== 'running') && (
                    <button
                      type="button"
                      onClick={() => setSealJobs((prev) => prev.filter((x) => x.status === 'running'))}
                      className="text-slate-400 hover:text-slate-100 underline"
                    >
                      清空已完成
                    </button>
                  )}
                </div>
              )}
              {sealJobs.map((sj) => {
                const phase = sj.handoff_phase || 'waiting_human';
                const isQueued = phase === 'queued';
                const isLaunching = phase === 'launching';
                const isResuming = phase === 'resuming';
                const isSaving = phase === 'saving';
                const items = Array.isArray(sj.result?.items) ? sj.result.items : [];
                const okSeal = sj.status === 'done' && (sj.error_count || 0) === 0 && (
                  sj.mode === 'thinkbook_batch' ? (sj.imported_count || 0) > 0 : (sj.sealed_count || 0) > 0
                );
                const firstErr = sj.error || (items.find((x) => x?.verify_error)?.verify_error) || '未能进入 Gmail 收件箱或未完成 4 要素永久固化，请展开日志查看';
                const targetLbl = sj.handoff_email || (Array.isArray(sj._target_emails) && sj._target_emails[0]) || (items.length === 1 ? items[0]?.email : '');
                return (
                  <div
                    key={sj.job_id}
                    id={`seal-job-${sj.job_id}`}
                    className={`rounded-lg border p-3 text-[11px] space-y-2.5 ${
                      sj.handoff_required && sj.status === 'running' && !isQueued
                        ? 'border-amber-400/70 bg-amber-950/20 shadow-[0_0_24px_rgba(245,158,11,0.12)]'
                        : 'border-cyan-500/35 bg-[#0e1422]'
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2 text-slate-200">
                        <Terminal className="h-3.5 w-3.5 text-cyan-300" />
                        <span className="font-medium">
                          {sj.mode === 'account_steward' ? '账号管家全自动巡检（采集→固化→全平台导入）' : sj.mode === 'thinkbook_batch' ? 'ThinkBook Chrome 采集固化' : sj.mode === 'platform_onboard' ? `全平台 Gmail SSO 入池${targetLbl ? ` · ${targetLbl}` : ''}` : `Gmail 永久固化 & 4 池同步${targetLbl ? ` · ${targetLbl}` : ''}`}{sj.mode === 'account_steward' ? '' : ` (${sj.done_count || 0}/${sj.total || 0})`}
                        </span>
                        <StatusBadge
                          status={
                            sj.status === 'running'
                              ? 'limited'
                              : sj.mode === 'account_steward'
                              ? (sj.status === 'error' ? 'invalid' : 'ok')
                              : sj.mode === 'platform_onboard'
                              ? (sj.status === 'error' || sj.status === 'cancelled'
                                  ? 'invalid'
                                  : (sj.failed_count || 0) > 0
                                  ? ((sj.ok_count || 0) > 0 ? 'limited' : 'invalid')
                                  : 'ok')
                              : (sj.status === 'error' || (sj.error_count || 0) > 0 || (sj.mode !== 'thinkbook_batch' && (sj.total || 0) > 0 && (sj.sealed_count || 0) === 0))
                              ? 'invalid'
                              : 'ok'
                          }
                        />
                        {sj.mode === 'account_steward' ? (
                          <>
                            <span className="text-emerald-300 tabular-nums">已永久固化 {sj.result?.sealed_total ?? 0}/{sj.result?.gmail_total ?? 0}</span>
                            {Number(sj.result?.http_promoted || 0) > 0 && (
                              <span className="text-cyan-300 tabular-nums">HTTP秒固化 +{sj.result.http_promoted}</span>
                            )}
                            {Number(sj.result?.harvest_imported || 0) + Number(sj.result?.harvest_local_imported || 0) > 0 && (
                              <span className="text-amber-300 tabular-nums">采集导入 +{Number(sj.result?.harvest_imported || 0) + Number(sj.result?.harvest_local_imported || 0)}</span>
                            )}
                            {sj.result?.onboard_scheduled && (
                              <span className="text-cyan-200 tabular-nums">已派发全平台导入</span>
                            )}
                          </>
                        ) : sj.mode === 'thinkbook_batch' ? (
                          <span className="text-emerald-300 tabular-nums">导入/保留 {sj.imported_count || 0}</span>
                        ) : sj.mode === 'platform_onboard' ? (
                          <>
                            <span className="text-emerald-300 tabular-nums">成功 {sj.ok_count || 0}</span>
                            {(sj.failed_count || 0) > 0 && (
                              <span className="text-rose-300 tabular-nums">失败/待处理 {sj.failed_count}</span>
                            )}
                            {sj.current_pool && sj.status === 'running' && (
                              <span className="rounded bg-cyan-500/15 px-1.5 py-0.5 font-mono text-[10px] text-cyan-200">
                                当前: {sj.current_pool}{sj.current_account ? `/${sj.current_account}` : ''}
                              </span>
                            )}
                          </>
                        ) : (
                          <span className="text-emerald-300 tabular-nums">已固化 {sj.sealed_count || 0}</span>
                        )}
                        {sj.mode !== 'platform_onboard' && (sj.error_count || 0) > 0 && (
                          <span className="text-rose-300 tabular-nums">未固化/异常 {sj.error_count}</span>
                        )}
                      </div>
                      <div className="flex items-center gap-2">
                        {sj.total > 0 && (
                          <div className="w-36 h-1.5 rounded-full bg-slate-800 overflow-hidden">
                            <div
                              className="h-full bg-cyan-400 transition-all duration-300"
                              style={{ width: `${Math.min(100, Math.round(((sj.done_count || 0) / sj.total) * 100))}%` }}
                            />
                          </div>
                        )}
                        {sj.status === 'running' && (
                          <ActionBtn size="xs" variant="danger" onClick={() => cancelSealJob(sj.job_id)}>
                            取消
                          </ActionBtn>
                        )}
                        <button
                          type="button"
                          onClick={() => {
                            if (sj.status === 'running') cancelSealJob(sj.job_id);
                            setSealJobs((prev) => prev.filter((x) => x.job_id !== sj.job_id));
                          }}
                          className="rounded px-1.5 py-0.5 text-[10px] text-slate-400 hover:bg-slate-800 hover:text-slate-100"
                          title="关闭此任务日志面板"
                        >
                          关闭
                        </button>
                      </div>
                    </div>
                    {(sj.logs || []).length > 0 && (
                      <details open={sj.status === 'running' || sj.status === 'error' || (sj.error_count || 0) > 0 || (sj.logs || []).length <= 30}>
                        <summary className="cursor-pointer text-slate-400">实时执行日志 ({sj.logs.length} 条)</summary>
                        <AutoScrollPre
                          text={sj.logs.join('\n')}
                          className="mt-1.5 max-h-44 overflow-auto rounded bg-[#070a12] p-2 font-mono text-[10px] text-slate-300 whitespace-pre-wrap"
                        />
                      </details>
                    )}
                    {sj.status === 'running' && sj.handoff_required && isQueued && (
                      <RecoveryQueueBanner
                        job={sj}
                        selfLabel={targetLbl || sj.handoff_email}
                        preemptBusy={preemptingSealJobId === sj.job_id}
                        onPreempt={preemptSealHandoffJob}
                        onCancel={() => cancelSealJob(sj.job_id)}
                      />
                    )}
                    {sj.status === 'running' && sj.handoff_required && !isQueued && (
                      <div className={`rounded-xl border p-3 space-y-2.5 ${
                        isSaving
                          ? 'border-emerald-500/60 bg-emerald-950/20'
                          : (isResuming || isLaunching)
                          ? 'border-cyan-400/65 bg-cyan-950/20'
                          : 'border-amber-500/50 bg-[#070a12]'
                      }`}>
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className={`flex items-center gap-2 text-xs font-semibold ${
                            isSaving ? 'text-emerald-200' : (isResuming || isLaunching) ? 'text-cyan-200' : 'text-amber-200'
                          }`}>
                            <AlertTriangle className={`h-4 w-4 shrink-0 ${
                              isSaving ? 'text-emerald-400' : (isResuming || isLaunching) ? 'text-cyan-400 animate-pulse' : 'text-amber-400'
                            }`} />
                            <span>
                              {isSaving
                                ? (sj.handoff_reason || '✅ 已登录收件箱，正在写入永久固化并同步 4 池，请稍候 3~8 秒...')
                                : isLaunching
                                ? (sj.handoff_reason || '🖥 正在远程桌面 (:98) 启动 Chrome 打开 Gmail，若遇登录/人机验证可直接在此画面操作...')
                                : isResuming
                                ? (sj.handoff_reason || '🔄 已检测到验证通过，正在自动填写已保存密码 / 2FA 并登录，请稍候...')
                                : `👉 最后一步请您操作：${sj.handoff_reason || '请在下方画面点击确认或输入完成验证，完成后将自动续接并固化'}`}
                            </span>
                            {!isSaving && !isResuming && (sj.handoff_deadline_at > 0 || sj.handoff_remaining_sec > 0) && (() => {
                              const rem = sj.handoff_deadline_at > 0
                                ? Math.max(0, Number(sj.handoff_deadline_at) - Number(nowSec || Math.floor(Date.now() / 1000)))
                                : Math.max(0, Number(sj.handoff_remaining_sec || 0));
                              const mm = String(Math.floor(rem / 60)).padStart(2, '0');
                              const ss = String(Math.floor(rem % 60)).padStart(2, '0');
                              return (
                                <span className={`inline-flex items-center gap-1 rounded px-2 py-0.5 font-mono text-[11px] tabular-nums ${
                                  rem <= 60 ? 'bg-rose-500/25 text-rose-200 animate-pulse' : 'bg-amber-500/20 text-amber-100'
                                }`}>
                                  <Clock className="h-3 w-3" /> 剩余 {mm}:{ss}
                                </span>
                              );
                            })()}
                          </div>
                          {!isSaving && (
                            <div className="flex flex-wrap items-center gap-1.5">
                              {sj.handoff_email && (
                                <ActionBtn size="xs" onClick={() => sendHandoffInputToDesktop('email', sj.handoff_email, sj.handoff_target || 'recovery', sj.job_id)}>
                                  填邮箱+回车
                                </ActionBtn>
                              )}
                              {sj.has_password && (
                                <>
                                  <ActionBtn size="xs" variant="primary" onClick={() => sendHandoffInputToDesktop('password', sj.handoff_email, sj.handoff_target || 'recovery', sj.job_id)}>
                                    <KeyRound className="h-3 w-3" /> 填密码+回车
                                  </ActionBtn>
                                  <ActionBtn size="xs" onClick={() => sendHandoffInputToDesktop('password_only', sj.handoff_email, sj.handoff_target || 'recovery', sj.job_id)} title="仅将密码精准填入页面密码框但不回车提交（适合带图片验证码同页的场景）">
                                    仅填密码
                                  </ActionBtn>
                                </>
                              )}
                              {sj.has_totp && (
                                <ActionBtn size="xs" variant="success" onClick={() => sendHandoffInputToDesktop('totp', sj.handoff_email, sj.handoff_target || 'recovery', sj.job_id)}>
                                  填 2FA 码+回车
                                </ActionBtn>
                              )}
                              <ActionBtn size="xs" onClick={() => sendHandoffInputToDesktop('enter', '', sj.handoff_target || 'recovery', sj.job_id)}>
                                回车继续
                              </ActionBtn>
                              <ActionBtn size="xs" variant="success" onClick={() => sendHandoffInputToDesktop('complete', sj.handoff_email, sj.handoff_target || 'recovery', sj.job_id)}>
                                我已完成·检测保存
                              </ActionBtn>
                              {sj.mode === 'platform_onboard' && (
                                <ActionBtn size="xs" onClick={() => sendHandoffInputToDesktop('extend_timeout', sj.handoff_email, sj.handoff_target || 'recovery', sj.job_id)} title="延长当前确认等待倒计时 5 分钟">
                                  <Clock className="h-3 w-3" /> 延长 +5m
                                </ActionBtn>
                              )}
                              {sj.mode === 'platform_onboard' && (
                                <ActionBtn size="xs" onClick={() => sendHandoffInputToDesktop('skip_and_next', sj.handoff_email, sj.handoff_target || 'recovery', sj.job_id)} title="跳过当前卡住的平台账号，继续自动导入下一个平台/账号">
                                  跳过此项·继续下一个
                                </ActionBtn>
                              )}
                              {onOpenRemoteDesktop && (
                                <ActionBtn
                                  size="xs"
                                  onClick={() =>
                                    onOpenRemoteDesktop({
                                      target: sj.handoff_target || 'recovery',
                                      pool: sj.handoff_pool || '__email__',
                                      account: sj.handoff_account || sj.handoff_email,
                                      email: sj.handoff_email,
                                    })
                                  }
                                  title="切换到独立大屏远程桌面标签页操作 :98"
                                >
                                  <Monitor className="h-3 w-3" /> 全屏远程桌面
                                </ActionBtn>
                              )}
                              <ActionBtn size="xs" variant="danger" onClick={() => cancelSealJob(sj.job_id, sj.mode)}>
                                关闭窗口
                              </ActionBtn>
                            </div>
                          )}
                        </div>
                        {!isSaving && (
                          <div className="w-full">
                            <RemoteDesktopViewer
                              key={`${sj.job_id}:${sj.handoff_target || 'recovery'}`}
                              active={isActive}
                              target={sj.handoff_target || 'recovery'}
                              lockedTarget={String(sj.handoff_target || '').startsWith('vdesk:')}
                              hideTargetBar={String(sj.handoff_target || '').startsWith('vdesk:')}
                              onClose={() => cancelSealJob(sj.job_id)}
                            />
                          </div>
                        )}
                      </div>
                    )}
                    {sj.mode === 'platform_onboard' && Array.isArray(sj.platform_summary || sj.result?.platform_summary) && (sj.platform_summary || sj.result?.platform_summary).some((p) => (p.total_count || 0) > 0) && (
                      <PlatformOnboardSummaryBoard
                        compact
                        title={sj.status === 'running' ? '实时各平台导入成功 / 失败明细' : `本次全平台导入完成汇总（成功 ${sj.ok_count || 0} / 共 ${sj.done_count || 0} 项）`}
                        platformSummary={sj.platform_summary || sj.result?.platform_summary || []}
                        onRetryPlatform={sj.status !== 'running' ? (poolId, emails) => onboardAllGooglePlatforms(emails, { forceRetry: true, platforms: [poolId], interactiveHandoff: true }) : null}
                        onOpenPool={onSwitchPool}
                      />
                    )}
                    {sj.status !== 'running' && sj.mode !== 'platform_onboard' && (
                      okSeal ? (
                        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-emerald-500/50 bg-emerald-950/25 px-3 py-2.5 text-xs text-emerald-100">
                          <div>
                            <div className="font-semibold text-emerald-200">
                              ✅ 验证并永久固化成功！（已固化 {sj.sealed_count || 0}/{sj.total || 0} 个 · 清理空壳 {sj.result?.shells_cleaned ?? 0} 个）
                            </div>
                            {items.length > 0 && (
                              <div className="mt-1 text-[11px] text-emerald-200/80">
                                {items.slice(0, 3).map((it) => `${it.email}: ${it.seal_label} (端口 :${it.pinned_proxy_port || '-'} · 已同步 ${(it.synced_pools || []).length} 个池)`).join(' | ')}
                              </div>
                            )}
                          </div>
                        </div>
                      ) : (
                        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-500/55 bg-rose-950/25 px-3 py-2.5 text-xs text-rose-100">
                          <div className="min-w-0 flex-1">
                            <div className="font-semibold text-rose-200">
                              ❌ 验证固化未成功（已固化 {sj.sealed_count || 0}/{sj.total || 0}）
                            </div>
                            <div className="mt-0.5 text-[11px] text-rose-200/90 break-words">{firstErr}</div>
                          </div>
                          {targetLbl && (
                            <div className="flex flex-wrap items-center gap-1.5">
                              <ActionBtn
                                size="xs"
                                variant="success"
                                onClick={() => openEmailInRemoteDesktop(targetLbl, { target: 'recovery', url: 'https://mail.google.com/mail/u/0/#inbox' })}
                                title="直接在远程桌面 (:98) 打开此账号的持久化 Chrome 窗口手动查看或登录"
                              >
                                <Monitor className="h-3 w-3" /> 远程桌面(:98)打开
                              </ActionBtn>
                              <ActionBtn size="xs" variant="primary" onClick={() => sealAndSyncGmails([targetLbl])}>
                                <RefreshCw className="h-3 w-3" /> 重新验证此账号
                              </ActionBtn>
                            </div>
                          )}
                        </div>
                      )
                    )}
                  </div>
                );
              })}
            </div>
          )}

          {gmailBatch.job && (
            <div className="rounded-lg border border-slate-800 bg-[#0e1422] p-2.5 text-[11px] space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2 text-slate-200">
                  <span className="font-medium">
                    Gmail 批量保活 ({gmailBatch.job.done_count || 0}/{gmailBatch.job.total || 0})
                  </span>
                  <StatusBadge
                    status={gmailBatch.job.status === 'done' ? 'ok' : (gmailBatch.job.status === 'error' ? 'invalid' : 'limited')}
                  />
                  <span className="text-emerald-300 tabular-nums">在线 {gmailBatch.job.logged_in_count || 0}</span>
                  {(gmailBatch.job.needs_manual_count || 0) > 0 && (
                    <span className="text-amber-300 tabular-nums">需人工 {gmailBatch.job.needs_manual_count}</span>
                  )}
                  {(gmailBatch.job.error_count || 0) > 0 && (
                    <span className="text-rose-300 tabular-nums">失败 {gmailBatch.job.error_count}</span>
                  )}
                </div>
                {gmailBatch.job.total > 0 && (
                  <div className="w-40 h-1.5 rounded-full bg-slate-800 overflow-hidden">
                    <div
                      className="h-full bg-emerald-500 transition-all duration-300"
                      style={{ width: `${Math.min(100, Math.round(((gmailBatch.job.done_count || 0) / gmailBatch.job.total) * 100))}%` }}
                    />
                  </div>
                )}
              </div>
              {(gmailBatch.job.logs || []).length > 0 && (
                <details open={gmailBatch.job.status === 'running'}>
                  <summary className="cursor-pointer text-slate-400">执行日志 ({gmailBatch.job.logs.length} 条)</summary>
                  <pre className="mt-1.5 max-h-36 overflow-auto rounded bg-[#070a12] p-2 font-mono text-[10px] text-slate-300 whitespace-pre-wrap">
                    {gmailBatch.job.logs.join('\n')}
                  </pre>
                </details>
              )}
            </div>
          )}
        </div>

        {/* Scope selector + Provider Category Cards */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/80 pt-3">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-[11px] text-slate-500 mr-1">视图范围:</span>
            {[
              ['pooled', `在用账号池 (${summary.pooled})`],
              ['all', `全部邮箱 (${summary.total})`],
              ['unpooled', `仅未入池/Cursor库存 (${summary.unpooled})`],
            ].map(([id, lbl]) => (
              <button
                key={id}
                type="button"
                onClick={() => setScopeFilter(id)}
                className={`rounded-lg border px-2.5 py-1 text-[11px] font-medium transition tabular-nums ${
                  scopeFilter === id
                    ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-200'
                    : 'border-slate-800 bg-[#090d16] text-slate-400 hover:border-slate-700 hover:text-slate-200'
                }`}
              >
                {lbl}
              </button>
            ))}
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {[
              ['all', `全部域名 (${scopedCounts.prov.all})`],
              ['gmail', `Gmail (${scopedCounts.prov.gmail})`],
              ['outlook', `Outlook / MS (${scopedCounts.prov.outlook})`],
              ['icloud', `iCloud (${scopedCounts.prov.icloud})`],
              ...(scopedCounts.prov.other > 0 ? [['other', `其他 (${scopedCounts.prov.other})`]] : []),
            ].map(([id, lbl]) => (
              <button
                key={id}
                type="button"
                onClick={() => setProviderFilter(id)}
                className={`rounded-lg border px-2.5 py-1 text-[11px] font-medium transition tabular-nums ${
                  providerFilter === id
                    ? 'border-emerald-500/60 bg-emerald-500/15 text-emerald-200'
                    : 'border-slate-800 bg-[#090d16] text-slate-400 hover:border-slate-700 hover:text-slate-200'
                }`}
              >
                {lbl}
              </button>
            ))}
          </div>
        </div>

        {/* Search, Capability Filter & Sort */}
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
              <input
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="搜索邮箱 / 池槽位 / 辅助邮箱 / 备注..."
                className="w-72 rounded-lg border border-slate-700 bg-[#090d16] py-1.5 pl-8 pr-3 text-xs text-slate-100 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none"
              />
            </div>

            <div className="flex flex-wrap gap-1.5">
              {[
                ['all', `全部 (${scopedEmails.length})`],
                ['gmail_sealed', `🔒 已永久固化 (${scopedCounts.gmailSealed})`],
                ['gmail_sealed_7d', `📅 7天已固化 (${scopedCounts.gmailSealed7d})`],
                ...(scopedCounts.gmailDropped7d > 0 ? [['gmail_dropped_7d', `⚠️ 7天掉固化 (${scopedCounts.gmailDropped7d})`]] : []),
                ['gmail_unsealed', `未完成固化 (${scopedCounts.gmailUnsealed})`],
                ['gmail_logged_in', `Gmail 在线 (${scopedCounts.gmailOnline})`],
                ['gmail_need_manual', `Gmail 需人工 (${scopedCounts.gmailNeedManual})`],
                ['has_2fa', `已配 2FA (${scopedCounts.twofa})`],
                ['otp_ready', `可读取邮件/码 (${scopedCounts.otp})`],
                ['abnormal', `含异常槽位 (${scopedCounts.abnormal})`],
                ['no_2fa', '缺 2FA'],
              ].map(([id, lbl]) => (
                <button
                  key={id}
                  type="button"
                  onClick={() => setCapFilter(id)}
                  className={`rounded-md border px-2.5 py-1 text-[11px] font-medium tabular-nums ${
                    capFilter === id
                      ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-200'
                      : 'border-slate-800 text-slate-400 hover:text-slate-200'
                  }`}
                >
                  {lbl}
                </button>
              ))}
            </div>
          </div>

          <label className="flex items-center gap-1.5 text-[11px] text-slate-400">
            <ArrowUpDown className="h-3.5 w-3.5" /> 排序
            <select
              value={sortBy}
              onChange={(e) => setSortBy(e.target.value)}
              className="rounded-lg border border-slate-700 bg-[#090d16] px-2 py-1 text-[11px] text-slate-100 focus:border-cyan-500 focus:outline-none"
            >
              <option value="default">默认（在用 + 2FA 优先）</option>
              <option value="2fa_first">2FA 已配置优先</option>
              <option value="pools_desc">关联池数量 ↓</option>
              <option value="turns_desc">24h 总调用 ↓</option>
              <option value="email">邮箱字母 A→Z</option>
              <option value="provider">服务商分类</option>
            </select>
          </label>
        </div>
      </div>

      {/* Main Email Directory Table */}
      <div className="overflow-hidden rounded-xl border border-slate-800 bg-[#0e1422]">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 bg-[#0b101b] text-slate-400">
              <tr>
                <th className="px-2.5 py-2.5 font-medium">邮箱账号 / 服务商 / 辅助信息</th>
                <th className="px-2.5 py-2.5 font-medium">关联账号池与状态</th>
                <th className="px-2.5 py-2.5 font-medium">2FA 实时动态码</th>
                <th className="px-2.5 py-2.5 font-medium">凭证与收码能力</th>
                <th className="px-2.5 py-2.5 text-right font-medium">管理与取码</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {filteredEmails.map((row) => {
                const liveTotp = getLiveTotp(row);
                const provCls = PROVIDER_BADGE[row.provider] || PROVIDER_BADGE.other;
                const otpCaps = row.otp_capabilities || {};
                return (
                  <tr key={row.canonical_email} className="align-top transition hover:bg-slate-800/35">
                    {/* Col 1: Email & metadata */}
                    <td className="px-2.5 py-2.5 max-w-[210px]">
                      <div className="flex items-center gap-1.5">
                        <span className={`rounded border px-1.5 py-0.5 text-[10px] font-medium uppercase ${provCls}`}>
                          {row.provider}
                        </span>
                        <span className="font-mono font-medium text-slate-100 select-all break-all">
                          {row.canonical_email}
                        </span>
                        <button
                          type="button"
                          onClick={() => copyValue(`em:${row.canonical_email}`, row.canonical_email, '邮箱')}
                          title="复制邮箱"
                          className="rounded p-0.5 text-slate-500 hover:bg-slate-800 hover:text-cyan-300"
                        >
                          {copiedId === `em:${row.canonical_email}` ? <Check className="h-3 w-3 text-emerald-400" /> : <Copy className="h-3 w-3" />}
                        </button>
                      </div>
                      {row.raw_emails && row.raw_emails.some((x) => x.toLowerCase() !== row.canonical_email) && (
                        <div className="mt-1 flex flex-wrap gap-1 text-[10px] text-slate-400">
                          <span className="text-slate-500">原始写法:</span>
                          {row.raw_emails
                            .filter((x) => x.toLowerCase() !== row.canonical_email)
                            .map((raw) => (
                              <span key={raw} className="rounded bg-slate-900 px-1.5 py-0.5 font-mono text-slate-300">
                                {raw}
                              </span>
                            ))}
                        </div>
                      )}
                      {row.recovery_email && (
                        <div className="mt-1 text-[11px] text-slate-400">
                          辅助邮箱: <span className="font-mono text-slate-300">{row.recovery_email}</span>
                        </div>
                      )}
                      {row.note && (
                        <div className="mt-1 max-w-xs truncate text-[11px] text-slate-500" title={row.note}>
                          备注: {row.note}
                        </div>
                      )}
                      {row.vault?.proxy_port > 0 && (
                        <div className="mt-1 inline-flex items-center gap-1 rounded border border-cyan-500/25 bg-cyan-500/10 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300">
                          Vault :{row.vault.proxy_port} {row.vault.proxy_node ? `(${row.vault.proxy_node})` : ''}
                        </div>
                      )}
                    </td>

                    {/* Col 2: Bound Pools */}
                    <td className="px-2.5 py-2.5 max-w-[195px]">
                      {row.bindings && row.bindings.length > 0 ? (
                        <div className="flex flex-wrap gap-1.5">
                          {row.bindings.map((b, bIdx) => (
                            <button
                              key={`${b.pool}:${b.account}:${bIdx}`}
                              type="button"
                              onClick={() => onSwitchPool && onSwitchPool(b.pool)}
                              title={`点击前往 ${b.pool_label} (${b.account}) · 状态: ${b.status}${b.detail ? ` | ${b.detail}` : ''}`}
                              className={`inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[11px] transition hover:brightness-110 ${
                                b.active
                                  ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-200'
                                  : b.group === 'invalid'
                                    ? 'border-rose-500/35 bg-rose-500/10 text-rose-200'
                                    : b.group === 'limited'
                                      ? 'border-amber-500/35 bg-amber-500/10 text-amber-200'
                                      : b.group === 'disabled'
                                        ? 'border-slate-700 bg-slate-900 text-slate-500'
                                        : 'border-emerald-500/30 bg-emerald-500/10 text-emerald-200'
                              }`}
                            >
                              <span className="font-medium">{POOL_SHORT_LABEL[b.pool] || b.pool}</span>
                              <span className="font-mono text-[10px] opacity-80">{b.account}</span>
                              <span className="text-[10px] opacity-75">· {b.status}</span>
                            </button>
                          ))}
                        </div>
                      ) : (
                        <span className="inline-flex items-center gap-1 rounded border border-slate-800 bg-slate-900/70 px-2 py-0.5 text-[11px] text-slate-500">
                          <Layers className="h-3 w-3" /> 独立凭证库（未绑池）
                        </span>
                      )}
                      {row.turns_24h > 0 && (
                        <div className="mt-1 text-[10px] text-slate-400 tabular-nums">24h 合计调用: {row.turns_24h} 轮</div>
                      )}
                    </td>

                    {/* Col 3: Live 2FA Code inline! */}
                    <td className="px-2.5 py-2.5 w-[158px]">
                      {liveTotp ? (
                        <div className="space-y-1.5 rounded-lg border border-emerald-500/30 bg-[#070a12] px-2.5 py-2">
                          <div className="flex items-center justify-between gap-2">
                            <span className="whitespace-nowrap font-mono text-base font-bold tracking-wider text-emerald-300 tabular-nums select-all">
                              {fmtTotp(liveTotp.code)}
                            </span>
                            <div className="flex items-center gap-1">
                              <span
                                className={`rounded px-1.5 py-0.5 font-mono text-[10px] tabular-nums ${
                                  liveTotp.rem <= 5 ? 'bg-rose-500/20 text-rose-300' : 'bg-slate-800 text-slate-300'
                                }`}
                              >
                                {liveTotp.rem}s
                              </span>
                              <button
                                type="button"
                                onClick={() => copyValue(`totp:${row.canonical_email}`, liveTotp.code, '2FA 验证码')}
                                className="rounded border border-emerald-500/35 bg-emerald-500/15 p-1 text-emerald-200 hover:bg-emerald-500/25"
                                title="复制 6 位 2FA 验证码"
                              >
                                {copiedId === `totp:${row.canonical_email}` ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
                              </button>
                            </div>
                          </div>
                          <div className="h-1 w-full overflow-hidden rounded-full bg-slate-800">
                            <div
                              className={`h-full transition-all duration-500 ${liveTotp.rem <= 5 ? 'bg-rose-500' : 'bg-emerald-500'}`}
                              style={{ width: `${liveTotp.pct}%` }}
                            />
                          </div>
                        </div>
                      ) : (
                        <div className="flex items-center gap-1.5 text-[11px] text-slate-500">
                          <span>未配置 2FA</span>
                          <button
                            type="button"
                            onClick={() => openEmailDrawer(row, { focusSection: 'edit' })}
                            className="text-cyan-400 hover:underline"
                          >
                            + 补充
                          </button>
                        </div>
                      )}
                    </td>

                    {/* Col 4: Credentials & Mail OTP Capability */}
                    <td className="px-2.5 py-2.5 max-w-[175px] space-y-1.5">
                      <div className="flex flex-wrap gap-1">
                        {row.provider === 'gmail' && row.gmail_session && (() => {
                          const gs = row.gmail_session;
                          const meta = GMAIL_STATUS_META[gs.status] || {
                            label: gs.status || '未知',
                            cls: 'border-slate-700 bg-slate-900 text-slate-300',
                            dot: 'bg-slate-400',
                          };
                          const sealMeta = SEAL_LEVEL_META[gs.seal_level] || SEAL_LEVEL_META.unsealed;
                          return (
                            <>
                              <span
                                className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] font-medium ${sealMeta.cls}`}
                                title={(gs.seal_reasons || []).join(' · ') || sealMeta.label}
                              >
                                <span>{sealMeta.icon}</span>
                                {gs.seal_label || sealMeta.label}
                                {gs.pinned_proxy_port > 0 && <span className="font-mono opacity-85">:{gs.pinned_proxy_port}</span>}
                                {gs.remaining_days > 0 && <span className="opacity-75">· {gs.remaining_days}天</span>}
                              </span>
                              {gs.seal_level === 'sealed' && (
                                gs.session_isolation === 'shared_cloned_sid' ? (
                                  <button
                                    type="button"
                                    onClick={(e) => { e.stopPropagation(); runDecoupleSharedSessions([row.canonical_email]); }}
                                    className="inline-flex items-center gap-0.5 rounded border border-amber-500/35 bg-amber-500/10 px-1.5 py-0.5 text-[10px] text-amber-200 hover:bg-amber-500/20"
                                    title="当前与导入源本地 Chrome 共享同一条 SID（本地若点退出登录会连坐）；点击在影子沙箱无损签发服务端独立 SID"
                                  >
                                    📎共享SID·点此脱钩
                                  </button>
                                ) : (
                                  <span
                                    className="inline-flex items-center gap-0.5 rounded border border-teal-500/35 bg-teal-500/10 px-1.5 py-0.5 text-[10px] text-teal-200"
                                    title="服务端持有独立设备 SID：您在个人电脑/手机登录或点退出登录均不会影响此固化会话"
                                  >
                                    🔗独立SID
                                  </span>
                                )
                              )}
                              {gs.dropped_7d && (
                                <span
                                  className="inline-flex items-center gap-1 rounded border border-rose-500/60 bg-rose-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-rose-100"
                                  title={`近 7 天曾永久固化（上次固化: ${gs.last_sealed_at ? fmtTs(gs.last_sealed_at) : '7天内'}），当前掉出固化：${gs.drop_reason || gs.last_error || '需重新验证固化'}`}
                                >
                                  ⚠️ 7天掉固化
                                </span>
                              )}
                              <span
                                className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] font-medium ${meta.cls}`}
                                title={gs.last_error || (gs.source ? `Cookie源: ${gs.source}` : '')}
                              >
                                <span className={`h-1.5 w-1.5 rounded-full ${meta.dot}`} />
                                {meta.label}
                                {gs.unread_count !== null && gs.unread_count !== undefined && gs.unread_count >= 0 && (
                                  <span className="ml-0.5 font-mono text-[10px] opacity-85">({gs.unread_count})</span>
                                )}
                              </span>
                            </>
                          );
                        })()}
                        {row.has_password && (
                          <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-200">
                            登录密码
                          </span>
                        )}
                        {row.has_email_password && (
                          <span className="rounded border border-sky-500/35 bg-sky-500/10 px-1.5 py-0.5 text-[10px] text-sky-200">
                            邮箱密码
                          </span>
                        )}
                        {row.has_cursor_password && (
                          <span className="rounded border border-violet-500/35 bg-violet-500/10 px-1.5 py-0.5 text-[10px] text-violet-200">
                            Cursor密码
                          </span>
                        )}
                        {row.has_app_password && (
                          <span className="rounded border border-emerald-500/35 bg-emerald-500/10 px-1.5 py-0.5 text-[10px] text-emerald-200">
                            IMAP应用密码
                          </span>
                        )}
                        {row.vault?.google_cookie_state === 'logged_in' && (
                          <span className="rounded border border-amber-500/35 bg-amber-500/10 px-1.5 py-0.5 text-[10px] text-amber-200">
                            Cookie已登录
                          </span>
                        )}
                      </div>
                      <div className="flex flex-wrap gap-1">
                        {(otpCaps.methods || []).length > 0 ? (
                          otpCaps.methods.map((m) => (
                            <span
                              key={m.id}
                              className={`rounded border px-1.5 py-0.5 text-[10px] ${METHOD_BADGE[m.id] || 'border-slate-700 text-slate-300'}`}
                            >
                              {m.label}
                            </span>
                          ))
                        ) : (
                          <span className="text-[10px] text-slate-500">需补充邮箱密码 / IMAP 应用密码后取码</span>
                        )}
                      </div>
                      {row.provider === 'gmail' && row.gmail_session?.last_keepalive_at > 0 && (
                        <div className="text-[10px] text-slate-500">
                          保活: {fmtAgo(row.gmail_session.last_keepalive_at)}
                          {row.gmail_session.source ? ` · ${row.gmail_session.source.split('/').slice(-2).join('/')}` : ''}
                        </div>
                      )}
                      {row.provider === 'gmail' && (row.platform_onboard?.platforms || (row.provider_bans && Object.keys(row.provider_bans).length > 0)) && (
                        <div className="flex flex-wrap gap-1 pt-0.5">
                          {[
                            ['workbuddy', 'WB'],
                            ['antigravity', 'Agy'],
                            ['gemini-web', 'Gemini'],
                            ['google-media', 'Colab/Kaggle'],
                            ['chatgpt-web', 'GPT'],
                            ['deepseek-web', 'DS'],
                            ['google-web', 'AIM'],
                            ['chatgpt', 'Codex'],
                            ['claude', 'Claude'],
                            ['cursor', 'Cursor'],
                          ].map(([pk, plbl]) => {
                            const pban = row.provider_bans?.[pk];
                            const pst = row.platform_onboard?.platforms?.[pk];
                            if (!pban && !pst) return null;
                            const isBanned = Boolean(pban?.banned || pst?.state === 'provider_banned');
                            const cls = isBanned
                              ? 'border-rose-500/50 bg-rose-500/15 text-rose-300'
                              : pst?.ok
                              ? 'border-emerald-500/35 bg-emerald-500/10 text-emerald-300'
                              : 'border-amber-500/35 bg-amber-500/10 text-amber-300';
                            const subTxt = pk === 'google-media' && pst?.sub
                              ? ` (Colab:${pst.sub.colab_ok ? 'ok' : '-'} Kaggle:${pst.sub.kaggle_ok ? 'ok' : '-'})`
                              : '';
                            const tip = isBanned
                              ? `${pk}: 被模型服务商禁止 (${pban?.reason || pst?.detail || '手动标记'})`
                              : `${pk}: ${pst?.state || ''} ${pst?.detail || ''}${subTxt}`;
                            return (
                              <span key={pk} title={tip} className={`rounded border px-1 py-0.5 text-[9px] ${cls}`}>
                                {plbl}{isBanned ? ' 禁止' : (pk === 'google-media' && pst?.sub?.kaggle_ok ? '✓' : '')}
                              </span>
                            );
                          })}
                        </div>
                      )}
                      {row.last_mail_fetch?.latest_code && (
                        <div className="flex items-center gap-1.5 text-[11px] text-cyan-300">
                          <MailCheck className="h-3 w-3" />
                          <span>最近取码:</span>
                          <button
                            type="button"
                            onClick={() => copyValue(`lcode:${row.canonical_email}`, row.last_mail_fetch.latest_code, '邮件验证码')}
                            className="rounded bg-cyan-500/15 px-1.5 py-0.5 font-mono font-bold hover:bg-cyan-500/25"
                          >
                            {row.last_mail_fetch.latest_code}
                          </button>
                        </div>
                      )}
                    </td>

                    {/* Col 5: Actions */}
                    <td className="px-2.5 py-2.5 text-right whitespace-nowrap">
                      <div className="ml-auto flex max-w-[215px] flex-wrap items-center justify-end gap-1">
                        <ActionBtn
                          variant="primary"
                          onClick={() => openEmailDrawer(row, { focusSection: 'inbox', autoFetch: false })}
                          title="打开 WebUI 邮箱浏览收件箱与完整邮件正文"
                        >
                          <MailOpen className="h-3 w-3" /> 打开邮箱
                        </ActionBtn>

                        {(row.provider === 'gmail' || row.gmail_session?.has_persistent_profile || row.gmail_session?.seal_level === 'sealed' || row.seal_status?.level === 'sealed') && (
                          <ActionBtn
                            variant="success"
                            loading={openingDesktopEmail === row.canonical_email}
                            onClick={() => openEmailInRemoteDesktop(row.canonical_email, { target: 'recovery' })}
                            title="直接在远程主机桌面 (:98) 用真实 Chrome 携带已固化登录态打开 Gmail 浏览器并跳转远程桌面"
                          >
                            <Monitor className="h-3 w-3" /> 浏览器打开
                          </ActionBtn>
                        )}

                        {row.provider === 'gmail' && (() => {
                          const sealLv = row.gmail_session?.seal_level || row.seal_status?.level || 'unsealed';
                          const isSealed = sealLv === 'sealed';
                          const isStaged = sealLv === 'staged';
                          const isSealingRow = runningSealEmails.has(row.canonical_email);
                          const btnLbl = isSealingRow ? '固化中' : (isSealed ? '重固化' : (isStaged ? '验证固化' : (row.has_password ? '登录固化' : '待登录/固化')));
                          return (
                            <ActionBtn
                              variant={isSealed ? 'default' : 'success'}
                              loading={isSealingRow}
                              onClick={() => sealAndSyncGmails([row.canonical_email], { verifyOnline: true })}
                              title={isSealed
                                ? '已永久固化：重检 Root SID / v10 通行证 / 专属代理 / 在线收件箱并同步 4 个 Web 池'
                                : '一键智能登录固化：自动跑通前序步骤；若停在密码/2FA/人机验证，会自动展开操作画面让您完成最后一步'}
                            >
                              <Lock className="h-3 w-3" /> {btnLbl}
                            </ActionBtn>
                          );
                        })()}
                        <ActionBtn
                          variant="default"
                          onClick={() => openEmailDrawer(row, { focusSection: 'otp', autoFetch: false })}
                          title={otpCaps.ready ? '通过 IMAP / Webmail 快速读取该邮箱最新登录验证码' : (otpCaps.hint || '查看收码配置')}
                        >
                          <Inbox className="h-3 w-3" /> 验证码
                        </ActionBtn>
                        <ActionBtn
                          variant={row.has_totp ? 'success' : 'default'}
                          onClick={() => openEmailDrawer(row, { focusSection: 'overview' })}
                          title="查看密码、2FA、桌面交互登录(:0)、本机 Chrome 提取与永久固化明细"
                        >
                          <KeyRound className="h-3 w-3" /> 详情
                        </ActionBtn>
                      </div>
                    </td>
                  </tr>
                );
              })}

              {!filteredEmails.length && (
                <tr>
                  <td colSpan={5} className="px-4 py-10 text-center text-xs text-slate-500">
                    {loading ? '正在按邮箱聚合全量账号池与凭证...' : '没有匹配的邮箱账号（可尝试切换「全部邮箱」视图范围或清空关键词）。'}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Full Email Detail, Webmail Reader, Gmail Keepalive, 2FA Secret Reveal & Credential Edit Drawer */}
      <DrawerModal
        open={drawer.open}
        title={`邮箱中心 · ${drawer.email || ''}`}
        subtitle={drawerDetail ? `${drawerDetail.provider_label} · 关联 ${drawerDetail.bound_count || 0} 个池槽位 · 数据源: ${(drawerDetail.sources || []).join(', ') || '仅池配置'}` : ''}
        maxWidthClass={drawer.section === 'inbox' || gmailRecovery.showDesktop ? 'max-w-6xl' : 'max-w-3xl'}
        onClose={closeDrawer}
      >
        {drawer.loading && !drawerDetail && (
          <div className="py-10 text-center text-xs text-slate-400">正在加载邮箱完整详情...</div>
        )}
        {drawer.error && (
          <div className="mb-3 rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
            加载提示: {drawer.error}
          </div>
        )}

        {drawerDetail && (
          <div className="space-y-4 text-xs">
            {/* Section Navigation Pills inside Drawer */}
            <div className="flex flex-wrap gap-1.5 border-b border-slate-800 pb-3">
              {[
                ['inbox', '打开邮箱 (收件箱/读信)'],
                ['overview', '凭证 · 2FA · 绑定池'],
                ['otp', '读取邮箱验证码'],
                ['edit', '编辑 / 补充凭证与 IMAP'],
              ].map(([sid, slbl]) => (
                <button
                  key={sid}
                  type="button"
                  onClick={() => {
                    setDrawer((p) => ({ ...p, section: sid }));
                    if (sid === 'inbox' && !inbox.messages.length && !inbox.loading) {
                      apiFetch(`/api/emails/inbox/cached?email=${encodeURIComponent(drawer.email)}`)
                        .then((cRes) => {
                          const cached = cRes?.cached;
                          if (cached && (cached.messages || []).length) {
                            const msgs = cached.messages;
                            setInbox((prev) => ({
                              ...prev,
                              folder: cached.folder || 'inbox',
                              messages: msgs,
                              codes: cached.codes || [],
                              unreadCount: cached.unread_count ?? prev.unreadCount,
                              usedMethod: cached.used_method || '',
                              fetchedAt: cached.finished_at || 0,
                              selectedId: msgs[0]?.id || '',
                              selectedMessage: msgs[0] || null,
                            }));
                          } else if (drawerDetail.otp_capabilities?.ready || drawerDetail.gmail_session?.has_seed_source || drawerDetail.gmail_session?.can_auto_login) {
                            fetchInboxMessages(drawer.email, inbox.folder || 'inbox', inbox.keyword || '');
                          }
                        })
                        .catch(() => {});
                    }
                  }}
                  className={`rounded-lg border px-3 py-1.5 text-xs font-medium transition ${
                    drawer.section === sid
                      ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-200'
                      : 'border-slate-800 bg-[#090d16] text-slate-400 hover:text-slate-200'
                  }`}
                >
                  {slbl}
                </button>
              ))}
            </div>

            {/* Gmail Persistent Session Status & Recovery Controls (Visible in BOTH 详情/overview AND 打开邮箱/inbox) */}
            {(drawer.section === 'inbox' || drawer.section === 'overview') && drawerDetail.provider === 'gmail' && (() => {
                  const gs = drawerDetail.gmail_session || {};
                  const stMeta = GMAIL_STATUS_META[gs.status] || {
                    label: gs.status || '待初始化',
                    cls: 'border-slate-700 bg-slate-900 text-slate-300',
                    dot: 'bg-slate-400',
                  };
                  return (
                    <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-3.5 space-y-2.5">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className={`inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-[11px] font-medium ${stMeta.cls}`}>
                            <span className={`h-2 w-2 rounded-full ${stMeta.dot}`} />
                            {stMeta.label}
                          </span>
                          {(gs.unread_count !== null && gs.unread_count !== undefined) && (
                            <span className="rounded bg-slate-900 px-2 py-0.5 text-[11px] text-cyan-300 tabular-nums">
                              未读 {gs.unread_count}
                            </span>
                          )}
                          {gs.last_keepalive_at > 0 && (
                            <span className="text-[11px] text-slate-400">
                              上次保活: {fmtAgo(gs.last_keepalive_at)}
                            </span>
                          )}
                          {(() => {
                            const sm = SEAL_LEVEL_META[gs.seal_level] || SEAL_LEVEL_META.unsealed;
                            return (
                              <span className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[11px] font-medium ${sm.cls}`}>
                                {sm.icon} {gs.seal_label || sm.label}
                                {gs.pinned_proxy_port > 0 ? ` · 专属端口 :${gs.pinned_proxy_port}` : ''}
                                {gs.proxy_node ? ` (${gs.proxy_node})` : ''}
                                {gs.remaining_days > 0 ? ` · 有效期 ${gs.remaining_days} 天` : ''}
                              </span>
                            );
                          })()}
                          {gs.seal_level === 'sealed' && (
                            <div className="flex flex-wrap items-center gap-1.5">
                              {gs.session_isolation === 'shared_cloned_sid' ? (
                                <ActionBtn
                                  size="xs"
                                  variant="default"
                                  onClick={() => runDecoupleSharedSessions([drawer.detail?.canonical_email || drawer.email])}
                                >
                                  🔗 脱钩为服务端独立 SID
                                </ActionBtn>
                              ) : (
                                <span className="rounded border border-teal-500/35 bg-teal-500/10 px-2 py-0.5 text-[10px] text-teal-200">
                                  🔗 服务端独立设备 SID (本地退登零影响)
                                </span>
                              )}
                              {drawer.detail?.has_totp && !drawer.detail?.has_app_password && (
                                <ActionBtn
                                  size="xs"
                                  variant="default"
                                  onClick={() => runProvisionAppPassword(drawer.detail?.canonical_email || drawer.email)}
                                  title="自动访问 Google 应用专用密码页签发 16 位 IMAP 密码，开启 0.4s 免浏览器收码双保险"
                                >
                                  🔑 自动签发 IMAP 应用密码
                                </ActionBtn>
                              )}
                            </div>
                          )}
                          {gs.source && (
                            <span className="font-mono text-[10px] text-slate-500">
                              会话源: {gs.source}
                            </span>
                          )}
                        </div>

                        <div className="flex flex-wrap items-center gap-1.5">
                          <ActionBtn
                            variant="primary"
                            loading={openingDesktopEmail === drawer.email}
                            onClick={() => openEmailInRemoteDesktop(drawer.email, { target: 'recovery', url: 'https://mail.google.com/mail/u/0/#inbox' })}
                            title="携带固化登录态直接在可控 Chrome 打开该账号 Gmail 收件箱（防串号严格校验）"
                          >
                            <MailOpen className="h-3 w-3" /> 打开已登录 Gmail
                          </ActionBtn>
                          <ActionBtn
                            variant="success"
                            loading={openingDesktopEmail === drawer.email}
                            onClick={() => openEmailInRemoteDesktop(drawer.email, { target: 'recovery' })}
                            title="携带最新固化登录态在服务端 :98 虚拟桌面启动真实 Chrome 并跳转远程桌面控制台"
                          >
                            <Monitor className="h-3 w-3" /> 远程桌面(:98)
                          </ActionBtn>
                          <ActionBtn
                            variant="default"
                            loading={openingDesktopEmail === drawer.email}
                            onClick={() => openEmailInRemoteDesktop(drawer.email, { target: 'display0' })}
                            title="携带最新固化登录态在服务端 :0 物理桌面启动真实 Chrome 并跳转远程桌面控制台"
                          >
                            <Monitor className="h-3 w-3" /> 物理桌面浏览器(:0)
                          </ActionBtn>
                          <ActionBtn
                            variant="primary"
                            loading={runningSealEmails.has(drawer.email) || sealJobs.some((j) => j.mode === 'seal_and_sync' && j.status === 'running' && (!j._target_emails || j._target_emails.length !== 1))}
                            onClick={() => sealAndSyncGmails([drawer.email], { verifyOnline: true })}
                            title="固化 v10 Master Vault + 固定 Clash 端口，并同步至 Gemini / Google AI / ChatGPT / DeepSeek 4 池"
                          >
                            <Lock className="h-3 w-3" /> 固化并同步4池
                          </ActionBtn>
                          <ActionBtn
                            variant="success"
                            loading={gmailRecovery.keepaliveBusy}
                            onClick={() => runSingleGmailKeepalive(drawer.email)}
                            title="立即无头刷新 Cookie 并保持 Gmail 登录状态（如失效自动提交账密+2FA）"
                          >
                            <ShieldCheck className="h-3 w-3" /> 立即保活/自动登录
                          </ActionBtn>
                          <ActionBtn
                            loading={gmailRecovery.localBusy}
                            onClick={() => importLocalChromeGmail(drawer.email)}
                            title="直接从 ThinkBook 本机当前打开的 Chrome 读取登录态导入服务端"
                          >
                            <Globe className="h-3 w-3" /> 提取本机 Chrome
                          </ActionBtn>
                          <ActionBtn
                            loading={gmailRecovery.localBusy}
                            onClick={() => launchLocalGmailPopup(drawer.email)}
                            title="在 ThinkBook 本机弹出隔离 Chrome 登录 Gmail 并自动回传"
                          >
                            <ExternalLink className="h-3 w-3" /> 本机弹窗登录
                          </ActionBtn>
                          <ActionBtn
                            variant="warning"
                            loading={gmailRecovery.deskBusy}
                            onClick={() => startDesktopInteractiveGmail(drawer.email, ':0')}
                            title="在服务端远程桌面 (:0) 打开持久化 Chrome 手动完成验证或人机确认"
                          >
                            <Monitor className="h-3 w-3" /> 桌面交互登录(:0)
                          </ActionBtn>
                          <ActionBtn
                            variant="warning"
                            loading={Boolean(gmailRecovery.mobileBusy)}
                            onClick={() => syncGmailToMobileChrome(drawer.email)}
                            title="将该 Gmail 登录态（含进行中桌面窗口）同步并固化到手机模拟器 Chrome"
                          >
                            <Smartphone className="h-3 w-3" /> 手机Chrome
                          </ActionBtn>
                        </div>
                      </div>

                      <div className="flex flex-wrap items-center gap-1.5 rounded-lg border border-slate-800/80 bg-[#090d16] px-2.5 py-1.5 text-[10px]">
                        <span className="text-slate-400">4要素固化校验:</span>
                        {[
                          ['root_sid', 'Root SID'],
                          ['plaintext_state', 'v10明文库'],
                          ['pinned_proxy', '专属Clash端口'],
                          ['live_verified', '在线实测'],
                        ].map(([k, lbl]) => {
                          const ok = Boolean((gs.seal_checks || {})[k]);
                          return (
                            <span key={k} className={`rounded border px-1.5 py-0.5 ${ok ? 'border-emerald-500/40 bg-emerald-500/12 text-emerald-200' : 'border-slate-700 bg-slate-900 text-slate-400'}`}>
                              {ok ? '✓' : '○'} {lbl}
                            </span>
                          );
                        })}
                        <span className="mx-1 text-slate-700">|</span>
                        <span className="text-slate-400">已同步Web池:</span>
                        {SEAL_POOL_TAGS.map(([pk, plbl]) => {
                          const synced = Boolean((gs.propagated_pools || {})[pk]);
                          return (
                            <span key={pk} className={`rounded border px-1.5 py-0.5 ${synced ? 'border-cyan-500/40 bg-cyan-500/12 text-cyan-200' : 'border-slate-800 text-slate-500'}`}>
                              {synced ? '✓' : '·'} {plbl}
                            </span>
                          );
                        })}
                      </div>

                      {gs.last_error && (
                        <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-200">
                          会话提示: {gs.last_error}
                        </div>
                      )}

                      {gmailRecovery.localPopupJob && (
                        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-cyan-500/35 bg-cyan-500/10 px-3 py-2 text-[11px] text-cyan-200">
                          <span>
                            ThinkBook 隔离 Chrome 状态: <b>{gmailRecovery.localPopupJob.status}</b>
                            {gmailRecovery.localPopupJob.ready_to_capture ? ' · 已检测到 Google 登录凭证 Cookie！' : ' · 请在新弹出的 Chrome 窗口登录 Gmail'}
                          </span>
                          <div className="flex items-center gap-1.5">
                            <ActionBtn variant="primary" onClick={captureLocalGmailPopupNow}>
                              立即采集并写入
                            </ActionBtn>
                            <ActionBtn onClick={cancelLocalGmailPopup}>取消</ActionBtn>
                          </div>
                        </div>
                      )}

                      {gmailRecovery.showDesktop && (
                        <div className="rounded-xl border border-amber-500/40 bg-[#070a12] p-3 space-y-2.5">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="text-xs font-medium text-amber-200">
                              服务端持久化桌面 Chrome 登录 · {drawer.email} ({gmailRecovery.deskJob?.display || ':0'})
                              {gmailRecovery.deskJob?.status === 'waiting_login' ? ' · 等待完成登录自动采集...' : ` · ${gmailRecovery.deskJob?.status || ''}`}
                            </div>
                            <div className="flex items-center gap-1.5">
                              {drawerDetail.has_password && (
                                <ActionBtn
                                  onClick={() => apiFetch('/api/emails/reveal', { method: 'POST', body: JSON.stringify({ email: drawer.email }) })
                                    .then((r) => copyValue('desk_pw', r?.secrets?.password || '', '登录密码'))}
                                >
                                  <Copy className="h-3 w-3" /> 复制密码
                                </ActionBtn>
                              )}
                              {drawerDetail.totp?.available && (
                                <ActionBtn
                                  variant="success"
                                  onClick={() => copyValue('desk_2fa', drawerDetail.totp.code, '2FA 验证码')}
                                >
                                  <Copy className="h-3 w-3" /> 复制 2FA ({fmtTotp(drawerDetail.totp.code)})
                                </ActionBtn>
                              )}
                              <ActionBtn variant="danger" onClick={stopDesktopInteractiveGmail}>
                                完成并关闭桌面窗口
                              </ActionBtn>
                            </div>
                          </div>
                          <div className="w-full">
                            <RemoteDesktopViewer
                              active={isActive}
                              target={gmailRecovery.desktopTarget || 'display0'}
                              onTargetChange={(t) => setGmailRecovery((p) => ({ ...p, desktopTarget: t }))}
                              onClose={stopDesktopInteractiveGmail}
                            />
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })()}

            {/* SECTION: WEBMAIL INBOX READER & GMAIL SESSION MANAGER */}
            {drawer.section === 'inbox' && (
              <div className="space-y-3">
                {/* Webmail Toolbar: Folders + Search + Refresh */}
                <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-3 space-y-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1">
                      {INBOX_FOLDERS.map((fld) => {
                        const FIcon = fld.icon;
                        const active = inbox.folder === fld.id;
                        return (
                          <button
                            key={fld.id}
                            type="button"
                            onClick={() => fetchInboxMessages(drawer.email, fld.id, inbox.keyword)}
                            className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11px] font-medium transition ${
                              active
                                ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-200'
                                : 'border-slate-800 bg-[#090d16] text-slate-400 hover:text-slate-200'
                            }`}
                          >
                            <FIcon className="h-3 w-3" /> {fld.label}
                          </button>
                        );
                      })}
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      <div className="relative">
                        <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
                        <input
                          type="text"
                          value={inbox.keyword}
                          onChange={(e) => setInbox((p) => ({ ...p, keyword: e.target.value }))}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') fetchInboxMessages(drawer.email, inbox.folder, inbox.keyword);
                          }}
                          placeholder="搜索发件人 / 主题 / 关键词..."
                          className="w-56 rounded-lg border border-slate-700 bg-[#090d16] py-1 pl-8 pr-2.5 text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
                        />
                      </div>
                      <ActionBtn
                        variant="primary"
                        loading={inbox.loading}
                        onClick={() => fetchInboxMessages(drawer.email, inbox.folder, inbox.keyword)}
                      >
                        <RefreshCw className="h-3.5 w-3.5" /> 刷新邮件
                      </ActionBtn>
                    </div>
                  </div>

                  {inbox.fetchedAt > 0 && (
                    <div className="flex flex-wrap items-center gap-3 text-[10px] text-slate-500">
                      <span>通道: {inbox.usedMethod || '-'}</span>
                      <span>更新: {fmtAgo(inbox.fetchedAt)}</span>
                      <span>列表共 {inbox.messages.length} 封</span>
                    </div>
                  )}

                  {inbox.error && (
                    <div className="rounded-lg border border-rose-500/35 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
                      {inbox.error}
                    </div>
                  )}
                </div>

                {/* Master-Detail Split Webmail Reader */}
                <div className="grid grid-cols-1 gap-3 lg:grid-cols-12">
                  {/* Left Pane: Email Message List */}
                  <div className="lg:col-span-5 rounded-xl border border-slate-800 bg-[#0e1422] overflow-hidden flex flex-col">
                    <div className="border-b border-slate-800 bg-[#0b101b] px-3 py-2 flex items-center justify-between">
                      <span className="font-medium text-slate-200">
                        {INBOX_FOLDERS.find((f) => f.id === inbox.folder)?.label || '收件箱'} ({inbox.messages.length})
                      </span>
                      {inbox.loading && <span className="text-[10px] text-cyan-300">正在同步最新邮件...</span>}
                    </div>
                    <div className="max-h-[540px] divide-y divide-slate-800/70 overflow-y-auto">
                      {inbox.messages.map((m, idx) => {
                        const isSel = inbox.selectedId === m.id;
                        return (
                          <button
                            key={`${m.id || idx}`}
                            type="button"
                            onClick={() => openMessageDetail(m)}
                            className={`w-full text-left px-3 py-2.5 transition space-y-1 ${
                              isSel
                                ? 'bg-cyan-500/12 border-l-2 border-l-cyan-400'
                                : 'hover:bg-slate-800/40'
                            }`}
                          >
                            <div className="flex items-center justify-between gap-2">
                              <div className="flex items-center gap-1.5 min-w-0">
                                {m.unread && <span className="h-2 w-2 shrink-0 rounded-full bg-cyan-400" />}
                                <span className={`truncate text-xs ${m.unread ? 'font-bold text-white' : 'font-medium text-slate-200'}`}>
                                  {m.from_name || m.from || '(未知发件人)'}
                                </span>
                              </div>
                              <span className="shrink-0 text-[10px] text-slate-500">{m.date_short || m.date || ''}</span>
                            </div>
                            <div className={`truncate text-xs ${m.unread ? 'font-semibold text-slate-100' : 'text-slate-300'}`}>
                              {m.subject || '(无主题)'}
                            </div>
                            {m.snippet && (
                              <div className="line-clamp-2 text-[11px] text-slate-400 break-words">
                                {m.snippet}
                              </div>
                            )}
                            {(m.codes || []).length > 0 && (
                              <div className="flex flex-wrap gap-1 pt-0.5">
                                {m.codes.slice(0, 3).map((c) => (
                                  <span
                                    key={c}
                                    className="rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-emerald-300"
                                  >
                                    码 {c}
                                  </span>
                                ))}
                              </div>
                            )}
                          </button>
                        );
                      })}
                      {!inbox.messages.length && (
                        <div className="px-4 py-10 text-center text-xs text-slate-500 space-y-2">
                          <div>{inbox.loading ? '正在通过持久化浏览器读取邮箱...' : '当前目录暂无缓存邮件'}</div>
                          {!inbox.loading && (
                            <ActionBtn variant="primary" onClick={() => fetchInboxMessages(drawer.email, inbox.folder, inbox.keyword)}>
                              <RefreshCw className="h-3 w-3" /> 立即拉取邮箱
                            </ActionBtn>
                          )}
                        </div>
                      )}
                    </div>
                  </div>

                  {/* Right Pane: Full Email Thread / Body Viewer */}
                  <div className="lg:col-span-7 rounded-xl border border-slate-800 bg-[#0e1422] flex flex-col overflow-hidden">
                    {inbox.selectedMessage ? (() => {
                      const sel = inbox.selectedMessage;
                      const tMsgs = sel.thread_messages || [];
                      return (
                        <div className="flex flex-col h-full">
                          <div className="border-b border-slate-800 bg-[#0b101b] p-3.5 space-y-2">
                            <div className="flex flex-wrap items-start justify-between gap-2">
                              <h3 className="text-sm font-semibold text-slate-100 leading-snug">
                                {sel.subject || '(无主题)'}
                              </h3>
                              <ActionBtn
                                onClick={() => openMessageDetail(sel, { forceRefresh: true })}
                                loading={inbox.loadingMessage}
                              >
                                <RefreshCw className="h-3 w-3" /> 重新加载正文
                              </ActionBtn>
                            </div>
                            <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
                              <div className="space-y-0.5">
                                {sel.from && <div>发件人: <span className="text-slate-200 select-all">{sel.from}</span></div>}
                                {sel.to && <div>收件人: <span className="text-slate-300 select-all">{sel.to}</span></div>}
                              </div>
                              <span>{sel.date || ''}</span>
                            </div>

                            {(sel.codes || []).length > 0 && (
                              <div className="flex flex-wrap items-center gap-1.5 pt-1">
                                <span className="text-[11px] text-emerald-300 font-medium">提取验证码:</span>
                                {sel.codes.map((c) => (
                                  <button
                                    key={c}
                                    type="button"
                                    onClick={() => copyValue(`bodyc:${c}`, c, '验证码')}
                                    className="inline-flex items-center gap-1 rounded border border-emerald-500/45 bg-emerald-500/15 px-2 py-0.5 font-mono text-sm font-bold text-emerald-200 hover:bg-emerald-500/25"
                                  >
                                    {c} <Copy className="h-3 w-3" />
                                  </button>
                                ))}
                              </div>
                            )}
                          </div>

                          <div className="p-4 max-h-[480px] overflow-y-auto space-y-3">
                            {inbox.loadingMessage ? (
                              <div className="py-12 text-center text-xs text-cyan-300">
                                正在从邮箱打开完整邮件正文...
                              </div>
                            ) : tMsgs.length > 1 ? (
                              tMsgs.map((tm, tIdx) => (
                                <div key={`${tm.message_id || tIdx}`} className="rounded-lg border border-slate-800 bg-[#090d16] p-3 space-y-2">
                                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 pb-1.5 text-[11px]">
                                    <span className="font-medium text-slate-200">{tm.from || sel.from || '发件人'}</span>
                                    <span className="text-slate-500">{tm.date || ''}</span>
                                  </div>
                                  <pre className="whitespace-pre-wrap break-words font-sans text-xs leading-relaxed text-slate-200 select-text">
                                    {tm.body_text || '(无正文)'}
                                  </pre>
                                </div>
                              ))
                            ) : (
                              <pre className="whitespace-pre-wrap break-words font-sans text-xs leading-relaxed text-slate-200 select-text">
                                {sel.body_text || sel.snippet || '(点击左侧邮件后自动读取完整正文)'}
                              </pre>
                            )}

                            {(sel.links || []).length > 0 && (
                              <div className="rounded-lg border border-slate-800 bg-[#070a12] p-3 space-y-1.5">
                                <div className="text-[11px] font-medium text-slate-400">邮件内链接 ({sel.links.length})</div>
                                <div className="space-y-1">
                                  {sel.links.map((lk, lIdx) => (
                                    <div key={`${lIdx}:${lk}`} className="flex items-center justify-between gap-2 rounded bg-[#0b101b] px-2 py-1 text-[11px]">
                                      <a
                                        href={lk}
                                        target="_blank"
                                        rel="noopener noreferrer"
                                        className="truncate text-cyan-300 hover:underline"
                                        title={lk}
                                      >
                                        {lk}
                                      </a>
                                      <button
                                        type="button"
                                        onClick={() => copyValue(`link:${lIdx}`, lk, '链接')}
                                        className="shrink-0 rounded border border-slate-700 px-1.5 py-0.5 text-[10px] text-slate-300 hover:text-cyan-200"
                                      >
                                        复制
                                      </button>
                                    </div>
                                  ))}
                                </div>
                              </div>
                            )}
                          </div>
                        </div>
                      );
                    })() : (
                      <div className="flex flex-1 items-center justify-center p-10 text-xs text-slate-500">
                        请在左侧选择一封邮件查看完整正文与链接
                      </div>
                    )}
                  </div>
                </div>
              </div>
            )}

            {/* SECTION: LIVE MAIL OTP READER */}
            {drawer.section === 'otp' && (
              <div className="space-y-3">
                <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4 space-y-3">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 font-medium text-slate-100">
                      <Inbox className="h-4 w-4 text-cyan-300" /> 在线读取收件箱最新验证码
                    </div>
                    <span className="rounded bg-slate-900 px-2 py-0.5 text-[10px] text-slate-400">
                      {drawerDetail.otp_capabilities?.ready ? '收码通道已就绪' : '缺少邮箱凭证'}
                    </span>
                  </div>

                  {!drawerDetail.otp_capabilities?.ready && (
                    <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-amber-200 space-y-2">
                      <div className="flex items-start gap-2">
                        <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
                        <span>{drawerDetail.otp_capabilities?.hint}</span>
                      </div>
                      <ActionBtn variant="warning" onClick={() => setDrawer((p) => ({ ...p, section: 'edit' }))}>
                        <Edit3 className="h-3 w-3" /> 去填写邮箱密码 / IMAP 应用专用密码
                      </ActionBtn>
                    </div>
                  )}

                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                    <label className="space-y-1">
                      <span className="text-[11px] text-slate-400">取码方式</span>
                      <select
                        value={mailFetch.method}
                        onChange={(e) => setMailFetch((p) => ({ ...p, method: e.target.value }))}
                        className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
                      >
                        <option value="auto">自动优选 ({drawerDetail.otp_capabilities?.preferred_method || '无可用'})</option>
                        {(drawerDetail.otp_capabilities?.methods || []).map((m) => (
                          <option key={m.id} value={m.id}>{m.label}</option>
                        ))}
                        <option value="imap">强制尝试 IMAP ({drawerDetail.imap_host || '需先配置'})</option>
                      </select>
                    </label>

                    <label className="sm:col-span-2 space-y-1">
                      <span className="text-[11px] text-slate-400">主题/发件人筛选关键词（可选，留空读取最新收件箱）</span>
                      <input
                        type="text"
                        value={mailFetch.keyword}
                        onChange={(e) => setMailFetch((p) => ({ ...p, keyword: e.target.value }))}
                        placeholder="如 OpenAI / Cursor / Google / Apple / WorkBuddy"
                        className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-3 py-1.5 text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
                      />
                    </label>
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1">
                      <span className="text-[10px] text-slate-500">快捷关键词:</span>
                      {['', 'OpenAI', 'Cursor', 'Google', 'Apple', 'WorkBuddy'].map((kw) => (
                        <button
                          key={kw || 'ALL'}
                          type="button"
                          onClick={() => setMailFetch((p) => ({ ...p, keyword: kw }))}
                          className={`rounded border px-2 py-0.5 text-[10px] ${
                            mailFetch.keyword === kw
                              ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-200'
                              : 'border-slate-800 text-slate-400 hover:text-slate-200'
                          }`}
                        >
                          {kw || '全部最新'}
                        </button>
                      ))}
                    </div>

                    <ActionBtn
                      variant="primary"
                      loading={mailFetch.starting || mailFetch.job?.status === 'running'}
                      onClick={() => triggerFetchCode(drawer.email)}
                    >
                      <Sparkles className="h-3.5 w-3.5" /> 立即读取邮箱验证码
                    </ActionBtn>
                  </div>

                  {mailFetch.error && (
                    <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-rose-200">
                      {mailFetch.error}
                    </div>
                  )}
                </div>

                {/* Live Job Status / Extracted Codes / Inbox List */}
                {mailFetch.job && (
                  <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4 space-y-3">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium text-slate-200">
                        读取结果 · {mailFetch.job.status === 'running' ? '正在拉取收件箱...' : (mailFetch.job.used_method || mailFetch.job.method)}
                      </span>
                      <StatusBadge status={mailFetch.job.status === 'done' ? 'ok' : (mailFetch.job.status === 'error' ? 'invalid' : 'limited')} />
                    </div>

                    {mailFetch.job.error && (
                      <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-rose-200">
                        {mailFetch.job.error}
                      </div>
                    )}

                    {(mailFetch.job.codes || []).length > 0 && (
                      <div className="space-y-2">
                        <div className="text-[11px] font-medium text-emerald-300">已提取验证码（点击复制）：</div>
                        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                          {mailFetch.job.codes.map((item, idx) => (
                            <div key={`${item.code}-${idx}`} className="flex items-center justify-between gap-2 rounded-lg border border-emerald-500/35 bg-[#070a12] px-3 py-2.5">
                              <div className="min-w-0">
                                <div className="font-mono text-2xl font-bold tracking-widest text-emerald-300 select-all">
                                  {item.code}
                                </div>
                                <div className="truncate text-[10px] text-slate-400" title={item.subject}>
                                  {item.subject || item.snippet || item.source}
                                </div>
                              </div>
                              <ActionBtn
                                variant="success"
                                onClick={() => copyValue(`mcode:${idx}`, item.code, '邮件验证码')}
                              >
                                {copiedId === `mcode:${idx}` ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />} 复制
                              </ActionBtn>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}

                    {(mailFetch.job.messages || []).length > 0 && (
                      <div className="space-y-2">
                        <div className="text-[11px] font-medium text-slate-300">最近邮件摘要（只读预览，不点击正文中任意链接）：</div>
                        <div className="max-h-64 space-y-2 overflow-y-auto pr-1">
                          {mailFetch.job.messages.map((m, idx) => (
                            <div key={`${m.id || idx}`} className="rounded-lg border border-slate-800 bg-[#090d16] p-2.5 space-y-1">
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <span className="font-medium text-slate-100">{m.subject || '(无主题)'}</span>
                                <span className="text-[10px] text-slate-500">{m.date || m.source}</span>
                              </div>
                              {m.from && <div className="text-[10px] text-slate-400">发件人: {m.from}</div>}
                              {m.snippet && <div className="text-[11px] text-slate-300 break-words">{m.snippet}</div>}
                              {(m.codes || []).length > 0 && (
                                <div className="flex flex-wrap gap-1 pt-0.5">
                                  {m.codes.map((c) => (
                                    <button
                                      key={c}
                                      type="button"
                                      onClick={() => copyValue(`msgc:${idx}:${c}`, c, '验证码')}
                                      className="rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-emerald-300 hover:bg-emerald-500/25"
                                    >
                                      验证码: {c}
                                    </button>
                                  ))}
                                </div>
                              )}
                            </div>
                          ))}
                        </div>
                      </div>
                    )}

                    {(mailFetch.job.logs || []).length > 0 && (
                      <details className="rounded-lg border border-slate-800 bg-[#070a12] p-2.5">
                        <summary className="cursor-pointer text-[11px] text-slate-400">
                          执行步骤日志 ({mailFetch.job.logs.length} 条)
                        </summary>
                        <pre className="mt-2 max-h-40 overflow-auto font-mono text-[10px] text-slate-300 whitespace-pre-wrap">
                          {mailFetch.job.logs.join('\n')}
                        </pre>
                      </details>
                    )}
                  </div>
                )}
              </div>
            )}

            {/* SECTION: EDIT CREDENTIALS & IMAP */}
            {drawer.section === 'edit' && (
              <form onSubmit={handleSaveEdit} className="rounded-xl border border-slate-800 bg-[#0e1422] p-4 space-y-3">
                <div className="flex items-center justify-between">
                  <span className="font-medium text-slate-100">保存邮箱凭证 / 2FA 密钥 / IMAP 应用专用密码</span>
                  <span className="text-[10px] text-slate-400">写入 state/ui_credentials.json（最高优先级）</span>
                </div>
                <p className="text-[11px] text-slate-400">
                  密码与 2FA 密钥输入框留空表示保留原值，仅填写需要更新或新增的字段。
                </p>

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <label className="space-y-1">
                    <span className="text-[11px] text-slate-400">主登录密码 (account / Google / OpenAI)</span>
                    <input
                      type="password"
                      name="email_edit_primary_password"
                      autoComplete="new-password"
                      data-lpignore="true"
                      data-1p-ignore="true"
                      value={editForm.password}
                      onChange={(e) => setEditForm((p) => ({ ...p, password: e.target.value }))}
                      placeholder={drawerDetail.has_password ? '已存（留空保持不变）' : '输入主登录密码'}
                      className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-3 py-1.5 font-mono text-xs text-slate-100"
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="text-[11px] text-slate-400">邮箱独立密码 (Outlook 邮箱密码)</span>
                    <input
                      type="password"
                      name="email_edit_mailbox_password"
                      autoComplete="new-password"
                      data-lpignore="true"
                      data-1p-ignore="true"
                      value={editForm.email_password}
                      onChange={(e) => setEditForm((p) => ({ ...p, email_password: e.target.value }))}
                      placeholder={drawerDetail.has_email_password ? '已存（留空保持不变）' : '输入邮箱登录密码'}
                      className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-3 py-1.5 font-mono text-xs text-slate-100"
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="text-[11px] text-slate-400">2FA TOTP 密钥 (Base32 或 otpauth://)</span>
                    <input
                      type="text"
                      value={editForm.totp_secret}
                      onChange={(e) => setEditForm((p) => ({ ...p, totp_secret: e.target.value }))}
                      placeholder={drawerDetail.has_totp ? '已存（留空保持不变）' : '如 JBSWY3DPEHPK3PXP'}
                      className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-3 py-1.5 font-mono text-xs text-slate-100"
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="text-[11px] text-slate-400">IMAP 应用专用密码 (App Password · 用于直接取码)</span>
                    <input
                      type="password"
                      name="email_edit_app_password"
                      autoComplete="new-password"
                      data-lpignore="true"
                      data-1p-ignore="true"
                      value={editForm.app_password}
                      onChange={(e) => setEditForm((p) => ({ ...p, app_password: e.target.value }))}
                      placeholder={drawerDetail.has_app_password ? '已存（留空保持不变）' : '如 Apple/Google 16位应用专用密码'}
                      className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-3 py-1.5 font-mono text-xs text-slate-100"
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="text-[11px] text-slate-400">IMAP 主机 (iCloud: imap.mail.me.com)</span>
                    <input
                      type="text"
                      value={editForm.imap_host}
                      onChange={(e) => setEditForm((p) => ({ ...p, imap_host: e.target.value }))}
                      placeholder="imap.gmail.com / imap.mail.me.com"
                      className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-3 py-1.5 font-mono text-xs text-slate-100"
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="text-[11px] text-slate-400">IMAP SSL 端口</span>
                    <input
                      type="number"
                      value={editForm.imap_port}
                      onChange={(e) => setEditForm((p) => ({ ...p, imap_port: e.target.value }))}
                      className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-3 py-1.5 font-mono text-xs text-slate-100"
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="text-[11px] text-slate-400">辅助邮箱 (Recovery Email)</span>
                    <input
                      type="text"
                      value={editForm.recovery_email}
                      onChange={(e) => setEditForm((p) => ({ ...p, recovery_email: e.target.value }))}
                      className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-3 py-1.5 font-mono text-xs text-slate-100"
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="text-[11px] text-slate-400">辅助手机 / SMS</span>
                    <input
                      type="text"
                      value={editForm.recovery_sms}
                      onChange={(e) => setEditForm((p) => ({ ...p, recovery_sms: e.target.value }))}
                      className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-3 py-1.5 font-mono text-xs text-slate-100"
                    />
                  </label>
                </div>

                <label className="block space-y-1">
                  <span className="text-[11px] text-slate-400">管理备注</span>
                  <input
                    type="text"
                    value={editForm.note}
                    onChange={(e) => setEditForm((p) => ({ ...p, note: e.target.value }))}
                    className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-3 py-1.5 text-xs text-slate-100"
                  />
                </label>

                <div className="flex flex-wrap justify-end gap-2 pt-2">
                  <ActionBtn onClick={() => setDrawer((p) => ({ ...p, section: 'overview' }))}>取消</ActionBtn>
                  <ActionBtn type="submit" variant="success" loading={editForm.saving}>
                    <Save className="h-3.5 w-3.5" /> 保存凭证
                  </ActionBtn>
                  <ActionBtn
                    type="button"
                    variant="primary"
                    loading={editForm.saving}
                    onClick={async (e) => {
                      await handleSaveEdit(e);
                      if (drawer.email) {
                        sealAndSyncGmails([drawer.email], { verifyOnline: true });
                      }
                    }}
                  >
                    <Lock className="h-3.5 w-3.5" /> 保存并自动登录固化
                  </ActionBtn>
                </div>
              </form>
            )}

            {/* SECTION: OVERVIEW (2FA + SECRETS + BOUND POOLS) */}
            {drawer.section === 'overview' && (
              <>
                {/* 2FA Block */}
                <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 font-medium text-slate-100">
                      <ShieldCheck className="h-4 w-4 text-emerald-400" /> 2FA 实时动态验证码 (TOTP)
                    </div>
                    <div className="flex items-center gap-1.5">
                      {drawerDetail.has_totp && (
                        <ActionBtn onClick={handleRevealAll} loading={revealState.loading}>
                          <Eye className="h-3 w-3" /> {revealState.secrets ? `已显明文 (${revealState.leftSec}s)` : '显示密码与 2FA 密钥'}
                        </ActionBtn>
                      )}
                      <ActionBtn onClick={() => loadDirectory({ silent: true })}>
                        <RefreshCw className="h-3 w-3" /> 刷新
                      </ActionBtn>
                    </div>
                  </div>

                  {drawerTotp ? (
                    <div className="space-y-2.5 rounded-lg border border-emerald-500/25 bg-[#070a12] p-4">
                      <div className="flex items-center justify-between gap-3">
                        <span className="font-mono text-3xl font-bold tracking-widest text-emerald-300 tabular-nums select-all">
                          {fmtTotp(drawerTotp.code)}
                        </span>
                        <div className="flex items-center gap-2">
                          <span
                            className={`rounded-md px-2 py-1 font-mono text-xs tabular-nums ${
                              drawerTotp.rem <= 5 ? 'bg-rose-500/20 text-rose-300' : 'bg-slate-800 text-slate-300'
                            }`}
                          >
                            剩 {drawerTotp.rem}s
                          </span>
                          <ActionBtn variant="success" onClick={() => copyValue('drw-totp', drawerTotp.code, '2FA 验证码')}>
                            {copiedId === 'drw-totp' ? <><Check className="h-3 w-3" /> 已复制</> : <><Copy className="h-3 w-3" /> 复制验证码</>}
                          </ActionBtn>
                        </div>
                      </div>
                      <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                        <div
                          className={`h-full transition-all duration-500 ${drawerTotp.rem <= 5 ? 'bg-rose-500' : 'bg-emerald-500'}`}
                          style={{ width: `${drawerTotp.pct}%` }}
                        />
                      </div>
                      {(drawerDetail.gmail_session?.totp_mismatch || acctOps.job?.totp_mismatch) && (
                        <div className="mt-2 rounded-lg border border-amber-500/45 bg-amber-950/35 px-3 py-2 text-[11px] leading-relaxed text-amber-200">
                          ⚠️ <strong>注意：上方 6 位码是基于本地旧密钥离线算出的，已被 Google 拒绝（Wrong code）</strong>。
                          该账号在 Google 端已重新绑定过身份验证器（如在手机更换过 Authenticator），而新密钥未同步回本库。
                          请在下方<strong>勾选「同时换绑 Google Authenticator 2FA 密钥」</strong>后点击执行，并按提示输入<strong>一次</strong>手机验证器当前 6 位码（或展开内嵌画面过一次验证），系统会自动重新绑定并修复此处实时验证码！
                        </div>
                      )}

                      {revealState.secrets?.totp_secret && (
                        <div className="mt-2 space-y-1.5 border-t border-slate-800 pt-2">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="text-[11px] text-amber-300">2FA Base32 密钥（用于添加验证器）:</span>
                            <div className="flex items-center gap-1.5">
                              <ActionBtn onClick={() => copyValue('drw-tsec', revealState.secrets.totp_secret, '2FA Base32 密钥')}>
                                <Copy className="h-3 w-3" /> 复制密钥
                              </ActionBtn>
                              {revealState.secrets.totp_uri && (
                                <ActionBtn onClick={() => copyValue('drw-turi', revealState.secrets.totp_uri, 'otpauth URI')}>
                                  <Copy className="h-3 w-3" /> 复制 otpauth URI
                                </ActionBtn>
                              )}
                            </div>
                          </div>
                          <div className="rounded bg-[#090d16] px-2.5 py-1.5 font-mono text-xs text-amber-200 break-all select-all">
                            {revealState.secrets.totp_secret}
                          </div>
                        </div>
                      )}
                    </div>
                  ) : (
                    <div className="rounded-lg border border-slate-800 bg-[#070a12] px-3 py-3 text-slate-500 flex items-center justify-between">
                      <span>该邮箱暂未配置 2FA TOTP 密钥。</span>
                      <ActionBtn onClick={() => setDrawer((p) => ({ ...p, section: 'edit' }))}>
                        <Edit3 className="h-3 w-3" /> 补充 2FA 密钥
                      </ActionBtn>
                    </div>
                  )}
                </div>

                {/* All Passwords & Recovery Metadata */}
                <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-medium text-slate-100 flex items-center gap-1.5">
                      <Lock className="h-4 w-4 text-cyan-300" /> 全部密码、恢复信息与设备配置
                    </span>
                    <div className="flex items-center gap-2">
                      {revealState.secrets ? (
                        <>
                          <span className="inline-flex items-center gap-1 text-[11px] text-amber-300 tabular-nums">
                            <Clock className="h-3 w-3" /> {revealState.leftSec}s 后自动隐藏
                          </span>
                          <ActionBtn onClick={() => setRevealState({ loading: false, secrets: null, leftSec: 0, error: '' })}>
                            <EyeOff className="h-3 w-3" /> 隐藏明文
                          </ActionBtn>
                        </>
                      ) : (
                        <ActionBtn variant="primary" loading={revealState.loading} onClick={handleRevealAll}>
                          <Eye className="h-3 w-3" /> 显示全部明文密码
                        </ActionBtn>
                      )}
                    </div>
                  </div>

                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                    {[
                      ['password', '主登录密码 (Account / Google / OpenAI)', drawerDetail.has_password],
                      ['password_alt', '备用/轮换前密码', drawerDetail.has_password_alt],
                      ['email_password', '邮箱独立密码 (Outlook Mailbox)', drawerDetail.has_email_password],
                      ['cursor_password', 'Cursor 登录密码', drawerDetail.has_cursor_password],
                      ['app_password', `IMAP 应用密码 (${drawerDetail.imap_host || '-'})`, drawerDetail.has_app_password],
                    ]
                      .filter(([, , present]) => present)
                      .map(([field, label]) => {
                        const revealed = revealState.secrets?.[field] || '';
                        return (
                          <div key={field} className="rounded-lg border border-slate-800 bg-[#070a12] px-3 py-2 space-y-1">
                            <div className="text-[10px] text-slate-400">{label}</div>
                            <div className="flex items-center justify-between gap-2">
                              <span className="font-mono text-xs text-slate-100 break-all select-all">
                                {revealed || '••••••••••••'}
                              </span>
                              {revealed && (
                                <ActionBtn onClick={() => copyValue(`sec:${field}`, revealed, label)}>
                                  {copiedId === `sec:${field}` ? <Check className="h-3 w-3 text-emerald-400" /> : <Copy className="h-3 w-3" />}
                                </ActionBtn>
                              )}
                            </div>
                          </div>
                        );
                      })}
                  </div>

                  {!drawerDetail.has_password && !drawerDetail.has_email_password && !drawerDetail.has_cursor_password && !drawerDetail.has_app_password && (
                    <div className="rounded-lg border border-slate-800 bg-[#070a12] px-3 py-2.5 text-slate-500">
                      暂未存储任何明文密码（可通过「编辑 / 补充凭证与 IMAP」添加）。
                    </div>
                  )}

                  <div className="grid grid-cols-1 gap-2 pt-1 text-[11px] sm:grid-cols-2">
                    <div className="rounded-lg border border-slate-800/80 bg-[#090d16] px-3 py-2">
                      <span className="text-slate-500">辅助邮箱: </span>
                      <span className="font-mono text-slate-200 select-all">{drawerDetail.recovery_email || '-'}</span>
                    </div>
                    <div className="rounded-lg border border-slate-800/80 bg-[#090d16] px-3 py-2">
                      <span className="text-slate-500">辅助手机: </span>
                      <span className="font-mono text-slate-200 select-all">{drawerDetail.recovery_sms || '-'}</span>
                    </div>
                    {drawerDetail.chrome_profile && (
                      <div className="rounded-lg border border-slate-800/80 bg-[#090d16] px-3 py-2">
                        <span className="text-slate-500">浏览器 Profile: </span>
                        <span className="font-mono text-slate-200">{drawerDetail.chrome_profile}</span>
                      </div>
                    )}
                    {drawerDetail.vault && (
                      <div className="rounded-lg border border-slate-800/80 bg-[#090d16] px-3 py-2">
                        <span className="text-slate-500">Vault 沙箱: </span>
                        <span className="font-mono text-cyan-300">
                          {drawerDetail.vault.wb_slot} · :{drawerDetail.vault.proxy_port || 0} ({drawerDetail.vault.google_cookie_state || '-'})
                        </span>
                      </div>
                    )}
                  </div>
                </div>

                {/* Controlled Live Google Account Operations Panel */}
                {drawerDetail.provider === 'gmail' && (
                  <div className="rounded-xl border border-cyan-500/30 bg-[#0d1526] p-4 space-y-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="flex items-center gap-1.5 font-medium text-cyan-200">
                        <KeyRound className="h-4 w-4 text-cyan-300" /> 实改 Google 账号信息（远程执行 + 回读核验 + 同步 WebUI）
                      </span>
                      <ActionBtn
                        loading={acctOps.busy}
                        onClick={() => startGmailAccountOp(drawer.email, { op: 'verify_session' })}
                      >
                        <ShieldCheck className="h-3 w-3" /> 仅核验真实身份
                      </ActionBtn>
                    </div>
                    <p className="text-[11px] text-slate-400">
                      通过隔离 Chrome + 专属代理直接访问 myaccount.google.com；仅当远程回读确认已生效后，才原子写入本地凭证库并刷新动态 2FA 码。
                    </p>
                    <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                      <label className="space-y-1">
                        <span className="text-[11px] text-slate-400">新登录密码（填 "__auto__" 可自动生成强密码）</span>
                        <div className="flex gap-1.5">
                          <input
                            type="text"
                            value={acctOps.newPassword}
                            onChange={(e) => setAcctOps((p) => ({ ...p, newPassword: e.target.value }))}
                            placeholder="留空不改密码，或输入 __auto__"
                            className="flex-1 rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 font-mono text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
                          />
                          <ActionBtn onClick={() => setAcctOps((p) => ({ ...p, newPassword: '__auto__' }))}>
                            随机强密
                          </ActionBtn>
                        </div>
                      </label>
                      <label className="space-y-1">
                        <span className="text-[11px] text-slate-400">新辅助邮箱 (Recovery Email)</span>
                        <input
                          type="email"
                          value={acctOps.newRecoveryEmail}
                          onChange={(e) => setAcctOps((p) => ({ ...p, newRecoveryEmail: e.target.value }))}
                          placeholder={drawerDetail.recovery_email || '输入新辅助邮箱地址'}
                          className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 font-mono text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
                        />
                      </label>
                    </div>
                    <label className="block space-y-1">
                      <span className="text-[11px] text-slate-400">
                        当前 2FA 校验码 / 最新密钥（可选；若账号已在手机换绑 Authenticator 导致库内旧 2FA 失效，可填手机 6 位动态码或新 Base32 密钥）
                      </span>
                      <input
                        type="text"
                        value={acctOps.currentTotpInput}
                        onChange={(e) => setAcctOps((p) => ({ ...p, currentTotpInput: e.target.value }))}
                        placeholder="留空默认自动算码；若报 2FA 被拒可输入手机 6 位动态码或最新 Base32 密钥"
                        className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 font-mono text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
                      />
                    </label>
                    <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                      <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-amber-200">
                        <input
                          type="checkbox"
                          checked={acctOps.rotate2fa}
                          onChange={(e) => setAcctOps((p) => ({ ...p, rotate2fa: e.target.checked }))}
                          className="accent-cyan-500"
                        />
                        同时换绑 Google Authenticator 2FA 密钥并自动更新上方实时 6 位码
                      </label>
                      <div className="flex flex-wrap gap-1.5">
                        {acctOps.newPassword.trim() && (
                          <ActionBtn
                            variant="warning"
                            loading={acctOps.busy}
                            onClick={() => startGmailAccountOp(drawer.email, { op: 'change_password', new_password: acctOps.newPassword.trim() })}
                          >
                            仅改密码
                          </ActionBtn>
                        )}
                        {acctOps.newRecoveryEmail.trim() && acctOps.newRecoveryEmail.trim() !== (drawerDetail.recovery_email || '') && (
                          <ActionBtn
                            variant="primary"
                            loading={acctOps.busy}
                            onClick={() => startGmailAccountOp(drawer.email, { op: 'change_recovery_email', new_recovery_email: acctOps.newRecoveryEmail.trim() })}
                          >
                            改辅助邮箱
                          </ActionBtn>
                        )}
                        <ActionBtn
                          variant="success"
                          loading={acctOps.busy}
                          onClick={() => startGmailAccountOp(drawer.email, {
                            op: 'batch_update',
                            new_password: acctOps.newPassword.trim() || undefined,
                            new_recovery_email: (acctOps.newRecoveryEmail.trim() && acctOps.newRecoveryEmail.trim() !== (drawerDetail.recovery_email || '')) ? acctOps.newRecoveryEmail.trim() : undefined,
                            rotate_2fa: acctOps.rotate2fa,
                          })}
                        >
                          <Sparkles className="h-3 w-3" /> 一键执行选中实改并同步
                        </ActionBtn>
                      </div>
                    </div>
                    {acctOps.job && (
                      <div className="rounded-lg border border-slate-800 bg-[#080c14] p-3 space-y-2.5 text-[11px]">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="font-mono text-slate-300">
                            任务 `{acctOps.job.job_id}` · 状态:{' '}
                            <strong className={
                              acctOps.job.status === 'succeeded'
                                ? 'text-emerald-300'
                                : acctOps.job.status === 'waiting_input'
                                  ? 'text-amber-300'
                                  : acctOps.job.status === 'running'
                                    ? 'text-cyan-300'
                                    : 'text-rose-300'
                            }>
                              {acctOps.job.status === 'waiting_input' ? '⏸ 等待输入验证码 (浏览器保持在线)' : acctOps.job.status}
                            </strong>
                            {(acctOps.job.changed_fields || []).length > 0 ? ` · 已回读落盘: ${acctOps.job.changed_fields.join(', ')}` : ''}
                          </span>
                          <div className="flex flex-wrap items-center gap-1.5">
                            {acctOps.job.status === 'waiting_input' && (
                              <>
                                <ActionBtn
                                  variant="primary"
                                  onClick={() => setAcctOps((p) => ({ ...p, showInlineDesktop: !p.showInlineDesktop }))}
                                >
                                  <Monitor className="h-3 w-3" /> {acctOps.showInlineDesktop ? '收起内嵌网页画面' : '展开内嵌网页画面 (:98)'}
                                </ActionBtn>
                                <ActionBtn
                                  variant="success"
                                  loading={acctOps.sendingInput}
                                  onClick={() => submitGmailAccountOpInput('continue')}
                                >
                                  我已在画面完成验证·继续
                                </ActionBtn>
                                <ActionBtn variant="danger" onClick={cancelGmailAccountOp}>
                                  取消任务
                                </ActionBtn>
                              </>
                            )}
                            {acctOps.job.status !== 'waiting_input' && (acctOps.job.needs_manual || acctOps.job.awaiting_verification) && (
                              <ActionBtn
                                variant="warning"
                                onClick={() => openEmailInRemoteDesktop(drawer.email, {
                                  target: 'recovery',
                                  url: acctOps.job.manual_url || 'https://myaccount.google.com/signinoptions/password?hl=en',
                                })}
                              >
                                <Monitor className="h-3 w-3" /> 打开远程桌面人工完成验证
                              </ActionBtn>
                            )}
                          </div>
                        </div>

                        {acctOps.job.status === 'waiting_input' && (
                          <div className="rounded-lg border border-amber-500/50 bg-amber-950/30 p-3 space-y-2">
                            <div className="text-amber-200 leading-relaxed">
                              {acctOps.job.waiting_prompt || '请输入当前 6 位验证码（或最新 Base32 密钥）以继续自动修改：'}
                            </div>
                            <div className="flex flex-wrap items-center gap-2">
                              <input
                                type="text"
                                autoFocus
                                value={acctOps.liveCodeInput}
                                onChange={(e) => setAcctOps((p) => ({ ...p, liveCodeInput: e.target.value }))}
                                onKeyDown={(e) => {
                                  if (e.key === 'Enter') {
                                    e.preventDefault();
                                    submitGmailAccountOpInput();
                                  }
                                }}
                                placeholder={
                                  acctOps.job.waiting_kind === 'recovery_email_code'
                                    ? '输入新辅助邮箱收到的 6 位数字验证码'
                                    : '输入手机 Authenticator 当前 6 位动态码，或粘贴新 Base32 密钥'
                                }
                                className="flex-1 min-w-[240px] rounded-lg border border-amber-400/60 bg-[#090d16] px-3 py-1.5 font-mono text-xs text-slate-100 focus:border-cyan-400 focus:outline-none"
                              />
                              <ActionBtn
                                variant="success"
                                loading={acctOps.sendingInput}
                                onClick={() => submitGmailAccountOpInput()}
                              >
                                提交验证码并自动继续实改
                              </ActionBtn>
                            </div>
                            {acctOps.showInlineDesktop && (
                              <div className="pt-2">
                                <RemoteDesktopViewer
                                  active={true}
                                  target={acctOps.job.waiting_target || (acctOps.job.waiting_display === ':0' ? 'display0' : 'recovery')}
                                  onClose={() => setAcctOps((p) => ({ ...p, showInlineDesktop: false }))}
                                />
                              </div>
                            )}
                          </div>
                        )}

                        {acctOps.job.error && (
                          <div className="rounded border border-rose-500/35 bg-rose-500/10 px-2.5 py-1.5 text-rose-200">
                            {acctOps.job.error}
                          </div>
                        )}
                        {(acctOps.job.logs || []).length > 0 && (
                          <pre className="max-h-36 overflow-auto rounded bg-[#050810] p-2 font-mono text-[10px] text-slate-300 whitespace-pre-wrap">
                            {acctOps.job.logs.join('\n')}
                          </pre>
                        )}
                      </div>
                    )}
                  </div>
                )}

                {/* Bound Pools Details */}
                <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4 space-y-2.5">
                  <div className="flex items-center justify-between">
                    <span className="font-medium text-slate-100">已挂载的全部账号池槽位 ({(drawerDetail.bindings || []).length})</span>
                    <ActionBtn variant="primary" onClick={() => setDrawer((p) => ({ ...p, section: 'otp' }))}>
                      <Inbox className="h-3 w-3" /> 去读取邮箱验证码
                    </ActionBtn>
                  </div>
                  {(drawerDetail.bindings || []).length > 0 ? (
                    <div className="space-y-1.5">
                      {drawerDetail.bindings.map((b, i) => (
                        <div key={`${b.pool}:${b.account}:${i}`} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-[#090d16] px-3 py-2">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="font-semibold text-slate-100">{b.pool_label}</span>
                            <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[11px] text-cyan-300">{b.account}</span>
                            <StatusBadge status={b.status} />
                            {b.active && <span className="rounded bg-cyan-500/20 px-1.5 py-0.5 text-[10px] text-cyan-200">Active</span>}
                            {b.proxy_port > 0 && <span className="font-mono text-[10px] text-slate-400">:{b.proxy_port}</span>}
                          </div>
                          <div className="flex items-center gap-2 text-[11px] text-slate-400">
                            {b.turns_24h > 0 && <span className="tabular-nums">24h: {b.turns_24h} 轮</span>}
                            {onSwitchPool && (
                              <ActionBtn
                                onClick={() => {
                                  closeDrawer();
                                  onSwitchPool(b.pool);
                                }}
                              >
                                <ExternalLink className="h-3 w-3" /> 切入该池
                              </ActionBtn>
                            )}
                          </div>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <div className="rounded-lg border border-slate-800 bg-[#090d16] px-3 py-2.5 text-slate-500">
                      该邮箱目前仅存在于本地凭证/Vault/Cursor 矩阵，尚未绑定到 8 个运行池槽位中。
                    </div>
                  )}
                </div>
              </>
            )}
          </div>
        )}
      </DrawerModal>
    </div>
  );
}

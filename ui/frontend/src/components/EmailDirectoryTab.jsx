import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowUpDown,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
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
  MoreHorizontal,
  Play,
  Plus,
  RefreshCw,
  Save,
  Search,
  Shield,
  ShieldCheck,
  SlidersHorizontal,
  Smartphone,
  Sparkles,
  Star,
  Terminal,
  Trash2,
  X,
} from 'lucide-react';
import { apiFetch, fmtTs, naturalCompare } from '../api';
import { batchExtractAllGoogleSmart, callCompanion, extractBrowserCookiesSmart } from '../localBridge';
import PhoneChassisCard from './PhoneChassisCard';
import RemoteDesktopViewer from './RemoteDesktopViewer';
import SealTargetButtons, { useSealTargets } from './SealTargetButtons';
import RecoveryQueueBanner from './RecoveryQueueBanner';
import { ActionBtn, DrawerModal, StatusBadge } from './UiPrimitives';
import { PlatformLogo } from './FreePlatformPluginsPane';

const LS_EMAIL_FILTER_KEY = 'agui.email_directory.filters.v1';

const SEAL_LEVEL_META = {
  sealed: { label: '主机已固化', cls: 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200', icon: '🖥️' },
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

export default function EmailDirectoryTab({ isActive = true, onGoHome, onSwitchPool, onOpenRemoteDesktop, onRefreshOverview, notify }) {
  const [openingDesktopEmail, setOpeningDesktopEmail] = useState('');
  const { targets: sealTargets, refresh: refreshSealTargets } = useSealTargets({ autoLoad: true });
  const [phoneSealPane, setPhoneSealPane] = useState(null);
  const [phoneAutoSleep, setPhoneAutoSleep] = useState(true);
  const [phoneActionBusy, setPhoneActionBusy] = useState('');
  const [wakingPhoneKey, setWakingPhoneKey] = useState('');
  const phoneSealRef = useRef(null);
  const phoneLogsEndRef = useRef(null);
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
  const [selectedEmailKey, setSelectedEmailKey] = useState('');
  const [mobileDetailOpen, setMobileDetailOpen] = useState(false);
  const [iosPopover, setIosPopover] = useState(null); // null | 'add' | 'more' | 'filter'
  const [stewardModalOpen, setStewardModalOpen] = useState(false);
  const [expandedDropEmail, setExpandedDropEmail] = useState({});
  const iosPopoverRef = useRef(null);
  const filterPopoverRef = useRef(null);
  useEffect(() => {
    if (!iosPopover) return undefined;
    const onDown = (ev) => {
      const inNav = iosPopoverRef.current && iosPopoverRef.current.contains(ev.target);
      const inFilter = filterPopoverRef.current && filterPopoverRef.current.contains(ev.target);
      if (!inNav && !inFilter) {
        setIosPopover(null);
      }
    };
    const onKey = (ev) => {
      if (ev.key === 'Escape') setIosPopover(null);
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [iosPopover]);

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
            loadDirectory({ silent: true });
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

  const dropInvMap = useMemo(() => {
    const m = new Map();
    for (const inv of (dropInv.data?.active_investigations || [])) {
      if (inv?.email) m.set(String(inv.email).toLowerCase(), inv);
    }
    return m;
  }, [dropInv.data]);

  const selectedRow = useMemo(() => {
    if (selectedEmailKey) {
      const hit = filteredEmails.find((r) => r.canonical_email === selectedEmailKey);
      if (hit) return hit;
    }
    return filteredEmails[0] || null;
  }, [filteredEmails, selectedEmailKey]);

  const isStewardRunning = sealJobs.some((j) => j.mode === 'account_steward' && j.status === 'running');
  const isThinkbookScanning = gmailBatch.batchHarvesting || sealJobs.some((j) => j.mode === 'thinkbook_batch' && j.status === 'running');
  const isOnboardRunning = sealJobs.some((j) => j.mode === 'platform_onboard' && j.status === 'running');
  const isSealingAll = gmailBatch.sealingAll || sealJobs.some((j) => j.mode === 'seal_and_sync' && j.status === 'running' && (!j._target_emails || j._target_emails.length !== 1));
  const droppedCount = Number(gmailSummary.dropped_7d_count || 0);
  const sharedSidCount = Number(dropInv.data?.coexistence_stats?.shared_sid_count || 0);
  const sharedDecoupleCount = Number(dropInv.data?.coexistence_stats?.shared_decouple_ready_count || sharedSidCount || 0);
  const indepSidText = dropInv.data?.coexistence_stats
    ? `${dropInv.data.coexistence_stats.independent_sid_count}/${dropInv.data.coexistence_stats.sealed_active_count} 独立 SID`
    : '独立 SID 已开启';
  const advFilterActive = capFilter !== 'all' && capFilter !== 'gmail_dropped_7d';

  const openAddEmailModal = () => {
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
    });
  };

  async function startPhoneSealForRow(row, p) {
    const em = row.canonical_email;
    setMobileDetailOpen(false);
    setPhoneSealPane({
      jobId: '',
      job: null,
      email: em,
      target: p.viewer_target || 'emulator',
      label: p.name,
      shortLabel: p.short_label || p.name,
      phoneId: p.id,
      slotId: '',
      mode: p.id === 'cloud:isolated' ? 'isolated' : (p.id === 'cloud:minimal' ? 'minimal' : 'physical'),
      proxyPort: Number(row.gmail_session?.pinned_proxy_port || 0),
      message: `正在拉起 ${p.short_label || p.name} 并启动 Android 系统级 GMS 自动绑号引擎...`,
      busy: true,
      completing: false,
    });
    setTimeout(() => phoneSealRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 80);
    try {
      const res = await apiFetch('/api/emails/gmail/seal-phone/start', {
        method: 'POST',
        timeoutMs: 120000,
        body: JSON.stringify({
          email: em,
          target_id: p.id,
          auto_sleep_cloud: phoneAutoSleep,
        }),
      });
      setPhoneSealPane({
        jobId: res.job_id || res.job?.job_id || '',
        job: res.job || null,
        email: res.email || em,
        target: res.target || p.viewer_target || 'emulator',
        label: res.label || p.name,
        shortLabel: res.short_label || p.short_label || p.name,
        phoneId: res.target_id || p.id,
        slotId: res.slot_id || '',
        mode: res.mode || 'isolated',
        proxyPort: Number(res.proxy_port || row.gmail_session?.pinned_proxy_port || 0),
        message: res.message || '',
        busy: false,
        completing: false,
      });
      notify?.(res.message || `已启动 ${p.short_label || p.name} 系统级 GMS 自动绑号`, 'success');
      setTimeout(() => phoneSealRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 100);
    } catch (err) {
      notify?.(`启动手机固化失败: ${err.message}`, 'error');
      setPhoneSealPane(null);
    }
  }

  async function wakePhoneForRow(emailAddr, targetId = 'cloud:isolated') {
    const key = `${emailAddr}:${targetId}`;
    setWakingPhoneKey(key);
    setMobileDetailOpen(false);
    setPhoneSealPane({
      jobId: '',
      job: null,
      email: emailAddr,
      target: targetId === 'cloud:minimal' ? 'emulator' : '',
      label: '唤醒专属 GMS 云手机接验证',
      shortLabel: '专属云手机',
      phoneId: targetId,
      slotId: '',
      mode: targetId === 'cloud:isolated' ? 'isolated' : (targetId === 'cloud:minimal' ? 'minimal' : 'physical'),
      proxyPort: 0,
      message: `正在唤醒 ${emailAddr} 的 GMS 绑定手机用于接收 Google 数字点击验证...`,
      busy: true,
      completing: false,
    });
    setTimeout(() => phoneSealRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 80);
    try {
      const res = await apiFetch('/api/emails/gmail/wake-phone', {
        method: 'POST',
        timeoutMs: 120000,
        body: JSON.stringify({ email: emailAddr, target_id: targetId }),
      });
      setPhoneSealPane({
        jobId: res.job_id || res.job?.job_id || '',
        job: res.job || null,
        email: res.email || emailAddr,
        target: res.target || 'emulator',
        label: res.label || '专属隔离云手机',
        shortLabel: res.short_label || '专属云手机',
        phoneId: res.target_id || targetId,
        slotId: res.slot_id || '',
        mode: res.mode || 'isolated',
        proxyPort: Number(res.proxy_port || 0),
        message: res.message || '',
        busy: false,
        completing: false,
      });
      notify?.(res.message || '📲 云手机已唤醒，请在手机画面点击 Google 数字验证', 'success');
    } catch (err) {
      notify?.(`唤醒手机失败: ${err.message}`, 'error');
      setPhoneSealPane(null);
    } finally {
      setWakingPhoneKey('');
    }
  }

  async function runPhoneJobAction(action, extra = {}) {
    if (!phoneSealPane?.jobId) return;
    setPhoneActionBusy(action);
    try {
      const res = await apiFetch(`/api/emails/gmail/seal-phone/job/${encodeURIComponent(phoneSealPane.jobId)}/action`, {
        method: 'POST',
        timeoutMs: 90000,
        body: JSON.stringify({ action, ...extra }),
      });
      if (res?.job) {
        setPhoneSealPane((prev) => (prev && prev.jobId === res.job.job_id ? {
          ...prev,
          job: res.job,
          proxyPort: Number(res.job.proxy_port || prev.proxyPort || 0),
          message: res.job.message || prev.message,
        } : prev));
      }
      if (action === 'complete_now' || action === 'sleep_now') {
        notify?.(res?.job?.message || '✅ 手机固化操作已完成', 'success');
        await loadDirectory({ silent: true });
      } else if (action !== 'set_auto_sleep' && res?.job?.message) {
        notify?.(res.job.message, 'info');
      }
    } catch (err) {
      notify?.(`手机操作失败: ${err.message}`, 'error');
    } finally {
      setPhoneActionBusy('');
    }
  }

  async function completePhoneSealNow() {
    if (!phoneSealPane) return;
    if (phoneSealPane.jobId) {
      await runPhoneJobAction('complete_now', { auto_sleep_cloud: phoneAutoSleep });
      return;
    }
    setPhoneSealPane((prev) => (prev ? { ...prev, completing: true } : prev));
    try {
      const res = await apiFetch('/api/emails/gmail/seal-phone/complete', {
        method: 'POST',
        timeoutMs: 90000,
        body: JSON.stringify({
          email: phoneSealPane.email,
          target_id: phoneSealPane.phoneId,
          slot_id: phoneSealPane.slotId || '',
          auto_sleep_cloud: phoneAutoSleep,
          phone_label: phoneSealPane.shortLabel || phoneSealPane.label,
        }),
      });
      const tierTxt = res?.gms_bound ? 'GMS 系统级已绑定（可接数字验证）' : '仅浏览器会话态';
      notify?.(`✅ 已完成手机固化 (${tierTxt})：${phoneSealPane.email}`, 'success');
      setPhoneSealPane(null);
      await loadDirectory({ silent: true });
    } catch (err) {
      notify?.(`完成手机固化失败: ${err.message}`, 'error');
      setPhoneSealPane((prev) => (prev ? { ...prev, completing: false } : prev));
    }
  }

  async function closePhoneSealPane() {
    const jid = phoneSealPane?.jobId;
    const isRunning = phoneSealPane?.job?.status === 'running';
    setPhoneSealPane(null);
    if (jid && isRunning) {
      try {
        await apiFetch(`/api/emails/gmail/seal-phone/job/${encodeURIComponent(jid)}/cancel`, { method: 'POST' });
      } catch {
        // ignore
      }
    }
  }

  useEffect(() => {
    const jid = phoneSealPane?.jobId;
    const st = phoneSealPane?.job?.status;
    if (!jid || (st && st !== 'running')) return undefined;
    let cancelled = false;
    const timer = setInterval(async () => {
      try {
        const res = await apiFetch(`/api/emails/gmail/seal-phone/job/${encodeURIComponent(jid)}`);
        if (cancelled || !res?.job) return;
        const j = res.job;
        setPhoneSealPane((prev) => {
          if (!prev || prev.jobId !== jid) return prev;
          return {
            ...prev,
            job: j,
            proxyPort: Number(j.proxy_port || prev.proxyPort || 0),
            slotId: j.slot_id || prev.slotId,
            target: j.target || prev.target,
            message: j.message || prev.message,
          };
        });
        if (j.status === 'done') {
          notify?.(
            j.gms_bound
              ? `🎉 ${j.email} 已完成 Android 系统级 GMS 绑定并固化（可接 Google 数字点击验证）！`
              : `✅ ${j.email} 手机固化已保存（当前为浏览器态）`,
            'success',
          );
          loadDirectory({ silent: true });
        }
      } catch {
        // ignore transient poll errors
      }
    }, 1800);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [phoneSealPane?.jobId, phoneSealPane?.job?.status, loadDirectory, notify]);

  useEffect(() => {
    const onMsg = (ev) => {
      if (ev?.data?.type === 'agui-phone-seal-done') {
        notify?.(`✅ 独立手机窗口已完成固化：${ev.data.email || ''}`, 'success');
        loadDirectory({ silent: true });
      }
    };
    window.addEventListener('message', onMsg);
    return () => window.removeEventListener('message', onMsg);
  }, [loadDirectory, notify]);

  function renderProviderIcon(provider) {
    if (provider === 'gmail') {
      return (
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-rose-500/25 bg-rose-500/10 text-sm font-bold text-rose-300">
          G
        </span>
      );
    }
    if (provider === 'outlook') {
      return (
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-cyan-500/25 bg-cyan-500/10 text-sm font-bold text-cyan-300">
          O
        </span>
      );
    }
    if (provider === 'icloud') {
      return (
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-slate-600/60 bg-slate-800/80 text-xs font-bold text-slate-100">
          iC
        </span>
      );
    }
    return (
      <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-slate-700 bg-slate-900 text-xs font-bold text-slate-300">
        M
      </span>
    );
  }

  function renderRowStatusLine(row) {
    const gs = row.gmail_session || {};
    const inv = dropInvMap.get(String(row.canonical_email || '').toLowerCase());
    if (gs.dropped_7d || inv) {
      return (
        <span className="font-medium text-rose-300">
          ● 掉固化 · {inv?.root_cause_label || gs.drop_reason || '需 :98 人工确认'}
        </span>
      );
    }
    const pSeals = Object.values(gs.phone_seals || {}).filter((v) => v && String(v.status || '').startsWith('sealed'));
    const firstPhone = pSeals[0] || null;
    const phoneTag = firstPhone
      ? `${firstPhone.device_model || firstPhone.phone_label || '云手机'}${firstPhone.adb_port ? `:${firstPhone.adb_port}` : ''}`
      : '';
    if (row.provider === 'gmail' && gs.seal_level === 'sealed') {
      return (
        <span className="text-emerald-300">
          ● 已固化{gs.pinned_proxy_port > 0 ? ` :${gs.pinned_proxy_port}` : ''}{gs.remaining_days > 0 ? ` · ${gs.remaining_days}天` : ''}{gs.status === 'logged_in' ? ' · 在线' : ''}
          {firstPhone && (
            <span className={`ml-1.5 ${firstPhone.can_receive_google_prompt ? 'text-cyan-300' : 'text-amber-300'}`}>
              · 📱{phoneTag}
            </span>
          )}
        </span>
      );
    }
    if (row.otp_capabilities?.ready) {
      return <span className="text-slate-400">● {row.otp_capabilities.hint || '可直收验证码'}</span>;
    }
    if (row.provider === 'gmail' && gs.seal_level === 'staged') {
      return <span className="text-amber-300">● 待固化{gs.pinned_proxy_port > 0 ? ` :${gs.pinned_proxy_port}` : ''}</span>;
    }
    return <span className="text-slate-500">● {row.note ? row.note : '未固化'}</span>;
  }

  function renderInspector(row) {
    if (!row) {
      return (
        <div className="rounded-[24px] border border-slate-800/90 bg-[#0d1322] p-8 text-center text-xs text-slate-400">
          选择左侧任意邮箱查看固化状态、2FA、收码与关联账号池
        </div>
      );
    }
    const gs = row.gmail_session || {};
    const otpCaps = row.otp_capabilities || {};
    const liveTotp = getLiveTotp(row);
    const inv = dropInvMap.get(String(row.canonical_email || '').toLowerCase());
    const isDropped = Boolean(gs.dropped_7d || inv);
    const isSealed = (gs.seal_level || row.seal_status?.level || 'unsealed') === 'sealed';
    const isSealingRow = runningSealEmails.has(row.canonical_email);
    const canOpenDesktop = row.provider === 'gmail' || gs.has_persistent_profile || isSealed;
    const phoneSealsList = Object.entries(gs.phone_seals || {}).filter(([, v]) => v && String(v.status || '').startsWith('sealed'));
    const expForensic = Boolean(expandedDropEmail[row.canonical_email]);
    const bindings = Array.isArray(row.bindings) ? row.bindings : [];
    const rowSeals = {
      hosts: isSealed ? { leishen: { status: 'sealed', host_label: '雷神主机' } } : {},
      phones: gs.phone_seals || {},
    };

    return (
      <div className="space-y-4 rounded-[24px] border border-slate-800/90 bg-[#0d1322] p-5 shadow-xl">
        {/* Inspector Header */}
        <div className="flex items-start justify-between gap-2.5">
          <div className="flex min-w-0 items-start gap-3">
            {renderProviderIcon(row.provider)}
            <div className="min-w-0">
              <div className="break-all font-mono text-sm font-semibold text-slate-50 select-all">
                {row.canonical_email}
              </div>
              {row.recovery_email && (
                <div className="mt-0.5 truncate text-[11px] text-slate-400">
                  辅助邮箱: <span className="font-mono text-slate-300">{row.recovery_email}</span>
                </div>
              )}
              {row.note && (
                <div className="mt-0.5 line-clamp-2 text-[11px] text-slate-500" title={row.note}>
                  {row.note}
                </div>
              )}
            </div>
          </div>
          <button
            type="button"
            onClick={() => copyValue(`em:${row.canonical_email}`, row.canonical_email, '邮箱')}
            className="shrink-0 rounded-lg border border-slate-700/80 bg-[#151e33] px-2.5 py-1 text-[11px] font-medium text-slate-200 transition hover:border-cyan-500/50"
          >
            {copiedId === `em:${row.canonical_email}` ? '已复制' : '复制'}
          </button>
        </div>

        {/* 4 Clean Primary Quick Action Tiles */}
        <div className="grid grid-cols-2 gap-2 text-xs">
          <button
            type="button"
            onClick={() => openEmailDrawer(row, { focusSection: 'inbox', autoFetch: false })}
            className="inline-flex items-center justify-center gap-1.5 rounded-xl bg-cyan-500 px-3 py-2.5 font-semibold text-slate-950 transition hover:bg-cyan-400"
          >
            <MailOpen className="h-3.5 w-3.5" /> 打开收件箱
          </button>
          <button
            type="button"
            onClick={() => openEmailDrawer(row, { focusSection: 'otp', autoFetch: false })}
            className="inline-flex items-center justify-center gap-1.5 rounded-xl border border-slate-700 bg-[#151e33] px-3 py-2.5 font-semibold text-slate-100 transition hover:bg-[#1b2742]"
          >
            <Inbox className="h-3.5 w-3.5 text-cyan-300" /> 读取验证码
          </button>
          {canOpenDesktop ? (
            <button
              type="button"
              disabled={openingDesktopEmail === row.canonical_email}
              onClick={() => openEmailInRemoteDesktop(row.canonical_email, { target: 'recovery' })}
              className="inline-flex items-center justify-center gap-1.5 rounded-xl border border-slate-800 bg-[#090d16] px-3 py-2 text-[11.5px] font-medium text-emerald-200 transition hover:border-emerald-500/40 hover:bg-emerald-950/25 disabled:opacity-50"
            >
              <Monitor className="h-3.5 w-3.5" />
              {openingDesktopEmail === row.canonical_email ? '打开中...' : '浏览器打开'}
            </button>
          ) : (
            <button
              type="button"
              onClick={() => openEmailDrawer(row, { focusSection: 'edit' })}
              className="inline-flex items-center justify-center gap-1.5 rounded-xl border border-slate-800 bg-[#090d16] px-3 py-2 text-[11.5px] font-medium text-slate-200 transition hover:border-slate-600"
            >
              <Edit3 className="h-3.5 w-3.5" /> 编辑凭据
            </button>
          )}
          <button
            type="button"
            onClick={() => openEmailDrawer(row, { focusSection: 'overview' })}
            className="inline-flex items-center justify-center gap-1.5 rounded-xl border border-slate-800 bg-[#090d16] px-3 py-2 text-[11.5px] font-medium text-slate-200 transition hover:border-slate-600"
          >
            <KeyRound className="h-3.5 w-3.5 text-amber-300" /> 完整详情
          </button>
        </div>

        {/* Contextual Drop Alert Card (ONLY when this email actually dropped!) */}
        {isDropped && (
          <div className="space-y-2 rounded-2xl border border-rose-500/45 bg-rose-950/25 p-3.5 text-xs">
            <div className="flex items-center gap-1.5 font-semibold text-rose-200">
              <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-rose-400" />
              <span>{inv?.root_cause_label || '7天掉固化 · 需重新验证'}</span>
            </div>
            <p className="text-[11.5px] leading-relaxed text-slate-200">
              {inv?.recommended_action || inv?.diagnosis || gs.drop_reason || gs.last_error || 'Google 会话需要重新验证固化。'}
            </p>
            <div className="flex flex-wrap items-center gap-2 pt-0.5">
              {inv?.has_password && (
                <button
                  type="button"
                  onClick={() => runDropAutoHeal([row.canonical_email])}
                  className="rounded-lg bg-emerald-500 px-3 py-1.5 text-[11px] font-semibold text-slate-950 hover:bg-emerald-400"
                >
                  自动自愈
                </button>
              )}
              <button
                type="button"
                onClick={() => sealAndSyncGmails([row.canonical_email], { verifyOnline: true })}
                className="rounded-lg border border-cyan-500/45 bg-cyan-500/15 px-3 py-1.5 text-[11px] font-semibold text-cyan-100 hover:bg-cyan-500/25"
              >
                接入 :98 恢复
              </button>
              <button
                type="button"
                onClick={() => setExpandedDropEmail((p) => ({ ...p, [row.canonical_email]: !p[row.canonical_email] }))}
                className="px-1.5 py-1 text-[11px] text-cyan-300 hover:underline"
              >
                {expForensic ? '收起日志' : '查看取证日志'}
              </button>
            </div>
            {expForensic && (
              <div className="space-y-1.5 rounded-xl border border-slate-800 bg-[#080d18] p-2.5 font-mono text-[10.5px] leading-relaxed text-slate-300">
                {inv?.diagnosis && <div>取证诊断：{inv.diagnosis}</div>}
                {Array.isArray(inv?.risk_platforms) && inv.risk_platforms.length > 0 && (
                  <div className="text-amber-200">触发平台：{inv.risk_platforms.join(' · ')}</div>
                )}
                {inv?.auto_heal_last_at > 0 && (
                  <div className="text-cyan-200">
                    最近自动自愈 ({fmtAgo(inv.auto_heal_last_at)})：{inv.auto_heal_detail || inv.auto_heal_status}
                  </div>
                )}
                {!inv && gs.drop_reason && <div>{gs.drop_reason}</div>}
              </div>
            )}
          </div>
        )}

        {/* Prominent Module 1: 永久固化中心 (Host + Phone Sealing Front & Center) */}
        <div className="space-y-3 rounded-2xl border border-emerald-500/30 bg-[#09121e] p-3.5 shadow-inner">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <span className="flex h-6 w-6 items-center justify-center rounded-lg border border-emerald-500/40 bg-emerald-500/15 text-emerald-300">
                <ShieldCheck className="h-3.5 w-3.5" />
              </span>
              <span className="text-[13px] font-bold tracking-tight text-slate-50">永久固化中心</span>
            </div>
            <span className={`rounded-full border px-2 py-0.5 text-[10.5px] font-semibold ${
              isSealed
                ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200'
                : 'border-amber-500/40 bg-amber-500/15 text-amber-200'
            }`}>
              {isSealed ? '主机已固化' : (gs.seal_label || '待固化')}
            </span>
          </div>

          {/* Primary Host & Phone Seal Action Buttons (Prominent, impossible to miss!) */}
          {row.provider === 'gmail' && (
            <div className="rounded-xl border border-slate-800/90 bg-[#070c16] p-2.5">
              <SealTargetButtons
                size="sm"
                seals={rowSeals}
                proxyPort={Number(gs.pinned_proxy_port || 0)}
                targets={sealTargets}
                busyKind={isSealingRow ? 'host' : (phoneSealPane?.email === row.canonical_email && phoneSealPane?.busy ? 'phone' : '')}
                hostLabel={isSealingRow ? '主机固化中' : (isSealed ? '主机重固化' : '固化到主机')}
                phoneLabel="固化到手机"
                onRefreshTargets={refreshSealTargets}
                onSelectHost={(h) => {
                  if (h.id === 'thinkbook') {
                    launchLocalGmailPopup(row.canonical_email);
                  } else {
                    sealAndSyncGmails([row.canonical_email], { verifyOnline: true });
                  }
                }}
                onSelectPhone={(p) => startPhoneSealForRow(row, p)}
              />
            </div>
          )}

          {/* Host + Phone Status Cards */}
          <div className="space-y-2 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800/90 bg-[#070c16] px-3 py-2">
              <div className="space-y-0.5">
                <div className="text-[10.5px] text-slate-400">主机固化 & 隔离</div>
                <div className={`font-mono text-[11.5px] font-semibold ${isSealed ? 'text-emerald-300' : 'text-slate-400'}`}>
                  {isSealed
                    ? `${gs.pinned_proxy_port > 0 ? `:${gs.pinned_proxy_port}` : '已固化'}${gs.remaining_days > 0 ? ` · ${gs.remaining_days}天` : ''}`
                    : (gs.seal_label || '未固化')}
                </div>
              </div>
              {row.provider === 'gmail' && isSealed && (
                gs.session_isolation === 'shared_cloned_sid' ? (
                  <button
                    type="button"
                    onClick={() => runDecoupleSharedSessions([row.canonical_email])}
                    className="rounded-md border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 text-[10px] font-medium text-amber-200 hover:bg-amber-500/25"
                  >
                    共享 SID · 点此脱钩
                  </button>
                ) : (
                  <div className="text-[10.5px] font-medium text-teal-300">🔗 独立 SID · 正常</div>
                )
              )}
            </div>

            <div className="space-y-2 rounded-xl border border-slate-800/90 bg-[#070c16] p-2.5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-[10.5px] font-medium text-slate-400">已固化手机设备 ({phoneSealsList.length})</span>
                {row.provider === 'gmail' && (
                  <a
                    href="https://myaccount.google.com/device-activity"
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-0.5 text-[10px] font-medium text-cyan-400 hover:underline"
                    title="在浏览器打开 Google 官方「您的设备」列表核对真实登记情况"
                  >
                    核对 Google 设备 <ExternalLink className="h-2.5 w-2.5" />
                  </a>
                )}
              </div>
              {phoneSealsList.length === 0 ? (
                <div className="text-[11px] font-medium text-slate-500">尚未固化到任何手机</div>
              ) : (
                <div className="space-y-2">
                  {phoneSealsList.map(([pid, pv]) => {
                    const isGms = pv.gms_bound === true || pv.seal_tier === 'gms_system';
                    const isCold = pv.status === 'sealed_cold';
                    const isPromptReady = Boolean(pv.can_receive_google_prompt);
                    const wakeKey = `${row.canonical_email}:${pid}`;
                    const hasWarn = isGms && (pv.gmail_app_ready === false || pv.screen_lock_secure === false || pv.play_protect_blocked === true);
                    return (
                      <div key={pid} className="space-y-1.5 rounded-lg border border-slate-800 bg-[#0c1322] p-2">
                        <div className="flex flex-wrap items-center justify-between gap-1.5">
                          <div className="flex min-w-0 items-center gap-1.5">
                            <Smartphone className={`h-3.5 w-3.5 shrink-0 ${isGms && !hasWarn ? 'text-cyan-300' : 'text-amber-300'}`} />
                            <span className="truncate text-[11px] font-semibold text-slate-100">
                              {pv.phone_label || pid}
                              {pv.device_model ? ` · ${pv.device_model}` : ''}
                            </span>
                            <span className={`rounded px-1.5 py-0.5 text-[9.5px] font-medium ${isCold ? 'bg-slate-800 text-slate-300' : 'bg-emerald-500/15 text-emerald-300'}`}>
                              {isCold ? '冷备 0 RAM' : '在线'}
                            </span>
                          </div>
                          <button
                            type="button"
                            disabled={wakingPhoneKey === wakeKey}
                            onClick={() => wakePhoneForRow(row.canonical_email, pid)}
                            className="shrink-0 rounded-md border border-cyan-500/45 bg-cyan-500/15 px-2 py-0.5 text-[10px] font-semibold text-cyan-200 hover:bg-cyan-500/25 disabled:opacity-50"
                          >
                            {wakingPhoneKey === wakeKey ? '唤醒中...' : (isCold ? '📲 唤醒打开' : '📲 打开设备')}
                          </button>
                        </div>

                        <div className="flex flex-wrap items-center gap-x-2.5 gap-y-0.5 font-mono text-[10px] text-slate-400">
                          {pv.slot_id && <span>槽位: <span className="text-slate-200">{pv.slot_id}</span></span>}
                          {pv.adb_port > 0 && <span>ADB: <span className="text-slate-200">:{pv.adb_port}</span></span>}
                          {pv.proxy_port > 0 && <span>代理: <span className="text-emerald-300">:{pv.proxy_port}</span></span>}
                          {pv.snapshot_mb > 0 && <span>快照: <span className="text-slate-200">{pv.snapshot_mb}MB</span></span>}
                        </div>

                        <div className="flex flex-wrap items-center gap-1 text-[9.5px]">
                          <span className={`rounded border px-1.5 py-0.5 font-medium ${isGms ? 'border-cyan-500/40 bg-cyan-500/10 text-cyan-200' : 'border-slate-700 bg-slate-900 text-slate-300'}`}>
                            {isGms ? 'GMS已写入' : '仅浏览器态'}
                          </span>
                          {pv.gmail_app_ready === false && (
                            <span className="rounded border border-rose-500/40 bg-rose-500/10 px-1.5 py-0.5 text-rose-200">
                              {pv.play_protect_blocked ? 'Gmail被Play Protect拦截' : 'Gmail App未安装'}
                            </span>
                          )}
                          {pv.gmail_app_ready === true && (
                            <span className="rounded border border-emerald-500/35 bg-emerald-500/10 px-1.5 py-0.5 text-emerald-200">
                              Gmail App已就绪
                            </span>
                          )}
                          {pv.screen_lock_secure === false && isGms && (
                            <span className="rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 text-amber-200">
                              未设锁屏
                            </span>
                          )}
                          {pv.cookie_count > 0 && (
                            <span className="rounded border border-slate-700 bg-slate-900/90 px-1.5 py-0.5 text-slate-300">
                              Chrome {pv.cookie_count} Cookie
                            </span>
                          )}
                          {pv.chrome_myaccount_cookie === false && pv.chrome_injected && (
                            <span className="rounded border border-amber-500/35 bg-amber-500/10 px-1.5 py-0.5 text-amber-200">
                              myaccount未登录
                            </span>
                          )}
                        </div>

                        {isGms && !isPromptReady && (
                          <div className="text-[10px] leading-snug text-amber-200/85">
                            提示：若账号已绑定真机（如手机/平板），Google 默认优先把数字弹窗发给真机；建议搭配 2FA 动态码或接入真机。
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </div>

          {/* Compact OTP / 2FA Strip */}
          <div className="divide-y divide-slate-800/80 overflow-hidden rounded-xl border border-slate-800/90 bg-[#070c16] text-xs">
            <div className="flex items-center justify-between gap-2 px-3 py-2">
              <span className="text-[11px] text-slate-400">收码通道</span>
              <span className={`truncate text-[11px] font-medium ${otpCaps.ready ? 'text-emerald-300' : 'text-slate-400'}`}>
                {otpCaps.ready ? (otpCaps.label || otpCaps.hint || '可直收验证码') : (otpCaps.hint || '待配置')}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2 px-3 py-2">
              <span className="text-[11px] text-slate-400">2FA 实时动态码</span>
              {liveTotp ? (
                <button
                  type="button"
                  onClick={() => copyValue(`totp:${row.canonical_email}`, liveTotp.code, '2FA 验证码')}
                  className="inline-flex items-center gap-1.5 font-mono text-xs font-bold text-cyan-300 hover:underline"
                >
                  <span>{fmtTotp(liveTotp.code)}</span>
                  <span className="font-normal text-slate-500">{liveTotp.rem}s</span>
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => openEmailDrawer(row, { focusSection: 'edit' })}
                  className="text-[11px] font-medium text-cyan-400 hover:underline"
                >
                  未配置 · 去补充
                </button>
              )}
            </div>
            {row.last_mail_fetch?.latest_code && (
              <div className="flex items-center justify-between gap-2 px-3 py-2">
                <span className="text-[11px] text-slate-400">最近邮件验证码</span>
                <button
                  type="button"
                  onClick={() => copyValue(`lcode:${row.canonical_email}`, row.last_mail_fetch.latest_code, '邮件验证码')}
                  className="rounded-md border border-cyan-500/35 bg-cyan-500/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-cyan-200"
                >
                  {row.last_mail_fetch.latest_code} · 复制
                </button>
              </div>
            )}
          </div>
        </div>

        {/* Prominent Module 2: 关联账号池 (Bold Section Header + Real Official Platform Logos!) */}
        {(() => {
          const okBindingsCnt = bindings.filter((b) => b.group !== 'invalid' && b.group !== 'limited').length;
          const badBindingsCnt = bindings.filter((b) => b.group === 'invalid').length;
          return (
            <div className="space-y-2.5 rounded-2xl border border-slate-700/80 bg-[#090f1d] p-3.5 shadow-inner">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="flex h-6 w-6 items-center justify-center rounded-lg border border-cyan-500/35 bg-cyan-500/15 text-cyan-300">
                    <Layers className="h-3.5 w-3.5" />
                  </span>
                  <span className="text-[13px] font-bold tracking-tight text-slate-50">关联账号池</span>
                  <span className="rounded-full bg-slate-800 px-2 py-0.5 font-mono text-[10.5px] font-semibold text-slate-200">
                    {bindings.length}
                  </span>
                  {okBindingsCnt > 0 && (
                    <span className="rounded-full bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-medium text-emerald-300">
                      {okBindingsCnt} 正常
                    </span>
                  )}
                  {badBindingsCnt > 0 && (
                    <span className="rounded-full bg-rose-500/15 px-1.5 py-0.5 text-[10px] font-medium text-rose-300">
                      {badBindingsCnt} 异常
                    </span>
                  )}
                </div>
                {row.provider === 'gmail' && isSealed && (
                  <button
                    type="button"
                    onClick={() => onboardAllGooglePlatforms([row.canonical_email], { forceRetry: true, interactiveHandoff: true })}
                    className="inline-flex items-center gap-1 rounded-full border border-cyan-500/45 bg-cyan-500/15 px-2.5 py-1 text-[11px] font-semibold text-cyan-200 transition hover:bg-cyan-500/25"
                  >
                    <Globe className="h-3 w-3" /> 登录全平台
                  </button>
                )}
              </div>

              {bindings.length > 0 ? (
                <div className="divide-y divide-slate-800/80 overflow-hidden rounded-xl border border-slate-800/90 bg-[#070b14] text-xs">
                  {bindings.map((b, idx) => {
                    const stLabel = b.active
                      ? '当前'
                      : b.group === 'invalid'
                        ? (b.status === 'missing_token' ? '缺令牌' : b.status === 'restricted_403' ? '403受限' : '需重登')
                        : b.group === 'limited'
                          ? '冷却中'
                          : '正常';
                    return (
                      <button
                        key={`${b.pool}:${b.account}:${idx}`}
                        type="button"
                        onClick={() => onSwitchPool && onSwitchPool(b.pool)}
                        title={`前往 ${b.pool_label} (${b.account}) · 原始状态: ${b.status || 'ok'}`}
                        className="flex w-full items-center justify-between gap-2.5 px-3 py-2.5 text-left transition hover:bg-slate-800/55"
                      >
                        <div className="flex min-w-0 items-center gap-2.5">
                          <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-slate-700/80 bg-[#0c1322]">
                            <PlatformLogo id={b.pool} size="sm" />
                          </span>
                          <div className="min-w-0">
                            <div className="truncate text-[12px] font-semibold text-slate-100">{b.pool_label}</div>
                            <div className="truncate font-mono text-[10.5px] text-slate-400">{b.account}</div>
                          </div>
                        </div>
                        <span
                          className={`shrink-0 rounded-full border px-2 py-0.5 text-[10.5px] font-semibold ${
                            b.active
                              ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-200'
                              : b.group === 'invalid'
                                ? 'border-rose-500/40 bg-rose-500/12 text-rose-200'
                                : b.group === 'limited'
                                  ? 'border-amber-500/40 bg-amber-500/12 text-amber-200'
                                  : 'border-emerald-500/35 bg-emerald-500/12 text-emerald-200'
                          }`}
                        >
                          {stLabel}
                        </span>
                      </button>
                    );
                  })}
                </div>
              ) : (
                <div className="rounded-xl border border-dashed border-slate-800 bg-[#070b14] px-3.5 py-4 text-center text-[11px] text-slate-500">
                  暂未绑定任何账号池（冷备库存）
                </div>
              )}
            </div>
          );
        })()}
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {/* 1. Unified iOS Navigation Bar */}
      <header ref={iosPopoverRef} className="relative flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2.5">
          {onGoHome && (
            <button
              type="button"
              onClick={onGoHome}
              className="inline-flex shrink-0 items-center gap-0.5 text-sm font-medium text-cyan-400 transition hover:text-cyan-300"
            >
              <ChevronLeft className="h-4 w-4" />
              <span>账号池</span>
            </button>
          )}
          <h1 className="truncate text-xl font-bold tracking-tight text-slate-50 sm:text-2xl">
            邮箱保险库
          </h1>
          <span className="hidden items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[10.5px] font-medium text-emerald-300 sm:inline-flex">
            <Lock className="h-3 w-3" /> 核心底座
          </span>
        </div>

        <div className="flex shrink-0 items-center gap-2">
          {/* [+] Add / Import / Harvest Popover */}
          <div className="relative">
            <button
              type="button"
              onClick={() => setIosPopover((v) => (v === 'add' ? null : 'add'))}
              title="新增或采集邮箱"
              className={`flex h-9 w-9 items-center justify-center rounded-full border transition ${
                iosPopover === 'add'
                  ? 'border-cyan-400/70 bg-cyan-500/20 text-cyan-200'
                  : 'border-slate-700/80 bg-[#151e33] text-cyan-400 hover:bg-[#1b2742]'
              }`}
            >
              <Plus className="h-4 w-4" />
            </button>
            {iosPopover === 'add' && (
              <div className="absolute right-0 top-full z-40 mt-2 w-60 divide-y divide-slate-800/80 overflow-hidden rounded-2xl border border-slate-700/90 bg-[#101829]/95 text-xs shadow-2xl backdrop-blur-xl">
                <button
                  type="button"
                  onClick={() => { setIosPopover(null); batchHarvestThinkbookChrome(); }}
                  className="flex w-full items-center justify-between px-4 py-2.5 text-left font-medium text-slate-100 hover:bg-slate-800/80"
                >
                  <span className="inline-flex items-center gap-2"><Sparkles className="h-3.5 w-3.5 text-emerald-300" /> 扫描 ThinkBook Chrome</span>
                  <span className="text-[10px] text-cyan-300">推荐</span>
                </button>
                <button
                  type="button"
                  onClick={() => { setIosPopover(null); openAddEmailModal(); }}
                  className="flex w-full items-center gap-2 px-4 py-2.5 text-left text-slate-100 hover:bg-slate-800/80"
                >
                  <Plus className="h-3.5 w-3.5 text-cyan-300" /> 新增邮箱到总账
                </button>
                <button
                  type="button"
                  onClick={() => { setIosPopover(null); setQuickSealModal({ open: true, email: '', password: '', totpSecret: '', recoveryEmail: '', batchText: '' }); }}
                  className="flex w-full items-center gap-2 px-4 py-2.5 text-left text-slate-100 hover:bg-slate-800/80"
                >
                  <KeyRound className="h-3.5 w-3.5 text-amber-300" /> Gmail 账密 2FA 登录固化
                </button>
                <button
                  type="button"
                  onClick={() => { setIosPopover(null); onboardAllGooglePlatforms(null, { forceRetry: true, interactiveHandoff: true }); }}
                  className="flex w-full items-center gap-2 px-4 py-2.5 text-left text-slate-200 hover:bg-slate-800/80"
                >
                  <Globe className="h-3.5 w-3.5 text-cyan-300" /> 已固化号登录全平台
                </button>
              </div>
            )}
          </div>

          {/* [↻] Refresh */}
          <button
            type="button"
            disabled={loading || refreshing}
            onClick={() => loadDirectory({ silent: false })}
            title="刷新全量邮箱状态"
            className="flex h-9 w-9 items-center justify-center rounded-full border border-slate-700/80 bg-[#151e33] text-slate-200 transition hover:bg-[#1b2742] disabled:opacity-60"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${(loading || refreshing) ? 'animate-spin text-cyan-300' : ''}`} />
          </button>

          {/* [•••] Secondary Steward Ops Popover */}
          <div className="relative">
            <button
              type="button"
              onClick={() => setIosPopover((v) => (v === 'more' ? null : 'more'))}
              title="更多管家工具"
              className={`flex h-9 w-9 items-center justify-center rounded-full border transition ${
                iosPopover === 'more'
                  ? 'border-cyan-400/70 bg-cyan-500/20 text-cyan-200'
                  : 'border-slate-700/80 bg-[#151e33] text-slate-200 hover:bg-[#1b2742]'
              }`}
            >
              <MoreHorizontal className="h-4 w-4" />
            </button>
            {iosPopover === 'more' && (
              <div className="absolute right-0 top-full z-40 mt-2 w-60 divide-y divide-slate-800/80 overflow-hidden rounded-2xl border border-slate-700/90 bg-[#101829]/95 text-xs shadow-2xl backdrop-blur-xl">
                <button
                  type="button"
                  onClick={() => { setIosPopover(null); setStewardModalOpen(true); }}
                  className="flex w-full items-center justify-between px-4 py-2.5 text-left font-medium text-slate-100 hover:bg-slate-800/80"
                >
                  <span className="inline-flex items-center gap-2"><Shield className="h-3.5 w-3.5 text-emerald-300" /> 管家策略与 6 重护盾</span>
                  <span className={`text-[10px] ${keepaliveConfig.enabled ? 'text-emerald-300' : 'text-slate-500'}`}>
                    {keepaliveConfig.enabled ? 'ON' : 'OFF'}
                  </span>
                </button>
                <button
                  type="button"
                  onClick={() => { setIosPopover(null); runBatchGmailKeepalive({ onlyStale: false }); }}
                  className="flex w-full items-center gap-2 px-4 py-2.5 text-left text-slate-200 hover:bg-slate-800/80"
                >
                  <ShieldCheck className="h-3.5 w-3.5 text-emerald-300" /> 全员保活 Gmail
                </button>
                <button
                  type="button"
                  onClick={() => { setIosPopover(null); runBatchGmailKeepalive({ onlyStale: true }); }}
                  className="flex w-full items-center gap-2 px-4 py-2.5 text-left text-slate-200 hover:bg-slate-800/80"
                >
                  <Play className="h-3.5 w-3.5 text-cyan-300" /> 一键补齐未登录
                </button>
                <button
                  type="button"
                  onClick={() => { setIosPopover(null); sealAndSyncGmails(null, { verifyOnline: true }); }}
                  className="flex w-full items-center gap-2 px-4 py-2.5 text-left text-slate-200 hover:bg-slate-800/80"
                >
                  <Lock className="h-3.5 w-3.5 text-cyan-300" /> 全部固化并同步 4 池
                </button>
                <button
                  type="button"
                  onClick={() => { setIosPopover(null); syncGmailProfilesOnly(); }}
                  className="flex w-full items-center gap-2 px-4 py-2.5 text-left text-slate-200 hover:bg-slate-800/80"
                >
                  <Layers className="h-3.5 w-3.5 text-slate-300" /> 同步池 Cookie
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setIosPopover(null);
                    if (onboardMatrix.open) setOnboardMatrix((p) => ({ ...p, open: false }));
                    else loadOnboardMatrix({ openPanel: true });
                  }}
                  className="flex w-full items-center gap-2 px-4 py-2.5 text-left text-slate-200 hover:bg-slate-800/80"
                >
                  <Layers className="h-3.5 w-3.5 text-amber-300" /> 全平台入池汇总
                </button>
                {sharedSidCount > 0 && (
                  <button
                    type="button"
                    onClick={() => { setIosPopover(null); runDecoupleSharedSessions(); }}
                    className="flex w-full items-center justify-between px-4 py-2.5 text-left text-amber-200 hover:bg-slate-800/80"
                  >
                    <span>无损脱钩共享 SID</span>
                    <span className="font-mono text-[10px]">{sharedDecoupleCount}</span>
                  </button>
                )}
              </div>
            )}
          </div>

          {/* SINGLE Primary Action */}
          <button
            type="button"
            disabled={isStewardRunning}
            onClick={runAccountSteward}
            title="立即运行账号管家：采集 + 秒固化 + 保活 + 自动导入各平台"
            className="inline-flex items-center gap-1.5 rounded-full bg-cyan-500 px-4 py-2 text-xs font-semibold text-slate-950 shadow-sm transition hover:bg-cyan-400 disabled:opacity-60"
          >
            <Sparkles className={`h-3.5 w-3.5 ${isStewardRunning ? 'animate-pulse' : ''}`} />
            {isStewardRunning ? '巡检中...' : '运行巡检'}
          </button>
        </div>
      </header>

      {/* 2. Compact 4-Card Apple Wallet KPI Strip + 1-Line Steward Status */}
      <section className="space-y-3 rounded-[24px] border border-slate-800/90 bg-[#0d1322] p-3.5 shadow-lg">
        <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
          <button
            type="button"
            onClick={() => {
              setScopeFilter('all');
              setProviderFilter('gmail');
              setCapFilter((cur) => (cur === 'gmail_sealed' ? 'all' : 'gmail_sealed'));
            }}
            className={`rounded-2xl border px-3.5 py-2.5 text-left transition ${
              capFilter === 'gmail_sealed'
                ? 'border-emerald-500/55 bg-emerald-950/25 shadow-sm'
                : 'border-slate-800/80 bg-[#080d18] hover:bg-slate-800/45'
            }`}
          >
            <div className="text-xs text-slate-400">永久固化</div>
            <div className="mt-0.5 font-mono text-xl font-bold tabular-nums text-emerald-400">
              {gmailSummary.sealed || 0} <span className="text-sm font-normal text-slate-500">/ {gmailSummary.total || 0}</span>
            </div>
            <div className="truncate text-[11px] text-slate-400">Gmail 在线 {gmailSummary.logged_in || 0}</div>
          </button>

          <button
            type="button"
            onClick={() => {
              if (capFilter === 'gmail_dropped_7d') {
                setCapFilter('all');
              } else {
                setScopeFilter('all');
                setProviderFilter('gmail');
                setCapFilter('gmail_dropped_7d');
                loadDropInvestigations();
              }
            }}
            className={`rounded-2xl border px-3.5 py-2.5 text-left transition ${
              capFilter === 'gmail_dropped_7d'
                ? 'border-rose-500/60 bg-rose-950/30 shadow-sm'
                : 'border-slate-800/80 bg-[#080d18] hover:bg-slate-800/45'
            }`}
          >
            <div className="flex items-center justify-between gap-1 text-xs text-slate-400">
              <span>待处理告警</span>
              {droppedCount > 0 && <span className="h-2 w-2 animate-pulse rounded-full bg-rose-500" />}
            </div>
            <div className={`mt-0.5 font-mono text-xl font-bold tabular-nums ${droppedCount > 0 ? 'text-rose-400' : 'text-emerald-400'}`}>
              {droppedCount}
            </div>
            <div className="truncate text-[11px] text-slate-400">
              {droppedCount > 0 ? '7天掉固化 · 点此处理' : '7天零掉固化'}
            </div>
          </button>

          <button
            type="button"
            onClick={() => {
              setScopeFilter('all');
              setProviderFilter('all');
              setCapFilter((cur) => (cur === 'has_2fa' ? 'all' : 'has_2fa'));
            }}
            className={`rounded-2xl border px-3.5 py-2.5 text-left transition ${
              capFilter === 'has_2fa'
                ? 'border-cyan-500/55 bg-cyan-950/25 shadow-sm'
                : 'border-slate-800/80 bg-[#080d18] hover:bg-slate-800/45'
            }`}
          >
            <div className="text-xs text-slate-400">已配 2FA</div>
            <div className="mt-0.5 font-mono text-xl font-bold tabular-nums text-cyan-400">{summary.with_2fa || 0}</div>
            <div className="truncate text-[11px] text-slate-400">点击筛选有动态码</div>
          </button>

          <button
            type="button"
            onClick={() => {
              setScopeFilter('all');
              setProviderFilter('all');
              setCapFilter((cur) => (cur === 'otp_ready' ? 'all' : 'otp_ready'));
            }}
            className={`rounded-2xl border px-3.5 py-2.5 text-left transition ${
              capFilter === 'otp_ready'
                ? 'border-indigo-500/55 bg-indigo-950/25 shadow-sm'
                : 'border-slate-800/80 bg-[#080d18] hover:bg-slate-800/45'
            }`}
          >
            <div className="text-xs text-slate-400">可直收验证码</div>
            <div className="mt-0.5 font-mono text-xl font-bold tabular-nums text-indigo-300">{summary.otp_ready || 0}</div>
            <div className="truncate text-[11px] text-slate-400">IMAP / 网页直通</div>
          </button>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 px-1 text-[11.5px] text-slate-400">
          <div className="flex min-w-0 items-center gap-2">
            <span className={`h-2 w-2 shrink-0 rounded-full ${keepaliveConfig.enabled ? 'bg-emerald-400' : 'bg-amber-400'}`} />
            <span className="truncate">
              定时管家 {keepaliveConfig.enabled ? `ON（每 ${keepaliveConfig.interval_min || 30} 分钟）` : '已暂停'}
              {keepaliveConfig?.last_tick_at > 0 ? ` · 上次巡检 ${fmtAgo(keepaliveConfig.last_tick_at)}` : ''}
              {` · 6 重防掉护盾运行正常（${indepSidText}）`}
              {(isThinkbookScanning || isOnboardRunning || isSealingAll) ? ' · 后台任务运行中' : ''}
            </span>
          </div>
          <button
            type="button"
            onClick={() => setStewardModalOpen(true)}
            className="shrink-0 font-medium text-cyan-400 hover:underline"
          >
            策略与护盾 ›
          </button>
        </div>
      </section>

      {/* Active Modals & Live Job Panes (Preserved 100%) */}
      <div className="space-y-3 empty:hidden">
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

      {phoneSealPane && (() => {
        const j = phoneSealPane.job || null;
        const phase = j?.phase || (phoneSealPane.busy ? 'booting' : 'running');
        const pauseReason = j?.pause_reason || '';
        const isColdDone = j?.status === 'done' && j?.phone_seal?.status === 'sealed_cold';
        const isOnline = !phoneSealPane.busy && !isColdDone;
        const logs = Array.isArray(j?.logs) ? j.logs : (phoneSealPane.message ? [phoneSealPane.message] : []);
        const isGmsBound = Boolean(j?.gms_bound || j?.phone_seal?.gms_bound);

        const bannerMeta = (() => {
          if (phase === 'waiting_human' && pauseReason === 'captcha') {
            return {
              cls: 'border-amber-500/55 bg-amber-500/15 text-amber-100',
              badge: '⏸ 等待人工点一次人机验证',
              text: '检测到 Google 人机验证（reCAPTCHA），系统已严格停止一切自动点击。请在左侧竖屏手机中手动勾选「I’m not a robot」并点下一步，通过后自动继续绑定 GMS 与快照固化！',
            };
          }
          if (phase === 'waiting_human') {
            return {
              cls: 'border-amber-500/50 bg-amber-500/12 text-amber-100',
              badge: '⏸ 等待人工补充确认',
              text: j?.message || '请在左侧竖屏手机中完成当前验证步骤，完成后系统自动继续系统级 GMS 绑号。',
            };
          }
          if (phase === 'awake_verify') {
            return {
              cls: 'border-cyan-500/50 bg-cyan-500/15 text-cyan-100',
              badge: j?.can_receive_google_prompt ? '📲 设备在线' : '📲 设备在线（需核对锁屏/Gmail）',
              text: isGmsBound
                ? (j?.message || '该设备已写入 Android AccountManager。注意：若账号已绑定真机，Google 默认仍会优先将数字弹窗发给真机，可在验证页点 More ways to verify 切换 2FA。')
                : '手机已唤醒，当前尚未检测到系统级 GMS 账号，可点击下方「➕ 打开 GMS 系统绑号」。',
            };
          }
          if (phase === 'done') {
            return {
              cls: (isGmsBound && j?.can_receive_google_prompt)
                ? 'border-emerald-500/50 bg-emerald-500/15 text-emerald-100'
                : 'border-amber-500/45 bg-amber-500/12 text-amber-100',
              badge: isGmsBound
                ? (j?.can_receive_google_prompt ? '✅ GMS 已写入（锁屏/Gmail 就绪）' : '⚠️ GMS 已写入（未设锁屏或 Gmail 未就绪）')
                : '🌐 已保存（仅浏览器态）',
              text: j?.message || '手机固化已完成。',
            };
          }
          if (phase === 'error') {
            return {
              cls: 'border-rose-500/50 bg-rose-500/15 text-rose-100',
              badge: '❌ 启动异常',
              text: j?.message || '手机 GMS 绑号任务遇到错误，请重试。',
            };
          }
          return {
            cls: 'border-cyan-500/45 bg-cyan-500/12 text-cyan-100',
            badge: '🤖 自动绑定系统级 GMS 中',
            text: j?.message || '系统正在后台自动执行：打开 Android Google 账号向导 → 自动填邮箱 → 自动填已存密码/2FA → 自动同意 Google 服务协议 → 校验 AccountManager 并安装 Gmail App...',
          };
        })();

        return (
          <div ref={phoneSealRef} className="overflow-hidden rounded-3xl border border-cyan-500/45 bg-[#0b1220] shadow-2xl shadow-black/50">
            {/* Top Bar */}
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/90 bg-[#080d18] px-4 py-3">
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <span className={`h-2.5 w-2.5 rounded-full ${phase === 'done' ? 'bg-emerald-400' : 'animate-pulse bg-cyan-400'}`} />
                <Smartphone className="h-4 w-4 text-cyan-300" />
                <span className="font-semibold text-slate-100">
                  📱 手机系统级 GMS 固化工作台：{phoneSealPane.shortLabel || phoneSealPane.label}
                </span>
                <span className="rounded-md border border-slate-700 bg-slate-900 px-2 py-0.5 font-mono text-[11px] text-slate-100">
                  {phoneSealPane.email}
                </span>
                {phoneSealPane.proxyPort > 0 && (
                  <span className="rounded-md border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 font-mono text-[11px] text-emerald-200">
                    🔒 同号同代理 :{phoneSealPane.proxyPort}
                  </span>
                )}
                <span className="rounded-md border border-cyan-500/35 bg-cyan-500/10 px-2 py-0.5 text-[10.5px] font-medium text-cyan-200">
                  {bannerMeta.badge}
                </span>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                {phoneSealPane.mode === 'isolated' && (
                  <label className="inline-flex cursor-pointer select-none items-center gap-1.5 text-[11px] text-slate-300">
                    <input
                      type="checkbox"
                      checked={phoneAutoSleep}
                      onChange={(e) => {
                        const v = e.target.checked;
                        setPhoneAutoSleep(v);
                        if (phoneSealPane.jobId) {
                          runPhoneJobAction('set_auto_sleep', { auto_sleep_cloud: v });
                        }
                      }}
                      className="accent-cyan-500"
                    />
                    <span>绑完自动快照并冷备 (0 RAM)</span>
                  </label>
                )}
                {!phoneSealPane.busy && phase !== 'done' && (
                  <ActionBtn
                    size="xs"
                    variant="success"
                    loading={Boolean(phoneSealPane.completing) || phoneActionBusy === 'complete_now'}
                    onClick={completePhoneSealNow}
                  >
                    <CheckCircle2 className="h-3.5 w-3.5" />
                    立即核验 GMS 并固化
                  </ActionBtn>
                )}
                {!phoneSealPane.busy && phoneSealPane.mode === 'isolated' && !isColdDone && (
                  <ActionBtn
                    size="xs"
                    variant="default"
                    loading={phoneActionBusy === 'sleep_now'}
                    onClick={() => runPhoneJobAction('sleep_now')}
                    title="打快照并将该云手机容器停机归零内存，下次需要接数字验证时一键唤醒"
                  >
                    ❄️ 停机冷备 (0 RAM)
                  </ActionBtn>
                )}
                {!phoneSealPane.busy && !isColdDone && phoneSealPane.target && (
                  <ActionBtn
                    size="xs"
                    variant="default"
                    onClick={() => {
                      const qs = new URLSearchParams({
                        standalone: 'phone',
                        target: phoneSealPane.target,
                        email: phoneSealPane.email || '',
                        label: phoneSealPane.label || '',
                        shortLabel: phoneSealPane.shortLabel || '',
                        mode: phoneSealPane.mode || 'isolated',
                        phoneId: phoneSealPane.phoneId || '',
                        slotId: phoneSealPane.slotId || '',
                        proxyPort: String(phoneSealPane.proxyPort || 0),
                        jobId: phoneSealPane.jobId || '',
                        msg: phoneSealPane.message || '',
                      });
                      window.open(`/?${qs.toString()}`, `agui_phone_${phoneSealPane.slotId || 'emu'}`, 'popup=yes,width=450,height=890,resizable=yes');
                    }}
                    title="弹出按真实手机比例裁切好的独立浏览器窗口操作（如同手机模拟器）"
                  >
                    <ExternalLink className="h-3.5 w-3.5 text-cyan-300" />
                    弹出独立手机窗
                  </ActionBtn>
                )}
                <ActionBtn size="xs" variant="danger" onClick={closePhoneSealPane}>
                  关闭工作台
                </ActionBtn>
              </div>
            </div>

            {/* Main 2-Column Body: Left Portrait Phone Bezel + Right Automation Console */}
            <div className="flex flex-col items-center gap-5 p-4 lg:flex-row lg:items-start">
              {/* Left: Portrait Phone Chassis (NO horizontal stretch!) */}
              <div className="flex w-full justify-center lg:w-[385px] lg:shrink-0">
                {phoneSealPane.busy ? (
                  <div className="flex h-[640px] w-full max-w-[360px] flex-col items-center justify-center gap-3 rounded-[40px] border-2 border-slate-700/80 bg-[#060a12] p-6 text-center shadow-2xl">
                    <RefreshCw className="h-7 w-7 animate-spin text-cyan-400" />
                    <div className="text-xs font-semibold text-slate-100">正在启动 {phoneSealPane.shortLabel || phoneSealPane.label}</div>
                    <div className="text-[11px] text-slate-400">
                      正在挂载独立网络命名空间（同号同代理）、禁用 WebView Browser Tester 并拉起 Android GMS Google 账号绑定向导...
                    </div>
                  </div>
                ) : isColdDone ? (
                  <div className="flex h-[640px] w-full max-w-[360px] flex-col items-center justify-center gap-4 rounded-[40px] border-2 border-emerald-500/50 bg-gradient-to-b from-[#0a1626] to-[#050811] p-6 text-center shadow-2xl">
                    <div className="flex h-14 w-14 items-center justify-center rounded-2xl border border-emerald-500/40 bg-emerald-500/15 text-2xl">
                      📱
                    </div>
                    <div className="space-y-1.5">
                      <div className="text-sm font-bold text-emerald-200">
                        {isGmsBound ? 'GMS 系统级已绑定 · 冷备待命' : '手机会话已快照 · 冷备待命'}
                      </div>
                      <div className="font-mono text-[11px] text-slate-400">{phoneSealPane.email}</div>
                      <div className="text-[11.5px] text-slate-300">
                        当前云手机已打持久化快照并释放为 <b>0 MB 内存</b>。当 Google 登录需要在手机上点击数字验证时，点击下方按钮即可秒级唤醒接码。
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => wakePhoneForRow(phoneSealPane.email, phoneSealPane.phoneId)}
                      className="inline-flex items-center gap-1.5 rounded-full bg-cyan-500 px-5 py-2 text-xs font-semibold text-slate-950 transition hover:bg-cyan-400"
                    >
                      📲 立即唤醒手机接数字验证
                    </button>
                  </div>
                ) : (
                  <PhoneChassisCard
                    key={`email-gms-phone:${phoneSealPane.email}:${phoneSealPane.target}`}
                    layoutMode="single"
                    isActive={isActive}
                    focused
                    mobileBusy={phoneActionBusy}
                    phone={{
                      id: phoneSealPane.phoneId,
                      target: phoneSealPane.target,
                      name: phoneSealPane.shortLabel || phoneSealPane.label,
                      subtitle: phoneSealPane.email,
                      model: 'Android 13 GMS · Google Play Services',
                      serial: j?.adb_serial || phoneSealPane.slotId || phoneSealPane.target,
                      proxyPort: Number(phoneSealPane.proxyPort || 0),
                      resolution: '540 × 960',
                      kind: phoneSealPane.mode === 'isolated'
                        ? 'social-emulator'
                        : (phoneSealPane.mode === 'minimal' ? 'emulator' : 'physical'),
                      online: isOnline,
                      paused: false,
                      memUsedMb: 0,
                      memLimitMb: 1536,
                      snapshots: [],
                      components: [],
                    }}
                    onCaptureSeal={completePhoneSealNow}
                    onLaunchApp={() => runPhoneJobAction('open_gmail_app')}
                    onStopPhone={phoneSealPane.mode === 'isolated' ? () => runPhoneJobAction('sleep_now') : undefined}
                  />
                )}
              </div>

              {/* Right: Live GMS State Machine Banner, 4-Pillar Status, Helper Actions & Step Console */}
              <div className="min-w-0 flex-1 space-y-3.5">
                {/* Phase Banner */}
                <div className={`rounded-2xl border px-4 py-3 text-xs leading-relaxed ${bannerMeta.cls}`}>
                  <div className="font-semibold">{bannerMeta.badge}</div>
                  <div className="mt-1 opacity-95">{bannerMeta.text}</div>
                </div>

                {/* 4-Stage Deep GMS Binding Indicators */}
                <div className="grid grid-cols-2 gap-2 text-[11px] sm:grid-cols-4">
                  {[
                    {
                      title: '1. 设备身份 & 代理',
                      ok: !phoneSealPane.busy,
                      sub: `${j?.device_model || 'SM-S918B'}${j?.adb_port ? `:${j.adb_port}` : ''}${phoneSealPane.proxyPort ? ` · :${phoneSealPane.proxyPort}` : ''}`,
                    },
                    {
                      title: '2. 系统 GMS & 锁屏',
                      ok: isGmsBound && Boolean(j?.screen_lock_secure),
                      sub: isGmsBound
                        ? (j?.screen_lock_secure ? 'GMS已写入 · 已设锁屏' : 'GMS已写入 · 未设锁屏')
                        : '等待写入 AccountManager',
                    },
                    {
                      title: '3. Gmail App 状态',
                      ok: Boolean(j?.gmail_app_ready) && !j?.play_protect_blocked,
                      sub: j?.play_protect_blocked
                        ? '被 Play Protect 拦截'
                        : (j?.gmail_app_ready ? '已安装可用' : '未安装（安装超时/不兼容）'),
                    },
                    {
                      title: '4. Chrome 网页态',
                      ok: Boolean(j?.chrome_injected) && Boolean(j?.chrome_myaccount_cookie),
                      sub: j?.chrome_injected
                        ? `${j?.cookie_count || 0} Cookie${j?.chrome_myaccount_cookie ? '' : ' · myaccount未登录'}`
                        : '未同步网页 Cookie',
                    },
                  ].map((stItem) => (
                    <div
                      key={stItem.title}
                      className={`rounded-xl border px-3 py-2 ${
                        stItem.ok
                          ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-200'
                          : 'border-slate-800 bg-[#080d18] text-slate-400'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-1 font-semibold">
                        <span className="truncate">{stItem.title}</span>
                        <span>{stItem.ok ? '✓' : '…'}</span>
                      </div>
                      <div className="mt-0.5 truncate text-[10px] opacity-85">{stItem.sub}</div>
                    </div>
                  ))}
                </div>

                {/* Manual Breakpoint Quick Helper Controls */}
                {!phoneSealPane.busy && !isColdDone && phoneSealPane.jobId && (
                  <div className="space-y-2 rounded-2xl border border-slate-800/90 bg-[#080d18] p-3">
                    <div className="flex items-center justify-between text-[11px] text-slate-400">
                      <span className="font-semibold text-slate-200">断点辅助操控（人工过完验证后自动接管，也可手动一键触发）</span>
                      {j?.last_screen && (
                        <span className="font-mono text-[10px] text-cyan-300">当前识别画面: {j.last_screen}</span>
                      )}
                    </div>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <ActionBtn size="xs" variant="primary" loading={phoneActionBusy === 'resume_auto'} onClick={() => runPhoneJobAction('resume_auto')}>
                        ▶️ 继续自动步骤
                      </ActionBtn>
                      <ActionBtn size="xs" loading={phoneActionBusy === 'open_gms_add'} onClick={() => runPhoneJobAction('open_gms_add')}>
                        ➕ 打开 GMS 系统绑号
                      </ActionBtn>
                      <ActionBtn size="xs" loading={phoneActionBusy === 'open_gmail_app'} onClick={() => runPhoneJobAction('open_gmail_app')}>
                        📧 打开 Gmail App
                      </ActionBtn>
                      <ActionBtn size="xs" loading={phoneActionBusy === 'open_google_devices'} onClick={() => runPhoneJobAction('open_google_devices')}>
                        🔍 核对 Google 设备
                      </ActionBtn>
                      <ActionBtn size="xs" loading={phoneActionBusy === 'inject_chrome'} onClick={() => runPhoneJobAction('inject_chrome')}>
                        🌐 同步 Chrome Cookie
                      </ActionBtn>
                      <ActionBtn size="xs" loading={phoneActionBusy === 'fill_email'} onClick={() => runPhoneJobAction('fill_email')}>
                        📋 填邮箱
                      </ActionBtn>
                      <ActionBtn size="xs" loading={phoneActionBusy === 'fill_password'} onClick={() => runPhoneJobAction('fill_password')}>
                        🔑 填密码
                      </ActionBtn>
                      <ActionBtn size="xs" loading={phoneActionBusy === 'fill_totp'} onClick={() => runPhoneJobAction('fill_totp')}>
                        🛡️ 填 2FA
                      </ActionBtn>
                      <ActionBtn size="xs" loading={phoneActionBusy === 'press_enter'} onClick={() => runPhoneJobAction('press_enter')}>
                        ⏎ 下一步
                      </ActionBtn>
                    </div>
                  </div>
                )}

                {/* Real-time Automation Step Log Console */}
                <div className="overflow-hidden rounded-2xl border border-slate-800/90 bg-[#060a12]">
                  <div className="flex items-center justify-between border-b border-slate-800/80 px-3.5 py-2 text-[11px] text-slate-400">
                    <span className="font-semibold text-slate-200">实时 GMS 自动绑号日志</span>
                    <span className="font-mono text-[10px]">{logs.length} 条记录</span>
                  </div>
                  <div className="max-h-[270px] space-y-1 overflow-y-auto p-3 font-mono text-[11px] leading-relaxed text-slate-300">
                    {logs.map((line, idx) => (
                      <div
                        key={`${idx}:${line.slice(0, 24)}`}
                        className={
                          line.includes('🎉') || line.includes('✅')
                            ? 'text-emerald-300'
                            : line.includes('⏸') || line.includes('⚠️')
                              ? 'text-amber-300'
                              : line.includes('❌')
                                ? 'text-rose-300'
                                : 'text-slate-300'
                        }
                      >
                        {line}
                      </div>
                    ))}
                    <div ref={phoneLogsEndRef} />
                  </div>
                </div>
              </div>
            </div>
          </div>
        );
      })()}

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
                                      navigateToTab: true,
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

      {/* 3. Single Slim Filter & Search Bar */}
      <section className="flex flex-wrap items-center gap-2.5">
        {/* 3-Segment Scope Control */}
        <div className="inline-flex shrink-0 rounded-xl border border-slate-800 bg-[#0d1322] p-1 text-xs">
          <button
            type="button"
            onClick={() => { setScopeFilter('all'); if (capFilter === 'gmail_dropped_7d') setCapFilter('all'); }}
            className={`whitespace-nowrap rounded-lg px-3 py-1.5 transition tabular-nums ${
              scopeFilter === 'all' && capFilter !== 'gmail_dropped_7d'
                ? 'bg-cyan-500 font-semibold text-slate-950'
                : 'text-slate-400 hover:text-slate-200'
            }`}
          >
            全部 {summary.total || 0}
          </button>
          <button
            type="button"
            onClick={() => { setScopeFilter('pooled'); if (capFilter === 'gmail_dropped_7d') setCapFilter('all'); }}
            className={`whitespace-nowrap rounded-lg px-3 py-1.5 transition tabular-nums ${
              scopeFilter === 'pooled' && capFilter !== 'gmail_dropped_7d'
                ? 'bg-cyan-500 font-semibold text-slate-950'
                : 'text-slate-400 hover:text-slate-200'
            }`}
          >
            在用 {summary.pooled || 0}
          </button>
          <button
            type="button"
            onClick={() => {
              setScopeFilter('all');
              setProviderFilter('gmail');
              setCapFilter('gmail_dropped_7d');
              loadDropInvestigations();
            }}
            className={`whitespace-nowrap rounded-lg px-3 py-1.5 transition tabular-nums ${
              capFilter === 'gmail_dropped_7d'
                ? 'bg-rose-500 font-semibold text-white'
                : droppedCount > 0 ? 'text-rose-300 hover:text-rose-200' : 'text-slate-400 hover:text-slate-200'
            }`}
          >
            待处理 {droppedCount}
          </button>
        </div>

        {/* Domain Select */}
        <select
          value={providerFilter}
          onChange={(e) => setProviderFilter(e.target.value)}
          className="shrink-0 rounded-xl border border-slate-800 bg-[#0d1322] px-3 py-2 text-xs text-slate-100 outline-none focus:border-cyan-500"
        >
          <option value="all">全部域名 ({scopedCounts.prov.all})</option>
          <option value="gmail">Gmail ({scopedCounts.prov.gmail})</option>
          <option value="outlook">Outlook / MS ({scopedCounts.prov.outlook})</option>
          <option value="icloud">iCloud ({scopedCounts.prov.icloud})</option>
          {scopedCounts.prov.other > 0 && <option value="other">其他 ({scopedCounts.prov.other})</option>}
        </select>

        {/* Clean Search Input */}
        <div className="relative min-w-[200px] flex-1">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="搜索邮箱、账号池槽位、辅助邮箱或备注…"
            className="w-full rounded-xl border border-slate-800 bg-[#0d1322] py-2 pl-9 pr-8 text-xs text-slate-100 placeholder:text-slate-500 outline-none focus:border-cyan-500"
          />
          {search && (
            <button
              type="button"
              onClick={() => setSearch('')}
              className="absolute right-2.5 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-200"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
        </div>

        {/* Advanced Filter & Sort Popover */}
        <div ref={filterPopoverRef} className="relative shrink-0">
          <button
            type="button"
            onClick={() => setIosPopover((v) => (v === 'filter' ? null : 'filter'))}
            className={`inline-flex items-center gap-1.5 rounded-xl border px-3.5 py-2 text-xs font-medium transition ${
              advFilterActive || iosPopover === 'filter'
                ? 'border-cyan-500/55 bg-cyan-500/15 text-cyan-100'
                : 'border-slate-800 bg-[#0d1322] text-slate-200 hover:bg-[#151e33]'
            }`}
          >
            <SlidersHorizontal className="h-3.5 w-3.5" />
            <span>筛选</span>
            {advFilterActive && <span className="h-1.5 w-1.5 rounded-full bg-cyan-400" />}
          </button>
          {iosPopover === 'filter' && (
            <div className="absolute right-0 top-full z-40 mt-2 w-64 space-y-3 rounded-2xl border border-slate-700/90 bg-[#101829]/95 p-3 text-xs shadow-2xl backdrop-blur-xl">
              <div className="space-y-1">
                <div className="px-1 font-semibold text-slate-400">状态筛选</div>
                {[
                  ['all', `不限状态 (${scopedEmails.length})`],
                  ['gmail_sealed', `已永久固化 (${scopedCounts.gmailSealed})`],
                  ['gmail_sealed_7d', `7天已固化 (${scopedCounts.gmailSealed7d})`],
                  ...(scopedCounts.gmailDropped7d > 0 ? [['gmail_dropped_7d', `7天掉固化 (${scopedCounts.gmailDropped7d})`]] : []),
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
                    onClick={() => { setCapFilter(id); setIosPopover(null); }}
                    className={`flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-left ${
                      capFilter === id ? 'bg-cyan-500/20 font-semibold text-cyan-200' : 'text-slate-200 hover:bg-slate-800/70'
                    }`}
                  >
                    <span>{lbl}</span>
                    {capFilter === id && <Check className="h-3.5 w-3.5" />}
                  </button>
                ))}
              </div>
              <div className="border-t border-slate-800 pt-2 space-y-1.5">
                <button
                  type="button"
                  onClick={() => { setScopeFilter('unpooled'); setCapFilter('all'); setIosPopover(null); }}
                  className={`flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-left ${
                    scopeFilter === 'unpooled' ? 'bg-cyan-500/20 font-semibold text-cyan-200' : 'text-slate-300 hover:bg-slate-800/70'
                  }`}
                >
                  <span>仅未入池/Cursor库存 ({summary.unpooled || 0})</span>
                  {scopeFilter === 'unpooled' && <Check className="h-3.5 w-3.5" />}
                </button>
                <label className="block px-1 pt-1 text-slate-400">
                  <span className="mb-1 flex items-center gap-1 font-semibold"><ArrowUpDown className="h-3 w-3" /> 排序方式</span>
                  <select
                    value={sortBy}
                    onChange={(e) => setSortBy(e.target.value)}
                    className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-2 py-1.5 text-xs text-slate-100 outline-none focus:border-cyan-500"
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
          )}
        </div>
      </section>

      {/* Focused Triage Action Bar (ONLY visible when user selects 待处理!) */}
      {capFilter === 'gmail_dropped_7d' && droppedCount > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-rose-500/45 bg-rose-950/25 px-4 py-3 text-xs">
          <div>
            <div className="flex items-center gap-1.5 font-semibold text-rose-100">
              <AlertTriangle className="h-3.5 w-3.5 text-rose-400" />
              待处理告警聚焦视图：近 7 天累计固化 {gmailSummary.sealed_7d_total || 0} 个，{droppedCount} 个掉出固化
            </div>
            <div className="mt-0.5 text-[11px] text-slate-300">
              点击下方任意邮箱，在右侧详情面板查看简明原因与完整取证日志。
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={isStewardRunning}
              onClick={() => runDropAutoHeal(gmailSummary.dropped_7d_emails || [])}
              className="inline-flex items-center gap-1.5 rounded-full bg-emerald-500 px-3.5 py-1.5 text-xs font-semibold text-slate-950 hover:bg-emerald-400 disabled:opacity-60"
            >
              <Sparkles className="h-3.5 w-3.5" /> 自动自愈 + 备用替补
            </button>
            <button
              type="button"
              onClick={() => sealAndSyncGmails(gmailSummary.dropped_7d_emails || [], { verifyOnline: true })}
              className="inline-flex items-center gap-1.5 rounded-full border border-cyan-500/45 bg-cyan-500/15 px-3.5 py-1.5 text-xs font-semibold text-cyan-100 hover:bg-cyan-500/25"
            >
              <Monitor className="h-3.5 w-3.5" /> 批量接入 :98 ({droppedCount})
            </button>
          </div>
        </div>
      )}

      {/* 4. Apple Passwords Style Master-Detail Workspace */}
      <section className="grid grid-cols-1 items-start gap-4 lg:grid-cols-12">
        {/* Left Master List */}
        <div className="min-w-0 lg:col-span-7 xl:col-span-8">
          <div className="divide-y divide-slate-800/70 overflow-hidden rounded-[24px] border border-slate-800/90 bg-[#0d1322] shadow-xl">
            <div className="flex items-center justify-between bg-[#090e1a] px-4 py-2.5 text-[11px] text-slate-400">
              <span>
                共匹配 <strong className="font-mono text-slate-100">{filteredEmails.length}</strong> 个邮箱
                {(scopeFilter !== 'all' || providerFilter !== 'all' || capFilter !== 'all' || search) && (
                  <button
                    type="button"
                    onClick={() => { setScopeFilter('all'); setProviderFilter('all'); setCapFilter('all'); setSearch(''); }}
                    className="ml-2 text-cyan-400 hover:underline"
                  >
                    重置筛选
                  </button>
                )}
              </span>
              <span className="hidden sm:inline">点击任意行在右侧查看详情与操作</span>
            </div>

            {filteredEmails.map((row) => {
              const liveTotp = getLiveTotp(row);
              const isSel = selectedRow?.canonical_email === row.canonical_email;
              const bindings = Array.isArray(row.bindings) ? row.bindings : [];
              const badPools = bindings.filter((b) => b.group === 'invalid').length;

              return (
                <div
                  key={row.canonical_email}
                  onClick={() => {
                    setSelectedEmailKey(row.canonical_email);
                    setMobileDetailOpen(true);
                  }}
                  className={`flex cursor-pointer flex-wrap items-center justify-between gap-3 px-4 py-3 transition sm:flex-nowrap ${
                    isSel ? 'bg-[#16223b]' : 'hover:bg-slate-800/35'
                  }`}
                >
                  <div className="flex min-w-0 flex-1 items-center gap-3">
                    {renderProviderIcon(row.provider)}
                    <div className="min-w-0 flex-1 space-y-0.5">
                      <div className="flex min-w-0 items-center gap-2">
                        <span className="truncate font-mono text-[13px] font-semibold text-slate-100">
                          {row.canonical_email}
                        </span>
                        {bindings.length > 0 && (
                          <span className="hidden shrink-0 items-center gap-1 md:inline-flex">
                            {bindings.slice(0, 6).map((b, bIdx) => (
                              <span
                                key={`${b.pool}:${bIdx}`}
                                title={`${b.pool_label} (${b.account}) · ${b.status || 'ok'}`}
                                className={`inline-flex h-5 w-5 items-center justify-center rounded-md border bg-[#080d18] ${
                                  b.group === 'invalid'
                                    ? 'border-rose-500/55'
                                    : b.group === 'limited'
                                      ? 'border-amber-500/55'
                                      : 'border-emerald-500/45'
                                }`}
                              >
                                <PlatformLogo id={b.pool} size="xs" />
                              </span>
                            ))}
                            {bindings.length > 6 && (
                              <span className="rounded-full border border-slate-700/80 bg-[#080d18] px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
                                +{bindings.length - 6}
                              </span>
                            )}
                          </span>
                        )}
                      </div>
                      <div className="truncate text-[11px]">{renderRowStatusLine(row)}</div>
                    </div>
                  </div>

                  <div className="ml-auto flex shrink-0 items-center gap-1.5" onClick={(e) => e.stopPropagation()}>
                    {liveTotp && (
                      <button
                        type="button"
                        onClick={() => copyValue(`totp:${row.canonical_email}`, liveTotp.code, '2FA 验证码')}
                        title="点击复制 6 位 2FA 动态码"
                        className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700/80 bg-[#080d18] px-2 py-1 font-mono text-[11px] font-semibold text-cyan-300 transition hover:border-cyan-500/50"
                      >
                        <span>{fmtTotp(liveTotp.code)}</span>
                        <span className="text-[10px] font-normal text-slate-500">{liveTotp.rem}s</span>
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => openEmailDrawer(row, { focusSection: 'inbox', autoFetch: false })}
                      className="rounded-lg border border-slate-700/80 bg-[#151e33] px-2.5 py-1.5 text-[11px] font-medium text-slate-100 transition hover:bg-[#1b2742]"
                    >
                      收件箱
                    </button>
                    <button
                      type="button"
                      onClick={() => openEmailDrawer(row, { focusSection: 'otp', autoFetch: false })}
                      className="rounded-lg bg-cyan-500 px-2.5 py-1.5 text-[11px] font-semibold text-slate-950 transition hover:bg-cyan-400"
                    >
                      取码
                    </button>
                  </div>
                </div>
              );
            })}

            {!filteredEmails.length && (
              <div className="px-4 py-12 text-center text-xs text-slate-500">
                {loading ? '正在按邮箱聚合全量账号池与凭证...' : '没有匹配的邮箱账号（可尝试切换「全部」或清空关键词）。'}
              </div>
            )}
          </div>
        </div>

        {/* Right Sticky Inspector (Desktop) */}
        <aside className="hidden min-w-0 lg:sticky lg:top-4 lg:block lg:col-span-5 xl:col-span-4">
          {renderInspector(selectedRow)}
        </aside>
      </section>

      {/* Mobile Slide-Over Inspector */}
      {mobileDetailOpen && selectedRow && (
        <div
          onClick={() => setMobileDetailOpen(false)}
          className="fixed inset-0 z-50 flex items-end justify-center bg-black/65 p-0 backdrop-blur-sm sm:items-center sm:p-4 lg:hidden"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="max-h-[88vh] w-full space-y-3 overflow-y-auto rounded-t-[28px] bg-[#070b14] p-4 sm:max-w-md sm:rounded-[28px]"
          >
            <div className="flex items-center justify-between px-1">
              <span className="text-sm font-bold text-slate-100">邮箱详情</span>
              <button
                type="button"
                onClick={() => setMobileDetailOpen(false)}
                className="rounded-full bg-slate-800 px-3 py-1 text-xs font-medium text-slate-200"
              >
                完成
              </button>
            </div>
            {renderInspector(selectedRow)}
          </div>
        </div>
      )}

      {/* Steward Strategy & 6-Shield Modal */}
      {stewardModalOpen && (
        <div
          onClick={() => setStewardModalOpen(false)}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="max-h-[88vh] w-full max-w-xl space-y-5 overflow-y-auto rounded-[28px] border border-slate-700/80 bg-[#0d1322] p-5 shadow-2xl"
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <h2 className="text-base font-bold text-slate-100">管家定时策略 & 6 重防掉护盾</h2>
                <p className="mt-0.5 text-xs text-slate-400">低频自动化策略与安全护盾统一收纳在此，保持主界面清爽。</p>
              </div>
              <button
                type="button"
                onClick={() => setStewardModalOpen(false)}
                className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-slate-800 text-slate-300 hover:text-white"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="space-y-2">
              <div className="flex items-center justify-between px-1">
                <span className="text-xs font-semibold text-slate-400">定时巡检与自动化</span>
                <select
                  value={String(keepaliveConfig.interval_min || 30)}
                  disabled={gmailBatch.savingCfg}
                  onChange={(e) => saveKeepaliveConfig({ interval_min: Number(e.target.value) })}
                  className="rounded-lg border border-slate-700 bg-[#080d18] px-2.5 py-1 text-xs text-slate-100 outline-none focus:border-cyan-500"
                >
                  <option value="5">每 5 分钟</option>
                  <option value="15">每 15 分钟</option>
                  <option value="30">每 30 分钟</option>
                  <option value="60">每 1 小时</option>
                  <option value="180">每 3 小时</option>
                </select>
              </div>
              <div className="divide-y divide-slate-800/80 overflow-hidden rounded-2xl border border-slate-800/90 bg-[#080d18]">
                {[
                  { key: 'enabled', val: Boolean(keepaliveConfig.enabled), label: '定时执行管家巡检', desc: '按设定周期自动检查邮箱固化状态与在线率' },
                  { key: 'auto_harvest_thinkbook', val: keepaliveConfig.auto_harvest_thinkbook !== false, label: '采集 ThinkBook Chrome', desc: '定期抽取本机 Chrome 新登录 Google 账号' },
                  { key: 'auto_harvest_local_chrome', val: keepaliveConfig.auto_harvest_local_chrome !== false, label: '采集雷神本机 Chrome', desc: '扫描服务器本机 Chrome 多轮廓已登录会话' },
                  { key: 'auto_seal_staged', val: keepaliveConfig.auto_seal_staged !== false, label: '自动固化待完成账号', desc: '有效会话零浏览器 HTTP 秒升格为永久固化' },
                  { key: 'auto_onboard_platforms', val: keepaliveConfig.auto_onboard_platforms !== false, label: '已固化自动导入全平台', desc: '新固化 Gmail 自动同步派发至支持平台' },
                ].map((item) => (
                  <div key={item.key} className="flex items-center justify-between gap-3 px-4 py-3">
                    <div className="min-w-0">
                      <div className="text-xs font-semibold text-slate-100">{item.label}</div>
                      <div className="text-[11px] text-slate-400">{item.desc}</div>
                    </div>
                    <button
                      type="button"
                      disabled={gmailBatch.savingCfg}
                      onClick={() => saveKeepaliveConfig({ [item.key]: !item.val })}
                      className={`relative h-6 w-11 shrink-0 rounded-full transition disabled:opacity-50 ${
                        item.val ? 'bg-emerald-500' : 'bg-slate-700'
                      }`}
                    >
                      <span
                        className={`absolute top-0.5 h-5 w-5 rounded-full bg-white shadow transition-all ${
                          item.val ? 'left-[22px]' : 'left-0.5'
                        }`}
                      />
                    </button>
                  </div>
                ))}
              </div>
            </div>

            <div className="space-y-2">
              <div className="flex items-center justify-between px-1">
                <span className="text-xs font-semibold text-slate-400">6 重永不掉固化 & 人机零连坐护盾</span>
                {sharedSidCount > 0 && (
                  <button
                    type="button"
                    disabled={isStewardRunning}
                    onClick={() => runDecoupleSharedSessions()}
                    className="text-xs font-medium text-cyan-400 hover:underline disabled:opacity-50"
                  >
                    无损脱钩共享 SID ({sharedDecoupleCount})
                  </button>
                )}
              </div>
              <div className="grid grid-cols-1 gap-2 text-xs sm:grid-cols-2">
                {[
                  ['1. 同国 IP 锁 + 时区对齐', '运行正常'],
                  ['2. 12h 真实浏览器保活', '运行正常'],
                  ['3. 无头 OAuth 风控熔断', '已启用'],
                  ['4. 独立 SID 脱钩保护', indepSidText],
                  ['5. 改密新旧双存回采', '已启用'],
                  ['6. IMAP 应用密码直通', dropInv.data?.coexistence_stats ? `${dropInv.data.coexistence_stats.app_password_count} 个` : '已启用'],
                ].map(([title, stat]) => (
                  <div key={title} className="flex items-center justify-between gap-2 rounded-xl border border-slate-800 bg-[#080d18] px-3 py-2.5">
                    <span className="truncate font-medium text-slate-200">{title}</span>
                    <span className="shrink-0 font-mono text-[11px] text-emerald-300">{stat}</span>
                  </div>
                ))}
              </div>
              {(dropInv.data?.supplemented_emails || []).length > 0 && (
                <div className="px-1 text-[11px] text-emerald-300">
                  已自动替补：{(dropInv.data.supplemented_emails || []).slice(-3).join(', ')}
                </div>
              )}
            </div>

            <div className="flex justify-end pt-1">
              <button
                type="button"
                onClick={() => setStewardModalOpen(false)}
                className="rounded-full bg-cyan-500 px-5 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
              >
                完成
              </button>
            </div>
          </div>
        </div>
      )}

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

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  CheckCircle2, ChevronLeft, Copy, Download, Eye, EyeOff, Globe, KeyRound, Lock, Mail, Monitor,
  Plus, RefreshCw, Search, ShieldCheck, Smartphone, Store, Trash2, Unlock, X,
} from 'lucide-react';
import { apiFetch, fmtTs } from '../api';
import PhoneChassisCard from './PhoneChassisCard';
import RemoteDesktopViewer from './RemoteDesktopViewer';
import SealTargetButtons, { DualSealBadges, useSealTargets } from './SealTargetButtons';
import { PlatformLogo } from './FreePlatformPluginsPane';
import { ActionBtn, DrawerModal } from './UiPrimitives';

const SOURCE_LABELS = {
  gmail_sso: 'Gmail SSO',
  password_2fa: '账密 + 2FA',
  token_import: 'auth_token 导入',
  local_import: '本机采集',
};

const EMPTY_FORM = {
  source: 'gmail_sso',
  handle: '',
  email: '',
  password: '',
  totp_secret: '',
  auth_token: '',
  ct0: '',
  note: '',
  proxy_port: '',
  target_kind: 'host',
  target_id: 'leishen',
};

export default function XPoolPane({ isActive = true, onGoHome, onOpenPluginStore, onRefreshOverview, notify }) {
  const { targets, refresh: refreshTargets } = useSealTargets({ autoLoad: true });
  const [detail, setDetail] = useState(null);
  const [loading, setLoading] = useState(false);
  const [search, setSearch] = useState('');
  const [filterKey, setFilterKey] = useState('all'); // all | host | phone | dual | unsealed

  const [importOpen, setImportOpen] = useState(false);
  const [form, setForm] = useState(EMPTY_FORM);
  const [submitting, setSubmitting] = useState(false);
  const [busyImportGmails, setBusyImportGmails] = useState(false);
  const [gmailModal, setGmailModal] = useState({
    open: false,
    loading: false,
    gmails: [],
    search: '',
    filter: 'sealed', // sealed | not_in_pool | all
    selected: [],
    afterSeal: false,
    targetKind: 'host',
    targetId: 'leishen',
  });
  const [discovered, setDiscovered] = useState(null);
  const [busyDiscover, setBusyDiscover] = useState(false);

  const [activeSession, setActiveSession] = useState(null);
  const [busyRow, setBusyRow] = useState({ account: '', kind: '' });
  const [autoSleepCloud, setAutoSleepCloud] = useState(true);
  const [sessionBusyAction, setSessionBusyAction] = useState('');
  const [completing, setCompleting] = useState(false);
  const [forcePrompt, setForcePrompt] = useState('');
  const remoteBoxRef = useRef(null);

  const [drawerAcct, setDrawerAcct] = useState(null);
  const [drawerCred, setDrawerCred] = useState(null);
  const [drawerRevealed, setDrawerRevealed] = useState(null);
  const [drawerEdit, setDrawerEdit] = useState({});
  const [drawerBusy, setDrawerBusy] = useState(false);

  const loadPool = useCallback(async (force = false) => {
    setLoading(true);
    try {
      const [detRes, sessRes] = await Promise.all([
        apiFetch(force ? '/api/pools/x?force=1' : '/api/pools/x', { timeoutMs: 12000 }),
        apiFetch('/api/pools/x/seal-sessions', { timeoutMs: 8000 }).catch(() => ({ sessions: [] })),
      ]);
      setDetail(detRes);
      const list = Array.isArray(sessRes?.sessions) ? sessRes.sessions : [];
      if (list.length > 0) {
        setActiveSession((prev) => {
          if (prev && list.some((s) => s.session_id === prev.session_id)) {
            return list.find((s) => s.session_id === prev.session_id);
          }
          return list[0];
        });
      } else {
        setActiveSession((prev) => (prev && prev.status === 'active' ? null : prev));
      }
    } catch (err) {
      notify?.(`加载 X 账号池失败: ${err.message}`, 'error');
    } finally {
      setLoading(false);
    }
  }, [notify]);

  useEffect(() => {
    if (isActive) {
      loadPool(false);
      refreshTargets(false);
    }
  }, [isActive, loadPool, refreshTargets]);

  const accounts = useMemo(() => (Array.isArray(detail?.accounts) ? detail.accounts : []), [detail]);
  const summary = detail?.summary || {};

  const filteredAccounts = useMemo(() => {
    const q = search.trim().toLowerCase();
    return accounts.filter((a) => {
      if (filterKey === 'host' && !(a.host_sealed_count > 0)) return false;
      if (filterKey === 'phone' && !(a.phone_sealed_count > 0)) return false;
      if (filterKey === 'dual' && !a.dual_sealed) return false;
      if (filterKey === 'unsealed' && (a.host_sealed_count > 0 || a.phone_sealed_count > 0)) return false;
      if (!q) return true;
      return (
        String(a.handle || '').toLowerCase().includes(q)
        || String(a.email || '').toLowerCase().includes(q)
        || String(a.name || '').toLowerCase().includes(q)
        || String(a.note || '').toLowerCase().includes(q)
      );
    });
  }, [accounts, search, filterKey]);

  const startSealSession = async (account, targetKind, targetObj) => {
    const tid = typeof targetObj === 'string' ? targetObj : targetObj?.id;
    if (!account || !tid) return;
    setBusyRow({ account, kind: targetKind });
    setForcePrompt('');
    try {
      const res = await apiFetch('/api/pools/x/seal-session/start', {
        method: 'POST',
        body: JSON.stringify({
          account,
          target_kind: targetKind,
          target_id: tid,
          auto_sleep_cloud: autoSleepCloud,
          inject_gmail: true,
        }),
        timeoutMs: 90000,
      });
      if (res?.session) {
        setActiveSession(res.session);
        setAutoSleepCloud(Boolean(res.session.auto_sleep_cloud ?? true));
        notify?.(`已拉起 ${account} → ${res.session.target_label}，请在下方远程画面完成登录并点击固化`, 'info');
        setTimeout(() => remoteBoxRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 120);
      }
      await loadPool(true);
    } catch (err) {
      notify?.(`启动固化失败: ${err.message}`, 'error');
    } finally {
      setBusyRow({ account: '', kind: '' });
    }
  };

  const completeSession = async (forceRecord = false) => {
    if (!activeSession) return;
    setCompleting(true);
    setForcePrompt('');
    try {
      const res = await apiFetch(`/api/pools/x/seal-session/${encodeURIComponent(activeSession.session_id)}/complete`, {
        method: 'POST',
        body: JSON.stringify({
          auto_sleep_cloud: autoSleepCloud,
          force_record: forceRecord,
        }),
        timeoutMs: 90000,
      });
      if (res?.ok) {
        notify?.(`✅ ${activeSession.handle || activeSession.account} 已成功固化到 ${activeSession.target_short}`, 'success');
        setActiveSession(null);
        await loadPool(true);
        onRefreshOverview?.();
      }
    } catch (err) {
      const msg = String(err?.message || err);
      if (msg.includes('auth_token')) {
        setForcePrompt(msg);
      }
      notify?.(msg, 'warning');
    } finally {
      setCompleting(false);
    }
  };

  const cancelSession = async () => {
    if (!activeSession) return;
    try {
      await apiFetch(`/api/pools/x/seal-session/${encodeURIComponent(activeSession.session_id)}/cancel`, {
        method: 'POST',
        body: '{}',
      });
      setActiveSession(null);
      setForcePrompt('');
      await loadPool(true);
    } catch (err) {
      notify?.(`关闭窗口失败: ${err.message}`, 'error');
    }
  };

  const runSessionAction = async (action) => {
    if (!activeSession) return;
    setSessionBusyAction(action);
    try {
      const res = await apiFetch(`/api/pools/x/seal-session/${encodeURIComponent(activeSession.session_id)}/action`, {
        method: 'POST',
        body: JSON.stringify({ action }),
      });
      notify?.(res?.message || `已执行 ${action}`, 'success');
    } catch (err) {
      notify?.(`操作失败: ${err.message}`, 'error');
    } finally {
      setSessionBusyAction('');
    }
  };

  const handleCreateAccount = async (e) => {
    e.preventDefault();
    setSubmitting(true);
    try {
      const payload = {
        source: form.source,
        handle: form.handle.trim(),
        email: form.email.trim(),
        password: form.password,
        totp_secret: form.totp_secret.trim(),
        auth_token: form.auth_token.trim(),
        ct0: form.ct0.trim(),
        note: form.note.trim(),
      };
      if (form.proxy_port && Number(form.proxy_port) > 0) {
        payload.proxy_port = Number(form.proxy_port);
      }
      if (!payload.handle && !payload.email && !payload.auth_token) {
        notify?.('请至少填写 @handle、邮箱或 auth_token', 'error');
        setSubmitting(false);
        return;
      }
      const res = await apiFetch('/api/pools/x/accounts', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      const createdName = res?.account;
      setImportOpen(false);
      setForm(EMPTY_FORM);
      await loadPool(true);
      onRefreshOverview?.();
      if (payload.auth_token) {
        notify?.(`✅ ${createdName} 已通过 auth_token 直接导入并固化到雷神主机`, 'success');
      } else if (createdName && form.target_id) {
        notify?.(`已添加 ${createdName}，正在拉起固化画面...`, 'info');
        await startSealSession(createdName, form.target_kind, form.target_id);
      }
    } catch (err) {
      notify?.(`添加 X 账号失败: ${err.message}`, 'error');
    } finally {
      setSubmitting(false);
    }
  };

  const canonEmail = (raw) => {
    const s = String(raw || '').trim().toLowerCase();
    const at = s.indexOf('@');
    if (at <= 0) return s;
    const local = s.slice(0, at);
    const dom = s.slice(at + 1);
    if (dom === 'gmail.com' || dom === 'googlemail.com') {
      return `${local.split('+')[0].replace(/\./g, '')}@gmail.com`;
    }
    return s;
  };

  const openGmailImportModal = async () => {
    setGmailModal((p) => ({
      ...p,
      open: true,
      loading: true,
      search: '',
      filter: 'sealed',
      selected: [],
    }));
    try {
      const dir = await apiFetch('/api/emails?scope=all', { timeoutMs: 20000 });
      const gmails = (Array.isArray(dir?.emails) ? dir.emails : []).filter((r) => r && r.provider === 'gmail');
      const inPoolSet = new Set(accounts.map((a) => canonEmail(a.email)).filter(Boolean));
      const defaultSelected = gmails
        .filter((g) => (g?.gmail_session?.seal_level || g?.seal_status?.level) === 'sealed')
        .map((g) => g.canonical_email || canonEmail(g.display_email || ''))
        .filter((ce) => ce && !inPoolSet.has(ce));
      setGmailModal((p) => ({
        ...p,
        loading: false,
        gmails,
        selected: defaultSelected,
      }));
    } catch (err) {
      notify?.(`读取已固化 Gmail 列表失败: ${err.message}`, 'error');
      setGmailModal((p) => ({ ...p, loading: false }));
    }
  };

  const submitGmailImport = async (explicitEmails = null) => {
    const picked = Array.isArray(explicitEmails) ? explicitEmails : gmailModal.selected;
    setBusyImportGmails(true);
    try {
      const body = picked.length > 0
        ? { emails: picked, only_sealed: false }
        : { only_sealed: true };
      const res = await apiFetch('/api/pools/x/import-sealed-gmails', {
        method: 'POST',
        body: JSON.stringify(body),
        timeoutMs: 60000,
      });
      const impCount = Number(res?.imported_count ?? 0);
      const skipCount = Number(res?.skipped_count ?? 0);
      const totalCand = Number(res?.total_candidates ?? 0);
      if (impCount > 0) {
        notify?.(`✅ 已从已固化 Gmail 导入 ${impCount} 个 X 账号（跳过已存在 ${skipCount} 个）`, 'success');
      } else if (skipCount > 0) {
        notify?.(`所选 ${skipCount} 个 Gmail 均已在 X 账号池中，无需重复导入`, 'info');
      } else {
        notify?.(`未找到可导入的已固化 Gmail（候选数: ${totalCand}）`, 'warning');
      }
      const firstCreated = Array.isArray(res?.imported) && res.imported.length === 1 ? res.imported[0] : '';
      const wantSeal = gmailModal.afterSeal && firstCreated;
      const tk = gmailModal.targetKind;
      const tid = gmailModal.targetId;
      setGmailModal((p) => ({ ...p, open: false }));
      await loadPool(true);
      onRefreshOverview?.();
      if (wantSeal) {
        await startSealSession(firstCreated, tk, tid);
      }
    } catch (err) {
      notify?.(`导入已固化 Gmail 失败: ${err.message}`, 'error');
    } finally {
      setBusyImportGmails(false);
    }
  };

  const handleDiscoverLocal = async () => {
    setBusyDiscover(true);
    try {
      const res = await apiFetch('/api/pools/x/discover-local', { timeoutMs: 20000 });
      setDiscovered(Array.isArray(res?.profiles) ? res.profiles : []);
      if (!res?.profiles?.length) {
        notify?.('未在本机或 ThinkBook 发现可导入的 X 浏览器目录', 'info');
      }
    } catch (err) {
      notify?.(`发现本机 X 账号失败: ${err.message}`, 'error');
    } finally {
      setBusyDiscover(false);
    }
  };

  const handleImportLocalOne = async (prof) => {
    try {
      const res = await apiFetch('/api/pools/x/import-local', {
        method: 'POST',
        body: JSON.stringify({ selections: [prof] }),
      });
      notify?.(`✅ 已导入 ${res?.imported_count ?? 0} 个本机 X 账号到 ${prof.host_label}`, 'success');
      await loadPool(true);
      onRefreshOverview?.();
    } catch (err) {
      notify?.(`导入本机 X 账号失败: ${err.message}`, 'error');
    }
  };

  const handleDeleteAccount = async (acct) => {
    if (!window.confirm(`确定删除 X 账号 ${acct.handle || acct.name} 吗？（同时清理其本地固化快照）`)) return;
    try {
      await apiFetch(`/api/pools/x/account/${encodeURIComponent(acct.name)}`, {
        method: 'DELETE',
        body: JSON.stringify({ purge: true }),
      });
      if (activeSession?.account === acct.name) setActiveSession(null);
      notify?.(`已删除 ${acct.handle || acct.name}`, 'success');
      await loadPool(true);
      onRefreshOverview?.();
    } catch (err) {
      notify?.(`删除失败: ${err.message}`, 'error');
    }
  };

  const openDetailDrawer = async (acct) => {
    setDrawerAcct(acct);
    setDrawerRevealed(null);
    setDrawerEdit({
      handle: acct.handle || '',
      email: acct.email || '',
      proxy_port: acct.proxy_port || '',
      note: acct.note || '',
      password: '',
      totp_secret: '',
      auth_token: '',
      ct0: '',
    });
    try {
      const cred = await apiFetch(`/api/pools/x/account/${encodeURIComponent(acct.name)}/credentials`);
      setDrawerCred(cred);
    } catch {
      setDrawerCred(null);
    }
  };

  const handleRevealCred = async () => {
    if (!drawerAcct) return;
    try {
      const res = await apiFetch(`/api/pools/x/account/${encodeURIComponent(drawerAcct.name)}/credentials/reveal`, {
        method: 'POST',
        body: '{}',
      });
      setDrawerRevealed(res);
    } catch (err) {
      notify?.(`读取明文失败: ${err.message}`, 'error');
    }
  };

  const handleSaveDrawerEdit = async () => {
    if (!drawerAcct) return;
    setDrawerBusy(true);
    try {
      const body = {
        handle: drawerEdit.handle,
        email: drawerEdit.email,
        note: drawerEdit.note,
      };
      if (Number(drawerEdit.proxy_port) > 0) body.proxy_port = Number(drawerEdit.proxy_port);
      if (drawerEdit.password) body.password = drawerEdit.password;
      if (drawerEdit.totp_secret) body.totp_secret = drawerEdit.totp_secret;
      if (drawerEdit.auth_token) body.auth_token = drawerEdit.auth_token;
      if (drawerEdit.ct0) body.ct0 = drawerEdit.ct0;
      const res = await apiFetch(`/api/pools/x/account/${encodeURIComponent(drawerAcct.name)}/credentials-update`, {
        method: 'POST',
        body: JSON.stringify(body),
      });
      if (res?.entry) setDrawerAcct(res.entry);
      notify?.('已保存 X 账号凭据与配置', 'success');
      await loadPool(true);
    } catch (err) {
      notify?.(`保存失败: ${err.message}`, 'error');
    } finally {
      setDrawerBusy(false);
    }
  };

  const handleExportSession = async (acctName) => {
    try {
      const res = await apiFetch(`/api/pools/x/account/${encodeURIComponent(acctName)}/export-session`, {
        method: 'POST',
        body: '{}',
      });
      const text = JSON.stringify({
        account: res.account,
        handle: res.handle,
        proxy_port: res.proxy_port,
        auth_token: res.auth_token,
        ct0: res.ct0,
      }, null, 2);
      await navigator.clipboard.writeText(text);
      notify?.('已复制 auth_token + ct0 + 代理端口 JSON 到剪贴板', 'success');
    } catch (err) {
      notify?.(`导出失败: ${err.message}`, 'error');
    }
  };

  const handleReleaseLock = async (acctName) => {
    try {
      await apiFetch(`/api/pools/x/account/${encodeURIComponent(acctName)}/action`, {
        method: 'POST',
        body: JSON.stringify({ action: 'release_lock' }),
      });
      notify?.('已释放活跃锁', 'success');
      await loadPool(true);
    } catch (err) {
      notify?.(`释放锁失败: ${err.message}`, 'error');
    }
  };

  const targetDevicesForForm = useMemo(() => {
    if (form.target_kind === 'host') return targets.hosts || [];
    return (targets.phones || []).filter((p) => p.online);
  }, [form.target_kind, targets]);

  const isCloudIsolatedSession = activeSession?.target_kind === 'phone' && activeSession?.target_id === 'cloud:isolated';

  return (
    <div className="space-y-4">
      {/* Unified iOS-Style Single-Plugin Header */}
      <div className="rounded-[26px] border border-slate-800/90 bg-[#0d1322] p-4 sm:p-5 shadow-xl space-y-4">
        <div className="flex items-center justify-between gap-2">
          <div className="flex min-w-0 items-center gap-2">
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
            <PlatformLogo id="x" size="sm" />
            <span className="hidden items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[10px] font-medium text-emerald-300 sm:inline-flex">
              <ShieldCheck className="h-3 w-3" /> 官方插件
            </span>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <button
              type="button"
              onClick={() => { refreshTargets(true); loadPool(true); }}
              disabled={loading}
              title="刷新 X 账号池与固化目标"
              className="flex h-8 w-8 items-center justify-center rounded-full border border-slate-700/80 bg-[#151e33] text-slate-200 transition hover:bg-[#1b2742] disabled:opacity-60"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin text-cyan-300' : ''}`} />
            </button>
            {onOpenPluginStore && (
              <button
                type="button"
                onClick={onOpenPluginStore}
                title="管理插件 / 市场"
                className="inline-flex h-8 items-center gap-1.5 rounded-full border border-slate-700/80 bg-[#151e33] px-3 text-xs text-slate-200 transition hover:bg-[#1b2742] hover:text-cyan-200"
              >
                <Store className="h-3.5 w-3.5 text-cyan-300" />
                <span className="hidden sm:inline">插件市场</span>
              </button>
            )}
          </div>
        </div>

        <div className="flex flex-wrap items-end justify-between gap-3">
          <div className="min-w-0 space-y-1">
            <h1 className="truncate text-2xl font-bold tracking-tight text-slate-50">X (Twitter)</h1>
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-slate-400">
              <span>主机 + 手机双端持久化固化池</span>
              <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[10.5px] font-medium text-emerald-300">
                <ShieldCheck className="h-3 w-3" /> 同号同代理防风控
              </span>
            </div>
          </div>
          <button
            type="button"
            onClick={() => setImportOpen((v) => !v)}
            className="inline-flex shrink-0 items-center gap-1.5 rounded-full bg-cyan-500 px-4 py-2 text-xs font-semibold text-slate-950 shadow-sm transition hover:bg-cyan-400"
          >
            <Plus className="h-3.5 w-3.5" />
            {importOpen ? '收起添加面板' : '添加 / 导入 X 账号'}
          </button>
        </div>
      </div>

      {/* KPI Strip */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <div className="rounded-2xl border border-slate-800/90 bg-[#0d1424] px-4 py-3">
          <div className="text-[11px] text-slate-400">X 账号总数</div>
          <div className="mt-1 font-mono text-2xl font-semibold tabular-nums text-slate-100">{summary.total ?? accounts.length}</div>
          <div className="mt-0.5 text-[10.5px] text-slate-500">支持 Gmail / 账密2FA / Token</div>
        </div>
        <div className="rounded-2xl border border-emerald-500/25 bg-[#0d1424] px-4 py-3">
          <div className="text-[11px] text-slate-400">已固化到主机</div>
          <div className="mt-1 font-mono text-2xl font-semibold tabular-nums text-emerald-300">{summary.sealed_hosts ?? 0}</div>
          <div className="mt-0.5 text-[10.5px] text-slate-500">雷神 / ThinkBook 多主机</div>
        </div>
        <div className="rounded-2xl border border-amber-500/25 bg-[#0d1424] px-4 py-3">
          <div className="text-[11px] text-slate-400">已固化到手机</div>
          <div className="mt-1 font-mono text-2xl font-semibold tabular-nums text-amber-300">{summary.sealed_phones ?? 0}</div>
          <div className="mt-0.5 text-[10.5px] text-slate-500">云手机 + 个人真机统一管理</div>
        </div>
        <div className="rounded-2xl border border-cyan-500/25 bg-[#0d1424] px-4 py-3">
          <div className="text-[11px] text-slate-400">双端均已固化</div>
          <div className="mt-1 font-mono text-2xl font-semibold tabular-nums text-cyan-300">{summary.dual_sealed ?? 0}</div>
          <div className="mt-0.5 flex items-center gap-1 text-[10.5px] text-emerald-300/90">
            <ShieldCheck className="h-3 w-3" /> 同号同代理防风控已开启
          </div>
        </div>
      </div>

      {/* Main Card: Toolbar + Import Drawer + Table */}
      <div className="overflow-hidden rounded-2xl border border-slate-800/90 bg-[#0d1424]">
        <div className="flex flex-wrap items-center justify-between gap-2.5 border-b border-slate-800/80 px-4 py-3">
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
              <input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="搜索 @handle / 邮箱 / 备注..."
                className="w-52 rounded-lg border border-slate-700/80 bg-[#090f1b] py-1.5 pl-8 pr-2.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-cyan-500/60 focus:outline-none"
              />
            </div>
            <div className="flex flex-wrap items-center gap-1">
              {[
                ['all', `全部 (${accounts.length})`],
                ['host', `主机已固化 (${summary.sealed_hosts ?? 0})`],
                ['phone', `手机已固化 (${summary.sealed_phones ?? 0})`],
                ['dual', `双端 (${summary.dual_sealed ?? 0})`],
                ['unsealed', `未固化 (${summary.unsealed ?? 0})`],
              ].map(([k, lbl]) => (
                <button
                  key={k}
                  type="button"
                  onClick={() => setFilterKey(k)}
                  className={`rounded-md border px-2 py-1 text-[11px] transition ${
                    filterKey === k
                      ? 'border-cyan-500/50 bg-cyan-500/15 font-medium text-cyan-200'
                      : 'border-slate-800 bg-[#090f1b] text-slate-400 hover:border-slate-600 hover:text-slate-200'
                  }`}
                >
                  {lbl}
                </button>
              ))}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <ActionBtn variant="default" loading={busyImportGmails} onClick={openGmailImportModal}>
              <Mail className="h-3.5 w-3.5" /> 从已固化 Gmail 导入
            </ActionBtn>
            <ActionBtn variant="default" loading={busyDiscover} onClick={handleDiscoverLocal}>
              <Globe className="h-3.5 w-3.5" /> 发现本机 X 账号
            </ActionBtn>
          </div>
        </div>

        {/* Discovered Local Profiles Strip */}
        {Array.isArray(discovered) && discovered.length > 0 && (
          <div className="border-b border-slate-800/80 bg-cyan-950/20 px-4 py-2.5">
            <div className="mb-1.5 flex items-center justify-between">
              <span className="text-xs font-medium text-cyan-200">发现本机 / ThinkBook X 登录目录 ({discovered.length})</span>
              <button type="button" onClick={() => setDiscovered(null)} className="text-xs text-slate-400 hover:text-slate-200">收起</button>
            </div>
            <div className="flex flex-wrap gap-2">
              {discovered.map((p) => (
                <div key={p.id} className="flex items-center gap-2 rounded-lg border border-cyan-500/30 bg-[#090f1b] px-3 py-1.5 text-xs">
                  <span className="font-medium text-slate-100">{p.host_label} · {p.name}</span>
                  <span className="text-[11px] text-slate-400">
                    {p.has_auth_token ? '含 auth_token' : `${p.cookie_count} Cookie`}
                  </span>
                  <ActionBtn size="xs" variant="success" onClick={() => handleImportLocalOne(p)}>一键导入</ActionBtn>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* Inline Import Drawer */}
        {importOpen && (
          <form onSubmit={handleCreateAccount} className="space-y-3 border-b border-slate-800/80 bg-[#090f1b] px-4 py-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5">
                {[
                  ['gmail_sso', '从已固化 Gmail SSO 派生'],
                  ['password_2fa', '账密 + 2FA 导入'],
                  ['token_import', 'auth_token + ct0 快捷导入'],
                ].map(([k, lbl]) => (
                  <button
                    key={k}
                    type="button"
                    onClick={() => setForm((p) => ({ ...p, source: k }))}
                    className={`rounded-lg border px-2.5 py-1 text-xs transition ${
                      form.source === k
                        ? 'border-cyan-500/50 bg-cyan-500/15 font-medium text-cyan-200'
                        : 'border-slate-700 bg-[#0d1424] text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    {lbl}
                  </button>
                ))}
              </div>
              <button type="button" onClick={() => setImportOpen(false)} className="text-xs text-slate-400 hover:text-slate-200">
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="grid grid-cols-1 gap-2.5 md:grid-cols-3">
              <input
                value={form.handle}
                onChange={(e) => setForm((p) => ({ ...p, handle: e.target.value }))}
                placeholder="X @handle (例如 @alice_ai)"
                className="rounded-lg border border-slate-700 bg-[#0d1424] px-3 py-1.5 text-xs text-slate-100 placeholder:text-slate-500"
              />
              <input
                value={form.email}
                onChange={(e) => setForm((p) => ({ ...p, email: e.target.value }))}
                placeholder={form.source === 'gmail_sso' ? '已固化 Gmail 地址 (继承代理)' : '关联邮箱 (选填)'}
                className="rounded-lg border border-slate-700 bg-[#0d1424] px-3 py-1.5 text-xs text-slate-100 placeholder:text-slate-500"
              />
              <input
                value={form.proxy_port}
                onChange={(e) => setForm((p) => ({ ...p, proxy_port: e.target.value }))}
                placeholder="代理端口 (留空自动继承/分配)"
                className="rounded-lg border border-slate-700 bg-[#0d1424] px-3 py-1.5 text-xs font-mono text-slate-100 placeholder:text-slate-500"
              />
              {form.source === 'password_2fa' && (
                <>
                  <input
                    type="password"
                    value={form.password}
                    onChange={(e) => setForm((p) => ({ ...p, password: e.target.value }))}
                    placeholder="X 登录密码"
                    className="rounded-lg border border-slate-700 bg-[#0d1424] px-3 py-1.5 text-xs text-slate-100 placeholder:text-slate-500"
                  />
                  <input
                    value={form.totp_secret}
                    onChange={(e) => setForm((p) => ({ ...p, totp_secret: e.target.value }))}
                    placeholder="2FA TOTP 密钥 (选填)"
                    className="rounded-lg border border-slate-700 bg-[#0d1424] px-3 py-1.5 text-xs font-mono text-slate-100 placeholder:text-slate-500"
                  />
                </>
              )}
              {form.source === 'token_import' && (
                <>
                  <input
                    value={form.auth_token}
                    onChange={(e) => setForm((p) => ({ ...p, auth_token: e.target.value }))}
                    placeholder="auth_token (必填，导入即固化)"
                    className="rounded-lg border border-slate-700 bg-[#0d1424] px-3 py-1.5 text-xs font-mono text-slate-100 placeholder:text-slate-500"
                  />
                  <input
                    value={form.ct0}
                    onChange={(e) => setForm((p) => ({ ...p, ct0: e.target.value }))}
                    placeholder="ct0 (选填)"
                    className="rounded-lg border border-slate-700 bg-[#0d1424] px-3 py-1.5 text-xs font-mono text-slate-100 placeholder:text-slate-500"
                  />
                </>
              )}
              <input
                value={form.note}
                onChange={(e) => setForm((p) => ({ ...p, note: e.target.value }))}
                placeholder="备注 (选填)"
                className="rounded-lg border border-slate-700 bg-[#0d1424] px-3 py-1.5 text-xs text-slate-100 placeholder:text-slate-500"
              />
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
              {form.source !== 'token_import' ? (
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <span className="text-slate-400">添加后立即固化到：</span>
                  <select
                    value={form.target_kind}
                    onChange={(e) => {
                      const tk = e.target.value;
                      setForm((p) => ({ ...p, target_kind: tk, target_id: tk === 'host' ? 'leishen' : 'cloud:isolated' }));
                    }}
                    className="rounded-lg border border-slate-700 bg-[#0d1424] px-2.5 py-1 text-xs text-slate-100"
                  >
                    <option value="host">🖥️ 主机</option>
                    <option value="phone">📱 手机</option>
                  </select>
                  <select
                    value={form.target_id}
                    onChange={(e) => setForm((p) => ({ ...p, target_id: e.target.value }))}
                    className="rounded-lg border border-slate-700 bg-[#0d1424] px-2.5 py-1 text-xs text-slate-100"
                  >
                    {targetDevicesForForm.map((d) => (
                      <option key={d.id} value={d.id}>{d.name}</option>
                    ))}
                  </select>
                </div>
              ) : (
                <span className="text-[11px] text-emerald-300">将直接写入 auth_token + ct0 到雷神主机 Vault 并标记已固化</span>
              )}
              <ActionBtn type="submit" variant="success" loading={submitting}>
                <Lock className="h-3.5 w-3.5" /> {form.source === 'token_import' ? '导入并秒固化' : '添加并在当前页启动固化'}
              </ActionBtn>
            </div>
          </form>
        )}

        {/* Accounts Table */}
        <div className="overflow-x-auto">
          <table className="w-full min-w-[820px] border-collapse text-left text-xs">
            <thead>
              <tr className="border-b border-slate-800/80 bg-[#090f1b]/80 text-[11px] text-slate-400">
                <th className="px-4 py-2.5 font-medium">账号与来源</th>
                <th className="px-3 py-2.5 font-medium">绑定代理（双端一致）</th>
                <th className="px-3 py-2.5 font-medium">当前固化落点（主机 / 手机）</th>
                <th className="px-4 py-2.5 text-right font-medium">固化操作（点击选设备）</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60">
              {filteredAccounts.map((acct) => {
                const isLive = activeSession?.account === acct.name;
                return (
                  <tr key={acct.name} className={isLive ? 'bg-cyan-500/5' : 'hover:bg-slate-800/25'}>
                    <td className="px-4 py-3 align-middle">
                      <div className="flex items-center gap-2.5">
                        <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-slate-700 bg-[#090f1b] text-[11px] font-bold text-slate-100">
                          𝕏
                        </div>
                        <div className="min-w-0">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="font-semibold text-slate-100">{acct.handle}</span>
                            <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-300">
                              {SOURCE_LABELS[acct.source] || acct.source}
                            </span>
                            {acct.has_totp && (
                              <span className="rounded border border-emerald-500/35 bg-emerald-500/10 px-1.5 py-0.5 text-[10px] text-emerald-300">2FA</span>
                            )}
                            {acct.active_lock && (
                              <span className="rounded border border-cyan-500/40 bg-cyan-500/15 px-1.5 py-0.5 text-[10px] text-cyan-200">
                                🔒 {acct.active_lock.target_short || '操作中'}
                              </span>
                            )}
                          </div>
                          <div className="mt-0.5 truncate text-[11px] text-slate-400">
                            {acct.email || acct.name}{acct.note ? ` · ${acct.note}` : ''}
                          </div>
                        </div>
                      </div>
                    </td>
                    <td className="px-3 py-3 align-middle">
                      <div className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-[#090f1b] px-2 py-1 font-mono text-[11px] text-slate-300">
                        <span>{acct.proxy_node || '默认代理'}</span>
                        {acct.proxy_port > 0 && <span className="text-cyan-300">:{acct.proxy_port}</span>}
                      </div>
                    </td>
                    <td className="px-3 py-3 align-middle">
                      <DualSealBadges seals={acct.seals} />
                    </td>
                    <td className="px-4 py-3 text-right align-middle">
                      <div className="inline-flex flex-wrap items-center justify-end gap-1.5">
                        <SealTargetButtons
                          size="xs"
                          seals={acct.seals}
                          proxyPort={acct.proxy_port}
                          targets={targets}
                          busyKind={busyRow.account === acct.name ? busyRow.kind : ''}
                          onRefreshTargets={refreshTargets}
                          onSelectHost={(h) => startSealSession(acct.name, 'host', h)}
                          onSelectPhone={(p) => startSealSession(acct.name, 'phone', p)}
                        />
                        <ActionBtn size="xs" variant="default" onClick={() => openDetailDrawer(acct)} title="查看凭据 / 导出 Token">
                          <KeyRound className="h-3 w-3" /> 详情
                        </ActionBtn>
                        <ActionBtn size="xs" variant="danger" onClick={() => handleDeleteAccount(acct)} title="删除 X 账号">
                          <Trash2 className="h-3 w-3" />
                        </ActionBtn>
                      </div>
                    </td>
                  </tr>
                );
              })}

              {!filteredAccounts.length && (
                <tr>
                  <td colSpan={4} className="px-4 py-10 text-center text-xs text-slate-500">
                    {loading ? '正在加载 X 账号池...' : '暂无 X 账号，点击上方「+ 添加 / 导入 X 账号」或「从已固化 Gmail 导入」开始。'}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* In-Page Inline Remote Login Workspace */}
      {activeSession && (
        <div ref={remoteBoxRef} className="overflow-hidden rounded-2xl border border-cyan-500/45 bg-[#0d1424] shadow-lg shadow-black/40">
          <div className="space-y-2.5 border-b border-slate-800 bg-[#090f1b] px-4 py-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="h-2.5 w-2.5 animate-pulse rounded-full bg-cyan-400" />
                <span className="text-sm font-semibold text-slate-100">
                  {activeSession.target_kind === 'host' ? '🖥️ 正在固化到主机：' : '📱 正在固化到手机：'}
                  {activeSession.target_label}
                </span>
                <span className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 font-mono text-[11px] text-slate-200">
                  {activeSession.handle || activeSession.account}
                </span>
                {activeSession.proxy_port > 0 && (
                  <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 font-mono text-[11px] text-emerald-200">
                    🔒 同号同代理 :{activeSession.proxy_port}
                  </span>
                )}
              </div>
              <ActionBtn size="xs" variant="danger" onClick={cancelSession}>
                关闭窗口
              </ActionBtn>
            </div>

            <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
              <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 text-emerald-200">✓ 1. 连接目标设备</span>
              <span className="text-slate-600">→</span>
              <span className="rounded border border-cyan-500/40 bg-cyan-500/15 px-2 py-0.5 font-medium text-cyan-200">2. 自动预填 / 人工接管</span>
              <span className="text-slate-600">→</span>
              <span className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-slate-400">3. 核验会话</span>
              <span className="text-slate-600">→</span>
              <span className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-slate-400">4. 写入固化</span>
              {activeSession.message && (
                <span className="ml-2 text-slate-400">{activeSession.message}</span>
              )}
            </div>

            {/* Quick Helper Actions */}
            <div className="flex flex-wrap items-center gap-1.5 pt-1">
              {activeSession.target_kind === 'host' ? (
                <>
                  <ActionBtn size="xs" loading={sessionBusyAction === 'fill_handle'} onClick={() => runSessionAction('fill_handle')}>
                    <Copy className="h-3 w-3" /> 填入账号
                  </ActionBtn>
                  <ActionBtn size="xs" loading={sessionBusyAction === 'fill_password'} onClick={() => runSessionAction('fill_password')}>
                    <KeyRound className="h-3 w-3" /> 填入密码
                  </ActionBtn>
                  <ActionBtn size="xs" loading={sessionBusyAction === 'fill_totp'} onClick={() => runSessionAction('fill_totp')}>
                    <ShieldCheck className="h-3 w-3" /> 填入 2FA
                  </ActionBtn>
                </>
              ) : (
                <>
                  <ActionBtn size="xs" loading={sessionBusyAction === 'phone_back'} onClick={() => runSessionAction('phone_back')}>◁ 返回</ActionBtn>
                  <ActionBtn size="xs" loading={sessionBusyAction === 'phone_home'} onClick={() => runSessionAction('phone_home')}>◯ 主页</ActionBtn>
                  <ActionBtn size="xs" loading={sessionBusyAction === 'fill_handle'} onClick={() => runSessionAction('fill_handle')}>📋 粘贴账号</ActionBtn>
                  <ActionBtn size="xs" loading={sessionBusyAction === 'fill_password'} onClick={() => runSessionAction('fill_password')}>🔑 填入密码</ActionBtn>
                  <ActionBtn size="xs" loading={sessionBusyAction === 'fill_totp'} onClick={() => runSessionAction('fill_totp')}>🛡️ 填入 2FA</ActionBtn>
                  <ActionBtn size="xs" loading={sessionBusyAction === 'press_enter'} onClick={() => runSessionAction('press_enter')}>⏎ 下一步</ActionBtn>
                  <ActionBtn size="xs" loading={sessionBusyAction === 'open_x_url'} onClick={() => runSessionAction('open_x_url')}>🌐 用 Chrome 打开 x.com</ActionBtn>
                  {activeSession.target_id.startsWith('cloud:') && (
                    <ActionBtn size="xs" loading={sessionBusyAction === 'inject_gmail'} onClick={() => runSessionAction('inject_gmail')}>
                      <Mail className="h-3 w-3" /> 注入已固化 Gmail
                    </ActionBtn>
                  )}
                  {isCloudIsolatedSession && (
                    <label className="ml-1 inline-flex cursor-pointer select-none items-center gap-1.5 text-[11px] text-slate-300">
                      <input
                        type="checkbox"
                        checked={autoSleepCloud}
                        onChange={(e) => setAutoSleepCloud(e.target.checked)}
                        className="accent-cyan-500"
                      />
                      固化完成后自动冷备省内存 (0 RAM)
                    </label>
                  )}
                </>
              )}

              <div className="ml-auto flex items-center gap-2">
                <ActionBtn variant="success" loading={completing} onClick={() => completeSession(false)}>
                  <CheckCircle2 className="h-3.5 w-3.5" />
                  完成登录并写入{activeSession.target_kind === 'host' ? '主机' : '手机'}固化
                </ActionBtn>
              </div>
            </div>

            {forcePrompt && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/45 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
                <span>{forcePrompt}</span>
                <ActionBtn size="xs" variant="default" onClick={() => completeSession(true)}>仍强制记录状态</ActionBtn>
              </div>
            )}
          </div>

          <div className="p-4">
            {activeSession.target_kind === 'phone' ? (
              <div className="flex flex-col items-center gap-5 lg:flex-row lg:items-start">
                <div className="flex w-full justify-center lg:w-[385px] lg:shrink-0">
                  <PhoneChassisCard
                    key={`${activeSession.session_id}:${activeSession.viewer_target}`}
                    layoutMode="single"
                    isActive={isActive}
                    focused
                    phone={{
                      id: activeSession.target_id,
                      target: activeSession.viewer_target || 'emulator',
                      name: activeSession.target_short || activeSession.target_label || '云手机',
                      subtitle: activeSession.handle || activeSession.account,
                      model: activeSession.app_mode === 'app' ? 'X Native App' : 'Mobile Chrome (x.com)',
                      serial: activeSession.adb_serial || activeSession.slot_id || activeSession.viewer_target,
                      proxyPort: Number(activeSession.proxy_port || 0),
                      resolution: '540 × 960',
                      kind: activeSession.target_id === 'cloud:isolated'
                        ? 'social-emulator'
                        : (activeSession.target_id === 'cloud:minimal' ? 'emulator' : 'physical'),
                      online: true,
                      paused: false,
                      memUsedMb: 0,
                      memLimitMb: 1536,
                      snapshots: [],
                      components: [],
                    }}
                    onCaptureSeal={() => completeSession(false)}
                    onLaunchApp={() => runSessionAction('open_x_url')}
                  />
                </div>
                <div className="min-w-0 flex-1 space-y-3 rounded-2xl border border-slate-800/90 bg-[#090e1a] p-4 text-xs text-slate-300">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-sm font-semibold text-slate-100">📱 X 手机端竖屏登录指引（无横向拉伸）</span>
                    <span className="rounded-full border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-0.5 font-mono text-[11px] text-emerald-200">
                      已禁用 WebView Tester · 默认 Chrome / X App
                    </span>
                  </div>
                  <ol className="list-decimal space-y-1.5 pl-4 text-[11.5px] text-slate-300">
                    <li>若该 X 账号使用 Google 快捷登录，可先点上方 <b>「注入已固化 Gmail」</b>，再在左侧手机画面点 <b>Continue with Google</b>。</li>
                    <li>若使用账密 + 2FA 登录，在左侧竖屏手机点击对应输入框后，点上方 <b>「📋 粘贴账号」</b>、<b>「🔑 填入密码」</b>、<b>「🛡️ 填入 2FA」</b> 即可一键送入手机。</li>
                    <li>确认进入 X 时间线主页后，点击右上角绿色 <b>「完成登录并写入手机固化」</b>（专属云手机勾选自动冷备后将打快照并归零内存）。</li>
                  </ol>
                  {activeSession.message && (
                    <div className="rounded-xl border border-cyan-500/30 bg-cyan-500/10 px-3 py-2 text-[11px] text-cyan-200">
                      当前状态：{activeSession.message}
                    </div>
                  )}
                </div>
              </div>
            ) : (
              <RemoteDesktopViewer
                key={`${activeSession.session_id}:${activeSession.viewer_target}`}
                active={isActive}
                target={activeSession.viewer_target || 'recovery'}
                lockedTarget={Boolean(activeSession.locked_target)}
                hideTargetBar={Boolean(activeSession.locked_target)}
                embedMode="default"
                onClose={cancelSession}
              />
            )}
          </div>
        </div>
      )}

      {/* Import Sealed Gmails Modal */}
      {gmailModal.open && (() => {
        const inPoolSet = new Set(accounts.map((a) => canonEmail(a.email)).filter(Boolean));
        const allGmails = gmailModal.gmails || [];
        const getLvl = (g) => g?.gmail_session?.seal_level || g?.seal_status?.level || 'unsealed';
        const getCe = (g) => g?.canonical_email || canonEmail(g?.display_email || '');
        const sealedCount = allGmails.filter((g) => getLvl(g) === 'sealed').length;
        const notInPoolCount = allGmails.filter((g) => !inPoolSet.has(getCe(g))).length;
        const q = gmailModal.search.trim().toLowerCase();
        const visible = allGmails.filter((g) => {
          const ce = getCe(g);
          const lvl = getLvl(g);
          if (gmailModal.filter === 'sealed' && lvl !== 'sealed') return false;
          if (gmailModal.filter === 'not_in_pool' && inPoolSet.has(ce)) return false;
          if (q && !`${ce} ${g.display_email || ''}`.toLowerCase().includes(q)) return false;
          return true;
        });
        const selSet = new Set(gmailModal.selected);
        const toggleOne = (ce) => {
          setGmailModal((p) => {
            const cur = new Set(p.selected);
            if (cur.has(ce)) cur.delete(ce);
            else cur.add(ce);
            return { ...p, selected: [...cur] };
          });
        };
        const modalTargetDevices = gmailModal.targetKind === 'host'
          ? (targets.hosts || [])
          : (targets.phones || []).filter((p) => p.online);

        return (
          <div
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
            onClick={(e) => {
              if (e.target === e.currentTarget) setGmailModal((p) => ({ ...p, open: false }));
            }}
          >
            <div className="flex max-h-[88vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border border-cyan-500/45 bg-[#090d16] text-xs shadow-2xl">
              <div className="flex items-center justify-between border-b border-slate-800 px-5 py-3.5">
                <div className="flex items-center gap-2">
                  <Mail className="h-4 w-4 text-cyan-400" />
                  <h3 className="text-sm font-semibold text-slate-100">从已固化 Gmail 导入到 X 账号池</h3>
                  <span className="rounded-full border border-emerald-500/35 bg-emerald-500/15 px-2 py-0.5 text-[10px] text-emerald-200">
                    已固化 {sealedCount} / 共 {allGmails.length}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => setGmailModal((p) => ({ ...p, open: false }))}
                  className="rounded-md p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>

              <div className="space-y-2.5 border-b border-slate-800/80 bg-[#0d1424] px-5 py-3">
                <div className="flex flex-wrap items-center gap-2">
                  <div className="relative min-w-[200px] flex-1">
                    <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
                    <input
                      value={gmailModal.search}
                      onChange={(e) => setGmailModal((p) => ({ ...p, search: e.target.value }))}
                      placeholder="搜索 Gmail 邮箱..."
                      className="w-full rounded-lg border border-slate-700 bg-[#090f1b] py-1.5 pl-8 pr-2.5 text-xs text-slate-100 placeholder:text-slate-500"
                    />
                  </div>
                  {[
                    ['sealed', `已固化 (${sealedCount})`],
                    ['not_in_pool', `未入 X 池 (${notInPoolCount})`],
                    ['all', `全部 (${allGmails.length})`],
                  ].map(([k, lbl]) => (
                    <button
                      key={k}
                      type="button"
                      onClick={() => setGmailModal((p) => ({ ...p, filter: k }))}
                      className={`rounded-md border px-2.5 py-1 text-[11px] transition ${
                        gmailModal.filter === k
                          ? 'border-cyan-500/50 bg-cyan-500/15 font-medium text-cyan-200'
                          : 'border-slate-700 bg-[#090f1b] text-slate-400 hover:text-slate-200'
                      }`}
                    >
                      {lbl}
                    </button>
                  ))}
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => setGmailModal((p) => ({ ...p, selected: visible.map(getCe).filter((ce) => !inPoolSet.has(ce)) }))}
                      className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-slate-200 hover:border-cyan-500/50"
                    >
                      全选当前未入池
                    </button>
                    <button
                      type="button"
                      onClick={() => setGmailModal((p) => ({ ...p, selected: visible.map(getCe) }))}
                      className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-slate-200 hover:border-cyan-500/50"
                    >
                      全选当前 ({visible.length})
                    </button>
                    <button
                      type="button"
                      onClick={() => setGmailModal((p) => ({ ...p, selected: [] }))}
                      className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-slate-400 hover:text-slate-200"
                    >
                      清空选择
                    </button>
                  </div>
                  <span>已勾选 <strong className="text-cyan-300">{gmailModal.selected.length}</strong> 个 · 自动继承原 Gmail 代理端口</span>
                </div>
              </div>

              <div className="flex-1 overflow-y-auto divide-y divide-slate-800/60 px-3 py-2">
                {gmailModal.loading ? (
                  <div className="py-10 text-center text-slate-400">正在加载已固化 Gmail 列表...</div>
                ) : visible.length === 0 ? (
                  <div className="py-10 text-center text-slate-500">当前筛选条件下没有匹配的 Gmail 账号</div>
                ) : visible.map((g) => {
                  const ce = getCe(g);
                  const lvl = getLvl(g);
                  const inPool = inPoolSet.has(ce);
                  const checked = selSet.has(ce);
                  const pPort = Number(g?.gmail_session?.pinned_proxy_port || 0);
                  return (
                    <label
                      key={ce}
                      className={`flex cursor-pointer items-center justify-between gap-3 rounded-lg px-2.5 py-2 transition ${
                        checked ? 'bg-cyan-500/10' : 'hover:bg-slate-800/40'
                      }`}
                    >
                      <div className="flex min-w-0 items-center gap-2.5">
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => toggleOne(ce)}
                          className="h-3.5 w-3.5 rounded accent-cyan-500"
                        />
                        <div className="min-w-0">
                          <div className="truncate font-mono text-xs text-slate-100">{g.display_email || ce}</div>
                          {pPort > 0 && (
                            <div className="font-mono text-[10.5px] text-slate-400">继承代理 :{pPort}</div>
                          )}
                        </div>
                      </div>
                      <div className="flex shrink-0 items-center gap-1.5">
                        {lvl === 'sealed' ? (
                          <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-200">
                            🖥️ 主机已固化
                          </span>
                        ) : lvl === 'staged' ? (
                          <span className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-200">
                            🟡 待固化
                          </span>
                        ) : (
                          <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-400">
                            未固化
                          </span>
                        )}
                        {inPool && (
                          <span className="rounded border border-cyan-500/35 bg-cyan-500/10 px-1.5 py-0.5 text-[10px] text-cyan-200">
                            已在 X 池
                          </span>
                        )}
                      </div>
                    </label>
                  );
                })}
              </div>

              <div className="space-y-2.5 border-t border-slate-800 bg-[#0d1424] px-5 py-3">
                {gmailModal.selected.length === 1 && (
                  <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-300">
                    <label className="inline-flex cursor-pointer items-center gap-1.5">
                      <input
                        type="checkbox"
                        checked={gmailModal.afterSeal}
                        onChange={(e) => setGmailModal((p) => ({ ...p, afterSeal: e.target.checked }))}
                        className="accent-cyan-500"
                      />
                      <span>导入后立即在当前页启动固化到：</span>
                    </label>
                    <select
                      value={gmailModal.targetKind}
                      onChange={(e) => {
                        const tk = e.target.value;
                        setGmailModal((p) => ({ ...p, targetKind: tk, targetId: tk === 'host' ? 'leishen' : 'cloud:isolated' }));
                      }}
                      className="rounded border border-slate-700 bg-[#090f1b] px-2 py-1 text-[11px] text-slate-100"
                    >
                      <option value="host">🖥️ 主机</option>
                      <option value="phone">📱 手机</option>
                    </select>
                    <select
                      value={gmailModal.targetId}
                      onChange={(e) => setGmailModal((p) => ({ ...p, targetId: e.target.value }))}
                      className="rounded border border-slate-700 bg-[#090f1b] px-2 py-1 text-[11px] text-slate-100"
                    >
                      {modalTargetDevices.map((d) => (
                        <option key={d.id} value={d.id}>{d.name}</option>
                      ))}
                    </select>
                  </div>
                )}
                <div className="flex flex-wrap items-center justify-end gap-2">
                  <ActionBtn variant="default" onClick={() => setGmailModal((p) => ({ ...p, open: false }))}>
                    取消
                  </ActionBtn>
                  <ActionBtn
                    variant="success"
                    loading={busyImportGmails}
                    disabled={gmailModal.selected.length === 0 && sealedCount === 0}
                    onClick={() => submitGmailImport(gmailModal.selected)}
                  >
                    <Lock className="h-3.5 w-3.5" />
                    {gmailModal.selected.length > 0
                      ? `导入所选 ${gmailModal.selected.length} 个 Gmail`
                      : `一键导入全部已固化 (${sealedCount})`}
                  </ActionBtn>
                </div>
              </div>
            </div>
          </div>
        );
      })()}

      {/* Detail / Credentials / Export Drawer */}
      <DrawerModal
        open={Boolean(drawerAcct)}
        onClose={() => { setDrawerAcct(null); setDrawerRevealed(null); }}
        title={drawerAcct ? `X 账号详情 · ${drawerAcct.handle}` : ''}
        subtitle={drawerAcct ? `${drawerAcct.name} · 代理 :${drawerAcct.proxy_port || 0}` : ''}
      >
        {drawerAcct && (
          <div className="space-y-4 text-xs">
            <div className="rounded-xl border border-slate-800 bg-[#090f1b] p-3 space-y-2">
              <div className="font-semibold text-slate-200">当前双端固化状态</div>
              <DualSealBadges seals={drawerAcct.seals} />
              {drawerAcct.active_lock && (
                <div className="flex items-center justify-between gap-2 pt-1 text-[11px] text-cyan-200">
                  <span>活跃锁：{drawerAcct.active_lock.target_short}</span>
                  <ActionBtn size="xs" onClick={() => handleReleaseLock(drawerAcct.name)}>
                    <Unlock className="h-3 w-3" /> 释放锁
                  </ActionBtn>
                </div>
              )}
            </div>

            <div className="flex flex-wrap gap-2">
              <ActionBtn variant="primary" onClick={() => handleExportSession(drawerAcct.name)}>
                <Download className="h-3.5 w-3.5" /> 复制 Token JSON (供 MCP)
              </ActionBtn>
              <ActionBtn variant="default" onClick={handleRevealCred}>
                {drawerRevealed ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />} 显示明文凭据
              </ActionBtn>
            </div>

            {drawerCred?.totp?.available && (
              <div className="rounded-lg border border-emerald-500/35 bg-emerald-500/10 px-3 py-2 font-mono text-emerald-200">
                实时 2FA TOTP: <strong className="text-base tracking-widest">{drawerCred.totp.code}</strong> ({drawerCred.totp.remaining_sec}s)
              </div>
            )}

            {drawerRevealed && (
              <div className="space-y-1.5 rounded-lg border border-slate-700 bg-[#090f1b] p-3 font-mono text-[11px] text-slate-200">
                <div>password: {drawerRevealed.password || '(未存)'}</div>
                <div>totp_secret: {drawerRevealed.totp_secret || '(未存)'}</div>
                <div className="break-all">auth_token: {drawerRevealed.auth_token || '(未存)'}</div>
                <div className="break-all">ct0: {drawerRevealed.ct0 || '(未存)'}</div>
              </div>
            )}

            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
              <label className="space-y-1">
                <span className="text-slate-400">Handle</span>
                <input
                  value={drawerEdit.handle || ''}
                  onChange={(e) => setDrawerEdit((p) => ({ ...p, handle: e.target.value }))}
                  className="w-full rounded-lg border border-slate-700 bg-[#090f1b] px-2.5 py-1.5 text-slate-100"
                />
              </label>
              <label className="space-y-1">
                <span className="text-slate-400">绑定代理端口</span>
                <input
                  value={drawerEdit.proxy_port || ''}
                  onChange={(e) => setDrawerEdit((p) => ({ ...p, proxy_port: e.target.value }))}
                  className="w-full rounded-lg border border-slate-700 bg-[#090f1b] px-2.5 py-1.5 font-mono text-slate-100"
                />
              </label>
              <label className="space-y-1 sm:col-span-2">
                <span className="text-slate-400">邮箱</span>
                <input
                  value={drawerEdit.email || ''}
                  onChange={(e) => setDrawerEdit((p) => ({ ...p, email: e.target.value }))}
                  className="w-full rounded-lg border border-slate-700 bg-[#090f1b] px-2.5 py-1.5 text-slate-100"
                />
              </label>
              <label className="space-y-1">
                <span className="text-slate-400">更新密码 (留空不改)</span>
                <input
                  type="password"
                  value={drawerEdit.password || ''}
                  onChange={(e) => setDrawerEdit((p) => ({ ...p, password: e.target.value }))}
                  className="w-full rounded-lg border border-slate-700 bg-[#090f1b] px-2.5 py-1.5 text-slate-100"
                />
              </label>
              <label className="space-y-1">
                <span className="text-slate-400">更新 2FA 密钥 (留空不改)</span>
                <input
                  value={drawerEdit.totp_secret || ''}
                  onChange={(e) => setDrawerEdit((p) => ({ ...p, totp_secret: e.target.value }))}
                  className="w-full rounded-lg border border-slate-700 bg-[#090f1b] px-2.5 py-1.5 font-mono text-slate-100"
                />
              </label>
              <label className="space-y-1 sm:col-span-2">
                <span className="text-slate-400">更新 auth_token (填写即固化到雷神主机)</span>
                <input
                  value={drawerEdit.auth_token || ''}
                  onChange={(e) => setDrawerEdit((p) => ({ ...p, auth_token: e.target.value }))}
                  className="w-full rounded-lg border border-slate-700 bg-[#090f1b] px-2.5 py-1.5 font-mono text-slate-100"
                />
              </label>
              <label className="space-y-1 sm:col-span-2">
                <span className="text-slate-400">更新 ct0</span>
                <input
                  value={drawerEdit.ct0 || ''}
                  onChange={(e) => setDrawerEdit((p) => ({ ...p, ct0: e.target.value }))}
                  className="w-full rounded-lg border border-slate-700 bg-[#090f1b] px-2.5 py-1.5 font-mono text-slate-100"
                />
              </label>
            </div>

            <div className="flex justify-end gap-2 pt-2">
              <ActionBtn variant="success" loading={drawerBusy} onClick={handleSaveDrawerEdit}>保存更改</ActionBtn>
            </div>
          </div>
        )}
      </DrawerModal>
    </div>
  );
}

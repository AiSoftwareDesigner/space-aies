import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle, ArrowLeft, CheckCircle2, Coins, CreditCard, Download, FileCheck2, KeyRound,
  RefreshCw, Search, ShieldAlert, ShieldCheck, ShoppingBag, Sparkles, Store, Trash2, Upload, X,
} from 'lucide-react';
import { apiFetch, fmtTs } from '../api';
import FreePlatformPluginsPane, { PlatformPluginIcon } from './FreePlatformPluginsPane';

const CATEGORY_PILLS = [
  { id: 'all', label: '全部平台' },
  { id: 'cli', label: '桌面与 CLI' },
  { id: 'web', label: 'Web 桥接' },
  { id: 'media', label: '社媒与创作' },
  { id: 'api', label: 'API 与扩展' },
  { id: 'installed', label: '已安装' },
  { id: 'available', label: '未安装' },
];

const PAYMENT_CHANNELS = [
  { id: 'sandbox', label: '沙盒体验支付' },
  { id: 'wechat_pay', label: '微信支付 (模拟回调)' },
  { id: 'alipay', label: '支付宝 (模拟回调)' },
  { id: 'stripe', label: 'Stripe (模拟回调)' },
];

function fmtYuan(cents) {
  const v = Number(cents || 0) / 100;
  return `¥${v.toFixed(2)}`;
}

export default function PluginStorePane({
  isActive = true,
  onNavigateHome,
  onOpenPlugin,
  onOpenRemoteDesktop,
  onRefreshOverview,
  onNavigateGateway,
  notify,
}) {
  const [subTab, setSubTab] = useState('market'); // 'market' | 'ecosystem' | 'console' | 'verify-upload' | 'free-advanced'
  const [data, setData] = useState(null);
  const [trustInfo, setTrustInfo] = useState(null);
  const [loading, setLoading] = useState(false);
  const [busyId, setBusyId] = useState('');
  const [category, setCategory] = useState('all');
  const [query, setQuery] = useState('');

  // Marketplace Phase 3 state
  const [catalog, setCatalog] = useState(null);
  const [ecoFilter, setEcoFilter] = useState('all'); // 'all' | 'free' | 'paid'
  const [submissions, setSubmissions] = useState([]);
  const [ledger, setLedger] = useState(null);
  const [licenses, setLicenses] = useState([]);
  const [subAuthor, setSubAuthor] = useState('');
  const [subModel, setSubModel] = useState('subscription');
  const [subPriceYuan, setSubPriceYuan] = useState('12.9');
  const [submitting, setSubmitting] = useState(false);
  const subFileRef = useRef(null);
  const [checkoutListing, setCheckoutListing] = useState(null);
  const [payChannel, setPayChannel] = useState('sandbox');
  const [paying, setPaying] = useState(false);

  // Direct local verify & upload .agplugin state
  const fileInputRef = useRef(null);
  const [pkgFile, setPkgFile] = useState(null);
  const [pkgVerifying, setPkgVerifying] = useState(false);
  const [pkgInstalling, setPkgInstalling] = useState(false);
  const [pkgReport, setPkgReport] = useState(null);

  const loadPlugins = useCallback(async (force = false) => {
    setLoading(true);
    try {
      const qs = force ? '?force=1' : '';
      const [res, trust] = await Promise.all([
        apiFetch(`/api/platform-plugins${qs}`),
        apiFetch('/api/platform-plugins/trust-info').catch(() => null),
      ]);
      setData(res);
      if (trust?.ok) setTrustInfo(trust);
    } catch (e) {
      notify?.(`加载插件市场失败: ${e.message}`, 'error');
    } finally {
      setLoading(false);
    }
  }, [notify]);

  const loadMarketplace = useCallback(async () => {
    try {
      const [cat, subs, led, lics] = await Promise.all([
        apiFetch('/api/marketplace/catalog'),
        apiFetch('/api/marketplace/submissions'),
        apiFetch('/api/marketplace/ledger'),
        apiFetch('/api/marketplace/licenses'),
      ]);
      setCatalog(cat);
      setSubmissions(Array.isArray(subs?.submissions) ? subs.submissions : []);
      setLedger(led);
      setLicenses(Array.isArray(lics?.licenses) ? lics.licenses : []);
    } catch (e) {
      notify?.(`加载生态商店数据失败: ${e.message}`, 'error');
    }
  }, [notify]);

  useEffect(() => {
    if (!isActive) return;
    loadPlugins(false);
    loadMarketplace();
  }, [isActive, loadPlugins, loadMarketplace]);

  const plugins = useMemo(() => (Array.isArray(data?.plugins) ? data.plugins : []), [data]);
  const installedCount = useMemo(() => plugins.filter((p) => p.installed).length, [plugins]);
  const listings = useMemo(() => (Array.isArray(catalog?.listings) ? catalog.listings : []), [catalog]);
  const pendingSubsCount = useMemo(() => submissions.filter((s) => s.status === 'pending_review').length, [submissions]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return plugins.filter((p) => {
      if (category === 'installed' && !p.installed) return false;
      if (category === 'available' && p.installed) return false;
      if (!['all', 'installed', 'available'].includes(category) && p.category !== category) return false;
      if (!q) return true;
      return (
        String(p.name || '').toLowerCase().includes(q)
        || String(p.short_label || '').toLowerCase().includes(q)
        || String(p.id || '').toLowerCase().includes(q)
        || String(p.description || '').toLowerCase().includes(q)
      );
    });
  }, [plugins, category, query]);

  const filteredListings = useMemo(() => {
    return listings.filter((l) => {
      if (ecoFilter === 'free') return !l.requires_license;
      if (ecoFilter === 'paid') return l.requires_license;
      return true;
    });
  }, [listings, ecoFilter]);

  async function toggleInstall(plugin, targetInstalled) {
    setBusyId(plugin.id);
    try {
      const action = targetInstalled ? 'install' : 'uninstall';
      await apiFetch(`/api/platform-plugins/${encodeURIComponent(plugin.id)}/${action}`, {
        method: 'POST',
        body: '{}',
      });
      notify?.(
        targetInstalled
          ? `已验签并安装「${plugin.short_label || plugin.name}」，已挂载至左侧菜单栏与账号池主页`
          : `已卸载「${plugin.short_label || plugin.name}」（您的私有账号与配置数据已安全保留）`,
        'success',
      );
      await Promise.all([loadPlugins(true), loadMarketplace()]);
      onRefreshOverview?.({ force: true, silent: true });
    } catch (e) {
      notify?.(`${targetInstalled ? '安装' : '卸载'}失败: ${e.message}`, 'error');
    } finally {
      setBusyId('');
    }
  }

  async function handleSubmitFile(e) {
    const file = e.target.files?.[0];
    if (!file) return;
    setSubmitting(true);
    const reader = new FileReader();
    reader.onload = async () => {
      try {
        const raw = String(reader.result || '');
        const b64 = raw.includes(',') ? raw.split(',', 2)[1] : raw;
        const priceCents = subModel === 'free' ? 0 : Math.max(0, Math.round(parseFloat(subPriceYuan || '0') * 100));
        const res = await apiFetch('/api/marketplace/submissions', {
          method: 'POST',
          body: JSON.stringify({
            filename: file.name,
            content_base64: b64,
            author: subAuthor.trim(),
            pricing_model: subModel,
            price_cents: priceCents,
          }),
        });
        const s = res.submission;
        notify?.(
          s?.sandbox_safe
            ? `已提交「${s.name}」进入官方审核队列（AST 扫描通过）`
            : `「${s?.name || file.name}」被 AST 安全扫描自动拦截`,
          s?.sandbox_safe ? 'success' : 'error',
        );
        if (subFileRef.current) subFileRef.current.value = '';
        await loadMarketplace();
      } catch (err) {
        notify?.(`提交失败: ${err.message}`, 'error');
      } finally {
        setSubmitting(false);
      }
    };
    reader.readAsDataURL(file);
  }

  async function handleCreateDemoSubmission() {
    setSubmitting(true);
    try {
      await apiFetch('/api/marketplace/submissions/demo', {
        method: 'POST',
        body: JSON.stringify({ kind: 'paid_safe' }),
      });
      notify?.('已生成合规付费示例插件并进入审核队列，可体验一键签发上架 → 购买 → 分账', 'success');
      await loadMarketplace();
    } catch (err) {
      notify?.(`生成示例失败: ${err.message}`, 'error');
    } finally {
      setSubmitting(false);
    }
  }

  async function handleReview(subId, decision) {
    setBusyId(subId);
    try {
      await apiFetch(`/api/marketplace/submissions/${encodeURIComponent(subId)}/review`, {
        method: 'POST',
        body: JSON.stringify({ decision }),
      });
      notify?.(
        decision === 'approve'
          ? '审核通过：已使用官方 Ed25519 私钥签发 signature.sig 并上架至生态商店'
          : '已驳回该插件提审',
        decision === 'approve' ? 'success' : 'info',
      );
      await loadMarketplace();
    } catch (err) {
      notify?.(`审核操作失败: ${err.message}`, 'error');
    } finally {
      setBusyId('');
    }
  }

  async function handleConfirmCheckout() {
    if (!checkoutListing) return;
    setPaying(true);
    try {
      const ord = await apiFetch('/api/marketplace/orders', {
        method: 'POST',
        body: JSON.stringify({
          plugin_id: checkoutListing.plugin_id,
          payment_channel: payChannel,
        }),
      });
      await apiFetch(`/api/marketplace/orders/${encodeURIComponent(ord.order.order_id)}/confirm`, {
        method: 'POST',
        body: JSON.stringify({}),
      });
      notify?.(`支付成功！已记账分账并向当前设备签发 Ed25519 License JWT`, 'success');
      setCheckoutListing(null);
      await Promise.all([loadMarketplace(), loadPlugins(true)]);
    } catch (err) {
      notify?.(`支付/授权失败: ${err.message}`, 'error');
    } finally {
      setPaying(false);
    }
  }

  async function handleMarketplaceInstall(listing) {
    setBusyId(listing.plugin_id);
    try {
      await apiFetch(`/api/marketplace/plugins/${encodeURIComponent(listing.plugin_id)}/install`, {
        method: 'POST',
        body: '{}',
      });
      notify?.(`✅ 已验证授权并安装「${listing.name}」至第三方沙盒目录`, 'success');
      await Promise.all([loadPlugins(true), loadMarketplace()]);
      onRefreshOverview?.({ force: true, silent: true });
    } catch (err) {
      if (err.status === 402) {
        setCheckoutListing(listing);
        notify?.('此插件需先购买授权 License', 'warning');
      } else {
        notify?.(`安装失败: ${err.message}`, 'error');
      }
    } finally {
      setBusyId('');
    }
  }

  function handlePickPackage(e) {
    const file = e.target.files?.[0];
    if (!file) return;
    setPkgReport(null);
    const reader = new FileReader();
    reader.onload = async () => {
      const raw = String(reader.result || '');
      const b64 = raw.includes(',') ? raw.split(',', 2)[1] : raw;
      setPkgFile({ filename: file.name, b64, size: file.size });
      setPkgVerifying(true);
      try {
        const res = await apiFetch('/api/platform-plugins/verify-package', {
          method: 'POST',
          body: JSON.stringify({ filename: file.name, content_base64: b64 }),
        });
        setPkgReport(res);
      } catch (err) {
        setPkgReport({ ok: false, verified: false, sandbox_safe: false, error: err.message });
      } finally {
        setPkgVerifying(false);
      }
    };
    reader.readAsDataURL(file);
  }

  async function handleConfirmInstallPackage() {
    if (!pkgFile || !pkgReport?.verified || !pkgReport?.sandbox_safe) return;
    setPkgInstalling(true);
    try {
      const res = await apiFetch('/api/platform-plugins/install-package', {
        method: 'POST',
        body: JSON.stringify({ filename: pkgFile.filename, content_base64: pkgFile.b64 }),
      });
      notify?.(`✅ 已通过 Ed25519 验签与 AST 沙盒并安装插件「${res.manifest?.name || res.plugin_id}」`, 'success');
      setPkgFile(null);
      setPkgReport(null);
      if (fileInputRef.current) fileInputRef.current.value = '';
      await Promise.all([loadPlugins(true), loadMarketplace()]);
      onRefreshOverview?.({ force: true, silent: true });
      setSubTab('market');
    } catch (err) {
      notify?.(`安装被拒绝: ${err.message}`, 'error');
    } finally {
      setPkgInstalling(false);
    }
  }

  const workerIsolated = Boolean(trustInfo?.worker?.isolated);
  const workerAlive = Boolean(trustInfo?.worker?.alive);
  const ledSum = ledger?.summary || {};

  return (
    <div className="mx-auto max-w-6xl space-y-5">
      {/* Top Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800/90 pb-3.5">
        <div className="flex flex-wrap items-center gap-3 min-w-0">
          {onNavigateHome && (
            <button
              type="button"
              onClick={onNavigateHome}
              className="inline-flex items-center gap-1.5 rounded-xl border border-slate-700/80 bg-[#0f1627] px-3 py-1.5 text-xs font-medium text-slate-200 transition hover:border-cyan-500/50 hover:bg-slate-800/80"
            >
              <ArrowLeft className="h-3.5 w-3.5" />
              返回账号池主页
            </button>
          )}
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <Store className="h-4 w-4 text-cyan-300" />
              <h1 className="text-base font-semibold text-slate-100">平台插件生态市场</h1>
              <span className="rounded-full border border-emerald-500/35 bg-emerald-500/10 px-2 py-0.5 text-[10px] font-medium text-emerald-300 tabular-nums">
                已安装 {installedCount} / {plugins.length || 17}
              </span>
              {trustInfo && (
                <span
                  className="inline-flex items-center gap-1 rounded-full border border-cyan-500/30 bg-cyan-500/10 px-2 py-0.5 font-mono text-[10px] text-cyan-200"
                  title={`官方 Ed25519 公钥指纹: ${trustInfo.public_key_fingerprint}`}
                >
                  <ShieldCheck className="h-3 w-3" />
                  {trustInfo.public_key_fingerprint}
                </span>
              )}
              {trustInfo?.worker && (
                <span className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-medium ${
                  workerIsolated && workerAlive
                    ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
                    : 'border-amber-500/30 bg-amber-500/10 text-amber-300'
                }`}>
                  <span className={`h-1.5 w-1.5 rounded-full ${workerIsolated && workerAlive ? 'bg-emerald-400' : 'bg-amber-400'}`} />
                  {workerIsolated ? (workerAlive ? 'Worker 已隔离' : 'Worker 延迟') : '内联调度'}
                </span>
              )}
            </div>
            <p className="mt-0.5 text-[11px] text-slate-400">
              Ed25519 官方验签 + AST 沙盒 + 商业 License JWT 授权 + 75/25 自动分账（卸载永不删私有数据）
            </p>
          </div>
        </div>

        <div className="inline-flex flex-wrap items-center rounded-xl border border-slate-800 bg-[#0b101b] p-1 text-xs">
          {[
            { id: 'market', label: '已认证插件' },
            { id: 'ecosystem', label: `生态商店${listings.length ? ` (${listings.length})` : ''}` },
            { id: 'console', label: `提审与分账台${pendingSubsCount ? ` (${pendingSubsCount})` : ''}` },
            { id: 'verify-upload', label: '上传验签包' },
            { id: 'free-advanced', label: '扩展配置' },
          ].map((t) => (
            <button
              key={t.id}
              type="button"
              onClick={() => setSubTab(t.id)}
              className={`rounded-lg px-2.5 py-1.5 font-medium transition ${
                subTab === t.id
                  ? 'border border-cyan-500/35 bg-cyan-500/20 text-cyan-100 shadow-sm'
                  : 'border border-transparent text-slate-400 hover:text-slate-200'
              }`}
            >
              {t.label}
            </button>
          ))}
        </div>
      </div>

      {/* TAB 1: Official & Installed Verified Plugins */}
      {subTab === 'market' && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2.5">
            <div className="flex flex-wrap items-center gap-1.5">
              {CATEGORY_PILLS.map((c) => (
                <button
                  key={c.id}
                  type="button"
                  onClick={() => setCategory(c.id)}
                  className={`rounded-full border px-3 py-1 text-xs font-medium transition ${
                    category === c.id
                      ? 'border-cyan-400/70 bg-cyan-500/20 text-cyan-100'
                      : 'border-slate-800 bg-[#0d1424] text-slate-400 hover:border-slate-700 hover:text-slate-200'
                  }`}
                >
                  {c.label}
                </button>
              ))}
            </div>
            <div className="flex items-center gap-2">
              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
                <input
                  type="text"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="搜索插件..."
                  className="w-44 rounded-xl border border-slate-800 bg-[#0b101b] py-1.5 pl-8 pr-3 text-xs text-slate-100 placeholder:text-slate-500 focus:border-cyan-500/60 focus:outline-none"
                />
              </div>
              <button
                type="button"
                onClick={() => { loadPlugins(true); loadMarketplace(); }}
                className="inline-flex items-center gap-1 rounded-xl border border-slate-800 bg-[#0d1424] px-2.5 py-1.5 text-xs text-slate-300 hover:border-slate-700 hover:text-white"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
                刷新
              </button>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2 lg:grid-cols-3">
            {filtered.map((p) => {
              const isBusy = busyId === p.id;
              const rt = p.runtime;
              const okCount = Number(rt?.ok || 0);
              const totalCount = Number(rt?.total || 0);
              const sigVer = p.signature_verification;
              const sigOk = sigVer ? Boolean(sigVer.verified) : true;
              const licValid = Boolean(p.license_status?.valid);

              return (
                <div
                  key={p.id}
                  className={`flex flex-col justify-between gap-4 rounded-2xl border p-4 transition ${
                    p.installed ? 'border-slate-700/90 bg-[#0e1526]' : 'border-slate-800/80 bg-[#0b1120] hover:border-slate-700'
                  }`}
                >
                  <div className="space-y-2.5">
                    <div className="flex items-start justify-between gap-3">
                      <div className="flex items-center gap-3 min-w-0">
                        <PlatformPluginIcon id={p.id} size="md" />
                        <div className="min-w-0">
                          <div className="flex items-center gap-1.5">
                            <h3 className="truncate text-sm font-semibold text-slate-100">{p.short_label || p.name}</h3>
                            {p.installed && <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" />}
                          </div>
                          <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[11px] text-slate-400">
                            <span>{p.category_label}</span>
                            <span>·</span>
                            <span className="font-mono">v{p.version}</span>
                            {p.third_party && (
                              <span className="rounded bg-violet-500/20 px-1.5 py-0.2 text-[9.5px] text-violet-200">第三方</span>
                            )}
                          </div>
                        </div>
                      </div>
                      <span className="shrink-0 rounded-full border border-slate-700/80 bg-slate-900/90 px-2 py-0.5 text-[10px] font-medium text-slate-300">
                        {p.pricing?.label || '官方免费'}
                      </span>
                    </div>

                    <p className="line-clamp-2 text-xs leading-relaxed text-slate-400">{p.description}</p>

                    <div className="flex flex-wrap items-center gap-1.5">
                      {sigOk ? (
                        <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[10px] text-emerald-300">
                          <ShieldCheck className="h-3 w-3" />
                          Ed25519 验签通过
                        </span>
                      ) : (
                        <span className="inline-flex items-center gap-1 rounded-full border border-rose-500/40 bg-rose-500/15 px-2 py-0.5 text-[10px] text-rose-200">
                          <ShieldAlert className="h-3 w-3" />
                          验签异常
                        </span>
                      )}
                      {p.third_party && licValid && (
                        <span className="inline-flex items-center gap-1 rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 text-[10px] text-amber-200">
                          <KeyRound className="h-3 w-3" />
                          License 有效
                        </span>
                      )}
                      {p.gateway_integrated && (
                        <span className="rounded-full border border-cyan-500/30 bg-cyan-500/10 px-2 py-0.5 text-[10px] text-cyan-300">
                          网关集成
                        </span>
                      )}
                      {p.installed && rt && (
                        <span className="rounded-full border border-slate-700 bg-slate-900 px-2 py-0.5 font-mono text-[10px] tabular-nums text-slate-300">
                          {okCount}/{totalCount} 有效
                        </span>
                      )}
                    </div>
                  </div>

                  <div className="flex items-center justify-between gap-2 border-t border-slate-800/80 pt-3">
                    {p.installed ? (
                      <>
                        {!p.third_party ? (
                          <button
                            type="button"
                            onClick={() => onOpenPlugin?.(p.id)}
                            className="inline-flex flex-1 items-center justify-center gap-1 rounded-xl border border-cyan-500/40 bg-cyan-500/15 px-3 py-1.5 text-xs font-semibold text-cyan-100 transition hover:bg-cyan-500/25"
                          >
                            进入插件 →
                          </button>
                        ) : (
                          <span className="flex-1 text-[11px] text-emerald-300">已通过沙盒安装</span>
                        )}
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => toggleInstall(p, false)}
                          className="inline-flex items-center gap-1 rounded-xl border border-slate-700/80 bg-slate-900/80 px-2.5 py-1.5 text-xs text-slate-400 transition hover:border-rose-500/40 hover:text-rose-200 disabled:opacity-50"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                          {isBusy ? '处理中' : '卸载'}
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => toggleInstall(p, true)}
                        className="inline-flex w-full items-center justify-center gap-1.5 rounded-xl bg-cyan-500 px-3 py-1.5 text-xs font-semibold text-slate-950 transition hover:bg-cyan-400 disabled:opacity-50"
                      >
                        <Download className="h-3.5 w-3.5" />
                        {isBusy ? '验签安装中...' : '一键安装插件'}
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* TAB 2: Published Third-Party Ecosystem Store */}
      {subTab === 'ecosystem' && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5">
              {[
                { id: 'all', label: `全部上架 (${listings.length})` },
                { id: 'paid', label: '付费 / 订阅' },
                { id: 'free', label: '认证免费' },
              ].map((f) => (
                <button
                  key={f.id}
                  type="button"
                  onClick={() => setEcoFilter(f.id)}
                  className={`rounded-full border px-3 py-1 text-xs font-medium transition ${
                    ecoFilter === f.id
                      ? 'border-cyan-400/70 bg-cyan-500/20 text-cyan-100'
                      : 'border-slate-800 bg-[#0d1424] text-slate-400'
                  }`}
                >
                  {f.label}
                </button>
              ))}
            </div>
            <div className="flex items-center gap-2 text-[11px] text-slate-400">
              <span>本机设备指纹:</span>
              <code className="rounded bg-slate-900 px-2 py-0.5 font-mono text-cyan-200">{catalog?.device_fp || '-'}</code>
            </div>
          </div>

          {filteredListings.length === 0 ? (
            <div className="rounded-2xl border border-dashed border-slate-800 p-10 text-center space-y-3">
              <ShoppingBag className="mx-auto h-7 w-7 text-slate-600" />
              <div className="text-sm font-semibold text-slate-300">生态商店暂无已签发上架的第三方插件</div>
              <p className="text-xs text-slate-500">开发者可通过 SDK 打包并在「提审与分账台」提交，管理员审核通过后将自动由官方 Ed25519 私钥签发上架。</p>
              <button
                type="button"
                onClick={() => setSubTab('console')}
                className="inline-flex items-center gap-1.5 rounded-xl bg-cyan-500 px-3.5 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
              >
                前往提审与分账台 →
              </button>
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
              {filteredListings.map((l) => {
                const licOk = !l.requires_license || Boolean(l.license_status?.valid);
                return (
                  <div key={l.plugin_id} className="flex flex-col justify-between gap-4 rounded-2xl border border-slate-800 bg-[#0e1526] p-4">
                    <div className="space-y-2">
                      <div className="flex items-start justify-between gap-2">
                        <div>
                          <div className="flex items-center gap-2">
                            <h3 className="text-sm font-semibold text-slate-100">{l.name}</h3>
                            <span className="font-mono text-[10px] text-slate-400">v{l.version}</span>
                          </div>
                          <div className="mt-0.5 text-[11px] text-slate-400">
                            作者: {l.author} · 下载 {l.downloads} · 分成 {l.developer_share_pct}% 给作者
                          </div>
                        </div>
                        <span className={`shrink-0 rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                          l.requires_license ? 'bg-amber-500/20 text-amber-200 border border-amber-500/40' : 'bg-emerald-500/15 text-emerald-300 border border-emerald-500/30'
                        }`}>
                          {l.price_label}
                        </span>
                      </div>
                      <p className="text-xs text-slate-400">{l.description}</p>
                      <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
                        <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-emerald-300">
                          <ShieldCheck className="h-3 w-3" />
                          已签发 {l.signature_fingerprint}
                        </span>
                        {l.requires_license && (
                          <span className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 ${
                            licOk ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300' : 'border-slate-700 bg-slate-900 text-slate-400'
                          }`}>
                            <KeyRound className="h-3 w-3" />
                            {licOk ? '本机已授权' : '需购买 License'}
                          </span>
                        )}
                      </div>
                    </div>

                    <div className="flex items-center justify-end gap-2 border-t border-slate-800/80 pt-3">
                      {!licOk ? (
                        <button
                          type="button"
                          onClick={() => setCheckoutListing(l)}
                          className="inline-flex items-center gap-1.5 rounded-xl bg-amber-400 px-3.5 py-1.5 text-xs font-semibold text-slate-950 hover:bg-amber-300"
                        >
                          <CreditCard className="h-3.5 w-3.5" />
                          购买授权 ({l.price_label})
                        </button>
                      ) : (
                        <>
                          <a
                            href={`/api/marketplace/plugins/${encodeURIComponent(l.plugin_id)}/download`}
                            className="inline-flex items-center gap-1 rounded-xl border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-300 hover:text-white"
                          >
                            下载签名包
                          </a>
                          <button
                            type="button"
                            disabled={busyId === l.plugin_id}
                            onClick={() => handleMarketplaceInstall(l)}
                            className="inline-flex items-center gap-1.5 rounded-xl bg-cyan-500 px-3.5 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400 disabled:opacity-50"
                          >
                            <Download className="h-3.5 w-3.5" />
                            {l.installed ? '重新验签覆盖安装' : '一键验签安装'}
                          </button>
                        </>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* TAB 3: Developer Submission, Official Review/Signing & Revenue Split Ledger */}
      {subTab === 'console' && (
        <div className="space-y-5">
          {/* Revenue KPI Cards */}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div className="rounded-2xl border border-slate-800 bg-[#0e1526] p-4">
              <div className="text-[11px] text-slate-400">生态总成交额 (GMV)</div>
              <div className="mt-1 font-mono text-xl font-semibold text-slate-100">{fmtYuan(ledSum.gmv_cents)}</div>
              <div className="mt-0.5 text-[10.5px] text-slate-500">已支付订单 {ledSum.paid_orders || 0} 笔</div>
            </div>
            <div className="rounded-2xl border border-slate-800 bg-[#0e1526] p-4">
              <div className="text-[11px] text-slate-400">平台分成 ({ledSum.default_fee_pct ?? 25}%)</div>
              <div className="mt-1 font-mono text-xl font-semibold text-cyan-300">{fmtYuan(ledSum.platform_fee_cents)}</div>
              <div className="mt-0.5 text-[10.5px] text-slate-500">覆盖审核、签名与基础设施</div>
            </div>
            <div className="rounded-2xl border border-slate-800 bg-[#0e1526] p-4">
              <div className="text-[11px] text-slate-400">开发者可结算 ({ledSum.default_developer_pct ?? 75}%)</div>
              <div className="mt-1 font-mono text-xl font-semibold text-emerald-300">{fmtYuan(ledSum.developer_payout_cents)}</div>
              <div className="mt-0.5 text-[10.5px] text-slate-500">每笔成交自动生成分账记录</div>
            </div>
          </div>

          {/* Developer Submit Form */}
          <section className="rounded-2xl border border-slate-800 bg-[#0e1526] p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-sm font-semibold text-slate-100">开发者提交未签名 `.agplugin` 包</h2>
                <p className="text-[11px] text-slate-400">
                  脚手架 CLI：<code className="rounded bg-slate-900 px-1.5 py-0.5 text-cyan-200">python3 plugins/sdk/agplugin_cli.py init my-plugin</code>
                </p>
              </div>
              <button
                type="button"
                disabled={submitting}
                onClick={handleCreateDemoSubmission}
                className="inline-flex items-center gap-1 rounded-xl border border-cyan-500/40 bg-cyan-500/10 px-3 py-1.5 text-[11px] font-medium text-cyan-200 hover:bg-cyan-500/20 disabled:opacity-50"
              >
                <Sparkles className="h-3.5 w-3.5" />
                生成合规付费示例包体验提审
              </button>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <input
                type="text"
                value={subAuthor}
                onChange={(e) => setSubAuthor(e.target.value)}
                placeholder="开发者 / 工作室名称"
                className="w-44 rounded-xl border border-slate-800 bg-[#0b101b] px-3 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-cyan-500/60 focus:outline-none"
              />
              <select
                value={subModel}
                onChange={(e) => setSubModel(e.target.value)}
                className="rounded-xl border border-slate-800 bg-[#0b101b] px-3 py-1.5 text-xs text-slate-200 focus:outline-none"
              >
                <option value="free">认证免费</option>
                <option value="one_time">买断制</option>
                <option value="subscription">按月订阅</option>
              </select>
              {subModel !== 'free' && (
                <input
                  type="number"
                  step="0.1"
                  min="0"
                  value={subPriceYuan}
                  onChange={(e) => setSubPriceYuan(e.target.value)}
                  placeholder="价格 (元)"
                  className="w-28 rounded-xl border border-slate-800 bg-[#0b101b] px-3 py-1.5 font-mono text-xs text-slate-100 focus:outline-none"
                />
              )}
              <input ref={subFileRef} type="file" accept=".agplugin,.zip" onChange={handleSubmitFile} className="hidden" />
              <button
                type="button"
                disabled={submitting}
                onClick={() => subFileRef.current?.click()}
                className="inline-flex items-center gap-1.5 rounded-xl bg-cyan-500 px-3.5 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400 disabled:opacity-50"
              >
                <Upload className="h-3.5 w-3.5" />
                {submitting ? '扫描提交中...' : '选择并提审 .agplugin'}
              </button>
            </div>
          </section>

          {/* Review Queue */}
          <section className="rounded-2xl border border-slate-800 bg-[#0e1526] p-4 space-y-3">
            <h2 className="text-sm font-semibold text-slate-100">官方审核与 Ed25519 签发队列 ({submissions.length})</h2>
            {submissions.length === 0 ? (
              <div className="py-6 text-center text-xs text-slate-500">暂无提审记录</div>
            ) : (
              <div className="space-y-2">
                {submissions.map((s) => (
                  <div key={s.id} className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800/80 bg-[#0a101d] p-3 text-xs">
                    <div className="min-w-0 space-y-0.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-semibold text-slate-100">{s.name}</span>
                        <span className="font-mono text-[10.5px] text-slate-400">{s.plugin_id} v{s.version}</span>
                        <span className="rounded bg-slate-800 px-1.5 py-0.2 text-[10px] text-amber-200">{s.price_label}</span>
                        <span className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                          s.status === 'approved' ? 'bg-emerald-500/15 text-emerald-300'
                            : s.status === 'pending_review' ? 'bg-cyan-500/15 text-cyan-200'
                              : 'bg-rose-500/15 text-rose-300'
                        }`}>
                          {s.status}
                        </span>
                      </div>
                      <div className="text-[11px] text-slate-400">
                        作者: {s.author} · AST 扫描: {s.sandbox_safe ? '安全通过' : '拦截高危调用'}
                        {s.review_note ? ` · ${s.review_note}` : ''}
                      </div>
                    </div>
                    {s.status === 'pending_review' && (
                      <div className="flex items-center gap-2">
                        <button
                          type="button"
                          disabled={busyId === s.id}
                          onClick={() => handleReview(s.id, 'approve')}
                          className="rounded-xl bg-emerald-500 px-3 py-1.5 text-[11px] font-semibold text-slate-950 hover:bg-emerald-400 disabled:opacity-50"
                        >
                          审核通过并签发上架
                        </button>
                        <button
                          type="button"
                          disabled={busyId === s.id}
                          onClick={() => handleReview(s.id, 'reject')}
                          className="rounded-xl border border-rose-500/40 px-2.5 py-1.5 text-[11px] text-rose-200 hover:bg-rose-500/15 disabled:opacity-50"
                        >
                          驳回
                        </button>
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </section>

          {/* Split Ledger & Local Licenses */}
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <section className="rounded-2xl border border-slate-800 bg-[#0e1526] p-4 space-y-2.5">
              <h2 className="flex items-center gap-1.5 text-sm font-semibold text-slate-100">
                <Coins className="h-4 w-4 text-amber-300" />
                分账流水明细
              </h2>
              {(ledger?.entries || []).length === 0 ? (
                <div className="py-5 text-center text-xs text-slate-500">暂无成交分账记录</div>
              ) : (
                <div className="space-y-1.5 text-xs">
                  {ledger.entries.map((e) => (
                    <div key={e.id} className="flex items-center justify-between gap-2 rounded-lg border border-slate-800/80 bg-[#0a101d] px-3 py-2">
                      <div className="min-w-0">
                        <div className="truncate font-medium text-slate-200">{e.plugin_id} · {e.developer_name}</div>
                        <div className="font-mono text-[10px] text-slate-500">{e.order_id} · {fmtTs(e.created_at)}</div>
                      </div>
                      <div className="shrink-0 text-right font-mono text-[11px]">
                        <div className="text-slate-200">{fmtYuan(e.gross_cents)}</div>
                        <div className="text-[10px] text-emerald-300">作者 {fmtYuan(e.developer_payout_cents)} / 平台 {fmtYuan(e.platform_fee_cents)}</div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </section>

            <section className="rounded-2xl border border-slate-800 bg-[#0e1526] p-4 space-y-2.5">
              <h2 className="flex items-center gap-1.5 text-sm font-semibold text-slate-100">
                <KeyRound className="h-4 w-4 text-cyan-300" />
                本机已激活 License JWT ({licenses.length})
              </h2>
              {licenses.length === 0 ? (
                <div className="py-5 text-center text-xs text-slate-500">暂无付费插件授权证书</div>
              ) : (
                <div className="space-y-1.5 text-xs">
                  {licenses.map((lic) => (
                    <div key={lic.plugin_id} className="flex items-center justify-between gap-2 rounded-lg border border-slate-800/80 bg-[#0a101d] px-3 py-2">
                      <div className="min-w-0">
                        <div className="font-medium text-slate-200">{lic.plugin_id}</div>
                        <div className="text-[10px] text-slate-400">{lic.reason}</div>
                      </div>
                      <span className={`shrink-0 rounded-full px-2 py-0.5 text-[10px] ${
                        lic.valid ? 'bg-emerald-500/15 text-emerald-300' : 'bg-rose-500/15 text-rose-300'
                      }`}>
                        {lic.valid ? '有效' : '无效'}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </section>
          </div>
        </div>
      )}

      {/* TAB 4: Direct Local Verify & Install .agplugin */}
      {subTab === 'verify-upload' && (
        <div className="rounded-2xl border border-slate-800 bg-[#0e1526] p-5 space-y-4">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h2 className="flex items-center gap-2 text-sm font-semibold text-slate-100">
                <FileCheck2 className="h-4 w-4 text-cyan-300" />
                直接上传并验签本地 `.agplugin` 包
              </h2>
              <p className="mt-1 text-xs text-slate-400">
                仅接受由官方 Ed25519 私钥签名且通过 AST 安全扫描的插件包；未签名/被篡改/高危代码一律硬拒绝（HTTP 403）。
              </p>
            </div>
            <input ref={fileInputRef} type="file" accept=".agplugin,.zip" onChange={handlePickPackage} className="hidden" />
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              className="inline-flex items-center gap-1.5 rounded-xl bg-cyan-500 px-3.5 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
            >
              <Upload className="h-3.5 w-3.5" />
              选择 .agplugin / .zip 文件
            </button>
          </div>
          {pkgVerifying && (
            <div className="rounded-xl border border-cyan-500/30 bg-cyan-950/20 p-4 text-xs text-cyan-200">
              正在校验 Ed25519 数字签名与 AST 沙盒安全规则...
            </div>
          )}
          {pkgReport && !pkgVerifying && (
            <div className={`rounded-xl border p-4 space-y-3 text-xs ${
              pkgReport.ok ? 'border-emerald-500/40 bg-emerald-950/20' : 'border-rose-500/45 bg-rose-950/20'
            }`}>
              <div className="flex items-center gap-2 font-semibold">
                {pkgReport.ok
                  ? <><ShieldCheck className="h-4 w-4 text-emerald-400" /><span className="text-emerald-200">验签与安全扫描通过</span></>
                  : <><AlertTriangle className="h-4 w-4 text-rose-400" /><span className="text-rose-200">安全拦截：{pkgReport.error}</span></>}
              </div>
              {pkgReport.manifest && (
                <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-800/80">
                  <span className="text-slate-300">{pkgReport.manifest.name} ({pkgReport.manifest.id} v{pkgReport.manifest.version})</span>
                  <button
                    type="button"
                    disabled={!pkgReport.ok || pkgInstalling}
                    onClick={handleConfirmInstallPackage}
                    className="rounded-xl bg-emerald-500 px-3.5 py-1.5 text-xs font-semibold text-slate-950 disabled:bg-slate-700 disabled:text-slate-400"
                  >
                    {pkgInstalling ? '安装中...' : '确认安装已验签插件'}
                  </button>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* TAB 5: Legacy Free Platform Advanced Config */}
      {subTab === 'free-advanced' && (
        <FreePlatformPluginsPane
          isActive={isActive && subTab === 'free-advanced'}
          onSelectPool={onOpenPlugin}
          onOpenRemoteDesktop={onOpenRemoteDesktop}
          onRefreshOverview={onRefreshOverview}
          onNavigateGateway={onNavigateGateway}
          notify={notify}
        />
      )}

      {/* Checkout Modal */}
      {checkoutListing && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/65 p-4">
          <div className="w-full max-w-md rounded-2xl border border-slate-700 bg-[#0e1526] p-5 shadow-2xl space-y-4">
            <div className="flex items-start justify-between gap-2">
              <div>
                <h3 className="text-sm font-semibold text-slate-100">购买认证插件授权</h3>
                <p className="mt-0.5 text-xs text-slate-400">{checkoutListing.name} · {checkoutListing.price_label}</p>
              </div>
              <button type="button" onClick={() => setCheckoutListing(null)} className="text-slate-400 hover:text-white">
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0a101d] p-3 text-xs space-y-1">
              <div className="flex justify-between"><span className="text-slate-400">订单金额</span><span className="font-mono font-semibold text-slate-100">{fmtYuan(checkoutListing.price_cents)}</span></div>
              <div className="flex justify-between"><span className="text-slate-400">开发者分成 ({checkoutListing.developer_share_pct}%)</span><span className="font-mono text-emerald-300">{fmtYuan(checkoutListing.price_cents - Math.round(checkoutListing.price_cents * checkoutListing.platform_fee_bps / 10000))}</span></div>
              <div className="flex justify-between"><span className="text-slate-400">平台分成 ({(checkoutListing.platform_fee_bps / 100).toFixed(1)}%)</span><span className="font-mono text-cyan-300">{fmtYuan(Math.round(checkoutListing.price_cents * checkoutListing.platform_fee_bps / 10000))}</span></div>
              <div className="flex justify-between pt-1 border-t border-slate-800"><span className="text-slate-400">绑定设备指纹</span><span className="font-mono text-[10.5px] text-slate-300">{catalog?.device_fp}</span></div>
            </div>
            <div className="space-y-1.5">
              <div className="text-[11px] text-slate-400">选择支付通道（当前内置沙盒回调闭环，可随时对接商户密钥）</div>
              <div className="grid grid-cols-2 gap-2">
                {PAYMENT_CHANNELS.map((ch) => (
                  <button
                    key={ch.id}
                    type="button"
                    onClick={() => setPayChannel(ch.id)}
                    className={`rounded-xl border px-3 py-2 text-xs transition ${
                      payChannel === ch.id ? 'border-cyan-400 bg-cyan-500/15 text-cyan-100' : 'border-slate-800 bg-[#0a101d] text-slate-400'
                    }`}
                  >
                    {ch.label}
                  </button>
                ))}
              </div>
            </div>
            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setCheckoutListing(null)} className="rounded-xl border border-slate-700 px-3.5 py-1.5 text-xs text-slate-300">
                取消
              </button>
              <button
                type="button"
                disabled={paying}
                onClick={handleConfirmCheckout}
                className="rounded-xl bg-amber-400 px-4 py-1.5 text-xs font-semibold text-slate-950 hover:bg-amber-300 disabled:opacity-50"
              >
                {paying ? '签发授权中...' : `确认支付并签发 License (${checkoutListing.price_label})`}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

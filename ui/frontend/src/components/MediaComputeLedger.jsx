import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Activity,
  ArrowRightLeft,
  BookOpen,
  ChevronDown,
  ChevronUp,
  Cloud,
  Cpu,
  Download,
  ExternalLink,
  Image as ImageIcon,
  Music,
  RefreshCw,
  Server,
  ShieldAlert,
  Sparkles,
  Terminal,
  Video,
} from 'lucide-react';
import { apiFetch } from '../api';
import { ActionBtn, KpiCard, StatusBadge } from './UiPrimitives';

function fmtTime(ts) {
  const n = Number(ts || 0);
  if (!n) return '-';
  return new Date(n * 1000).toLocaleString('zh-CN', { hour12: false });
}

const SUB_TABS = [
  { id: 'servers', label: '已领实例 / 非试用服务器与 5 大 GPU 底座', icon: Server },
  { id: 'platforms', label: 'Google 创作平台能力与切号工作台', icon: Sparkles },
  { id: 'x-recipes', label: 'X 转发免费方案存档（区分永久/试用）', icon: Cloud },
];

const DOMAIN_FILTERS = [
  { id: 'all', label: '全部平台' },
  { id: 'video', label: '视频制作 & GPU' },
  { id: 'image', label: '图像 & API' },
  { id: 'music', label: '音乐配乐' },
  { id: 'research', label: '科研 & 世界模型' },
  { id: 'compute', label: '云赠金 & VPS' },
];

function domainIcon(domain) {
  switch (domain) {
    case 'video':
      return Video;
    case 'image':
      return ImageIcon;
    case 'music':
      return Music;
    case 'research':
      return BookOpen;
    default:
      return Cloud;
  }
}

export default function MediaComputeLedger({ notify, onOpenRemoteDesktop, defaultExpanded = false }) {
  const [expanded, setExpanded] = useState(defaultExpanded);
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [subTab, setSubTab] = useState('servers');
  const [domainFilter, setDomainFilter] = useState('all');
  const [draftSwitch, setDraftSwitch] = useState({});
  const [switchingId, setSwitchingId] = useState('');
  const [probingSlug, setProbingSlug] = useState('');
  const [syncingPool, setSyncingPool] = useState(false);
  const [probingNodes, setProbingNodes] = useState(false);
  const [launchingLoginKey, setLaunchingLoginKey] = useState('');
  const [showAddInstance, setShowAddInstance] = useState(false);
  const [savingInstance, setSavingInstance] = useState(false);
  const [instForm, setInstForm] = useState({
    name: '',
    provider: 'Altare 4GB VPS',
    endpoint_or_host: '',
    spec: '4GB RAM / 125% CPU / 20GB SSD',
    owner_email: 'demopro01@gmail.com',
    status: 'active',
    config_ref: '',
  });

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const res = await apiFetch('/api/video-bases', { timeoutMs: 25000 });
      setData(res);
      const initDraft = {};
      for (const p of res.platforms || []) {
        initDraft[p.id] = p.active_account?.email || '';
      }
      setDraftSwitch(initDraft);
    } catch (e) {
      notify?.(`加载音视频算力台账失败: ${e.message}`, 'error');
    } finally {
      setLoading(false);
    }
  }, [notify]);

  useEffect(() => {
    if (expanded && !data) {
      loadData();
    }
  }, [expanded, data, loadData]);

  async function handlePlatformSwitch(platform) {
    const targetEmail = draftSwitch[platform.id] || platform.active_account?.email;
    if (!targetEmail) return;
    setSwitchingId(platform.id);
    try {
      const res = await apiFetch('/api/video-bases/platform/switch', {
        method: 'POST',
        body: JSON.stringify({ platform_id: platform.id, account: targetEmail }),
      });
      if (res.ok) {
        notify?.(`[${platform.name}] 已切换绑定账号 -> ${res.email}`, 'success');
        await loadData();
      }
    } catch (e) {
      notify?.(`切换平台账号失败: ${e.message}`, 'error');
    } finally {
      setSwitchingId('');
    }
  }

  async function handleSyncGmailsToMediaPool() {
    setSyncingPool(true);
    try {
      const res = await apiFetch('/api/pools/google-media/sync-from-emails', {
        method: 'POST',
        body: JSON.stringify({ clone_profiles: true }),
      });
      notify?.(
        `[google-media] 已从邮箱总库导入 Gmail: 共识别 ${res.total_gmails || 0} 个，新增槽位 ${res.added || 0}，已有 ${res.existing || 0}，复用 Google 会话 ${res.cloned_profiles || 0}`,
        'success'
      );
      await loadData();
    } catch (e) {
      notify?.(`导入音视频账号池失败: ${e.message}`, 'error');
    } finally {
      setSyncingPool(false);
    }
  }

  async function handleProbeAccount(slug, label) {
    if (!slug) return;
    setProbingSlug(slug);
    try {
      const start = await apiFetch('/api/video-bases/probe-accounts', {
        method: 'POST',
        body: JSON.stringify({ slugs: [slug] }),
      });
      const jid = start.job_id;
      notify?.(`正在实时检测 ${label} 的 Flow / Colab / Developer 连通性...`, 'info');
      for (let i = 0; i < 25; i += 1) {
        await new Promise((r) => setTimeout(r, 2500));
        const st = await apiFetch(`/api/video-bases/probe-accounts/${encodeURIComponent(jid)}`);
        if (st.status === 'done') {
          const p = st.result?.probed?.[slug] || {};
          notify?.(
            `${label} 探活结果: Flow=${p.flow_logged_in ? '直通' : '未登录'} · Colab=${p.colab_logged_in ? '直通' : '未登录'} · GDP=${p.gdp_logged_in ? '在线' : '未登录'}`,
            p.flow_logged_in || p.colab_logged_in ? 'success' : 'warning'
          );
          await loadData();
          return;
        }
        if (st.status === 'error') throw new Error(st.error || 'probe failed');
      }
    } catch (e) {
      notify?.(`账号探测失败: ${e.message}`, 'error');
    } finally {
      setProbingSlug('');
    }
  }

  async function triggerRemoteLogin(slot, email, platform) {
    if (!slot) {
      notify?.('缺少槽位名，无法发起自动登录', 'warning');
      return;
    }
    const key = `${platform}:${slot}`;
    setLaunchingLoginKey(key);
    try {
      const res = await apiFetch('/api/pools/remote-desktop/login-flow/start', {
        method: 'POST',
        body: JSON.stringify({
          pool: 'google-media',
          account: slot,
          email: email || '',
          platform,
          target: 'recovery',
        }),
      });
      if (onOpenRemoteDesktop) {
        onOpenRemoteDesktop({
          target: res?.target || 'recovery',
          session: res?.session || null,
          flow: res?.flow || null,
          pool: 'google-media',
          account: slot,
          platform,
        });
      }
      notify?.(`已发起 ${platform} 自动登录/验证: ${slot}`, 'success');
    } catch (e) {
      notify?.(`发起自动登录失败: ${e.message}`, 'error');
    } finally {
      setLaunchingLoginKey('');
    }
  }

  async function handleProbeNodes() {
    setProbingNodes(true);
    try {
      const res = await apiFetch('/api/video-bases/probe-nodes', { method: 'POST', body: '{}', timeoutMs: 45000 });
      if (res.ok) {
        notify?.('已完成 5 大视频与算力底座实时探活', 'success');
        await loadData();
      }
    } catch (e) {
      notify?.(`节点探活失败: ${e.message}`, 'error');
    } finally {
      setProbingNodes(false);
    }
  }

  async function handleSaveCustomInstance(e) {
    e.preventDefault();
    if (!instForm.name.trim()) return;
    setSavingInstance(true);
    try {
      const res = await apiFetch('/api/video-bases/free-instance/upsert', {
        method: 'POST',
        body: JSON.stringify({
          ...instForm,
          status_label: instForm.status === 'active' ? '已领生效' : '待解锁',
        }),
      });
      if (res.ok) {
        notify?.(`已录入免费云实例：${res.instance?.name}`, 'success');
        setShowAddInstance(false);
        setInstForm((p) => ({ ...p, name: '', endpoint_or_host: '', config_ref: '' }));
        await loadData();
      }
    } catch (err) {
      notify?.(`录入云实例失败: ${err.message}`, 'error');
    } finally {
      setSavingInstance(false);
    }
  }

  const visiblePlatforms = useMemo(() => {
    const list = data?.platforms || [];
    if (domainFilter === 'all') return list;
    return list.filter((p) => p.domain === domainFilter);
  }, [data, domainFilter]);

  const summary = data?.summary || {};
  const bases = data?.hardware_bases || [];
  const existingServers = data?.existing_servers || [];
  const nonTrialServers = data?.non_trial_free_servers || [];
  const claimedInstances = data?.claimed_free_instances || [];
  const excludedTrials = data?.excluded_trials || [];
  const xRecipes = data?.x_free_resources || [];

  return (
    <div className="rounded-xl border border-cyan-500/30 bg-[#0e1422] p-4 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-cyan-200">
            算力底座、已领免费实例与 X 方案台账（原视频底座运维视图已收敛至此）
          </h3>
          <p className="mt-0.5 text-xs text-slate-400">
            集中管理 49 槽非试用免费云服务器、$180/月赠金盘点、5 大 GPU 实测探活、平台切号与 X 转发方案存档
          </p>
        </div>
        <div className="flex items-center gap-2">
          {expanded && (
            <ActionBtn onClick={loadData} loading={loading}>
              <RefreshCw className="h-3.5 w-3.5" /> 刷新台账
            </ActionBtn>
          )}
          <ActionBtn variant={expanded ? 'default' : 'primary'} onClick={() => setExpanded((v) => !v)}>
            {expanded ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
            {expanded ? '收起算力与实例台账' : '展开算力、已领实例与 X 台账'}
          </ActionBtn>
        </div>
      </div>

      {expanded && (
        loading && !data ? (
          <div className="flex items-center gap-2 rounded-lg border border-slate-800 bg-[#090d16] p-4 text-xs text-slate-300">
            <RefreshCw className="h-4 w-4 animate-spin text-cyan-400" />
            <span>正在读取算力台账与非试用免费实例...</span>
          </div>
        ) : (
          <div className="space-y-5">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
              <KpiCard
                title="音视频与创作能力全池"
                value={`${summary.google_media_pool_count || summary.accounts_total || 0} 槽`}
                sub={`Flow 月池 ${(summary.monthly_flow_credit_non_trial || 0).toLocaleString()} · 作曲 ${(summary.monthly_music_credit_non_trial || 0).toLocaleString()} · 实通 Colab ${summary.colab_live_count || 0}`}
                icon={Sparkles}
                accent="cyan"
                onClick={() => setSubTab('platforms')}
              />
              <KpiCard
                title="非试用 · 永久免费云槽位"
                value={`${summary.non_trial_cloud_slots || 0} 账号槽`}
                sub={`Route64 ${summary.route64_active_count || 0}活跃 · Kaggle ${summary.kaggle_claimed_count || 0}号 · Colab ${summary.colab_live_count || 0}直通`}
                icon={Cloud}
                accent="emerald"
                onClick={() => setSubTab('servers')}
              />
              <KpiCard
                title="订阅月赠金（已踢除试用）"
                value={`$${summary.monthly_gcp_credit_non_trial_usd || 0} / 月`}
                sub="1×Ultra ($100) + 8×付费 Pro ($10) · 不含 $300/90d 与 Pro Trial"
                icon={Cpu}
                accent="indigo"
                onClick={() => setSubTab('servers')}
              />
              <KpiCard
                title="自有物理与常驻服务器"
                value={`${summary.existing_online_servers || 5} 在线`}
                sub="gpu-vm01 (2×3080) · win-omen (3070 Ti) · ThinkBook · leishen · tx-sg"
                icon={Server}
                accent="amber"
                onClick={() => setSubTab('servers')}
              />
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap gap-1.5">
                {SUB_TABS.map(({ id, label, icon: Icon }) => (
                  <button
                    key={id}
                    type="button"
                    onClick={() => setSubTab(id)}
                    className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium transition ${
                      subTab === id
                        ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-200'
                        : 'border-slate-800 bg-[#090d16] text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    <Icon className="h-3.5 w-3.5" />
                    {label}
                  </button>
                ))}
              </div>
              <ActionBtn variant="success" loading={syncingPool} onClick={handleSyncGmailsToMediaPool}>
                <Download className="h-3.5 w-3.5" /> 从 Google Gmail 导入音视频池
              </ActionBtn>
            </div>

            {subTab === 'servers' && (
              <div className="space-y-5">
                <div className="rounded-xl border border-emerald-500/30 bg-[#090d16] p-4 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h4 className="text-xs font-semibold text-emerald-200">
                      已领取免费服务器 / 隧道 / 算力实例台账（实例归底座 · 母号归 google-media 账号池）
                    </h4>
                    <ActionBtn variant="primary" onClick={() => setShowAddInstance((v) => !v)}>
                      {showAddInstance ? '收起录入框' : '+ 登记已领 VPS / 云实例'}
                    </ActionBtn>
                  </div>

                  {showAddInstance && (
                    <form onSubmit={handleSaveCustomInstance} className="grid grid-cols-1 gap-3 rounded-lg border border-slate-700 bg-[#0e1422] p-3 text-xs md:grid-cols-3">
                      <input
                        required
                        placeholder="实例名称 (如: Altare-SG-01)"
                        value={instForm.name}
                        onChange={(e) => setInstForm((p) => ({ ...p, name: e.target.value }))}
                        className="rounded-md border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-slate-100"
                      />
                      <input
                        placeholder="服务商 (Altare / GCP e2-micro / Route64)"
                        value={instForm.provider}
                        onChange={(e) => setInstForm((p) => ({ ...p, provider: e.target.value }))}
                        className="rounded-md border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-slate-100"
                      />
                      <input
                        placeholder="IP / SSH / 端点"
                        value={instForm.endpoint_or_host}
                        onChange={(e) => setInstForm((p) => ({ ...p, endpoint_or_host: e.target.value }))}
                        className="rounded-md border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-slate-100"
                      />
                      <input
                        placeholder="规格"
                        value={instForm.spec}
                        onChange={(e) => setInstForm((p) => ({ ...p, spec: e.target.value }))}
                        className="rounded-md border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-slate-100"
                      />
                      <input
                        placeholder="归属母 Gmail"
                        value={instForm.owner_email}
                        onChange={(e) => setInstForm((p) => ({ ...p, owner_email: e.target.value }))}
                        className="rounded-md border border-slate-700 bg-[#090d16] px-2.5 py-1.5 font-mono text-slate-100"
                      />
                      <div className="flex items-center gap-2">
                        <input
                          placeholder="备注 / SSH 别名"
                          value={instForm.config_ref}
                          onChange={(e) => setInstForm((p) => ({ ...p, config_ref: e.target.value }))}
                          className="min-w-0 flex-1 rounded-md border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-slate-100"
                        />
                        <ActionBtn type="submit" variant="success" loading={savingInstance}>保存</ActionBtn>
                      </div>
                    </form>
                  )}

                  <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                    {claimedInstances.map((ci) => {
                      const stTone = ci.status === 'active' ? 'ok' : ci.status === 'pending_gate' ? 'limited' : 'offline';
                      return (
                        <div key={ci.id} className="rounded-lg border border-slate-800 bg-[#0e1422] p-3 text-xs space-y-1.5">
                          <div className="flex flex-wrap items-start justify-between gap-2">
                            <div>
                              <span className="text-[11px] text-cyan-400">{ci.provider} · {ci.category}</span>
                              <h4 className="text-xs font-semibold text-slate-100">{ci.name}</h4>
                            </div>
                            <StatusBadge status={stTone} label={ci.status_label || ci.status} />
                          </div>
                          {ci.endpoint_or_host && <div className="text-[11px] font-mono text-emerald-300">{ci.endpoint_or_host}</div>}
                          <div className="text-[11px] text-slate-300">{ci.spec}</div>
                          <div className="text-[11px] text-cyan-200">母号: <span className="font-mono">{ci.owner_email || '-'}</span></div>
                          <div className="text-[11px] text-emerald-200/90">{ci.unlocked_now}</div>
                          {String(ci.id || '').startsWith('kaggle-') && ci.pool_slot && (
                            <div className="pt-1 flex flex-wrap items-center gap-1.5">
                              <ActionBtn
                                size="xs"
                                variant={ci.kaggle_banned ? 'danger' : (ci.status === 'active' || ci.kaggle_phone_verified ? 'success' : 'primary')}
                                loading={launchingLoginKey === `kaggle:${ci.pool_slot}`}
                                onClick={() => triggerRemoteLogin(ci.pool_slot, ci.owner_email, 'kaggle')}
                              >
                                <ExternalLink className="h-3 w-3" /> {ci.kaggle_banned ? '已封禁 · 复核/换号' : (ci.status === 'active' || ci.kaggle_phone_verified ? '已登录 · 打开/复核' : '登录 Kaggle')}
                              </ActionBtn>
                            </div>
                          )}
                          {ci.id === 'colab-live-group' && Array.isArray(ci.colab_accounts) && ci.colab_accounts.length > 0 && (
                            <div className="pt-1.5 flex flex-wrap items-center gap-1">
                              {ci.colab_accounts.map((ca) => (
                                <ActionBtn
                                  key={ca.slot}
                                  size="xs"
                                  variant="success"
                                  loading={launchingLoginKey === `colab:${ca.slot}`}
                                  onClick={() => triggerRemoteLogin(ca.slot, ca.email, 'colab')}
                                  title={`${ca.email} (${ca.tier})`}
                                >
                                  Colab: {ca.slot}
                                </ActionBtn>
                              ))}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                </div>

                <div className="rounded-xl border border-slate-800 bg-[#090d16] p-4 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h4 className="text-xs font-semibold text-slate-100">去除「免费试用」后 · 永久免费云资源盘点 & 5 大 GPU 底座</h4>
                    <ActionBtn variant="primary" loading={probingNodes} onClick={handleProbeNodes}>
                      <Activity className="h-3.5 w-3.5" /> 实测探测 5 大硬件底座
                    </ActionBtn>
                  </div>
                  <div className="overflow-x-auto rounded-lg border border-slate-800">
                    <table className="w-full text-left text-xs">
                      <thead className="border-b border-slate-800 bg-[#0b101b] text-slate-400">
                        <tr>
                          <th className="px-3 py-2">永久免费云资源</th>
                          <th className="px-3 py-2">类别</th>
                          <th className="px-3 py-2">单槽规格</th>
                          <th className="px-3 py-2">已领 / 总可用池</th>
                          <th className="px-3 py-2 text-right">入口</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-800/70">
                        {nonTrialServers.map((s) => (
                          <tr key={s.id}>
                            <td className="px-3 py-2 font-medium text-slate-100">{s.name}</td>
                            <td className="px-3 py-2 text-emerald-300">{s.kind}</td>
                            <td className="px-3 py-2 text-slate-300">{s.unit_spec}</td>
                            <td className="px-3 py-2 text-cyan-200">{s.capacity_summary}</td>
                            <td className="px-3 py-2 text-right">
                              <a href={s.url} target="_blank" rel="noreferrer" className="text-cyan-300 hover:underline">进入</a>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <div className="rounded-lg border border-amber-500/30 bg-amber-950/20 p-2.5 text-[11px] text-amber-100/85 space-y-1">
                    <div className="flex items-center gap-1.5 font-medium text-amber-200">
                      <ShieldAlert className="h-3.5 w-3.5" /> 已剔除以下限时试用权益：
                    </div>
                    <div className="grid grid-cols-1 gap-1 md:grid-cols-2">
                      {excludedTrials.map((ex) => (
                        <div key={ex.name}>• {ex.name} ({ex.value}) — {ex.reason}</div>
                      ))}
                    </div>
                  </div>
                </div>

                <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
                  {existingServers.map((es) => (
                    <div key={es.id} className="rounded-lg border border-slate-800 bg-[#090d16] p-3 text-xs space-y-1">
                      <div className="flex items-center justify-between">
                        <span className="font-semibold text-slate-100">{es.name}</span>
                        <StatusBadge status={es.status.includes('online') ? 'ok' : 'offline'} label={es.status} />
                      </div>
                      <div className="text-cyan-300">{es.spec}</div>
                      <div className="text-[11px] text-slate-500">{es.note}</div>
                    </div>
                  ))}
                  {bases.map((b) => {
                    const p = b.probe || {};
                    const st = p.status || b.default_status || 'standby';
                    return (
                      <div key={b.id} className="rounded-lg border border-slate-800 bg-[#090d16] p-3 text-xs space-y-1">
                        <div className="flex items-center justify-between">
                          <span className="font-semibold text-slate-100">{b.name}</span>
                          <StatusBadge status={st === 'running' || st === 'cloud_ready' ? 'ok' : 'limited'} label={st} />
                        </div>
                        <div className="text-slate-300">{b.gpu_spec}</div>
                        <div className="text-[11px] text-slate-400">{b.stack}</div>
                        {p.checked_at && <div className="font-mono text-[10px] text-emerald-300">探测: {fmtTime(p.checked_at)}</div>}
                      </div>
                    );
                  })}
                </div>
              </div>
            )}

            {subTab === 'platforms' && (
              <div className="space-y-3">
                <div className="flex flex-wrap gap-1.5">
                  {DOMAIN_FILTERS.map((df) => (
                    <button
                      key={df.id}
                      type="button"
                      onClick={() => setDomainFilter(df.id)}
                      className={`rounded-md border px-2.5 py-1 text-xs font-medium ${
                        domainFilter === df.id
                          ? 'border-cyan-500/50 bg-cyan-500/20 text-cyan-200'
                          : 'border-slate-800 bg-[#090d16] text-slate-400'
                      }`}
                    >
                      {df.label}
                    </button>
                  ))}
                </div>
                <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                  {visiblePlatforms.map((p) => {
                    const Icon = domainIcon(p.domain);
                    const act = p.active_account || {};
                    const selectedEmail = draftSwitch[p.id] ?? act.email ?? '';
                    return (
                      <div key={p.id} className="rounded-xl border border-slate-800 bg-[#090d16] p-4 space-y-2.5 text-xs">
                        <div className="flex items-start justify-between gap-2">
                          <div className="flex items-center gap-2">
                            <Icon className="h-4 w-4 text-cyan-300" />
                            <div>
                              <div className="text-[10px] text-indigo-300">{p.domain_label}</div>
                              <div className="font-semibold text-slate-100">{p.name}</div>
                            </div>
                          </div>
                          <ActionBtn onClick={() => handleProbeAccount(act.slug, act.email)} loading={probingSlug === act.slug} className="px-2 py-0.5 text-[10px]">
                            <Terminal className="h-3 w-3" /> 验活
                          </ActionBtn>
                        </div>
                        <div className="text-[11px] text-cyan-200">{p.aggregated_capacity}</div>
                        <div className="flex flex-wrap items-center gap-2">
                          <select
                            value={selectedEmail}
                            onChange={(e) => setDraftSwitch((prev) => ({ ...prev, [p.id]: e.target.value }))}
                            className="min-w-0 flex-1 rounded border border-slate-700 bg-[#0e1422] px-2 py-1 font-mono text-[11px] text-slate-100"
                          >
                            {(p.switch_options || data?.switch_options || []).map((opt) => (
                              <option key={opt.email} value={opt.email}>
                                {opt.email} [{opt.tier}]{opt.live ? ' ★' : ''}
                              </option>
                            ))}
                          </select>
                          <ActionBtn loading={switchingId === p.id} onClick={() => handlePlatformSwitch(p)}>
                            <ArrowRightLeft className="h-3 w-3" /> 切号
                          </ActionBtn>
                          <a href={p.url} target="_blank" rel="noreferrer" className="text-cyan-300 hover:underline">
                            <ExternalLink className="h-3.5 w-3.5" />
                          </a>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}

            {subTab === 'x-recipes' && (
              <div className="space-y-3">
                {xRecipes.map((r) => (
                  <div key={r.id} className="rounded-xl border border-slate-800 bg-[#090d16] p-4 space-y-2 text-xs">
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div>
                        <span className={`inline-block rounded-full border px-2 py-0.5 text-[10px] ${r.is_trial ? 'border-rose-500/40 bg-rose-500/15 text-rose-200' : 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200'}`}>
                          {r.tag}
                        </span>
                        <h4 className="mt-1 font-semibold text-slate-100">{r.title}</h4>
                        <div className="text-[11px] text-slate-400">来源：{r.authors}</div>
                      </div>
                      <a href={r.url} target="_blank" rel="noreferrer" className="text-cyan-300 hover:underline">访问入口</a>
                    </div>
                    <div className="text-[11px] text-slate-300">{r.specs}</div>
                    <ol className="list-decimal list-inside space-y-0.5 text-[11px] text-slate-400">
                      {(r.steps || []).map((st, idx) => <li key={idx}>{st}</li>)}
                    </ol>
                  </div>
                ))}
              </div>
            )}
          </div>
        )
      )}
    </div>
  );
}

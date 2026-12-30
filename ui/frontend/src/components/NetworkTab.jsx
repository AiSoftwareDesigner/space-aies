import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity, AlertTriangle, ArrowRightLeft, CheckCircle2, Copy, Download, Info, Loader2,
  Network, Play, Plug, Plus, Power, Radio, RefreshCw, RotateCw, Route, Settings2,
  Square, Terminal, Trash2, Zap,
} from 'lucide-react';
import { apiFetch, fmtTs } from '../api';
import { ActionBtn, DrawerModal, KpiCard, StatusBadge } from './UiPrimitives';

function fmtBytes(n) {
  const b = Number(n || 0);
  if (b <= 0) return '0 B';
  if (b < 1024) return `${b} B`;
  if (b < 1048576) return `${(b / 1024).toFixed(1)} KB`;
  if (b < 1073741824) return `${(b / 1048576).toFixed(1)} MB`;
  return `${(b / 1073741824).toFixed(2)} GB`;
}

function connModeBadge(mode) {
  switch (mode) {
    case 'self':
      return { status: 'working', label: '本机宿主' };
    case 'direct':
      return { status: 'active', label: 'P2P 直连' };
    case 'private_hop':
      return { status: 'active', label: '私网一跳直连' };
    case 'domestic_relay':
      return { status: 'active', label: '国内 TCP 专线' };
    case 'subnet_proxy':
      return { status: 'bound', label: '免装子网直达' };
    case 'unjoined_online':
      return { status: 'cooldown', label: '待下发入网' };
    case 'derp_cn':
      return { status: 'active', label: '国内 DERP' };
    case 'derp_foreign':
      return { status: 'cooldown', label: '跨境 DERP 中继' };
    case 'peer_relay':
      return { status: 'bound', label: '节点中继' };
    default:
      return { status: 'offline', label: '主机离线' };
  }
}

export default function NetworkTab({ isActive = true, onRefreshOverview, notify }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [netchecking, setNetchecking] = useState(false);
  const [error, setError] = useState('');
  const [viewSource, setViewSource] = useState('active'); // 'active' | 'tailscale'
  const [filterMode, setFilterMode] = useState('all'); // all | online | direct | relay
  const [pingMap, setPingMap] = useState({});
  const [pingingTarget, setPingingTarget] = useState('');
  const [pingingAll, setPingingAll] = useState(false);
  const [daemonBusy, setDaemonBusy] = useState('');

  // Plugin / provider configuration & installation drawer
  const [cfgModal, setCfgModal] = useState({ open: false, provider: null, form: {} });
  const [savingProvider, setSavingProvider] = useState('');
  const [installJob, setInstallJob] = useState(null);
  const [customModalOpen, setCustomModalOpen] = useState(false);
  const [customForm, setCustomForm] = useState({
    id: '',
    name: '',
    tagline: '',
    protocols: 'TCP Mesh, Domestic Relay',
    binary: '',
    install_cmd: '',
    china_relay_note: '',
  });
  const [creatingCustom, setCreatingCustom] = useState(false);
  const [deployModal, setDeployModal] = useState({ open: false, ssh_target: '', virtual_ip: '', host_label: '' });
  const [deployingPeer, setDeployingPeer] = useState(false);
  const [joinGuideOpen, setJoinGuideOpen] = useState(false);
  const [profileModal, setProfileModal] = useState({
    open: false,
    key: '',
    host_label: '',
    name: '',
    role: '',
    lan_hint: '',
    ssh_user: '',
    probe_port: '',
    note: '',
  });
  const [savingProfile, setSavingProfile] = useState(false);
  const jobPollRef = useRef(null);

  const loadNetwork = useCallback(async ({ netcheck = false, silent = false } = {}) => {
    if (netcheck) setNetchecking(true);
    else if (!silent) setLoading(true);
    try {
      const qs = netcheck ? '?netcheck=1&force=1' : '?force=1';
      const res = await apiFetch(`/api/network${qs}`, { timeoutMs: 25000 });
      setData(res);
      setError('');
      if (netcheck && notify) {
        notify('已完成 NAT 类型、可达性与中继延迟探测', 'success');
      }
    } catch (e) {
      setError(e.message || '加载网络拓扑失败');
      if (netcheck && notify) notify(`网络探测失败: ${e.message}`, 'error');
    } finally {
      setLoading(false);
      setNetchecking(false);
    }
  }, [notify]);

  useEffect(() => {
    if (isActive && !data && !loading) {
      loadNetwork();
    }
  }, [isActive, data, loading, loadNetwork]);

  useEffect(() => () => {
    if (jobPollRef.current) clearInterval(jobPollRef.current);
  }, []);

  const activeProviderId = data?.active_provider || 'tailscale';
  const providers = data?.providers || [];
  const activeProviderObj = providers.find((p) => p.id === activeProviderId) || providers[0];
  const tsTopo = data?.tailscale || {};
  const activeTopo = data?.active_topology || tsTopo;

  // Automatically focus the active scheme's topology & clear stale ping results when scheme changes
  useEffect(() => {
    setViewSource('active');
    setFilterMode('all');
    setPingMap({});
  }, [activeProviderId]);

  const currentTopo = viewSource === 'tailscale' ? tsTopo : activeTopo;
  const currentProviderForProbe = viewSource === 'tailscale' ? 'tailscale' : activeProviderId;
  const summary = currentTopo.summary || {};
  const nodes = currentTopo.nodes || [];
  const diagnosisList = currentTopo.diagnosis || [];
  const netcheck = tsTopo.netcheck || null;

  const filteredNodes = useMemo(() => {
    return nodes.filter((n) => {
      if (filterMode === 'online') return n.online;
      if (filterMode === 'direct') return n.is_self || n.conn_mode === 'direct' || n.conn_mode === 'private_hop' || n.conn_mode === 'subnet_proxy';
      if (filterMode === 'relay') return n.online && !n.is_self && (n.conn_mode.startsWith('derp') || n.conn_mode === 'domestic_relay');
      return true;
    });
  }, [nodes, filterMode]);

  async function probePeer(target, label = '', providerOverride = '') {
    if (!target) return;
    const prov = providerOverride || currentProviderForProbe;
    const key = `${prov}:${target}`;
    setPingingTarget(key);
    try {
      const res = await apiFetch('/api/network/ping', {
        method: 'POST',
        body: JSON.stringify({ target, count: 2, provider_id: prov }),
        timeoutMs: 18000,
      });
      setPingMap((prev) => ({ ...prev, [key]: res }));
      if (notify && label) {
        if (res.ok) {
          notify(
            `${label}: ${res.best_rtt_ms} ms (${res.best_via})`,
            res.foreign_routed ? 'warning' : 'success',
          );
        } else {
          notify(`${label} 探测不可达: ${res.error || 'timeout'}`, 'error');
        }
      }
    } catch (e) {
      setPingMap((prev) => ({ ...prev, [key]: { ok: false, error: e.message } }));
      if (notify && label) notify(`探测失败: ${e.message}`, 'error');
    } finally {
      setPingingTarget('');
    }
  }

  async function probeAllOnlinePeers() {
    const targets = nodes.filter((n) => n.online && !n.is_self && (n.probe_target || n.ipv4));
    if (!targets.length) return;
    setPingingAll(true);
    try {
      for (const peer of targets) {
        // eslint-disable-next-line no-await-in-loop
        await probePeer(peer.probe_target || peer.ipv4, '', currentProviderForProbe);
      }
      notify(`已完成 ${currentTopo.provider_name || activeProviderId} 下 ${targets.length} 个在线节点的实测测速`, 'success');
    } finally {
      setPingingAll(false);
    }
  }

  function openProviderConfig(p) {
    const initial = {};
    (p.config_schema || []).forEach((field) => {
      initial[field.key] = p.config?.[field.key] ?? field.default ?? '';
    });
    setCfgModal({ open: true, provider: p, form: initial });
  }

  async function activateProvider(provider, customCfg = null) {
    setSavingProvider(provider.id);
    try {
      const payload = {
        provider_id: provider.id,
        set_active: true,
        ...(customCfg ? { config: customCfg } : {}),
      };
      const res = await apiFetch('/api/network/provider/select', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      setData(res);
      setViewSource('active');
      setPingMap({});
      if (typeof onRefreshOverview === 'function') {
        onRefreshOverview({ force: true, silent: true });
      }
      notify(`已切换至「${provider.name}」，面板拓扑与侧边栏已同步刷新`, 'success');
      if (customCfg) setCfgModal({ open: false, provider: null, form: {} });
    } catch (e) {
      notify(`切换组网方式失败: ${e.message}`, 'error');
    } finally {
      setSavingProvider('');
    }
  }

  async function controlDaemon(provider, action) {
    setDaemonBusy(`${provider.id}:${action}`);
    try {
      const res = await apiFetch('/api/network/provider/daemon', {
        method: 'POST',
        body: JSON.stringify({ provider_id: provider.id, action }),
      });
      setData(res);
      if (typeof onRefreshOverview === 'function') {
        onRefreshOverview({ force: true, silent: true });
      }
      const actLabel = action === 'stop' ? '已停止' : action === 'restart' ? '已重启' : '已启动';
      notify(`${provider.name} 守护进程${actLabel}`, 'success');
    } catch (e) {
      notify(`服务控制失败: ${e.message}`, 'error');
    } finally {
      setDaemonBusy('');
    }
  }

  async function saveProviderConfigOnly(e) {
    e.preventDefault();
    const p = cfgModal.provider;
    if (!p) return;
    setSavingProvider(p.id);
    try {
      const res = await apiFetch('/api/network/provider/select', {
        method: 'POST',
        body: JSON.stringify({
          provider_id: p.id,
          set_active: p.active,
          config: cfgModal.form,
        }),
      });
      setData(res);
      if (typeof onRefreshOverview === 'function') {
        onRefreshOverview({ force: true, silent: true });
      }
      const refreshed = (res.providers || []).find((x) => x.id === p.id) || p;
      setCfgModal((prev) => ({ ...prev, provider: refreshed }));
      notify(`已保存 ${p.name} 配置并同步守护进程/清单`, 'success');
    } catch (err) {
      notify(`保存失败: ${err.message}`, 'error');
    } finally {
      setSavingProvider('');
    }
  }

  async function installPlugin(provider, cfgOverride = null) {
    try {
      const res = await apiFetch('/api/network/plugins/install', {
        method: 'POST',
        body: JSON.stringify({
          provider_id: provider.id,
          config: cfgOverride || provider.config || {},
        }),
      });
      setInstallJob(res);
      if (jobPollRef.current) clearInterval(jobPollRef.current);
      jobPollRef.current = setInterval(async () => {
        try {
          const st = await apiFetch(`/api/network/plugins/jobs/${encodeURIComponent(res.job_id)}`);
          setInstallJob(st);
          if (st.state === 'succeeded' || st.state === 'failed') {
            clearInterval(jobPollRef.current);
            jobPollRef.current = null;
            if (st.state === 'succeeded') {
              notify(`插件 ${provider.name} 安装并启动就绪`, 'success');
              loadNetwork({ silent: true });
            } else {
              notify(`插件安装异常: ${st.error || '请查看日志'}`, 'error');
            }
          }
        } catch {
          clearInterval(jobPollRef.current);
          jobPollRef.current = null;
        }
      }, 1200);
    } catch (e) {
      notify(`启动插件安装失败: ${e.message}`, 'error');
    }
  }

  async function removePlugin(provider) {
    if (provider.builtin) return;
    // eslint-disable-next-line no-alert
    if (!window.confirm(`确认卸载组网插件「${provider.name}」并停止其关联服务？`)) return;
    setSavingProvider(provider.id);
    try {
      await apiFetch(`/api/network/plugins/${encodeURIComponent(provider.id)}`, { method: 'DELETE' });
      notify(`已卸载组网插件: ${provider.name}`, 'success');
      await loadNetwork({ silent: true });
      if (typeof onRefreshOverview === 'function') {
        onRefreshOverview({ force: true, silent: true });
      }
    } catch (e) {
      notify(`卸载失败: ${e.message}`, 'error');
    } finally {
      setSavingProvider('');
    }
  }

  async function handleRegisterCustomPlugin(e) {
    e.preventDefault();
    if (!customForm.id.trim() || !customForm.name.trim()) {
      notify('请填写插件 ID 与显示名称', 'error');
      return;
    }
    setCreatingCustom(true);
    try {
      await apiFetch('/api/network/plugins/register', {
        method: 'POST',
        body: JSON.stringify(customForm),
      });
      notify(`已注册并安装自定义组网插件: ${customForm.name}`, 'success');
      setCustomModalOpen(false);
      setCustomForm({
        id: '',
        name: '',
        tagline: '',
        protocols: 'TCP Mesh, Domestic Relay',
        binary: '',
        install_cmd: '',
        china_relay_note: '',
      });
      loadNetwork({ silent: true });
    } catch (err) {
      notify(`注册插件失败: ${err.message}`, 'error');
    } finally {
      setCreatingCustom(false);
    }
  }

  function copyText(txt, tip = '已复制到剪贴板') {
    navigator.clipboard?.writeText(String(txt || '')).then(() => {
      if (notify) notify(tip, 'success');
    }).catch(() => {});
  }

  async function submitPeerDeploy(e) {
    if (e && e.preventDefault) e.preventDefault();
    const target = deployModal.ssh_target.trim();
    if (!target) {
      notify('请输入 SSH 目标（如 ubuntu@192.168.1.50）', 'error');
      return;
    }
    setDeployingPeer(true);
    try {
      const res = await apiFetch('/api/network/easytier/deploy-peer', {
        method: 'POST',
        body: JSON.stringify({ ssh_target: target, virtual_ip: deployModal.virtual_ip.trim() }),
      });
      setDeployModal({ open: false, ssh_target: '', virtual_ip: '', host_label: '' });
      setInstallJob(res);
      if (jobPollRef.current) clearInterval(jobPollRef.current);
      jobPollRef.current = setInterval(async () => {
        try {
          const st = await apiFetch(`/api/network/plugins/jobs/${encodeURIComponent(res.job_id)}`);
          setInstallJob(st);
          if (st.state === 'succeeded' || st.state === 'failed') {
            clearInterval(jobPollRef.current);
            jobPollRef.current = null;
            if (st.state === 'succeeded') {
              notify(`远程主机 ${target} 已成功安装并加入 EasyTier 网络`, 'success');
              loadNetwork({ silent: true });
            } else {
              notify(`远程下发失败: ${st.error || '请查看日志'}`, 'error');
            }
          }
        } catch {
          clearInterval(jobPollRef.current);
          jobPollRef.current = null;
        }
      }, 1200);
    } catch (err) {
      notify(`启动远程下发失败: ${err.message}`, 'error');
    } finally {
      setDeployingPeer(false);
    }
  }

  function openProfileEditor(node) {
    const key = node.profile_key || (node.ipv4 && !String(node.ipv4).startsWith('待') ? node.ipv4 : node.hostname);
    setProfileModal({
      open: true,
      key: String(key || ''),
      host_label: node.display_name || node.hostname || key,
      name: node.display_name || '',
      role: node.role || '',
      lan_hint: node.lan_hint || '',
      ssh_user: node.ssh_user || '',
      probe_port: String(node.probe_port || (node.is_self ? '8090' : '22')),
      note: node.note || '',
    });
  }

  async function submitPeerProfile(e, resetProfile = false) {
    if (e && e.preventDefault) e.preventDefault();
    if (!profileModal.key) return;
    setSavingProfile(true);
    try {
      const payload = resetProfile
        ? { key: profileModal.key, delete: true }
        : {
            key: profileModal.key,
            name: profileModal.name.trim(),
            role: profileModal.role.trim(),
            lan_hint: profileModal.lan_hint.trim(),
            ssh_user: profileModal.ssh_user.trim(),
            probe_port: profileModal.probe_port.trim(),
            note: profileModal.note.trim(),
          };
      const res = await apiFetch('/api/network/peers/profile', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      setData(res);
      setProfileModal((prev) => ({ ...prev, open: false }));
      notify(resetProfile ? '已恢复该节点的自动识别元数据' : `已保存节点「${profileModal.name || profileModal.key}」备注信息`, 'success');
    } catch (err) {
      notify(`保存节点备注失败: ${err.message}`, 'error');
    } finally {
      setSavingProfile(false);
    }
  }

  if (!data && loading) {
    return (
      <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-5 text-xs text-slate-300">
        <div className="flex items-center gap-2">
          <Loader2 className="h-4 w-4 animate-spin text-cyan-400" />
          <span>正在读取当前激活组网方案实时拓扑与插件运行状态...</span>
        </div>
      </div>
    );
  }

  const activeSum = activeTopo.summary || {};
  const hasForeignRelay = (activeSum.foreign_relay_peers || 0) > 0;
  const domesticCount = activeSum.domestic_relay_peers || 0;
  const directCount = activeSum.direct_peers || 0;
  const allOkDiagnosis = diagnosisList.length > 0 && diagnosisList.every((d) => d.severity !== 'warning');

  return (
    <div className="space-y-6">
      {/* Top KPI Cards — 100% bound to the currently selected active_topology */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <KpiCard
          title={`${activeTopo.provider_name || '当前组网'} 在线 / 节点数`}
          value={`${activeSum.online_nodes ?? 0} / ${activeSum.total_nodes ?? 0}`}
          sub={`${activeTopo.network_label || '-'} · 离线 ${activeSum.offline_peers ?? 0}`}
          icon={Network}
          accent="cyan"
        />
        <KpiCard
          title={activeProviderId === 'easytier' ? '国内 TCP 链路分布' : '直连 vs 中继分布'}
          value={
            hasForeignRelay
              ? `${directCount} 直连 · ${activeSum.foreign_relay_peers} 跨境中继`
              : `${directCount} 直连 · ${domesticCount} 国内专线`
          }
          sub={
            hasForeignRelay
              ? `${activeSum.foreign_relay_peers} 台正绕行海外 DERP (tok/hkg/sin)`
              : '0 台绕行国外 · 全部流量锁定国内低延迟通道'
          }
          icon={Route}
          accent={hasForeignRelay ? 'amber' : 'emerald'}
        />
        <KpiCard
          title="当前激活组网方案"
          value={activeProviderObj?.short_label || activeProviderObj?.name?.split('（')[0] || activeProviderId}
          sub={`状态: ${activeTopo.running ? '守护进程运行中' : '待启动'} · 本机 ${activeTopo.self_virtual_ip || '-'}`}
          icon={Plug}
          accent={activeTopo.running ? 'emerald' : 'amber'}
        />
        <KpiCard
          title={activeProviderId === 'tailscale' ? '宿主 NAT 与最近 DERP' : '当前传输锚点与 NAT 状态'}
          value={activeTopo.transport_headline || '待探测'}
          sub={activeTopo.transport_sub || '-'}
          icon={Activity}
          accent="indigo"
        />
      </div>

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-950/30 p-3.5 text-xs text-rose-200">
          读取网络状态异常: {error}
        </div>
      )}

      {/* Dynamic Diagnosis & Route Prescription Banner for Current Active Scheme */}
      {diagnosisList.length > 0 && (
        <div
          className={`rounded-xl border p-4 space-y-3 ${
            allOkDiagnosis
              ? 'border-emerald-500/35 bg-gradient-to-r from-emerald-950/30 via-[#0e1924] to-[#0e1422]'
              : 'border-amber-500/35 bg-gradient-to-r from-amber-950/35 via-[#101726] to-[#0e1422]'
          }`}
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              {allOkDiagnosis ? (
                <CheckCircle2 className="h-4 w-4 text-emerald-400 shrink-0" />
              ) : (
                <AlertTriangle className="h-4 w-4 text-amber-400 shrink-0" />
              )}
              <h2 className={`text-sm font-semibold ${allOkDiagnosis ? 'text-emerald-100' : 'text-amber-100'}`}>
                {allOkDiagnosis
                  ? `${currentTopo.provider_name} 实时链路状态与 NAT 穿透解析`
                  : `${currentTopo.provider_name} 跨境绕行与打洞受限诊断`}
              </h2>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {activeProviderId === 'easytier' && (
                <ActionBtn
                  variant="default"
                  onClick={() => setDeployModal({ open: true, ssh_target: '', virtual_ip: '', host_label: '远程 Linux 主机' })}
                  title="通过 SSH 向集群其他 Linux 主机免 root 一键推送并启动 EasyTier 服务"
                >
                  <Download className="h-3.5 w-3.5" />
                  SSH 远程下发新主机
                </ActionBtn>
              )}
              <ActionBtn
                variant="default"
                onClick={() => setJoinGuideOpen(true)}
                title="查看跨平台子节点单行入网命令与本地浏览器 :8090 加速脚本"
              >
                <Terminal className="h-3.5 w-3.5" />
                子节点一键接入指南
              </ActionBtn>
              {currentTopo.join_command && (
                <ActionBtn
                  variant="default"
                  onClick={() => copyText(currentTopo.join_command, `已复制 ${currentTopo.provider_name} 客户端一键入网命令`)}
                  title="复制其他主机加入当前组网的命令"
                >
                  <Copy className="h-3.5 w-3.5" />
                  复制入网命令
                </ActionBtn>
              )}
              <ActionBtn
                variant="primary"
                loading={netchecking}
                onClick={() => loadNetwork({ netcheck: true })}
              >
                <Radio className="h-3.5 w-3.5" />
                运行 NAT 与链路深度探测
              </ActionBtn>
              <ActionBtn
                variant="success"
                loading={pingingAll}
                onClick={probeAllOnlinePeers}
              >
                <Zap className="h-3.5 w-3.5" />
                一键测速当前方案全部主机
              </ActionBtn>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
            {diagnosisList.map((d) => {
              const isOk = d.severity === 'ok';
              const isWarn = d.severity === 'warning';
              return (
                <div
                  key={d.code}
                  className="rounded-lg border border-slate-800/90 bg-[#090d16]/85 p-3.5 text-xs space-y-1.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-slate-100 flex items-center gap-1.5">
                      {isOk && <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400 shrink-0" />}
                      {isWarn && <AlertTriangle className="h-3.5 w-3.5 text-amber-400 shrink-0" />}
                      {!isOk && !isWarn && <Info className="h-3.5 w-3.5 text-cyan-400 shrink-0" />}
                      <span>{d.title}</span>
                    </span>
                    <span
                      className={`rounded border px-1.5 py-0.5 font-mono text-[10px] shrink-0 ${
                        isOk
                          ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
                          : isWarn
                          ? 'border-amber-500/30 bg-amber-500/10 text-amber-300'
                          : 'border-cyan-500/30 bg-cyan-500/10 text-cyan-300'
                      }`}
                    >
                      {d.code}
                    </span>
                  </div>
                  <p className="leading-relaxed text-slate-300">{d.detail}</p>
                  <p className="leading-relaxed text-cyan-300/95">
                    <span className="font-semibold text-cyan-200">说明与建议：</span>
                    {d.fix}
                  </p>
                </div>
              );
            })}
          </div>

          {viewSource === 'tailscale' && netcheck && Array.isArray(netcheck.derp_latencies) && netcheck.derp_latencies.length > 0 && (
            <div className="rounded-lg border border-slate-800 bg-[#080c14] p-3 text-xs">
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-slate-300">
                <span className="font-medium">
                  实测宿主出口: <code className="text-cyan-300">{netcheck.global_v4 || '-'}</code>
                  {netcheck.global_v6 ? <> · IPv6 <code className="text-emerald-300">{netcheck.global_v6}</code></> : null}
                  {' '}· 端口映射: <code className="text-amber-300">{netcheck.port_mapping || '无'}</code>
                </span>
                <span className="text-[11px] text-slate-500">探测时间: {fmtTs(netcheck.checked_at)}</span>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {netcheck.derp_latencies.map((item) => (
                  <span
                    key={item.code || item.region}
                    className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 font-mono text-[11px] ${
                      item.foreign
                        ? 'border-amber-500/25 bg-amber-500/10 text-amber-200'
                        : 'border-emerald-500/35 bg-emerald-500/15 text-emerald-200'
                    }`}
                  >
                    <span>{(item.code || item.region).toUpperCase()}</span>
                    <span className="text-slate-400">{item.name}</span>
                    <span className="font-semibold">{item.ms}ms</span>
                  </span>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {/* Section 1: Dynamic Active Mesh Hosts Matrix */}
      <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2.5">
              <h2 className="text-sm font-semibold text-slate-100">
                {currentTopo.provider_name || activeProviderId} 组网主机矩阵（共 {nodes.length} 个节点）
              </h2>
              {activeProviderId !== 'tailscale' && (
                <div className="inline-flex rounded-lg border border-slate-700/80 bg-[#080c14] p-0.5 text-[11px]">
                  <button
                    type="button"
                    onClick={() => setViewSource('active')}
                    className={`rounded-md px-2.5 py-0.5 transition ${
                      viewSource === 'active'
                        ? 'bg-emerald-500/20 font-semibold text-emerald-200'
                        : 'text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    当前激活: {activeTopo.provider_name} ({(activeTopo.nodes || []).length})
                  </button>
                  <button
                    type="button"
                    onClick={() => setViewSource('tailscale')}
                    className={`rounded-md px-2.5 py-0.5 transition ${
                      viewSource === 'tailscale'
                        ? 'bg-amber-500/20 font-semibold text-amber-200'
                        : 'text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    对比查看 Tailscale 备用底座 ({(tsTopo.nodes || []).length})
                  </button>
                </div>
              )}
            </div>
            <p className="mt-0.5 text-xs text-slate-400">
              {currentTopo.network_label || '实时展示当前激活组网方案下的全部虚拟网节点、子网路由主机、NAT 类型与真实端到端延迟'}
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="inline-flex rounded-lg border border-slate-800 bg-[#090d16] p-0.5 text-xs">
              {[
                { id: 'all', label: `全部 (${nodes.length})` },
                { id: 'online', label: `在线 (${summary.online_nodes ?? 0})` },
                { id: 'direct', label: `直连/子网 (${1 + (summary.direct_peers ?? 0)})` },
                { id: 'relay', label: `中转/中继 (${(summary.domestic_relay_peers ?? 0) + (summary.derp_relay_peers ?? 0)})` },
              ].map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => setFilterMode(tab.id)}
                  className={`rounded-md px-2.5 py-1 text-xs transition ${
                    filterMode === tab.id
                      ? 'bg-cyan-500/20 font-medium text-cyan-200'
                      : 'text-slate-400 hover:text-slate-200'
                  }`}
                >
                  {tab.label}
                </button>
              ))}
            </div>
            <ActionBtn loading={loading} onClick={() => loadNetwork()}>
              <RefreshCw className="h-3.5 w-3.5" />
              刷新拓扑
            </ActionBtn>
          </div>
        </div>

        <div className="overflow-x-auto rounded-xl border border-slate-800/90">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 bg-[#090d16] text-slate-400">
              <tr>
                <th className="px-3.5 py-2.5 font-medium">主机 / 角色</th>
                <th className="px-3.5 py-2.5 font-medium">虚拟组网 IP / 局域网 IP</th>
                <th className="px-3.5 py-2.5 font-medium">在线状态</th>
                <th className="px-3.5 py-2.5 font-medium">当前链路模式</th>
                <th className="px-3.5 py-2.5 font-medium">协议 / NAT / 路由详情</th>
                <th className="px-3.5 py-2.5 font-medium">累计流量 (TX / RX)</th>
                <th className="px-3.5 py-2.5 font-medium">实测延迟</th>
                <th className="px-3.5 py-2.5 text-right font-medium">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70 bg-[#0b101b]/60">
              {filteredNodes.length === 0 ? (
                <tr>
                  <td colSpan={8} className="px-4 py-8 text-center text-xs text-slate-400">
                    当前筛选条件下暂无节点记录
                  </td>
                </tr>
              ) : (
                filteredNodes.map((n) => {
                  const badge = connModeBadge(n.conn_mode);
                  const pTarget = n.probe_target || n.ipv4;
                  const pKey = `${currentProviderForProbe}:${pTarget}`;
                  const pingRes = pingMap[pKey];
                  return (
                    <tr key={n.id} className="hover:bg-slate-800/30 transition-colors">
                      <td className="px-3.5 py-3">
                        <div className="flex items-center gap-2">
                          <span className="font-semibold text-slate-100">{n.display_name}</span>
                          {n.os && (
                            <span className="rounded border border-slate-700/80 bg-slate-800/80 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                              {n.os}
                            </span>
                          )}
                        </div>
                        <div className="mt-0.5 text-[11px] text-cyan-300/85">{n.role}</div>
                        {n.note && <div className="mt-0.5 text-[11px] text-slate-500">{n.note}</div>}
                      </td>

                      <td className="px-3.5 py-3 font-mono tabular-nums">
                        <div className="flex items-center gap-1.5 text-slate-100">
                          <span>{n.ipv4 || '-'}</span>
                          {n.ipv4 && n.ipv4 !== '-' && (
                            <button
                              type="button"
                              onClick={() => copyText(n.ipv4, `已复制 ${n.ipv4}`)}
                              className="rounded p-0.5 text-slate-500 hover:bg-slate-800 hover:text-cyan-300"
                              title="复制 IP"
                            >
                              <Copy className="h-3 w-3" />
                            </button>
                          )}
                        </div>
                        {n.lan_hint && n.lan_hint !== n.ipv4 && (
                          <div className="mt-0.5 text-[11px] text-emerald-300/85">
                            物理/LAN: {n.lan_hint}
                          </div>
                        )}
                      </td>

                      <td className="px-3.5 py-3">
                        <StatusBadge
                          status={n.online ? 'active' : 'offline'}
                          label={n.is_self ? '本机运行中' : n.online ? '在线' : '离线'}
                        />
                      </td>

                      <td className="px-3.5 py-3">
                        <StatusBadge status={badge.status} label={badge.label} />
                        <div className="mt-1 text-[11px] text-slate-400">{n.conn_label}</div>
                      </td>

                      <td className="px-3.5 py-3 font-mono text-[11px]">
                        <div className={n.relay_foreign ? 'text-amber-300' : 'text-emerald-300'}>
                          {n.endpoint_summary || (n.relay_city ? `DERP: ${n.relay_city}` : '-')}
                        </div>
                        {n.endpoint_detail && (
                          <div className="mt-0.5 truncate max-w-[230px] text-slate-400" title={n.endpoint_detail}>
                            {n.endpoint_detail}
                          </div>
                        )}
                      </td>

                      <td className="px-3.5 py-3 font-mono text-[11px] text-slate-300 tabular-nums">
                        <div>↑ {fmtBytes(n.tx_bytes)}</div>
                        <div className="text-slate-400">↓ {fmtBytes(n.rx_bytes)}</div>
                      </td>

                      <td className="px-3.5 py-3 font-mono text-xs tabular-nums">
                        {pingRes ? (
                          pingRes.ok ? (
                            <div>
                              <span className={pingRes.foreign_routed ? 'font-semibold text-amber-300' : 'font-semibold text-emerald-300'}>
                                {pingRes.best_rtt_ms} ms
                              </span>
                              <div className="text-[10px] text-slate-400">{pingRes.best_via}</div>
                            </div>
                          ) : (
                            <span className="text-rose-300" title={pingRes.error}>超时/受限</span>
                          )
                        ) : n.live_rtt_ms != null ? (
                          <div>
                            <span className="font-semibold text-emerald-300">{n.live_rtt_ms} ms</span>
                            <div className="text-[10px] text-slate-400">实时心跳 RTT</div>
                          </div>
                        ) : (
                          <span className="text-slate-500">-</span>
                        )}
                      </td>

                      <td className="px-3.5 py-3 text-right">
                        <div className="inline-flex flex-wrap items-center justify-end gap-1.5">
                          {!n.is_self && pTarget ? (
                            <>
                              <ActionBtn
                                variant="primary"
                                loading={pingingTarget === pKey}
                                disabled={!n.online}
                                onClick={() => probePeer(pTarget, n.display_name, currentProviderForProbe)}
                                title={`通过 ${currentTopo.provider_name} 数据面实测端到端延迟 (${pTarget})`}
                              >
                                <Zap className="h-3 w-3" />
                                实测链路
                              </ActionBtn>
                              {n.lan_hint && viewSource === 'tailscale' && (
                                <ActionBtn
                                  variant="default"
                                  loading={pingingTarget === `icmp:${n.lan_hint}`}
                                  onClick={() => probePeer(n.lan_hint, `${n.display_name} (物理IP)`, 'icmp')}
                                  title={`测试本机是否在同一物理局域网直达 ${n.lan_hint}`}
                                >
                                  测物理IP
                                </ActionBtn>
                              )}
                            </>
                          ) : !n.is_self && n.deploy_ssh_target ? (
                            <ActionBtn
                              variant={n.ts_online ? 'success' : 'default'}
                              onClick={() => setDeployModal({
                                open: true,
                                ssh_target: n.deploy_ssh_target,
                                virtual_ip: '',
                                host_label: n.display_name,
                              })}
                              title={n.ts_online ? `经 SSH (${n.deploy_ssh_target}) 一键安装并拉起 EasyTier` : '主机开机在线后可一键远程下发'}
                            >
                              <Download className="h-3 w-3" />
                              一键下发入网
                            </ActionBtn>
                          ) : (
                            <span className="text-[11px] text-slate-500 mr-1">当前控制面</span>
                          )}
                          {!n.is_anchor && (
                            <ActionBtn
                              variant="default"
                              onClick={() => openProfileEditor(n)}
                              title="编辑该主机的显示别名、角色说明、局域网物理 IP 与默认 SSH 用户"
                            >
                              <Settings2 className="h-3 w-3" />
                              备注
                            </ActionBtn>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Section 2: Pluggable Networking Modes & Plugin Marketplace */}
      <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-sm font-semibold text-slate-100">
              组网方式切换与插件中心（切换后上方拓扑、指标卡与左侧栏实时联动）
            </h2>
            <p className="text-xs text-slate-400">
              内置 Tailscale，并支持插件化安装与一键切换 EasyTier（国内 TCP 免 root 守护进程）、国内自建 DERP、ZeroTier、WireGuard/FRP 及自定义驱动
            </p>
          </div>
          <ActionBtn variant="primary" onClick={() => setCustomModalOpen(true)}>
            <Plus className="h-3.5 w-3.5" />
            注册自定义组网插件
          </ActionBtn>
        </div>

        {installJob && (
          <div className="rounded-xl border border-cyan-500/35 bg-[#080c14] p-3.5 text-xs space-y-2">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 font-semibold text-cyan-200">
                {installJob.state === 'running' ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin text-cyan-400" />
                ) : (
                  <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" />
                )}
                <span>
                  插件安装任务 `{installJob.provider_id}` — 状态: {installJob.state.toUpperCase()}
                </span>
              </div>
              {installJob.state !== 'running' && (
                <button
                  type="button"
                  onClick={() => setInstallJob(null)}
                  className="text-[11px] text-slate-400 hover:text-slate-200"
                >
                  关闭日志
                </button>
              )}
            </div>
            <pre className="max-h-40 overflow-auto rounded-lg border border-slate-800 bg-black/50 p-2.5 font-mono text-[11px] text-slate-300">
              {(installJob.logs || []).join('\n')}
            </pre>
          </div>
        )}

        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          {providers.map((p) => {
            const isSelected = p.id === activeProviderId;
            return (
              <div
                key={p.id}
                className={`flex flex-col justify-between rounded-xl border p-4 transition ${
                  isSelected
                    ? 'border-cyan-500/55 bg-gradient-to-b from-cyan-950/25 to-[#0b101b] shadow-[0_0_20px_rgba(34,211,238,0.08)]'
                    : 'border-slate-800 bg-[#0a0f1a] hover:border-slate-700'
                }`}
              >
                <div className="space-y-2.5">
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <h3 className="text-sm font-semibold text-slate-100">{p.name}</h3>
                        {isSelected && <StatusBadge status="active" label="当前激活方案" />}
                        {p.running && <StatusBadge status="working" label="守护进程运行中" />}
                        {!isSelected && p.installed && !p.running && <StatusBadge status="bound" label="插件已安装" />}
                        {!p.installed && <StatusBadge status="inactive" label="未安装插件" />}
                        {p.supports_tcp_punch && (
                          <span className="rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[10px] font-medium text-emerald-300">
                            国内 TCP / 零出国
                          </span>
                        )}
                      </div>
                      <p className="mt-1 text-xs text-slate-300">{p.tagline}</p>
                    </div>
                  </div>

                  <div className="flex flex-wrap gap-1.5">
                    {(p.protocols || []).map((proto) => (
                      <span
                        key={proto}
                        className="rounded border border-slate-700/80 bg-slate-800/70 px-2 py-0.5 font-mono text-[10px] text-cyan-200/90"
                      >
                        {proto}
                      </span>
                    ))}
                    {p.binary_path && (
                      <span className="rounded border border-emerald-500/25 bg-emerald-500/10 px-2 py-0.5 font-mono text-[10px] text-emerald-300">
                        bin: {p.binary_path}
                      </span>
                    )}
                  </div>

                  <p className="rounded-lg border border-slate-800/90 bg-[#070b12] p-2.5 text-[11px] leading-relaxed text-slate-400">
                    {p.china_relay_note}
                  </p>
                </div>

                <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/80 pt-3">
                  <div className="text-[11px] text-slate-500">
                    {p.builtin ? '系统内置驱动' : p.installed ? `插件目录: state/network_plugins/${p.id}` : '支持免侵入插件化安装'}
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    {!p.installed ? (
                      <ActionBtn
                        variant="primary"
                        loading={installJob?.provider_id === p.id && installJob?.state === 'running'}
                        onClick={() => installPlugin(p)}
                      >
                        <Download className="h-3.5 w-3.5" />
                        一键安装插件
                      </ActionBtn>
                    ) : (
                      <>
                        {!isSelected && (
                          <ActionBtn
                            variant="success"
                            loading={savingProvider === p.id}
                            onClick={() => activateProvider(p)}
                          >
                            <ArrowRightLeft className="h-3.5 w-3.5" />
                            设为当前组网
                          </ActionBtn>
                        )}
                        {p.id === 'easytier' && (
                          p.running ? (
                            <ActionBtn
                              variant="default"
                              loading={daemonBusy === `${p.id}:restart`}
                              onClick={() => controlDaemon(p, 'restart')}
                              title="重读配置并重启 easytier-mesh 用户态服务"
                            >
                              <RotateCw className="h-3.5 w-3.5" />
                              重启服务
                            </ActionBtn>
                          ) : (
                            <ActionBtn
                              variant="primary"
                              loading={daemonBusy === `${p.id}:start`}
                              onClick={() => controlDaemon(p, 'start')}
                            >
                              <Play className="h-3.5 w-3.5" />
                              启动服务
                            </ActionBtn>
                          )
                        )}
                      </>
                    )}

                    <ActionBtn variant="default" onClick={() => openProviderConfig(p)}>
                      <Settings2 className="h-3.5 w-3.5" />
                      配置与清单
                    </ActionBtn>

                    {!p.builtin && p.installed && (
                      <ActionBtn
                        variant="danger"
                        loading={savingProvider === p.id}
                        onClick={() => removePlugin(p)}
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </ActionBtn>
                    )}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {/* Drawer: Configure Provider & View Generated Config Artifacts */}
      <DrawerModal
        open={cfgModal.open}
        title={cfgModal.provider ? `组网配置与插件产物 · ${cfgModal.provider.name}` : '组网配置'}
        subtitle={cfgModal.provider?.tagline || ''}
        onClose={() => setCfgModal({ open: false, provider: null, form: {} })}
      >
        {cfgModal.provider && (
          <div className="space-y-5 text-xs">
            <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-3.5 text-slate-300 leading-relaxed">
              <div className="font-semibold text-cyan-200 mb-1">部署与直连说明</div>
              {cfgModal.provider.install_guide}
            </div>

            <form onSubmit={saveProviderConfigOnly} className="space-y-3.5 rounded-xl border border-slate-800 bg-[#0e1422] p-4">
              <div className="font-semibold text-slate-100">参数配置</div>
              {(cfgModal.provider.config_schema || []).map((field) => (
                <div key={field.key} className="space-y-1">
                  <label className="block text-[11px] font-medium text-slate-300">{field.label}</label>
                  {field.type === 'boolean' ? (
                    <label className="inline-flex items-center gap-2 text-slate-200">
                      <input
                        type="checkbox"
                        checked={Boolean(cfgModal.form[field.key])}
                        onChange={(e) => setCfgModal((prev) => ({
                          ...prev,
                          form: { ...prev.form, [field.key]: e.target.checked },
                        }))}
                        className="rounded border-slate-700 bg-slate-900"
                      />
                      <span>启用</span>
                    </label>
                  ) : (
                    <input
                      type="text"
                      value={String(cfgModal.form[field.key] ?? '')}
                      placeholder={field.placeholder || ''}
                      onChange={(e) => setCfgModal((prev) => ({
                        ...prev,
                        form: { ...prev.form, [field.key]: e.target.value },
                      }))}
                      className="w-full rounded-lg border border-slate-700 bg-[#080c14] px-3 py-1.5 font-mono text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
                    />
                  )}
                </div>
              ))}

              <div className="flex flex-wrap items-center gap-2 pt-2">
                <ActionBtn
                  type="submit"
                  variant="primary"
                  loading={savingProvider === cfgModal.provider.id}
                >
                  保存配置并同步服务
                </ActionBtn>
                <ActionBtn
                  variant="success"
                  loading={savingProvider === cfgModal.provider.id}
                  onClick={() => activateProvider(cfgModal.provider, cfgModal.form)}
                >
                  保存并设为当前激活组网
                </ActionBtn>
                {!cfgModal.provider.builtin && (
                  <ActionBtn
                    variant="default"
                    onClick={() => installPlugin(cfgModal.provider, cfgModal.form)}
                  >
                    <Download className="h-3.5 w-3.5" />
                    执行插件安装/重装
                  </ActionBtn>
                )}
              </div>
            </form>

            {(cfgModal.provider.artifacts || []).length > 0 && (
              <div className="space-y-3">
                <div className="font-semibold text-slate-100">已生成的插件配置文件 / 一键启动脚本</div>
                {cfgModal.provider.artifacts.map((art) => (
                  <div key={art.name} className="rounded-xl border border-slate-800 bg-[#080c14] p-3 space-y-2">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-[11px] font-semibold text-cyan-300">{art.name}</span>
                      <ActionBtn onClick={() => copyText(art.preview, `已复制 ${art.name}`)}>
                        <Copy className="h-3 w-3" />
                        复制内容
                      </ActionBtn>
                    </div>
                    <div className="font-mono text-[10px] text-slate-500">{art.path}</div>
                    <pre className="max-h-60 overflow-auto rounded-lg border border-slate-800/80 bg-black/50 p-2.5 font-mono text-[11px] text-slate-200">
                      {art.preview}
                    </pre>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </DrawerModal>

      {/* Drawer: Register Custom Mesh Plugin */}
      <DrawerModal
        open={customModalOpen}
        title="注册自定义组网插件"
        subtitle="支持接入 NetBird、Nebula、Tinc、SoftEther 或任意企业自研 SD-WAN / 组网二进制"
        onClose={() => setCustomModalOpen(false)}
      >
        <form onSubmit={handleRegisterCustomPlugin} className="space-y-4 text-xs">
          <div className="space-y-1">
            <label className="block font-medium text-slate-300">插件唯一 ID (英文小写/连字符)</label>
            <input
              type="text"
              required
              placeholder="例如: netbird 或 nebula-cn"
              value={customForm.id}
              onChange={(e) => setCustomForm((p) => ({ ...p, id: e.target.value }))}
              className="w-full rounded-lg border border-slate-700 bg-[#080c14] px-3 py-1.5 font-mono text-slate-100 focus:border-cyan-500 focus:outline-none"
            />
          </div>
          <div className="space-y-1">
            <label className="block font-medium text-slate-300">插件显示名称</label>
            <input
              type="text"
              required
              placeholder="例如: NetBird 企业国内组网"
              value={customForm.name}
              onChange={(e) => setCustomForm((p) => ({ ...p, name: e.target.value }))}
              className="w-full rounded-lg border border-slate-700 bg-[#080c14] px-3 py-1.5 text-slate-100 focus:border-cyan-500 focus:outline-none"
            />
          </div>
          <div className="space-y-1">
            <label className="block font-medium text-slate-300">简介说明</label>
            <input
              type="text"
              placeholder="一句话描述组网协议与适用场景"
              value={customForm.tagline}
              onChange={(e) => setCustomForm((p) => ({ ...p, tagline: e.target.value }))}
              className="w-full rounded-lg border border-slate-700 bg-[#080c14] px-3 py-1.5 text-slate-100 focus:border-cyan-500 focus:outline-none"
            />
          </div>
          <div className="space-y-1">
            <label className="block font-medium text-slate-300">传输协议标签 (逗号分隔)</label>
            <input
              type="text"
              value={customForm.protocols}
              onChange={(e) => setCustomForm((p) => ({ ...p, protocols: e.target.value }))}
              className="w-full rounded-lg border border-slate-700 bg-[#080c14] px-3 py-1.5 font-mono text-slate-100 focus:border-cyan-500 focus:outline-none"
            />
          </div>
          <div className="space-y-1">
            <label className="block font-medium text-slate-300">可执行文件名或绝对路径</label>
            <input
              type="text"
              placeholder="例如: netbird 或 /usr/local/bin/nebula"
              value={customForm.binary}
              onChange={(e) => setCustomForm((p) => ({ ...p, binary: e.target.value }))}
              className="w-full rounded-lg border border-slate-700 bg-[#080c14] px-3 py-1.5 font-mono text-slate-100 focus:border-cyan-500 focus:outline-none"
            />
          </div>
          <div className="space-y-1">
            <label className="block font-medium text-slate-300">一键安装 / 启动脚本 (Bash，可选)</label>
            <textarea
              rows={4}
              placeholder="例如: curl -fsSL https://pkgs.netbird.io/install.sh | sh"
              value={customForm.install_cmd}
              onChange={(e) => setCustomForm((p) => ({ ...p, install_cmd: e.target.value }))}
              className="w-full rounded-lg border border-slate-700 bg-[#080c14] p-2.5 font-mono text-slate-100 focus:border-cyan-500 focus:outline-none"
            />
          </div>
          <div className="flex items-center gap-2 pt-2">
            <ActionBtn type="submit" variant="primary" loading={creatingCustom}>
              <Plus className="h-3.5 w-3.5" />
              注册并写入插件库
            </ActionBtn>
            <ActionBtn onClick={() => setCustomModalOpen(false)}>取消</ActionBtn>
          </div>
        </form>
      </DrawerModal>

      {/* Drawer: One-Click SSH Remote EasyTier Peer Deployment */}
      <DrawerModal
        open={deployModal.open}
        title={`SSH 一键远程下发 EasyTier · ${deployModal.host_label || '集群主机'}`}
        subtitle="自动向目标 Linux 主机推送 easytier-core 并注册开机自启用户态服务（免 sudo / 免 TUN 权限）"
        onClose={() => setDeployModal({ open: false, ssh_target: '', virtual_ip: '', host_label: '' })}
      >
        <form onSubmit={submitPeerDeploy} className="space-y-4 text-xs">
          <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-3.5 text-slate-300 leading-relaxed">
            提示：仅<strong>异地跨网独立主机</strong>需要下发服务；与已入网节点位于<strong>同一局域网的设备</strong>（例如同路由器下的 GPU 工作站 <code>192.168.1.88</code>）无需安装，直接通过同网段节点的 <code>-n 子网路由</code> 即可免装直达。
          </div>
          <div className="space-y-1">
            <label className="block font-medium text-slate-300">目标主机 SSH 地址 (user@host[:port])</label>
            <input
              type="text"
              required
              placeholder="例如: ubuntu@192.168.1.50 或 root@203.0.113.10:22"
              value={deployModal.ssh_target}
              onChange={(e) => setDeployModal((p) => ({ ...p, ssh_target: e.target.value }))}
              className="w-full rounded-lg border border-slate-700 bg-[#080c14] px-3 py-1.5 font-mono text-slate-100 focus:border-cyan-500 focus:outline-none"
            />
          </div>
          <div className="space-y-1">
            <label className="block font-medium text-slate-300">指定虚拟网 IPv4 (可选，留空自动 DHCP 分配 10.144.144.x)</label>
            <input
              type="text"
              placeholder="例如: 10.144.144.5（留空则使用 -d 自动分配）"
              value={deployModal.virtual_ip}
              onChange={(e) => setDeployModal((p) => ({ ...p, virtual_ip: e.target.value }))}
              className="w-full rounded-lg border border-slate-700 bg-[#080c14] px-3 py-1.5 font-mono text-slate-100 focus:border-cyan-500 focus:outline-none"
            />
          </div>
          <div className="flex items-center gap-2 pt-2">
            <ActionBtn type="submit" variant="success" loading={deployingPeer}>
              <Download className="h-3.5 w-3.5" />
              立即推送并启动组网服务
            </ActionBtn>
            <ActionBtn onClick={() => setDeployModal({ open: false, ssh_target: '', virtual_ip: '', host_label: '' })}>
              取消
            </ActionBtn>
          </div>
        </form>
      </DrawerModal>

      {/* Drawer: Turnkey Multi-Host Onboarding & Client Acceleration Guide */}
      <DrawerModal
        open={joinGuideOpen}
        title="子节点一键接入指南 · 跨网组网与本地 :8090 加速"
        subtitle="支持 x86_64 / ARM64 / ARMv7 免 root 自动部署，当前实例已自动绑定独立随机组网密钥"
        onClose={() => setJoinGuideOpen(false)}
      >
        <div className="space-y-4 text-xs">
          <div className="rounded-xl border border-emerald-500/30 bg-emerald-950/20 p-3.5 text-slate-200 leading-relaxed">
            <div className="font-semibold text-emerald-300 mb-1">何时需要安装子节点服务？</div>
            <ul className="list-disc pl-4 space-y-1 text-slate-300">
              <li><strong>异地跨网独立主机</strong>（办公机、云服务器、异地 GPU 节点）：复制下方任一命令执行一次即可注册为开机自启用户态服务。</li>
              <li><strong>同局域网设备免装直达</strong>：若目标机器与任一已入网节点在同一路由器/交换机下，只需在已入网节点的 EasyTier 配置「导出本机局域网子网 (-n)」中填入其局域网 IP（如 <code>192.168.1.88/32</code>），全网即可直接路由访问。</li>
            </ul>
          </div>

          {[
            {
              title: '方式 A · 零克隆单行接入（推荐：在目标 Linux 主机直接 curl 一键入网）',
              desc: '自动识别 CPU 架构（x86_64 / aarch64 / armv7），免 sudo 下载并启动 easytier-mesh 用户态服务。若控制面开启了公网 Token 鉴权，可在 URL 末尾追加 ?token=<UI_TOKEN>。',
              cmd: `curl -fsSL "${typeof window !== 'undefined' ? window.location.origin : 'http://127.0.0.1:8090'}/api/network/join-script" | bash`,
            },
            {
              title: '方式 B · 仓库脚本接入 Worker 算力节点（已克隆本开源仓库）',
              desc: '使用仓库自带的 scripts/join-mesh.sh 加入当前虚拟局域网并自动导出本机局域网 IP。',
              cmd: data?.join_commands?.worker_join || currentTopo.join_command || '',
            },
            {
              title: '方式 C · 办公笔记本 / 客户端接入 + 本地 http://127.0.0.1:8090 多路竞速加速代理',
              desc: '同时启动组网服务与本地 client_ui_proxy.py（自动在 LAN 直连 / EasyTier TCP / Tailscale 间毫秒级择优，并本地缓存 Vite 静态资源包）。',
              cmd: data?.join_commands?.client_ui_accel || '',
            },
            {
              title: '方式 D · 原生 EasyTier CLI 启动参数（Windows / macOS / Docker 容器通用）',
              desc: '在任意已安装 easytier-core 的平台上使用相同网络名与共享密钥接入。',
              cmd: data?.join_commands?.raw_easytier || '',
            },
          ].filter((item) => item.cmd).map((item) => (
            <div key={item.title} className="rounded-xl border border-slate-800 bg-[#080c14] p-3.5 space-y-2">
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-cyan-200">{item.title}</span>
                <ActionBtn onClick={() => copyText(item.cmd, `已复制: ${item.title.split(' · ')[0]}`)}>
                  <Copy className="h-3 w-3" />
                  一键复制
                </ActionBtn>
              </div>
              <p className="text-[11px] text-slate-400 leading-relaxed">{item.desc}</p>
              <pre className="overflow-x-auto rounded-lg border border-slate-800/90 bg-black/50 p-2.5 font-mono text-[11px] text-emerald-300">
                {item.cmd}
              </pre>
            </div>
          ))}
        </div>
      </DrawerModal>

      {/* Drawer: Edit Host Profile / Alias / LAN IP / SSH User / Notes */}
      <DrawerModal
        open={profileModal.open}
        title={`编辑节点备注与路由提示 · ${profileModal.host_label}`}
        subtitle={`节点索引键: ${profileModal.key}（保存在本地 state/network_mesh.json，不会污染 Git 源码）`}
        onClose={() => setProfileModal((p) => ({ ...p, open: false }))}
      >
        <form onSubmit={(e) => submitPeerProfile(e, false)} className="space-y-3.5 text-xs">
          <div className="space-y-1">
            <label className="block font-medium text-slate-300">自定义显示名称</label>
            <input
              type="text"
              placeholder="例如: gpu-worker-01 或 办公主力笔记本"
              value={profileModal.name}
              onChange={(e) => setProfileModal((p) => ({ ...p, name: e.target.value }))}
              className="w-full rounded-lg border border-slate-700 bg-[#080c14] px-3 py-1.5 text-slate-100 focus:border-cyan-500 focus:outline-none"
            />
          </div>
          <div className="space-y-1">
            <label className="block font-medium text-slate-300">节点角色标签</label>
            <input
              type="text"
              placeholder="例如: 双卡推理节点 / 海外跳板机 / 开发终端"
              value={profileModal.role}
              onChange={(e) => setProfileModal((p) => ({ ...p, role: e.target.value }))}
              className="w-full rounded-lg border border-slate-700 bg-[#080c14] px-3 py-1.5 text-slate-100 focus:border-cyan-500 focus:outline-none"
            />
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div className="space-y-1">
              <label className="block font-medium text-slate-300">物理局域网 IP (可选)</label>
              <input
                type="text"
                placeholder="如 192.168.1.50"
                value={profileModal.lan_hint}
                onChange={(e) => setProfileModal((p) => ({ ...p, lan_hint: e.target.value }))}
                className="w-full rounded-lg border border-slate-700 bg-[#080c14] px-3 py-1.5 font-mono text-slate-100 focus:border-cyan-500 focus:outline-none"
              />
            </div>
            <div className="space-y-1">
              <label className="block font-medium text-slate-300">默认 SSH 用户名</label>
              <input
                type="text"
                placeholder="如 ubuntu 或 root"
                value={profileModal.ssh_user}
                onChange={(e) => setProfileModal((p) => ({ ...p, ssh_user: e.target.value }))}
                className="w-full rounded-lg border border-slate-700 bg-[#080c14] px-3 py-1.5 font-mono text-slate-100 focus:border-cyan-500 focus:outline-none"
              />
            </div>
            <div className="space-y-1">
              <label className="block font-medium text-slate-300">TCP 测速探测端口</label>
              <input
                type="text"
                placeholder="22 或 8090"
                value={profileModal.probe_port}
                onChange={(e) => setProfileModal((p) => ({ ...p, probe_port: e.target.value }))}
                className="w-full rounded-lg border border-slate-700 bg-[#080c14] px-3 py-1.5 font-mono text-slate-100 focus:border-cyan-500 focus:outline-none"
              />
            </div>
          </div>
          <div className="space-y-1">
            <label className="block font-medium text-slate-300">备注说明</label>
            <input
              type="text"
              placeholder="例如: RTX 4090 ComfyUI (:8188) · 内网千兆直连"
              value={profileModal.note}
              onChange={(e) => setProfileModal((p) => ({ ...p, note: e.target.value }))}
              className="w-full rounded-lg border border-slate-700 bg-[#080c14] px-3 py-1.5 text-slate-100 focus:border-cyan-500 focus:outline-none"
            />
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2 pt-2">
            <div className="flex items-center gap-2">
              <ActionBtn type="submit" variant="primary" loading={savingProfile}>
                保存节点备注
              </ActionBtn>
              <ActionBtn onClick={() => setProfileModal((p) => ({ ...p, open: false }))}>
                取消
              </ActionBtn>
            </div>
            <ActionBtn
              variant="danger"
              loading={savingProfile}
              onClick={(e) => submitPeerProfile(e, true)}
            >
              重置为自动识别
            </ActionBtn>
          </div>
        </form>
      </DrawerModal>
    </div>
  );
}

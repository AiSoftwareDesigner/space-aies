import React, { useState } from 'react';
import {
  Activity, Bot, Cpu, Database, Layers, Play, RefreshCw, ShieldAlert, Trash2, Wrench,
} from 'lucide-react';
import { apiFetch } from '../api';
import { ActionBtn, KpiCard, StatusBadge } from './UiPrimitives';

export default function OverviewTab({ overview, overviewError = '', loadingOverview = false, onNavigate, onRefresh, notify }) {
  const [probeData, setProbeData] = useState(null);
  const [probing, setProbing] = useState(false);
  const [cleaning, setCleaning] = useState(false);

  if (!overview) {
    return (
      <div className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-[#0e1422] p-4">
          <div className="space-y-1">
            <h2 className="text-sm font-semibold text-slate-100">
              {overviewError ? '控制台总览加载异常' : '正在加载 Leishen 控制台总览与账号池状态...'}
            </h2>
            <p className={`text-xs ${overviewError ? 'text-rose-300' : 'text-slate-400'}`}>
              {overviewError || '正在经隧道读取宿主指标、Bot 状态、账号池汇总与 Web MCP 桥接健康...'}
            </p>
          </div>
          <ActionBtn variant="primary" loading={loadingOverview} onClick={onRefresh}>
            <RefreshCw className="h-3.5 w-3.5" /> 立即刷新
          </ActionBtn>
        </div>
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
          {[0, 1, 2, 3].map((i) => (
            <div key={i} className="h-24 animate-pulse rounded-xl border border-slate-800/80 bg-[#0e1422]/70 p-4">
              <div className="h-3 w-24 rounded bg-slate-800" />
              <div className="mt-4 h-6 w-20 rounded bg-slate-800/80" />
            </div>
          ))}
        </div>
      </div>
    );
  }
  const { services_summary: svcS, pools_summary: poolS, orchestration_summary: orchS, services, pools, bridges } = overview;
  const botServices = (services || []).filter((s) => s.group === 'bots');

  async function runBotHealth() {
    setProbing(true);
    try {
      const res = await apiFetch('/api/health/bot-probe', { method: 'POST', body: '{}' });
      setProbeData(res.bots || []);
      notify('已完成全体 Bot 运行态体检', 'success');
    } catch (e) {
      notify(`体检失败: ${e.message}`, 'error');
    } finally {
      setProbing(false);
    }
  }

  async function cleanLocks() {
    setCleaning(true);
    try {
      const res = await apiFetch('/api/concurrency/cleanup', { method: 'POST', body: JSON.stringify({ include_zombies: true }) });
      notify(`已清理过期锁 ${res.removed_stale} 个、僵尸锁 ${res.removed_zombie} 个`, 'success');
      onRefresh();
    } catch (e) {
      notify(`清理失败: ${e.message}`, 'error');
    } finally {
      setCleaning(false);
    }
  }

  return (
    <div className="space-y-6">
      {/* KPI Summary */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <KpiCard
          title="在线 Bot / 托管服务"
          value={`${svcS.bots_active} / ${svcS.bots_total}`}
          sub={`全部托管单元: ${svcS.active} / ${svcS.total} active`}
          icon={Bot}
          accent="emerald"
          onClick={() => onNavigate('services')}
        />
        <KpiCard
          title="全量账号池可用"
          value={`${poolS.ok} / ${poolS.accounts_total}`}
          sub={`冷却 ${poolS.cooldown} · 异常 ${poolS.invalid} · 禁用 ${poolS.disabled}`}
          icon={Database}
          accent="cyan"
          onClick={() => onNavigate('pools')}
        />
        <KpiCard
          title="主路 / 旁路并发槽位"
          value={`${orchS.busy_active}/64 · ${orchS.side_active}/16`}
          sub={`僵尸锁 ${orchS.busy_zombie + orchS.side_zombie} · 陈旧记录 ${orchS.busy_stale}`}
          icon={Layers}
          accent={orchS.busy_zombie + orchS.side_zombie > 0 ? 'amber' : 'indigo'}
          onClick={() => onNavigate('orchestration')}
        />
        <KpiCard
          title="协同与辩论台账"
          value={`${orchS.debates_total} 辩论 · ${orchS.collabs_total} 分工`}
          sub={`默认队长: ${orchS.default_captain} · 维修工: ${orchS.repairman || '-'} · 线程记忆 ${orchS.memories_total}`}
          icon={Activity}
          accent="indigo"
          onClick={() => onNavigate('orchestration')}
        />
      </div>

      {/* Quick Actions & Bot Health Probe */}
      <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-sm font-semibold text-slate-100">Slack Bot 群聊编队 & 一键体检</h2>
            <p className="text-xs text-slate-400">实时查看各 Bot 的 systemd、PID、内存以及 Slack Socket Mode 连接健康</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {(orchS.busy_stale > 0 || orchS.busy_zombie + orchS.side_zombie > 0) && (
              <ActionBtn variant="warning" loading={cleaning} onClick={cleanLocks}>
                <Trash2 className="h-3.5 w-3.5" />
                清理僵尸/陈旧锁 ({orchS.busy_stale + orchS.busy_zombie + orchS.side_zombie})
              </ActionBtn>
            )}
            <ActionBtn variant="primary" loading={probing} onClick={runBotHealth}>
              <Play className="h-3.5 w-3.5" />
              运行 bot_health 实时体检
            </ActionBtn>
          </div>
        </div>

        <div className="mt-4 grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-4">
          {botServices.map((s) => {
            const pItem = probeData?.find((p) => s.unit.includes(p.bot) || (p.bot === 'antigravity' && s.unit.includes('agy')) || (p.bot === 'geminiweb' && s.unit.includes('geminiweb')) || (p.bot === 'chatgptweb' && s.unit.includes('chatgpt-web')) || (p.bot === 'deepseekweb' && s.unit.includes('deepseek')) || (p.bot === 'googleweb' && s.unit.includes('google-mcp')));
            return (
              <div key={s.unit} className="rounded-lg border border-slate-800/80 bg-[#090d16]/90 p-3">
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate text-xs font-semibold text-slate-100">{s.label}</span>
                  <StatusBadge status={pItem ? pItem.verdict : s.active_state} />
                </div>
                <div className="mt-2 flex items-center justify-between text-[11px] text-slate-400 tabular-nums">
                  <span>PID {s.pid || '-'}</span>
                  <span>{s.memory_mb ? `${s.memory_mb} MB` : '-'}</span>
                  <span>重启 {s.restarts}</span>
                </div>
                {pItem && <p className="mt-1.5 truncate text-[11px] text-cyan-300/90">{pItem.reason}</p>}
              </div>
            );
          })}
        </div>
      </div>

      {/* 8-Pool Matrix */}
      <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4">
        <div className="mb-3 flex items-center justify-between">
          <div>
            <h2 className="text-sm font-semibold text-slate-100">{pools?.length || 0} 大账号池配额与健康总览</h2>
            <p className="text-xs text-slate-400">点击任意账号池卡片进入详细控制台（启用/禁用/清冷却/策略调整/探活）</p>
          </div>
          <ActionBtn onClick={() => onNavigate('pools')}>进入账号池中心</ActionBtn>
        </div>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {(pools || []).map((p) => {
            const sum = p.summary || {};
            const pct = sum.total ? Math.round((sum.ok / sum.total) * 100) : 0;
            return (
              <div
                key={p.pool}
                onClick={() => onNavigate('pools', p.pool)}
                className="cursor-pointer rounded-lg border border-slate-800 bg-[#090d16]/85 p-3.5 transition hover:border-cyan-500/40 hover:bg-[#101727]"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-slate-100">{p.label}</span>
                  <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-400">{p.kind}</span>
                </div>
                <div className="mt-2.5 flex items-baseline justify-between tabular-nums">
                  <span className="text-lg font-semibold text-emerald-400">{sum.ok}<span className="text-xs font-normal text-slate-500"> / {sum.total} 可用</span></span>
                  <span className="text-xs text-slate-400">{pct}%</span>
                </div>
                <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                  <div className="h-full bg-emerald-500/80 transition-all" style={{ width: `${pct}%` }} />
                </div>
                <div className="mt-2 flex items-center justify-between text-[11px] text-slate-400 tabular-nums">
                  <span>冷却 {sum.cooldown}</span>
                  <span>异常 {sum.invalid}</span>
                  <span>禁用 {sum.disabled}</span>
                </div>
                {p.extra_summary?.gateway_online && (
                  <p className="mt-1.5 text-[11px] text-cyan-300">:8046 网关可用 {p.extra_summary.gateway_avail}</p>
                )}
                {p.extra_summary?.bridge_online && (
                  <p className="mt-1.5 text-[11px] text-cyan-300">MCP Bridge 可用 {p.extra_summary.bridge_avail}</p>
                )}
              </div>
            );
          })}
        </div>
      </div>

      {/* Bridges & DSH Row */}
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-5">
        {[
          { title: 'WorkBuddy 网关 (:8046)', ok: bridges?.wb_gateway?.online, detail: `池内账号 ${bridges?.wb_gateway?.status?.accounts?.length ?? '-'} 个 · 默认 ${bridges?.wb_gateway?.status?.default_model || '-'}` },
          { title: 'ChatGPT MCP (:8795)', ok: bridges?.chatgpt_mcp?.online, detail: `可用 ${bridges?.chatgpt_mcp?.health?.available_accounts_count ?? '-'} · 频道 ${Object.keys(bridges?.chatgpt_mcp?.bindings || {}).length}` },
          { title: 'Gemini MCP & DSH (:8796)', ok: bridges?.gemini_mcp?.online && bridges?.dsh_tools?.online, detail: `可用 ${bridges?.gemini_mcp?.health?.available_accounts_count ?? '-'} · DSH ${bridges?.dsh_tools?.health?.tools_count ?? '-'} 工具` },
          { title: 'DeepSeek MCP (:8797)', ok: bridges?.deepseek_mcp?.online, detail: `可用 ${bridges?.deepseek_mcp?.health?.available_accounts_count ?? '-'} · 频道 ${Object.keys(bridges?.deepseek_mcp?.bindings || {}).length}` },
          { title: 'Google AI MCP (:8798)', ok: bridges?.google_mcp?.online, detail: `可用 ${bridges?.google_mcp?.health?.available_accounts_count ?? '-'} · 频道 ${Object.keys(bridges?.google_mcp?.bindings || {}).length}` },
        ].map((card) => (
          <div
            key={card.title}
            onClick={() => onNavigate('bridges')}
            className="cursor-pointer rounded-xl border border-slate-800 bg-[#0e1422] p-4 transition hover:border-slate-700"
          >
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-slate-100">{card.title}</span>
              <StatusBadge status={card.ok ? 'active' : 'offline'} label={card.ok ? 'ONLINE' : 'DOWN'} />
            </div>
            <p className="mt-2 text-xs text-slate-400">{card.detail}</p>
          </div>
        ))}
      </div>
    </div>
  );
}

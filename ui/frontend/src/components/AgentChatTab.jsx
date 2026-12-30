import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowDownUp, Bot, Brain, CheckCircle2, ChevronDown, ChevronLeft, ChevronRight, CircleAlert, Clapperboard, Coins, Columns2, Cpu, Eraser, Filter, FolderOpen,
  FileText, GripVertical, History, Image as ImageIcon, Loader2, Maximize2, MessageSquare, Minimize2, Monitor, PackagePlus, PanelLeftClose, PanelLeftOpen, Paperclip, Plus, RefreshCw, Send, Sparkles, Terminal, Trash2, User, X,
} from 'lucide-react';
import { apiFetch, fmtSec, fmtTs } from '../api';
import { ActionBtn, StatusBadge } from './UiPrimitives';
import BotAvatar from './BotAvatar';
import MarkdownContent from './MarkdownContent';
import BotVirtualDesktopPane from './BotVirtualDesktopPane';

function makeTab(id, bot = '', account = '', model = '') {
  return {
    tabId: id,
    label: bot ? `${bot}` : `标签 ${id}`,
    bot,
    account,
    model,
    projectId: '',
    sessionId: '',
    messages: [],
    clearOffset: 0,
    openProjects: {},
  };
}

function ThinkingTracePanel({
  steps = [],
  elapsedSec = 0,
  running = false,
  currentDetail = '',
  defaultOpen = false,
}) {
  const [expanded, setExpanded] = useState(defaultOpen);
  const safeSteps = Array.isArray(steps) ? steps.filter(Boolean) : [];
  if (!running && safeSteps.length === 0) return null;

  const toolCount = safeSteps.filter((s) => s.kind === 'tool' || s.kind === 'tool_result').length;
  const thoughtCount = safeSteps.filter((s) => s.kind === 'thought').length;
  const secStr = Number.isFinite(Number(elapsedSec)) && Number(elapsedSec) > 0
    ? `${Number(elapsedSec).toFixed(1)}s`
    : '';
  const summaryParts = [];
  if (secStr) summaryParts.push(secStr);
  if (safeSteps.length > 0) summaryParts.push(`${safeSteps.length} 步`);
  if (toolCount > 0) summaryParts.push(`${toolCount} 次工具执行`);
  else if (thoughtCount > 0) summaryParts.push(`${thoughtCount} 段思考`);

  const badgeMeta = (kind, status) => {
    if (status === 'error') return { label: '容灾/重试', cls: 'border-amber-500/40 bg-amber-500/15 text-amber-200' };
    if (kind === 'thought') return { label: '思考', cls: 'border-violet-500/40 bg-violet-500/15 text-violet-200' };
    if (kind === 'tool' || kind === 'tool_result') return { label: '工具', cls: 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200' };
    if (kind === 'account') return { label: '选号', cls: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200' };
    if (kind === 'failover' || kind === 'retry') return { label: '容灾', cls: 'border-amber-500/40 bg-amber-500/15 text-amber-200' };
    return { label: '步骤', cls: 'border-slate-600/50 bg-slate-800/70 text-slate-300' };
  };

  return (
    <div className="mb-2 rounded-lg border border-slate-700/80 bg-[#090d16]/85 text-[11px] text-slate-200">
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        className="flex w-full items-center justify-between gap-2 px-2.5 py-1.5 text-left transition hover:bg-slate-800/50 rounded-lg"
      >
        <div className="flex min-w-0 items-center gap-1.5">
          {expanded
            ? <ChevronDown className="h-3.5 w-3.5 shrink-0 text-cyan-300" />
            : <ChevronRight className="h-3.5 w-3.5 shrink-0 text-slate-400" />}
          {running
            ? <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-emerald-300" />
            : <Brain className="h-3.5 w-3.5 shrink-0 text-violet-300" />}
          <span className="font-medium text-slate-200">
            {running ? '思考与执行过程（实时）' : '已思考与执行过程'}
          </span>
          {summaryParts.length > 0 && (
            <span className="rounded bg-slate-800/90 px-1.5 py-0.5 font-mono text-[10px] text-cyan-200/90">
              {summaryParts.join(' · ')}
            </span>
          )}
          {!expanded && running && currentDetail && (
            <span className="truncate font-mono text-[10px] text-slate-400">
              · {currentDetail}
            </span>
          )}
        </div>
        <span className="shrink-0 text-[10px] text-slate-400">
          {expanded ? '单击收起' : '单击展开'}
        </span>
      </button>

      {expanded && (
        <div className="max-h-[300px] space-y-1.5 overflow-y-auto border-t border-slate-800/90 px-2.5 py-2">
          {safeSteps.length === 0 ? (
            <div className="font-mono text-[10px] text-slate-400">
              {currentDetail || '正在初始化执行上下文...'}
            </div>
          ) : (
            safeSteps.map((step, idx) => {
              const badge = badgeMeta(step.kind, step.status);
              const stepTime = Number.isFinite(Number(step.ts)) ? `${Number(step.ts).toFixed(1)}s` : '';
              return (
                <div key={idx} className="rounded border border-slate-800 bg-[#0d1320] px-2 py-1.5 space-y-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className={`rounded border px-1 py-0.2 font-mono text-[9px] ${badge.cls}`}>
                      {badge.label}
                    </span>
                    {Number(step.round) > 0 && (
                      <span className="rounded bg-slate-800 px-1 py-0.2 font-mono text-[9px] text-slate-300">
                        R{step.round}
                      </span>
                    )}
                    {stepTime && (
                      <span className="font-mono text-[10px] text-slate-500">[{stepTime}]</span>
                    )}
                    <span className="font-medium text-slate-200">{step.title || step.detail || '执行步骤'}</span>
                  </div>
                  {step.detail && (
                    <pre className="max-h-[150px] overflow-auto whitespace-pre-wrap break-words rounded bg-black/35 px-2 py-1 font-mono text-[10px] leading-relaxed text-slate-300/90">
                      {step.detail}
                    </pre>
                  )}
                </div>
              );
            })
          )}
        </div>
      )}
    </div>
  );
}

const AGENT_STORAGE_KEY = 'agui.agent_chat.state.v1';
const ASIDE_WIDTH_DEFAULT = 400;
const ASIDE_WIDTH_MIN = 290;
const ASIDE_WIDTH_MAX = 600;
const CHAT_WIDTH_MIN = 380;
const DESKTOP_WIDTH_DEFAULT = 560;
const DESKTOP_WIDTH_MIN = 360;
const DESKTOP_WIDTH_MAX = 960;

function fmtMsgTime(ts) {
  const n = Number(ts);
  if (!Number.isFinite(n) || n <= 0) return '';
  try {
    const ms = n > 1e12 ? n : n * 1000;
    return new Date(ms).toLocaleTimeString('zh-CN', { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' });
  } catch {
    return '';
  }
}

function fmtQuotaNum(v) {
  if (v === null || v === undefined || v === '') return '-';
  const n = Number(v);
  if (!Number.isFinite(n)) return String(v);
  return Number.isInteger(n) ? String(n) : String(Number(n.toFixed(2)));
}

function fmtQuotaCountdown(tsSec, isoStr = '') {
  let targetMs = Number(tsSec || 0) * 1000;
  if (!targetMs && isoStr) {
    const parsed = Date.parse(isoStr);
    if (Number.isFinite(parsed)) targetMs = parsed;
  }
  if (!targetMs) return '';
  const diffSec = Math.floor((targetMs - Date.now()) / 1000);
  if (diffSec <= 0) return '已到期';
  const days = Math.floor(diffSec / 86400);
  const hours = Math.floor((diffSec % 86400) / 3600);
  const mins = Math.floor((diffSec % 3600) / 60);
  if (days > 0) return `${days}d${hours}h`;
  if (hours > 0) return `${hours}h${mins}m`;
  return `${Math.max(1, mins)}m`;
}

function fmtAccountOptionQuota(a) {
  const q = a?.quota || {};
  if (q.agy_quota?.summary) {
    const s = q.agy_quota.summary;
    const parts = [];
    if (s.gemini_effective !== null && s.gemini_effective !== undefined) {
      parts.push(`G:${Math.round(Number(s.gemini_effective))}%`);
    }
    if (s.has_claude || (s.claude_effective !== null && s.claude_effective !== undefined)) {
      parts.push(`C:${s.claude_effective !== null && s.claude_effective !== undefined ? `${Math.round(Number(s.claude_effective))}%` : '-'}`);
    }
    if (parts.length) return ` [${parts.join(' ')}]`;
  }
  if (a?.credits && a.credits.total !== undefined && a.credits.total !== null) {
    return ` [积分 ${fmtQuotaNum(a.credits.remaining)}/${fmtQuotaNum(a.credits.total)}]`;
  }
  if (q.percent_remaining !== null && q.percent_remaining !== undefined) {
    return ` [余${Math.round(Number(q.percent_remaining))}%]`;
  }
  return '';
}

function fmtModelOptionLabel(m) {
  if (!m) return '';
  const base = m.display_name && m.display_name !== m.id ? `${m.display_name} (${m.id})` : (m.name || m.id);
  const tags = [];
  if (m.is_strongest && m.usable_now !== false) tags.push('最强推荐');
  if (m.verified) tags.push('已验证');
  if (m.quota_label) tags.push(m.quota_label);
  if (m.cooldown_sec > 0) tags.push(`冷却 ${fmtSec(m.cooldown_sec)}`);
  if (m.warning) tags.push(m.warning);
  return tags.length ? `${base} · ${tags.join(' · ')}` : base;
}

function pickStrongestModelForAccount(acctObj, currentModel = '', autoTickStrongest = true) {
  if (!acctObj) return currentModel || '';
  const modelsList = Array.isArray(acctObj.available_models) ? acctObj.available_models : [];
  if (currentModel && !(autoTickStrongest && String(currentModel).trim().toLowerCase() === 'auto' && modelsList.some((m) => m && String(m.id).toLowerCase() !== 'auto' && !m.warning && m.usable_now !== false))) {
    const curObj = modelsList.find((m) => m.id === currentModel);
    if (curObj && !curObj.warning && !(Number(curObj.cooldown_sec || 0) > 0) && curObj.usable_now !== false) {
      return currentModel;
    }
  }
  if (!autoTickStrongest) return '';
  const bestUsable = modelsList.find((m) => m && !m.warning && !(Number(m.cooldown_sec || 0) > 0) && m.usable_now !== false);
  return bestUsable?.id || acctObj.strongest_model || acctObj.recommended_model || modelsList[0]?.id || '';
}

function normalizeTabModelSelection(bot, prevModel, returnedModel, acctObj, autoGuard) {
  const raw = String(returnedModel || '').trim();
  if (!raw) return prevModel || '';
  const modelsList = Array.isArray(acctObj?.available_models) ? acctObj.available_models : [];
  const exact = modelsList.find((m) => m && m.id === raw);
  if (exact) {
    if (autoGuard && bot !== 'cursor' && raw.toLowerCase() === 'auto') {
      const stronger = pickStrongestModelForAccount(acctObj, prevModel, true);
      if (stronger && stronger.toLowerCase() !== 'auto') return stronger;
    }
    return exact.id;
  }
  const low = raw.toLowerCase();
  if (bot === 'geminiweb') {
    if (low === 'auto' && autoGuard) {
      const stronger = pickStrongestModelForAccount(acctObj, prevModel, true);
      if (stronger && stronger.toLowerCase() !== 'auto') return stronger;
      return prevModel && prevModel.toLowerCase() !== 'auto' ? prevModel : '4 Neon';
    }
    const famMatch = modelsList.find((m) => {
      const ml = String(m?.id || '').toLowerCase();
      return (low.includes('neon') && ml.includes('neon'))
        || (low.includes('carbon') && ml.includes('carbon'))
        || ((low.includes('hydrogen') || low.includes('helium')) && (ml.includes('hydrogen') || ml.includes('helium')));
    });
    if (famMatch) return famMatch.id;
  }
  return raw;
}

function AccountPoolQuotaPanel({ account, pool, refreshing, onRefreshQuota, onPickModel, selectedModel }) {
  if (!account) return null;
  const q = account.quota || {};
  const cr = account.credits;
  const isWbCredits = !q.manual && (q.source === 'workbuddy-billing' || Boolean(cr && cr.total !== undefined));
  const gw = account.gateway_stats;
  const availModels = Array.isArray(account.available_models) ? account.available_models : [];
  const mcdEntries = Object.entries(account.model_cooldowns || {}).filter(([, info]) => Number(info?.cooldown_sec || 0) > 0);
  const pct = q.percent_used !== null && q.percent_used !== undefined
    ? Number(q.percent_used)
    : (q.used !== null && q.used !== undefined && q.total ? (Number(q.used) / Number(q.total)) * 100 : null);
  const pctNum = Number.isFinite(pct) ? Math.max(0, Math.min(100, pct)) : null;
  const remPct = q.percent_remaining !== null && q.percent_remaining !== undefined
    ? Number(q.percent_remaining)
    : (pctNum !== null ? Math.max(0, 100 - pctNum) : null);

  const barColor = (pctVal) => {
    if (pctVal === null || pctVal === undefined) return 'bg-slate-600';
    if (pctVal >= 50) return 'bg-emerald-500';
    if (pctVal >= 15) return 'bg-amber-500';
    return 'bg-rose-500';
  };
  const textColor = (pctVal) => {
    if (pctVal === null || pctVal === undefined) return 'text-slate-400';
    if (pctVal >= 50) return 'text-emerald-300';
    if (pctVal >= 15) return 'text-amber-300';
    return 'text-rose-300';
  };

  if (!q.manual && q.agy_quota) {
    const aq = q.agy_quota || {};
    const groups = Array.isArray(aq.groups) ? aq.groups : [];
    const summary = aq.summary || {};
    const mdMap = aq.model_details && typeof aq.model_details === 'object' ? aq.model_details : {};
    const mdEntries = Object.entries(mdMap).filter(([, mv]) => mv && mv.remaining_fraction !== null && mv.remaining_fraction !== undefined);

    return (
      <div className="rounded-lg border border-cyan-500/25 bg-[#090d16] p-2.5 space-y-1.5 text-[11px] tabular-nums">
        <div className="flex items-center justify-between gap-1.5">
          <div className="flex flex-wrap items-center gap-1">
            <span className="inline-flex items-center gap-1 text-[10px] font-semibold text-cyan-300">
              <Coins className="h-3 w-3" /> 账号实时额度
            </span>
            {(aq.tier || account.plan) && (
              <span className="rounded bg-indigo-500/20 px-1.5 py-0.2 text-[10px] font-medium text-indigo-200">
                {aq.tier || account.plan}
              </span>
            )}
            {summary.weekly_trap && (
              <span className="rounded bg-amber-500/20 px-1.5 py-0.2 text-[10px] text-amber-300" title="Claude/3P 周额度归零，自动选模已跳过该模型组">
                3P周耗尽·已切Gemini
              </span>
            )}
            {aq.stale && (
              <span className="rounded bg-slate-700/70 px-1.5 py-0.2 text-[10px] text-amber-200" title={`保留上次有效快照 (${aq.stale_reason || 'stale'})`}>
                缓存快照
              </span>
            )}
            {aq.error_code && (
              <span className="rounded bg-rose-500/20 px-1.5 py-0.2 text-[10px] text-rose-300" title={aq.error_message || aq.error_code}>
                {aq.error_code}
              </span>
            )}
          </div>
          {onRefreshQuota && (
            <button
              type="button"
              title="立即刷新该账号 Cockpit 实时额度与 CLI 可用模型"
              disabled={refreshing}
              onClick={onRefreshQuota}
              className="inline-flex items-center gap-1 rounded border border-slate-700/80 bg-[#0e1422] px-1.5 py-0.5 text-[10px] text-slate-300 hover:border-cyan-500/50 hover:text-cyan-200 disabled:opacity-40"
            >
              <RefreshCw className={`h-2.5 w-2.5 ${refreshing ? 'animate-spin' : ''}`} />
              刷新额度
            </button>
          )}
        </div>

        {groups.length > 0 ? (
          <div className="space-y-1.5">
            {groups.map((grp) => {
              const wins = Array.isArray(grp.windows) ? grp.windows : [];
              const h5 = wins.find((w) => w.period === '5h');
              const wk = wins.find((w) => w.period === 'weekly');
              const grpLbl = grp.id === 'claude' ? 'Claude / 3P' : 'Gemini';
              return (
                <div key={grp.id || grp.name} className="space-y-0.5 rounded border border-slate-800/80 bg-[#070a12] px-2 py-1">
                  <div className="flex items-center justify-between gap-2 text-[10px]">
                    <span className="font-semibold text-slate-200">{grpLbl}</span>
                    <div className="flex items-center gap-2">
                      {h5 && (
                        <span className={textColor(h5.percentage)}>
                          5h {h5.percentage !== null && h5.percentage !== undefined ? `${Math.round(h5.percentage)}%` : '停'}
                          {fmtQuotaCountdown(h5.reset_ts, h5.reset_time) ? ` (${fmtQuotaCountdown(h5.reset_ts, h5.reset_time)})` : ''}
                        </span>
                      )}
                      {wk && (
                        <span className={textColor(wk.percentage)}>
                          周 {wk.percentage !== null && wk.percentage !== undefined ? `${Math.round(wk.percentage)}%` : '-'}
                          {fmtQuotaCountdown(wk.reset_ts, wk.reset_time) ? ` (${fmtQuotaCountdown(wk.reset_ts, wk.reset_time)})` : ''}
                        </span>
                      )}
                    </div>
                  </div>
                  <div className="grid grid-cols-2 gap-1">
                    {[h5, wk].map((w, wi) => (
                      <div key={wi} className="h-1 w-full overflow-hidden rounded-full bg-slate-800">
                        <div
                          className={`h-full ${barColor(w?.percentage)}`}
                          style={{ width: `${w?.percentage !== null && w?.percentage !== undefined ? Math.max(0, Math.min(100, w.percentage)) : 0}%` }}
                        />
                      </div>
                    ))}
                  </div>
                </div>
              );
            })}
          </div>
        ) : (
          !aq.error_code && <div className="text-[10px] text-slate-500">点击右上「刷新额度」获取实时 5h / 周额度明细</div>
        )}

        {aq.error_code && aq.error_message && (
          <div className="rounded border border-rose-500/35 bg-rose-950/35 px-1.5 py-1 text-[10px] leading-snug text-rose-200 whitespace-pre-wrap break-words">
            {aq.error_message}
          </div>
        )}

        {aq.forecast?.headline && groups.length > 0 && (
          <div className={`truncate text-[10px] ${aq.forecast.risk_before_reset ? 'text-amber-300' : 'text-slate-400'}`} title={aq.forecast.headline}>
            速率预估: {aq.forecast.headline}
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-2 text-[10px] text-slate-400">
          <span>CLI 可选模型 <strong className="text-cyan-300">{availModels.length}</strong> 个</span>
          <span>24h {q.turns_24h ?? account.turns_24h ?? 0} 轮 · 429 {q.quota_hits_24h ?? 0}</span>
        </div>

        {mcdEntries.length > 0 && (
          <div className="text-[10px] text-amber-300">
            模型冷却: {mcdEntries.map(([m, info]) => `${m} (${fmtSec(info.cooldown_sec)})`).join(' · ')}
          </div>
        )}

        {(availModels.length > 0 || mdEntries.length > 0) && (
          <details className="text-[10px] text-slate-400">
            <summary className="cursor-pointer select-none text-cyan-300/90 hover:text-cyan-200">
              该账号可选模型与配额明细 ({availModels.length || mdEntries.length}) {aq.updated_at ? `· ${fmtTs(aq.updated_at)}` : ''}
            </summary>
            <div className="mt-1 max-h-40 space-y-0.5 overflow-y-auto rounded border border-slate-800 bg-[#070a12] p-1.5">
              {availModels.map((m) => {
                const isSel = selectedModel === m.id;
                const qPct = m.quota_pct !== null && m.quota_pct !== undefined ? Math.round(Number(m.quota_pct)) : null;
                return (
                  <button
                    key={m.id}
                    type="button"
                    onClick={() => onPickModel?.(m.id)}
                    className={`flex w-full items-center justify-between gap-2 rounded px-1.5 py-0.5 text-left hover:bg-slate-800/80 ${
                      isSel ? 'bg-cyan-500/15 text-cyan-200' : 'text-slate-300'
                    }`}
                    title={`点击切换为 ${m.id}`}
                  >
                    <span className="truncate font-mono">
                      {m.display_name || m.id}
                      {m.verified && <span className="ml-1 text-emerald-300">✓</span>}
                    </span>
                    <span className={`shrink-0 ${m.warning ? 'text-rose-300' : textColor(qPct)}`}>
                      {m.warning || m.quota_label || (qPct !== null ? `${qPct}%` : '可用')}
                    </span>
                  </button>
                );
              })}
            </div>
          </details>
        )}
      </div>
    );
  }

  if (isWbCredits) {
    const crObj = cr || {};
    const remVal = crObj.remaining ?? q.remaining;
    const totVal = crObj.total ?? q.total;
    const usedVal = crObj.used ?? q.used;
    return (
      <div className="rounded-lg border border-emerald-500/25 bg-emerald-500/5 p-2.5 space-y-1 text-[11px] tabular-nums">
        <div className="flex items-center justify-between gap-1.5">
          <div className="flex flex-wrap items-center gap-1">
            <span className="rounded bg-emerald-500/20 px-1.5 py-0.2 text-[10px] text-emerald-300">官方积分</span>
            {account.wb_access_label && (
              <span className="rounded border border-slate-700 bg-slate-800/80 px-1.5 py-0.2 text-[10px] text-slate-200">
                {account.wb_access_label}
              </span>
            )}
          </div>
          {onRefreshQuota && (
            <button
              type="button"
              disabled={refreshing}
              onClick={onRefreshQuota}
              className="inline-flex items-center gap-1 rounded border border-slate-700/80 bg-[#0e1422] px-1.5 py-0.5 text-[10px] text-slate-300 hover:text-cyan-200 disabled:opacity-40"
            >
              <RefreshCw className={`h-2.5 w-2.5 ${refreshing ? 'animate-spin' : ''}`} />
              刷新积分
            </button>
          )}
        </div>
        <div className="flex items-center justify-between gap-2">
          <span className="font-semibold text-emerald-200">剩 {fmtQuotaNum(remVal)} / {fmtQuotaNum(totVal)}</span>
          <span className="text-[10px] text-slate-400">已用 {fmtQuotaNum(usedVal)}{pctNum !== null ? ` (${pctNum.toFixed(1)}%)` : ''}</span>
        </div>
        {pctNum !== null && (
          <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
            <div className={`h-full ${barColor(100 - pctNum)}`} style={{ width: `${Math.max(0, 100 - pctNum)}%` }} />
          </div>
        )}
        {gw && (
          <div className="text-[10px] text-cyan-300">
            :8046 24h {gw.ok_24h ?? gw.success_count ?? 0}{gw.err_24h > 0 ? ` · 错 ${gw.err_24h}` : ''}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="rounded-lg border border-slate-800 bg-[#090d16] p-2.5 space-y-1 text-[11px] tabular-nums text-slate-300">
      <div className="flex items-center justify-between gap-1.5">
        <div className="flex flex-wrap items-center gap-1">
          <span className="inline-flex items-center gap-1 text-[10px] font-semibold text-cyan-300">
            <Coins className="h-3 w-3" /> {q.label || (pool === 'chatgpt' ? 'Codex 额度' : '账号状态与额度')}
          </span>
          {(q.tier || account.plan) && (
            <span className="rounded bg-indigo-500/15 px-1.5 py-0.2 text-[10px] text-indigo-300">
              {q.tier || account.plan}
            </span>
          )}
        </div>
        {onRefreshQuota && (
          <button
            type="button"
            disabled={refreshing}
            onClick={onRefreshQuota}
            className="inline-flex items-center gap-1 rounded border border-slate-700/80 bg-[#0e1422] px-1.5 py-0.5 text-[10px] text-slate-300 hover:text-cyan-200 disabled:opacity-40"
          >
            <RefreshCw className={`h-2.5 w-2.5 ${refreshing ? 'animate-spin' : ''}`} />
            刷新
          </button>
        )}
      </div>
      {remPct !== null ? (
        <>
          <div className="flex items-center justify-between gap-2 text-[10px]">
            <span className={textColor(remPct)}>剩余 {remPct.toFixed(1)}%</span>
            {pctNum !== null && <span className="text-slate-400">已用 {pctNum.toFixed(1)}%</span>}
          </div>
          <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
            <div className={`h-full ${barColor(remPct)}`} style={{ width: `${Math.max(0, Math.min(100, remPct))}%` }} />
          </div>
          {q.reset_at && <div className="text-[10px] text-slate-500">重置: {fmtTs(q.reset_at)} ({fmtQuotaCountdown(q.reset_at)})</div>}
        </>
      ) : (
        <div className="flex flex-wrap items-center justify-between gap-2 text-[10px] text-slate-400">
          <span>24h {q.turns_24h ?? account.turns_24h ?? 0} / 7d {q.turns_7d ?? 0} 轮</span>
          <span>429 24h {q.quota_hits_24h ?? 0} · 可选模型 {availModels.length}</span>
        </div>
      )}
      {account.cooldown_sec > 0 && (
        <div className="text-[10px] text-amber-300">冷却剩余: {fmtSec(account.cooldown_sec)}</div>
      )}
      {account.detail && account.status !== 'ok' && (
        <div className="truncate text-[10px] text-amber-200/90" title={account.full_detail || account.detail}>
          {account.detail}
        </div>
      )}
    </div>
  );
}

const INTERNAL_WEBCH_RE = /^webch:(?:webui-probe-|probe-|model-probe-|ui-test-|sub-|webui-(?:grp|sub|rep|ret|rpt)_)/i;

function sanitizeSavedSessionId(sid) {
  const s = String(sid || '');
  return INTERNAL_WEBCH_RE.test(s) ? '' : s;
}

function loadAgentSaved() {
  try {
    const raw = JSON.parse(localStorage.getItem(AGENT_STORAGE_KEY) || 'null');
    if (raw && Array.isArray(raw.tabs) && raw.tabs.length) {
      return {
        tabs: raw.tabs.map((t, idx) => ({
          ...makeTab(t.tabId || idx + 1, t.bot || '', t.account || '', t.model || ''),
          projectId: t.projectId || '',
          sessionId: sanitizeSavedSessionId(t.sessionId),
          clearOffset: Number(t.clearOffset || 0),
          openProjects: t.openProjects && typeof t.openProjects === 'object' ? t.openProjects : {},
        })),
        activeTabId: Number(raw.activeTabId || raw.tabs[0]?.tabId || 1),
        showProject: raw.showProject !== false,
        showSessions: raw.showSessions !== false,
        showExts: raw.showExts !== false,
        onlyValidAccounts: raw.onlyValidAccounts !== false,
        autoSmartGuard: raw.autoSmartGuard !== false,
        layoutMode: raw.layoutMode === 'flow' ? 'flow' : 'aligned',
        middleCollapsed: Boolean(raw.middleCollapsed),
        asideWidth: (() => {
          const w = Number(raw.asideWidth || ASIDE_WIDTH_DEFAULT);
          return Number.isFinite(w) ? Math.max(ASIDE_WIDTH_MIN, Math.min(ASIDE_WIDTH_MAX, Math.round(w))) : ASIDE_WIDTH_DEFAULT;
        })(),
        showBotDesktop: Boolean(raw.showBotDesktop),
        desktopWidth: (() => {
          const w = Number(raw.desktopWidth || DESKTOP_WIDTH_DEFAULT);
          return Number.isFinite(w) ? Math.max(DESKTOP_WIDTH_MIN, Math.min(DESKTOP_WIDTH_MAX, Math.round(w))) : DESKTOP_WIDTH_DEFAULT;
        })(),
      };
    }
  } catch {}
  return null;
}

const _savedAgent = loadAgentSaved();
let nextTabNum = _savedAgent ? Math.max(2, ..._savedAgent.tabs.map((t) => Number(t.tabId || 0) + 1)) : 2;

export default function AgentChatTab({ isActive = true, notify }) {
  const [models, setModels] = useState([]);
  const [tabs, setTabs] = useState(() => _savedAgent?.tabs || [makeTab(1)]);
  const [activeTabId, setActiveTabId] = useState(() => _savedAgent?.activeTabId || 1);

  const [showProject, setShowProject] = useState(() => _savedAgent?.showProject ?? true);
  const [showSessions, setShowSessions] = useState(() => _savedAgent?.showSessions ?? true);
  const [showExts, setShowExts] = useState(() => _savedAgent?.showExts ?? true);
  const [onlyValidAccounts, setOnlyValidAccounts] = useState(() => _savedAgent?.onlyValidAccounts ?? true);
  const [autoSmartGuard, setAutoSmartGuard] = useState(() => _savedAgent?.autoSmartGuard ?? true);
  const [layoutMode, setLayoutMode] = useState(() => _savedAgent?.layoutMode || 'aligned');
  const [middleCollapsed, setMiddleCollapsed] = useState(() => _savedAgent?.middleCollapsed ?? false);
  const [asideWidth, setAsideWidth] = useState(() => _savedAgent?.asideWidth || ASIDE_WIDTH_DEFAULT);
  const [draggingAside, setDraggingAside] = useState(false);
  const [showBotDesktop, setShowBotDesktop] = useState(() => _savedAgent?.showBotDesktop ?? false);
  const [desktopWidth, setDesktopWidth] = useState(() => _savedAgent?.desktopWidth || DESKTOP_WIDTH_DEFAULT);
  const [draggingDesktop, setDraggingDesktop] = useState(false);
  const [isChatExpanded, setIsChatExpanded] = useState(false);
  const splitContainerRef = useRef(null);

  const [accountsMap, setAccountsMap] = useState({});
  const [smartPickMap, setSmartPickMap] = useState({});
  const [smartPicking, setSmartPicking] = useState(false);
  const [treeData, setTreeData] = useState(null);
  const [extData, setExtData] = useState(null);
  const [loadingExts, setLoadingExts] = useState(false);
  const [input, setInput] = useState('');
  const [pendingAttachments, setPendingAttachments] = useState([]);
  const [uploadingAttach, setUploadingAttach] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const fileInputRef = useRef(null);
  const [sendingJobs, setSendingJobs] = useState({});
  const [loadingTree, setLoadingTree] = useState(false);
  const [quotaRefreshing, setQuotaRefreshing] = useState(false);

  const [showInstall, setShowInstall] = useState(false);
  const [extKind, setExtKind] = useState('mcp');
  const [extTransport, setExtTransport] = useState('stdio');
  const [extName, setExtName] = useState('');
  const [extTarget, setExtTarget] = useState('');
  const [extBusy, setExtBusy] = useState(false);

  const [showNewProj, setShowNewProj] = useState(false);
  const [newProjName, setNewProjName] = useState('');
  const [newProjPath, setNewProjPath] = useState('');
  const [creatingProj, setCreatingProj] = useState(false);

  const scrollRef = useRef(null);
  const activeTabRef = useRef(activeTabId);
  const treeReqRef = useRef(0);
  const extReqRef = useRef(0);
  const extBotCacheRef = useRef({});
  const bootstrappedRef = useRef(false);
  const skipNextLoadKeyRef = useRef('');
  const mountedRef = useRef(true);
  const pendingMsgRef = useRef({});
  const pollingJobIdsRef = useRef(new Set());
  const accountsMapRef = useRef(accountsMap);
  accountsMapRef.current = accountsMap;
  const autoSmartGuardRef = useRef(autoSmartGuard);
  autoSmartGuardRef.current = autoSmartGuard;

  const activeTab = useMemo(
    () => tabs.find((t) => t.tabId === activeTabId) || tabs[0],
    [tabs, activeTabId],
  );

  const activeBotEntry = useMemo(
    () => models.find((m) => m.id === activeTab?.bot) || null,
    [models, activeTab?.bot],
  );
  const activePool = activeBotEntry?.pool || activeTab?.bot || '';

  const curJob = sendingJobs[activeTab?.tabId] || null;
  const sending = Boolean(curJob);

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  useEffect(() => {
    activeTabRef.current = activeTab?.tabId;
  }, [activeTab?.tabId]);

  useEffect(() => {
    try {
      const compactTabs = tabs.map((t) => ({
        tabId: t.tabId,
        label: t.label,
        bot: t.bot,
        account: t.account,
        model: t.model || '',
        projectId: t.projectId,
        sessionId: t.sessionId,
        clearOffset: t.clearOffset || 0,
        openProjects: t.openProjects || {},
      }));
      localStorage.setItem(AGENT_STORAGE_KEY, JSON.stringify({
        tabs: compactTabs,
        activeTabId,
        showProject,
        showSessions,
        showExts,
        onlyValidAccounts,
        autoSmartGuard,
        layoutMode,
        middleCollapsed,
        asideWidth,
        showBotDesktop,
        desktopWidth,
      }));
    } catch {}
  }, [tabs, activeTabId, showProject, showSessions, showExts, onlyValidAccounts, autoSmartGuard, layoutMode, middleCollapsed, asideWidth, showBotDesktop, desktopWidth]);

  useEffect(() => {
    if (!isChatExpanded) return undefined;
    const onKey = (e) => {
      if (e.key === 'Escape') setIsChatExpanded(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [isChatExpanded]);

  const startAsideResize = useCallback((e) => {
    if (e.button !== 0 && e.pointerType === 'mouse') return;
    e.preventDefault();
    e.stopPropagation();
    const startX = e.clientX;
    const startW = asideWidth;
    const containerW = splitContainerRef.current?.getBoundingClientRect().width || window.innerWidth;
    const maxByContainer = Math.max(ASIDE_WIDTH_MIN, containerW - CHAT_WIDTH_MIN - 12);
    const maxW = Math.min(ASIDE_WIDTH_MAX, maxByContainer);

    setDraggingAside(true);
    const prevCursor = document.body.style.cursor;
    const prevSelect = document.body.style.userSelect;
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';

    const onMove = (ev) => {
      const nextW = Math.round(Math.max(ASIDE_WIDTH_MIN, Math.min(maxW, startW + (ev.clientX - startX))));
      setAsideWidth(nextW);
    };
    const onUp = () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      window.removeEventListener('pointercancel', onUp);
      document.body.style.cursor = prevCursor;
      document.body.style.userSelect = prevSelect;
      setDraggingAside(false);
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
  }, [asideWidth]);

  const startDesktopResize = useCallback((e) => {
    if (e.button !== 0 && e.pointerType === 'mouse') return;
    e.preventDefault();
    e.stopPropagation();
    const startX = e.clientX;
    const startW = desktopWidth;
    const containerW = splitContainerRef.current?.getBoundingClientRect().width || window.innerWidth;
    const leftUsed = (showProject || showSessions || showExts) && !middleCollapsed ? (asideWidth + 12) : 0;
    const maxByContainer = Math.max(DESKTOP_WIDTH_MIN, containerW - leftUsed - CHAT_WIDTH_MIN - 12);
    const maxW = Math.min(DESKTOP_WIDTH_MAX, maxByContainer);

    setDraggingDesktop(true);
    const prevCursor = document.body.style.cursor;
    const prevSelect = document.body.style.userSelect;
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';

    const onMove = (ev) => {
      const nextW = Math.round(Math.max(DESKTOP_WIDTH_MIN, Math.min(maxW, startW + (startX - ev.clientX))));
      setDesktopWidth(nextW);
    };
    const onUp = () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      window.removeEventListener('pointercancel', onUp);
      document.body.style.cursor = prevCursor;
      document.body.style.userSelect = prevSelect;
      setDraggingDesktop(false);
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
  }, [desktopWidth, asideWidth, showProject, showSessions, showExts, middleCollapsed]);

  function updateTab(tabId, updater) {
    setTabs((prev) => prev.map((t) => (t.tabId === tabId ? updater(t) : t)));
  }

  const loadAccountsForBot = useCallback(async (bot, tabId, currentAccount = '', { force = false, preferSmart = false } = {}) => {
    if (!bot) return [];
    const qs = force ? '&force=1' : '';
    const res = await apiFetch(`/api/solo/accounts?bot=${encodeURIComponent(bot)}&compact=1${qs}`);
    const list = Array.isArray(res?.accounts) ? res.accounts : [];
    const sp = res?.smart_pick || null;
    setAccountsMap((prev) => ({ ...prev, [bot]: list }));
    if (sp) {
      setSmartPickMap((prev) => ({ ...prev, [bot]: sp }));
    }
    if (list.length && tabId) {
      const curObj = currentAccount ? list.find((a) => a.name === currentAccount) : null;
      const curIsValid = Boolean(curObj && (curObj.is_valid_for_chat ?? (curObj.usable || curObj.status === 'ok')));
      const spObj = sp?.account ? list.find((a) => a.name === sp.account) : null;
      const validFallback = spObj || list.find((a) => a.is_valid_for_chat) || list.find((a) => a.status === 'ok') || list[0];
      const shouldReplaceAcct = !curObj || preferSmart || (autoSmartGuard && !curIsValid && Boolean(validFallback?.is_valid_for_chat));
      const chosenObj = shouldReplaceAcct ? validFallback : curObj;
      updateTab(tabId, (t) => {
        const nextAcct = chosenObj?.name || '';
        const nextModel = pickStrongestModelForAccount(
          chosenObj,
          shouldReplaceAcct ? '' : t.model,
          autoSmartGuard || preferSmart,
        );
        return { ...t, account: nextAcct, model: nextModel };
      });
    }
    return list;
  }, [autoSmartGuard]);

  const runOneClickSmartPick = useCallback(async ({ excludeCurrent = false, targetBot = '' } = {}) => {
    const curTab = activeTab;
    const bot = targetBot || curTab?.bot;
    if (!bot || !curTab) return;
    setSmartPicking(true);
    try {
      const excl = excludeCurrent && curTab.account ? [curTab.account] : [];
      const sp = await apiFetch('/api/solo/smart-pick', {
        method: 'POST',
        body: JSON.stringify({ bot, exclude_accounts: excl }),
      });
      setSmartPickMap((prev) => ({ ...prev, [bot]: sp }));
      if (sp?.ok && sp.account) {
        updateTab(curTab.tabId, (t) => ({
          ...t,
          bot,
          label: models.find((m) => m.id === bot)?.display || bot,
          account: sp.account,
          model: sp.model || '',
        }));
        notify(
          `已智能优选 ${sp.account}${sp.tier ? ` (${sp.tier})` : ''} · 已勾选最强模型 ${sp.model_display || sp.model || '默认'}`,
          'success',
        );
      } else if (Array.isArray(sp?.fallback_bots) && sp.fallback_bots.length > 0) {
        const fb = sp.fallback_bots[0];
        notify(`${bot} 当前无可用有效账号，建议一键切换至 ${fb.display} (${fb.ok_count} 号可用)`, 'warning');
      } else {
        notify(sp?.reason || '当前暂无其他有效账号可切换', 'warning');
      }
    } catch (e) {
      notify(`智能选号选模失败: ${e.message}`, 'error');
    } finally {
      setSmartPicking(false);
    }
  }, [activeTab, models, notify]);

  useEffect(() => {
    let cancelled = false;
    const initTab = activeTab;
    const qs = new URLSearchParams({
      smart: autoSmartGuard ? '1' : '0',
      bot: initTab?.bot || '',
      account: initTab?.account || '',
      model: initTab?.model || '',
      project_id: initTab?.projectId || '',
      session_id: initTab?.sessionId || '',
    });
    apiFetch(`/api/solo/bootstrap?${qs.toString()}`, { timeoutMs: 20000 })
      .then((res) => {
        if (cancelled || !res?.ok) return;
        bootstrappedRef.current = true;
        const mList = Array.isArray(res.models) ? res.models : [];
        setModels(mList);
        const rBot = res.bot || mList[0]?.id || '';
        const rAccts = Array.isArray(res.accounts) ? res.accounts : [];
        if (rBot) {
          setAccountsMap((prev) => ({ ...prev, [rBot]: rAccts }));
          if (res.smart_pick) {
            setSmartPickMap((prev) => ({ ...prev, [rBot]: res.smart_pick }));
          }
        }
        if (res.tree) {
          setTreeData(res.tree);
        }
        const rAcct = res.resolved_account || '';
        const rModel = res.resolved_model || '';
        const rPid = res.resolved_project_id || '';
        const rSid = res.resolved_session_id || '';
        const rMsgs = Array.isArray(res.messages) ? res.messages : [];
        const finalBsMsgs = res.active_job && initTab?.tabId
          ? attachActiveSoloJob(initTab.tabId, res.active_job, rMsgs)
          : rMsgs;
        skipNextLoadKeyRef.current = `${rBot}|${rPid}|${rSid}`;
        setTabs((prev) =>
          prev.map((t) => {
            if (t.tabId === initTab?.tabId) {
              const openProjects = { ...t.openProjects };
              if (rPid && openProjects[rPid] === undefined) openProjects[rPid] = true;
              return {
                ...t,
                bot: rBot || t.bot,
                label: mList.find((m) => m.id === (rBot || t.bot))?.display || rBot || t.label,
                account: rAcct || t.account,
                model: rModel !== undefined ? rModel : t.model,
                projectId: rPid || t.projectId,
                sessionId: rSid || t.sessionId,
                messages: finalBsMsgs,
                openProjects,
              };
            }
            return t.bot ? t : { ...t, bot: rBot, label: mList.find((m) => m.id === rBot)?.display || rBot };
          }),
        );
      })
      .catch((e) => {
        bootstrappedRef.current = true;
        const loadModelsFallback = (attempt = 0) => apiFetch('/api/solo/models')
          .then((res) => {
            if (cancelled) return;
            const list = Array.isArray(res?.models) ? res.models : [];
            setModels(list);
            if (list.length) {
              setTabs((prev) =>
                prev.map((t) => (t.bot ? t : { ...t, bot: list[0].id, label: list[0].display || list[0].id })),
              );
            }
          })
          .catch(() => {
            if (cancelled) return;
            if (attempt < 2) {
              setTimeout(() => { if (!cancelled) loadModelsFallback(attempt + 1); }, 2500);
            } else {
              notify(`加载智能对话初始化失败: ${e.message}`, 'error');
            }
          });
        loadModelsFallback(0);
      });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    if (!bootstrappedRef.current) return undefined;
    const bot = activeTab?.bot;
    if (!bot) return undefined;
    const curKeyPrefix = `${bot}|`;
    if (skipNextLoadKeyRef.current && skipNextLoadKeyRef.current.startsWith(curKeyPrefix)) {
      return undefined;
    }
    let cancelled = false;
    loadAccountsForBot(bot, activeTab.tabId, activeTab.account).catch((e) => {
      if (!cancelled) notify(`加载账号失败: ${e.message}`, 'error');
    });
    return () => { cancelled = true; };
  }, [activeTab?.bot, activeTab?.tabId, loadAccountsForBot]);

  async function refreshCurrentAccountQuota() {
    const bot = activeTab?.bot;
    const acct = activeTab?.account;
    if (!bot) return;
    setQuotaRefreshing(true);
    try {
      if (activePool === 'antigravity') {
        const res = await apiFetch('/api/pools/antigravity/quotas/refresh', {
          method: 'POST',
          body: JSON.stringify(acct ? { account: acct } : {}),
        });
        const healed = Array.isArray(res?.healed_quota_cooldowns) ? res.healed_quota_cooldowns.length : 0;
        notify(`已刷新 ${acct || 'Antigravity'} 实时额度与可用模型${healed ? ` · 解除冷却 ${healed} 个` : ''}`, 'success');
      } else if (activePool === 'workbuddy') {
        await apiFetch('/api/pools/workbuddy/credits/refresh', {
          method: 'POST',
          body: JSON.stringify(acct ? { account: acct } : {}),
        });
        notify(`已刷新 ${acct || 'WorkBuddy'} 官方积分`, 'success');
      } else if (activePool === 'chatgpt') {
        await apiFetch('/api/gateway/quotas/refresh', { method: 'POST', body: '{}' });
        notify('已刷新 Codex 池实时额度', 'success');
      }
      await loadAccountsForBot(bot, activeTab.tabId, acct);
    } catch (e) {
      notify(`刷新额度失败: ${e.message}`, 'error');
    } finally {
      setQuotaRefreshing(false);
    }
  }

  async function refreshTreeOnly(bot, account, curTabId, { force = false } = {}) {
    if (!bot) return;
    const reqSeq = ++treeReqRef.current;
    setLoadingTree(true);
    try {
      const qs = force ? '&force=1' : '';
      const tr = await apiFetch(`/api/solo/tree?bot=${encodeURIComponent(bot)}&account=${encodeURIComponent(account || '')}${qs}`);
      if (reqSeq !== treeReqRef.current || activeTabRef.current !== curTabId) return;
      setTreeData(tr);
      const projects = tr?.projects || [];
      if (projects.length) {
        updateTab(curTabId, (t) => {
          const hasP = projects.some((p) => p.project_id === t.projectId);
          const pid = hasP ? t.projectId : projects[0].project_id;
          const proj = projects.find((p) => p.project_id === pid) || projects[0];
          const sids = proj?.sessions || [];
          const cleanCurSid = sanitizeSavedSessionId(t.sessionId);
          const hasS = Boolean(cleanCurSid && sids.some((s) => s.session_id === cleanCurSid));
          const sid = hasS ? cleanCurSid : (sids[0]?.session_id || '');
          const openProjects = { ...t.openProjects };
          if (pid && openProjects[pid] === undefined) openProjects[pid] = true;
          return { ...t, projectId: pid, sessionId: sid, openProjects };
        });
      }
    } catch (e) {
      notify(`加载工作区失败: ${e.message}`, 'error');
    } finally {
      if (reqSeq === treeReqRef.current) setLoadingTree(false);
    }
  }

  async function refreshExtsOnly(bot, { force = false } = {}) {
    if (!bot) return;
    if (!force && extBotCacheRef.current[bot]) {
      setExtData(extBotCacheRef.current[bot]);
      return;
    }
    const reqSeq = ++extReqRef.current;
    setLoadingExts(true);
    try {
      const qs = force ? '&force=1' : '';
      const ex = await apiFetch(`/api/solo/extensions?bot=${encodeURIComponent(bot)}${qs}`);
      extBotCacheRef.current[bot] = ex;
      if (reqSeq === extReqRef.current) setExtData(ex);
    } catch {
      // keep existing extData silently on background failure
    } finally {
      if (reqSeq === extReqRef.current) setLoadingExts(false);
    }
  }

  async function refreshTreeAndExts(bot, account, curTabId, { force = false } = {}) {
    refreshTreeOnly(bot, account, curTabId, { force });
    if (showExts) refreshExtsOnly(bot, { force });
    if (force || models.length === 0) {
      apiFetch(`/api/solo/models${force ? '?force=1' : ''}`)
        .then((res) => {
          const list = Array.isArray(res?.models) ? res.models : [];
          if (list.length) setModels(list);
        })
        .catch(() => {});
    }
    if (force) loadAccountsForBot(bot, curTabId, account, { force: true }).catch(() => {});
  }

  useEffect(() => {
    if (!bootstrappedRef.current) return;
    if (activeTab?.bot) {
      const curKeyPrefix = `${activeTab.bot}|`;
      if (skipNextLoadKeyRef.current && skipNextLoadKeyRef.current.startsWith(curKeyPrefix)) {
        return;
      }
      refreshTreeOnly(activeTab.bot, activeTab.account, activeTab.tabId);
    }
  }, [activeTab?.bot, activeTab?.tabId]);

  useEffect(() => {
    if (activeTab?.bot && showExts) {
      const tmr = setTimeout(() => {
        refreshExtsOnly(activeTab.bot);
      }, bootstrappedRef.current ? 40 : 320);
      return () => clearTimeout(tmr);
    }
    return undefined;
  }, [activeTab?.bot, showExts]);

  useEffect(() => {
    if (!bootstrappedRef.current) return undefined;
    const bot = activeTab?.bot;
    const acct = activeTab?.account;
    const pid = activeTab?.projectId;
    const sid = activeTab?.sessionId;
    if (!bot || !pid || !sid) return undefined;
    const curTabId = activeTab.tabId;
    const sessKey = `${bot}|${pid}|${sid}`;
    if (skipNextLoadKeyRef.current === sessKey) {
      skipNextLoadKeyRef.current = '';
      return undefined;
    }
    let cancelled = false;
    apiFetch(
      `/api/solo/messages?bot=${encodeURIComponent(bot)}&account=${encodeURIComponent(acct || '')}&project_id=${encodeURIComponent(pid)}&session_id=${encodeURIComponent(sid)}`,
    )
      .then((res) => {
        if (cancelled) return;
        const msgs = Array.isArray(res?.messages) ? res.messages : [];
        let merged = msgs;
        if (res?.active_job && res.active_job.status === 'running') {
          merged = attachActiveSoloJob(curTabId, res.active_job, msgs);
        } else {
          const pend = pendingMsgRef.current[curTabId];
          if (pend && pend.sessionKey === sessKey && sendingJobs[curTabId]) {
            merged = [...msgs, pend.msg];
          }
        }
        updateTab(curTabId, (t) => ({ ...t, messages: merged, clearOffset: 0 }));
      })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [activeTab?.bot, activeTab?.projectId, activeTab?.sessionId]);

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [activeTab?.messages?.length, sending, curJob?.partialText]);

  async function runSoloJobPollLoop({
    curTabId,
    jobId,
    startedAt,
    chosenBot,
    chosenAcct,
    chosenModel,
    chosenPid,
    chosenSid,
    humanMsg,
    curObj,
    autoGuard,
  }) {
    if (!jobId || pollingJobIdsRef.current.has(jobId)) return;
    pollingJobIdsRef.current.add(jobId);
    try {
      let finalSt = null;
      let pollErrs = 0;
      let recoveredFromHistory = false;
      while (mountedRef.current) {
        await new Promise((r) => setTimeout(r, 450));
        if (!mountedRef.current) return;
        let st = null;
        try {
          st = await apiFetch(`/api/solo/chat/status?job_id=${encodeURIComponent(jobId)}`, { timeoutMs: 20000 });
          pollErrs = 0;
        } catch (pollErr) {
          if (pollErr?.status === 404 && chosenPid && chosenSid) {
            try {
              const msgRes = await apiFetch(
                `/api/solo/messages?bot=${encodeURIComponent(chosenBot)}&account=${encodeURIComponent(chosenAcct || '')}&project_id=${encodeURIComponent(chosenPid)}&session_id=${encodeURIComponent(chosenSid)}`,
                { timeoutMs: 12000 },
              );
              const histMsgs = Array.isArray(msgRes?.messages) ? msgRes.messages : [];
              const newerReply = histMsgs.find(
                (m) => (m?.role === 'bot' || m?.role === 'system') && Number(m?.ts || 0) >= ((humanMsg?.ts || 0) - 2),
              );
              if (newerReply) {
                delete pendingMsgRef.current[curTabId];
                updateTab(curTabId, (t) => ({ ...t, messages: histMsgs, clearOffset: 0 }));
                recoveredFromHistory = true;
                break;
              }
            } catch {
              // ignore history probe failure and fall through to 404 error
            }
          }
          if (pollErr?.status === 404) {
            throw new Error('任务状态已失效（可能是后台服务刚重启），请检查历史记录后重试');
          }
          pollErrs += 1;
          if (pollErrs > 12) {
            throw pollErr;
          }
          setSendingJobs((prev) => (
            prev[curTabId]
              ? {
                  ...prev,
                  [curTabId]: {
                    ...prev[curTabId],
                    detail: `状态轮询重连中 (${pollErrs}/12)...`,
                  },
                }
              : prev
          ));
          await new Promise((r) => setTimeout(r, 1500));
          continue;
        }
        setSendingJobs((prev) => (
          prev[curTabId]
            ? {
                ...prev,
                [curTabId]: {
                  ...prev[curTabId],
                  elapsedSec: Number(st.elapsed_sec ?? ((Date.now() - startedAt) / 1000)),
                  account: st.account || prev[curTabId].account,
                  model: st.model || prev[curTabId].model,
                  stage: st.stage || 'running',
                  detail: st.detail || prev[curTabId].detail,
                  partialText: st.partial_text || '',
                  events: Array.isArray(st.events) ? st.events : [],
                  traceSteps: Array.isArray(st.trace_steps) ? st.trace_steps : (prev[curTabId].traceSteps || []),
                },
              }
            : prev
        ));
        if (st.status !== 'running') {
          finalSt = st;
          break;
        }
      }
      if (recoveredFromHistory) {
        refreshTreeOnly(chosenBot, chosenAcct, curTabId, { force: true });
        return;
      }
      if (!finalSt) return;
      delete pendingMsgRef.current[curTabId];
      if (finalSt.status === 'cancelled') {
        updateTab(curTabId, (t) => ({
          ...t,
          messages: [...t.messages, { role: 'system', text: '已取消本次回复', ts: Date.now() / 1000 }],
        }));
      } else if (finalSt.status === 'error') {
        throw new Error(finalSt.error || '执行失败');
      } else {
        const res = finalSt.result || {};
        const finalAcct = res?.account || chosenAcct;
        const finalModel = res?.model || chosenModel;
        const botMsg = {
          role: res?.ok ? 'bot' : 'system',
          text: String(res?.reply || '无响应内容'),
          ts: Date.now() / 1000,
          meta: {
            bot: chosenBot,
            account: finalAcct,
            model: finalModel,
            state: res?.state,
            detail: res?.detail,
            thinking_sec: res?.thinking_sec,
            thinking_trace: Array.isArray(res?.thinking_trace) ? res.thinking_trace : [],
          },
        };
        const acctList = accountsMapRef.current[chosenBot] || [];
        const finalAcctObj = acctList.find((a) => a.name === finalAcct) || curObj;
        const curAutoGuard = autoSmartGuardRef.current;
        const tabNextModel = res?.ok
          ? normalizeTabModelSelection(chosenBot, chosenModel, finalModel, finalAcctObj, curAutoGuard)
          : '';
        updateTab(curTabId, (t) => ({
          ...t,
          account: res?.ok && finalAcct ? finalAcct : t.account,
          model: res?.ok && tabNextModel ? tabNextModel : t.model,
          projectId: res?.project_id || t.projectId,
          sessionId: res?.session_id || t.sessionId,
          messages: [...t.messages, botMsg],
        }));
        if (!res?.ok) {
          loadAccountsForBot(chosenBot, curTabId, curAutoGuard ? '' : finalAcct, { force: true, preferSmart: curAutoGuard }).catch(() => {});
        } else {
          refreshTreeOnly(chosenBot, finalAcct, curTabId, { force: true });
        }
      }
    } catch (err) {
      delete pendingMsgRef.current[curTabId];
      updateTab(curTabId, (t) => ({
        ...t,
        messages: [...t.messages, { role: 'system', text: `调用失败: ${err.message}`, ts: Date.now() / 1000 }],
      }));
      notify(`对话失败: ${err.message}`, 'error');
    } finally {
      pollingJobIdsRef.current.delete(jobId);
      delete pendingMsgRef.current[curTabId];
      setSendingJobs((prev) => {
        if (!prev[curTabId] || (prev[curTabId].jobId && prev[curTabId].jobId !== jobId)) return prev;
        const copy = { ...prev };
        delete copy[curTabId];
        return copy;
      });
    }
  }

  function attachActiveSoloJob(curTabId, activeJob, baseMsgs) {
    if (!activeJob || activeJob.status !== 'running' || !activeJob.job_id) {
      return baseMsgs;
    }
    const jBot = activeJob.bot || '';
    const jPid = activeJob.project_id || '';
    const jSid = activeJob.session_id || '';
    const jAcct = activeJob.account || '';
    const jModel = activeJob.model || '';
    const jAt = Number(activeJob.started_at || (Date.now() / 1000));
    const jAtts = Array.isArray(activeJob.attachments) ? activeJob.attachments : [];
    const jText = String(activeJob.message || '').trim() || (jAtts.length ? `[发送了 ${jAtts.length} 个附件]` : '正在恢复进行中的提问...');
    const humanMsg = {
      role: 'human',
      text: jText,
      ts: jAt,
      meta: {
        bot: jBot,
        account: jAcct,
        model: jModel,
        ...(jAtts.length ? { attachments: jAtts } : {}),
      },
    };
    const sessKey = `${jBot}|${jPid}|${jSid}`;
    pendingMsgRef.current[curTabId] = { sessionKey: sessKey, msg: humanMsg };
    const lastMsg = baseMsgs.length ? baseMsgs[baseMsgs.length - 1] : null;
    const merged = (
      lastMsg && lastMsg.role === 'human' && String(lastMsg.text || '').trim() === jText && Math.abs(Number(lastMsg.ts || 0) - jAt) < 120
    ) ? baseMsgs : [...baseMsgs, humanMsg];

    setSendingJobs((prev) => ({
      ...prev,
      [curTabId]: {
        jobId: activeJob.job_id,
        startedAt: jAt * 1000,
        elapsedSec: Number(activeJob.elapsed_sec || 0),
        account: jAcct,
        model: jModel,
        stage: activeJob.stage || 'running',
        detail: activeJob.detail || '正在恢复后台执行状态...',
        partialText: activeJob.partial_text || '',
        events: Array.isArray(activeJob.events) ? activeJob.events : [],
        traceSteps: Array.isArray(activeJob.trace_steps) ? activeJob.trace_steps : [],
      },
    }));
    runSoloJobPollLoop({
      curTabId,
      jobId: activeJob.job_id,
      startedAt: jAt * 1000,
      chosenBot: jBot,
      chosenAcct: jAcct,
      chosenModel: jModel,
      chosenPid: jPid,
      chosenSid: jSid,
      humanMsg,
      curObj: (accountsMap[jBot] || []).find((a) => a.name === jAcct) || null,
      autoGuard: autoSmartGuard,
    });
    return merged;
  }

  function addTab() {
    const id = nextTabNum++;
    const viable = models.filter((m) => Number(m.ok_count || 0) > 0);
    const defBot = viable[0]?.id || models[0]?.id || '';
    const tab = makeTab(id, defBot, '');
    setTabs((prev) => [...prev, tab]);
    setActiveTabId(id);
  }

  function closeTab(id, e) {
    e?.stopPropagation?.();
    if (tabs.length <= 1) return;
    const next = tabs.filter((t) => t.tabId !== id);
    setTabs(next);
    if (activeTabId === id) setActiveTabId(next[0].tabId);
  }

  async function createProject(e) {
    e?.preventDefault?.();
    const name = (newProjName || '').trim();
    if (!name) {
      notify('请输入新 Project 名称', 'warning');
      return;
    }
    setCreatingProj(true);
    try {
      const res = await apiFetch('/api/solo/project', {
        method: 'POST',
        body: JSON.stringify({
          bot: activeTab.bot,
          account: activeTab.account,
          name,
          project_path: (newProjPath || '').trim(),
        }),
      });
      setNewProjName('');
      setNewProjPath('');
      setShowNewProj(false);
      await refreshTreeOnly(activeTab.bot, activeTab.account, activeTab.tabId, { force: true });
      updateTab(activeTab.tabId, (t) => ({
        ...t,
        projectId: res.project_id,
        sessionId: res.session_id,
        messages: [],
        clearOffset: 0,
        openProjects: { ...t.openProjects, [res.project_id]: true },
      }));
      notify(`已创建全号共享 Project「${res.name}」`, 'success');
    } catch (err) {
      notify(`新建 Project 失败: ${err.message}`, 'error');
    } finally {
      setCreatingProj(false);
    }
  }

  async function createSession(projectId) {
    try {
      const res = await apiFetch('/api/solo/session', {
        method: 'POST',
        body: JSON.stringify({
          bot: activeTab.bot,
          account: activeTab.account,
          project_id: projectId || activeTab.projectId,
        }),
      });
      await refreshTreeOnly(activeTab.bot, activeTab.account, activeTab.tabId, { force: true });
      updateTab(activeTab.tabId, (t) => ({
        ...t,
        projectId: res.project_id,
        sessionId: res.session_id,
        messages: [],
        clearOffset: 0,
      }));
    } catch (e) {
      notify(`新建会话失败: ${e.message}`, 'error');
    }
  }

  async function deleteTarget(projectId, sessionId = '') {
    const label = sessionId ? `会话 ${sessionId}` : `Project ${projectId}`;
    if (!window.confirm(`确认删除 ${label}？`)) return;
    try {
      await apiFetch('/api/solo/delete', {
        method: 'POST',
        body: JSON.stringify({ bot: activeTab.bot, project_id: projectId, session_id: sessionId }),
      });
      notify(`已删除 ${label}`, 'success');
      if (!sessionId && activeTab.projectId === projectId) {
        updateTab(activeTab.tabId, (t) => ({ ...t, projectId: '', sessionId: '', messages: [] }));
      } else if (sessionId && activeTab.sessionId === sessionId) {
        updateTab(activeTab.tabId, (t) => ({ ...t, sessionId: '', messages: [] }));
      }
      refreshTreeOnly(activeTab.bot, activeTab.account, activeTab.tabId, { force: true });
    } catch (e) {
      notify(`删除失败: ${e.message}`, 'error');
    }
  }

  async function handleExtMutate(action, kind, name, target = '') {
    setExtBusy(true);
    try {
      await apiFetch('/api/solo/extensions', {
        method: 'POST',
        body: JSON.stringify({
          bot: activeTab.bot,
          action,
          kind,
          name,
          target,
          transport: extTransport,
        }),
      });
      notify(`${action} ${name} 成功`, 'success');
      setExtName('');
      setExtTarget('');
      setShowInstall(false);
      refreshExtsOnly(activeTab.bot, { force: true });
    } catch (e) {
      notify(`操作失败: ${e.message}`, 'error');
    } finally {
      setExtBusy(false);
    }
  }

  function execScreenClear() {
    updateTab(activeTab.tabId, (t) => ({ ...t, clearOffset: t.messages.length }));
  }

  function restoreScreenHistory() {
    updateTab(activeTab.tabId, (t) => ({ ...t, clearOffset: 0 }));
  }

  async function cancelTabJob(tabId) {
    const job = sendingJobs[tabId];
    if (!job?.jobId) return;
    setSendingJobs((prev) => (
      prev[tabId] ? { ...prev, [tabId]: { ...prev[tabId], detail: '正在中断后台与网页桥接任务...' } } : prev
    ));
    try {
      await apiFetch('/api/solo/chat/cancel', {
        method: 'POST',
        timeoutMs: 12000,
        body: JSON.stringify({ job_id: job.jobId }),
      });
    } catch (e) {
      notify(`中断任务失败: ${e.message}`, 'error');
    }
  }

  function fmtFileSize(bytes) {
    const n = Number(bytes || 0);
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  }

  async function uploadAttachmentFiles(fileList) {
    const files = Array.from(fileList || []).filter(Boolean);
    if (!files.length) return;
    setUploadingAttach(true);
    try {
      const fd = new FormData();
      for (const f of files) {
        fd.append('files', f, f.name || 'upload.bin');
      }
      const res = await fetch('/api/solo/upload', {
        method: 'POST',
        credentials: 'include',
        body: fd,
      });
      let data = null;
      try {
        data = await res.json();
      } catch {
        data = null;
      }
      if (!res.ok || !data?.ok) {
        throw new Error((data && data.error) || `上传失败 (HTTP ${res.status})`);
      }
      const added = Array.isArray(data.attachments) ? data.attachments : (data.attachment ? [data.attachment] : []);
      if (added.length) {
        setPendingAttachments((prev) => [...prev, ...added].slice(0, 12));
      }
    } catch (err) {
      notify(err?.message || '上传附件失败', 'error');
    } finally {
      setUploadingAttach(false);
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  }

  function handlePasteFiles(e) {
    const dt = e.clipboardData;
    if (!dt) return;
    const files = [];
    if (dt.files && dt.files.length) {
      for (const f of dt.files) files.push(f);
    } else if (dt.items && dt.items.length) {
      for (const it of dt.items) {
        if (it.kind === 'file') {
          const f = it.getAsFile();
          if (f) files.push(f);
        }
      }
    }
    if (files.length) {
      e.preventDefault();
      uploadAttachmentFiles(files);
    }
  }

  function handleDropFiles(e) {
    e.preventDefault();
    setDragOver(false);
    const files = e.dataTransfer?.files;
    if (files && files.length) {
      uploadAttachmentFiles(files);
    }
  }

  async function sendMessage(e) {
    e?.preventDefault?.();
    const text = (input || '').trim();
    const attsToSend = pendingAttachments.slice();
    if (!text && !attsToSend.length) return;
    const curTabId = activeTab?.tabId;
    if (sendingJobs[curTabId]) return;
    setInput('');
    setPendingAttachments([]);
    if (text === 'clear' || text === '/clear') {
      execScreenClear();
      return;
    }
    if (!activeTab?.bot) {
      notify('请先选择 Agent 模型', 'warning');
      return;
    }
    let chosenBot = activeTab.bot;
    let chosenAcct = activeTab.account || '';
    let chosenModel = activeTab.model || '';
    const curList = accountsMap[chosenBot] || [];
    const curObj = curList.find((a) => a.name === chosenAcct);
    if (autoSmartGuard) {
      const curHasStrongPro = chosenBot !== 'geminiweb' || Boolean(
        curObj && Array.isArray(curObj.available_models)
        && curObj.available_models.some((m) => m && String(m.id || '').toLowerCase() !== 'auto' && !m.warning && m.usable_now !== false),
      );
      if (!curObj || curObj.is_valid_for_chat === false || !curHasStrongPro) {
        const sp = smartPickMap[chosenBot];
        const proCand = chosenBot === 'geminiweb'
          ? curList.find((a) => a.is_valid_for_chat && Array.isArray(a.available_models) && a.available_models.some((m) => m && String(m.id || '').toLowerCase() !== 'auto' && !m.warning && m.usable_now !== false))
          : null;
        const bestValid = (sp?.account && curList.find((a) => a.name === sp.account))
          || proCand
          || curList.find((a) => a.is_valid_for_chat)
          || curObj;
        if (bestValid && bestValid.name && bestValid.name !== chosenAcct) {
          const reasonLbl = (!curObj || curObj.is_valid_for_chat === false) ? '已自动跳过失效账号' : '当前免费号锁 Pro 模型，已自动升级';
          chosenAcct = bestValid.name;
          chosenModel = pickStrongestModelForAccount(bestValid, '', true);
          updateTab(curTabId, (t) => ({ ...t, account: chosenAcct, model: chosenModel }));
          notify(`${reasonLbl}，切换为有效账号 ${chosenAcct} (${chosenModel || '最强模型'})`, 'info');
        }
      }
      if (!chosenModel || (chosenBot !== 'cursor' && String(chosenModel).trim().toLowerCase() === 'auto')) {
        const targetObj = curList.find((a) => a.name === chosenAcct) || curObj;
        const upgraded = pickStrongestModelForAccount(targetObj, '', true);
        if (upgraded) {
          chosenModel = upgraded;
          updateTab(curTabId, (t) => ({ ...t, model: chosenModel }));
        }
      }
    }
    const chosenPid = activeTab.projectId;
    const chosenSid = activeTab.sessionId;
    const sessKey = `${chosenBot}|${chosenPid}|${chosenSid}`;
    const humanMsg = {
      role: 'human',
      text: text || (attsToSend.length ? `[发送了 ${attsToSend.length} 个附件]` : ''),
      ts: Date.now() / 1000,
      meta: {
        bot: chosenBot,
        account: chosenAcct,
        model: chosenModel,
        ...(attsToSend.length ? { attachments: attsToSend } : {}),
      },
    };
    pendingMsgRef.current[curTabId] = { sessionKey: sessKey, msg: humanMsg };
    updateTab(curTabId, (t) => ({ ...t, messages: [...t.messages, humanMsg] }));

    const startedAt = Date.now();
    setSendingJobs((prev) => ({
      ...prev,
      [curTabId]: {
        jobId: '',
        startedAt,
        elapsedSec: 0,
        account: chosenAcct,
        model: chosenModel,
        stage: 'starting',
        detail: '正在提交任务...',
        partialText: '',
        events: [],
        traceSteps: [],
      },
    }));

    try {
      let startRes = null;
      let usedLegacySync = false;
      try {
        startRes = await apiFetch('/api/solo/chat/start', {
          method: 'POST',
          timeoutMs: 15000,
          body: JSON.stringify({
            bot: chosenBot,
            account: chosenAcct,
            model: chosenModel,
            project_id: chosenPid,
            session_id: chosenSid,
            message: text,
            attachments: attsToSend,
            auto_failover: autoSmartGuard,
          }),
        });
      } catch (startErr) {
        if (startErr?.status === 404) {
          usedLegacySync = true;
          const syncRes = await apiFetch('/api/solo/chat', {
            method: 'POST',
            timeoutMs: 260000,
            body: JSON.stringify({
              bot: chosenBot,
              account: chosenAcct,
              model: chosenModel,
              project_id: chosenPid,
              session_id: chosenSid,
              message: text,
              attachments: attsToSend,
              auto_failover: autoSmartGuard,
            }),
          });
          startRes = { status: 'done', result: syncRes };
        } else {
          throw startErr;
        }
      }

      if (usedLegacySync) {
        const res = startRes?.result || {};
        const finalAcct = res?.account || chosenAcct;
        const finalModel = res?.model || chosenModel;
        const botMsg = {
          role: res?.ok ? 'bot' : 'system',
          text: String(res?.reply || '无响应内容'),
          ts: Date.now() / 1000,
          meta: {
            bot: chosenBot,
            account: finalAcct,
            model: finalModel,
            state: res?.state,
            detail: res?.detail,
            thinking_sec: res?.thinking_sec,
            thinking_trace: Array.isArray(res?.thinking_trace) ? res.thinking_trace : [],
          },
        };
        delete pendingMsgRef.current[curTabId];
        updateTab(curTabId, (t) => ({
          ...t,
          account: res?.ok && finalAcct ? finalAcct : t.account,
          projectId: res?.project_id || t.projectId,
          sessionId: res?.session_id || t.sessionId,
          messages: [...t.messages, botMsg],
        }));
        setSendingJobs((prev) => {
          const copy = { ...prev };
          delete copy[curTabId];
          return copy;
        });
        return;
      }

      const jobId = startRes?.job_id;
      if (!jobId) throw new Error('未返回 job_id');
      setSendingJobs((prev) => (
        prev[curTabId] ? { ...prev, [curTabId]: { ...prev[curTabId], jobId } } : prev
      ));
      await runSoloJobPollLoop({
        curTabId,
        jobId,
        startedAt,
        chosenBot,
        chosenAcct,
        chosenModel,
        chosenPid,
        chosenSid,
        humanMsg,
        curObj,
        autoGuard: autoSmartGuard,
      });
    } catch (err) {
      if (err?.status === 409 && err?.data?.state === 'session_busy' && err?.data?.active_job?.job_id) {
        // Restore input text and take over the active running job seamlessly instead of duplicating or erroring.
        setInput(text);
        setPendingAttachments(attsToSend);
        updateTab(curTabId, (t) => ({
          ...t,
          messages: attachActiveSoloJob(
            curTabId,
            err.data.active_job,
            t.messages.filter((m) => m !== humanMsg),
          ),
        }));
        notify(err.message || '当前会话已有进行中的任务，已自动接管显示', 'info');
        return;
      }
      delete pendingMsgRef.current[curTabId];
      updateTab(curTabId, (t) => ({
        ...t,
        messages: [...t.messages, { role: 'system', text: `调用失败: ${err.message}`, ts: Date.now() / 1000 }],
      }));
      notify(`对话失败: ${err.message}`, 'error');
      setSendingJobs((prev) => {
        if (!prev[curTabId]) return prev;
        const copy = { ...prev };
        delete copy[curTabId];
        return copy;
      });
    }
  }

  const accounts = accountsMap[activeTab?.bot] || [];
  const validAccounts = useMemo(
    () => accounts.filter((a) => (a.is_valid_for_chat !== undefined ? Boolean(a.is_valid_for_chat) : (a.usable || a.status === 'ok'))),
    [accounts],
  );
  const displayedAccounts = useMemo(() => {
    if (!onlyValidAccounts || validAccounts.length === 0) return accounts;
    if (activeTab?.account && !validAccounts.some((a) => a.name === activeTab.account)) {
      const curExtra = accounts.find((a) => a.name === activeTab.account);
      return curExtra ? [curExtra, ...validAccounts] : validAccounts;
    }
    return validAccounts;
  }, [accounts, validAccounts, onlyValidAccounts, activeTab?.account]);
  const curSmartPick = smartPickMap[activeTab?.bot] || null;
  const selectedAccountObj = accounts.find((a) => a.name === activeTab?.account);
  const accountModels = useMemo(
    () => (Array.isArray(selectedAccountObj?.available_models) ? selectedAccountObj.available_models : []),
    [selectedAccountObj],
  );
  const selectedModelObj = useMemo(
    () => accountModels.find((m) => m.id === activeTab?.model) || null,
    [accountModels, activeTab?.model],
  );
  const strongestModel = selectedAccountObj?.strongest_model || selectedAccountObj?.recommended_model || accountModels.find((m) => !m.warning)?.id || accountModels[0]?.id || '';
  const recommendedModel = strongestModel;
  const visibleMsgs = (activeTab?.messages || []).slice(activeTab?.clearOffset || 0);
  const projects = treeData?.projects || [];
  const activeProjectPath = useMemo(() => {
    const found = projects.find((p) => p.id === activeTab?.projectId || p.project_id === activeTab?.projectId);
    return found?.path || found?.cwd || '';
  }, [projects, activeTab?.projectId]);

  const handleAccountChange = (nextAcctName) => {
    const nextAcctObj = accounts.find((a) => a.name === nextAcctName);
    updateTab(activeTab.tabId, (t) => {
      const nextModel = pickStrongestModelForAccount(nextAcctObj, t.model, true);
      return { ...t, account: nextAcctName, model: nextModel };
    });
  };

  const hasMiddleContent = showProject || showSessions || showExts;
  const showMiddlePane = hasMiddleContent && !middleCollapsed;
  const isAligned = layoutMode === 'aligned';

  return (
    <div className={isAligned ? 'flex flex-col gap-3 lg:h-[calc(100vh-5.85rem)] lg:min-h-[480px]' : 'space-y-3'}>
      {/* Multi-Tab Bar + Visibility & Layout Switches */}
      <div className="shrink-0 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-[#0e1422] px-3 py-2">
        <div className="flex flex-wrap items-center gap-1 overflow-x-auto">
          {tabs.map((t) => {
            const act = t.tabId === activeTab?.tabId;
            return (
              <div
                key={t.tabId}
                onClick={() => setActiveTabId(t.tabId)}
                className={`flex cursor-pointer items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs ${
                  act ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-200 font-semibold' : 'border-slate-800 bg-[#090d16] text-slate-400 hover:text-slate-200'
                }`}
              >
                <BotAvatar bot={t.bot} size="xs" />
                <span>{t.bot || `标签${t.tabId}`}</span>
                {t.account && <span className="font-mono text-[10px] opacity-75">· {t.account}</span>}
                {t.model && <span className="rounded bg-cyan-500/15 px-1 font-mono text-[10px] text-cyan-300">{t.model}</span>}
                {sendingJobs[t.tabId] && <Loader2 className="h-3 w-3 animate-spin text-emerald-400" />}
                {tabs.length > 1 && (
                  <button onClick={(e) => closeTab(t.tabId, e)} className="ml-1 rounded hover:bg-slate-700/60 p-0.5">
                    <X className="h-3 w-3" />
                  </button>
                )}
              </div>
            );
          })}
          <ActionBtn onClick={addTab} title="新增独立 Agent 对话标签页">
            <Plus className="h-3 w-3" /> 新标签页
          </ActionBtn>
        </div>

        <div className="flex flex-wrap items-center gap-2.5 text-xs text-slate-300">
          <label className="flex cursor-pointer items-center gap-1">
            <input type="checkbox" checked={showProject} onChange={(e) => { const v = e.target.checked; setShowProject(v); if (v && middleCollapsed) setMiddleCollapsed(false); }} className="accent-cyan-500" />
            展示 Project
          </label>
          <label className="flex cursor-pointer items-center gap-1">
            <input type="checkbox" checked={showSessions} onChange={(e) => { const v = e.target.checked; setShowSessions(v); if (v && middleCollapsed) setMiddleCollapsed(false); }} className="accent-cyan-500" />
            展示历史 Session
          </label>
          <label className="flex cursor-pointer items-center gap-1">
            <input type="checkbox" checked={showExts} onChange={(e) => { const v = e.target.checked; setShowExts(v); if (v && middleCollapsed) setMiddleCollapsed(false); }} className="accent-cyan-500" />
            展示插件 / MCP / Skills
          </label>
          <span className="hidden h-4 w-px bg-slate-800 sm:inline-block" />
          <div className="inline-flex items-center rounded-lg border border-slate-700/90 bg-[#090d16] p-0.5 text-[11px]" role="group" aria-label="分栏高度对齐模式">
            <button
              type="button"
              onClick={() => setLayoutMode('aligned')}
              title="三列拉齐：中栏与右侧对话区同高对齐视口，各自独立滚动，输入框始终贴底"
              className={`inline-flex items-center gap-1 rounded-md px-2 py-0.5 transition ${
                isAligned ? 'bg-cyan-500/20 text-cyan-200 font-semibold' : 'text-slate-400 hover:text-slate-200'
              }`}
            >
              <Columns2 className="h-3 w-3" /> 三列拉齐
            </button>
            <button
              type="button"
              onClick={() => setLayoutMode('flow')}
              title="整页下拉：取消高度对齐锁定，恢复整页自由向下滚动"
              className={`inline-flex items-center gap-1 rounded-md px-2 py-0.5 transition ${
                !isAligned ? 'bg-cyan-500/20 text-cyan-200 font-semibold' : 'text-slate-400 hover:text-slate-200'
              }`}
            >
              <ArrowDownUp className="h-3 w-3" /> 整页下拉
            </button>
          </div>
          {hasMiddleContent && (
            <ActionBtn
              onClick={() => setMiddleCollapsed((v) => !v)}
              title={middleCollapsed ? '展开中间配置与会话树栏' : '收起中栏（拓宽右侧对话区）'}
            >
              {middleCollapsed ? <PanelLeftOpen className="h-3 w-3 text-cyan-300" /> : <PanelLeftClose className="h-3 w-3" />}
              {middleCollapsed ? '展开中栏' : '收起中栏'}
            </ActionBtn>
          )}
          <ActionBtn
            variant={showBotDesktop ? 'success' : 'default'}
            onClick={() => setShowBotDesktop((v) => !v)}
            title="开启/收起虚拟桌面分屏（实时查看当前 Bot 的原生软件、终端或受控浏览器，不抢物理屏幕焦点）"
          >
            <Monitor className="h-3 w-3 text-cyan-300" />
            {showBotDesktop ? '收起虚拟桌面' : '虚拟桌面'}
          </ActionBtn>
          <ActionBtn
            variant={isChatExpanded ? 'warning' : 'primary'}
            onClick={() => setIsChatExpanded((v) => !v)}
            title={isChatExpanded ? '退出第三列放大视图 (Esc)' : '将第三列对话区单独放大全屏'}
          >
            {isChatExpanded ? <Minimize2 className="h-3 w-3" /> : <Maximize2 className="h-3 w-3" />}
            {isChatExpanded ? '退出放大' : '放大对话'}
          </ActionBtn>
        </div>
      </div>

      {/* Main Workspace Split Container */}
      <div
        ref={splitContainerRef}
        style={{ '--aside-w': `${asideWidth}px`, '--desk-w': `${desktopWidth}px` }}
        className={`flex flex-col gap-3 lg:flex-row lg:items-stretch lg:gap-0 ${isAligned ? 'min-h-0 flex-1' : ''}`}
      >
        {/* Left Sidebar: Project->Session Tree & CLI Extensions */}
        {showMiddlePane && (
          <>
          <aside
            className={`space-y-3 rounded-xl border border-slate-800 bg-[#0e1422] p-3 text-xs lg:w-[var(--aside-w)] lg:shrink-0 ${
              isAligned ? 'lg:h-full lg:overflow-y-auto overscroll-contain' : ''
            }`}
          >
            {/* Agent, Account, Per-Account Model Picker & Live Quota Card */}
            <div className="space-y-2 border-b border-slate-800 pb-3">
              <div className="flex items-center justify-between gap-1.5">
                <BotAvatar bot={activeTab?.bot} size="md" />
                <select
                  value={activeTab?.bot || ''}
                  onChange={(e) => updateTab(activeTab.tabId, (t) => ({ ...t, bot: e.target.value, account: '', model: '', projectId: '', sessionId: '', messages: [] }))}
                  disabled={sending}
                  className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-xs text-slate-100"
                >
                  {activeTab?.bot && !models.some((m) => m.id === activeTab.bot) && (
                    <option value={activeTab.bot}>● {activeTab.label || activeTab.bot}</option>
                  )}
                  {models.map((m) => {
                    const okCnt = Number(m.ok_count ?? 0);
                    const totCnt = Number(m.total_count ?? 0);
                    const cntTag = totCnt > 0 ? ` · 有效 ${okCnt}/${totCnt}` : '';
                    return (
                      <option key={m.id} value={m.id}>
                        {okCnt > 0 ? '● ' : '○ '}{m.display || m.id} ({m.pool}{cntTag})
                      </option>
                    );
                  })}
                </select>
                <ActionBtn onClick={() => refreshTreeAndExts(activeTab.bot, activeTab.account, activeTab.tabId, { force: true })} loading={loadingTree} title="刷新账号、Project 与扩展列表">
                  <RefreshCw className="h-3 w-3" />
                </ActionBtn>
                <ActionBtn onClick={() => setMiddleCollapsed(true)} title="收起中栏（拓宽第三列对话区）">
                  <PanelLeftClose className="h-3 w-3" />
                </ActionBtn>
              </div>

              {/* Smart Valid-Account & Strongest-Model Toolbar */}
              <div className="rounded-lg border border-emerald-500/30 bg-emerald-950/20 p-2 space-y-1.5">
                <div className="flex flex-wrap items-center justify-between gap-1.5">
                  <button
                    type="button"
                    disabled={sending || smartPicking}
                    onClick={() => runOneClickSmartPick({ excludeCurrent: false })}
                    title="综合实时配额、订阅等级与历史健康度，自动选中当前平台最佳有效账号并勾选其最强可用模型"
                    className="inline-flex items-center gap-1.5 rounded-md border border-emerald-400/45 bg-emerald-500/20 px-2.5 py-1 text-[11px] font-semibold text-emerald-100 transition hover:bg-emerald-500/30 disabled:opacity-45"
                  >
                    {smartPicking ? <Loader2 className="h-3 w-3 animate-spin" /> : <Sparkles className="h-3 w-3 text-emerald-300" />}
                    智能优选账号 + 最强模型
                  </button>
                  {validAccounts.length > 1 && (
                    <button
                      type="button"
                      disabled={sending || smartPicking}
                      onClick={() => runOneClickSmartPick({ excludeCurrent: true })}
                      title="跳过当前账号，切换到下一个高分有效账号并勾选最强模型"
                      className="rounded border border-slate-700 bg-[#090d16] px-2 py-1 text-[10px] text-cyan-200 hover:border-cyan-500/50 disabled:opacity-40"
                    >
                      换一个有效号
                    </button>
                  )}
                </div>
                <div className="flex flex-wrap items-center justify-between gap-2 text-[10px] text-slate-300">
                  <label className="inline-flex cursor-pointer items-center gap-1" title="隐藏掉线、401、冷却中与配额耗尽的无效账号，避免手动踩坑">
                    <input
                      type="checkbox"
                      checked={onlyValidAccounts}
                      onChange={(e) => setOnlyValidAccounts(e.target.checked)}
                      className="accent-emerald-400"
                    />
                    <Filter className="h-2.5 w-2.5 text-emerald-300" />
                    仅显示有效账号 ({validAccounts.length}/{accounts.length})
                  </label>
                  <label className="inline-flex cursor-pointer items-center gap-1" title="切号/切平台时自动勾选最强可用模型，遇单号故障自动容灾切换">
                    <input
                      type="checkbox"
                      checked={autoSmartGuard}
                      onChange={(e) => setAutoSmartGuard(e.target.checked)}
                      className="accent-cyan-400"
                    />
                    自动锁最强模型 & 容灾
                  </label>
                </div>
                {selectedAccountObj?.smart_reason && selectedAccountObj?.is_valid_for_chat && (
                  <div className="truncate text-[10px] text-emerald-300/90" title={selectedAccountObj.smart_reason}>
                    已验证优选：{selectedAccountObj.smart_reason}
                  </div>
                )}
                {accounts.length > 0 && validAccounts.length === 0 && (
                  <div className="rounded border border-rose-500/40 bg-rose-950/40 p-1.5 space-y-1 text-[10px] text-rose-200">
                    <div>当前平台暂无健康有效账号 (0/{accounts.length})，直接发送容易失败。可一键切换至以下在线平台：</div>
                    <div className="flex flex-wrap gap-1">
                      {(curSmartPick?.fallback_bots?.length
                        ? curSmartPick.fallback_bots
                        : models.filter((m) => Number(m.ok_count || 0) > 0 && m.id !== activeTab?.bot).slice(0, 4)
                      ).map((fb) => (
                        <button
                          key={fb.id}
                          type="button"
                          onClick={() => updateTab(activeTab.tabId, (t) => ({ ...t, bot: fb.id, label: fb.display || fb.id, account: '', model: '', projectId: '', sessionId: '', messages: [] }))}
                          className="rounded border border-cyan-500/45 bg-cyan-500/15 px-2 py-0.5 text-[10px] font-medium text-cyan-100 hover:bg-cyan-500/25"
                        >
                          切至 {fb.display || fb.id} ({fb.ok_count}号可用)
                        </button>
                      ))}
                    </div>
                  </div>
                )}
              </div>

              <div className="flex items-center gap-2">
                <select
                  value={activeTab?.account || ''}
                  onChange={(e) => handleAccountChange(e.target.value)}
                  disabled={sending}
                  className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-xs text-slate-100"
                >
                  {displayedAccounts.map((a) => (
                    <option key={a.name} value={a.name}>
                      {a.is_valid_for_chat ? '✓ ' : '✗ '}{a.name}{a.plan ? ` [${a.plan}]` : ''}{a.email && a.email !== '-' ? ` · ${a.email}` : ''}{fmtAccountOptionQuota(a)} ({a.status || '-'})
                    </option>
                  ))}
                </select>
                {selectedAccountObj && <StatusBadge status={selectedAccountObj.status} label={selectedAccountObj.status} />}
              </div>

              {/* Per-Account Model Selector */}
              <div className="space-y-1">
                <div className="flex items-center justify-between text-[11px] text-slate-400">
                  <span className="inline-flex items-center gap-1 font-medium text-slate-300">
                    <Cpu className="h-3 w-3 text-cyan-400" /> 当前账号模型 ({accountModels.length})
                  </span>
                  <div className="flex items-center gap-2">
                    {strongestModel && activeTab?.model !== strongestModel && (
                      <button
                        type="button"
                        onClick={() => updateTab(activeTab.tabId, (t) => ({ ...t, model: strongestModel }))}
                        className="text-[10px] font-semibold text-emerald-300 hover:text-emerald-200"
                      >
                        勾选最强模型
                      </button>
                    )}
                    {activeTab?.model && (
                      <button
                        type="button"
                        onClick={() => updateTab(activeTab.tabId, (t) => ({ ...t, model: '' }))}
                        className="text-[10px] text-cyan-300 hover:text-cyan-200"
                      >
                        切回自动梯队
                      </button>
                    )}
                  </div>
                </div>
                <select
                  value={activeTab?.model || ''}
                  onChange={(e) => updateTab(activeTab.tabId, (t) => ({ ...t, model: e.target.value }))}
                  disabled={sending}
                  className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 font-mono text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
                >
                  <option value="">
                    智能梯队自动回退{recommendedModel ? ` (首选最强: ${recommendedModel})` : ''}
                  </option>
                  {activeTab?.model && !accountModels.some((m) => m.id === activeTab.model) && (
                    <option value={activeTab.model}>{activeTab.model} (自定义指定)</option>
                  )}
                  {accountModels.map((m) => (
                    <option key={m.id} value={m.id}>
                      {fmtModelOptionLabel(m)}
                    </option>
                  ))}
                </select>
                {selectedModelObj?.warning && (
                  <div className="flex items-center justify-between gap-2 rounded border border-amber-500/35 bg-amber-500/10 px-2 py-1 text-[10px] text-amber-200">
                    <span>提示：该模型在当前账号上标记为「{selectedModelObj.warning}」。</span>
                    {strongestModel && strongestModel !== activeTab?.model && (
                      <button
                        type="button"
                        onClick={() => updateTab(activeTab.tabId, (t) => ({ ...t, model: strongestModel }))}
                        className="shrink-0 rounded border border-emerald-400/50 bg-emerald-500/20 px-1.5 py-0.5 text-emerald-200 hover:bg-emerald-500/30"
                      >
                        一键切最强可用
                      </button>
                    )}
                  </div>
                )}
              </div>

              {/* Account Pool-Parity Quota Card */}
              <AccountPoolQuotaPanel
                account={selectedAccountObj}
                pool={activePool}
                refreshing={quotaRefreshing}
                onRefreshQuota={['antigravity', 'workbuddy', 'chatgpt'].includes(activePool) ? refreshCurrentAccountQuota : null}
                selectedModel={activeTab?.model || ''}
                onPickModel={(mid) => updateTab(activeTab.tabId, (t) => ({ ...t, model: mid }))}
              />

              {treeData?.shared_workspace && (
                <div className="rounded border border-emerald-500/30 bg-emerald-500/10 px-2 py-1 text-[11px] text-emerald-300">
                  {treeData.shared_workspace_note}
                </div>
              )}
              {treeData?.is_web && (
                <div className="rounded border border-cyan-500/30 bg-cyan-500/10 px-2 py-1 text-[11px] text-cyan-200">
                  网页版已通过 DSH 底座 (:8791/:8792) 直连宿主机全盘文件与终端命令（默认工程根目录 /home/ubuntu/ai-group-chat）。
                </div>
              )}
            </div>

            {/* Project -> Session Nested Tree */}
            {(showProject || showSessions) && (
              <div className="space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-1 text-slate-400">
                  <span className="font-semibold">
                    {showProject ? (showSessions ? '📁 Project → 会话树' : '📁 仅 Projects') : '💬 历史会话列表'}
                  </span>
                  <div className="flex items-center gap-1">
                    {showProject && (
                      <button
                        type="button"
                        onClick={() => setShowNewProj((v) => !v)}
                        className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/10 px-2 py-0.5 text-[11px] text-emerald-300 hover:bg-emerald-500/20"
                        title="创建跨全账号共享的 Project"
                      >
                        <FolderOpen className="h-3 w-3" /> 新Project
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => createSession(activeTab.projectId)}
                      className="inline-flex items-center gap-1 rounded border border-slate-700 px-2 py-0.5 text-[11px] text-cyan-300 hover:bg-slate-800"
                    >
                      <Plus className="h-3 w-3" /> 新会话
                    </button>
                  </div>
                </div>

                {showNewProj && (
                  <form onSubmit={createProject} className="space-y-1.5 rounded-lg border border-emerald-500/35 bg-[#090d16] p-2">
                    <input
                      type="text"
                      value={newProjName}
                      onChange={(e) => setNewProjName(e.target.value)}
                      placeholder="Project 名称（如 网关优化 / 视频管线）"
                      className="w-full rounded border border-slate-700 bg-[#0e1422] px-2 py-1 text-[11px] text-slate-100 focus:border-emerald-400 focus:outline-none"
                    />
                    <input
                      type="text"
                      value={newProjPath}
                      onChange={(e) => setNewProjPath(e.target.value)}
                      placeholder="主机工作目录（可选，默认 /home/ubuntu/ai-group-chat）"
                      className="w-full rounded border border-slate-700 bg-[#0e1422] px-2 py-1 font-mono text-[11px] text-slate-100 focus:border-emerald-400 focus:outline-none"
                    />
                    <div className="flex justify-end gap-1.5">
                      <ActionBtn onClick={() => setShowNewProj(false)}>取消</ActionBtn>
                      <ActionBtn type="submit" variant="success" loading={creatingProj}>
                        创建 Project
                      </ActionBtn>
                    </div>
                  </form>
                )}

                <div className="max-h-[250px] space-y-1.5 overflow-y-auto pr-1">
                  {showProject ? projects.map((proj) => {
                    const isOpen = Boolean(activeTab?.openProjects?.[proj.project_id]);
                    const activeProj = activeTab?.projectId === proj.project_id;
                    return (
                      <div key={proj.project_id} className={`rounded-lg border ${activeProj ? 'border-cyan-500/40 bg-[#0b101b]' : 'border-slate-800 bg-[#090d16]'}`}>
                        <div className="flex items-center justify-between gap-1 px-2 py-1.5">
                          <button
                            onClick={() => updateTab(activeTab.tabId, (t) => ({
                              ...t,
                              projectId: proj.project_id,
                              openProjects: { ...t.openProjects, [proj.project_id]: !isOpen },
                            }))}
                            className="flex min-w-0 flex-1 items-center gap-1.5 text-left font-medium text-slate-200"
                          >
                            {showSessions ? (isOpen ? <ChevronDown className="h-3.5 w-3.5 shrink-0 text-cyan-400" /> : <ChevronRight className="h-3.5 w-3.5 shrink-0" />) : <FolderOpen className="h-3.5 w-3.5 shrink-0 text-cyan-400" />}
                            <span className="truncate">{proj.name}</span>
                            <span className="font-mono text-[10px] text-slate-500">({proj.sessions?.length || 0})</span>
                          </button>
                          <div className="flex items-center gap-1 shrink-0">
                            <button onClick={() => createSession(proj.project_id)} title="在此 Project 下开新会话" className="text-cyan-400 hover:text-cyan-200 px-1">+</button>
                            <button onClick={() => deleteTarget(proj.project_id)} title="删除整个 Project" className="text-rose-400/70 hover:text-rose-300 px-1">
                              <Trash2 className="h-3 w-3" />
                            </button>
                          </div>
                        </div>

                        {showSessions && isOpen && (
                          <div className="space-y-1 border-t border-slate-800/80 px-2 py-1.5 pl-5">
                            {(proj.sessions || []).length === 0 && (
                              <div className="text-[11px] text-slate-500">暂无会话，点击右侧 + 新建</div>
                            )}
                            {(proj.sessions || []).map((sess) => {
                              const actSess = activeProj && activeTab?.sessionId === sess.session_id;
                              return (
                                <div
                                  key={sess.session_id}
                                  className={`flex items-center justify-between gap-1 rounded border px-2 py-1 ${
                                    actSess ? 'border-emerald-500/50 bg-emerald-500/10 text-emerald-200' : 'border-slate-800/80 bg-[#0d1424] text-slate-300 hover:border-slate-700'
                                  }`}
                                >
                                  <button
                                    onClick={() => updateTab(activeTab.tabId, (t) => ({ ...t, projectId: proj.project_id, sessionId: sess.session_id }))}
                                    className="min-w-0 flex-1 text-left truncate text-[11px]"
                                    title={sess.title}
                                  >
                                    💬 {sess.title}
                                  </button>
                                  <button onClick={() => deleteTarget(proj.project_id, sess.session_id)} className="shrink-0 text-rose-400/70 hover:text-rose-300">
                                    <Trash2 className="h-3 w-3" />
                                  </button>
                                </div>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    );
                  }) : (
                    projects.flatMap((p) => (p.sessions || []).map((s) => ({ ...s, project_id: p.project_id, projName: p.name }))).map((sess) => (
                      <div key={`${sess.project_id}:${sess.session_id}`} className="flex items-center justify-between gap-1 rounded border border-slate-800 bg-[#090d16] px-2 py-1.5">
                        <button
                          onClick={() => updateTab(activeTab.tabId, (t) => ({ ...t, projectId: sess.project_id, sessionId: sess.session_id }))}
                          className="min-w-0 flex-1 text-left truncate text-[11px] text-slate-200"
                        >
                          💬 {sess.title} <span className="text-slate-500">({sess.projName})</span>
                        </button>
                        <button onClick={() => deleteTarget(sess.project_id, sess.session_id)} className="text-rose-400/70 hover:text-rose-300">
                          <Trash2 className="h-3 w-3" />
                        </button>
                      </div>
                    ))
                  )}
                </div>
              </div>
            )}

            {/* Native Extensions / MCP / Skills Manager */}
            {showExts && (
              <div className="space-y-2 border-t border-slate-800 pt-2.5">
                <div className="flex items-center justify-between gap-1">
                  <span className="inline-flex items-center gap-1.5 font-semibold text-slate-300">
                    🧩 MCP / 插件 / Skills ({extData?.skills_count || 0})
                    {loadingExts && <Loader2 className="h-3 w-3 animate-spin text-cyan-400" />}
                  </span>
                  <ActionBtn variant="primary" onClick={() => setShowInstall(!showInstall)}>
                    <PackagePlus className="h-3 w-3" /> 在线安装
                  </ActionBtn>
                </div>
                {extData?.cli_notes && (
                  <div className="text-[11px] text-slate-400">{extData.cli_notes}</div>
                )}

                {showInstall && (
                  <div className="space-y-1.5 rounded-lg border border-cyan-500/40 bg-[#090d16] p-2">
                    <div className="flex gap-1.5">
                      <select value={extKind} onChange={(e) => setExtKind(e.target.value)} className="rounded border border-slate-700 bg-[#0e1422] px-2 py-1 text-[11px] text-slate-100">
                        <option value="mcp">MCP Server</option>
                        <option value="plugin">Plugin 插件</option>
                        <option value="extension">IDE 扩展</option>
                      </select>
                      {extKind === 'mcp' && (
                        <select value={extTransport} onChange={(e) => setExtTransport(e.target.value)} className="rounded border border-slate-700 bg-[#0e1422] px-2 py-1 text-[11px] text-slate-100">
                          <option value="stdio">stdio</option>
                          <option value="http">http</option>
                        </select>
                      )}
                    </div>
                    <input
                      type="text"
                      value={extName}
                      onChange={(e) => setExtName(e.target.value)}
                      placeholder="名称或扩展ID（如 playwright / publisher.ext）"
                      className="w-full rounded border border-slate-700 bg-[#0e1422] px-2 py-1 font-mono text-[11px] text-slate-100"
                    />
                    <input
                      type="text"
                      value={extTarget}
                      onChange={(e) => setExtTarget(e.target.value)}
                      placeholder="命令/URL（可选，如 npx -y @playwright/mcp）"
                      className="w-full rounded border border-slate-700 bg-[#0e1422] px-2 py-1 font-mono text-[11px] text-slate-100"
                    />
                    <div className="flex justify-end gap-1.5">
                      <ActionBtn onClick={() => setShowInstall(false)}>取消</ActionBtn>
                      <ActionBtn variant="success" loading={extBusy} onClick={() => handleExtMutate('install', extKind, extName, extTarget)}>
                        执行安装
                      </ActionBtn>
                    </div>
                  </div>
                )}

                <div className="max-h-[150px] space-y-1 overflow-y-auto pr-1">
                  {(extData?.items || []).map((item, i) => (
                    <div key={`${item.name}-${i}`} className="flex items-center justify-between gap-2 rounded border border-slate-800 bg-[#090d16] px-2 py-1">
                      <div className="min-w-0">
                        <div className={`truncate text-[11px] ${item.enabled ? 'text-slate-200' : 'text-slate-500 line-through'}`}>{item.name}</div>
                        <div className="font-mono text-[10px] text-slate-500 truncate">{item.source}</div>
                      </div>
                      {item.kind !== 'ide-readonly' && (
                        <div className="flex gap-1 shrink-0">
                          {item.kind !== 'extension' && (activeTab?.bot === 'antigravity' || activeTab?.bot === 'claude') && (
                            <button
                              onClick={() => handleExtMutate(item.enabled ? 'disable' : 'enable', item.kind, item.name)}
                              className="rounded border border-slate-700 px-1.5 py-0.5 text-[10px] text-slate-300 hover:border-cyan-500"
                            >
                              {item.enabled ? '停用' : '启用'}
                            </button>
                          )}
                          <button
                            onClick={() => handleExtMutate('remove', item.kind, item.name)}
                            className="rounded border border-rose-500/40 px-1.5 py-0.5 text-[10px] text-rose-300 hover:bg-rose-500/15"
                          >
                            卸载
                          </button>
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            )}
          </aside>
          {!isChatExpanded && (
            <div
              role="separator"
              aria-orientation="vertical"
              aria-label="拖动调整中栏与第三列宽度"
              tabIndex={0}
              title={`按住左右拖动调整中栏宽度（当前 ${asideWidth}px，双击恢复 ${ASIDE_WIDTH_DEFAULT}px）`}
              onPointerDown={startAsideResize}
              onDoubleClick={() => setAsideWidth(ASIDE_WIDTH_DEFAULT)}
              onKeyDown={(e) => {
                if (e.key === 'ArrowLeft') { e.preventDefault(); setAsideWidth((w) => Math.max(ASIDE_WIDTH_MIN, w - 16)); }
                if (e.key === 'ArrowRight') { e.preventDefault(); setAsideWidth((w) => Math.min(ASIDE_WIDTH_MAX, w + 16)); }
              }}
              className="group relative hidden w-3 shrink-0 cursor-col-resize select-none items-center justify-center touch-none focus:outline-none lg:flex"
            >
              <div
                className={`h-full w-px transition-colors ${
                  draggingAside
                    ? 'bg-cyan-400 shadow-[0_0_8px_rgba(34,211,238,0.65)]'
                    : 'bg-slate-800/70 group-hover:bg-cyan-400/80'
                }`}
              />
              <span
                className={`pointer-events-none absolute top-1/2 -translate-y-24 rounded border px-0.5 py-2 transition ${
                  draggingAside
                    ? 'border-cyan-400 bg-cyan-950 text-cyan-200'
                    : 'border-slate-700/80 bg-[#0f1627] text-slate-500 opacity-75 group-hover:border-cyan-400/70 group-hover:text-cyan-300 group-hover:opacity-100'
                }`}
              >
                <GripVertical className="h-3.5 w-2.5" />
              </span>
              {draggingAside && (
                <span className="pointer-events-none absolute top-3 z-40 rounded border border-cyan-500/60 bg-[#070b14]/95 px-1.5 py-0.5 font-mono text-[10px] text-cyan-200 shadow-lg">
                  {asideWidth}px
                </span>
              )}
            </div>
          )}
          </>
        )}

        {isChatExpanded && (
          <div
            className="fixed inset-0 z-40 bg-[#070b14]/90 backdrop-blur-xs"
            onClick={() => setIsChatExpanded(false)}
          />
        )}

        {/* Right Chat Window (Column 3) */}
        <section
          className={
            isChatExpanded
              ? 'fixed inset-2 sm:inset-3 z-40 flex min-h-0 flex-col rounded-xl border border-cyan-500/45 bg-[#0e1422] shadow-2xl'
              : `relative flex min-w-0 flex-1 flex-col rounded-xl border border-slate-800 bg-[#0e1422] ${
                  isAligned ? 'min-h-0 lg:h-full' : 'min-h-[56vh]'
                }`
          }
        >
          {!isChatExpanded && hasMiddleContent && (
            <button
              type="button"
              onPointerDown={(e) => e.stopPropagation()}
              onClick={() => setMiddleCollapsed((v) => !v)}
              title={middleCollapsed ? '展开中栏（账号/Project/MCP）' : '收起中栏（加宽第三列对话区）'}
              aria-label={middleCollapsed ? '展开中栏' : '收起中栏'}
              className={`hidden lg:flex fixed-edge-handle absolute top-1/2 z-30 h-16 w-5 -translate-y-1/2 items-center justify-center rounded-full border shadow-lg transition ${
                showMiddlePane
                  ? '-left-2.5 border-slate-600/90 bg-[#131c31]/95 text-slate-300 hover:border-cyan-400 hover:bg-cyan-950/90 hover:text-cyan-200'
                  : 'left-1 border-cyan-500/60 bg-cyan-950/90 text-cyan-200 hover:border-cyan-400 hover:bg-cyan-900'
              }`}
            >
              {showMiddlePane ? <ChevronLeft className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
            </button>
          )}
          <div className="shrink-0 flex flex-wrap items-center justify-between gap-2 rounded-t-xl border-b border-slate-800 px-4 py-2.5 text-xs">
            <div className="flex flex-wrap items-center gap-2 font-mono text-slate-300">
              {!isChatExpanded && middleCollapsed && hasMiddleContent && (
                <ActionBtn
                  onClick={() => setMiddleCollapsed(false)}
                  title="展开中间配置与会话树栏"
                  className="font-sans"
                >
                  <PanelLeftOpen className="h-3 w-3 text-cyan-300" /> 展开中栏
                </ActionBtn>
              )}
              <BotAvatar bot={activeTab?.bot} size="sm" />
              <span className="font-bold text-cyan-300">{activeTab?.bot}</span>
              <span>/</span>
              <span>{activeTab?.account || '-'}</span>
              <span className="rounded border border-cyan-500/35 bg-cyan-500/10 px-1.5 py-0.5 text-[11px] text-cyan-200">
                🧠 {activeTab?.model || (recommendedModel ? `自动 (${recommendedModel})` : '智能选模')}
              </span>
              {(!showMiddlePane || isChatExpanded) && (
                <>
                  <select
                    value={activeTab?.account || ''}
                    onChange={(e) => handleAccountChange(e.target.value)}
                    disabled={sending}
                    className="max-w-[200px] rounded border border-slate-700 bg-[#090d16] px-2 py-0.5 font-sans text-[11px] text-slate-100"
                  >
                    {displayedAccounts.map((a) => (
                      <option key={a.name} value={a.name}>
                        {a.is_valid_for_chat ? '✓ ' : '✗ '}{a.name}{fmtAccountOptionQuota(a)} ({a.status || '-'})
                      </option>
                    ))}
                  </select>
                  <select
                    value={activeTab?.model || ''}
                    onChange={(e) => updateTab(activeTab.tabId, (t) => ({ ...t, model: e.target.value }))}
                    disabled={sending}
                    className="max-w-[220px] rounded border border-slate-700 bg-[#090d16] px-2 py-0.5 font-mono text-[11px] text-slate-100"
                  >
                    <option value="">自动 ({recommendedModel || '默认'})</option>
                    {accountModels.map((m) => (
                      <option key={m.id} value={m.id}>{fmtModelOptionLabel(m)}</option>
                    ))}
                  </select>
                  <button
                    type="button"
                    disabled={sending || smartPicking}
                    onClick={() => runOneClickSmartPick({ excludeCurrent: false })}
                    className="rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 font-sans text-[11px] text-emerald-200 hover:bg-emerald-500/25"
                  >
                    智能选号+最强模
                  </button>
                </>
              )}
              {activeTab?.projectId && <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[11px]">📁 {activeTab.projectId}</span>}
              {activeTab?.sessionId && <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[11px]">💬 {activeTab.sessionId.slice(0, 14)}</span>}
            </div>
            <div className="flex items-center gap-1.5">
              <ActionBtn
                variant={showBotDesktop ? 'success' : 'default'}
                onClick={() => setShowBotDesktop((v) => !v)}
                title="开启/收起当前 Bot 的虚拟桌面分屏"
              >
                <Monitor className="h-3 w-3 text-cyan-300" /> {showBotDesktop ? '隐藏桌面' : '虚拟桌面'}
              </ActionBtn>
              <ActionBtn onClick={execScreenClear} title="类似 Linux clear 命令清空当前屏幕显示，不删磁盘历史">
                <Eraser className="h-3 w-3" /> clear
              </ActionBtn>
              {(activeTab?.clearOffset || 0) > 0 && (
                <ActionBtn variant="success" onClick={restoreScreenHistory}>
                  <History className="h-3 w-3" /> 恢复历史
                </ActionBtn>
              )}
              <ActionBtn
                variant={isChatExpanded ? 'warning' : 'primary'}
                onClick={() => setIsChatExpanded((v) => !v)}
                title={isChatExpanded ? '退出第三列单独放大 (Esc)' : '将第三列对话区单独放大全屏 (Esc 还原)'}
              >
                {isChatExpanded ? <Minimize2 className="h-3 w-3" /> : <Maximize2 className="h-3 w-3" />}
                {isChatExpanded ? '还原 (Esc)' : '放大'}
              </ActionBtn>
            </div>
          </div>

          <div
            ref={scrollRef}
            className={`px-4 py-4 space-y-3 ${
              isChatExpanded
                ? 'min-h-0 flex-1 overflow-y-auto overscroll-contain'
                : isAligned
                ? 'h-[56vh] min-h-[380px] flex-1 overflow-y-auto overscroll-contain lg:h-auto lg:min-h-0'
                : 'min-h-[420px] flex-1'
            }`}
          >
            {visibleMsgs.length === 0 && (
              <div className="flex h-full flex-col items-center justify-center text-center text-xs text-slate-500">
                <MessageSquare className="mb-2 h-8 w-8 text-slate-600" />
                {(activeTab?.clearOffset || 0) > 0 ? (
                  <p className="font-mono">屏幕已清屏（磁盘历史与会话记忆完整保留，点击「恢复历史」或直接继续对话）。</p>
                ) : (
                  <p>已就绪！可在左侧切换账号、选择该账号支持的模型并查看实时额度，或直接发送消息。</p>
                )}
              </div>
            )}
            {visibleMsgs.map((msg, idx) => {
              const isHuman = msg.role === 'human';
              const isBot = msg.role === 'bot';
              return (
                <div key={msg.id || idx} className={`flex ${isHuman ? 'justify-end' : isBot ? 'justify-start' : 'justify-center'}`}>
                  <div className={`max-w-[84%] rounded-xl border px-3.5 py-2.5 text-xs ${
                    isHuman ? 'border-cyan-500/35 bg-cyan-500/10 text-cyan-100'
                      : isBot ? 'border-emerald-500/35 bg-emerald-500/10 text-emerald-100'
                        : 'border-amber-500/30 bg-amber-500/10 text-amber-200'
                  }`}>
                    <div className="mb-1.5 flex items-center justify-between gap-2 text-[10px] opacity-90">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <BotAvatar bot={isHuman ? 'human' : isBot ? (msg.meta?.bot || activeTab.bot) : 'system'} size="sm" />
                        <span className="font-semibold text-xs">{isHuman ? 'Human' : isBot ? (msg.meta?.bot || activeTab.bot) : 'System'}</span>
                        {msg.meta?.account && <span className="font-mono opacity-80">/{msg.meta.account}</span>}
                        {msg.meta?.model && (
                          <span className="rounded bg-black/25 px-1.5 py-0.2 font-mono text-[10px] opacity-90">
                            {msg.meta.model}
                          </span>
                        )}
                        {fmtMsgTime(msg.ts) && <span className="font-mono text-[10px] opacity-60">· {fmtMsgTime(msg.ts)}</span>}
                      </div>
                      {isBot && msg.text && (
                        <button
                          type="button"
                          onClick={() => window.dispatchEvent(new CustomEvent('agui:send-to-studio', { detail: { prompt: msg.text } }))}
                          title="把这段回复送入 AI 创作工坊"
                          className="inline-flex items-center gap-1 rounded border border-cyan-500/35 bg-cyan-500/10 px-1.5 py-0.5 text-[10px] text-cyan-200 hover:bg-cyan-500/20"
                        >
                          <Clapperboard className="h-2.5 w-2.5" /> 创作工坊
                        </button>
                      )}
                    </div>
                    {Array.isArray(msg.meta?.thinking_trace) && msg.meta.thinking_trace.length > 0 && (
                      <ThinkingTracePanel
                        steps={msg.meta.thinking_trace}
                        elapsedSec={msg.meta.thinking_sec}
                        defaultOpen={false}
                      />
                    )}
                    {Array.isArray(msg.meta?.attachments) && msg.meta.attachments.length > 0 && (
                      <div className="mb-2 flex flex-wrap gap-2">
                        {msg.meta.attachments.map((att, aIdx) => (
                          att.is_image && att.url ? (
                            <a
                              key={att.id || aIdx}
                              href={att.url}
                              target="_blank"
                              rel="noreferrer"
                              className="group relative block overflow-hidden rounded-lg border border-white/15 bg-black/30"
                              title={att.name || 'image'}
                            >
                              <img
                                src={att.url}
                                alt={att.name || 'image'}
                                className="max-h-40 max-w-[220px] object-contain"
                              />
                              <div className="truncate bg-black/60 px-1.5 py-0.5 text-[10px] text-slate-200 max-w-[220px]">
                                {att.name}
                              </div>
                            </a>
                          ) : (
                            <a
                              key={att.id || aIdx}
                              href={att.url || '#'}
                              target="_blank"
                              rel="noreferrer"
                              className="inline-flex items-center gap-1.5 rounded-lg border border-white/15 bg-black/25 px-2.5 py-1.5 text-[11px] hover:bg-black/40"
                            >
                              <FileText className="h-3.5 w-3.5 shrink-0 opacity-80" />
                              <span className="max-w-[180px] truncate">{att.name || '文件'}</span>
                              {att.size ? <span className="font-mono text-[10px] opacity-60">{fmtFileSize(att.size)}</span> : null}
                            </a>
                          )
                        ))}
                      </div>
                    )}
                    <MarkdownContent text={msg.text} />
                    {msg.meta?.detail && <div className="mt-1 border-t border-current/20 pt-1 text-[10px] opacity-70">{msg.meta.detail}</div>}
                  </div>
                </div>
              );
            })}
            {sending && (
              <div className="flex justify-start">
                <div className="max-w-[84%] space-y-2 rounded-xl border border-emerald-500/35 bg-emerald-500/10 px-3.5 py-2.5 text-xs text-emerald-200">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="inline-flex items-center gap-2">
                      <Loader2 className="h-3.5 w-3.5 animate-spin shrink-0" />
                      <span>
                        正在通过 {curJob?.account || activeTab?.account || '默认账号'} ({curJob?.model || activeTab?.model || recommendedModel || '自动选模'}) 执行回复
                      </span>
                      <span className="rounded bg-black/30 px-1.5 py-0.5 font-mono text-[10px] text-emerald-300">
                        {Number(curJob?.elapsedSec || 0).toFixed(1)}s
                      </span>
                    </div>
                    {curJob?.jobId && (
                      <button
                        type="button"
                        onClick={() => cancelTabJob(activeTab.tabId)}
                        className="rounded border border-rose-500/40 bg-rose-500/15 px-2 py-0.5 text-[10px] text-rose-200 hover:bg-rose-500/25"
                      >
                        中断
                      </button>
                    )}
                  </div>
                  <ThinkingTracePanel
                    running
                    steps={
                      (Array.isArray(curJob?.traceSteps) && curJob.traceSteps.length > 0)
                        ? curJob.traceSteps
                        : (Array.isArray(curJob?.events) ? curJob.events.map((ev) => ({
                            kind: ev.stage === 'dsh' ? 'tool' : (ev.stage === 'failover' ? 'failover' : 'status'),
                            title: ev.detail,
                            detail: '',
                            status: 'ok',
                            ts: ev.ts,
                            round: 0,
                          })) : [])
                    }
                    elapsedSec={curJob?.elapsedSec || 0}
                    currentDetail={curJob?.detail || ''}
                    defaultOpen={true}
                  />
                  {curJob?.partialText && (
                    <div className="border-t border-emerald-500/25 pt-2 text-emerald-100">
                      <MarkdownContent text={curJob.partialText} />
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>

          <form
            onSubmit={sendMessage}
            onDragOver={(e) => { e.preventDefault(); if (!dragOver) setDragOver(true); }}
            onDragLeave={(e) => { if (e.currentTarget === e.target) setDragOver(false); }}
            onDrop={handleDropFiles}
            className={`shrink-0 rounded-b-xl border-t border-slate-800 bg-[#0b101b] p-3 transition-colors ${
              !isChatExpanded && !isAligned ? 'sticky bottom-0 z-10' : ''
            } ${dragOver ? 'ring-2 ring-inset ring-cyan-500/70 bg-cyan-950/20' : ''}`}
          >
            <input
              ref={fileInputRef}
              type="file"
              multiple
              onChange={(e) => uploadAttachmentFiles(e.target.files)}
              className="hidden"
            />
            {pendingAttachments.length > 0 && (
              <div className="mb-2 flex flex-wrap gap-2">
                {pendingAttachments.map((att, idx) => (
                  <div
                    key={att.id || idx}
                    className="relative flex items-center gap-1.5 rounded-lg border border-slate-700 bg-[#090d16] px-2 py-1 text-[11px] text-slate-200"
                  >
                    {att.is_image && att.url ? (
                      <img src={att.url} alt={att.name} className="h-7 w-7 rounded object-cover" />
                    ) : (
                      <FileText className="h-3.5 w-3.5 text-cyan-400 shrink-0" />
                    )}
                    <div className="max-w-[160px] truncate">{att.name}</div>
                    <span className="font-mono text-[10px] text-slate-400">{fmtFileSize(att.size)}</span>
                    <button
                      type="button"
                      onClick={() => setPendingAttachments((prev) => prev.filter((_, i) => i !== idx))}
                      className="ml-0.5 rounded p-0.5 text-slate-400 hover:bg-slate-800 hover:text-rose-300"
                      title="移除附件"
                    >
                      <X className="h-3 w-3" />
                    </button>
                  </div>
                ))}
              </div>
            )}
            <div className="flex items-end gap-2">
              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                disabled={sending || uploadingAttach}
                title="上传图片或文件（也支持直接粘贴截图或拖拽文件到输入框）"
                className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-slate-700 bg-[#090d16] text-slate-300 hover:border-cyan-500/60 hover:text-cyan-300 disabled:opacity-50"
              >
                {uploadingAttach ? <Loader2 className="h-4 w-4 animate-spin" /> : <Paperclip className="h-4 w-4" />}
              </button>
              <textarea
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onPaste={handlePasteFiles}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault();
                    sendMessage(e);
                  }
                }}
                rows={2}
                placeholder="输入问题，支持粘贴截图 / 拖拽或点击回形针上传图片与文件 (Enter 发送, Shift+Enter 换行)…"
                disabled={sending}
                className="flex-1 resize-none rounded-lg border border-slate-700 bg-[#090d16] px-3 py-2 text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
              />
              <ActionBtn type="submit" variant="primary" loading={sending} disabled={sending || uploadingAttach}>
                <Send className="h-3.5 w-3.5" /> 发送
              </ActionBtn>
            </div>
          </form>
        </section>

        {/* Right Resizable Bot Virtual Desktop Split Pane */}
        {showBotDesktop && !isChatExpanded && (
          <>
            <div
              role="separator"
              aria-orientation="vertical"
              aria-label="拖动调整虚拟桌面分屏宽度"
              tabIndex={0}
              title={`按住左右拖动调整虚拟桌面宽度（当前 ${desktopWidth}px，双击恢复 ${DESKTOP_WIDTH_DEFAULT}px）`}
              onPointerDown={startDesktopResize}
              onDoubleClick={() => setDesktopWidth(DESKTOP_WIDTH_DEFAULT)}
              className="group relative hidden w-3 shrink-0 cursor-col-resize select-none items-center justify-center touch-none focus:outline-none lg:flex"
            >
              <div
                className={`h-full w-px transition-colors ${
                  draggingDesktop
                    ? 'bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.65)]'
                    : 'bg-slate-800/70 group-hover:bg-emerald-400/80'
                }`}
              />
              <span
                className={`pointer-events-none absolute top-1/2 -translate-y-12 rounded border px-0.5 py-2 transition ${
                  draggingDesktop
                    ? 'border-emerald-400 bg-emerald-950 text-emerald-200'
                    : 'border-slate-700/80 bg-[#0f1627] text-slate-500 opacity-75 group-hover:border-emerald-400/70 group-hover:text-emerald-300 group-hover:opacity-100'
                }`}
              >
                <GripVertical className="h-3.5 w-2.5" />
              </span>
              {draggingDesktop && (
                <span className="pointer-events-none absolute top-3 z-40 rounded border border-emerald-500/60 bg-[#070b14]/95 px-1.5 py-0.5 font-mono text-[10px] text-emerald-200 shadow-lg">
                  {desktopWidth}px
                </span>
              )}
            </div>
            <div className={`min-w-0 lg:w-[var(--desk-w)] lg:shrink-0 ${isAligned ? 'min-h-0 lg:h-full' : ''}`}>
              <BotVirtualDesktopPane
                botId={activeTab?.bot || 'antigravity'}
                active={isActive && showBotDesktop}
                workspacePath={activeProjectPath}
                onClose={() => setShowBotDesktop(false)}
                notify={notify}
                fillHeight={isAligned}
              />
            </div>
          </>
        )}
      </div>
    </div>
  );
}

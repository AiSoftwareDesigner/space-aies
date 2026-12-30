import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity, AlertTriangle, ArrowLeft, ArrowUpDown, Ban, Bell, CalendarCheck, Check, CheckCircle2, ChevronDown, ChevronUp,
  Clock, Coins, Copy, Download, Edit3, ExternalLink, Eye, EyeOff, FlaskConical, Globe, KeyRound, Link2, ListFilter, Lock, LogIn, Mail,
  Monitor, Pause, Play, Plug, Plus, Power, RefreshCw, RotateCcw, Save, Search, Server, Shield, ShieldCheck, Smartphone, Sparkles, Square,
  Store, Terminal, Trash2, Unlink, Unlock, Upload, UserPlus, X,
} from 'lucide-react';
import {
  apiFetch,
  classifyChannelClient,
  fmtSec,
  fmtTs,
  groupBindingEntries,
  MCP_CHANNEL_PREFIX_PRESETS,
  MCP_CLIENT_META,
  naturalCompare,
  sortBindingEntries,
} from '../api';
import { ActionBtn, DrawerModal, StatusBadge } from './UiPrimitives';
import EmailDirectoryTab from './EmailDirectoryTab';
import { PlatformLogo, PlatformPluginIcon } from './FreePlatformPluginsPane';
import PluginStorePane from './PluginStorePane';

const POOL_DETAIL_MEM_CACHE = {};
import MediaComputeLedger from './MediaComputeLedger';
import RemoteDesktopViewer from './RemoteDesktopViewer';
import RecoveryQueueBanner from './RecoveryQueueBanner';
import {
  applyAppSwitchSmart,
  batchExtractAllGoogleSmart,
  callCompanion,
  extractBrowserCookiesSmart,
  getLocalAgentInfoSmart,
  probeAllLocalBridges,
  pickLocalFileViaFsApi,
} from '../localBridge';

function fmtHandoffCountdown(deadlineAt, fallbackRemSec, nowSec) {
  const dl = Number(deadlineAt || 0);
  const rem = dl > 0 ? Math.max(0, dl - Number(nowSec || Math.floor(Date.now() / 1000))) : Math.max(0, Number(fallbackRemSec || 0));
  const m = Math.floor(rem / 60);
  const s = Math.floor(rem % 60);
  return { rem, text: `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}` };
}

function GoogleMediaSplitPanel({
  split,
  activeFilter,
  onSelectFilter,
  onBatchColabLogin,
  onBatchKaggleLogin,
  onSingleSubLogin,
  busySubPlatform = '',
}) {
  if (!split?.colab || !split?.kaggle) return null;
  const colab = split.colab;
  const kaggle = split.kaggle;
  const colabPendingAccts = (colab.pending_accounts || []).map((x) => x.account).filter(Boolean);
  const colabPendingEmails = (colab.pending_accounts || []).map((x) => x.email).filter(Boolean);
  const kaggleLoginAccts = (kaggle.needs_login_accounts || []).map((x) => x.account).filter(Boolean);
  const kaggleLoginEmails = (kaggle.needs_login_accounts || []).map((x) => x.email).filter(Boolean);

  return (
    <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
      {/* Independent Google Colab Card */}
      <div className="rounded-xl border border-sky-500/35 bg-[#0a1120] p-3.5 text-xs space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <span className="rounded-md bg-sky-500/20 border border-sky-400/40 px-2 py-0.5 font-semibold text-sky-200">
              Google Colab 独立登录区
            </span>
            <span className="text-[11px] text-slate-400">单卡 Tesla T4 (~15GB 显存)</span>
          </div>
          {colabPendingAccts.length > 0 && (
            <ActionBtn
              size="xs"
              variant="primary"
              loading={busySubPlatform === 'colab'}
              onClick={() => onBatchColabLogin(colabPendingAccts, colabPendingEmails)}
              title="仅对尚未单独核验 Colab 的账号发起 Colab Google SSO 登录（不触发 Kaggle）"
            >
              <Play className="h-3 w-3" /> 批量单独登录 Colab ({colabPendingAccts.length})
            </ActionBtn>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2 text-[11px]">
          <button
            type="button"
            onClick={() => onSelectFilter(activeFilter === 'colab_live' ? 'all' : 'colab_live')}
            className={`rounded-lg border px-2.5 py-1 tabular-nums transition ${
              activeFilter === 'colab_live'
                ? 'border-emerald-400 bg-emerald-500/20 text-emerald-100'
                : 'border-emerald-500/35 bg-emerald-950/25 text-emerald-300 hover:border-emerald-400/60'
            }`}
          >
            Colab 已独立登录: <strong>{colab.ok_count || 0}</strong>
          </button>
          <button
            type="button"
            onClick={() => onSelectFilter(activeFilter === 'colab_needs_login' ? 'all' : 'colab_needs_login')}
            className={`rounded-lg border px-2.5 py-1 tabular-nums transition ${
              activeFilter === 'colab_needs_login'
                ? 'border-amber-400 bg-amber-500/20 text-amber-100'
                : 'border-amber-500/35 bg-amber-950/20 text-amber-300 hover:border-amber-400/60'
            }`}
          >
            Colab 待单独登录: <strong>{colab.needs_login_count || 0}</strong>
            {colab.sso_ready_count > 0 ? `（含 ${colab.sso_ready_count} 个已存 SID 待进站确认）` : ''}
          </button>
        </div>
        {(colab.pending_accounts || []).length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5 pt-1 border-t border-slate-800/80">
            <span className="text-[10px] text-slate-400">待登 Colab:</span>
            {(colab.pending_accounts || []).slice(0, 6).map((c) => (
              <button
                key={`cb-p-${c.account}`}
                type="button"
                onClick={() => onSingleSubLogin(c.account, c.email, 'colab')}
                className="inline-flex items-center gap-1 rounded border border-sky-500/35 bg-sky-950/30 px-1.5 py-0.5 font-mono text-[10px] text-sky-200 hover:bg-sky-500/25"
                title="点击在远程桌面单独发起该账号的 Colab 登录"
              >
                <span>{c.account}</span>
                <span className="text-sky-400">→登Colab</span>
              </button>
            ))}
            {(colab.pending_accounts || []).length > 6 && (
              <span className="text-[10px] text-slate-500">等 {colab.pending_accounts.length} 个</span>
            )}
          </div>
        )}
      </div>

      {/* Independent Kaggle Card */}
      <div className="rounded-xl border border-amber-500/35 bg-[#0a1120] p-3.5 text-xs space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <span className="rounded-md bg-amber-500/20 border border-amber-400/40 px-2 py-0.5 font-semibold text-amber-200">
              Kaggle 独立登录区
            </span>
            <span className="text-[11px] text-slate-400">双卡 Tesla T4 × 2 (30h/周)</span>
          </div>
          {kaggleLoginAccts.length > 0 && (
            <ActionBtn
              size="xs"
              variant="warning"
              loading={busySubPlatform === 'kaggle'}
              onClick={() => onBatchKaggleLogin(kaggleLoginAccts, kaggleLoginEmails)}
              title="仅对未登录 Kaggle 的账号单独发起 Kaggle Google SSO 注册/登录（遇到确认框自动拉起 :98 远程桌面，不影响 Colab）"
            >
              <Play className="h-3 w-3" /> 批量单独登录 Kaggle ({kaggleLoginAccts.length})
            </ActionBtn>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
          <button
            type="button"
            onClick={() => onSelectFilter(activeFilter === 'kaggle_claimed' ? 'all' : 'kaggle_claimed')}
            className={`rounded-lg border px-2 py-1 tabular-nums transition ${
              activeFilter === 'kaggle_claimed' || activeFilter === 'kaggle_gpu'
                ? 'border-emerald-400 bg-emerald-500/20 text-emerald-100'
                : 'border-emerald-500/35 bg-emerald-950/25 text-emerald-300 hover:border-emerald-400/60'
            }`}
          >
            Kaggle 已登录: <strong>{kaggle.ok_total_count ?? kaggle.gpu_verified_count ?? 0}</strong>
          </button>
          <button
            type="button"
            onClick={() => onSelectFilter(activeFilter === 'kaggle_needs_login' ? 'all' : 'kaggle_needs_login')}
            className={`rounded-lg border px-2 py-1 tabular-nums transition ${
              activeFilter === 'kaggle_needs_login'
                ? 'border-cyan-400 bg-cyan-500/20 text-cyan-100'
                : 'border-cyan-500/35 bg-cyan-950/25 text-cyan-200 hover:border-cyan-400/60'
            }`}
          >
            待单独登 Kaggle: <strong>{kaggle.needs_login_count || 0}</strong>
          </button>
          <button
            type="button"
            onClick={() => onSelectFilter(activeFilter === 'kaggle_banned' ? 'all' : 'kaggle_banned')}
            className={`rounded-lg border px-2 py-1 tabular-nums transition ${
              activeFilter === 'kaggle_banned'
                ? 'border-rose-400 bg-rose-500/20 text-rose-100'
                : 'border-rose-500/35 bg-rose-950/20 text-rose-300 hover:border-rose-400/60'
            }`}
          >
            Kaggle 已封禁: <strong>{kaggle.banned_count || 0}</strong>
          </button>
        </div>
        {(kaggle.needs_login_accounts || []).length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5 pt-1 border-t border-slate-800/80">
            <span className="text-[10px] text-slate-400">快捷单独处理:</span>
            {(kaggle.needs_login_accounts || [])
              .slice(0, 6)
              .map((k) => (
                <button
                  key={`kg-p-${k.account}`}
                  type="button"
                  onClick={() => onSingleSubLogin(k.account, k.email, 'kaggle')}
                  className="inline-flex items-center gap-1 rounded border border-amber-500/35 bg-amber-950/30 px-1.5 py-0.5 font-mono text-[10px] text-amber-200 hover:bg-amber-500/25"
                  title="点击在远程桌面单独登录该账号的 Kaggle"
                >
                  <span>{k.account}</span>
                  <span className="text-amber-400">→登Kaggle</span>
                </button>
              ))}
          </div>
        )}
      </div>
    </div>
  );
}

function WbHistoryStrip({ history, used7d = 0, usedToday = 0, reward7d = 0, fmtNum, compact = false }) {
  if (!Array.isArray(history) || history.length === 0) return null;
  const maxUsed = Math.max(1, ...history.map((d) => Number(d?.used || 0)));
  return (
    <div className={compact ? 'mt-1 pt-1 border-t border-emerald-500/15 space-y-1' : 'flex flex-wrap items-center gap-3 pt-1 border-t border-emerald-500/15 text-[11px]'}>
      <div className="flex flex-wrap items-center justify-between gap-2 text-[10px] text-slate-300 tabular-nums">
        <span>
          近7天用量 <strong className="text-cyan-300">{fmtNum(used7d)}</strong>
          <span className="text-slate-400"> · 今日 {fmtNum(usedToday)}</span>
        </span>
        {Number(reward7d || 0) > 0 && (
          <span className="text-emerald-300">+{fmtNum(reward7d)}奖励</span>
        )}
      </div>
      <div className={`flex items-end gap-1 ${compact ? 'h-4 w-full' : 'h-5 w-36'}`} title="近7日每日积分消耗（悬停柱条查看单日明细）">
        {history.map((d) => {
          const val = Number(d?.used || 0);
          const rew = Number(d?.reward || 0);
          const okCalls = Number(d?.ok_calls || 0);
          const hPct = val > 0 ? Math.max(18, Math.round((val / maxUsed) * 100)) : (d?.sampled || rew > 0 ? 12 : 8);
          const barCls = val > 0
            ? 'bg-cyan-400/85 hover:bg-cyan-300'
            : (rew > 0 ? 'bg-emerald-400/75 hover:bg-emerald-300' : (d?.sampled ? 'bg-slate-600/80' : 'bg-slate-800/80'));
          const tip = [
            `${d.date}${!d.sampled ? ' (当天未采样)' : ''}`,
            `消耗 ${fmtNum(val)} 积分`,
            rew > 0 ? `日活奖励 +${fmtNum(rew)}` : '',
            okCalls > 0 ? `:8046 成功 ${okCalls} 次` : '',
          ].filter(Boolean).join(' · ');
          return (
            <div key={d.date} title={tip} className="flex h-full flex-1 flex-col justify-end rounded-sm bg-slate-900/70">
              <div className={`w-full rounded-sm transition-all ${barCls}`} style={{ height: `${hPct}%` }} />
            </div>
          );
        })}
      </div>
    </div>
  );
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

function fmtUsageDur7d(secVal) {
  const sec = Math.max(0, Math.round(Number(secVal || 0)));
  if (sec <= 0) return '0m';
  if (sec < 60) return `${sec}s`;
  if (sec < 3600) return `${Math.max(1, Math.round(sec / 60))}m`;
  if (sec < 86400) {
    const hrs = (sec / 3600).toFixed(1).replace(/\.0$/, '');
    return `${hrs}h`;
  }
  const d = Math.floor(sec / 86400);
  const h = Math.round((sec % 86400) / 3600);
  return h > 0 ? `${d}d${h}h` : `${d}d`;
}

function AccountUsage7dStrip({ usage, poolName, fmtTsFn }) {
  if (!usage || typeof usage !== 'object') return null;
  const isAgy = usage.kind === 'antigravity' || poolName === 'antigravity';
  const isWeb = usage.kind === 'web_bridge' || String(poolName || '').endsWith('-web');
  const isWb = usage.kind === 'credits' || poolName === 'workbuddy';
  const usedIn7d = Boolean(usage.used_in_7d);
  const primarySec = Number(usage.primary_sec_7d ?? usage.mounted_sec_7d ?? usage.active_sec_7d ?? 0);
  const activeSec = Number(usage.active_sec_7d || 0);
  const timeShare = Number(usage.time_share_pct_7d || 0);
  const quotaShare = Number(usage.quota_share_pct_7d || 0);
  const hasUsedPct = usage.used_pct_7d !== null && usage.used_pct_7d !== undefined;
  const usedPct = hasUsedPct ? Number(usage.used_pct_7d || 0) : null;
  const peerExtGw = Number(usage.peer_gw_used_pct || 0) + Number(usage.ext_gw_used_pct || 0);
  const peerExtCw = Number(usage.peer_cw_used_pct || 0) + Number(usage.ext_cw_used_pct || 0);
  const peerExtPeak = Math.max(peerExtGw, peerExtCw);
  const daily = Array.isArray(usage.daily_7d) ? usage.daily_7d : [];

  if (!usedIn7d) {
    return (
      <div className="rounded-lg border border-slate-800/80 bg-[#070b13] p-2 space-y-1 text-[10px] text-slate-500">
        <div className="flex items-center justify-between gap-1.5">
          <span>时长 0m · 耗额 0%</span>
          <span className="rounded bg-slate-800/90 px-1.5 py-0.2 text-[9px] text-slate-400">7d未用</span>
        </div>
        {isAgy && peerExtPeak > 0.1 && (
          <div
            className="text-amber-300/80 truncate"
            title={`本机7天内未挂载使用该号，但检测到同源家庭组或外部消耗了 ${peerExtPeak.toFixed(1)}% 周额度`}
          >
            同源/外部 -{peerExtPeak.toFixed(1)}%
          </div>
        )}
      </div>
    );
  }

  const dailyMetric = (d) => {
    if (isAgy) return Number(d?.used_pct || 0) * 10 + Number(d?.mounted_sec || 0) / 600 + Number(d?.switches || 0) * 2;
    if (isWb) return Number(d?.used_credits || 0) + Number(d?.calls || 0);
    return Number(d?.calls || 0) * 10 + Number(d?.active_sec || d?.mounted_sec || 0) / 60;
  };
  const maxDayVal = Math.max(1, ...daily.map(dailyMetric));
  const barPct = Math.max(
    0,
    Math.min(100, usedPct !== null && !isWeb ? usedPct : Math.max(quotaShare, timeShare)),
  );

  const detailParts = [];
  if (isAgy) {
    if (Number(usage.my_gw_used_pct || 0) > 0) detailParts.push(`G周 ${Number(usage.my_gw_used_pct).toFixed(1)}%`);
    if (usage.my_cw_used_pct !== null && usage.my_cw_used_pct !== undefined && Number(usage.my_cw_used_pct) > 0) {
      detailParts.push(`C周 ${Number(usage.my_cw_used_pct).toFixed(1)}%`);
    }
    if (Number(usage.my_g5_used_pct || 0) > 0) detailParts.push(`5h累 ${Number(usage.my_g5_used_pct).toFixed(0)}%`);
    if (Number(usage.switches_7d || 0) > 0) detailParts.push(`切${usage.switches_7d}次`);
    if (Number(usage.turns_7d || 0) > 0) detailParts.push(`${usage.turns_7d}轮`);
  } else {
    if (Number(usage.calls_7d || 0) > 0) detailParts.push(`调用 ${usage.calls_7d}次`);
    if (Number(usage.switches_7d || 0) > 0) detailParts.push(`切${usage.switches_7d}次`);
  }

  return (
    <div className="rounded-lg border border-cyan-500/25 bg-[#090d16] p-2 space-y-1.5 text-[10px] tabular-nums">
      <div
        className="flex items-center justify-between gap-1.5"
        title={
          isAgy
            ? `近7天挂载时长 ${fmtUsageDur7d(primarySec)}（活跃耗额时段 ${fmtUsageDur7d(activeSec)}），占全池7天总时长 ${timeShare.toFixed(1)}%`
            : `近7天累计使用/执行时长 ${fmtUsageDur7d(primarySec)}，占全池总时长 ${timeShare.toFixed(1)}%`
        }
      >
        <span className="text-slate-400">
          使用时间 <strong className="text-cyan-300 text-[11px]">{fmtUsageDur7d(primarySec)}</strong>
        </span>
        <span className="text-slate-400">
          {isAgy && activeSec > 0 ? `活跃 ${fmtUsageDur7d(activeSec)}` : (timeShare > 0 ? `占池 ${timeShare.toFixed(1)}%` : '')}
        </span>
      </div>

      <div
        className="flex items-center justify-between gap-1.5"
        title={
          isAgy
            ? `近7天我使用该号消耗的周额度比例 ${usedPct?.toFixed(1) ?? 0}%，占我在全池7天总消耗的 ${quotaShare.toFixed(1)}%`
            : `近7天该号额度/调用消耗比例（占全池7天总用量 ${quotaShare.toFixed(1)}%）`
        }
      >
        {isWeb ? (
          <>
            <span className="text-slate-400">
              用量占比 <strong className="text-emerald-300 text-[11px]">{quotaShare.toFixed(1)}%</strong>
            </span>
            {timeShare > 0 && <span className="text-slate-500">时长比 {timeShare.toFixed(1)}%</span>}
          </>
        ) : usedPct !== null ? (
          <>
            <span className="text-slate-400">
              耗额比例 <strong className={`text-[11px] ${usedPct >= 60 ? 'text-amber-300' : 'text-emerald-300'}`}>{usedPct.toFixed(1)}%</strong>
            </span>
            {quotaShare > 0 ? (
              <span className="text-slate-400">占池 {quotaShare.toFixed(1)}%</span>
            ) : (
              timeShare > 0 && <span className="text-slate-500">时长 {timeShare.toFixed(1)}%</span>
            )}
          </>
        ) : (
          <>
            <span className="text-slate-400">
              占池消耗 <strong className="text-emerald-300 text-[11px]">{quotaShare.toFixed(1)}%</strong>
            </span>
            {timeShare > 0 && <span className="text-slate-500">时长 {timeShare.toFixed(1)}%</span>}
          </>
        )}
      </div>

      <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800" title={`近7天额度/用量比例 ${barPct.toFixed(1)}%`}>
        <div
          className={`h-full transition-all ${barPct >= 75 ? 'bg-amber-400' : 'bg-cyan-400'}`}
          style={{ width: `${Math.max(4, barPct)}%` }}
        />
      </div>

      <div className="flex items-center justify-between gap-1 text-[10px] text-slate-400">
        <span className="truncate" title={detailParts.join(' · ')}>
          {detailParts.length > 0 ? detailParts.join(' · ') : '近7天已使用'}
        </span>
        {isAgy && peerExtPeak > 0.1 ? (
          <span
            className="text-amber-300/85 shrink-0"
            title={`非本机挂载期间同源家庭组或外部消耗周额度 ${peerExtPeak.toFixed(1)}%`}
          >
            外部-{peerExtPeak.toFixed(1)}%
          </span>
        ) : (
          usage.last_used_at && fmtTsFn && (
            <span className="text-slate-500 shrink-0" title={`最近使用: ${fmtTsFn(usage.last_used_at)}`}>
              {String(fmtTsFn(usage.last_used_at)).slice(5, 16)}
            </span>
          )
        )}
      </div>

      {daily.length > 0 && (
        <div className="flex items-end gap-0.5 h-3 pt-0.5" title="近7天每日使用分布（悬停查看单日时长与额度）">
          {daily.map((d) => {
            const m = dailyMetric(d);
            const activeDay = m > 0;
            const hPct = activeDay ? Math.max(24, Math.round((m / maxDayVal) * 100)) : 14;
            const dSec = Number(d?.mounted_sec || d?.active_sec || 0);
            const tipParts = [
              `${d.date}`,
              dSec > 0 ? `时长 ${fmtUsageDur7d(dSec)}` : '',
              isAgy && Number(d?.used_pct || 0) > 0 ? `耗额 ${Number(d.used_pct).toFixed(1)}%` : '',
              isWb && Number(d?.used_credits || 0) > 0 ? `耗分 ${d.used_credits}` : '',
              Number(d?.calls || d?.turns || 0) > 0 ? `调用 ${d.calls || d.turns}次` : '',
              Number(d?.switches || 0) > 0 ? `切号 ${d.switches}次` : '',
            ].filter(Boolean);
            return (
              <div
                key={d.date}
                title={tipParts.length > 1 ? tipParts.join(' · ') : `${d.date} · 未使用`}
                className="flex h-full flex-1 flex-col justify-end rounded-[1px] bg-slate-900/90"
              >
                <div
                  className={`w-full rounded-[1px] ${activeDay ? 'bg-cyan-400/85 hover:bg-cyan-300' : 'bg-slate-800/80'}`}
                  style={{ height: `${hPct}%` }}
                />
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

function PoolUsage7dSummaryBar({ summary, poolName, quotaFilter, onSelectQuotaFilter, onOpenAgyUsageModal }) {
  if (!summary || typeof summary !== 'object') return null;
  const isAgy = summary.kind === 'antigravity' || poolName === 'antigravity';
  const isWb = summary.kind === 'credits' || poolName === 'workbuddy';
  const usedCnt = Number(summary.used_accounts_7d || 0);
  const totalCnt = Number(summary.total_accounts || 0);
  const unusedValidCnt = Number(summary.unused_valid_accounts_7d || 0);
  const primarySec = Number(summary.total_primary_sec_7d || 0);
  const activeSec = Number(summary.total_active_sec_7d || 0);
  const totalSw = Number(summary.total_switches_7d || 0);
  const totalCalls = Number(summary.total_calls_7d || 0);
  const daily = Array.isArray(summary.daily_7d) ? summary.daily_7d : [];
  const dayVal = (d) => (isAgy
    ? Number(d?.my_used_pct || 0) * 10 + Number(d?.mounted_sec || 0) / 600 + Number(d?.switches || 0)
    : Number(d?.used_credits || 0) + Number(d?.calls || 0) * 5 + Number(d?.active_sec || d?.mounted_sec || 0) / 60);
  const maxDay = Math.max(1, ...daily.map(dayVal));

  return (
    <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-cyan-500/20 bg-[#090f1c] px-3 py-2 text-[11px] tabular-nums">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-slate-300">
        <span className="inline-flex items-center gap-1 font-semibold text-cyan-200">
          <Clock className="h-3.5 w-3.5 text-cyan-400" />
          近7天我的使用 (仅统计7d)
        </span>
        <button
          type="button"
          onClick={() => onSelectQuotaFilter && onSelectQuotaFilter(quotaFilter === 'used7d' ? 'all' : 'used7d')}
          className={`rounded border px-1.5 py-0.5 text-[10px] transition ${
            quotaFilter === 'used7d'
              ? 'border-cyan-400 bg-cyan-500/20 text-cyan-100 font-semibold'
              : 'border-slate-700/80 bg-slate-900/80 text-slate-300 hover:border-cyan-500/50'
          }`}
          title="点击筛选近7天我实际使用过的账号"
        >
          已用账号 <strong className="text-cyan-300">{usedCnt}</strong> / {totalCnt}
        </button>
        <button
          type="button"
          onClick={() => onSelectQuotaFilter && onSelectQuotaFilter(quotaFilter === 'unused7d' ? 'all' : 'unused7d')}
          className={`rounded border px-1.5 py-0.5 text-[10px] transition ${
            quotaFilter === 'unused7d'
              ? 'border-emerald-400 bg-emerald-500/20 text-emerald-100 font-semibold'
              : 'border-slate-700/80 bg-slate-900/80 text-slate-400 hover:border-emerald-500/50 hover:text-slate-200'
          }`}
          title="点击筛选近7天完全未动用过的闲置账号（可优先调度）"
        >
          7d闲置有效 <strong className="text-emerald-300">{unusedValidCnt}</strong>
        </button>
        <span>
          累计时长 <strong className="text-cyan-300">{fmtUsageDur7d(primarySec)}</strong>
          {isAgy && activeSec > 0 && <span className="text-slate-400"> (活跃耗额 {fmtUsageDur7d(activeSec)})</span>}
        </span>
        {isAgy ? (
          <>
            <span>
              我的周额度消耗 <strong className="text-emerald-300">{Number(summary.total_my_used_pct_7d || 0).toFixed(1)}%</strong>
              <span className="text-slate-400"> (折合 {Number(summary.equivalent_accounts_used_7d || 0).toFixed(2)} 号 · 5h累计 {Number(summary.total_my_g5_used_pct_7d || 0).toFixed(0)}%)</span>
            </span>
            <span>切号 <strong className="text-slate-100">{totalSw}</strong> 次</span>
          </>
        ) : (
          <>
            {totalCalls > 0 && <span>7d总调用 <strong className="text-emerald-300">{totalCalls}</strong> 次</span>}
            {isWb && summary.total_used_credits_7d !== null && summary.total_used_credits_7d !== undefined && (
              <span>7d总耗分 <strong className="text-cyan-300">{Number(summary.total_used_credits_7d).toFixed(1)}</strong></span>
            )}
            {totalSw > 0 && <span>切号 <strong className="text-slate-100">{totalSw}</strong> 次</span>}
          </>
        )}
      </div>

      <div className="flex items-center gap-2">
        {daily.length > 0 && (
          <div className="flex items-end gap-1 h-4 w-24" title="近7天全池每日使用趋势">
            {daily.map((d) => {
              const v = dayVal(d);
              const h = v > 0 ? Math.max(22, Math.round((v / maxDay) * 100)) : 14;
              const dSec = Number(d?.mounted_sec || d?.active_sec || 0);
              const tip = [
                d.date,
                dSec > 0 ? `时长 ${fmtUsageDur7d(dSec)}` : '',
                isAgy && Number(d?.my_used_pct || 0) > 0 ? `周耗额 ${Number(d.my_used_pct).toFixed(1)}%` : '',
                Number(d?.calls || d?.turns || 0) > 0 ? `调用 ${d.calls || d.turns}次` : '',
                Number(d?.switches || 0) > 0 ? `切号 ${d.switches}次` : '',
              ].filter(Boolean).join(' · ');
              return (
                <div key={d.date} title={tip} className="flex h-full flex-1 flex-col justify-end rounded-xs bg-slate-900">
                  <div className={`w-full rounded-xs ${v > 0 ? 'bg-cyan-400/85' : 'bg-slate-800'}`} style={{ height: `${h}%` }} />
                </div>
              );
            })}
          </div>
        )}
        {isAgy && onOpenAgyUsageModal && (
          <button
            type="button"
            onClick={onOpenAgyUsageModal}
            className="rounded border border-cyan-500/35 bg-cyan-500/10 px-2 py-0.5 text-[10px] font-medium text-cyan-200 hover:bg-cyan-500/20"
          >
            7天排行明细
          </button>
        )}
      </div>
    </div>
  );
}

export default function PoolsTab({
  pools,
  emailSteward = null,
  selectedPool,
  isActive = true,
  onSelectPool,
  onNavigateHome,
  onOpenRemoteDesktop,
  onRefreshOverview,
  onNavigate,
  refreshTick = 0,
  notify,
}) {
  const goHome = useCallback(() => {
    if (onNavigateHome) onNavigateHome();
    else onSelectPool?.('home');
  }, [onNavigateHome, onSelectPool]);

  const isEmailView = selectedPool === 'by-email' || selectedPool === '__email__';
  const isStoreView = selectedPool === 'plugin-store' || selectedPool === 'free-plugins';
  const poolNamesSet = useMemo(() => new Set((pools || []).map((p) => p.pool)), [pools]);
  const isPluginDetailView = !isEmailView && !isStoreView && Boolean(selectedPool && selectedPool !== 'home' && poolNamesSet.has(selectedPool));
  const isHomeView = !isEmailView && !isStoreView && !isPluginDetailView;
  const activePool = isPluginDetailView ? selectedPool : '';

  const [homeCategory, setHomeCategory] = useState('all');
  const [runningReloginPools, setRunningReloginPools] = useState({});
  const [stewardJob, setStewardJob] = useState(() => emailSteward?.active_job || emailSteward?.latest_job || null);
  const [stewardBusy, setStewardBusy] = useState(false);

  useEffect(() => {
    const srvJob = emailSteward?.active_job || null;
    if (srvJob?.job_id && (!stewardJob || stewardJob.status !== 'running')) {
      setStewardJob(srvJob);
    }
  }, [emailSteward?.active_job?.job_id, stewardJob]);

  useEffect(() => {
    if (!stewardJob?.job_id || stewardJob.status !== 'running') return undefined;
    let cancelled = false;
    const poll = async () => {
      try {
        const res = await apiFetch(`/api/emails/steward/status/${encodeURIComponent(stewardJob.job_id)}`);
        if (cancelled || !res?.job) return;
        setStewardJob(res.job);
        if (res.job.status !== 'running') {
          setStewardBusy(false);
          if (res.job.status === 'done') {
            const r = res.job.result || {};
            notify?.(
              `✅ 账号管家巡检完成：ThinkBook导入 ${r.harvest_imported ?? 0}，本机Chrome导入 ${r.harvest_local_imported ?? 0}，HTTP秒固化 ${r.http_promoted ?? 0}，当前固化 ${r.sealed_total ?? 0}/${r.gmail_total ?? 0}`,
              'success'
            );
            onRefreshOverview?.({ force: true, silent: true });
          } else if (res.job.error) {
            notify?.(`账号管家异常: ${res.job.error}`, 'error');
          }
        }
      } catch {
        // transient poll error
      }
    };
    const t = setInterval(poll, 1500);
    return () => {
      cancelled = true;
      clearInterval(t);
    };
  }, [stewardJob?.job_id, stewardJob?.status, notify, onRefreshOverview]);

  const handleRunStewardNow = useCallback(async () => {
    setStewardBusy(true);
    try {
      const res = await apiFetch('/api/emails/steward/run', {
        method: 'POST',
        body: JSON.stringify({ force: true }),
      });
      if (res?.job) setStewardJob(res.job);
      notify?.('🤖 已启动账号管家（采集 Chrome → 自动固化 → 全平台入池）', 'info');
    } catch (err) {
      setStewardBusy(false);
      notify?.(`启动账号管家失败: ${err.message}`, 'error');
    }
  }, [notify]);

  const handleToggleStewardSchedule = useCallback(async (enabled) => {
    try {
      await apiFetch('/api/emails/gmail/keepalive-config', {
        method: 'POST',
        body: JSON.stringify({ enabled }),
      });
      notify?.(enabled ? '✅ 已开启定时账号管家' : '已暂停定时账号管家', 'info');
      onRefreshOverview?.({ force: true, silent: true });
    } catch (err) {
      notify?.(`更新管家配置失败: ${err.message}`, 'error');
    }
  }, [notify, onRefreshOverview]);

  const handleReloginRunningChange = useCallback((poolKey, isRunning) => {
    setRunningReloginPools((prev) => {
      const nextVal = Boolean(isRunning);
      if (Boolean(prev[poolKey]) === nextVal) return prev;
      return { ...prev, [poolKey]: nextVal };
    });
  }, []);

  const POOL_CAT_MAP = {
    antigravity: 'cli',
    workbuddy: 'cli',
    chatgpt: 'cli',
    claude: 'cli',
    cursor: 'cli',
    'chatgpt-web': 'web',
    'gemini-web': 'web',
    'deepseek-web': 'web',
    'google-web': 'web',
    'google-media': 'media',
    'social-mobile': 'media',
    aistudio: 'api',
    onemin: 'api',
    apinex: 'api',
    zemith: 'api',
    parallax: 'api',
    overchat: 'api',
  };
  const CAT_LABEL = {
    cli: '桌面与 CLI',
    web: 'Web 桥接',
    media: '社媒与创作',
    api: 'API 与扩展',
  };
  const SHORT_LABEL = {
    antigravity: 'Antigravity',
    workbuddy: 'WorkBuddy',
    chatgpt: 'ChatGPT / Codex',
    claude: 'Claude CLI',
    cursor: 'Cursor',
    'chatgpt-web': 'ChatGPT Web',
    'gemini-web': 'Gemini Web',
    'deepseek-web': 'DeepSeek Web',
    'google-web': 'Google AI Mode',
    'google-media': '音视频创作池',
    'social-mobile': '社交媒体手机池',
    aistudio: 'AI Studio',
    onemin: '1min.AI',
    apinex: 'APInex',
    zemith: 'Zemith',
    parallax: 'Parallax',
    overchat: 'Overchat',
  };

  // Mount only the active pool pane plus any pools with active background relogin tasks (massive perf win)
  const mountedPoolKeys = useMemo(() => {
    const keys = new Set();
    if (activePool && poolNamesSet.has(activePool)) keys.add(activePool);
    Object.entries(runningReloginPools).forEach(([pk, running]) => {
      if (running && poolNamesSet.has(pk)) keys.add(pk);
    });
    return Array.from(keys);
  }, [activePool, poolNamesSet, runningReloginPools]);

  const activePoolObj = useMemo(
    () => (pools || []).find((p) => p.pool === activePool) || null,
    [pools, activePool],
  );

  const allPools = pools || [];
  const filteredHomePools = useMemo(() => {
    if (homeCategory === 'all') return allPools;
    return allPools.filter((p) => (POOL_CAT_MAP[p.pool] || 'api') === homeCategory);
  }, [allPools, homeCategory]); // eslint-disable-line react-hooks/exhaustive-deps

  const gk = emailSteward?.gmail_keepalive || {};
  const esSum = emailSteward?.summary || {};
  const esCfg = emailSteward?.config || {};
  const stewardEnabled = esCfg.enabled !== false;
  const stewardRunning = stewardBusy || stewardJob?.status === 'running';
  const stewardLogs = Array.isArray(stewardJob?.logs) ? stewardJob.logs : [];
  const stewardLastLine = stewardLogs.length > 0 ? stewardLogs[stewardLogs.length - 1] : '';
  const s7dInfo = emailSteward?.solidification_7d || esSum?.solidification_7d || {};
  const sealedCnt = Number(gk.sealed ?? 0);
  const gmailTotal = Number(gk.total ?? 0);
  const stagedCnt = Number(gk.staged ?? 0);
  const unsealedCnt = Number(gk.unsealed ?? 0);
  const sealed7dTotal = Number(gk.sealed_7d_total ?? s7dInfo.sealed_7d_total ?? sealedCnt);
  const dropped7dCnt = Number(gk.dropped_7d_count ?? s7dInfo.dropped_7d_count ?? 0);
  const dropped7dEmails = Array.isArray(gk.dropped_7d_emails)
    ? gk.dropped_7d_emails
    : (Array.isArray(s7dInfo.dropped_7d_emails) ? s7dInfo.dropped_7d_emails : []);

  return (
    <div className="space-y-4">
      {/* VIEW 1: Account Pool Home (Core Foundation + Installed Plugins Apple Bento Grid) */}
      {isHomeView && (
        <div className="mx-auto max-w-6xl space-y-6">
          {/* Home Header */}
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h1 className="text-xl font-semibold tracking-tight text-slate-100">账号池中心</h1>
              <p className="mt-0.5 text-xs text-slate-400">
                核心邮箱固化底座 + {allPools.length} 个已安装平台插件 · 单击任意卡片进入专属工作台
              </p>
            </div>
            <button
              type="button"
              onClick={() => onSelectPool('plugin-store')}
              className="inline-flex items-center gap-1.5 rounded-xl bg-cyan-500 px-3.5 py-2 text-xs font-semibold text-slate-950 shadow-sm transition hover:bg-cyan-400"
            >
              <Store className="h-3.5 w-3.5" />
              插件生态市场
            </button>
          </div>

          {/* Core Foundation Bento Card */}
          <section className="rounded-2xl border border-emerald-500/35 bg-gradient-to-br from-emerald-950/35 via-[#0c1424] to-[#0a1220] p-5 shadow-sm">
            <div className="flex flex-wrap items-center justify-between gap-4">
              <div className="flex items-start gap-3.5 sm:items-center min-w-0">
                <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-2xl border border-emerald-500/40 bg-emerald-500/15 text-emerald-300 shadow-sm">
                  <Lock className="h-5 w-5" />
                </div>
                <div className="min-w-0 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="text-base font-semibold text-emerald-50">核心底座 · 邮箱永久固化中心 & 账号管家</h2>
                    <span className="rounded-full border border-emerald-500/35 bg-emerald-500/10 px-2 py-0.5 text-[10px] font-medium text-emerald-300">
                      系统核心 · 全池依赖
                    </span>
                  </div>
                  <p className="text-xs text-slate-400">
                    统一托管 Google / 邮箱根会话与 2FA 保险箱，向已安装平台插件提供安全免密导入与自动保活
                  </p>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2 shrink-0">
                <button
                  type="button"
                  disabled={stewardRunning}
                  onClick={handleRunStewardNow}
                  className={`inline-flex items-center gap-1.5 rounded-xl border px-3 py-1.5 text-xs font-medium transition ${
                    stewardRunning
                      ? 'border-cyan-500/50 bg-cyan-500/20 text-cyan-200 cursor-wait'
                      : 'border-slate-700 bg-[#0f172a] text-slate-200 hover:border-cyan-500/50 hover:bg-slate-800'
                  }`}
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${stewardRunning ? 'animate-spin' : ''}`} />
                  {stewardRunning ? '巡检中...' : '立即巡检'}
                </button>
                <button
                  type="button"
                  onClick={() => onSelectPool('by-email')}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-emerald-500/45 bg-emerald-500/15 px-3.5 py-1.5 text-xs font-semibold text-emerald-100 transition hover:bg-emerald-500/25"
                >
                  打开固化总账 →
                </button>
              </div>
            </div>

            <div className="mt-4 grid grid-cols-2 gap-2.5 border-t border-emerald-500/15 pt-4 sm:grid-cols-4">
              <div className="rounded-xl border border-slate-800/80 bg-[#090f1b]/80 px-3.5 py-2.5">
                <div className="text-[11px] text-slate-400">永久固化 Gmail</div>
                <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-emerald-300">
                  {sealedCnt}<span className="text-xs font-normal text-slate-500"> / {gmailTotal}</span>
                </div>
                {(stagedCnt > 0 || unsealedCnt > 0) && (
                  <div className="mt-0.5 text-[10px] text-slate-500 tabular-nums">待固化 {stagedCnt} · 未固化 {unsealedCnt}</div>
                )}
              </div>

              <div className="rounded-xl border border-slate-800/80 bg-[#090f1b]/80 px-3.5 py-2.5">
                <div className="text-[11px] text-slate-400">2FA / 全量邮箱</div>
                <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-cyan-200">
                  {esSum.with_2fa || 0}<span className="text-xs font-normal text-slate-500"> / {esSum.total || 0}</span>
                </div>
                <div className="mt-0.5 text-[10px] text-slate-500">独立保险箱隔离存储</div>
              </div>

              <button
                type="button"
                onClick={() => {
                  if (dropped7dCnt > 0) {
                    try { window.sessionStorage.setItem('agui_email_cap_jump', 'gmail_dropped_investigate'); } catch {}
                    window.dispatchEvent(new CustomEvent('agui-email-cap-jump', { detail: 'gmail_dropped_investigate' }));
                  }
                  onSelectPool('by-email');
                }}
                className={`rounded-xl border px-3.5 py-2.5 text-left transition ${
                  dropped7dCnt > 0
                    ? 'border-rose-500/45 bg-rose-950/25 hover:bg-rose-950/40'
                    : 'border-slate-800/80 bg-[#090f1b]/80 hover:border-slate-700'
                }`}
                title={dropped7dCnt > 0 ? `掉固化账号: ${dropped7dEmails.join(', ')}` : '近7天固化稳定'}
              >
                <div className="text-[11px] text-slate-400">近 7 天掉固化</div>
                <div className={`mt-1 font-mono text-lg font-semibold tabular-nums ${dropped7dCnt > 0 ? 'text-rose-300' : 'text-emerald-300'}`}>
                  {dropped7dCnt}
                  <span className="ml-1 font-sans text-xs font-normal text-slate-400">
                    {dropped7dCnt > 0 ? '点击调查' : (sealed7dTotal > 0 ? '零掉线' : '稳定')}
                  </span>
                </div>
                <div className="mt-0.5 text-[10px] text-slate-500">7天已固化 {sealed7dTotal}</div>
              </button>

              <div className="rounded-xl border border-slate-800/80 bg-[#090f1b]/80 px-3.5 py-2.5">
                <div className="text-[11px] text-slate-400">定时自动管家</div>
                <label className="mt-1.5 flex cursor-pointer items-center gap-2 text-xs font-medium text-slate-200">
                  <input
                    type="checkbox"
                    checked={stewardEnabled}
                    onChange={(e) => handleToggleStewardSchedule(e.target.checked)}
                    className="rounded border-slate-600 bg-slate-900 accent-emerald-500"
                  />
                  <span>{stewardEnabled ? `每 ${esCfg.interval_min || 30}m 巡检` : '已暂停'}</span>
                </label>
                {Number(esCfg.last_steward_at || esCfg.last_tick_at || 0) > 0 && (
                  <div className="mt-0.5 truncate text-[10px] text-slate-500 tabular-nums">
                    上次: {fmtTs(esCfg.last_steward_at || esCfg.last_tick_at)}
                  </div>
                )}
              </div>
            </div>

            {stewardLastLine && (
              <div className="mt-3 truncate rounded-lg border border-cyan-500/20 bg-slate-950/60 px-3 py-1.5 font-mono text-[10.5px] text-cyan-300/90">
                {stewardLastLine}
              </div>
            )}
          </section>

          {/* Installed Platform Plugins Bento Grid */}
          <section className="space-y-3.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5">
                {[
                  { id: 'all', label: `全部已装 (${allPools.length})` },
                  { id: 'cli', label: '桌面与 CLI' },
                  { id: 'web', label: 'Web 桥接' },
                  { id: 'media', label: '社媒与创作' },
                  { id: 'api', label: 'API 与扩展' },
                ].map((c) => (
                  <button
                    key={c.id}
                    type="button"
                    onClick={() => setHomeCategory(c.id)}
                    className={`rounded-full border px-3 py-1 text-xs font-medium transition ${
                      homeCategory === c.id
                        ? 'border-slate-200 bg-slate-100 text-slate-950'
                        : 'border-slate-800 bg-[#0e1526] text-slate-400 hover:border-slate-700 hover:text-slate-200'
                    }`}
                  >
                    {c.label}
                  </button>
                ))}
              </div>
              <span className="text-[11px] text-slate-500">单击卡片进入插件专属工作台</span>
            </div>

            <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-3">
              {filteredHomePools.map((p) => {
                const okCount = Number(p?.summary?.ok || 0);
                const totalCount = Number(p?.summary?.total || 0);
                const cdCount = Number(p?.summary?.cooldown || 0);
                const invCount = Number(p?.summary?.invalid || 0);
                const pct = totalCount > 0 ? Math.round((okCount / totalCount) * 100) : 0;
                const catKey = POOL_CAT_MAP[p.pool] || 'api';
                const isRunningBg = Boolean(runningReloginPools[p.pool]);

                return (
                  <div
                    key={p.pool}
                    role="button"
                    tabIndex={0}
                    onClick={() => onSelectPool(p.pool)}
                    onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onSelectPool(p.pool); } }}
                    className="group flex cursor-pointer flex-col justify-between gap-3.5 rounded-2xl border border-slate-800/90 bg-[#0d1424] p-4 shadow-sm transition hover:border-cyan-500/50 hover:bg-[#10192d]"
                  >
                    <div className="space-y-2.5">
                      <div className="flex items-start justify-between gap-3">
                        <div className="flex items-center gap-3 min-w-0">
                          <PlatformPluginIcon id={p.pool} size="md" />
                          <div className="min-w-0">
                            <div className="flex items-center gap-1.5">
                              <h3 className="truncate text-sm font-semibold text-slate-100">
                                {SHORT_LABEL[p.pool] || p.label}
                              </h3>
                              {isRunningBg && (
                                <span className="h-2 w-2 shrink-0 animate-pulse rounded-full bg-cyan-400" title="后台正在重登" />
                              )}
                            </div>
                            <div className="mt-0.5 text-[11px] text-slate-400">
                              {CAT_LABEL[catKey]} · <span className="font-mono text-slate-500">{p.kind}</span>
                            </div>
                          </div>
                        </div>
                        <span className={`shrink-0 rounded-full border px-2 py-0.5 font-mono text-[11px] font-medium tabular-nums ${
                          okCount > 0
                            ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
                            : 'border-slate-700 bg-slate-900 text-slate-400'
                        }`}>
                          {okCount}/{totalCount}
                        </span>
                      </div>

                      <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-400 tabular-nums">
                        <span>有效 <strong className="text-emerald-300">{okCount}</strong></span>
                        {cdCount > 0 && <span>冷却 <strong className="text-amber-300">{cdCount}</strong></span>}
                        {invCount > 0 && <span>待重登 <strong className="text-rose-300">{invCount}</strong></span>}
                        <span className="ml-auto font-mono text-[10.5px] text-slate-500">{pct}%</span>
                      </div>
                    </div>

                    <div className="space-y-2 border-t border-slate-800/80 pt-2.5">
                      <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800/90">
                        <div
                          className={`h-full rounded-full transition-all ${pct >= 50 ? 'bg-emerald-400' : pct > 0 ? 'bg-amber-400' : 'bg-slate-600'}`}
                          style={{ width: `${pct}%` }}
                        />
                      </div>
                      <div className="flex items-center justify-between gap-2 text-[11.5px]">
                        <span className="truncate text-slate-400">
                          当前: <strong className="font-mono font-medium text-slate-200">{p.active || '未激活'}</strong>
                        </span>
                        <span className="shrink-0 font-medium text-cyan-300 transition group-hover:translate-x-0.5">
                          进入管理 →
                        </span>
                      </div>
                    </div>
                  </div>
                );
              })}

              {/* Add plugin card */}
              <button
                type="button"
                onClick={() => onSelectPool('plugin-store')}
                className="flex min-h-[158px] flex-col items-center justify-center gap-2 rounded-2xl border border-dashed border-slate-700/80 bg-transparent p-4 text-center transition hover:border-cyan-500/50 hover:bg-[#0d1424]/70"
              >
                <div className="flex h-11 w-11 items-center justify-center rounded-2xl bg-slate-800/80 text-cyan-300">
                  <Plus className="h-5 w-5" />
                </div>
                <div className="text-sm font-semibold text-slate-200">从插件生态市场添加平台</div>
                <div className="text-[11px] text-slate-400">浏览全部 17 个平台插件 · 一键安装或卸载</div>
              </button>
            </div>
          </section>
        </div>
      )}

      {/* VIEW 2: Core Email Vault Directory */}
      {isEmailView && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800/90 pb-3">
            <div className="flex flex-wrap items-center gap-2.5">
              <button
                type="button"
                onClick={goHome}
                className="inline-flex items-center gap-1.5 rounded-xl border border-slate-700/80 bg-[#0f1627] px-3 py-1.5 text-xs font-medium text-slate-200 transition hover:border-cyan-500/50 hover:bg-slate-800/80"
              >
                <ArrowLeft className="h-3.5 w-3.5" />
                返回账号池主页
              </button>
              <span className="text-xs text-slate-500">账号池中心 /</span>
              <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-emerald-200">
                <Lock className="h-3.5 w-3.5" />
                核心底座 · 邮箱永久固化总账
              </span>
            </div>
          </div>
          <EmailDirectoryTab
            isActive={isActive && isEmailView}
            onSwitchPool={onSelectPool}
            onOpenRemoteDesktop={onOpenRemoteDesktop}
            onRefreshOverview={onRefreshOverview}
            notify={notify}
          />
        </div>
      )}

      {/* VIEW 3: Unified Plugin Store */}
      {isStoreView && (
        <PluginStorePane
          isActive={isActive && isStoreView}
          onNavigateHome={goHome}
          onOpenPlugin={onSelectPool}
          onOpenRemoteDesktop={onOpenRemoteDesktop}
          onRefreshOverview={onRefreshOverview}
          onNavigateGateway={onNavigate ? () => onNavigate('gateway') : undefined}
          notify={notify}
        />
      )}

      {/* VIEW 4: Focused Single-Plugin Workspace (Zero stacked global banners!) */}
      {isPluginDetailView && (
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800/90 pb-3">
          <div className="flex flex-wrap items-center gap-2.5 min-w-0">
            <button
              type="button"
              onClick={goHome}
              className="inline-flex items-center gap-1.5 rounded-xl border border-slate-700/80 bg-[#0f1627] px-3 py-1.5 text-xs font-medium text-slate-200 transition hover:border-cyan-500/50 hover:bg-slate-800/80"
            >
              <ArrowLeft className="h-3.5 w-3.5" />
              返回账号池主页
            </button>
            <span className="hidden text-xs text-slate-500 sm:inline">账号池中心 /</span>
            <div className="flex items-center gap-2 min-w-0">
              <PlatformLogo id={activePool} size="sm" />
              <span className="truncate text-sm font-semibold text-slate-100">
                {SHORT_LABEL[activePool] || activePoolObj?.label || activePool}
              </span>
              <span className="hidden items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[10px] font-medium text-emerald-300 sm:inline-flex">
                <ShieldCheck className="h-3 w-3" />
                官方插件
              </span>
            </div>
          </div>
          <button
            type="button"
            onClick={() => onSelectPool('plugin-store')}
            className="inline-flex items-center gap-1.5 rounded-xl border border-slate-700/80 bg-[#0f1627] px-3 py-1.5 text-xs text-slate-300 transition hover:border-cyan-500/50 hover:text-cyan-100"
          >
            <Store className="h-3.5 w-3.5" />
            管理插件 / 市场
          </button>
        </div>
      )}

      {mountedPoolKeys.map((poolKey) => (
        <div key={poolKey} className={isPluginDetailView && activePool === poolKey ? 'space-y-4' : 'hidden'}>
          <SinglePoolPane
            activePool={poolKey}
            isActive={isActive && isPluginDetailView && activePool === poolKey}
            onSelectPool={onSelectPool}
            onOpenRemoteDesktop={onOpenRemoteDesktop}
            onRefreshOverview={onRefreshOverview}
            refreshTick={refreshTick}
            onReloginRunningChange={handleReloginRunningChange}
            notify={notify}
          />
        </div>
      ))}
    </div>
  );
}

function SinglePoolPane({ activePool, isActive, onSelectPool, onOpenRemoteDesktop, onRefreshOverview, refreshTick = 0, onReloginRunningChange, notify }) {
  const [openingAcct, setOpeningAcct] = useState('');
  const [startingFlowKey, setStartingFlowKey] = useState('');
  const [detail, setDetail] = useState(null);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [search, setSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState('all');
  const [accountSort, setAccountSort] = useState('default');
  const [quotaFilter, setQuotaFilter] = useState('all');
  const [mediaDomainFilter, setMediaDomainFilter] = useState('all');
  const [selectedAccounts, setSelectedAccounts] = useState(new Set());
  const [bulkDeleteOpen, setBulkDeleteOpen] = useState(false);
  const [bulkDeletePurge, setBulkDeletePurge] = useState(false);
  const [bulkDeleting, setBulkDeleting] = useState(false);
  const [testChatBusy, setTestChatBusy] = useState('');
  const [testChatResult, setTestChatResult] = useState(null);
  const [quotaEditing, setQuotaEditing] = useState('');
  const [quotaSaving, setQuotaSaving] = useState(false);
  const [quotaForm, setQuotaForm] = useState({ used: '', total: '', remaining: '', period: 'monthly', reset_at: '', label: '', tier: '' });
  const [busyKey, setBusyKey] = useState('');
  const [probing, setProbing] = useState(false);
  const [probeOutput, setProbeOutput] = useState('');
  const [policyDraft, setPolicyDraft] = useState({});
  const [savingPolicy, setSavingPolicy] = useState(false);
  const [bindSort, setBindSort] = useState('group');
  const [bindClientFilter, setBindClientFilter] = useState('all');
  const [bindFormOpen, setBindFormOpen] = useState(false);
  const [bindForm, setBindForm] = useState({ channel: '', account: '', conv_url: '', isRebind: false });
  const [savingBind, setSavingBind] = useState(false);
  const [expandedRows, setExpandedRows] = useState({});
  const [reloginMode, setReloginMode] = useState(activePool === 'workbuddy' ? 'local_oauth' : 'auto');
  const [syncingGoogle, setSyncingGoogle] = useState(false);
  const [syncingGmails, setSyncingGmails] = useState(false);
  const [reloginJobs, setReloginJobs] = useState([]);
  const [reloginStarting, setReloginStarting] = useState('');
  const reloginPanelRef = useRef(null);
  const reloginHandoffNotifiedRef = useRef('');
  const activePoolReloginJobs = useMemo(
    () => reloginJobs.filter((j) => j && j.pool === activePool),
    [reloginJobs, activePool],
  );
  const reloginJob = activePoolReloginJobs[0] || null;
  const upsertReloginJob = useCallback((jobObj) => {
    if (!jobObj?.job_id) return;
    setReloginJobs((prev) => {
      const idx = prev.findIndex((x) => x.job_id === jobObj.job_id);
      if (idx >= 0) {
        const next = [...prev];
        next[idx] = jobObj;
        return next;
      }
      return [jobObj, ...prev].slice(0, 12);
    });
  }, []);
  const [androidRecoveryOpen, setAndroidRecoveryOpen] = useState(false);
  const [androidStatus, setAndroidStatus] = useState(null);
  const [androidBusy, setAndroidBusy] = useState('');
  const [androidVerifyUrl, setAndroidVerifyUrl] = useState('');
  const [androidTargetAccount, setAndroidTargetAccount] = useState('');
  const [qrDowngradeStatus, setQrDowngradeStatus] = useState(null);
  const [qrDowngradeBusy, setQrDowngradeBusy] = useState('');
  const [remoteDesktopOpen, setRemoteDesktopOpen] = useState(false);
  const [remoteDesktopTarget, setRemoteDesktopTarget] = useState('recovery');
  const EMPTY_ADD_FORM = {
    email: '',
    name: '',
    note: '',
    quickLine: '',
    password: '',
    emailPassword: '',
    cursorPassword: '',
    totpSecret: '',
    recoveryEmail: '',
    recoverySms: '',
    apiKey: '',
    baseUrl: '',
    model: '',
    userLabel: '',
    sessionToken: '',
    socialPlatform: 'tiktok',
    handle: '',
    phone: '',
    deviceTemplate: '',
    proxyPort: '',
    customPackage: '',
    thenLogin: true,
    serverLoginMode: 'auto',
  };
  const [socialPlatformFilter, setSocialPlatformFilter] = useState('all');
  const [socialBusyKey, setSocialBusyKey] = useState('');
  const [socialDiscoverModal, setSocialDiscoverModal] = useState({ open: false, loading: false, importing: false, items: [], selected: [] });
  const [socialCredModal, setSocialCredModal] = useState({ open: false, account: null, email: '', phone: '', handle: '', password: '', totp_secret: '', note: '', saving: false });
  const [addOpen, setAddOpen] = useState(false);
  const [addMode, setAddMode] = useState(activePool === 'workbuddy' ? 'local_oauth' : 'sandbox');
  const [addForm, setAddForm] = useState(EMPTY_ADD_FORM);
  const [parsingQuickLine, setParsingQuickLine] = useState(false);
  const [addingAccount, setAddingAccount] = useState(false);
  const [wbOauthForm, setWbOauthForm] = useState({ email: '', note: '' });
  const [wbOauthStarting, setWbOauthStarting] = useState(false);
  const [wbOauthSession, setWbOauthSession] = useState(null);
  const [wbOauthCopied, setWbOauthCopied] = useState(false);
  const [importForm, setImportForm] = useState({ email: '', infoText: '', note: '' });
  const [importingSession, setImportingSession] = useState(false);
  const [localBridges, setLocalBridges] = useState(null);
  const [probingBridges, setProbingBridges] = useState(false);
  const [selectedChromeProfile, setSelectedChromeProfile] = useState('');
  const [extractingChrome, setExtractingChrome] = useState(false);
  const [localPopupJob, setLocalPopupJob] = useState(null);
  const localPopupImportingRef = useRef('');
  const userPickedTargetRef = useRef(false);
  const [switchTarget, setSwitchTarget] = useState('server'); // 'server' | 'client' | 'thinkbook_dsh'
  const [switchSurface, setSwitchSurface] = useState('both'); // 'both' | 'cli' | 'ide' (antigravity/cursor)
  const [switchRestart, setSwitchRestart] = useState(false);
  const [switchPreferReload, setSwitchPreferReload] = useState(true);
  const [switchExclusive, setSwitchExclusive] = useState(false); // workbuddy 11140 protection when switching client
  const [switchOpenTab, setSwitchOpenTab] = useState(true); // web pool open/refresh Chrome tab
  const [switchingAcct, setSwitchingAcct] = useState('');
  const [switchConfirmModal, setSwitchConfirmModal] = useState(null);
  const [agyQuotaBusy, setAgyQuotaBusy] = useState('');
  const [agyQuotaProgress, setAgyQuotaProgress] = useState(null);
  const agyQuotaAbortRef = useRef(false);
  const [localAgyOauthModal, setLocalAgyOauthModal] = useState(null);
  const [companionGuideOpen, setCompanionGuideOpen] = useState(null);
  const [agyGroupFilter, setAgyGroupFilter] = useState('all');
  const [agyBulkGroupTarget, setAgyBulkGroupTarget] = useState('');
  const [agyRowGroupBusy, setAgyRowGroupBusy] = useState('');
  const lastSelectedAgyIdxRef = useRef(-1);
  const [agyHubModal, setAgyHubModal] = useState(null); // null | 'strategy' | 'wakeup' | 'history' | 'transfer' | 'recycle'
  const [agyIsolatedModal, setAgyIsolatedModal] = useState(null);
  const [agyBusyKey, setAgyBusyKey] = useState('');
  const [agyRecycleItems, setAgyRecycleItems] = useState([]);
  const [agyAutoDraft, setAgyAutoDraft] = useState(null);
  const [agySmartLivePreview, setAgySmartLivePreview] = useState(null);
  const [agyBatchImportText, setAgyBatchImportText] = useState('');
  const [agyBatchImportGroup, setAgyBatchImportGroup] = useState('');
  const [serverTargets, setServerTargets] = useState(null);
  const [clientAppsSnap, setClientAppsSnap] = useState(null);
  const [showModelsCatalog, setShowModelsCatalog] = useState(false);
  const [showSharedModelsDrawer, setShowSharedModelsDrawer] = useState(false);
  const [modelsProbeBusy, setModelsProbeBusy] = useState(false);
  const [modelsProbeResult, setModelsProbeResult] = useState(null);
  const [sharedModelFilter, setSharedModelFilter] = useState('all');
  const [showSwitchAndPolicy, setShowSwitchAndPolicy] = useState(false);
  const [showMcpBindings, setShowMcpBindings] = useState(false);
  const [showGwDetails, setShowGwDetails] = useState(false);
  const [wbModelTierFilter, setWbModelTierFilter] = useState('all');
  const [creditsBusy, setCreditsBusy] = useState('');
  const [checkinBusy, setCheckinBusy] = useState('');
  const [savingCheckinCfg, setSavingCheckinCfg] = useState(false);
  const [checkinCfgDraft, setCheckinCfgDraft] = useState({ enabled: true, hour: 8, minute: 30, active_poke: true });
  const [showCheckinDetails, setShowCheckinDetails] = useState(false);
  const [checkinReport, setCheckinReport] = useState(null);
  const [checkoutModal, setCheckoutModal] = useState({ open: false, account: null, desktopHost: '', busy: false, result: null, error: '' });
  const [releaseModal, setReleaseModal] = useState({ open: false, account: null, infoText: '', busy: false, error: '' });
  const [deleteTarget, setDeleteTarget] = useState(null);
  const [deletePurge, setDeletePurge] = useState(false);
  const [deletingAccount, setDeletingAccount] = useState('');
  const [credDrawer, setCredDrawer] = useState({
    open: false,
    pool: '',
    account: '',
    loading: false,
    data: null,
    error: '',
    revealedPassword: '',
    revealLeftSec: 0,
    revealing: false,
    copiedKey: '',
  });
  const detailCacheRef = { current: POOL_DETAIL_MEM_CACHE };

  const FREE_PLUGIN_POOLS = ['aistudio', 'onemin', 'apinex', 'zemith', 'parallax', 'overchat'];
  const RELOGIN_POOLS = ['chatgpt-web', 'gemini-web', 'deepseek-web', 'google-web', 'google-media', 'antigravity', 'workbuddy', 'chatgpt', 'claude', 'cursor', ...FREE_PLUGIN_POOLS];
  const WEB_POOLS = ['chatgpt-web', 'gemini-web', 'deepseek-web', 'google-web', 'google-media'];
  const ABNORMAL_STATUSES = [
    'invalid', 'logged_out', 'cf_wall', 'ticket', 'auth_401', 'auth_403', 'auth_403_illegal', 'restricted_403',
    'pending_desktop_token', 'pending_login', 'awaiting_recaptcha', 'google_qr_verify', 'blocked', 'unlogged', 'missing_token', 'x_skipped_locked',
  ];
  const supportsRelogin = RELOGIN_POOLS.includes(activePool);
  const isWebPool = WEB_POOLS.includes(activePool);
  const supportsAndroidRecovery = supportsRelogin;
  const [cleaningShells, setCleaningShells] = useState(false);
  const [batchHarvestingChrome, setBatchHarvestingChrome] = useState(false);
  const [showMoreWebTools, setShowMoreWebTools] = useState(false);
  const [startingImportSlot, setStartingImportSlot] = useState('');
  const [preemptingJobId, setPreemptingJobId] = useState('');
  const [busySubPlatform, setBusySubPlatform] = useState('');
  const [liveClockSec, setLiveClockSec] = useState(() => Math.floor(Date.now() / 1000));

  useEffect(() => {
    if (!isActive) return undefined;
    const t = setInterval(() => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
      setLiveClockSec(Math.floor(Date.now() / 1000));
    }, 1000);
    return () => clearInterval(t);
  }, [isActive]);
  const [gmailImportModal, setGmailImportModal] = useState({
    open: false,
    slot: '',
    mode: 'creds', // 'sealed' | 'creds'
    includeUnsealedCreds: true,
    email: '',
    password: '',
    totpSecret: '',
    recoveryEmail: '',
    batchText: '',
    search: '',
    filterStatus: 'all', // 'all' | 'not_in_pool' | 'sealed' | 'staged' | 'unsealed' | 'has_creds'
    lastClickedEmail: '',
    pasteMatchOpen: false,
    pasteMatchText: '',
    directoryLoading: false,
    directoryGmails: [],
    selectedEmails: [],
    socialPlatform: 'youtube',
    socialDeviceTemplate: '',
    socialLaunchAfterImport: false,
  });
  const [poolToolJobs, setPoolToolJobs] = useState([]); // Array<{ kind: 'import' | 'seal', targetPool, targetLabel, accounts, emails, pollUrl, cancelUrl, job }>
  const poolToolPanelRef = useRef(null);
  const poolToolHandoffNotifiedRef = useRef('');
  const poolToolJobsRef = useRef(poolToolJobs);
  poolToolJobsRef.current = poolToolJobs;
  const activePoolToolJobs = useMemo(
    () => poolToolJobs.filter((x) => x && x.job && (x.kind === 'seal' || !x.targetPool || x.targetPool === activePool)),
    [poolToolJobs, activePool],
  );
  const upsertPoolToolJob = useCallback((entry) => {
    const jid = entry?.job?.job_id;
    if (!jid) return;
    setPoolToolJobs((prev) => {
      const idx = prev.findIndex((x) => x?.job?.job_id === jid);
      if (idx >= 0) {
        const next = [...prev];
        next[idx] = { ...prev[idx], ...entry, job: entry.job };
        return next;
      }
      return [entry, ...prev].slice(0, 12);
    });
  }, []);

  async function cleanupPoolShellsAndSync(targetPool = activePool) {
    setCleaningShells(true);
    try {
      const res = await apiFetch(`/api/pools/${encodeURIComponent(targetPool)}/cleanup-shells`, {
        method: 'POST',
        body: '{}',
      });
      const cleaned = Number(res?.cleanup?.cleaned_count ?? 0);
      const synced = Number(res?.sync?.cloned_profiles ?? 0);
      notify(
        `[${targetPool}] 已清理匿名空壳 ${cleaned} 个，同步复用 Gmail 固化会话 ${synced} 个`,
        'success'
      );
      await loadPool(targetPool);
      onRefreshOverview();
    } catch (e) {
      notify(`清理空壳与同步失败: ${e.message}`, 'error');
    } finally {
      setCleaningShells(false);
    }
  }

  async function openGmailImportModal({ slot = '', email = '', mode = '' } = {}) {
    setGmailImportModal((prev) => ({
      ...prev,
      open: true,
      slot: slot || '',
      mode: mode || (email ? 'creds' : 'sealed'),
      email: email || '',
      password: '',
      totpSecret: '',
      recoveryEmail: '',
      batchText: '',
      search: '',
      filterStatus: 'sealed',
      lastClickedEmail: '',
      pasteMatchOpen: false,
      pasteMatchText: '',
      directoryLoading: true,
      selectedEmails: email ? [email] : [],
      socialPlatform: (socialPlatformFilter && socialPlatformFilter !== 'all' && socialPlatformFilter !== 'hot_warm')
        ? socialPlatformFilter
        : (prev.socialPlatform || 'youtube'),
      socialDeviceTemplate: prev.socialDeviceTemplate || '',
      socialLaunchAfterImport: false,
    }));
    try {
      const dir = await apiFetch('/api/emails?scope=all');
      const gmails = (dir?.emails || []).filter((r) => r && r.provider === 'gmail');
      setGmailImportModal((prev) => ({
        ...prev,
        directoryLoading: false,
        directoryGmails: gmails,
      }));
    } catch {
      setGmailImportModal((prev) => ({ ...prev, directoryLoading: false }));
    }
  }

  function canonicalEmailClient(raw) {
    const s = String(raw || '').trim().toLowerCase();
    const at = s.indexOf('@');
    if (at <= 0) return s;
    let local = s.slice(0, at);
    let domain = s.slice(at + 1);
    if (domain === 'googlemail.com') domain = 'gmail.com';
    if (domain === 'gmail.com') {
      const plus = local.indexOf('+');
      if (plus >= 0) local = local.slice(0, plus);
      local = local.replace(/\./g, '');
    }
    return `${local}@${domain}`;
  }

  function parseBatchGmailLines(rawText) {
    const rows = [];
    const seen = new Set();
    for (const raw of String(rawText || '').split(/\r?\n/)) {
      const ln = raw.trim();
      if (!ln || ln.startsWith('#')) continue;
      let parts;
      if (ln.includes('----')) {
        parts = ln.split('----').map((s) => s.trim());
      } else if (/[\t,|]/.test(ln)) {
        parts = ln.split(/[\t,|]+/).map((s) => s.trim());
      } else if (!ln.includes('://') && ln.includes(':') && ln.split(':')[0].includes('@')) {
        parts = ln.split(':').map((s) => s.trim());
      } else {
        parts = ln.split(/\s+/).map((s) => s.trim());
      }
      const email = (parts[0] || '').trim();
      if (!email.includes('@')) continue;
      const key = email.toLowerCase();
      if (seen.has(key)) continue;
      seen.add(key);
      rows.push({
        email,
        password: parts[1] || '',
        totp_secret: (parts[2] || '').replace(/\s+/g, ''),
        recovery_email: parts[3] || '',
      });
    }
    return rows;
  }

  async function startImportSealedGmails(acctsList = null, emailsList = null, extraOpts = {}) {
    const targetPool = extraOpts.pool || activePool;
    const slotKey = Array.isArray(acctsList) && acctsList.length === 1 ? acctsList[0] : '__all__';
    setStartingImportSlot(slotKey);
    try {
      const res = await apiFetch(`/api/pools/${encodeURIComponent(targetPool)}/import-sealed-gmails`, {
        method: 'POST',
        body: JSON.stringify({
          only_sealed: extraOpts.only_sealed !== undefined ? Boolean(extraOpts.only_sealed) : true,
          include_staged: extraOpts.include_staged !== undefined ? Boolean(extraOpts.include_staged) : !(extraOpts.only_sealed !== undefined ? Boolean(extraOpts.only_sealed) : true),
          auto_login_gmail: extraOpts.auto_login_gmail !== undefined ? Boolean(extraOpts.auto_login_gmail) : true,
          verify_online: extraOpts.verify_online !== undefined ? Boolean(extraOpts.verify_online) : true,
          interactive_handoff: extraOpts.interactive_handoff !== undefined ? Boolean(extraOpts.interactive_handoff) : true,
          ...(extraOpts.force_relogin !== undefined ? { force_relogin: Boolean(extraOpts.force_relogin) } : {}),
          ...(extraOpts.include_banned !== undefined ? { include_banned: Boolean(extraOpts.include_banned) } : {}),
          ...(extraOpts.sub_platform ? { sub_platform: String(extraOpts.sub_platform) } : {}),
          ...(extraOpts.handoff_timeout_sec ? { handoff_timeout_sec: Number(extraOpts.handoff_timeout_sec) } : {}),
          async_job: true,
          ...(Array.isArray(acctsList) && acctsList.length ? { accounts: acctsList } : {}),
          ...(Array.isArray(emailsList) && emailsList.length ? { emails: emailsList } : {}),
          ...(extraOpts.password ? { password: extraOpts.password } : {}),
          ...(extraOpts.totp_secret ? { totp_secret: extraOpts.totp_secret } : {}),
          ...(extraOpts.recovery_email ? { recovery_email: extraOpts.recovery_email } : {}),
          ...(Array.isArray(extraOpts.gmail_accounts) && extraOpts.gmail_accounts.length ? { gmail_accounts: extraOpts.gmail_accounts } : {}),
          ...(extraOpts.credentials_by_email ? { credentials_by_email: extraOpts.credentials_by_email } : {}),
        }),
      });
      if (res?.job?.job_id) {
        const lbl = Array.isArray(acctsList) && acctsList.length === 1
          ? (Array.isArray(emailsList) && emailsList.length === 1 ? `${acctsList[0]} (${emailsList[0]})` : acctsList[0])
          : Array.isArray(emailsList) && emailsList.length === 1
          ? emailsList[0]
          : '全量固化邮箱';
        upsertPoolToolJob({
          kind: 'import',
          targetPool,
          targetLabel: lbl,
          accounts: Array.isArray(acctsList) ? acctsList : [],
          emails: Array.isArray(emailsList) ? emailsList : [],
          retryOpts: {
            pool: targetPool,
            ...(extraOpts.only_sealed !== undefined ? { only_sealed: Boolean(extraOpts.only_sealed) } : {}),
            ...(extraOpts.include_staged !== undefined ? { include_staged: Boolean(extraOpts.include_staged) } : {}),
            ...(extraOpts.auto_login_gmail !== undefined ? { auto_login_gmail: Boolean(extraOpts.auto_login_gmail) } : {}),
            ...(extraOpts.verify_online !== undefined ? { verify_online: Boolean(extraOpts.verify_online) } : {}),
            ...(extraOpts.interactive_handoff !== undefined ? { interactive_handoff: Boolean(extraOpts.interactive_handoff) } : {}),
            ...(extraOpts.include_banned !== undefined ? { include_banned: Boolean(extraOpts.include_banned) } : {}),
            ...(extraOpts.sub_platform ? { sub_platform: String(extraOpts.sub_platform) } : {}),
          },
          pollUrl: `/api/pools/${encodeURIComponent(targetPool)}/import-sealed-gmails/${encodeURIComponent(res.job.job_id)}`,
          cancelUrl: `/api/pools/${encodeURIComponent(targetPool)}/import-sealed-gmails/${encodeURIComponent(res.job.job_id)}/cancel`,
          job: res.job,
        });
        notify(
          acctsList?.length === 1
            ? `[${targetPool}] 已并行启动 ${acctsList[0]} 固化激活（如遇人机/验证将自动弹出操作画面）`
            : `[${targetPool}] 已启动导入固化 Gmail 并登录验证（见下方并发任务日志）`,
          'info'
        );
      } else {
        await loadPool(targetPool);
        onRefreshOverview();
      }
    } catch (e) {
      notify(`导入固化 Gmail 失败: ${e.message}`, 'error');
    } finally {
      setStartingImportSlot('');
    }
  }

  async function cancelPoolToolJob(item) {
    const jid = item?.job?.job_id;
    const cUrl = item?.cancelUrl;
    if (!jid || !cUrl) return;
    try {
      const res = await apiFetch(cUrl, { method: 'POST', body: '{}' });
      if (res?.job) {
        upsertPoolToolJob({ ...item, job: res.job });
      }
    } catch {}
  }

  async function dismissTimeoutAlert(alertKey = '', dismissAll = false) {
    try {
      await apiFetch(`/api/pools/${encodeURIComponent(activePool)}/alerts/dismiss`, {
        method: 'POST',
        body: JSON.stringify({ alert_key: alertKey, dismiss_all: dismissAll }),
      });
      await loadPool(activePool, { silent: true });
    } catch (e) {
      notify(`清理超时提醒失败: ${e.message}`, 'error');
    }
  }

  async function extendLiveConfirmation(lv) {
    try {
      if (lv.source === 'login_flow' && lv.id) {
        await apiFetch(`/api/pools/remote-desktop/login-flows/${encodeURIComponent(lv.id)}/action`, {
          method: 'POST',
          body: JSON.stringify({ kind: 'touch' }),
        });
        notify('已重置远程桌面确认倒计时', 'success');
      } else if (lv.source === 'import_job' && lv.id) {
        await apiFetch(`/api/pools/${encodeURIComponent(activePool)}/import-sealed-gmails/${encodeURIComponent(lv.id)}/handoff-action`, {
          method: 'POST',
          body: JSON.stringify({ kind: 'extend_timeout', extend_sec: 300 }),
        });
        notify('已延长人工确认倒计时 +5 分钟', 'success');
      } else if (lv.source === 'platform_onboard' && lv.id) {
        await apiFetch(`/api/emails/gmail/onboard-platforms/${encodeURIComponent(lv.id)}/handoff-action`, {
          method: 'POST',
          body: JSON.stringify({ kind: 'extend_timeout', extend_sec: 300 }),
        });
        notify('已延长全平台入池确认倒计时 +5 分钟', 'success');
      }
      await loadPool(activePool, { silent: true });
    } catch (e) {
      notify(`延长倒计时失败: ${e.message}`, 'error');
    }
  }

  function jumpToLiveConfirmation(lv) {
    if (lv.source === 'import_job') {
      const el = document.getElementById(`pool-tool-job-${lv.id}`) || poolToolPanelRef.current;
      if (el) {
        el.scrollIntoView({ behavior: 'smooth', block: 'center' });
        return;
      }
    }
    if (lv.source === 'relogin_job') {
      const el = document.getElementById(`relogin-job-${lv.id}`) || reloginPanelRef.current;
      if (el) {
        el.scrollIntoView({ behavior: 'smooth', block: 'center' });
        return;
      }
    }
    if (onOpenRemoteDesktop) {
      onOpenRemoteDesktop({
        target: lv.target || 'recovery',
        pool: activePool,
        account: lv.account || lv.email,
        email: lv.email,
        platform: lv.sub_platform || activePool,
      });
    } else {
      setRemoteDesktopTarget(lv.target || 'recovery');
      setRemoteDesktopOpen(true);
    }
  }

  async function resumeAlertAccount(item) {
    const acct = String(item?.account || '').trim();
    const em = String(item?.email || '').trim();
    const subP = String(item?.sub_platform || '').trim();
    if (item?.alert_key) {
      apiFetch(`/api/pools/${encodeURIComponent(activePool)}/alerts/dismiss`, {
        method: 'POST',
        body: JSON.stringify({ alert_key: item.alert_key }),
      }).catch(() => {});
    }
    if (activePool === 'google-media' && (subP === 'colab' || subP === 'kaggle')) {
      if (acct) {
        await startAutoLoginFlow(acct, em, subP);
        return;
      }
      await startImportSealedGmails(null, em ? [em] : null, {
        pool: 'google-media',
        sub_platform: subP,
        only_sealed: false,
        force_relogin: true,
        interactive_handoff: true,
      });
      return;
    }
    if (activePool === 'antigravity' && acct) {
      await startAutoLoginFlow(acct, em, 'antigravity');
      return;
    }
    await startImportSealedGmails(acct ? [acct] : null, em ? [em] : null, {
      pool: activePool,
      only_sealed: false,
      include_staged: true,
      auto_login_gmail: false,
      verify_online: true,
      force_relogin: true,
      interactive_handoff: true,
    });
  }

  async function resumeAllProblemAccounts(list) {
    const rows = Array.isArray(list) ? list : [];
    const ems = [...new Set(rows.map((r) => String(r.email || '').trim()).filter((e) => e.includes('@')))];
    const accts = [...new Set(rows.filter((r) => !r.email && r.account).map((r) => r.account))];
    if (ems.length === 0 && accts.length === 0) return;
    await startImportSealedGmails(accts.length ? accts : null, ems.length ? ems : null, {
      pool: activePool,
      only_sealed: false,
      include_staged: true,
      auto_login_gmail: false,
      verify_online: true,
      force_relogin: true,
      interactive_handoff: true,
    });
  }

  async function runBatchGoogleMediaSubLogin(subPlat, acctsList, emailsList) {
    setBusySubPlatform(subPlat);
    try {
      await startImportSealedGmails(
        Array.isArray(acctsList) && acctsList.length ? acctsList : null,
        Array.isArray(emailsList) && emailsList.length ? emailsList : null,
        {
          pool: 'google-media',
          sub_platform: subPlat,
          only_sealed: false,
          include_staged: true,
          auto_login_gmail: false,
          verify_online: true,
          force_relogin: true,
          interactive_handoff: true,
        },
      );
    } finally {
      setBusySubPlatform('');
    }
  }

  async function setProviderBanForPool(poolName, { email = '', account = '', banned = true, reason = '' } = {}) {
    const targetPool = poolName || activePool;
    try {
      const res = await apiFetch(`/api/pools/${encodeURIComponent(targetPool)}/provider-ban`, {
        method: 'POST',
        body: JSON.stringify({ email, account, banned, reason }),
      });
      if (res?.ok) {
        const lbl = res.email || email || res.slot || account || '-';
        notify(
          banned
            ? `🚫 已将 ${lbl} 标记为被 ${targetPool} 模型服务商禁止`
            : `✅ 已解除 ${lbl} 在 ${targetPool} 的服务商禁止标记`,
          banned ? 'warning' : 'success'
        );
        const canonKey = canonicalEmailClient(res.email || email || '');
        if (canonKey) {
          setGmailImportModal((prev) => ({
            ...prev,
            directoryGmails: (prev.directoryGmails || []).map((g) => {
              const gCanon = g?.canonical_email || canonicalEmailClient(g?.display_email || '');
              if (gCanon !== canonKey) return g;
              const nextBans = { ...(g.provider_bans || {}) };
              if (banned) {
                nextBans[targetPool] = { banned: true, reason: res.reason || reason || `被 ${targetPool} 模型服务商禁止`, slot: res.slot || account || '' };
              } else {
                delete nextBans[targetPool];
              }
              return { ...g, provider_bans: nextBans };
            }),
            selectedEmails: banned
              ? (prev.selectedEmails || []).filter((em) => em !== canonKey)
              : prev.selectedEmails,
          }));
          setPoolToolJobs((prev) =>
            prev.map((it) => {
              if ((it.targetPool || activePool) !== targetPool || !it.job) return it;
              const patchRows = (rows) =>
                Array.isArray(rows)
                  ? rows.map((r) => {
                      const rc = canonicalEmailClient(r?.email || '');
                      if (rc !== canonKey && (!res.slot || r?.slot !== res.slot)) return r;
                      return {
                        ...r,
                        provider_banned: Boolean(banned),
                        state: banned ? 'provider_banned' : (r.state === 'provider_banned' ? 'unbanned' : r.state),
                        detail: banned ? `已被 ${targetPool} 模型服务商禁止` : '已解除服务商禁止，可重新尝试登录',
                      };
                    })
                  : rows;
              return {
                ...it,
                job: {
                  ...it.job,
                  failed_items: patchRows(it.job.failed_items),
                  result: it.job.result ? { ...it.job.result, results: patchRows(it.job.result.results) } : it.job.result,
                },
              };
            })
          );
        }
        await loadPool(targetPool);
        onRefreshOverview();
      }
      return res;
    } catch (e) {
      notify(`${banned ? '标记服务商禁止' : '解除禁止'}失败: ${e.message}`, 'error');
      return null;
    }
  }

  async function preemptRecoveryHandoffJob(jobId, mode = 'preempt') {
    if (!jobId) return;
    setPreemptingJobId(jobId);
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
    } catch (e) {
      notify(`插队失败: ${e.message}`, 'error');
    } finally {
      setPreemptingJobId('');
    }
  }

  async function batchHarvestChromeForPool() {
    const targetPool = activePool;
    setBatchHarvestingChrome(true);
    try {
      const res = await batchExtractAllGoogleSmart({
        includeAppCookies: true,
        verifyOnline: false,
        propagatePools: true,
        cleanShells: true,
        asyncJob: true,
      });
      if (res?.job?.job_id) {
        upsertPoolToolJob({
          kind: 'seal',
          targetPool,
          targetLabel: 'ThinkBook Chrome 采集',
          accounts: [],
          emails: [],
          pollUrl: `/api/emails/gmail/seal-job/${encodeURIComponent(res.job.job_id)}`,
          cancelUrl: `/api/emails/gmail/seal-job/${encodeURIComponent(res.job.job_id)}/cancel`,
          job: res.job,
        });
        notify(`已启动 ThinkBook Chrome 批量采集固化 (${res?.via || 'auto'})，见下方实时日志`, 'info');
        return;
      }
      const impCnt = Number(res?.imported_count ?? (res?.imported || []).length ?? 0);
      const cleaned = Number(res?.shell_cleanup?.cleaned_count ?? 0);
      notify(
        `✅ ThinkBook Chrome 批量固化完成 (${res?.via || 'auto'})：固化 ${impCnt} 个账号并同步至 4 个 Web 池，清理空壳 ${cleaned} 个`,
        'success'
      );
      setBatchHarvestingChrome(false);
      await loadPool(targetPool);
      onRefreshOverview();
    } catch (e) {
      setBatchHarvestingChrome(false);
      notify(`ThinkBook Chrome 批量固化失败: ${e.message}`, 'error');
    }
  }

  async function syncGoogleFromGemini() {
    setSyncingGoogle(true);
    try {
      const res = await apiFetch('/api/pools/google-web/sync-from-gemini', { method: 'POST', body: JSON.stringify({ overwrite: false }) });
      notify(`已同步 Gemini Web 账号: 新增 ${res.added || 0}, 克隆 Profile ${res.cloned_profiles || 0}`, 'success');
      await loadPool('google-web');
      onRefreshOverview();
    } catch (e) {
      notify(`同步 Google 账号失败: ${e.message}`, 'error');
    } finally {
      setSyncingGoogle(false);
    }
  }

  async function syncPoolFromGmails(targetPool = activePool) {
    setSyncingGmails(true);
    try {
      const res = await apiFetch(`/api/pools/${encodeURIComponent(targetPool)}/sync-from-emails`, {
        method: 'POST',
        body: JSON.stringify({ clone_profiles: targetPool !== 'deepseek-web' }),
      });
      const extra = targetPool === 'deepseek-web'
        ? '（DeepSeek 已停用 Google 登录，同步槽位将走邮箱验证码 / 密码自动登录）'
        : `，复用 Google SSO 会话 ${res.cloned_profiles || 0}`;
      notify(
        `[${targetPool}] 邮箱目录 Gmail 同步完成: 共识别 ${res.total_gmails || 0} 个 Gmail，新增槽位 ${res.added || 0}，已有 ${res.existing || 0}${extra}`,
        'success'
      );
      await loadPool(targetPool);
      onRefreshOverview();
    } catch (e) {
      notify(`同步 Gmail 到 ${targetPool} 失败: ${e.message}`, 'error');
    } finally {
      setSyncingGmails(false);
    }
  }

  async function loadAndroidStatus(silent = false) {
    if (!silent) setAndroidBusy('status');
    try {
      const [res, qrRes] = await Promise.all([
        apiFetch('/api/pools/android-recovery/status'),
        apiFetch('/api/pools/qr-downgrade/status').catch(() => null),
      ]);
      setAndroidStatus(res);
      if (qrRes) setQrDowngradeStatus(qrRes);
      return res;
    } catch (e) {
      if (!silent) notify(`读取服务器恢复环境状态失败: ${e.message}`, 'error');
      return null;
    } finally {
      if (!silent) setAndroidBusy('');
    }
  }

  async function launchQrDowngradeBrowser(openHerosms = true) {
    setQrDowngradeBusy(openHerosms ? 'launch_both' : 'launch_shell');
    try {
      const res = await apiFetch('/api/pools/qr-downgrade/launch', {
        method: 'POST',
        body: JSON.stringify({
          pool: activePool,
          account: androidTargetAccount || reloginJob?.account || '',
          target_url: androidVerifyUrl.trim(),
          open_herosms: openHerosms,
          open_automa: true,
          proxy_port: 7890,
        }),
      });
      if (res?.status) setQrDowngradeStatus(res.status);
      setRemoteDesktopTarget(res?.display === ':0' ? 'display0' : 'recovery');
      setRemoteDesktopOpen(true);
      notify(
        `已拉起 Chromium（已加载 google-qr-sms-helper + Automa，PID=${res.pid}，显示 ${res.display || ':98'}），下方已打开实时交互桌面`,
        'success'
      );
    } catch (e) {
      notify(`启动 QR 降级浏览器失败: ${e.message}`, 'error');
    } finally {
      setQrDowngradeBusy('');
    }
  }

  async function launchAndroidEmulator() {
    setAndroidBusy('launch');
    try {
      const res = await apiFetch('/api/pools/android-recovery/launch', {
        method: 'POST',
        body: JSON.stringify({ proxy_port: 7890 }),
      });
      if (res?.status) setAndroidStatus(res.status);
      setRemoteDesktopTarget('emulator');
      setRemoteDesktopOpen(true);
      notify(
        res?.started_new
          ? '已启动极简手机 (Redroid 13)，下方已切换至实时手机画面'
          : '极简手机已就绪并挂载 Clash 代理 (127.0.0.1:7890)',
        'success'
      );
    } catch (e) {
      notify(`启动极简手机失败: ${e.message}`, 'error');
    } finally {
      setAndroidBusy('');
    }
  }

  async function stopAndroidEmulator() {
    setAndroidBusy('stop');
    try {
      const res = await apiFetch('/api/pools/android-recovery/stop', {
        method: 'POST',
        body: JSON.stringify({ proxy_port: 7890 }),
      });
      if (res?.status) setAndroidStatus(res.status);
      notify('已停机极简手机容器，释放内存至 0 MB（数据已保留）', 'info');
    } catch (e) {
      notify(`停机极简手机失败: ${e.message}`, 'error');
    } finally {
      setAndroidBusy('');
    }
  }

  async function importSessionToAndroidChrome(acctOverride = '', emailOverride = '', poolOverride = '', targetUrlOverride = '') {
    const rawAcct = String(acctOverride || androidTargetAccount || reloginJob?.account || '').trim();
    const rawEmail = String(emailOverride || '').trim();
    const usePool = String(poolOverride || activePool || '').trim();
    if (!rawAcct && !rawEmail) {
      notify('请先选择或填写目标账号名 / 邮箱 (如 acct1 或 xxx@gmail.com)', 'warning');
      return;
    }
    setAndroidBusy(`import:${usePool}:${rawAcct || rawEmail}`);
    try {
      const res = await apiFetch('/api/pools/android-recovery/import-session', {
        method: 'POST',
        body: JSON.stringify({
          pool: usePool,
          account: rawAcct.includes('@') ? '' : rawAcct,
          email: rawEmail || (rawAcct.includes('@') ? rawAcct : ''),
          target_url: String(targetUrlOverride || androidVerifyUrl || '').trim(),
        }),
      });
      if (res?.status) setAndroidStatus(res.status);
      setRemoteDesktopTarget('emulator');
      setRemoteDesktopOpen(true);
      const srcTag = res?.from_live_cdp ? '实时采集+' : '';
      const lsTag = res?.origin_count > 0 ? ` + ${res.origin_count} 域存储` : '';
      notify(
        `已将 ${res?.email || rawAcct || rawEmail} 登录态（${srcTag}${res?.cookie_count || 0} 条 Cookie${lsTag} · 代理 :${res?.proxy_port || 7890}）同步并固化至手机模拟器`,
        'success'
      );
    } catch (e) {
      notify(`同步固化到手机 Chrome 失败: ${e.message}`, 'error');
    } finally {
      setAndroidBusy('');
    }
  }

  async function restoreMobileSessionFromPool(key) {
    if (!key) return;
    setAndroidBusy(`restore:${key}`);
    try {
      const res = await apiFetch('/api/pools/android-recovery/restore-session', {
        method: 'POST',
        body: JSON.stringify({ key }),
      });
      if (res?.status) setAndroidStatus(res.status);
      setRemoteDesktopTarget('emulator');
      setRemoteDesktopOpen(true);
      notify(`已恢复固化账号 ${res?.email || res?.account || key}（:${res?.proxy_port || 7890}）`, 'success');
    } catch (e) {
      notify(`恢复固化账号失败: ${e.message}`, 'error');
    } finally {
      setAndroidBusy('');
    }
  }

  async function captureMobileSessionFromPool() {
    setAndroidBusy('capture');
    try {
      const res = await apiFetch('/api/pools/android-recovery/capture-session', {
        method: 'POST',
        body: JSON.stringify({ pool: activePool, account: androidTargetAccount || reloginJob?.account || '' }),
      });
      if (res?.status) setAndroidStatus(res.status);
      notify(`已固化手机当前登录态：${res?.email || res?.account || res?.key}（${res?.cookie_count || 0} 条 Cookie）`, 'success');
    } catch (e) {
      notify(`固化手机当前登录态失败: ${e.message}`, 'error');
    } finally {
      setAndroidBusy('');
    }
  }

  async function openVerifyInEmulator(launchNumberify = false) {
    if (!androidVerifyUrl.trim()) {
      notify('请先输入 Google 验证链接（例如 g.co/verify/GMNETSjz）', 'warning');
      return;
    }
    setAndroidBusy(launchNumberify ? 'open_both' : 'open_verify');
    try {
      const res = await apiFetch('/api/pools/android-recovery/open-verify', {
        method: 'POST',
        body: JSON.stringify({
          verify_url: androidVerifyUrl.trim(),
          pool: activePool,
          account: androidTargetAccount || reloginJob?.account || '',
          proxy_port: 7890,
          launch_numberify: launchNumberify,
        }),
      });
      if (res?.status) setAndroidStatus(res.status);
      setRemoteDesktopTarget('emulator');
      setRemoteDesktopOpen(true);
      notify(`已在服务器模拟器打开验证链接: ${res.verify_url}`, 'success');
    } catch (e) {
      notify(`打开验证链接失败: ${e.message}`, 'error');
    } finally {
      setAndroidBusy('');
    }
  }

  async function launchAndroidApp(appName) {
    setAndroidBusy(`app:${appName}`);
    try {
      const acct = (androidTargetAccount || reloginJob?.account || '').trim();
      const res = await apiFetch('/api/pools/android-recovery/launch-app', {
        method: 'POST',
        body: JSON.stringify({
          app: appName,
          pool: activePool,
          account: acct.includes('@') ? '' : acct,
          email: acct.includes('@') ? acct : '',
        }),
      });
      if (res?.status) setAndroidStatus(res.status);
      setRemoteDesktopTarget('emulator');
      setRemoteDesktopOpen(true);
      notify(`已在容器手机打开 ${appName === 'add_google_account' ? 'Google 系统账号登录' : 'Gmail App'} (:${res?.proxy_port || 7890})`, 'success');
    } catch (e) {
      notify(`打开手机应用失败: ${e.message}`, 'error');
    } finally {
      setAndroidBusy('');
    }
  }

  async function openNumberifyInEmulator() {
    setAndroidBusy('numberify');
    try {
      const res = await apiFetch('/api/pools/android-recovery/open-numberify', {
        method: 'POST',
        body: JSON.stringify({ proxy_port: 7890 }),
      });
      if (res?.status) setAndroidStatus(res.status);
      setRemoteDesktopTarget('emulator');
      setRemoteDesktopOpen(true);
      notify('已在服务器模拟器启动 Numberify (com.numberify)', 'success');
    } catch (e) {
      notify(`启动 Numberify 失败: ${e.message}`, 'error');
    } finally {
      setAndroidBusy('');
    }
  }

  async function autoStepAndroidRecovery() {
    setAndroidBusy('auto_step');
    try {
      const res = await apiFetch('/api/pools/android-recovery/auto-step', {
        method: 'POST',
        body: JSON.stringify({
          verify_url: androidVerifyUrl.trim(),
          pool: activePool,
          account: androidTargetAccount || reloginJob?.account || '',
          proxy_port: 7890,
          open_numberify: true,
        }),
      });
      if (res?.status) setAndroidStatus(res.status);
      setRemoteDesktopTarget('emulator');
      setRemoteDesktopOpen(true);
      const tapped = (res?.steps || []).filter((s) => String(s.step).startsWith('auto_tap_')).map((s) => s.label).filter(Boolean);
      const phoneTxt = (res?.detected_phones || []).length ? ` · 识别号码: ${res.detected_phones.join(', ')}` : '';
      notify(
        `✅ 模拟器自动化完成（Clash 已挂 · Numberify ${res?.status?.numberify_installed ? '已装' : '待装'}${tapped.length ? ` · 自动点击: ${tapped.join('→')}` : ''}${phoneTxt}）`,
        'success'
      );
    } catch (e) {
      notify(`一键自动化失败: ${e.message}`, 'error');
    } finally {
      setAndroidBusy('');
    }
  }

  function openAndroidRecoveryPanel(verifyUrl = '', account = '') {
    if (verifyUrl) setAndroidVerifyUrl(verifyUrl);
    if (account) setAndroidTargetAccount(account);
    setAndroidRecoveryOpen(true);
    loadAndroidStatus(true);
  }

  function closeCredDrawer() {
    setCredDrawer({
      open: false,
      pool: '',
      account: '',
      loading: false,
      data: null,
      error: '',
      revealedPassword: '',
      revealLeftSec: 0,
      revealing: false,
      copiedKey: '',
    });
  }

  async function fetchCredentials(poolName, acctName, keepPassword = false) {
    try {
      const d = await apiFetch(`/api/pools/${encodeURIComponent(poolName)}/account/${encodeURIComponent(acctName)}/credentials`);
      setCredDrawer((prev) => {
        if (!prev.open || prev.pool !== poolName || prev.account !== acctName) return prev;
        return {
          ...prev,
          loading: false,
          data: d,
          error: '',
          ...(keepPassword ? {} : { revealedPassword: '', revealLeftSec: 0 }),
        };
      });
    } catch (err) {
      setCredDrawer((prev) => ({
        ...prev,
        loading: false,
        error: err.message || '加载凭证失败',
      }));
    }
  }

  async function openCredDrawer(acctName) {
    setCredDrawer({
      open: true,
      pool: activePool,
      account: acctName,
      loading: true,
      data: null,
      error: '',
      revealedPassword: '',
      revealLeftSec: 0,
      revealing: false,
      copiedKey: '',
    });
    await fetchCredentials(activePool, acctName, false);
  }

  async function revealPassword() {
    if (!credDrawer.open || !credDrawer.pool || !credDrawer.account) return;
    setCredDrawer((p) => ({ ...p, revealing: true }));
    try {
      const res = await apiFetch(
        `/api/pools/${encodeURIComponent(credDrawer.pool)}/account/${encodeURIComponent(credDrawer.account)}/credentials/reveal`,
        { method: 'POST', body: '{}' }
      );
      setCredDrawer((prev) => ({
        ...prev,
        revealing: false,
        revealedPassword: res.password || '',
        revealLeftSec: Number(res.auto_hide_sec || 30),
      }));
    } catch (err) {
      setCredDrawer((prev) => ({ ...prev, revealing: false }));
      notify(`获取明文失败: ${err.message}`, 'error');
    }
  }

  async function copyCredValue(key, value) {
    if (!value) return;
    try {
      await navigator.clipboard.writeText(String(value));
      setCredDrawer((p) => ({ ...p, copiedKey: key }));
      setTimeout(() => {
        setCredDrawer((p) => (p.copiedKey === key ? { ...p, copiedKey: '' } : p));
      }, 1500);
    } catch {
      notify('复制失败，请手动选中复制', 'warning');
    }
  }

  useEffect(() => {
    if (!credDrawer.open || !credDrawer.pool || !credDrawer.account) return undefined;
    let cancelled = false;
    let refreshing = false;
    const timer = setInterval(() => {
      setCredDrawer((prev) => {
        if (!prev.open || cancelled) return prev;
        let nextRevealSec = prev.revealLeftSec;
        let nextPassword = prev.revealedPassword;
        if (nextPassword && nextRevealSec > 0) {
          nextRevealSec -= 1;
          if (nextRevealSec <= 0) {
            nextPassword = '';
            nextRevealSec = 0;
          }
        }
        let nextData = prev.data;
        if (nextData?.totp?.available) {
          const curRem = Number(nextData.totp.remaining_sec || 0);
          if (curRem <= 1) {
            if (!refreshing) {
              refreshing = true;
              fetchCredentials(prev.pool, prev.account, true).finally(() => {
                refreshing = false;
              });
            }
            nextData = {
              ...nextData,
              totp: { ...nextData.totp, remaining_sec: 0 },
            };
          } else {
            nextData = {
              ...nextData,
              totp: { ...nextData.totp, remaining_sec: curRem - 1 },
            };
          }
        }
        return {
          ...prev,
          revealedPassword: nextPassword,
          revealLeftSec: nextRevealSec,
          data: nextData,
        };
      });
    }, 1000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [credDrawer.open, credDrawer.pool, credDrawer.account]);

  async function startWorkbuddyOAuth({ email = '', account = '', note = '', openPopup = true } = {}) {
    // Open popup synchronously inside user click so browser popup blockers don't drop it
    let popup = null;
    if (openPopup) {
      try {
        popup = window.open('about:blank', '_blank');
        if (popup && popup.document) {
          popup.document.write('<title>正在跳转 WorkBuddy 登录页...</title><p style="font-family:sans-serif;padding:24px;color:#334155">正在向服务端申请 WorkBuddy OAuth 授权地址，请稍候...</p>');
        }
      } catch {
        popup = null;
      }
    }
    setWbOauthStarting(true);
    setWbOauthCopied(false);
    try {
      const res = await apiFetch('/api/pools/workbuddy/oauth/start', {
        method: 'POST',
        body: JSON.stringify({
          email: String(email || '').trim(),
          account: String(account || '').trim(),
          note: String(note || '').trim(),
          backup: true,
        }),
      });
      const sess = res?.session || null;
      setWbOauthSession(sess);
      if (sess?.auth_url) {
        if (!openPopup) {
          let copied = false;
          try {
            await navigator.clipboard.writeText(sess.auth_url);
            copied = true;
            setWbOauthCopied(true);
            setTimeout(() => setWbOauthCopied(false), 3000);
          } catch {
            copied = false;
          }
          notify(
            copied
              ? '已生成 WorkBuddy 登录链接并复制到剪贴板，请按 Ctrl+Shift+N 在无痕窗口粘贴打开，避免复用旧账号 Cookie'
              : '已生成 WorkBuddy 登录链接，请点击卡片上的「复制登录链接」并在无痕窗口打开',
            'info'
          );
        } else if (popup && !popup.closed) {
          popup.location.href = sess.auth_url;
          try { popup.focus(); } catch {}
          notify('已新标签打开 WorkBuddy 官方登录页，请在网页完成登录（服务端自动捕获入池）', 'info');
        } else {
          notify('已生成 WorkBuddy 登录链接（浏览器拦截了自动弹窗，请点击页面上的「打开 WorkBuddy 登录页」按钮）', 'warning');
        }
      } else if (popup && !popup.closed) {
        popup.close();
      }
      return sess;
    } catch (err) {
      if (popup && !popup.closed) popup.close();
      notify(`获取 WorkBuddy 登录地址失败: ${err.message}`, 'error');
      return null;
    } finally {
      setWbOauthStarting(false);
    }
  }

  async function dismissWorkbuddyOAuth() {
    const sid = wbOauthSession?.session_id;
    setWbOauthSession(null);
    if (!sid) return;
    try {
      await apiFetch(`/api/pools/workbuddy/oauth/${encodeURIComponent(sid)}/dismiss`, {
        method: 'POST',
        body: '{}',
      });
    } catch {
      // ignore if session already expired from server memory
    }
  }

  function closeAddModal() {
    setAddOpen(false);
    if (wbOauthSession && wbOauthSession.status !== 'waiting') {
      dismissWorkbuddyOAuth();
    }
  }

  async function cancelWorkbuddyOAuth() {
    const sid = wbOauthSession?.session_id;
    setWbOauthSession(null);
    if (!sid) return;
    try {
      await apiFetch(`/api/pools/workbuddy/oauth/${encodeURIComponent(sid)}/cancel`, {
        method: 'POST',
        body: '{}',
      });
      await apiFetch(`/api/pools/workbuddy/oauth/${encodeURIComponent(sid)}/dismiss`, {
        method: 'POST',
        body: '{}',
      }).catch(() => {});
      notify('已取消本次 WorkBuddy 网页跳转登录等待', 'info');
    } catch (err) {
      notify(`取消失败: ${err.message}`, 'warning');
    }
  }

  async function copyWorkbuddyOAuthUrl(url) {
    if (!url) return;
    try {
      await navigator.clipboard.writeText(url);
      setWbOauthCopied(true);
      setTimeout(() => setWbOauthCopied(false), 1800);
    } catch {
      notify('复制链接失败，请手动右键复制跳转按钮链接', 'warning');
    }
  }

  async function parseQuickLineIntoForm() {
    const raw = (addForm.quickLine || '').trim();
    if (!raw) return;
    setParsingQuickLine(true);
    try {
      const res = await apiFetch('/api/pools/parse-account-line', {
        method: 'POST',
        body: JSON.stringify({ line: raw }),
      });
      const p = res?.parsed || {};
      if (!Object.keys(p).length) {
        notify('未识别到标准分隔格式（支持 邮箱----密码----2FA----辅助邮箱 等）', 'warning');
        return;
      }
      setAddForm((prev) => ({
        ...prev,
        email: p.email || prev.email,
        password: p.password || prev.password,
        emailPassword: p.email_password || prev.emailPassword,
        cursorPassword: p.cursor_password || prev.cursorPassword,
        totpSecret: p.totp_secret || prev.totpSecret,
        recoveryEmail: p.recovery_email || prev.recoveryEmail,
        recoverySms: p.recovery_sms || prev.recoverySms,
        apiKey: p.api_key || prev.apiKey,
        baseUrl: p.base_url || prev.baseUrl,
        sessionToken: p.session_token || prev.sessionToken,
        note: p.note || prev.note,
      }));
      notify(`已解析凭证字段：${[p.email && '邮箱', p.password && '密码', p.email_password && '邮箱密码', p.totp_secret && '2FA', p.api_key && 'API Key', p.session_token && 'Token'].filter(Boolean).join(' · ') || '已填入'}`, 'success');
    } catch (err) {
      notify(`解析失败: ${err.message}`, 'error');
    } finally {
      setParsingQuickLine(false);
    }
  }

  async function submitAddAccount(e) {
    e.preventDefault();
    const email = (addForm.email || '').trim();
    const name = (addForm.name || '').trim();
    const quickLine = (addForm.quickLine || '').trim();
    const apiKey = (addForm.apiKey || '').trim();
    const sessionToken = (addForm.sessionToken || '').trim();
    const allowNoEmail = (activePool === 'claude' && Boolean(apiKey || name || addForm.userLabel))
      || (activePool === 'cursor' && Boolean(sessionToken || apiKey || name || quickLine))
      || (FREE_PLUGIN_POOLS.includes(activePool) && Boolean(apiKey || sessionToken || name))
      || (activePool === 'social-mobile' && Boolean(name || addForm.handle || addForm.phone || addForm.socialPlatform))
      || Boolean(quickLine);
    if (!email && !allowNoEmail) {
      notify('请填写账号邮箱（或快贴行 / API Key / Session Token）', 'error');
      return;
    }
    const _isUiToken = (v) => /^agui-[0-9a-f]{16,}$/i.test(String(v || '').trim());
    if ([addForm.password, addForm.emailPassword, addForm.cursorPassword, addForm.totpSecret].some(_isUiToken)) {
      notify('检测到控制台访问令牌 (agui-...) 被浏览器误填进账号密码栏，已拦截保存，请重新输入账号真实密码', 'error');
      return;
    }
    const targetMode = addForm.serverLoginMode || 'auto';
    setAddingAccount(true);
    try {
      const payload = {
        email,
        name,
        note: (addForm.note || '').trim(),
      };
      if (quickLine) payload.quick_line = quickLine;
      if (addForm.password) payload.password = addForm.password;
      if (addForm.emailPassword) payload.email_password = addForm.emailPassword.trim();
      if (addForm.cursorPassword) payload.cursor_password = addForm.cursorPassword;
      if (addForm.totpSecret) payload.totp_secret = addForm.totpSecret.trim();
      if (addForm.recoveryEmail) payload.recovery_email = addForm.recoveryEmail.trim();
      if (addForm.recoverySms) payload.recovery_sms = addForm.recoverySms.trim();
      if (apiKey) payload.api_key = apiKey;
      if (addForm.baseUrl) payload.base_url = addForm.baseUrl.trim();
      if (addForm.model) payload.model = addForm.model.trim();
      if (addForm.userLabel) payload.user = addForm.userLabel.trim();
      if (sessionToken) payload.session_token = sessionToken;
      if (activePool === 'social-mobile') {
        payload.platform = addForm.socialPlatform || 'tiktok';
        if (addForm.handle) payload.handle = addForm.handle.trim();
        if (addForm.phone) payload.phone = addForm.phone.trim();
        if (addForm.deviceTemplate) payload.device_template = addForm.deviceTemplate;
        if (addForm.proxyPort && Number(addForm.proxyPort) > 0) payload.proxy_port = Number(addForm.proxyPort);
        if (addForm.customPackage) payload.custom_package = addForm.customPackage.trim();
      }

      const res = await apiFetch(`/api/pools/${encodeURIComponent(activePool)}/accounts`, {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      const acct = res?.name || res?.account || email || name;
      const warnText = Array.isArray(res?.warnings) && res.warnings.length ? ` · ⚠ ${res.warnings.join('; ')}` : '';
      notify(
        `已添加账号 ${acct}${res?.proxy_port ? ` · 专属端口 :${res.proxy_port}` : ''}${res?.creds_saved ? ' · 凭据已加密入库' : ''}${warnText}`,
        warnText ? 'warning' : 'success',
      );
      setAddOpen(false);
      setAddForm(EMPTY_ADD_FORM);
      if (addForm.thenLogin) {
        if (activePool === 'social-mobile') {
          await openAccountInRemoteDesktop(acct, email);
        } else {
          try {
            const lres = await apiFetch(`/api/pools/${encodeURIComponent(activePool)}/account/${encodeURIComponent(acct)}/login`, {
              method: 'POST', body: JSON.stringify({ mode: targetMode }),
            });
            if (lres?.job) upsertReloginJob(lres.job);
            notify(`已为 ${acct} 启动自动登录/校验 (${targetMode === 'auto' ? '无头自动' : '桌面/CLI 交互'})`, 'info');
          } catch (le) {
            notify(`账号已添加，但启动自动登录失败: ${le.message}`, 'warning');
          }
        }
      }
      await loadPool(activePool);
      onRefreshOverview();
    } catch (err) {
      notify(`添加账号失败: ${err.message}`, 'error');
    } finally {
      setAddingAccount(false);
    }
  }

  async function submitImportSession(e) {
    e.preventDefault();
    const infoText = (importForm.infoText || '').trim();
    if (!infoText) {
      notify(
        activePool === 'workbuddy'
          ? '请粘贴或选择 workbuddy-desktop-ai.info 文件内容'
          : '请先在本机完成登录后上传，或粘贴 storage_state.json / Cookie JSON',
        'error'
      );
      return;
    }
    setImportingSession(true);
    try {
      const targetPool = activePool || 'workbuddy';
      const res = await apiFetch(`/api/pools/${encodeURIComponent(targetPool)}/import-session`, {
        method: 'POST',
        body: JSON.stringify({
          email: (importForm.email || '').trim(),
          info_json: infoText,
          note: (importForm.note || '').trim(),
          backup: true,
        }),
      });
      notify(
        targetPool === 'workbuddy'
          ? `已安全导入 ${res.account}${res.proxy_port ? ` · 专属端口 :${res.proxy_port}` : ''}（请在原浏览器退出防 11140 并发）`
          : (res.output || `已导入 Cookie 会话到 ${targetPool}/${res.account}`),
        'success'
      );
      setImportForm({ email: '', infoText: '', note: '' });
      setAddOpen(false);
      await loadPool(activePool);
      onRefreshOverview();
    } catch (err) {
      notify(`导入会话失败: ${err.message}`, 'error');
    } finally {
      setImportingSession(false);
    }
  }

  async function handleImportInfoFile(e) {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const text = await file.text();
      let autoEmail = importForm.email;
      try {
        const parsed = JSON.parse(text);
        if (!autoEmail && parsed?.account?.nickname && String(parsed.account.nickname).includes('@')) {
          autoEmail = String(parsed.account.nickname);
        }
      } catch {
        // let backend report JSON validation if malformed
      }
      setImportForm((p) => ({ ...p, infoText: text, email: autoEmail }));
    } catch (err) {
      notify(`读取文件失败: ${err.message}`, 'error');
    }
  }

  async function submitDesktopCheckout(e) {
    e.preventDefault();
    if (!checkoutModal.account) return;
    setCheckoutModal((p) => ({ ...p, busy: true, error: '' }));
    const acctName = checkoutModal.account.name;
    const hostLabel = checkoutModal.desktopHost.trim()
      || (switchTarget === 'thinkbook_dsh'
        ? (localBridges?.dsh?.hostname || 'ThinkBook')
        : (clientAppsSnap?.hostname || localBridges?.companion?.hostname || '本机 WorkBuddy AI'));
    try {
      const res = await apiFetch(
        `/api/pools/workbuddy/account/${encodeURIComponent(acctName)}/desktop-checkout`,
        {
          method: 'POST',
          body: JSON.stringify({ desktop_host: hostLabel, direct_apply: true }),
        }
      );
      let finalRes = { ...res, desktop_host: res?.desktop_host || hostLabel };
      if (res?.info_json) {
        const tryDshApply = async () => {
          const dshRes = await apiFetch(
            `/api/pools/workbuddy/account/${encodeURIComponent(acctName)}/switch`,
            {
              method: 'POST',
              body: JSON.stringify({
                target: 'thinkbook_dsh',
                restart: true,
                desktop_exclusive: false,
                desktop_host: hostLabel,
              }),
            }
          );
          return { via: 'thinkbook_dsh', ...(dshRes?.result || dshRes) };
        };
        try {
          let applyRes;
          if (switchTarget === 'thinkbook_dsh' && localBridges?.dsh?.thinkbook_reachable) {
            applyRes = await tryDshApply();
          } else {
            try {
              applyRes = await applyAppSwitchSmart(
                {
                  app: 'workbuddy',
                  pool: 'workbuddy',
                  account: res.account || acctName,
                  email: res.email || checkoutModal.account.email || '',
                  info_json: res.info_json,
                  device_id: res.device_id || '',
                  proxy_port: res.proxy_port || 0,
                  restart: true,
                },
                { focusTab: false }
              );
            } catch (localErr) {
              if (localBridges?.dsh?.thinkbook_reachable) {
                applyRes = await tryDshApply();
              } else {
                throw localErr;
              }
            }
          }
          finalRes = { ...finalRes, auto_applied: true, apply_result: applyRes };
        } catch (compErr) {
          finalRes = { ...finalRes, auto_applied: false, companion_err: compErr.message };
        }
      } else {
        finalRes = { ...finalRes, auto_applied: false, companion_err: '服务端未返回 WorkBuddy 登录凭据包，请更新并重启面板后端' };
      }
      setCheckoutModal((p) => ({ ...p, busy: false, result: finalRes }));
      notify(
        finalRes.auto_applied
          ? `✅ 已自动锁定 ${acctName} 并写入重启本机 WorkBuddy AI（无需手动导出导入）`
          : `⚠️ ${acctName} 已锁定防 11140，但自动写入桌面端未完成: ${finalRes.companion_err || '本机桥接未就绪'}`,
        finalRes.auto_applied ? 'success' : 'warning'
      );
      await Promise.all([refreshSwitchTargets(), loadPool(activePool)]);
      onRefreshOverview();
    } catch (err) {
      setCheckoutModal((p) => ({ ...p, busy: false, error: err.message }));
    }
  }

  async function submitDesktopRelease(e) {
    e.preventDefault();
    if (!releaseModal.account) return;
    setReleaseModal((p) => ({ ...p, busy: true, error: '' }));
    try {
      const payload = { probe: true };
      let autoCaptured = false;
      if ((releaseModal.infoText || '').trim()) {
        payload.info_json = releaseModal.infoText.trim();
      } else {
        try {
          const cap = await callCompanion('/local/workbuddy/capture-release', 'POST', { logout_local: true }, 12000);
          if (cap?.has_session && cap?.info_json) {
            payload.info_json = cap.info_json;
            autoCaptured = true;
          }
        } catch {
          // Companion unavailable; proceed with server-side release
        }
      }
      await apiFetch(
        `/api/pools/workbuddy/account/${encodeURIComponent(releaseModal.account.name)}/desktop-release`,
        { method: 'POST', body: JSON.stringify(payload) }
      );
      notify(
        autoCaptured
          ? `✅ 已自动退出本机 WorkBuddy 并同步最新凭证，${releaseModal.account.name} 已恢复 :8046 共享`
          : `${releaseModal.account.name} 已归还并恢复共享池调度`,
        'success'
      );
      setReleaseModal({ open: false, account: null, infoText: '', busy: false, error: '' });
      await loadPool(activePool);
      onRefreshOverview();
    } catch (err) {
      setReleaseModal((p) => ({ ...p, busy: false, error: err.message }));
    }
  }

  const refreshLocalBridges = useCallback(async (targetPool = activePool) => {
    setProbingBridges(true);
    try {
      const applyProfiles = (b) => {
        setLocalBridges(b);
        const profiles = b?.companion?.chrome_profiles || b?.dsh?.chrome_profiles || [];
        if (b?.extension?.ok && !selectedChromeProfile) {
          setSelectedChromeProfile("__extension__");
        } else if (profiles.length && !selectedChromeProfile) {
          const hit = profiles.find((p) => (p.detected_pools || []).includes(targetPool)) || profiles[0];
          if (hit?.profile) setSelectedChromeProfile(hit.profile);
        }
      };
      const b = await probeAllLocalBridges({
        includeDsh: true,
        onFastReady: (fast) => {
          applyProfiles(fast);
          setProbingBridges(false);
        },
      });
      setLocalBridges(b);
      const profiles = b?.companion?.chrome_profiles || b?.dsh?.chrome_profiles || [];
      if (b?.extension?.ok && !selectedChromeProfile) {
        setSelectedChromeProfile('__extension__');
      } else if (profiles.length && !selectedChromeProfile) {
        const hit = profiles.find((p) => (p.detected_pools || []).includes(targetPool)) || profiles[0];
        if (hit?.profile) setSelectedChromeProfile(hit.profile);
      }
      return b;
    } catch {
      return null;
    } finally {
      setProbingBridges(false);
    }
  }, [activePool, selectedChromeProfile]);

  async function oneClickExtractChromeSession(targetAccount = '', targetEmail = '') {
    const poolName = activePool;
    setExtractingChrome(true);
    try {
      const mode = selectedChromeProfile === '__extension__' ? 'extension' : 'auto';
      const prof = selectedChromeProfile === '__extension__' ? '' : selectedChromeProfile;
      const res = await extractBrowserCookiesSmart(poolName, {
        profile: prof,
        email: (targetEmail || importForm.email || '').trim(),
        note: (importForm.note || (mode === 'extension' ? 'Chrome 扩展实时采集' : `Chrome (${prof || 'auto'})`)).trim(),
        account: targetAccount,
        mode,
      });
      if (res?.via === 'dsh_imported' && res?.imported) {
        notify(res.output || `✅ 已通过 DSH 从 ThinkBook Chrome 导入 ${poolName}/${res.account}`, 'success');
      } else {
        const imp = await apiFetch(`/api/pools/${encodeURIComponent(poolName)}/import-session`, {
          method: 'POST',
          body: JSON.stringify({
            email: (targetEmail || importForm.email || res.email || '').trim(),
            account: targetAccount,
            note: (importForm.note || (res.via === 'extension' ? 'Chrome 扩展直采' : `Chrome (${res.profile || 'local'})`)).trim(),
            info_json: res.storage_state,
            backup: true,
          }),
        });
        notify(
          `✅ ${imp.output || `已导入 ${res.cookies_count} 条 Cookie 到 ${poolName}/${imp.account}`}${res.via ? ` (通道: ${res.via})` : ''}`,
          'success'
        );
      }
      setImportForm({ email: '', infoText: '', note: '' });
      setAddOpen(false);
      await loadPool(poolName);
      onRefreshOverview();
    } catch (err) {
      notify(`一键提取 Chrome 会话失败: ${err.message}`, 'error');
    } finally {
      setExtractingChrome(false);
    }
  }

  async function importCapturedLocalPopupJob(jobSnapshot) {
    const job = jobSnapshot;
    if (!job?.job_id || !job?.storage_state) return;
    if (localPopupImportingRef.current === job.job_id) return;
    localPopupImportingRef.current = job.job_id;
    setLocalPopupJob((prev) => (prev ? { ...prev, ...job, status: 'importing', error: '' } : { ...job, status: 'importing', error: '' }));
    const payloadObj = {
      email: job.targetEmail || job.email || importForm.email || '',
      account: job.targetAccount || job.account || '',
      note: job.note || 'ThinkBook 隔离浏览器一键登录',
      info_json: job.storage_state,
      proxy_port: Number(job.proxy_port || 0),
      proxy_node: String(job.proxy_node || ''),
      browser_meta: job.browser_meta || {},
      backup: true,
    };
    const isTransient = (err) => {
      const m = String(err?.message || '').toLowerCase();
      return (
        m.includes('failed to fetch') ||
        m.includes('networkerror') ||
        m.includes('load failed') ||
        m.includes('请求超时') ||
        [502, 503, 504].includes(Number(err?.status || 0))
      );
    };
    let lastErr = null;
    try {
      let imp = null;
      for (let attempt = 0; attempt < 3; attempt += 1) {
        try {
          imp = await apiFetch(`/api/pools/${encodeURIComponent(job.pool)}/import-session`, {
            method: 'POST',
            timeoutMs: 120000,
            body: JSON.stringify(payloadObj),
          });
          lastErr = null;
          break;
        } catch (err) {
          lastErr = err;
          if (!isTransient(err) || attempt >= 2) break;
          await new Promise((r) => setTimeout(r, 1500 * (attempt + 1)));
        }
      }
      if (lastErr) throw lastErr;
      await loadPool(job.pool, { silent: true });
      onRefreshOverview();
      if (imp?.verified === false) {
        setLocalPopupJob((prev) => (prev ? { ...prev, ...job, status: 'failed', error: imp.output || 'Cookie 导入后服务器探活未通过，请改用「桌面交互」直接登录' } : null));
        notify(`⚠️ ${imp.output || `本机登录 Cookie 已导入 ${job.pool}/${imp.account}，但服务器探活未通过`}`, 'warning');
      } else {
        setLocalPopupJob(null);
        setAddOpen(false);
        setImportForm({ email: '', infoText: '', note: '' });
        notify(`✅ ${imp.output || `本机登录完成，已入池 ${job.pool}/${imp.account}`}`, 'success');
      }
    } catch (impErr) {
      const msg = String(impErr?.message || '未知错误');
      const hint = /failed to fetch|networkerror|load failed/i.test(msg)
        ? `${msg}（服务器或 SSH 隧道刚重启/波动；已捕获 ${job.cookies_count || 0} 条 Cookie 仍保留在本页，可直接点「重新入池」无需重登）`
        : msg;
      notify(`本机登录已采集但入池失败: ${hint}`, 'error');
      setLocalPopupJob((prev) => (prev ? { ...prev, ...job, status: 'failed', error: hint } : null));
    } finally {
      if (localPopupImportingRef.current === job.job_id) {
        localPopupImportingRef.current = '';
      }
    }
  }

  async function launchLocalChromeLoginPopup(targetAccount = '', targetEmail = '') {
    const poolName = activePool;
    const cleanEmail = (targetEmail || importForm.email || '').trim();
    let prep = null;
    if (['google-web', 'gemini-web', 'google-media', 'gmail'].includes(poolName)) {
      prep = await apiFetch(`/api/pools/${encodeURIComponent(poolName)}/prepare-login-proxy`, {
        method: 'POST',
        timeoutMs: 12000,
        body: JSON.stringify({ email: cleanEmail, account: targetAccount }),
      }).catch(() => null);
    }
    const payload = {
      pool: poolName,
      email: cleanEmail,
      account: targetAccount,
      note: (importForm.note || 'local-companion-popup').trim(),
      ...(prep?.proxy_node ? { proxy_node: prep.proxy_node } : {}),
      ...(prep?.proxy_port ? { proxy_port: prep.proxy_port } : {}),
    };
    if (targetAccount) setReloginStarting(targetAccount);
    try {
      let launchRes = null;
      let transport = 'companion';
      try {
        launchRes = await callCompanion('/local/web-pool/launch-login', 'POST', payload, 15000);
      } catch (compErr) {
        const em = String(compErr?.message || '');
        if (em.includes('安全拦截') || em.includes('缺少 playwright')) {
          throw compErr;
        }
        launchRes = await apiFetch('/api/local-host/launch-web-login', {
          method: 'POST',
          body: JSON.stringify(payload),
        });
        transport = 'dsh';
      }
      if (!launchRes?.ok || !launchRes?.job?.job_id) {
        throw new Error(launchRes?.error || '未能启动本机隔离 Chrome');
      }
      setLocalPopupJob({
        ...launchRes.job,
        targetAccount,
        targetEmail: payload.email,
        transport,
      });
      const pxDesc = launchRes.job.proxy_node ? ` · 隔离出口 ${launchRes.job.proxy_node}${launchRes.job.exit_ip ? ` (${launchRes.job.exit_ip})` : ''}` : '';
      notify(`已在 ${launchRes.hostname || 'ThinkBook 本机'} 打开隔离 Chrome 登录窗口${targetAccount ? ` (${targetAccount})` : ''}${pxDesc}，请完成登录后点击采集`, 'info');
    } catch (err) {
      notify(`启动本机隔离浏览器失败: ${err.message}`, 'error');
    } finally {
      if (targetAccount) setReloginStarting('');
    }
  }

  async function captureLocalPopupNow() {
    if (!localPopupJob?.job_id) return;
    if (['succeeded', 'importing', 'failed', 'cancelled'].includes(localPopupJob.status)) return;
    try {
      const jid = encodeURIComponent(localPopupJob.job_id);
      if (localPopupJob.transport === 'dsh') {
        await apiFetch(`/api/local-host/web-login-capture/${jid}`, { method: 'POST', body: '{}' });
      } else {
        try {
          await callCompanion(`/local/web-pool/capture-login/${jid}`, 'POST', {}, 8000);
        } catch {
          await apiFetch(`/api/local-host/web-login-capture/${jid}`, { method: 'POST', body: '{}' });
        }
      }
      notify('已发送立即采集信号，正在回收本机临时 Chrome 并验证写入...', 'info');
    } catch (err) {
      notify(`触发采集失败: ${err.message}`, 'error');
    }
  }

  async function cancelLocalPopupJob() {
    if (!localPopupJob?.job_id) return;
    if (!['succeeded', 'importing', 'failed', 'cancelled'].includes(localPopupJob.status)) {
      const jid = encodeURIComponent(localPopupJob.job_id);
      try {
        if (localPopupJob.transport === 'dsh') {
          await apiFetch(`/api/local-host/web-login-cancel/${jid}`, { method: 'POST', body: '{}' });
        } else {
          await callCompanion(`/local/web-pool/cancel/${jid}`, 'POST', {}, 6000);
        }
      } catch {
        try {
          await apiFetch(`/api/local-host/web-login-cancel/${jid}`, { method: 'POST', body: '{}' });
        } catch {
          // ignore
        }
      }
    }
    if (localPopupImportingRef.current === localPopupJob.job_id) {
      localPopupImportingRef.current = '';
    }
    setLocalPopupJob(null);
  }

  async function pickLocalCookieJsonFile() {
    try {
      const picked = await pickLocalFileViaFsApi();
      setImportForm((p) => ({ ...p, infoText: picked.content }));
      notify(`已通过 File System Access API 读取 ${picked.name}`, 'success');
    } catch (err) {
      if (err?.name !== 'AbortError') {
        notify(`打开文件失败: ${err.message}`, 'warning');
      }
    }
  }

  async function confirmDeleteAccount() {
    if (!deleteTarget) return;
    const acct = deleteTarget.name;
    setDeletingAccount(acct);
    try {
      const res = await apiFetch(`/api/pools/${encodeURIComponent(activePool)}/account/${encodeURIComponent(acct)}`, {
        method: 'DELETE',
        body: JSON.stringify({ purge: deletePurge }),
      });
      notify(`已删除账号 ${acct}${deletePurge ? '（含状态归档）' : ''}${res?.ok === false ? '（服务端返回异常）' : ''}`, res?.ok === false ? 'warning' : 'success');
      setDeleteTarget(null);
      setDeletePurge(false);
      await loadPool(activePool);
      onRefreshOverview();
    } catch (err) {
      notify(`删除账号失败: ${err.message}`, 'error');
    } finally {
      setDeletingAccount('');
    }
  }

  async function loadPool(poolName, { silent = false } = {}) {
    const cached = detailCacheRef.current[poolName];
    if (cached) {
      setDetail(cached);
      setPolicyDraft(cached.policy || {});
    }
    if (silent) setRefreshing(true);
    else setLoading(true);
    if (!cached) setProbeOutput('');
    try {
      const d = await apiFetch(`/api/pools/${encodeURIComponent(poolName)}`);
      detailCacheRef.current[poolName] = d;
      if (poolName === activePool || !activePool) {
        setDetail(d);
        setPolicyDraft(d.policy || {});
        const cc = d?.extra?.workbuddy_credits?.checkin_config;
        if (cc) {
          setCheckinCfgDraft({
            enabled: Boolean(cc.enabled),
            hour: Number.isFinite(Number(cc.hour)) ? Number(cc.hour) : 8,
            minute: Number.isFinite(Number(cc.minute)) ? Number(cc.minute) : 30,
            active_poke: Boolean(cc.active_poke ?? true),
          });
        }
      }
      if (poolName === 'workbuddy' && !wbOauthSession) {
        apiFetch('/api/pools/workbuddy/oauth/latest')
          .then((lr) => {
            if (lr?.session && lr.session.status === 'waiting') {
              setWbOauthSession((cur) => cur || lr.session);
            }
          })
          .catch(() => {});
      }
    } catch (e) {
      notify(`加载账号池 ${poolName} 失败: ${e.message}`, 'error');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }

  const refreshSwitchTargets = useCallback(async () => {
    const [srvRes, cliRes] = await Promise.all([
      apiFetch('/api/pools/active-targets').catch(() => null),
      getLocalAgentInfoSmart().catch(() => null),
    ]);
    if (srvRes?.ok) setServerTargets(srvRes);
    if (cliRes?.ok) setClientAppsSnap(cliRes);
    const bridges = await refreshLocalBridges(activePool).catch(() => null);
    if (['workbuddy', 'antigravity', 'cursor', 'chatgpt', 'claude'].includes(activePool) && !userPickedTargetRef.current) {
      const hasClientBridge = Boolean(cliRes?.ok || bridges?.companion?.ok || bridges?.extension?.ok);
      const hasDshBridge = Boolean(bridges?.dsh?.thinkbook_reachable);
      if (hasClientBridge) {
        setSwitchTarget('client');
        setSwitchRestart(true);
        if (activePool === 'workbuddy') setSwitchExclusive(true);
      } else if (hasDshBridge) {
        setSwitchTarget('thinkbook_dsh');
        setSwitchRestart(true);
        if (activePool === 'workbuddy') setSwitchExclusive(true);
      }
    }
  }, [activePool, refreshLocalBridges]);

  function getHostAppMap(targetKey = switchTarget) {
    if (targetKey === 'server') return serverTargets?.apps || {};
    if (targetKey === 'thinkbook_dsh') return localBridges?.dsh?.apps || {};
    return clientAppsSnap?.apps || localBridges?.companion?.apps || {};
  }

  function formatHostActiveSummary(poolName, targetKey) {
    const apps = getHostAppMap(targetKey);
    if (WEB_POOLS.includes(poolName)) {
      if (targetKey === 'server') {
        const t = serverTargets?.targets?.[poolName];
        return t?.active_account || detail?.active || '未指定';
      }
      return localBridges?.extension?.ok ? 'Chrome 当前活动会话' : '扩展/Companion 就绪';
    }
    const st = apps?.[poolName];
    if (!st) return targetKey === 'server' ? (detail?.active || '未检测') : '未连接本机桥接';
    if (!st.logged_in) return '未登录';
    if (poolName === 'claude') return st.model ? `${st.key_mask || st.oauth_email || st.mode} · ${st.model}` : (st.key_mask || st.oauth_email || '已配置');
    if (poolName === 'antigravity') {
      if (st.ide_email && st.cli_email && st.ide_email !== st.cli_email) {
        return `IDE:${st.ide_email} | CLI:${st.cli_email}`;
      }
      return st.email || st.ide_email || st.cli_email || '已登录';
    }
    return st.email || st.account_id || '已登录';
  }

  function isRowActiveOnHost(row, targetKey) {
    if (!row) return false;
    if (targetKey === 'server') {
      if (row.server_active) return true;
      const srvT = serverTargets?.targets?.[activePool];
      if (srvT?.active_account && srvT.active_account === row.name) return true;
    }
    const apps = getHostAppMap(targetKey);
    const st = apps?.[activePool];
    if (!st || !st.logged_in) return false;
    const rowEmail = String(row.email || '').trim().toLowerCase();
    const matchEmail = (e) => Boolean(e && rowEmail && rowEmail !== '-' && String(e).trim().toLowerCase() === rowEmail);
    if (activePool === 'antigravity') {
      return matchEmail(st.email) || matchEmail(st.cli_email) || matchEmail(st.ide_email);
    }
    if (activePool === 'cursor') {
      return matchEmail(st.email) || Boolean(row.auth_id && st.auth_id && row.auth_id === st.auth_id);
    }
    if (activePool === 'claude') {
      return (Boolean(row.has_key_masked && st.key_mask && row.has_key_masked.slice(0, 4) === st.key_mask.slice(0, 4) && row.has_key_masked.slice(-4) === st.key_mask.slice(-4))
        || matchEmail(st.oauth_email));
    }
    return matchEmail(st.email);
  }

  async function startLocalAgyOAuth(row, { clientType = 'enterprise', autoSwitch = true } = {}) {
    if (!row?.name) return;
    const hasClientCompanion = Boolean(clientAppsSnap?.ok || localBridges?.companion?.ok);
    if (!hasClientCompanion) {
      setCompanionGuideOpen({ account: row.name, email: row.email || '', actionLabel: 'OAuth 登录并切本机 Antigravity' });
      return;
    }
    try {
      const res = await callCompanion('/local/antigravity/oauth-start', 'POST', {
        account: row.name,
        email: row.email && row.email !== '-' ? row.email : '',
        client_type: clientType,
        open_browser: true,
      }, 10000);
      if (res?.job) {
        setLocalAgyOauthModal({
          ...res.job,
          account: row.name,
          expectedEmail: row.email && row.email !== '-' ? row.email : '',
          autoSwitchAfter: autoSwitch,
          importing: false,
        });
        notify(`已打开浏览器 Google OAuth 登录 (${row.email && row.email !== '-' ? row.email : row.name})，请在浏览器完成授权`, 'info');
      }
    } catch (err) {
      notify(`启动本机 Antigravity OAuth 失败: ${err.message}`, 'error');
    }
  }

  useEffect(() => {
    if (!localAgyOauthModal?.job_id) return undefined;
    if (['succeeded', 'imported', 'failed', 'cancelled'].includes(localAgyOauthModal.status)) return undefined;
    let cancelled = false;
    const timer = setInterval(async () => {
      try {
        const res = await callCompanion(`/local/antigravity/oauth-status/${encodeURIComponent(localAgyOauthModal.job_id)}`, 'GET', null, 5000);
        const job = res?.job;
        if (cancelled || !job) return;
        if (job.status === 'succeeded' && job.oauth_token_doc) {
          clearInterval(timer);
          setLocalAgyOauthModal((p) => (p ? { ...p, ...job, importing: true } : p));
          try {
            const imp = await apiFetch('/api/pools/antigravity/import-session', {
              method: 'POST',
              body: JSON.stringify({
                account: localAgyOauthModal.account || job.account,
                email: job.detected_email || job.email || localAgyOauthModal.expectedEmail || '',
                info_json: job.oauth_token_doc,
              }),
            });
            notify(`✅ OAuth 已写入 ${imp.account || localAgyOauthModal.account} (${job.detected_email || ''}) 并同步 ECS`, 'success');
            const targetRow = (detail?.accounts || []).find((x) => x.name === (imp.account || localAgyOauthModal.account))
              || { name: imp.account || localAgyOauthModal.account, email: job.detected_email || job.email || '' };
            setLocalAgyOauthModal(null);
            await Promise.all([loadPool('antigravity'), refreshSwitchTargets()]);
            if (localAgyOauthModal.autoSwitchAfter) {
              requestSwitchAccount(targetRow, 'client');
            }
          } catch (impErr) {
            setLocalAgyOauthModal((p) => (p ? { ...p, status: 'failed', importing: false, error: `导入失败: ${impErr.message}` } : p));
          }
        } else {
          setLocalAgyOauthModal((p) => (p ? { ...p, ...job } : p));
          if (job.status === 'failed' || job.status === 'cancelled') {
            clearInterval(timer);
          }
        }
      } catch {
        // transient poll error
      }
    }, 1000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [localAgyOauthModal?.job_id, localAgyOauthModal?.status]);

  async function cancelAgyQuotaRefresh() {
    agyQuotaAbortRef.current = true;
    const jid = agyQuotaProgress?.job_id;
    if (jid) {
      apiFetch(`/api/pools/antigravity/quotas/refresh/${encodeURIComponent(jid)}/cancel`, {
        method: 'POST',
        timeoutMs: 8000,
      }).catch(() => {});
    }
  }

  async function refreshAntigravityQuotas(accountName = '', accountsList = null) {
    if (agyQuotaBusy) return;
    agyQuotaAbortRef.current = false;
    const selAccts = Array.isArray(accountsList) ? accountsList.filter(Boolean) : [];
    const busyKey = accountName || (selAccts.length > 0 ? '__batch__' : '__all__');
    setAgyQuotaBusy(busyKey);
    if (!accountName) {
      setAgyQuotaProgress({
        total: selAccts.length || (detail?.accounts || []).length || 0,
        completed: 0,
        ok_count: 0,
        failed: 0,
        skipped: 0,
        concurrency: selAccts.length > 0 ? Math.min(12, selAccts.length) : 12,
        last_account: '',
        elapsed_sec: 0,
      });
    }
    try {
      if (accountName) {
        const res = await apiFetch('/api/pools/antigravity/quotas/refresh', {
          method: 'POST',
          timeoutMs: 55000,
          body: JSON.stringify({ account: accountName, force_all: true }),
        });
        const healedCnt = Array.isArray(res?.healed_quota_cooldowns) ? res.healed_quota_cooldowns.length : 0;
        const healMsg = healedCnt > 0 ? ` · 自动解除过期冷却 ${healedCnt} 个` : '';
        notify(`✅ 已刷新 ${accountName} Cockpit 实时额度${healMsg}`, 'success');
        await loadPool('antigravity');
        onRefreshOverview({ silent: true });
        return;
      }

      const startRes = await apiFetch('/api/pools/antigravity/quotas/refresh', {
        method: 'POST',
        timeoutMs: 25000,
        body: JSON.stringify({
          async: true,
          force_all: true,
          concurrency: 12,
          ...(selAccts.length > 0 ? { accounts: selAccts } : {}),
        }),
      });
      if (!startRes?.async || !startRes?.job_id) {
        const healedCnt = Array.isArray(startRes?.healed_quota_cooldowns) ? startRes.healed_quota_cooldowns.length : 0;
        const healMsg = healedCnt > 0 ? ` · 自动解除过期冷却 ${healedCnt} 个` : '';
        notify(`✅ 已刷新 ${startRes?.updated ?? 0} 个 Antigravity 账号实时额度${healMsg}`, 'success');
        await loadPool('antigravity');
        onRefreshOverview({ silent: true });
        return;
      }

      setAgyQuotaProgress(startRes);
      let finalJob = startRes;
      let pollTick = 0;
      let pollErrs = 0;
      let lastCompleted = Number(startRes?.completed || 0);
      let lastProgTs = Date.now();
      const pollStartTs = Date.now();
      const totalEst = Math.max(1, Number(startRes?.total || selAccts.length || 1));
      const maxWaitMs = Math.max(75000, Math.min(280000, totalEst * 25000));
      while (finalJob && finalJob.status === 'running') {
        if (agyQuotaAbortRef.current) {
          throw new Error('已取消本次额度刷新');
        }
        await new Promise((r) => setTimeout(r, 600));
        if (agyQuotaAbortRef.current) {
          throw new Error('已取消本次额度刷新');
        }
        pollTick += 1;
        let st;
        try {
          st = await apiFetch(`/api/pools/antigravity/quotas/refresh/${encodeURIComponent(startRes.job_id)}`, { timeoutMs: 12000 });
          pollErrs = 0;
        } catch (pollErr) {
          pollErrs += 1;
          if (pollErrs >= 4) throw pollErr;
          continue;
        }
        finalJob = st;
        setAgyQuotaProgress(st);
        const curComp = Number(st?.completed || 0);
        if (curComp > lastCompleted) {
          lastCompleted = curComp;
          lastProgTs = Date.now();
        }
        const elapsedMs = Date.now() - pollStartTs;
        const noProgMs = Date.now() - lastProgTs;
        if (st?.status === 'running' && (elapsedMs > maxWaitMs || (totalEst <= 3 && curComp === 0 && noProgMs > 55000) || noProgMs > 95000)) {
          apiFetch(`/api/pools/antigravity/quotas/refresh/${encodeURIComponent(startRes.job_id)}/cancel`, { method: 'POST', timeoutMs: 6000 }).catch(() => {});
          throw new Error(`额度刷新超时无进展 (${Math.round(elapsedMs / 1000)}s)，已自动中止`);
        }
        if (pollTick % 5 === 0 && st?.status === 'running') {
          loadPool('antigravity', { silent: true }).catch(() => {});
        }
      }
      if (finalJob?.status === 'error') {
        throw new Error(finalJob.error || '并发刷新任务异常');
      }
      const res = finalJob?.result || {};
      const healedCnt = Array.isArray(res?.healed_quota_cooldowns) ? res.healed_quota_cooldowns.length : 0;
      const healMsg = healedCnt > 0 ? ` · 自动解除过期冷却 ${healedCnt} 个` : '';
      const conc = res?.concurrency ?? finalJob?.concurrency ?? 12;
      const okCnt = res?.ok_count ?? finalJob?.ok_count ?? 0;
      const failSkip = (res?.failed ?? finalJob?.failed ?? 0) + (res?.skipped ?? finalJob?.skipped ?? 0);
      const elapsed = res?.elapsed_sec ?? finalJob?.elapsed_sec ?? 0;
      notify(
        `✅ 并发刷新完成 (${conc} 并发 · ${elapsed}s)：共 ${res?.probed ?? finalJob?.completed ?? 0} 个账号 · 实时额度 ${okCnt} · 异常/跳过 ${failSkip}${healMsg}`,
        'success',
      );
      await loadPool('antigravity');
      onRefreshOverview({ silent: true });
    } catch (err) {
      notify(`刷新 Antigravity 额度失败: ${err.message}`, 'error');
    } finally {
      setAgyQuotaBusy('');
      setAgyQuotaProgress(null);
      agyQuotaAbortRef.current = false;
    }
  }

  async function performSwitchAccount(row, forceRestart = switchRestart, overrideTarget = null, reloadModeOverride = '') {
    if (!row?.name) return;
    const effTarget = overrideTarget || switchTarget;
    const effReloadMode = reloadModeOverride
      || (activePool === 'antigravity'
        ? (forceRestart ? (switchPreferReload ? 'hot' : 'full_restart') : 'none')
        : '');
    setSwitchingAcct(row.name);
    try {
      const targetHostname = effTarget === 'thinkbook_dsh'
        ? (localBridges?.dsh?.hostname || 'ThinkBook')
        : (clientAppsSnap?.hostname || localBridges?.companion?.hostname || '浏览器本机');
      const autoResume = activePool === 'antigravity'
        && switchSurface !== 'cli'
        && Boolean((agyAutoDraft || detail?.extra?.automation)?.auto_switch_policy?.resume_interrupted ?? true);
      const res = await apiFetch(`/api/pools/${encodeURIComponent(activePool)}/account/${encodeURIComponent(row.name)}/switch`, {
        method: 'POST',
        body: JSON.stringify({
          target: effTarget,
          surface: switchSurface,
          restart: Boolean(forceRestart),
          prefer_reload: Boolean(switchPreferReload),
          reload_mode: effReloadMode,
          auto_resume_interrupted: autoResume,
          desktop_exclusive: effTarget !== 'server' && activePool === 'workbuddy' && Boolean(switchExclusive),
          desktop_host: targetHostname,
          open_tab: Boolean(switchOpenTab),
          clear_existing: true,
        }),
      });

      if (res?.needs_oauth_login && activePool === 'antigravity' && effTarget === 'client') {
        notify(res.error || `${row.name} 需要完成 OAuth 登录，正在启动本机 Google OAuth 授权...`, 'warning');
        setSwitchingAcct('');
        await startLocalAgyOAuth(row, { autoSwitch: true });
        return;
      }

      let appliedRes = res?.result || res;
      if (res?.mode === 'client_bundle' && res?.bundle) {
        const bundleToApply = effReloadMode
          ? { ...res.bundle, reload_mode: effReloadMode, prefer_reload: effReloadMode === 'hot', auto_resume_interrupted: autoResume }
          : { ...res.bundle, auto_resume_interrupted: autoResume };
        appliedRes = await applyAppSwitchSmart(bundleToApply, { focusTab: Boolean(switchOpenTab) });
      }
      if (appliedRes && appliedRes.ok === false) {
        throw new Error(appliedRes.error || appliedRes?.ls_probe?.error || 'Antigravity 登录态切换校验未通过');
      }

      const targetLabel = effTarget === 'server' ? '服务器 (leishen)' : (effTarget === 'thinkbook_dsh' ? 'ThinkBook (DSH)' : `本机 (${targetHostname})`);
      const verifyHint = appliedRes?.verified ? ' · 已回读校验 CLI+IDE+Keyring 一致' : '';
      const hotHint = appliedRes?.hot_reloaded ? ' · 已无感热重载后台 Hub 服务（未关 IDE 窗口）' : '';
      const reloadHint = (!appliedRes?.hot_reloaded && appliedRes?.requires_reload)
        ? '；检测到桌面端 IDE 正在运行，已热写入凭据（可执行 Reload Window 生效）'
        : '';
      const tabHint = appliedRes?.applied ? ` · 已注入 ${appliedRes.applied} 条 Cookie (${appliedRes.tab_action || 'done'})` : '';
      const resumeCnt = Number(appliedRes?.auto_resume?.resumed_count || 0);
      const resumeHint = resumeCnt > 0 ? ` · 已自动续跑 ${resumeCnt} 个中断会话` : '';
      const lockHint = res?.desktop_exclusive ? ' · 已暂停 :8046 共享防 11140' : '';
      notify(`✅ [${targetLabel}] 已切换 ${activePool} → ${row.name}${row.email && row.email !== '-' ? ` (${row.email})` : ''}${verifyHint}${hotHint}${resumeHint}${tabHint}${lockHint}${reloadHint}`, 'success');

      await Promise.all([refreshSwitchTargets(), loadPool(activePool)]);
      onRefreshOverview();
    } catch (err) {
      if (effTarget === 'client' && String(err?.message || '').includes('Companion (:8046)')) {
        setCompanionGuideOpen({ account: row.name, email: row.email || '', actionLabel: `切到当前电脑本机 (${row.name})` });
      } else {
        notify(`切号失败 (${row.name}): ${err.message}`, 'error');
      }
    } finally {
      setSwitchingAcct('');
    }
  }

  function requestSwitchAccount(row, overrideTarget = null) {
    const effTarget = overrideTarget || switchTarget;
    if (effTarget === 'client' && activePool === 'antigravity') {
      const hasClientBridge = Boolean(clientAppsSnap?.ok || localBridges?.companion?.ok || localBridges?.extension?.ok);
      if (!hasClientBridge) {
        setCompanionGuideOpen({ account: row.name, email: row.email || '', actionLabel: `切到当前电脑本机 (${row.name})` });
        return;
      }
      if (row.has_token === false) {
        startLocalAgyOAuth(row, { autoSwitch: true });
        return;
      }
    }
    const apps = getHostAppMap(effTarget);
    const runningPids = apps?.[activePool]?.running_pids || [];
    const wantRestartForCall = overrideTarget && effTarget !== 'server' && activePool === 'antigravity' ? true : switchRestart;
    // When Antigravity hot-reload is enabled, switch immediately without closing windows or popping a destructive warning
    if (activePool === 'antigravity' && wantRestartForCall && switchPreferReload) {
      performSwitchAccount(row, true, effTarget, 'hot');
      return;
    }
    if (wantRestartForCall && !WEB_POOLS.includes(activePool) && activePool !== 'claude' && runningPids.length > 0) {
      setSwitchConfirmModal({
        row,
        target: effTarget,
        runningPids,
      });
      return;
    }
    performSwitchAccount(row, wantRestartForCall, effTarget);
  }

  async function launchIsolatedAgyCli(row, { openTerminal = true, workdir = '' } = {}) {
    if (!row?.name) return;
    const hasClientBridge = Boolean(clientAppsSnap?.ok || localBridges?.companion?.ok);
    if (!hasClientBridge) {
      setCompanionGuideOpen({ account: row.name, email: row.email || '', actionLabel: `启动 ${row.name} 并行隔离 CLI` });
      return;
    }
    setAgyBusyKey(`iso:${row.name}`);
    try {
      const sw = await apiFetch(`/api/pools/antigravity/account/${encodeURIComponent(row.name)}/switch`, {
        method: 'POST',
        body: JSON.stringify({ target: 'client', surface: 'cli', restart: false, trigger: 'isolated_cli' }),
      });
      if (sw?.needs_oauth_login) {
        notify(sw.error || `${row.name} 需要先完成 OAuth 授权`, 'warning');
        await startLocalAgyOAuth(row, { autoSwitch: false });
        return;
      }
      const isoRes = await callCompanion('/local/antigravity/isolated-cli', 'POST', {
        ...(sw.bundle || {}),
        account: row.name,
        email: row.email || sw?.bundle?.email || '',
        open_terminal: openTerminal,
        workdir: workdir || '',
      }, 20000);
      setAgyIsolatedModal(isoRes);
      notify(
        isoRes?.terminal_launched
          ? `✅ 已为 ${row.name} (${isoRes.email}) 打开独立隔离终端 (${isoRes.terminal_method})，不影响主 IDE 当前登录`
          : `✅ 已生成 ${row.name} 独立隔离 CLI 环境，可一键复制启动命令`,
        'success',
      );
    } catch (err) {
      notify(`启动隔离 CLI 失败 (${row.name}): ${err.message}`, 'error');
    } finally {
      setAgyBusyKey('');
    }
  }

  async function runSmartPickAgy(target = 'client', family = '') {
    if (target === 'client') {
      const hasClientBridge = Boolean(clientAppsSnap?.ok || localBridges?.companion?.ok || localBridges?.extension?.ok);
      if (!hasClientBridge) {
        setCompanionGuideOpen({ account: 'smart-pick', email: '', actionLabel: '一键切最优 Pro 号' });
        return;
      }
    }
    setAgyBusyKey(`smart:${target}`);
    try {
      const autoResume = switchSurface !== 'cli'
        && Boolean((agyAutoDraft || detail?.extra?.automation)?.auto_switch_policy?.resume_interrupted ?? true);
      const res = await apiFetch('/api/pools/antigravity/smart-pick', {
        method: 'POST',
        body: JSON.stringify({
          family,
          apply_switch: true,
          refresh_before_pick: true,
          target,
          surface: switchSurface,
          restart: true,
          prefer_reload: switchPreferReload,
          reload_mode: switchPreferReload ? 'hot' : 'full_restart',
          auto_resume_interrupted: autoResume,
        }),
      });
      const rec = res?.recommended;
      const refreshedN = Number(res?.refreshed_candidates || 0);
      if (!rec) {
        const refTag = refreshedN > 0 ? `已先实时刷新 ${refreshedN} 个候选账号，` : '';
        notify(`${refTag}当前没有符合策略的可用账号（已排除 ${res?.skipped_count ?? 0} 个耗尽/过期快照/禁用号），请检查业务分组或等待额度重置`, 'warning');
        return;
      }
      const sw = res?.switch_result;
      if (sw?.mode === 'client_bundle' && sw?.bundle) {
        const bundleToApply = { ...sw.bundle, auto_resume_interrupted: autoResume };
        const applied = await applyAppSwitchSmart(bundleToApply, { focusTab: false });
        if (applied && applied.ok === false) {
          throw new Error(applied.error || applied?.ls_probe?.error || '本机切号校验未通过');
        }
        const hotTxt = applied?.hot_reloaded ? ' · 无感热重载生效' : '';
        const resumeCnt = Number(applied?.auto_resume?.resumed_count || 0);
        const resumeTxt = resumeCnt > 0 ? ` · 已自动续跑 ${resumeCnt} 个中断会话` : '';
        notify(`✅ 已切最优 Pro 号到本机 → ${rec.account} (${rec.email} · 评分 ${rec.score})${hotTxt}${resumeTxt}`, 'success');
      } else {
        if (sw && sw.ok === false) {
          throw new Error(sw.error || sw?.result?.error || '切号失败');
        }
        notify(`✅ 已切最优 Pro 号到服务器 → ${rec.account} (${rec.email} · 评分 ${rec.score})`, 'success');
      }
      await Promise.all([refreshSwitchTargets(), loadPool('antigravity')]);
      onRefreshOverview();
    } catch (err) {
      notify(`切最优号失败: ${err.message}`, 'error');
    } finally {
      setAgyBusyKey('');
    }
  }

  async function triggerAgyWakeup(accountNames = null) {
    const key = Array.isArray(accountNames) && accountNames.length === 1 ? `wake:${accountNames[0]}` : 'wake:__batch__';
    setAgyBusyKey(key);
    try {
      const res = await apiFetch('/api/pools/antigravity/wakeup/run', {
        method: 'POST',
        body: JSON.stringify(Array.isArray(accountNames) ? { accounts: accountNames, trigger: 'manual' } : { trigger: 'manual' }),
      });
      notify(`✅ 唤醒执行完成：触发 ${res?.triggered ?? 0} 个，成功 ${res?.succeeded ?? 0} 个（已同步刷新 5h 倒计时）`, 'success');
      await loadPool('antigravity');
    } catch (err) {
      notify(`唤醒失败: ${err.message}`, 'error');
    } finally {
      setAgyBusyKey('');
    }
  }

  async function previewAgyRouterPolicy(nextRpol) {
    try {
      const res = await apiFetch('/api/pools/antigravity/smart-pick', {
        method: 'POST',
        body: JSON.stringify({ apply_switch: false, override_policy: nextRpol }),
      });
      if (res && typeof res === 'object') setAgySmartLivePreview(res);
    } catch {
      // Keep existing server preview on transient error
    }
  }

  async function openAgyHub(tab) {
    setAgyHubModal(tab);
    setAgySmartLivePreview(null);
    if (tab === 'recycle') {
      try {
        const r = await apiFetch('/api/pools/antigravity/recycle-bin');
        setAgyRecycleItems(Array.isArray(r?.items) ? r.items : []);
      } catch (err) {
        notify(`读取回收站失败: ${err.message}`, 'error');
      }
    } else if (tab === 'strategy' || tab === 'wakeup') {
      try {
        const r = await apiFetch('/api/pools/antigravity/automation');
        if (r?.automation) setAgyAutoDraft(r.automation);
      } catch (err) {
        notify(`读取策略配置失败: ${err.message}`, 'error');
      }
    }
  }

  async function saveAgyAutomationDraft(patchOverride = null, customToast = '') {
    const body = patchOverride || agyAutoDraft;
    if (!body) return;
    setAgyBusyKey('save_auto');
    try {
      const r = await apiFetch('/api/pools/antigravity/automation', {
        method: 'POST',
        body: JSON.stringify(body),
      });
      if (r?.automation) setAgyAutoDraft(r.automation);
      setAgySmartLivePreview(null);
      notify(customToast || '✅ 已保存 Antigravity 智慧调度与定时唤醒策略', 'success');
      await loadPool('antigravity');
    } catch (err) {
      notify(`保存策略失败: ${err.message}`, 'error');
    } finally {
      setAgyBusyKey('');
    }
  }

  async function assignAgyGroup(accountsList, groupName, { keepSelection = false, singleRowAcct = '' } = {}) {
    if (!Array.isArray(accountsList) || accountsList.length === 0) return;
    if (singleRowAcct) setAgyRowGroupBusy(singleRowAcct);
    else setAgyBusyKey('assign_grp');
    try {
      await apiFetch('/api/pools/antigravity/groups', {
        method: 'POST',
        body: JSON.stringify({ action: 'assign', group: groupName, accounts: accountsList }),
      });
      notify(`✅ 已将 ${accountsList.length} 个账号移入分组「${groupName || '未分组'}」`, 'success');
      if (!keepSelection && !singleRowAcct) {
        setSelectedAccounts(new Set());
        setAgyBulkGroupTarget('');
      }
      await loadPool('antigravity');
    } catch (err) {
      notify(`修改分组失败: ${err.message}`, 'error');
    } finally {
      if (singleRowAcct) setAgyRowGroupBusy('');
      else setAgyBusyKey('');
    }
  }

  async function createAgyGroupPrompt(assignAccounts = null) {
    const nm = typeof window !== 'undefined' ? window.prompt('输入新建 Antigravity 业务分组名称（例如：主力-Ultra、备用-Pro、待售）：') : '';
    if (!nm || !nm.trim()) return;
    const grpName = nm.trim();
    try {
      if (Array.isArray(assignAccounts) && assignAccounts.length > 0) {
        await assignAgyGroup(assignAccounts, grpName);
        return;
      }
      await apiFetch('/api/pools/antigravity/groups', {
        method: 'POST',
        body: JSON.stringify({ action: 'upsert', name: grpName }),
      });
      notify(`✅ 已创建分组「${grpName}」`, 'success');
      await loadPool('antigravity');
    } catch (err) {
      notify(`创建分组失败: ${err.message}`, 'error');
    }
  }

  async function deleteAgyGroup(grp) {
    const gName = String(grp?.name || '').trim();
    if (!gName) return;
    const cnt = Number(grp?.count || 0);
    const tip = cnt > 0
      ? `确定删除业务分组「${gName}」？该分组下 ${cnt} 个账号将恢复为「未分组」。`
      : `确定删除业务分组「${gName}」？`;
    if (typeof window !== 'undefined' && !window.confirm(tip)) return;
    setAgyBusyKey(`del_grp:${gName}`);
    try {
      await apiFetch('/api/pools/antigravity/groups', {
        method: 'POST',
        body: JSON.stringify({ action: 'delete', name: gName }),
      });
      if (agyGroupFilter === gName) setAgyGroupFilter('all');
      if (agyBulkGroupTarget === gName) setAgyBulkGroupTarget('');
      notify(`✅ 已删除分组「${gName}」`, 'success');
      await loadPool('antigravity');
    } catch (err) {
      notify(`删除分组失败: ${err.message}`, 'error');
    } finally {
      setAgyBusyKey('');
    }
  }

  async function renameAgyGroupPrompt(grp) {
    const oldName = String(grp?.name || '').trim();
    if (!oldName) return;
    const nextRaw = typeof window !== 'undefined' ? window.prompt(`重命名业务分组「${oldName}」为：`, oldName) : '';
    const newName = String(nextRaw || '').trim();
    if (!newName || newName === oldName) return;
    setAgyBusyKey(`ren_grp:${oldName}`);
    try {
      await apiFetch('/api/pools/antigravity/groups', {
        method: 'POST',
        body: JSON.stringify({ action: 'rename', old_name: oldName, new_name: newName }),
      });
      if (agyGroupFilter === oldName) setAgyGroupFilter(newName);
      if (agyBulkGroupTarget === oldName) setAgyBulkGroupTarget(newName);
      notify(`✅ 已将分组「${oldName}」重命名为「${newName}」`, 'success');
      await loadPool('antigravity');
    } catch (err) {
      notify(`重命名分组失败: ${err.message}`, 'error');
    } finally {
      setAgyBusyKey('');
    }
  }

  async function downloadAgyExport(includeTokens = false) {
    if (includeTokens && typeof window !== 'undefined') {
      const ok = window.confirm('导出文件将包含明文 Google OAuth Refresh Token（兼容 Cockpit v2 迁移导入），确认导出？');
      if (!ok) return;
    }
    setAgyBusyKey('export');
    try {
      const doc = await apiFetch(`/api/pools/antigravity/export?include_tokens=${includeTokens ? '1' : '0'}`);
      const blob = new Blob([JSON.stringify(doc, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `antigravity-pool-${includeTokens ? 'full-tokens' : 'metadata'}-${new Date().toISOString().slice(0, 10)}.json`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      notify(`✅ 已导出 ${doc?.count ?? 0} 个 Antigravity 账号 JSON`, 'success');
    } catch (err) {
      notify(`导出失败: ${err.message}`, 'error');
    } finally {
      setAgyBusyKey('');
    }
  }

  async function submitAgyBatchImport() {
    if (!agyBatchImportText.trim()) {
      notify('请先粘贴 Cockpit JSON 或 Refresh Token 列表', 'warning');
      return;
    }
    setAgyBusyKey('batch_import');
    try {
      const res = await apiFetch('/api/pools/antigravity/import-batch', {
        method: 'POST',
        body: JSON.stringify({ raw_text: agyBatchImportText, group: agyBatchImportGroup }),
      });
      notify(`✅ 批量导入完成：成功 ${res?.imported_count ?? 0} 个，失败 ${res?.failed_count ?? 0} 个`, res?.failed_count ? 'warning' : 'success');
      if (res?.imported_count > 0) {
        setAgyBatchImportText('');
      }
      await loadPool('antigravity');
      onRefreshOverview();
    } catch (err) {
      notify(`批量导入失败: ${err.message}`, 'error');
    } finally {
      setAgyBusyKey('');
    }
  }

  useEffect(() => {
    if (addOpen && isWebPool) {
      refreshLocalBridges(activePool);
    }
  }, [addOpen, isWebPool, activePool]);

  useEffect(() => {
    if (!localPopupJob?.job_id) return undefined;
    if (['succeeded', 'importing', 'failed', 'cancelled'].includes(localPopupJob.status)) return undefined;
    let cancelled = false;
    const timer = setInterval(async () => {
      try {
        const jid = encodeURIComponent(localPopupJob.job_id);
        let res = null;
        if (localPopupJob.transport === 'dsh') {
          res = await apiFetch(`/api/local-host/web-login-status/${jid}`);
        } else {
          try {
            res = await callCompanion(`/local/web-pool/login-status/${jid}`, 'GET', null, 5000);
          } catch {
            res = await apiFetch(`/api/local-host/web-login-status/${jid}`);
          }
        }
        if (cancelled || !res?.job) return;
        const job = res.job;
        if (job.status === 'succeeded' && job.storage_state) {
          clearInterval(timer);
          await importCapturedLocalPopupJob({
            ...job,
            targetAccount: localPopupJob.targetAccount || job.account || '',
            targetEmail: localPopupJob.targetEmail || job.email || '',
            transport: localPopupJob.transport || 'companion',
          });
        } else {
          setLocalPopupJob((prev) => (prev ? { ...prev, ...job } : job));
          if (job.status === 'failed' || job.status === 'cancelled') {
            clearInterval(timer);
            if (job.status === 'failed') {
              notify(`本机 Chrome 登录未成功: ${job.error || '未知错误'}`, 'error');
            }
          }
        }
      } catch {
        // transient poll error
      }
    }, 1000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [localPopupJob?.job_id, localPopupJob?.status]);

  const didMountTabRef = useRef(false);
  useEffect(() => {
    if (!activePool) return;
    userPickedTargetRef.current = false;
    if (activePool === 'workbuddy') {
      setAddMode((prev) => (['sandbox', 'local_browser', 'auto'].includes(prev) ? 'local_oauth' : prev));
      setReloginMode('local_oauth');
      setAddForm((p) => ({ ...p, thenLogin: true }));
      setSwitchRestart(true);
      setSwitchExclusive(true);
    } else if (activePool === 'cursor') {
      setAddMode((prev) => (prev === 'import' ? 'import' : 'auto'));
      setReloginMode('auto');
      setAddForm((p) => ({ ...p, thenLogin: true }));
    } else if (WEB_POOLS.includes(activePool)) {
      setAddMode('local_browser');
      setSelectedChromeProfile('');
      setReloginMode((prev) => (prev === 'local_oauth' ? 'local_browser' : prev));
    } else {
      setAddMode('sandbox');
      setReloginMode((prev) => (prev === 'local_oauth' ? 'auto' : prev));
    }
    loadPool(activePool, { silent: Boolean(detailCacheRef.current[activePool]) });
    refreshSwitchTargets();
    if (RELOGIN_POOLS.includes(activePool)) {
      apiFetch(`/api/pools/${encodeURIComponent(activePool)}/relogin`)
        .then((res) => {
          const jobs = Array.isArray(res?.jobs) ? res.jobs : [];
          const runnings = jobs.filter((j) => j?.pool === activePool && j?.status === 'running');
          runnings.forEach((rj) => upsertReloginJob(rj));
        })
        .catch(() => {});
    }
  }, [activePool]);

  useEffect(() => {
    if (!didMountTabRef.current) {
      didMountTabRef.current = true;
      return;
    }
    if (!isActive || !activePool) return;
    loadPool(activePool, { silent: true });
    refreshSwitchTargets();
  }, [isActive, activePool]);

  const anyReloginRunningHere = activePoolReloginJobs.some((j) => j.status === 'running');
  useEffect(() => {
    onReloginRunningChange?.(activePool, anyReloginRunningHere);
  }, [activePool, anyReloginRunningHere, onReloginRunningChange]);

  async function doAcctAction(acct, action) {
    setBusyKey(`${acct}:${action}`);
    try {
      const res = await apiFetch(`/api/pools/${encodeURIComponent(activePool)}/account/${encodeURIComponent(acct)}/action`, {
        method: 'POST',
        body: JSON.stringify({ action }),
      });
      notify(`${acct} -> ${action} ${res.ok ? '完成' : '异常'}${res.output ? `: ${res.output}` : ''}`, res.ok ? 'success' : 'warning');
      await loadPool(activePool);
      onRefreshOverview();
    } catch (e) {
      notify(`操作失败: ${e.message}`, 'error');
    } finally {
      setBusyKey('');
    }
  }

  async function doPoolProbe() {
    setProbing(true);
    setProbeOutput('');
    try {
      const res = await apiFetch(`/api/pools/${encodeURIComponent(activePool)}/probe`, { method: 'POST', body: '{}' });
      setProbeOutput(res.output || '完成');
      notify(`${activePool} 探活/校准完成`, res.ok ? 'success' : 'warning');
      await loadPool(activePool);
      onRefreshOverview();
    } catch (e) {
      notify(`探活失败: ${e.message}`, 'error');
    } finally {
      setProbing(false);
    }
  }

  async function probePoolModels(targetPool = activePool) {
    setModelsProbeBusy(true);
    try {
      const res = await apiFetch(`/api/pools/${encodeURIComponent(targetPool)}/models/probe`, {
        method: 'POST',
        body: '{}',
      });
      setModelsProbeResult(res);
      setDetail((prev) => (
        prev
          ? { ...prev, extra: { ...(prev.extra || {}), shared_models: res } }
          : prev
      ));
      const newCnt = Number(res?.new_count || (res?.added_models || []).length || 0);
      const freeCnt = Number(res?.free_count || 0);
      const totalCnt = Number(res?.models_count || (res?.models || []).length || 0);
      const syncHint = res?.gateway_synced ? ' · 已热同步网关' : '';
      if (!res?.ok && res?.error) {
        notify(`[${targetPool}] 实时模型探测失败: ${res.error}`, 'error');
      } else if (res?.warning && totalCnt === 0) {
        notify(`[${targetPool}] ${res.warning}`, 'warning');
      } else {
        notify(
          `[${targetPool}] 实时探测完成: 共 ${totalCnt} 个模型 (免费可用 ${freeCnt}${newCnt > 0 ? ` / 新增 ${newCnt}` : ''})${syncHint}`,
          newCnt > 0 ? 'success' : (res?.warning ? 'warning' : 'success'),
        );
      }
      await loadPool(targetPool, { silent: true });
      onRefreshOverview?.();
      return res;
    } catch (e) {
      notify(`[${targetPool}] 实时探测上游模型失败: ${e.message}`, 'error');
      return null;
    } finally {
      setModelsProbeBusy(false);
    }
  }

  const sharedModelsInfo = useMemo(() => {
    const fromDetail = detail?.extra?.shared_models || null;
    if (modelsProbeResult && fromDetail) {
      return Number(modelsProbeResult.probed_at || 0) >= Number(fromDetail.probed_at || 0)
        ? modelsProbeResult
        : fromDetail;
    }
    return modelsProbeResult || fromDetail;
  }, [modelsProbeResult, detail]);

  async function savePolicy() {
    setSavingPolicy(true);
    try {
      await apiFetch(`/api/pools/${encodeURIComponent(activePool)}/settings`, {
        method: 'POST',
        body: JSON.stringify(policyDraft),
      });
      notify(`已保存 ${activePool} 策略配置`, 'success');
      await loadPool(activePool);
      onRefreshOverview();
    } catch (e) {
      notify(`保存策略失败: ${e.message}`, 'error');
    } finally {
      setSavingPolicy(false);
    }
  }

  const bridgeProvider = ({
    'chatgpt-web': 'chatgpt',
    'gemini-web': 'gemini',
    'deepseek-web': 'deepseek',
    'google-web': 'google',
  })[activePool] || '';

  function openBindForm(ch = '', acct = '', convUrl = '', isRebind = false) {
    const defaultAcct = acct || (detail?.accounts?.find((x) => x.status === 'ok')?.name || detail?.accounts?.[0]?.name || '');
    setBindForm({ channel: ch, account: defaultAcct, conv_url: convUrl || '', isRebind });
    setShowMcpBindings(true);
    setBindFormOpen(true);
  }

  async function submitBinding(e) {
    e.preventDefault();
    if (!bridgeProvider) return;
    const ch = bindForm.channel.trim();
    const acct = bindForm.account.trim();
    if (!ch || !acct) {
      notify('请填写频道名并选择目标账号', 'error');
      return;
    }
    setSavingBind(true);
    try {
      await apiFetch(`/api/bridges/${bridgeProvider}/bind`, {
        method: 'POST',
        body: JSON.stringify({ channel: ch, account: acct, conv_url: bindForm.conv_url.trim() }),
      });
      notify(`${bindForm.isRebind ? '已换绑' : '已新增绑定'} ${ch} → ${acct}`, 'success');
      setBindFormOpen(false);
      await loadPool(activePool);
      onRefreshOverview();
    } catch (err) {
      notify(`保存绑定失败: ${err.message}`, 'error');
    } finally {
      setSavingBind(false);
    }
  }

  useEffect(() => {
    if (refreshTick > 0 && activePool) {
      loadPool(activePool, { silent: true });
    }
  }, [refreshTick, activePool]);

  async function startAutoLoginFlow(acct, acctEmail = '', platform = '', customUrl = '') {
    const plat = platform || (activePool === 'google-media' ? 'colab' : activePool);
    const key = `${plat}:${acct}`;
    setStartingFlowKey(key);
    try {
      const payload = { pool: activePool, account: acct, platform: plat, target: 'recovery' };
      if (acctEmail && acctEmail !== '-') payload.email = String(acctEmail).trim();
      if (customUrl) payload.url = customUrl;
      const res = await apiFetch('/api/pools/remote-desktop/login-flow/start', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      if (onOpenRemoteDesktop) {
        onOpenRemoteDesktop({
          target: res?.target || 'recovery',
          session: res?.session || null,
          flow: res?.flow || null,
          pool: activePool,
          account: acct,
          platform: plat,
        });
      } else {
        setRemoteDesktopTarget(res?.target || 'recovery');
        setRemoteDesktopOpen(true);
      }
      notify(`已发起 ${plat} 自动登录/验证: ${acct}`, 'success');
    } catch (e) {
      notify(`发起自动登录失败: ${e.message}`, 'error');
    } finally {
      setStartingFlowKey('');
    }
  }

  async function openAccountInRemoteDesktop(acct, acctEmail = '', customUrl = '') {
    setOpeningAcct(acct);
    try {
      const payload = { target: 'recovery' };
      if (acctEmail && acctEmail !== '-') payload.email = String(acctEmail).trim();
      if (customUrl) payload.url = customUrl;
      const res = await apiFetch(
        `/api/pools/${encodeURIComponent(activePool)}/account/${encodeURIComponent(acct)}/open`,
        { method: 'POST', body: JSON.stringify(payload) },
      );
      if (onOpenRemoteDesktop) {
        onOpenRemoteDesktop({
          target: res?.target || 'recovery',
          session: res?.session || null,
          flow: res?.flow || null,
          pool: activePool,
          account: acct,
          platform: res?.flow?.platform || (activePool === 'antigravity' ? 'google_account' : (activePool === 'google-media' ? 'colab' : activePool)),
        });
      } else {
        setRemoteDesktopTarget(res?.target || 'recovery');
        setRemoteDesktopOpen(true);
      }
      const roNote = res?.session?.cloned_readonly ? '（原桥接Chrome运行中，已以只读镜像打开）' : '';
      const modeNote = res?.reused
        ? '已聚焦到已登录浏览器窗口'
        : (res?.flow ? '已启动：先登录邮箱 -> 打开网页 -> 自动完成登录并保持开启' : '已在远程桌面打开');
      notify(`${modeNote}: ${activePool}/${acct} ${roNote}`, 'success');
    } catch (e) {
      notify(`打开账号失败: ${e.message}`, 'error');
    } finally {
      setOpeningAcct('');
    }
  }


  async function initSocialBase() {
    setSocialBusyKey('init-base');
    try {
      const res = await apiFetch('/api/pools/social-mobile/init-base', { method: 'POST', body: '{}' });
      notify(res?.created ? '✅ Golden Read-Only 手机镜像底座初始化完成' : 'Golden Read-Only 手机镜像底座已就绪', 'success');
      await loadPool('social-mobile');
      onRefreshOverview();
    } catch (e) {
      notify(`初始化底座失败: ${e.message}`, 'error');
    } finally {
      setSocialBusyKey('');
    }
  }

  async function freezeAllSocialSlots() {
    setSocialBusyKey('freeze-all');
    try {
      const res = await apiFetch('/api/pools/social-mobile/freeze-all', { method: 'POST', body: '{}' });
      notify(`❄️ 已冻结保活 ${res?.count ?? 0} 台在线手机（CPU 降至 0%）`, 'success');
      await loadPool('social-mobile');
      onRefreshOverview();
    } catch (e) {
      notify(`一键冻结失败: ${e.message}`, 'error');
    } finally {
      setSocialBusyKey('');
    }
  }

  async function openSocialDiscoverModal() {
    setSocialDiscoverModal({ open: true, loading: true, importing: false, items: [], selected: [] });
    try {
      const res = await apiFetch('/api/pools/social-mobile/discover-local');
      const items = Array.isArray(res?.items) ? res.items : [];
      const defaultSel = items
        .map((it, idx) => (!it.already_imported ? idx : -1))
        .filter((idx) => idx >= 0);
      setSocialDiscoverModal({ open: true, loading: false, importing: false, items, selected: defaultSel });
    } catch (e) {
      notify(`扫描本机社媒配置失败: ${e.message}`, 'error');
      setSocialDiscoverModal({ open: false, loading: false, importing: false, items: [], selected: [] });
    }
  }

  async function confirmImportSocialLocal() {
    const picked = socialDiscoverModal.selected.map((i) => socialDiscoverModal.items[i]).filter(Boolean);
    if (!picked.length) {
      notify('请至少选择一个账号导入', 'warning');
      return;
    }
    setSocialDiscoverModal((p) => ({ ...p, importing: true }));
    try {
      const res = await apiFetch('/api/pools/social-mobile/import-local', {
        method: 'POST',
        body: JSON.stringify({ selections: picked }),
      });
      notify(`已导入 ${res?.count ?? 0} 个隔离社媒手机槽位`, 'success');
      setSocialDiscoverModal({ open: false, loading: false, importing: false, items: [], selected: [] });
      await loadPool('social-mobile');
      onRefreshOverview();
    } catch (e) {
      notify(`导入失败: ${e.message}`, 'error');
      setSocialDiscoverModal((p) => ({ ...p, importing: false }));
    }
  }

  async function installSocialAppPrompt(acct) {
    const apkPath = window.prompt(`为 ${acct.name} 安装目标 App：
留空自动安装服务器缓存的 ${acct.platform_label || acct.platform} APK/XAPK；也可填入服务器本地 APK/XAPK 路径：`, '');
    if (apkPath === null) return;
    setSocialBusyKey(`${acct.name}:install`);
    try {
      const res = await apiFetch(`/api/pools/social-mobile/account/${encodeURIComponent(acct.name)}/install-app`, {
        method: 'POST',
        body: JSON.stringify({ apk_path: apkPath.trim() }),
      });
      notify(`✅ 已为 ${acct.name} 安装 ${(res?.installed || []).join(', ') || 'App'}`, 'success');
      await loadPool('social-mobile');
    } catch (e) {
      notify(`安装 App 失败: ${e.message}`, 'error');
    } finally {
      setSocialBusyKey('');
    }
  }

  async function rebindSocialProxyPrompt(acct) {
    const rawPort = window.prompt(`为 ${acct.name} 换绑专属 Clash 端口（当前 :${acct.proxy_port || '自动'}，输入新端口号如 17905，留空自动挑选未占用端口）：`, String(acct.proxy_port || ''));
    if (rawPort === null) return;
    const pNum = rawPort.trim() ? Number(rawPort.trim()) : 0;
    if (rawPort.trim() && (!Number.isFinite(pNum) || pNum <= 0)) {
      notify('请输入有效数字端口号', 'error');
      return;
    }
    setSocialBusyKey(`${acct.name}:rebind`);
    try {
      const res = await apiFetch(`/api/pools/social-mobile/account/${encodeURIComponent(acct.name)}/rebind-proxy`, {
        method: 'POST',
        body: JSON.stringify({ proxy_port: pNum }),
      });
      notify(`✅ ${acct.name} 已透明切换出口节点 -> :${res.proxy_port}${res.exit_ip ? ` (IP ${res.exit_ip})` : ''}`, 'success');
      await loadPool('social-mobile');
    } catch (e) {
      notify(`换绑代理失败: ${e.message}`, 'error');
    } finally {
      setSocialBusyKey('');
    }
  }

  async function injectSocialGmail(acct) {
    if (!acct?.name) return;
    setSocialBusyKey(`${acct.name}:inject-gmail`);
    try {
      const res = await apiFetch(`/api/pools/social-mobile/account/${encodeURIComponent(acct.name)}/inject-gmail`, {
        method: 'POST',
        body: '{}',
      });
      notify(
        `✅ 已将 ${res?.email || acct.email} 固化 Gmail 登录态注入 ${acct.name} 手机 Chrome（${res?.cookie_count ?? 0} 条 Cookie · 端口 :${res?.proxy_port || acct.proxy_port || '-'}）`,
        'success',
      );
      await loadPool('social-mobile');
      onRefreshOverview();
    } catch (e) {
      notify(`注入固化 Gmail 失败: ${e.message}`, 'error');
    } finally {
      setSocialBusyKey('');
    }
  }

  async function importSealedGmailsToSocial({ emails = [], slot = '', platform = 'youtube', deviceTemplate = '', launchAndInject = false } = {}) {
    setStartingImportSlot(slot || '__all__');
    try {
      const res = await apiFetch('/api/pools/social-mobile/import-sealed-gmails', {
        method: 'POST',
        body: JSON.stringify({
          emails,
          ...(slot ? { accounts: [slot] } : {}),
          platform: platform || 'youtube',
          device_template: deviceTemplate || '',
          only_sealed: true,
          launch_and_inject: Boolean(launchAndInject),
          skip_existing: true,
        }),
      });
      const impCnt = Number(res?.count ?? res?.imported?.length ?? 0);
      const skipCnt = Array.isArray(res?.skipped) ? res.skipped.length : 0;
      const failCnt = Array.isArray(res?.failed) ? res.failed.length : 0;
      const injCnt = Array.isArray(res?.injected) ? res.injected.length : 0;
      const parts = [`已导入 ${impCnt} 个 ${res?.platform_label || platform} 隔离手机槽位`];
      if (injCnt > 0) parts.push(`已立即注入 ${injCnt} 台 Chrome 登录态`);
      if (skipCnt > 0) parts.push(`跳过已在池 ${skipCnt} 个`);
      if (failCnt > 0) {
        const firstErr = res?.failed?.[0]?.reason || '';
        parts.push(`失败 ${failCnt} 个${firstErr ? ` (${firstErr})` : ''}`);
      }
      notify(parts.join(' · '), impCnt > 0 ? 'success' : (failCnt > 0 ? 'error' : 'info'));
      await loadPool('social-mobile');
      onRefreshOverview();
      if (launchAndInject && Array.isArray(res?.imported) && res.imported.length === 1) {
        setRemoteDesktopTarget(`emulator:${res.imported[0]}`);
        setRemoteDesktopOpen(true);
      }
    } catch (e) {
      notify(`从已固化 Gmail 导入社媒手机池失败: ${e.message}`, 'error');
    } finally {
      setStartingImportSlot('');
    }
  }

  async function saveSocialCredentialsModal(e) {
    e.preventDefault();
    const acct = socialCredModal.account;
    if (!acct) return;
    setSocialCredModal((p) => ({ ...p, saving: true }));
    try {
      const payload = {
        email: socialCredModal.email.trim(),
        phone: socialCredModal.phone.trim(),
        handle: socialCredModal.handle.trim(),
        note: socialCredModal.note.trim(),
      };
      if (socialCredModal.password) payload.password = socialCredModal.password;
      if (socialCredModal.totp_secret) payload.totp_secret = socialCredModal.totp_secret.trim();
      await apiFetch(`/api/pools/social-mobile/account/${encodeURIComponent(acct.name)}/credentials-update`, {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      notify(`已更新 ${acct.name} 社媒凭据与绑定信息`, 'success');
      setSocialCredModal({ open: false, account: null, email: '', phone: '', handle: '', password: '', totp_secret: '', note: '', saving: false });
      await loadPool('social-mobile');
    } catch (err) {
      notify(`保存凭据失败: ${err.message}`, 'error');
      setSocialCredModal((p) => ({ ...p, saving: false }));
    }
  }

  async function handoffToRemoteDesktop(acct, acctEmail = '') {
    if (activePool === 'antigravity') {
      await startAutoLoginFlow(acct, acctEmail, 'antigravity');
      return;
    }
    const alreadyRunning = reloginJobs.some(
      (x) => x && x.pool === activePool && x.account === acct && x.status === 'running'
    );
    if (alreadyRunning) {
      setTimeout(() => reloginPanelRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' }), 80);
      return;
    }
    if (WEB_POOLS.includes(activePool)) {
      await startRelogin(acct, 'auto', acctEmail);
      return;
    }
    setRemoteDesktopTarget('display0');
    setRemoteDesktopOpen(true);
    await startRelogin(acct, 'interactive', acctEmail);
  }

  async function startRelogin(acct, mode = reloginMode, acctEmail = '') {
    if (activePool === 'antigravity') {
      await startAutoLoginFlow(acct, acctEmail, 'antigravity');
      return;
    }
    if (activePool === 'workbuddy' && mode === 'local_oauth') {
      await startWorkbuddyOAuth({
        email: acctEmail && acctEmail !== '-' ? acctEmail : '',
        account: acct,
        note: `列表重登 (${acct})`,
      });
      return;
    }
    if (WEB_POOLS.includes(activePool) && mode === 'local_browser') {
      await launchLocalChromeLoginPopup(acct, acctEmail && acctEmail !== '-' ? acctEmail : '');
      return;
    }
    if (WEB_POOLS.includes(activePool) && mode === 'interactive') {
      setRemoteDesktopTarget('display0');
      setRemoteDesktopOpen(true);
    }
    setReloginStarting(acct);
    try {
      const res = await apiFetch(`/api/pools/${encodeURIComponent(activePool)}/account/${encodeURIComponent(acct)}/relogin`, {
        method: 'POST',
        body: JSON.stringify({ mode }),
      });
      upsertReloginJob(res.job);
      setTimeout(() => reloginPanelRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' }), 80);
      notify(`已启动 ${acct} 智能重登（如停在最后人机/密码验证将自动展开操作画面）`, 'info');
    } catch (e) {
      notify(`启动重登失败: ${e.message}`, 'error');
    } finally {
      setReloginStarting('');
    }
  }

  useEffect(() => {
    if (!wbOauthSession || wbOauthSession.status !== 'waiting') return undefined;
    let cancelled = false;
    const timer = setInterval(async () => {
      try {
        const res = await apiFetch(`/api/pools/workbuddy/oauth/${encodeURIComponent(wbOauthSession.session_id)}`);
        if (cancelled || !res?.session) return;
        const s = res.session;
        setWbOauthSession(s);
        if (s.status !== 'waiting') {
          clearInterval(timer);
          if (s.status === 'succeeded') {
            setAddOpen(false);
            setWbOauthForm({ email: '', note: '' });
            const portTxt = s.proxy_port ? `（专属端口 :${s.proxy_port}）` : '';
            if (s.target_mismatch) {
              notify(
                `⚠️ 捕获登录为 ${s.account || s.email}，与目标 ${s.target_account || s.requested_email} 不一致（当前浏览器 Cookie 已登录前者），请改用无痕窗口打开登录链接`,
                'warning'
              );
            } else if (s.import_mode === 'refreshed_valid') {
              notify(
                `🔄 ${s.account || s.email} 原先已在有效池中，仅刷新了凭证，总有效数未+1${portTxt}。加新号请复制链接到无痕窗口登录`,
                'warning'
              );
            } else if (s.import_mode === 'activated_existing') {
              notify(`✅ ${s.account || s.email} 重登并探活通过，已从失效状态恢复入有效池${portTxt}`, 'success');
            } else {
              notify(`✅ 新账号 ${s.account || s.email} 登录并探活通过，已新增加入共享池${portTxt}`, 'success');
            }
            await loadPool('workbuddy');
            onRefreshOverview();
          } else if (s.status === 'probe_failed') {
            setAddOpen(false);
            setWbOauthForm({ email: '', note: '' });
            notify(
              `已捕获 ${s.email} 登录凭证，但官方探活返回 ${s.probe_state || '403'}（见上方提示卡片）`,
              'warning'
            );
            await loadPool('workbuddy');
            onRefreshOverview();
          } else if (s.status === 'expired') {
            notify('本次 WorkBuddy 网页登录已超时（5 分钟），可重新点击跳转获取新链接', 'warning');
          } else if (s.status === 'failed') {
            notify(`WorkBuddy 授权捕获失败: ${s.error || '未知错误'}`, 'error');
          }
        }
      } catch {
        // ignore transient poll errors
      }
    }, 1500);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [wbOauthSession?.session_id, wbOauthSession?.status]);

  const runningPoolToolSig = poolToolJobs
    .filter((x) => x?.job?.status === 'running')
    .map((x) => x.job.job_id)
    .join(',');

  useEffect(() => {
    if (!runningPoolToolSig) return undefined;
    let cancelled = false;
    let inFlight = false;
    const pollAll = async () => {
      if (inFlight) return;
      const runningList = poolToolJobsRef.current.filter((x) => x?.job?.status === 'running');
      if (!runningList.length) return;
      inFlight = true;
      try {
      if (!runningList.length) return;
      const settled = await Promise.all(
        runningList.map(async (item) => {
          try {
            return { item, res: await apiFetch(item.pollUrl), err: null };
          } catch (err) {
            return { item, res: null, err };
          }
        })
      );
      if (cancelled) return;
      let shouldRefreshPool = '';
      for (const entry of settled) {
        const { item, res, err } = entry;
        if (err) {
          if (err?.status === 404) {
            const lostMsg = '后台服务已重启，该任务及 :98 窗口已重置，请点击「重新尝试」';
            upsertPoolToolJob({
              ...item,
              job: {
                ...(item.job || {}),
                status: 'error',
                handoff_required: false,
                handoff_phase: 'done',
                error: lostMsg,
                logs: [...((item.job && item.job.logs) || []), `⚠️ ${lostMsg}`],
              },
            });
            notify(`⚠️ [${item.targetPool || activePool}] ${item.targetLabel || '任务'} 已因后台服务重启中断`, 'warning');
          }
          continue;
        }
        if (!res?.job) continue;
        const j = res.job;
        upsertPoolToolJob({ ...item, job: j });
        if (j.status === 'running' && j.handoff_phase === 'queued') {
          poolToolHandoffNotifiedRef.current = '';
        }
        if (j.status === 'running' && j.handoff_required && j.handoff_phase === 'waiting_human') {
          const hk = `${j.job_id}:${j.handoff_reason}`;
          if (poolToolHandoffNotifiedRef.current !== hk) {
            poolToolHandoffNotifiedRef.current = hk;
            setTimeout(() => {
              const el = document.getElementById(`pool-tool-job-${j.job_id}`) || poolToolPanelRef.current;
              el?.scrollIntoView({ behavior: 'smooth', block: 'center' });
            }, 80);
            notify(`👇 ${j.handoff_account || item.targetLabel || '任务'} 需要人工确认：${j.handoff_reason || '请在下方画面点击确认'}`, 'warning');
          }
        }
        if (j.status !== 'running') {
          setBatchHarvestingChrome(false);
          shouldRefreshPool = item.targetPool || activePool;
          if (j.status === 'done') {
            if (item.kind === 'import') {
              const failN = j.failed_count || j.error_count || 0;
              const allOk = (j.ok_count || 0) > 0 && failN === 0;
              const partOk = (j.ok_count || 0) > 0 && failN > 0;
              notify(
                allOk
                  ? `✅ [${shouldRefreshPool}] ${item.targetLabel || ''} 固化登录成功（在线 ${j.ok_count}/${j.total || 0}）`
                  : partOk
                  ? `⚠️ [${shouldRefreshPool}] 部分激活（在线 ${j.ok_count}/${j.total || 0} · 失败 ${failN}）${j.error ? `：${j.error}` : ''}`
                  : `❌ [${shouldRefreshPool}] ${item.targetLabel || ''} 未激活成功（在线 ${j.ok_count || 0}/${j.total || 0}）${j.error ? `：${j.error}` : ''}`,
                allOk ? 'success' : (partOk ? 'warning' : 'error')
              );
            } else {
              const r = j.result || {};
              notify(
                `✅ ThinkBook Chrome 采集完成：扫描 ${r.total_scanned ?? 0} 轮廓 · 导入/保留 ${r.imported_count ?? j.imported_count ?? 0} · 清理空壳 ${r.shells_cleaned ?? 0}`,
                'success'
              );
            }
          } else if (j.status === 'cancelled') {
            notify(`已取消 [${shouldRefreshPool}] ${item.targetLabel || '任务'}`, 'warning');
          } else {
            notify(`任务失败: ${j.error || '未知错误'}`, 'error');
          }
        }
      }
      if (shouldRefreshPool) {
        await loadPool(shouldRefreshPool);
        onRefreshOverview();
      }
      } finally {
        inFlight = false;
      }
    };
    const timer = setInterval(pollAll, 550);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [runningPoolToolSig, activePool, upsertPoolToolJob]);

  const runningReloginSig = reloginJobs
    .filter((j) => j?.status === 'running')
    .map((j) => j.job_id)
    .join(',');

  useEffect(() => {
    if (!runningReloginSig) return undefined;
    let cancelled = false;
    const pollRelogins = async () => {
      const runningList = reloginJobs.filter((j) => j?.status === 'running');
      if (!runningList.length) return;
      const settled = await Promise.all(
        runningList.map(async (rj) => {
          try {
            return {
              rj,
              res: await apiFetch(`/api/pools/${encodeURIComponent(rj.pool)}/relogin/${encodeURIComponent(rj.job_id)}`),
              err: null,
            };
          } catch (err) {
            return { rj, res: null, err };
          }
        })
      );
      if (cancelled) return;
      let finishedPool = '';
      for (const entry of settled) {
        const { rj, res, err } = entry;
        if (err) {
          if (err?.status === 404) {
            const lostMsg = '后台服务已重启，该重登任务已中断，请重新点击「重登」';
            upsertReloginJob({
              ...rj,
              status: 'failed',
              handoff_required: false,
              handoff_phase: 'done',
              error: lostMsg,
              log_lines: [...(rj.log_lines || []), `[relogin] ⚠️ ${lostMsg}`],
            });
            notify(`⚠️ ${rj.account} 重登任务因服务重启中断`, 'warning');
          }
          continue;
        }
        if (!res?.job) continue;
        const j = res.job;
        upsertReloginJob(j);
        if (j.status === 'running' && j.handoff_phase === 'queued') {
          reloginHandoffNotifiedRef.current = '';
        }
        if (j.status === 'running' && j.handoff_required && (j.handoff_phase || 'waiting_human') === 'waiting_human') {
          const hk = `${j.job_id}:${j.handoff_reason}`;
          if (reloginHandoffNotifiedRef.current !== hk) {
            reloginHandoffNotifiedRef.current = hk;
            setTimeout(() => {
              const el = document.getElementById(`relogin-job-${j.job_id}`) || reloginPanelRef.current;
              el?.scrollIntoView({ behavior: 'smooth', block: 'center' });
            }, 80);
            notify(`👇 ${j.account} 需要最后一步操作：${j.handoff_reason || '请在下方画面点击或输入'}`, 'warning');
          }
        }
        if (j.status !== 'running') {
          finishedPool = j.pool || activePool;
          if (j.status === 'succeeded') {
            notify(`✅ ${j.account} 重新登录成功`, 'success');
          } else if (j.error_code === 'google_qr_verify') {
            openAndroidRecoveryPanel(j.verify_url || '', j.account || '');
            notify(`${j.account} 触发 Google 扫码发短信验证 (g.co/verify)，已打开模拟器恢复面板`, 'warning');
          } else if (j.status === 'needs_manual') {
            notify(`${j.account} 需要人工验证码/过盾确认，请在下方点击「切桌面交互并打开远程桌面」或「本机 Chrome 登录并采集」`, 'warning');
          } else {
            notify(`❌ ${j.account} 重登失败 (exit=${j.exit_code})`, 'error');
          }
        }
      }
      if (finishedPool) {
        await loadPool(finishedPool);
        onRefreshOverview();
      }
    };
    const timer = setInterval(pollRelogins, 600);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [runningReloginSig, activePool, reloginJobs, upsertReloginJob]);

  async function sendPoolToolHandoffAction(item, kind, emailAddr, target = 'recovery', extraPayload = {}) {
    const jid = item?.job?.job_id;
    const tPool = item?.targetPool || activePool;
    if (item?.kind === 'import' && jid && tPool) {
      try {
        const domRes = await apiFetch(
          `/api/pools/${encodeURIComponent(tPool)}/import-sealed-gmails/${encodeURIComponent(jid)}/handoff-action`,
          { method: 'POST', body: JSON.stringify({ kind, ...(extraPayload || {}) }) }
        );
        if (kind === 'ban_and_next' || kind === 'skip_and_next') {
          if (domRes?.ok) {
            notify(domRes.message || '已切换至下一个账号', kind === 'ban_and_next' ? 'warning' : 'info');
            loadPool(tPool);
            onRefreshOverview();
          } else {
            notify(domRes?.error || '跳过当前账号失败', 'error');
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
          notify(domRes?.error || '尚未检测到登录完成，交互窗口将继续为您保持', 'warning');
          return;
        }
        if (domRes && domRes.ok === false && !domRes.fallback_x11) {
          notify(domRes.error || '浏览器 DOM 填充未生效', 'warning');
          return;
        }
      } catch (e) {
        if (kind === 'ban_and_next' || kind === 'skip_and_next') {
          notify(`操作失败: ${e.message}`, 'error');
          return;
        }
      }
    }
    if (kind === 'complete') {
      notify('请在画面完成登录后再次点检测，或等待自动续接保存', 'info');
      return;
    }
    return sendReloginSecretToDesktop(kind, emailAddr, target);
  }

  async function sendReloginSecretToDesktop(kind, emailAddr, target = 'recovery') {
    try {
      let text = '';
      const isPlaceholder = (v) => {
        const t = String(v || '').trim();
        return !t || /^[—–\-*/?.·~|]+$/.test(t) || /^(none|null|n\/a|na|无|空|未设置|未知|tbd)$/i.test(t);
      };
      if (kind === 'enter') {
        const r = await apiFetch('/api/pools/remote-desktop/input', {
          method: 'POST',
          body: JSON.stringify({ target, event: { type: 'key', key: 'Return' } }),
        });
        if (r && r.ok === false) throw new Error(r.error || '发送回车失败');
        notify('已发送回车键', 'success');
        return;
      }
      if (kind === 'email') {
        text = String(emailAddr || '').trim();
      } else if (kind === 'password') {
        const rev = await apiFetch('/api/emails/reveal', { method: 'POST', body: JSON.stringify({ email: emailAddr }) });
        const cand = String(rev?.secrets?.password || rev?.secrets?.password_alt || '');
        text = isPlaceholder(cand) ? '' : cand;
      } else if (kind === 'totp') {
        const det = await apiFetch(`/api/emails/detail?email=${encodeURIComponent(emailAddr)}`);
        text = String(det?.email?.totp?.code || '').trim();
      }
      if (!text) {
        notify(`未找到 ${emailAddr || '该账号'} 有效的${kind === 'password' ? '密码' : kind === 'totp' ? '2FA 动态码' : '邮箱'}（占位符已拦截）`, 'warning');
        return;
      }
      const inpRes = await apiFetch('/api/pools/remote-desktop/input', {
        method: 'POST',
        body: JSON.stringify({ target, event: { type: 'type_exact', text, press_enter: true } }),
      });
      if (inpRes && inpRes.ok === false) {
        throw new Error(inpRes.error || '远端桌面输入未生效');
      }
      notify(`✅ 已自动填入${kind === 'password' ? '密码' : kind === 'totp' ? ` 2FA (${text})` : '邮箱'}并回车`, 'success');
    } catch (err) {
      notify(`自动填入失败: ${err.message}`, 'error');
    }
  }

  async function cancelReloginJob(poolName, jobId) {
    if (!poolName || !jobId) return;
    try {
      const res = await apiFetch(`/api/pools/${encodeURIComponent(poolName)}/relogin/${encodeURIComponent(jobId)}/cancel`, {
        method: 'POST',
        body: '{}',
      });
      if (res?.job) upsertReloginJob(res.job);
    } catch {}
  }

  async function unbindChannel(provider, channel) {
    try {
      await apiFetch(`/api/bridges/${provider}/unbind`, { method: 'POST', body: JSON.stringify({ channel }) });
      notify(`已解除通道 ${channel} 绑定`, 'success');
      await loadPool(activePool);
      onRefreshOverview();
    } catch (e) {
      notify(`解绑失败: ${e.message}`, 'error');
    }
  }

  const accounts = useMemo(() => {
    const q = search.trim().toLowerCase();
    const rows = (detail?.accounts || []).filter((a) => {
      const matchText = !q || a.name.toLowerCase().includes(q) || a.email.toLowerCase().includes(q) || (a.username || '').toLowerCase().includes(q) || (a.handle || '').toLowerCase().includes(q) || (a.phone || '').toLowerCase().includes(q) || (a.platform_label || '').toLowerCase().includes(q) || (a.device_model || '').toLowerCase().includes(q) || (a.note || '').toLowerCase().includes(q) || (a.detail || '').toLowerCase().includes(q) || (a.custom_group || '').toLowerCase().includes(q);
      if (!matchText) return false;
      if (statusFilter !== 'all' && (a.group || 'valid') !== statusFilter) return false;
      if (activePool === 'antigravity' && agyGroupFilter !== 'all') {
        const cg = a.custom_group || '';
        if (agyGroupFilter === '__ungrouped__') {
          if (cg) return false;
        } else if (cg !== agyGroupFilter) {
          return false;
        }
      }

      const quota = a.quota || {};
      if (quotaFilter === 'manual' && !quota.manual) return false;
      if (quotaFilter === 'derived' && (quota.manual || !(quota.has_usage_data || (quota.turns_24h || 0) > 0 || (quota.quota_hits_24h || 0) > 0))) return false;
      if (quotaFilter === 'low') {
        const remVal = quota.remaining ?? quota.percent_remaining;
        if (remVal === null || remVal === undefined) return false;
        if (Number(remVal) > 10) return false;
      }
      if (quotaFilter === 'abnormal') {
        const abnormal = ABNORMAL_STATUSES.includes(a.status) || a.group === 'invalid' || a.group === 'limited';
        if (!abnormal) return false;
      }
      if (quotaFilter === 'used7d' && !a.usage_7d?.used_in_7d) return false;
      if (quotaFilter === 'unused7d' && a.usage_7d?.used_in_7d) return false;
      if (activePool === 'google-media' && mediaDomainFilter !== 'all') {
        const ml = a.media_locks || {};
        if (mediaDomainFilter === 'video_live' && !ml.flow_locked) return false;
        if (mediaDomainFilter === 'audio_pro' && !['Ultra 20x', 'Pro', 'Pro (18m Pending)', 'Plus'].includes(a.plan || '')) return false;
        if (mediaDomainFilter === 'colab_live' && !ml.colab_locked) return false;
        if (mediaDomainFilter === 'colab_needs_login' && ml.colab_locked) return false;
        if (mediaDomainFilter === 'kaggle_claimed' && !(ml.kaggle_locked || ml.kaggle_phone_verified)) return false;
        if (mediaDomainFilter === 'kaggle_gpu' && !(ml.kaggle_locked || ml.kaggle_phone_verified)) return false;
        if (mediaDomainFilter === 'kaggle_needs_login' && (ml.kaggle_locked || ml.kaggle_phone_verified || ml.kaggle_banned)) return false;
        if (mediaDomainFilter === 'kaggle_banned' && !ml.kaggle_banned) return false;
        if (mediaDomainFilter === 'sso_ready' && !(ml.gmail_sid || a.sso_anchor?.seal_level === 'sealed')) return false;
      }
      if (activePool === 'social-mobile' && socialPlatformFilter !== 'all') {
        if (socialPlatformFilter === 'hot_warm') {
          if (!['running', 'paused'].includes(a.container_state)) return false;
        } else if (a.platform !== socialPlatformFilter) {
          return false;
        }
      }
      return true;
    });
    if (accountSort === 'default') return rows;

    const num = (v, fallback = 0) => {
      const n = Number(v);
      return Number.isFinite(n) ? n : fallback;
    };
    const statusRank = {
      valid: 0, ok: 0, active: 0,
      limited: 1, cooldown: 1, quota: 1,
      invalid: 2, logged_out: 2, auth_401: 2, auth_403: 2, pending_login: 2,
      disabled: 3,
    };
    const sorted = [...rows];
    sorted.sort((a, b) => {
      const aq = a.quota || {};
      const bq = b.quota || {};
      if (accountSort === 'name') return naturalCompare(a.name || '', b.name || '');
      if (accountSort === 'status') {
        const av = statusRank[a.group || a.status] ?? 9;
        const bv = statusRank[b.group || b.status] ?? 9;
        return av - bv || naturalCompare(a.name || '', b.name || '');
      }
      if (accountSort === 'used') {
        return num(bq.used, -1) - num(aq.used, -1) || naturalCompare(a.name || '', b.name || '');
      }
      if (accountSort === 'remaining') {
        const ar = aq.remaining ?? aq.percent_remaining;
        const br = bq.remaining ?? bq.percent_remaining;
        if (ar === null || ar === undefined) return 1;
        if (br === null || br === undefined) return -1;
        return num(ar) - num(br) || naturalCompare(a.name || '', b.name || '');
      }
      if (accountSort === 'usage7d_time') {
        const au = a.usage_7d || {};
        const bu = b.usage_7d || {};
        return (
          num(bu.primary_sec_7d ?? bu.mounted_sec_7d ?? bu.active_sec_7d, -1) - num(au.primary_sec_7d ?? au.mounted_sec_7d ?? au.active_sec_7d, -1)
          || num(bu.used_pct_7d ?? bu.quota_share_pct_7d, -1) - num(au.used_pct_7d ?? au.quota_share_pct_7d, -1)
          || naturalCompare(a.name || '', b.name || '')
        );
      }
      if (accountSort === 'usage7d_pct') {
        const au = a.usage_7d || {};
        const bu = b.usage_7d || {};
        return (
          num(bu.used_pct_7d ?? bu.quota_share_pct_7d, -1) - num(au.used_pct_7d ?? au.quota_share_pct_7d, -1)
          || num(bu.quota_share_pct_7d, -1) - num(au.quota_share_pct_7d, -1)
          || num(bu.primary_sec_7d ?? bu.mounted_sec_7d, -1) - num(au.primary_sec_7d ?? au.mounted_sec_7d, -1)
          || naturalCompare(a.name || '', b.name || '')
        );
      }
      if (accountSort === 'usage7d_calls') {
        const au = a.usage_7d || {};
        const bu = b.usage_7d || {};
        return (
          num(bu.calls_7d ?? bu.switches_7d, -1) - num(au.calls_7d ?? au.switches_7d, -1)
          || num(bu.primary_sec_7d, -1) - num(au.primary_sec_7d, -1)
          || naturalCompare(a.name || '', b.name || '')
        );
      }
      if (accountSort === 'turns24h') {
        return num(bq.turns_24h) - num(aq.turns_24h) || naturalCompare(a.name || '', b.name || '');
      }
      if (accountSort === 'last_ok') {
        return num(bq.last_ok || b.last_ok) - num(aq.last_ok || a.last_ok) || naturalCompare(a.name || '', b.name || '');
      }
      return 0;
    });
    return sorted;
  }, [detail, search, statusFilter, quotaFilter, accountSort, activePool, mediaDomainFilter, agyGroupFilter, socialPlatformFilter]);
  const sum = detail?.summary || {};
  const summaryValid = sum.valid ?? sum.ok ?? 0;
  const summaryLimited = sum.limited ?? sum.cooldown ?? 0;
  const summaryInvalid = sum.invalid_group ?? sum.invalid ?? 0;
  const summaryDisabled = sum.disabled ?? 0;

  const selectableAccounts = accounts.filter((a) => a.mode !== 'system');
  const allVisibleSelected = selectableAccounts.length > 0 && selectableAccounts.every((a) => selectedAccounts.has(a.name));
  const someVisibleSelected = selectableAccounts.some((a) => selectedAccounts.has(a.name));

  function toggleAccountSelected(name, rowIdx = -1, shiftKey = false) {
    setSelectedAccounts((prev) => {
      const next = new Set(prev);
      if (shiftKey && rowIdx >= 0 && lastSelectedAgyIdxRef.current >= 0) {
        const lo = Math.min(lastSelectedAgyIdxRef.current, rowIdx);
        const hi = Math.max(lastSelectedAgyIdxRef.current, rowIdx);
        const shouldAdd = !prev.has(name);
        for (let i = lo; i <= hi; i += 1) {
          const item = accounts[i];
          if (item && item.mode !== 'system') {
            if (shouldAdd) next.add(item.name);
            else next.delete(item.name);
          }
        }
      } else {
        if (next.has(name)) next.delete(name);
        else next.add(name);
      }
      return next;
    });
    if (rowIdx >= 0) lastSelectedAgyIdxRef.current = rowIdx;
  }

  function toggleSelectAllVisible() {
    setSelectedAccounts((prev) => {
      const next = new Set(prev);
      if (allVisibleSelected) {
        selectableAccounts.forEach((a) => next.delete(a.name));
      } else {
        selectableAccounts.forEach((a) => next.add(a.name));
      }
      return next;
    });
  }

  function fmtQuotaNum(v) {
    if (v === null || v === undefined || v === '') return '-';
    const n = Number(v);
    if (!Number.isFinite(n)) return String(v);
    return Number.isInteger(n) ? String(n) : String(Number(n.toFixed(2)));
  }

  async function refreshWorkbuddyCredits(acct = '') {
    setCreditsBusy(acct || '__all__');
    try {
      const res = await apiFetch('/api/pools/workbuddy/credits/refresh', {
        method: 'POST',
        body: JSON.stringify(acct ? { account: acct } : {}),
      });
      await loadPool('workbuddy');
      const firstErr = res?.errors?.[0];
      const errDetail = firstErr ? `${firstErr.account || ''}${firstErr.error ? `: ${firstErr.error}` : ''}` : '';
      if (acct && (res?.refreshed || 0) === 0 && (res?.failed || 0) > 0) {
        notify(`${acct} 积分刷新失败: ${firstErr?.error || '请求异常'}`, 'error');
      } else {
        notify(
          acct
            ? `${acct} 积分已刷新：剩 ${fmtQuotaNum(res?.total_remaining)} / ${fmtQuotaNum(res?.total_capacity)}`
            : `已刷新 ${res?.refreshed || 0} 个账号官方积分（可用 ${fmtQuotaNum(res?.total_remaining)} / ${fmtQuotaNum(res?.total_capacity)}）${res?.failed ? `，失败 ${res.failed} 个${errDetail ? ` (${errDetail})` : ''}` : ''}`,
          res?.failed && !res?.refreshed ? 'error' : res?.failed ? 'warning' : 'success',
        );
      }
    } catch (err) {
      notify(`刷新 WorkBuddy 积分失败: ${err.message}`, 'error');
    } finally {
      setCreditsBusy('');
    }
  }

  async function refreshPoolCredits(poolName, acct = '') {
    const pName = String(poolName || activePool || '').trim();
    if (!pName) return;
    if (pName === 'workbuddy') return refreshWorkbuddyCredits(acct);
    if (pName === 'antigravity') return refreshAntigravityQuotas(acct);
    setCreditsBusy(acct || '__all__');
    try {
      const res = await apiFetch(`/api/pools/${encodeURIComponent(pName)}/credits/refresh`, {
        method: 'POST',
        body: JSON.stringify(acct ? { account: acct } : {}),
      });
      await loadPool(pName);
      const err0 = res?.errors?.[0];
      if (pName === 'claude') {
        notify(
          `Claude 卡密检测完成：有效 ${res?.valid_keys || 0} 个 · 已过期 ${res?.expired_keys || 0} 个`,
          res?.valid_keys > 0 ? 'success' : 'warning',
        );
      } else if (pName === 'chatgpt' || pName === 'codex') {
        const cxR = res?.refresh?.codex;
        notify(
          cxR?.ok === false ? `Codex 配额刷新失败: ${cxR.error}` : `已刷新 Codex 实时配额 (${cxR?.refreshed ?? 0} 个账号)`,
          cxR?.ok === false ? 'error' : 'success',
        );
      } else if (res?.total_remaining !== null && res?.total_remaining !== undefined && res?.total_capacity) {
        notify(
          `已刷新 ${pName} ${res?.refreshed || 0} 个账号额度：总剩 ${fmtQuotaNum(res.total_remaining)} / ${fmtQuotaNum(res.total_capacity)}`,
          res?.failed ? 'warning' : 'success',
        );
      } else {
        notify(
          `已刷新 ${pName} ${res?.refreshed || 0} 个账号配额状态${res?.failed ? `（失败 ${res.failed} 个${err0?.error ? `: ${err0.error}` : ''}）` : ''}`,
          res?.failed && !res?.refreshed ? 'error' : res?.failed ? 'warning' : 'success',
        );
      }
    } catch (err) {
      notify(`刷新 ${pName} 额度失败: ${err.message}`, 'error');
    } finally {
      setCreditsBusy('');
    }
  }

  async function runWorkbuddyCheckin(acct = '') {
    setCheckinBusy(acct || '__all__');
    try {
      const res = await apiFetch('/api/pools/workbuddy/checkin', {
        method: 'POST',
        body: JSON.stringify(acct ? { account: acct } : {}),
      });
      if (!acct) setCheckinReport(res);
      await loadPool('workbuddy');
      const delta = Number(res?.rewards_delta || 0);
      const errRow = (res?.accounts || []).find((x) => x.status === 'error');
      const errHint = errRow ? `${errRow.account || ''}: ${errRow.message || '请求异常'}` : '';
      if ((res?.checked_in || 0) > 0 || delta > 0) {
        notify(`领分完成：${res.checked_in} 个账号到账，合计 +${fmtQuotaNum(delta)} 积分${res?.errors ? `（另有 ${res.errors} 个失败）` : ''}`, res?.errors ? 'warning' : 'success');
      } else if ((res?.already_checked_in || 0) > 0) {
        notify(`今日已完成官方签到 (${res.already_checked_in} 个账号)${res?.errors ? `，另有 ${res.errors} 个失败` : ''}`, res?.errors ? 'warning' : 'info');
      } else if ((res?.activity_inactive || 0) > 0) {
        notify(
          `官方每日签到活动当前未开启 (code=10001)${res?.poked ? `；已通过独立端口完成 ${res.poked} 个账号保活` : ''}${res?.errors ? `；失败 ${res.errors} 个${errHint ? ` (${errHint})` : ''}` : ''}`,
          'warning',
        );
      } else if ((res?.errors || 0) > 0) {
        notify(`领分请求异常 (${res.errors} 个失败)${errHint ? `: ${errHint}` : ''}`, 'error');
      } else {
        notify('无可操作账号', 'warning');
      }
    } catch (err) {
      notify(`WorkBuddy 领分失败: ${err.message}`, 'error');
    } finally {
      setCheckinBusy('');
    }
  }

  async function saveWorkbuddyCheckinConfig() {
    setSavingCheckinCfg(true);
    try {
      const res = await apiFetch('/api/pools/workbuddy/checkin/config', {
        method: 'POST',
        body: JSON.stringify(checkinCfgDraft),
      });
      if (res?.checkin_config) {
        setCheckinCfgDraft({
          enabled: Boolean(res.checkin_config.enabled),
          hour: Number(res.checkin_config.hour ?? 8),
          minute: Number(res.checkin_config.minute ?? 30),
          active_poke: Boolean(res.checkin_config.active_poke ?? true),
        });
      }
      await loadPool('workbuddy');
      notify('每日自动领分定时设置已保存', 'success');
    } catch (err) {
      notify(`保存每日领分设置失败: ${err.message}`, 'error');
    } finally {
      setSavingCheckinCfg(false);
    }
  }

  async function confirmBulkDelete() {
    const names = [...selectedAccounts];
    if (!names.length) return;
    setBulkDeleting(true);
    try {
      const res = await apiFetch(`/api/pools/${encodeURIComponent(activePool)}/accounts/bulk-delete`, {
        method: 'POST',
        body: JSON.stringify({ accounts: names, purge: bulkDeletePurge }),
      });
      const deleted = Array.isArray(res?.deleted) ? res.deleted.length : 0;
      const failed = Array.isArray(res?.failed) ? res.failed.length : 0;
      notify(`批量删除完成：成功 ${deleted} 个，失败 ${failed} 个`, failed ? 'warning' : 'success');
      setBulkDeleteOpen(false);
      setBulkDeletePurge(false);
      setSelectedAccounts(new Set());
      await loadPool(activePool);
      onRefreshOverview();
    } catch (err) {
      notify(`批量删除失败: ${err.message}`, 'error');
    } finally {
      setBulkDeleting(false);
    }
  }

  async function runTestChat(acct) {
    setTestChatBusy(acct);
    setTestChatResult(null);
    try {
      const res = await apiFetch(`/api/pools/${encodeURIComponent(activePool)}/account/${encodeURIComponent(acct)}/test-chat`, {
        method: 'POST',
        body: '{}',
      });
      const reply = String(res?.response || '').trim();
      const ok = res?.ok === true && res?.state === 'ok' && Boolean(reply);
      setTestChatResult({ account: acct, ok, detail: res?.detail || '', response: reply, state: res?.state || '' });
      notify(ok ? `${acct} 测试会话成功：账号可正常回复` : `${acct} 测试会话失败：${res?.detail || res?.state || '无有效回复'}`, ok ? 'success' : 'error');
    } catch (err) {
      setTestChatResult({ account: acct, ok: false, detail: err.message, response: '', state: 'error' });
      notify(`${acct} 测试会话失败: ${err.message}`, 'error');
    } finally {
      setTestChatBusy('');
      await loadPool(activePool);
      onRefreshOverview();
    }
  }

  async function openQuotaEditor(acct) {
    setQuotaEditing(acct);
    try {
      const res = await apiFetch(`/api/pools/${encodeURIComponent(activePool)}/account/${encodeURIComponent(acct)}/quota`);
      const rec = res?.quota || {};
      setQuotaForm({
        used: rec.used ?? '',
        total: rec.total ?? '',
        remaining: rec.remaining ?? '',
        period: rec.period || 'monthly',
        reset_at: rec.reset_at || '',
        label: rec.label || '',
        tier: rec.tier || '',
      });
    } catch (err) {
      notify(`加载额度失败: ${err.message}`, 'error');
      setQuotaEditing('');
    }
  }

  async function saveQuota(e) {
    e.preventDefault();
    if (!quotaEditing) return;
    const payload = {};
    for (const key of ['used', 'total', 'remaining', 'reset_at']) {
      const raw = quotaForm[key];
      payload[key] = raw === '' || raw === null || raw === undefined ? null : Number(raw);
    }
    payload.period = quotaForm.period || 'monthly';
    payload.label = quotaForm.label || '';
    payload.tier = quotaForm.tier || '';
    payload.source = 'manual';
    setQuotaSaving(true);
    try {
      await apiFetch(`/api/pools/${encodeURIComponent(activePool)}/account/${encodeURIComponent(quotaEditing)}/quota`, {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      notify(`${quotaEditing} 额度配置已保存`, 'success');
      setQuotaEditing('');
      await loadPool(activePool);
      onRefreshOverview();
    } catch (err) {
      notify(`保存额度失败: ${err.message}`, 'error');
    } finally {
      setQuotaSaving(false);
    }
  }

  const editableFields = detail?.editable_policy_fields || [];
  const wbGw = detail?.extra?.gateway_8046;
  const codexGw = detail?.extra?.gateway_8047;
  const [showCodexModels, setShowCodexModels] = useState(false);
  const bindings = detail?.extra?.channel_bindings;

  function renderWorkbuddyOAuthCard() {
    if (activePool !== 'workbuddy' || !wbOauthSession) return null;
    const isWarnResult =
      wbOauthSession.status === 'probe_failed' ||
      (wbOauthSession.status === 'succeeded' && (wbOauthSession.target_mismatch || wbOauthSession.import_mode === 'refreshed_valid'));
    return (
      <div
        className={`rounded-xl border p-4 space-y-2.5 text-xs shadow-lg ${
          isWarnResult
            ? 'border-amber-500/45 bg-[#16100a]'
            : 'border-emerald-500/35 bg-[#091319]'
        }`}
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <Globe className={`h-4 w-4 ${isWarnResult ? 'text-amber-400' : 'text-emerald-400'}`} />
            <span className="font-semibold text-slate-100">
              WorkBuddy 本机浏览器跳转授权 · {wbOauthSession.account || wbOauthSession.target_account || wbOauthSession.requested_email || '待识别账号'}
            </span>
            <span
              className={`rounded px-2 py-0.5 text-[10px] font-semibold ${
                wbOauthSession.status === 'waiting'
                  ? 'bg-amber-500/20 text-amber-200'
                  : wbOauthSession.status === 'succeeded' && !isWarnResult
                  ? 'bg-emerald-500/20 text-emerald-300'
                  : isWarnResult
                  ? 'bg-amber-500/25 text-amber-200'
                  : 'bg-rose-500/20 text-rose-300'
              }`}
            >
              {wbOauthSession.status === 'waiting'
                ? `⏳ 等待你在网页完成登录 · 剩 ${wbOauthSession.remaining_sec}s`
                : wbOauthSession.status === 'succeeded' && wbOauthSession.target_mismatch
                ? `⚠️ 登录账号与目标 (${wbOauthSession.target_account || wbOauthSession.requested_email}) 不一致`
                : wbOauthSession.status === 'succeeded' && wbOauthSession.import_mode === 'refreshed_valid'
                ? '🔄 原先已在有效池 · 仅刷新凭证（总数/有效数未+1）'
                : wbOauthSession.status === 'succeeded' && wbOauthSession.import_mode === 'activated_existing'
                ? '✅ 已修复并恢复入有效池 (HTTP 200)'
                : wbOauthSession.status === 'succeeded'
                ? '✅ 新账号已捕获并探活通过 (HTTP 200)'
                : wbOauthSession.status === 'probe_failed'
                ? `⚠️ 已捕获凭证 · 探活受限 (${wbOauthSession.probe_state || '403'})`
                : wbOauthSession.status === 'cancelled'
                ? '已取消'
                : wbOauthSession.status === 'expired'
                ? '已超时过期'
                : '失败'}
            </span>
            {wbOauthSession.proxy_port && (
              <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300">
                专属端口 :{wbOauthSession.proxy_port}{wbOauthSession.proxy_node ? ` · ${wbOauthSession.proxy_node.split('|')[0].trim()}` : ''}
              </span>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            {wbOauthSession.auth_url && wbOauthSession.status === 'waiting' && (
              <>
                <a
                  href={wbOauthSession.auth_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 rounded-md border border-emerald-500/50 bg-emerald-500/20 px-2.5 py-1 text-[11px] font-medium text-emerald-100 hover:bg-emerald-500/30"
                >
                  <ExternalLink className="h-3 w-3" /> 打开 WorkBuddy 登录页
                </a>
                <ActionBtn onClick={() => copyWorkbuddyOAuthUrl(wbOauthSession.auth_url)}>
                  <Copy className="h-3 w-3" /> {wbOauthCopied ? '已复制链接' : '复制登录链接 (无痕用)'}
                </ActionBtn>
                <ActionBtn variant="danger" onClick={cancelWorkbuddyOAuth}>取消等待</ActionBtn>
              </>
            )}
            {wbOauthSession.status !== 'waiting' && (
              <button
                type="button"
                onClick={dismissWorkbuddyOAuth}
                className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
                title="关闭授权提示卡片"
              >
                <X className="h-4 w-4" />
              </button>
            )}
          </div>
        </div>

        {wbOauthSession.status === 'waiting' && (
          <div className="space-y-1 text-[11px] text-slate-300">
            <div>
              请在已打开的 WorkBuddy 登录页面完成认证（支持 Google / 邮箱 / 微信等），系统每 1.5 秒自动轮询授权状态，成功后无需导入 <span className="font-mono">.info</span> 即可自动入池。
            </div>
            <div className="text-amber-200/90">
              💡 若浏览器里已登录着旧号，请点击「复制登录链接 (无痕用)」并在 Chrome 无痕窗口（<span className="font-mono">Ctrl+Shift+N</span>）粘贴打开，否则 WorkBuddy 会自动授权回旧账号。
            </div>
          </div>
        )}
        {wbOauthSession.status === 'succeeded' && (wbOauthSession.target_mismatch || wbOauthSession.import_mode === 'refreshed_valid') && (
          <div className="flex flex-wrap items-center gap-2 rounded-md border border-amber-500/35 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-200">
            <AlertTriangle className="h-4 w-4 shrink-0 text-amber-300" />
            <span>
              {wbOauthSession.target_mismatch ? (
                <>
                  捕获到的是 <span className="font-mono font-semibold">{wbOauthSession.account}</span> ({wbOauthSession.email})，而不是目标 <span className="font-mono font-semibold">{wbOauthSession.target_account || wbOauthSession.requested_email}</span>（当前普通浏览器窗口仍保留着前者的 WorkBuddy / Google 登录态）。如需登录目标账号，请点「新增账号」或「重登」后复制链接到无痕窗口打开。
                </>
              ) : (
                <>
                  <span className="font-mono font-semibold">{wbOauthSession.account}</span> ({wbOauthSession.email}
                  {wbOauthSession.proxy_port ? ` · :${wbOauthSession.proxy_port}` : ''}) 原本就已在有效共享池中，本次仅原地刷新了登录凭证（<b>有效数/总数保持不变</b>）。这是因为当前普通浏览器窗口留有该账号 Cookie；若要添加新账号，请用「生成无痕用链接」+ <span className="font-mono">Ctrl+Shift+N</span> 无痕窗口登录。
                </>
              )}
            </span>
          </div>
        )}
        {wbOauthSession.status === 'succeeded' && !wbOauthSession.target_mismatch && wbOauthSession.import_mode !== 'refreshed_valid' && (
          <div className="flex flex-wrap items-center gap-2 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-[11px] text-emerald-200">
            <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-300" />
            <span>
              {wbOauthSession.import_mode === 'activated_existing' ? '已修复并恢复入可用共享池：' : '已新增并热加入可用共享池：'}
              <span className="font-mono font-semibold">{wbOauthSession.account}</span> ({wbOauthSession.email})
              {wbOauthSession.proxy_port ? ` · 专属端口 :${wbOauthSession.proxy_port}` : ''}。可关闭刚才的网页登录页，切勿在其他地方同时挂着此号以防 11140 并发异常。
            </span>
          </div>
        )}
        {wbOauthSession.error && (
          <div
            className={`rounded-md border px-3 py-2 text-[11px] ${
              wbOauthSession.status === 'probe_failed'
                ? 'border-amber-500/35 bg-amber-500/10 text-amber-200'
                : 'border-rose-500/30 bg-rose-500/10 text-rose-200'
            }`}
          >
            {wbOauthSession.error}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {/* Pool Header & Policy Controls */}
      {detail && (
        <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4 space-y-4">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <div className="flex items-center gap-2">
                <h2 className="text-base font-semibold text-slate-100">{detail.label}</h2>
                {detail.active && (
                  <span className="rounded-md border border-cyan-500/30 bg-cyan-500/10 px-2 py-0.5 text-[11px] text-cyan-300">
                    Active: {detail.active}
                  </span>
                )}
              </div>
              <p className="mt-1 text-xs text-slate-400 tabular-nums">
                总计 {detail.summary.total} · 有效 <span className="text-emerald-400">{summaryValid}</span> · 受限/冷却{' '}
                <span className="text-amber-400">{summaryLimited}</span> · 无效需重登{' '}
                <span className="text-rose-400">{summaryInvalid}</span> · 禁用 {summaryDisabled}
                {detail.summary.total > 0 && (
                  <span className="ml-2 text-slate-500">
                    (有效率 {Math.round((summaryValid / detail.summary.total) * 100)}%)
                  </span>
                )}
              </p>
              {detail.summary.total > 0 && (
                <div className="mt-2 flex h-2 w-full max-w-md overflow-hidden rounded-full bg-slate-800/90">
                  {summaryValid > 0 && (
                    <button
                      type="button"
                      onClick={() => setStatusFilter('valid')}
                      title={`有效: ${summaryValid}`}
                      style={{ width: `${(summaryValid / detail.summary.total) * 100}%` }}
                      className="h-full bg-emerald-500 transition-opacity hover:opacity-80"
                    />
                  )}
                  {summaryLimited > 0 && (
                    <button
                      type="button"
                      onClick={() => setStatusFilter('limited')}
                      title={`受限/冷却: ${summaryLimited}`}
                      style={{ width: `${(summaryLimited / detail.summary.total) * 100}%` }}
                      className="h-full bg-amber-500 transition-opacity hover:opacity-80"
                    />
                  )}
                  {summaryInvalid > 0 && (
                    <button
                      type="button"
                      onClick={() => setStatusFilter('invalid')}
                      title={`无效需重登: ${summaryInvalid}`}
                      style={{ width: `${(summaryInvalid / detail.summary.total) * 100}%` }}
                      className="h-full bg-rose-500 transition-opacity hover:opacity-80"
                    />
                  )}
                  {summaryDisabled > 0 && (
                    <button
                      type="button"
                      onClick={() => setStatusFilter('disabled')}
                      title={`已禁用: ${summaryDisabled}`}
                      style={{ width: `${(summaryDisabled / detail.summary.total) * 100}%` }}
                      className="h-full bg-slate-600 transition-opacity hover:opacity-80"
                    />
                  )}
                </div>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {activePool === 'antigravity' && (
                <>
                  <ActionBtn
                    variant="primary"
                    onClick={() => runSmartPickAgy('client')}
                    loading={agyBusyKey === 'smart:client'}
                    title="按已保存策略（含指定允许分组与阈值）立即挑选额度最饱满的可用号，无感热重载切到本机"
                  >
                    <Sparkles className="h-3.5 w-3.5" />
                    一键切最优 Pro 号
                  </ActionBtn>
                  <ActionBtn
                    onClick={() => openAgyHub('strategy')}
                    title="配置允许选号的业务分组、排除分组、Pro 四线阈值与本机自动切号守护"
                  >
                    <Clock className="h-3.5 w-3.5 text-amber-300" />
                    智慧调度设置
                    {Array.isArray(detail?.extra?.automation?.router_policy?.allowed_groups)
                      && detail.extra.automation.router_policy.allowed_groups.length > 0 && (
                        <span className="ml-1 rounded bg-cyan-500/20 px-1 py-0.2 text-[10px] text-cyan-200">
                          {detail.extra.automation.router_policy.allowed_groups.length === 1
                            ? (detail.extra.automation.router_policy.allowed_groups[0] === '__ungrouped__' ? '仅未分组' : `仅${detail.extra.automation.router_policy.allowed_groups[0]}`)
                            : `仅${detail.extra.automation.router_policy.allowed_groups.length}组`}
                        </span>
                    )}
                    {(() => {
                      const autoEna = Boolean(detail?.extra?.automation?.auto_switch_policy?.enabled);
                      const rP = detail?.extra?.automation?.router_policy || {};
                      const fam = String(rP.family || 'both');
                      const thTxt = fam === 'claude' ? `C<${rP.claude_5h_threshold ?? 10}%` : `G<${rP.gemini_5h_threshold ?? 10}%`;
                      const stAct = detail?.extra?.auto_switch_status?.last_action;
                      if (!autoEna) {
                        return <span className="ml-1 rounded bg-slate-800 px-1 py-0.2 text-[10px] text-slate-400">自动OFF</span>;
                      }
                      return (
                        <span className={`ml-1 rounded px-1 py-0.2 text-[10px] ${
                          stAct === 'none_available'
                            ? 'bg-amber-500/20 text-amber-300'
                            : 'bg-emerald-500/20 text-emerald-300'
                        }`}>
                          {stAct === 'none_available' ? `无候选 · ${thTxt}` : `自动ON · ${thTxt}`}
                        </span>
                      );
                    })()}
                  </ActionBtn>
                </>
              )}
              <ActionBtn
                variant="success"
                onClick={() => {
                  if (wbOauthSession && wbOauthSession.status !== 'waiting') {
                    dismissWorkbuddyOAuth();
                  }
                  setAddOpen(true);
                }}
                title="新增账号：录入邮箱密码/2FA、或在本机隔离 Chrome 弹窗登录后自动采集入池"
              >
                <UserPlus className="h-3.5 w-3.5" /> 新增账号
              </ActionBtn>
              {activePool === 'antigravity' ? (
                <ActionBtn
                  variant="default"
                  onClick={() => refreshAntigravityQuotas('')}
                  loading={agyQuotaBusy === '__all__' || agyQuotaBusy === '__batch__'}
                  title="一键并发刷新全池全部账号实时 Gemini/Claude 5h + 周额度与倒计时"
                >
                  <Coins className="h-3.5 w-3.5 text-emerald-300" />
                  {agyQuotaBusy === '__all__'
                    ? (agyQuotaProgress ? `刷新额度 ${agyQuotaProgress.completed ?? 0}/${agyQuotaProgress.total || '?'}` : '刷新额度中...')
                    : (agyQuotaBusy === '__batch__'
                      ? (agyQuotaProgress ? `批量刷新 ${agyQuotaProgress.completed ?? 0}/${agyQuotaProgress.total || '?'}` : '批量刷新中...')
                      : '刷新额度')}
                </ActionBtn>
              ) : (
                <ActionBtn
                  variant="primary"
                  onClick={doPoolProbe}
                  loading={probing}
                  title="逐个检测当前账号池账号是否可正常对话响应"
                >
                  <Activity className="h-3.5 w-3.5" /> 在线探活
                </ActionBtn>
              )}
              <ActionBtn
                onClick={() => loadPool(activePool)}
                loading={loading}
                title="重新读取当前账号池列表与健康缓存"
              >
                <RefreshCw className="h-3.5 w-3.5" /> 刷新
              </ActionBtn>
              <ActionBtn
                variant={showMoreWebTools ? 'primary' : 'default'}
                onClick={() => setShowMoreWebTools((v) => !v)}
                title="展开或收起导入、校准、调度策略与维护工具"
              >
                {showMoreWebTools ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                更多工具
                {activePool === 'antigravity' && detail?.extra?.automation?.auto_switch_policy?.enabled && (
                  <span className="ml-1 rounded bg-emerald-500/20 px-1 py-0.2 text-[10px] text-emerald-300">自动ON</span>
                )}
              </ActionBtn>
            </div>
          </div>

          {detail?.extra?.usage_7d_summary && (
            <PoolUsage7dSummaryBar
              summary={detail.extra.usage_7d_summary}
              poolName={activePool}
              quotaFilter={quotaFilter}
              onSelectQuotaFilter={setQuotaFilter}
              onOpenAgyUsageModal={activePool === 'antigravity' ? () => openAgyHub('usage7d') : null}
            />
          )}

          {detail?.extra?.free_plugin && detail.extra.free_plugin.id && (() => {
            const fp = detail.extra.free_plugin;
            const urls = fp.urls || {};
            return (
              <div className={`flex flex-wrap items-center justify-between gap-2 rounded-xl border px-3 py-2 text-xs ${
                fp.web_only ? 'border-amber-500/40 bg-amber-500/[0.06]' : 'border-slate-800 bg-[#0b101c]'
              }`}>
                <div className="flex flex-wrap items-center gap-2 min-w-0">
                  <PlatformPluginIcon id={fp.id} size="sm" />
                  <span className="font-semibold text-slate-100 shrink-0">{fp.name}</span>
                  <span className={`shrink-0 rounded border px-1.5 py-0.5 text-[10px] font-medium ${
                    fp.low_quota
                      ? 'border-rose-500/45 bg-rose-500/15 text-rose-200'
                      : fp.web_only
                        ? 'border-amber-500/45 bg-amber-500/15 text-amber-200'
                        : 'border-sky-500/35 bg-sky-500/10 text-sky-200'
                  }`} title={fp.low_quota_warning || fp.app_support_note || ''}>
                    {fp.low_quota ? (fp.low_quota_badge || '⚠️ 极低额度 · 仅够1~3轮') : (fp.scheduling_badge || (fp.web_only ? '仅限网页对话 · 无 API / 无 App' : 'API 直连调度 · 无独立 App'))}
                  </span>
                  <span className="truncate text-[11px] text-slate-400" title={fp.low_quota_warning || fp.app_support_note || fp.short_desc || fp.daily_quota}>
                    {fp.low_quota ? (fp.low_quota_warning || fp.short_desc) : (fp.web_only ? (fp.web_only_warning || fp.app_support_note || fp.short_desc) : (fp.short_desc || fp.daily_quota))}
                  </span>
                </div>
                <div className="flex flex-wrap items-center gap-1.5 shrink-0">
                  {urls.home_url && (
                    <ActionBtn onClick={() => window.open(urls.home_url, "_blank", "noopener,noreferrer")}>
                      <ExternalLink className="h-3 w-3 text-cyan-300" /> 官网
                    </ActionBtn>
                  )}
                  {urls.api_key_url && (
                    <ActionBtn onClick={() => window.open(urls.api_key_url, "_blank", "noopener,noreferrer")}>
                      <KeyRound className="h-3 w-3 text-amber-300" /> API Key 页
                    </ActionBtn>
                  )}
                  <ActionBtn
                    variant="primary"
                    loading={openingAcct === "__plugin_preview__"}
                    onClick={async () => {
                      setOpeningAcct("__plugin_preview__");
                      try {
                        const res = await apiFetch(`/api/free-plugins/${encodeURIComponent(activePool)}/open-web`, {
                          method: "POST",
                          body: JSON.stringify({ url_kind: "home_url", target: "recovery" }),
                        });
                        if (onOpenRemoteDesktop) {
                          onOpenRemoteDesktop({
                            target: res?.target || "recovery",
                            session: res?.session || null,
                            pool: activePool,
                            account: res?.session?.account || "_preview",
                          });
                        }
                      } catch (e) {
                        notify(`打开网页失败: ${e.message}`, "error");
                      } finally {
                        setOpeningAcct("");
                      }
                    }}
                  >
                    <Monitor className="h-3 w-3" /> :98 打开网页
                  </ActionBtn>
                  {onSelectPool && (
                    <ActionBtn
                      onClick={() => {
                        try { sessionStorage.setItem("agui.free_plugin_detail", fp.id); } catch {}
                        onSelectPool("free-plugins");
                      }}
                    >
                      插件详情
                    </ActionBtn>
                  )}
                  <ActionBtn
                    loading={openingAcct === "__plugin_uninstall__"}
                    onClick={async () => {
                      setOpeningAcct("__plugin_uninstall__");
                      try {
                        await apiFetch(`/api/free-plugins/${encodeURIComponent(activePool)}/uninstall`, {
                          method: "POST",
                          body: "{}",
                        });
                        if (onRefreshOverview) await onRefreshOverview(true);
                        if (notify) notify(`已从账号池卸载「${fp.name}」（已存凭据保留，随时可在平台插件重装）`, "success");
                        if (onSelectPool) onSelectPool("free-plugins");
                      } catch (e) {
                        if (notify) notify(`卸载失败: ${e.message}`, "error");
                      } finally {
                        setOpeningAcct("");
                      }
                    }}
                    title={fp.web_only ? "卸载该仅网页插件，隐藏对应账号池与模型" : "卸载该插件"}
                  >
                    <Power className="h-3 w-3 text-rose-300" /> 卸载插件
                  </ActionBtn>
                </div>
              </div>
            );
          })()}

          {detail?.extra?.pool_quota_summary && activePool !== 'workbuddy' && activePool !== 'antigravity' && (() => {
            const pqs = detail.extra.pool_quota_summary;
            return (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-emerald-500/25 bg-emerald-500/5 px-3.5 py-2 text-xs">
                <div className="flex flex-wrap items-center gap-2 min-w-0">
                  <Coins className="h-3.5 w-3.5 text-emerald-300 shrink-0" />
                  <span className="font-semibold text-emerald-200 shrink-0">账号池额度:</span>
                  <span className="text-slate-200 tabular-nums">{pqs.headline}</span>
                  {pqs.updated_at && (
                    <span className="text-[10px] text-slate-500 tabular-nums">· 同步 {fmtTs(pqs.updated_at)}</span>
                  )}
                </div>
                {pqs.supports_refresh && (
                  <ActionBtn
                    size="xs"
                    variant="secondary"
                    disabled={creditsBusy !== ''}
                    onClick={() => refreshPoolCredits(activePool, '')}
                  >
                    <RefreshCw className={`h-3 w-3 ${creditsBusy === '__all__' ? 'animate-spin' : ''}`} />
                    {creditsBusy === '__all__' ? '刷新中...' : '刷新实时额度'}
                  </ActionBtn>
                )}
              </div>
            );
          })()}

          {showMoreWebTools && (
            <div className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-800/90 bg-[#0b1120] px-3 py-2.5">
              <span className="text-[11px] font-medium text-slate-400 mr-1">高级与维护工具:</span>
              {supportsRelogin && (
                <ActionBtn
                  variant="default"
                  onClick={() => openGmailImportModal({ mode: 'sealed' })}
                  loading={startingImportSlot === '__all__' || activePoolToolJobs.some((x) => x.kind === 'import' && x.job?.status === 'running' && !(x.accounts || []).length)}
                  title="将已固化 Gmail 或邮箱+密码+2FA 批量自动登录导入当前账号池"
                >
                  <Lock className="h-3.5 w-3.5 text-cyan-300" /> 导入已固化 Gmail
                </ActionBtn>
              )}
              {activePool === 'antigravity' && (
                <>
                  <ActionBtn
                    onClick={doPoolProbe}
                    loading={probing}
                    title="向 ECS 查询当前全部 Antigravity 账号在线健康与额度状态"
                  >
                    <Activity className="h-3.5 w-3.5 text-cyan-300" /> ECS 校准
                  </ActionBtn>

                  <ActionBtn
                    onClick={() => openAgyHub('recycle')}
                    title="查看软删除回收站，支持一键无损还原账号与 Token"
                  >
                    <RotateCcw className="h-3.5 w-3.5 text-cyan-300" />
                    回收站 ({detail?.extra?.recycle_bin_count ?? 0})
                  </ActionBtn>
                </>
              )}
              {isWebPool && (
                <>
                  <ActionBtn
                    variant="success"
                    onClick={() => syncPoolFromGmails(activePool)}
                    loading={syncingGmails}
                    title="扫描邮箱目录全部 Gmail 为其生成或补齐槽位并复制已有会话"
                  >
                    <RefreshCw className="h-3.5 w-3.5" /> 同步全部邮箱 Gmail
                  </ActionBtn>
                  <ActionBtn
                    variant="primary"
                    onClick={() => cleanupPoolShellsAndSync(activePool)}
                    loading={cleaningShells}
                    title="删除当前池只有匿名 NID 却无登录态的 Chrome 空壳缓存，并同步 Master Vault 通行证"
                  >
                    <Trash2 className="h-3.5 w-3.5" /> 清理空壳并同步固化
                  </ActionBtn>
                  <ActionBtn
                    variant="success"
                    onClick={batchHarvestChromeForPool}
                    loading={batchHarvestingChrome || activePoolToolJobs.some((x) => x.kind === 'seal' && x.job?.status === 'running')}
                    title="一次性解密 ThinkBook 本机 Chrome 所有已登录账号，写入 Master Vault 并同步 4 池"
                  >
                    <Sparkles className="h-3.5 w-3.5" /> ThinkBook Chrome 批量采集
                  </ActionBtn>
                  {activePool === 'google-web' && (
                    <ActionBtn
                      variant="success"
                      onClick={syncGoogleFromGemini}
                      loading={syncingGoogle}
                      title="直接从 Gemini Web 池克隆已登录账号槽位到 Google AI Mode 池"
                    >
                      <RefreshCw className="h-3.5 w-3.5" /> 从 Gemini Web 同步账号
                    </ActionBtn>
                  )}
                </>
              )}
              {activePool !== 'workbuddy' && activePool !== 'chatgpt' && (
                <ActionBtn
                  onClick={() => {
                    const nextOpen = !showSharedModelsDrawer;
                    setShowSharedModelsDrawer(nextOpen);
                    if (nextOpen) probePoolModels(activePool);
                  }}
                  loading={modelsProbeBusy}
                  title="查看并实时探测该池桥接共享模型的在线可用列表"
                >
                  <Sparkles className="h-3.5 w-3.5 text-cyan-300" />
                  {showSharedModelsDrawer ? '收起共享模型' : `共享模型目录 (${sharedModelsInfo?.models_count ?? sharedModelsInfo?.models?.length ?? 0})`}
                </ActionBtn>
              )}
              {supportsAndroidRecovery && (
                <>
                  <ActionBtn
                    variant={androidRecoveryOpen ? 'warning' : 'default'}
                    onClick={() => {
                      const next = !androidRecoveryOpen;
                      setAndroidRecoveryOpen(next);
                      if (next) loadAndroidStatus(true);
                    }}
                    title="当 Google 触发 g.co/verify 扫码或短信验证时，打开二维码降级/安卓模拟器恢复面板"
                  >
                    <ShieldCheck className="h-3.5 w-3.5" />
                    {androidRecoveryOpen ? '收起扫码恢复' : 'Google 扫码发短信恢复'}
                  </ActionBtn>
                  <ActionBtn
                    variant={remoteDesktopOpen ? 'primary' : 'default'}
                    onClick={() => setRemoteDesktopOpen((v) => !v)}
                    title="打开服务器 VNC/noVNC 实时桌面画面，用于人工点选验证码或人机验证"
                  >
                    <Monitor className="h-3.5 w-3.5" />
                    {remoteDesktopOpen ? '隐藏实时桌面' : '实时交互桌面'}
                  </ActionBtn>
                </>
              )}
              {editableFields.filter((f) => f !== 'prefer_accounts').length > 0 && (
                <ActionBtn
                  variant={showSwitchAndPolicy ? 'primary' : 'default'}
                  onClick={() => setShowSwitchAndPolicy((v) => !v)}
                  title="调整当前账号池的冷却与轮询调度策略参数"
                >
                  {showSwitchAndPolicy ? '收起池策略' : '池调度策略'}
                </ActionBtn>
              )}
            </div>
          )}

          {androidRecoveryOpen && supportsAndroidRecovery && (
            <div className="space-y-3 rounded-xl border border-amber-500/35 bg-[#0b1120] p-3.5 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-2">
                <div className="flex flex-wrap items-center gap-2">
                  <ShieldCheck className="h-4 w-4 text-amber-400" />
                  <span className="font-semibold text-slate-100">
                    Google 登录失败恢复 · 机制 1 (QR 降级收码) + 模拟器扫码发短信
                  </span>
                  {androidTargetAccount && (
                    <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300">
                      目标账号: {androidTargetAccount}
                    </span>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                  <span className={`rounded border px-2 py-0.5 ${qrDowngradeStatus?.extension_ready ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300' : 'border-rose-500/40 bg-rose-500/15 text-rose-300'}`}>
                    降级插件: {qrDowngradeStatus?.extension_ready ? '已就绪' : '未就绪'}
                  </span>
                  <span className={`rounded border px-2 py-0.5 ${qrDowngradeStatus?.automa_ready ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300' : 'border-amber-500/40 bg-amber-500/15 text-amber-300'}`}>
                    Automa: {qrDowngradeStatus?.automa_ready ? '已就绪' : '未就绪'}
                  </span>
                  <span className={`rounded border px-2 py-0.5 ${androidStatus?.emulator_online ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300' : 'border-rose-500/40 bg-rose-500/15 text-rose-300'}`}>
                    极简手机: {androidStatus ? (androidStatus.emulator_online ? `${androidStatus.anon_mb ? `${androidStatus.anon_mb}MB` : `${androidStatus.memory_mb || 0}MB`} 在线` : '已停机 (0MB)') : '未检测'}
                  </span>
                  <span className={`rounded border px-2 py-0.5 ${androidStatus?.chrome_installed ? 'border-cyan-500/40 bg-cyan-500/15 text-cyan-300' : 'border-slate-700 bg-slate-800 text-slate-300'}`}>
                    手机Chrome: {androidStatus?.chrome_installed ? '已就绪' : '未就绪'}
                  </span>
                  <span className={`rounded border px-2 py-0.5 ${androidStatus?.gms_installed && androidStatus?.gmail_installed ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300' : 'border-slate-700 bg-slate-800 text-slate-300'}`}>
                    GMS+Gmail: {androidStatus?.gms_installed && androidStatus?.gmail_installed ? '已就绪' : (androidStatus?.gms_installed ? 'GMS就绪' : '未就绪')}
                  </span>
                  <span className={`rounded border px-2 py-0.5 ${androidStatus?.proxy_wired ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300' : 'border-amber-500/40 bg-amber-500/15 text-amber-300'}`}>
                    代理 :{androidStatus?.clash_port || 7890}: {androidStatus?.proxy_wired ? '已挂载' : '未挂载'}
                  </span>
                  <span className={`rounded border px-2 py-0.5 ${androidStatus?.numberify_installed ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300' : 'border-slate-700 bg-slate-800 text-slate-300'}`}>
                    Numberify: {androidStatus?.numberify_installed ? '已安装' : '未安装'}
                  </span>
                  <ActionBtn size="xs" onClick={() => loadAndroidStatus(false)} loading={androidBusy === 'status'}>
                    <RefreshCw className="h-3 w-3" /> 刷新
                  </ActionBtn>
                </div>
              </div>

              {/* 通道 A: 机制 1 — QR 降级为 6 位验证码收码 */}
              <div className="space-y-2 rounded-lg border border-cyan-500/30 bg-[#070d18] p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <Sparkles className="h-3.5 w-3.5 text-cyan-400" />
                    <span className="font-semibold text-cyan-200">
                      通道 A（零硬件推荐 · 机制 1）：google-qr-sms-helper 一键降级为收 6 位验证码
                    </span>
                  </div>
                  <span className="text-[11px] text-slate-400">
                    Chromium: {qrDowngradeStatus?.browser_ready ? '就绪' : '未检测'}
                  </span>
                </div>
                <p className="text-[11px] leading-relaxed text-slate-400">
                  自动加载 <code className="text-cyan-300">google-qr-sms-helper</code> + <code className="text-cyan-300">Automa</code>，
                  打开 Cloud Shell + HeroSMS + Automa 控制台，并自动将工作流放入该 Profile 的 <code className="text-cyan-300">Downloads/</code>：
                  在 Automa 导入运行后，会自动执行「点 [&gt;_] → Verify → 一键降级 → 选短信 → 抓 HeroSMS 号并填号 → 整页刷新盯 6 位码并回填提交」。
                </p>
                <div className="flex flex-wrap items-center gap-2">
                  <input
                    type="text"
                    value={androidTargetAccount}
                    onChange={(e) => setAndroidTargetAccount(e.target.value)}
                    placeholder="可选：账号名 (如 acct1 / acct13，自动隔离 Profile)"
                    className="w-64 rounded-lg border border-slate-700 bg-[#060911] px-2.5 py-1.5 font-mono text-xs text-slate-100 placeholder:text-slate-500 focus:border-cyan-400 focus:outline-none"
                  />
                  <ActionBtn variant="primary" onClick={() => launchQrDowngradeBrowser(true)} loading={qrDowngradeBusy === 'launch_both'}>
                    <Sparkles className="h-3.5 w-3.5" /> 启动浏览器 (QR降级 + Automa + HeroSMS)
                  </ActionBtn>
                  <ActionBtn onClick={() => launchQrDowngradeBrowser(false)} loading={qrDowngradeBusy === 'launch_shell'}>
                    <Globe className="h-3.5 w-3.5" /> 仅开 Cloud Shell + Automa
                  </ActionBtn>
                  <a
                    href="/api/pools/qr-downgrade/automa-workflow"
                    download="google-qr-herosms-recovery.automa.json"
                    className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/10 px-2.5 py-1.5 text-[11px] font-medium text-cyan-200 transition hover:bg-cyan-500/20"
                  >
                    <Download className="h-3.5 w-3.5" /> 下载 Automa 工作流 (.json)
                  </a>
                </div>
              </div>

              {/* 通道 B: 极简 Redroid 手机 + 手机 Chrome 会话导入 + Numberify */}
              <div className="space-y-2 rounded-lg border border-slate-800 bg-[#070b14] p-3">
                <p className="text-[11px] leading-relaxed text-slate-400">
                  <strong className="text-slate-200">通道 B（极简手机 Redroid 13 · ~450MB 内存 · 秒级热启）：</strong>
                  支持将上方账号的登录 Cookie 与固定代理一键导入手机 Chrome，或粘贴 <code className="text-amber-300">g.co/verify/XXXXXX</code> 链接走代理打开、通过 Numberify 发短信。
                </p>
                <div className="flex flex-wrap items-center gap-2">
                  <input
                    type="text"
                    value={androidVerifyUrl}
                    onChange={(e) => setAndroidVerifyUrl(e.target.value)}
                    placeholder="粘贴 g.co/verify/GMNETSjz 或手机 Chrome 目标网址 (留空默认 Google 账号页)..."
                    className="min-w-[260px] flex-1 rounded-lg border border-slate-700 bg-[#060911] px-3 py-1.5 font-mono text-xs text-slate-100 placeholder:text-slate-500 focus:border-amber-400 focus:outline-none"
                  />
                  <ActionBtn variant="warning" onClick={() => importSessionToAndroidChrome()} loading={androidBusy.startsWith('import:')}>
                    <Smartphone className="h-3.5 w-3.5" /> 同步并固化到手机Chrome
                  </ActionBtn>
                  {androidStatus?.emulator_online && (
                    <ActionBtn variant="default" onClick={captureMobileSessionFromPool} loading={androidBusy === 'capture'} title="从当前手机 Chrome 回写固化到模拟器与主机库">
                      <Save className="h-3.5 w-3.5" /> 固化当前手机
                    </ActionBtn>
                  )}
                  <ActionBtn variant="primary" onClick={autoStepAndroidRecovery} loading={androidBusy === 'auto_step'}>
                    <Sparkles className="h-3.5 w-3.5" /> 一键全自动 (启机+装XAPK+挂Clash+过引导)
                  </ActionBtn>
                  <ActionBtn onClick={launchAndroidEmulator} loading={androidBusy === 'launch'}>
                    <Monitor className="h-3.5 w-3.5" /> 仅启动 + 挂代理
                  </ActionBtn>
                  <ActionBtn onClick={() => openVerifyInEmulator(false)} loading={androidBusy === 'open_verify'}>
                    <ExternalLink className="h-3.5 w-3.5" /> 手机打开链接
                  </ActionBtn>
                  <ActionBtn variant="success" onClick={() => launchAndroidApp('gmail')} loading={androidBusy === 'app:gmail'}>
                    <Globe className="h-3.5 w-3.5" /> 打开 Gmail App
                  </ActionBtn>
                  <ActionBtn variant="primary" onClick={() => launchAndroidApp('add_google_account')} loading={androidBusy === 'app:add_google_account'}>
                    <KeyRound className="h-3.5 w-3.5" /> 添加Google账号
                  </ActionBtn>
                  <ActionBtn variant="success" onClick={openNumberifyInEmulator} loading={androidBusy === 'numberify'}>
                    <Globe className="h-3.5 w-3.5" /> 打开 Numberify 发短信
                  </ActionBtn>
                  {androidStatus?.emulator_online && (
                    <ActionBtn variant="danger" onClick={stopAndroidEmulator} loading={androidBusy === 'stop'}>
                      <Power className="h-3.5 w-3.5" /> 停机省内存
                    </ActionBtn>
                  )}
                </div>
                {Array.isArray(androidStatus?.saved_chrome_sessions) && androidStatus.saved_chrome_sessions.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1.5 pt-1 text-[11px]">
                    <span className="text-slate-400">手机已固化登录态:</span>
                    {androidStatus.saved_chrome_sessions.slice(0, 8).map((sv) => {
                      const isAct = androidStatus?.active_chrome_session?.key === sv.key;
                      const lbl = sv.email || (sv.pool ? `${sv.pool}/${sv.account}` : sv.account) || sv.key;
                      return (
                        <button
                          key={sv.key}
                          type="button"
                          onClick={() => restoreMobileSessionFromPool(sv.key)}
                          className={`rounded border px-2 py-0.5 font-mono text-[10px] transition ${
                            isAct ? 'border-emerald-400/70 bg-emerald-500/20 text-emerald-100' : 'border-slate-700 bg-slate-900 text-slate-300 hover:border-amber-400/60'
                          }`}
                        >
                          {androidBusy === `restore:${sv.key}` ? '切换中...' : `${lbl} · :${sv.proxy_port || 7890}`}
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            </div>
          )}

          {remoteDesktopOpen && (supportsAndroidRecovery || activePool === 'social-mobile') && isActive && (
            <RemoteDesktopViewer
              target={remoteDesktopTarget}
              onTargetChange={setRemoteDesktopTarget}
              onClose={() => setRemoteDesktopOpen(false)}
            />
          )}

          {activePool === 'antigravity' && !(clientAppsSnap?.ok || localBridges?.companion?.ok) && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-[#0b1120] px-3 py-2 text-xs text-slate-300">
              <span>未检测到本机切换助手 (:8046)，如需一键切换本机 IDE/CLI 账号可启用助手。</span>
              <ActionBtn
                size="xs"
                variant="primary"
                onClick={() => setCompanionGuideOpen({ account: '', email: '', actionLabel: '连接本机桌面 Antigravity' })}
              >
                <Terminal className="h-3 w-3" /> 启用本机切换助手
              </ActionBtn>
            </div>
          )}

          {gmailImportModal.open && (() => {
            const gmails = gmailImportModal.directoryGmails || [];
            const poolEmailMap = new Map();
            for (const a of (detail?.accounts || [])) {
              if (activePool === 'social-mobile' && gmailImportModal.socialPlatform && a.platform !== gmailImportModal.socialPlatform) continue;
              const ce = canonicalEmailClient(a?.email || a?.username || '');
              if (!ce || !ce.includes('@')) continue;
              const arr = poolEmailMap.get(ce) || [];
              arr.push({ name: a.name, status: a.status || '', usable: Boolean(a.usable) });
              poolEmailMap.set(ce, arr);
            }
            const getSealLevel = (g) => g?.gmail_session?.seal_level || 'unsealed';
            const getCanon = (g) => g?.canonical_email || canonicalEmailClient(g?.display_email || '');
            const hasCreds = (g) => Boolean(g?.has_password || g?.gmail_session?.can_auto_login);
            const getBanInfo = (g) => g?.provider_bans?.[activePool] || null;

            const counts = {
              all: gmails.length,
              not_in_pool: gmails.filter((g) => !poolEmailMap.has(getCanon(g))).length,
              sealed: gmails.filter((g) => getSealLevel(g) === 'sealed').length,
              staged: gmails.filter((g) => getSealLevel(g) === 'staged').length,
              unsealed: gmails.filter((g) => getSealLevel(g) === 'unsealed').length,
              has_creds: gmails.filter((g) => hasCreds(g)).length,
              banned: gmails.filter((g) => Boolean(getBanInfo(g))).length,
            };

            const q = gmailImportModal.search.trim().toLowerCase();
            const filteredGmails = gmails.filter((g) => {
              const ce = getCanon(g);
              const lvl = getSealLevel(g);
              const inPool = poolEmailMap.has(ce);
              const isBanned = Boolean(getBanInfo(g));
              if (gmailImportModal.filterStatus === 'not_in_pool' && inPool) return false;
              if (gmailImportModal.filterStatus === 'sealed' && lvl !== 'sealed') return false;
              if (gmailImportModal.filterStatus === 'staged' && lvl !== 'staged') return false;
              if (gmailImportModal.filterStatus === 'unsealed' && lvl !== 'unsealed') return false;
              if (gmailImportModal.filterStatus === 'has_creds' && !hasCreds(g)) return false;
              if (gmailImportModal.filterStatus === 'banned' && !isBanned) return false;
              if (q) {
                const slotsText = (poolEmailMap.get(ce) || []).map((x) => `${x.name} ${x.status}`).join(' ');
                const hay = `${ce} ${g?.display_email || ''} ${g?.recovery_email || ''} ${slotsText}`.toLowerCase();
                if (!hay.includes(q)) return false;
              }
              return true;
            });

            const selectableGmails = gmailImportModal.filterStatus === 'banned'
              ? filteredGmails
              : filteredGmails.filter((g) => !getBanInfo(g));
            const filteredEmails = selectableGmails.map(getCanon);
            const selectedSet = new Set(gmailImportModal.selectedEmails);
            const filteredSelectedCount = filteredEmails.filter((e) => selectedSet.has(e)).length;
            const allFilteredSelected = filteredEmails.length > 0 && filteredSelectedCount === filteredEmails.length;
            const notInPoolFilteredEmails = filteredGmails.filter((g) => !poolEmailMap.has(getCanon(g))).map(getCanon);
            const eligibleFilteredEmails = filteredGmails
              .filter((g) => getSealLevel(g) === 'sealed' || (gmailImportModal.includeUnsealedCreds && hasCreds(g)))
              .map(getCanon);
            const allDirectoryEmails = gmails.map(getCanon);

            const toggleEmailRow = (ce, visibleList, shiftKey) => {
              setGmailImportModal((p) => {
                const cur = new Set(p.selectedEmails);
                const targetChecked = !cur.has(ce);
                if (shiftKey && p.lastClickedEmail) {
                  const i1 = visibleList.indexOf(p.lastClickedEmail);
                  const i2 = visibleList.indexOf(ce);
                  if (i1 >= 0 && i2 >= 0) {
                    const lo = Math.min(i1, i2);
                    const hi = Math.max(i1, i2);
                    for (let i = lo; i <= hi; i++) {
                      if (targetChecked) cur.add(visibleList[i]);
                      else cur.delete(visibleList[i]);
                    }
                    return { ...p, selectedEmails: [...cur], lastClickedEmail: ce };
                  }
                }
                if (targetChecked) cur.add(ce);
                else cur.delete(ce);
                return { ...p, selectedEmails: [...cur], lastClickedEmail: ce };
              });
            };

            const selectAddBatch = (emailsToAdd) => {
              setGmailImportModal((p) => {
                const cur = new Set(p.selectedEmails);
                for (const em of emailsToAdd) cur.add(em);
                return { ...p, selectedEmails: [...cur] };
              });
            };

            const batchRows = parseBatchGmailLines(gmailImportModal.batchText);
            const pasteTokens = Array.from(
              new Set(
                String(gmailImportModal.pasteMatchText || '')
                  .split(/[\s,;|]+/)
                  .map((tok) => canonicalEmailClient(tok.split('----')[0]))
                  .filter((tok) => tok.includes('@')),
              ),
            );
            const dirSet = new Set(allDirectoryEmails);
            const pasteMatched = pasteTokens.filter((tok) => dirSet.has(tok));
            const pasteUnmatched = pasteTokens.filter((tok) => !dirSet.has(tok));

            return (
              <div
                className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
                onClick={(e) => {
                  if (e.target === e.currentTarget) setGmailImportModal((p) => ({ ...p, open: false }));
                }}
              >
                <div className="max-h-[90vh] w-full max-w-xl space-y-3 overflow-y-auto rounded-xl border border-cyan-500/45 bg-[#090d16] p-5 text-xs shadow-2xl">
                  <div className="flex items-center justify-between border-b border-slate-800 pb-3">
                    <div className="flex items-center gap-2">
                      <Lock className="h-4 w-4 text-cyan-400" />
                      <h3 className="text-sm font-semibold text-slate-100">
                        {gmailImportModal.mode === 'sealed'
                          ? `导入已固化 Gmail · ${detail?.label || activePool}`
                          : `绑定并登录 Gmail · ${detail?.label || activePool}`}
                        {gmailImportModal.slot ? ` (${gmailImportModal.slot})` : ''}
                      </h3>
                    </div>
                    <button
                      type="button"
                      onClick={() => setGmailImportModal((p) => ({ ...p, open: false }))}
                      className="rounded-md p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
                      title="关闭弹窗"
                    >
                      <X className="h-4 w-4" />
                    </button>
                  </div>

                  {gmailImportModal.mode === 'sealed' ? (
                    <div className="space-y-2.5">
                      {activePool === 'social-mobile' && (
                        <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/5 p-2.5 space-y-2">
                          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                            <label className="block text-[11px] text-slate-300">
                              <span className="mb-1 block text-[10px] text-slate-400">目标社媒平台（为每个 Gmail 建独立隔离手机）</span>
                              <select
                                value={gmailImportModal.socialPlatform || 'youtube'}
                                onChange={(e) => setGmailImportModal((p) => ({ ...p, socialPlatform: e.target.value }))}
                                className="w-full rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 focus:border-emerald-500 focus:outline-none"
                              >
                                {(detail?.extra?.platforms || [
                                  { id: 'youtube', label: 'YouTube' },
                                  { id: 'reddit', label: 'Reddit' },
                                  { id: 'x', label: 'X (Twitter)' },
                                  { id: 'tiktok', label: 'TikTok' },
                                  { id: 'instagram', label: 'Instagram' },
                                  { id: 'facebook', label: 'Facebook' },
                                  { id: 'multi', label: '通用手机 (Chrome/多App)' },
                                  { id: 'douyin', label: '抖音' },
                                  { id: 'xiaohongshu', label: '小红书' },
                                ]).map((pl) => (
                                  <option key={pl.id} value={pl.id}>
                                    {pl.label}{pl.apk_cached ? ' (APK已缓存)' : ''}
                                  </option>
                                ))}
                              </select>
                            </label>
                            <label className="block text-[11px] text-slate-300">
                              <span className="mb-1 block text-[10px] text-slate-400">硬件设备指纹模板</span>
                              <select
                                value={gmailImportModal.socialDeviceTemplate || ''}
                                onChange={(e) => setGmailImportModal((p) => ({ ...p, socialDeviceTemplate: e.target.value }))}
                                className="w-full rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 focus:border-emerald-500 focus:outline-none"
                              >
                                <option value="">随机生成并永久固化</option>
                                {(detail?.extra?.device_templates || []).map((dt) => (
                                  <option key={dt.id} value={dt.id}>{dt.label} ({dt.model})</option>
                                ))}
                              </select>
                            </label>
                          </div>
                          <label className="inline-flex cursor-pointer items-center gap-1.5 text-[11px] text-slate-300">
                            <input
                              type="checkbox"
                              checked={Boolean(gmailImportModal.socialLaunchAfterImport)}
                              onChange={(e) => setGmailImportModal((p) => ({ ...p, socialLaunchAfterImport: e.target.checked }))}
                              className="h-3.5 w-3.5 rounded border-slate-600 bg-slate-800 accent-emerald-500"
                            />
                            <span>导入后立即启动隔离手机并注入 Chrome Cookie（不勾选则创建独立槽位，首次点击「手机屏幕」时自动注入）</span>
                          </label>
                        </div>
                      )}
                      <div className="flex flex-wrap items-center gap-2">
                        <div className="relative flex-1 min-w-[200px]">
                          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
                          <input
                            type="text"
                            value={gmailImportModal.search}
                            onChange={(e) => setGmailImportModal((p) => ({ ...p, search: e.target.value }))}
                            placeholder="搜索邮箱..."
                            className="w-full rounded-md border border-slate-700 bg-[#0e1422] py-1.5 pl-8 pr-7 text-[11px] text-slate-100 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none"
                          />
                          {gmailImportModal.search && (
                            <button
                              type="button"
                              onClick={() => setGmailImportModal((p) => ({ ...p, search: '' }))}
                              className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-200"
                              title="清空搜索"
                            >
                              <X className="h-3 w-3" />
                            </button>
                          )}
                        </div>
                        <div className="flex items-center gap-1">
                          {[
                            ['sealed', '已固化', counts.sealed],
                            ['all', '全部', counts.all],
                            ...(counts.banned > 0 ? [['banned', '已禁止', counts.banned]] : []),
                          ].map(([key, label, cnt]) => (
                            <button
                              key={key}
                              type="button"
                              onClick={() => setGmailImportModal((p) => ({ ...p, filterStatus: key }))}
                              className={`rounded-md border px-2.5 py-1 text-[11px] transition tabular-nums ${
                                gmailImportModal.filterStatus === key
                                  ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-200'
                                  : 'border-slate-800 bg-[#0b101b] text-slate-400 hover:text-slate-200'
                              }`}
                            >
                              {label} ({cnt})
                            </button>
                          ))}
                        </div>
                      </div>

                      <div className="overflow-hidden rounded-lg border border-slate-800 bg-[#070a12]">
                        <div className="flex items-center justify-between gap-2 border-b border-slate-800 bg-[#0c1220] px-3 py-1.5 text-[11px] text-slate-300 select-none">
                          <label className="flex items-center gap-2 cursor-pointer">
                            <input
                              type="checkbox"
                              checked={allFilteredSelected}
                              onChange={() => {
                                if (filteredEmails.length === 0) return;
                                if (allFilteredSelected) {
                                  const fSet = new Set(filteredEmails);
                                  setGmailImportModal((p) => ({
                                    ...p,
                                    selectedEmails: p.selectedEmails.filter((em) => !fSet.has(em)),
                                  }));
                                } else {
                                  selectAddBatch(filteredEmails);
                                }
                              }}
                              className="h-3.5 w-3.5 rounded border-slate-600 bg-slate-800"
                            />
                            <span className="font-medium">
                              全选 ({filteredSelectedCount} / {filteredEmails.length})
                            </span>
                          </label>
                          {selectedSet.size > 0 && (
                            <button
                              type="button"
                              onClick={() => setGmailImportModal((p) => ({ ...p, selectedEmails: [], lastClickedEmail: '' }))}
                              className="text-[11px] text-slate-400 hover:text-slate-200"
                            >
                              清空 ({selectedSet.size})
                            </button>
                          )}
                        </div>
                        <div className="max-h-72 overflow-y-auto divide-y divide-slate-800/60">
                          {gmailImportModal.directoryLoading ? (
                            <div className="p-3 text-slate-400">正在加载...</div>
                          ) : filteredGmails.length === 0 ? (
                            <div className="p-3 text-slate-400">
                              {gmailImportModal.filterStatus === 'sealed'
                                ? '暂无已固化 Gmail，请先在邮箱目录完成固化。'
                                : '没有匹配的 Gmail。'}
                            </div>
                          ) : (
                            filteredGmails.map((g) => {
                              const ce = getCanon(g);
                              const lvl = getSealLevel(g);
                              const banInfo = getBanInfo(g);
                              const checked = selectedSet.has(ce);
                              const poolSlots = poolEmailMap.get(ce) || [];
                              return (
                                <div
                                  key={ce}
                                  role="checkbox"
                                  aria-checked={checked}
                                  onClick={(e) => toggleEmailRow(ce, filteredEmails, e.shiftKey)}
                                  className={`flex items-center justify-between gap-2 px-3 py-1.5 cursor-pointer select-none transition ${
                                    banInfo
                                      ? 'bg-rose-950/20 hover:bg-rose-950/30 opacity-85'
                                      : checked
                                      ? 'bg-cyan-500/10 hover:bg-cyan-500/15'
                                      : 'hover:bg-slate-800/40'
                                  }`}
                                >
                                  <span className="flex items-center gap-2 min-w-0">
                                    <input
                                      type="checkbox"
                                      checked={checked}
                                      onChange={() => {}}
                                      className="h-3.5 w-3.5 rounded border-slate-600 bg-slate-800 shrink-0"
                                    />
                                    <span className={`font-mono truncate ${banInfo ? 'text-rose-200 line-through' : 'text-slate-200'}`}>{ce}</span>
                                  </span>
                                  <span className="flex items-center gap-1.5 shrink-0 text-[10px]">
                                    {banInfo && (
                                      <>
                                        <span
                                          className="rounded border border-rose-500/40 bg-rose-500/15 px-1.5 py-0.5 text-rose-200"
                                          title={banInfo.reason || `被 ${activePool} 模型服务商禁止`}
                                        >
                                          被服务商禁止
                                        </span>
                                        <button
                                          type="button"
                                          onClick={(e) => {
                                            e.stopPropagation();
                                            setProviderBanForPool(activePool, { email: ce, account: banInfo.slot || '', banned: false });
                                          }}
                                          className="rounded border border-slate-700 bg-slate-800 px-1.5 py-0.5 text-slate-200 hover:border-cyan-500/60 hover:text-cyan-200"
                                          title="解除此邮箱在当前服务商的禁止标记"
                                        >
                                          解除
                                        </button>
                                      </>
                                    )}
                                    {poolSlots.length > 0 && (
                                      <span className="rounded bg-sky-500/15 px-1.5 py-0.5 text-sky-300">
                                        已在池
                                      </span>
                                    )}
                                    {lvl === 'sealed' ? (
                                      <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-emerald-300">已固化</span>
                                    ) : lvl === 'staged' ? (
                                      <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-amber-300">待重验</span>
                                    ) : (
                                      <span className="rounded bg-slate-800 px-1.5 py-0.5 text-slate-400">未固化</span>
                                    )}
                                  </span>
                                </div>
                              );
                            })
                          )}
                        </div>
                      </div>

                      <div className="flex items-center justify-between gap-2 pt-1">
                        <span className="text-[11px] text-slate-400">
                          {activePool === 'social-mobile'
                            ? '自动复用该 Gmail 的专属 Clash 代理端口与密码/2FA 创建独立隔离手机槽位，并在启动手机时自动将固化 Cookie 注入手机 Chromium'
                            : '先在浏览器打开校验已固化 Gmail 登录态，再打开目标平台完成登录并永久保存会话/凭据（同邮箱已存在有效账号自动跳过）'}
                        </span>
                        <div className="flex items-center gap-2">
                          <ActionBtn
                            variant="success"
                            disabled={selectedSet.size === 0}
                            loading={startingImportSlot === '__all__' || Boolean(gmailImportModal.slot && startingImportSlot === gmailImportModal.slot)}
                            onClick={async () => {
                              const accts = gmailImportModal.slot ? [gmailImportModal.slot] : null;
                              const ems = [...gmailImportModal.selectedEmails];
                              const smPlat = gmailImportModal.socialPlatform || 'youtube';
                              const smTpl = gmailImportModal.socialDeviceTemplate || '';
                              const smLaunch = Boolean(gmailImportModal.socialLaunchAfterImport);
                              setGmailImportModal((p) => ({ ...p, open: false }));
                              if (activePool === 'social-mobile') {
                                await importSealedGmailsToSocial({
                                  emails: ems,
                                  slot: accts?.[0] || '',
                                  platform: smPlat,
                                  deviceTemplate: smTpl,
                                  launchAndInject: smLaunch,
                                });
                              } else {
                                await startImportSealedGmails(accts, ems, {
                                  only_sealed: true,
                                  include_staged: false,
                                  verify_online: true,
                                  auto_login_gmail: false,
                                  interactive_handoff: true,
                                });
                              }
                            }}
                          >
                            <Lock className="h-3.5 w-3.5" />
                            导入选中 ({selectedSet.size})
                          </ActionBtn>
                          <ActionBtn type="button" onClick={() => setGmailImportModal((p) => ({ ...p, open: false }))}>
                            取消
                          </ActionBtn>
                        </div>
                      </div>
                    </div>
                  ) : (
                    <form
                      className="space-y-3"
                      onSubmit={async (e) => {
                        e.preventDefault();
                        const emSingle = gmailImportModal.email.trim();
                        if (!emSingle && batchRows.length === 0) {
                          notify('请填写 Gmail 邮箱地址，或在下方粘贴批量多行账号', 'warning');
                          return;
                        }
                        const accts = gmailImportModal.slot ? [gmailImportModal.slot] : null;
                        const _isUiToken = (v) => /^agui-[0-9a-f]{16,}$/i.test(String(v || '').trim());
                        if (_isUiToken(gmailImportModal.password) || batchRows.some((r) => _isUiToken(r.password))) {
                          notify('检测到控制台访问令牌 (agui-...) 被浏览器误填进 Google 密码栏，已拦截，请重新输入真实密码', 'error');
                          return;
                        }
                        const emails = batchRows.length > 0
                          ? batchRows.map((r) => r.email)
                          : [emSingle];
                        setGmailImportModal((p) => ({ ...p, open: false }));
                        await startImportSealedGmails(accts, emails, {
                          only_sealed: false,
                          password: gmailImportModal.password,
                          totp_secret: gmailImportModal.totpSecret.trim(),
                          recovery_email: gmailImportModal.recoveryEmail.trim(),
                          ...(batchRows.length > 0 ? { gmail_accounts: batchRows } : {}),
                        });
                      }}
                    >
                      <div className="space-y-1.5 rounded-lg border border-slate-800/90 bg-[#0b101b] p-3">
                        <div className="text-[11px] font-medium text-slate-300">单账号快捷录入（下方批量文本框留空时生效）</div>
                        <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                          <input
                            type="email"
                            value={gmailImportModal.email}
                            onChange={(e) => setGmailImportModal((p) => ({ ...p, email: e.target.value }))}
                            placeholder="Gmail 邮箱 (如 user@gmail.com)"
                            className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none"
                          />
                          <input
                            type="password"
                            name="pool_gmail_import_password"
                            autoComplete="new-password"
                            data-lpignore="true"
                            data-1p-ignore="true"
                            value={gmailImportModal.password}
                            onChange={(e) => setGmailImportModal((p) => ({ ...p, password: e.target.value }))}
                            placeholder="Google 登录密码 (可选，已保存或纯手工可留空)"
                            className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none"
                          />
                          <input
                            type="text"
                            value={gmailImportModal.totpSecret}
                            onChange={(e) => setGmailImportModal((p) => ({ ...p, totpSecret: e.target.value }))}
                            placeholder="2FA TOTP 密钥 (Base32，自动生成 6 位码)"
                            className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-slate-100 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none"
                          />
                          <input
                            type="text"
                            value={gmailImportModal.recoveryEmail}
                            onChange={(e) => setGmailImportModal((p) => ({ ...p, recoveryEmail: e.target.value }))}
                            placeholder="辅助验证邮箱 (可选)"
                            className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none"
                          />
                        </div>
                      </div>

                      <div className="space-y-2 rounded-lg border border-emerald-500/30 bg-[#0b1218] p-3">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-2">
                            <span className="text-[11px] font-medium text-emerald-200">批量多行导入（填写此处优先按批量执行）</span>
                            <span className={`rounded px-1.5 py-0.5 text-[10px] tabular-nums ${
                              batchRows.length > 0 ? 'bg-emerald-500/20 text-emerald-300' : 'bg-slate-800 text-slate-400'
                            }`}>
                              已识别 {batchRows.length} 个账号
                            </span>
                          </div>
                          <div className="flex items-center gap-2">
                            <label className="inline-flex cursor-pointer items-center gap-1 rounded-md border border-slate-700 bg-slate-800/80 px-2 py-1 text-[11px] text-slate-200 hover:border-emerald-500/50 hover:text-emerald-200">
                              <Upload className="h-3 w-3" /> 导入 .txt / .csv
                              <input
                                type="file"
                                accept=".txt,.csv,.tsv,.list"
                                className="hidden"
                                onChange={async (e) => {
                                  const f = e.target.files?.[0];
                                  e.target.value = '';
                                  if (!f) return;
                                  const txt = await f.text();
                                  setGmailImportModal((p) => ({
                                    ...p,
                                    batchText: p.batchText.trim() ? `${p.batchText.trim()}\n${txt}` : txt,
                                  }));
                                }}
                              />
                            </label>
                            {gmailImportModal.batchText && (
                              <ActionBtn size="xs" onClick={() => setGmailImportModal((p) => ({ ...p, batchText: '' }))}>
                                清空
                              </ActionBtn>
                            )}
                          </div>
                        </div>
                        <textarea
                          rows={6}
                          value={gmailImportModal.batchText}
                          onChange={(e) => setGmailImportModal((p) => ({ ...p, batchText: e.target.value }))}
                          placeholder="每行一条，支持 ---- / Tab / 逗号 / 竖线 / 空格分隔：&#10;user1@gmail.com----Password123----BASE32TOTPKEY----recovery1@example.com&#10;user2@gmail.com----Password456----BASE32TOTPKEY2"
                          className="w-full rounded-md border border-slate-700 bg-[#080d16] px-2.5 py-2 font-mono text-[11px] text-slate-200 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                        />
                        {batchRows.length > 0 && (
                          <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-slate-300">
                            <span className="text-slate-400">预览:</span>
                            {batchRows.slice(0, 4).map((r) => (
                              <span key={r.email} className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900/90 px-1.5 py-0.5 font-mono">
                                <span>{r.email}</span>
                                {r.password && <span className="text-cyan-300">密码</span>}
                                {r.totp_secret && <span className="text-violet-300">2FA</span>}
                              </span>
                            ))}
                            {batchRows.length > 4 && <span className="text-slate-400">... 等共 {batchRows.length} 个</span>}
                          </div>
                        )}
                      </div>

                      <div className="flex justify-end gap-2">
                        <ActionBtn type="submit" variant="success">
                          <Lock className="h-3.5 w-3.5" />
                          {batchRows.length > 0
                            ? `批量自动登录并导入 (${batchRows.length}) → ${activePool}`
                            : `自动登录 Gmail 并导入 ${activePool}`}
                        </ActionBtn>
                        <ActionBtn type="button" onClick={() => setGmailImportModal((p) => ({ ...p, open: false }))}>
                          取消
                        </ActionBtn>
                      </div>
                    </form>
                  )}
                </div>
              </div>
            );
          })()}

          {addOpen && (
            <div
              className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
              onClick={(e) => {
                if (e.target === e.currentTarget) closeAddModal();
              }}
            >
              <div className="max-h-[88vh] w-full max-w-3xl space-y-3.5 overflow-y-auto rounded-xl border border-emerald-500/40 bg-[#090d16] p-5 text-xs shadow-2xl">
                <div className="flex items-center justify-between border-b border-slate-800 pb-3">
                  <div className="flex items-center gap-2">
                    <UserPlus className="h-4 w-4 text-emerald-400" />
                    <h3 className="text-sm font-semibold text-slate-100">
                      新增账号 · {detail?.label || activePool}
                    </h3>
                  </div>
                  <button
                    type="button"
                    onClick={closeAddModal}
                    className="rounded-md p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
                    title="关闭弹窗"
                  >
                    <X className="h-4 w-4" />
                  </button>
                </div>
              {activePool === 'cursor' && (
                <div className="flex flex-wrap items-center gap-2 border-b border-slate-800/80 pb-2">
                  <button
                    type="button"
                    onClick={() => setAddMode('auto')}
                    className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-[11px] font-medium transition ${
                      addMode !== 'import'
                        ? 'border-emerald-500/60 bg-emerald-500/15 text-emerald-200'
                        : 'border-slate-800 text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    <Sparkles className="h-3.5 w-3.5" /> 自动登录 / Token / API Key 入池
                  </button>
                  <button
                    type="button"
                    onClick={() => setAddMode('import')}
                    className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-[11px] font-medium transition ${
                      addMode === 'import'
                        ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-200'
                        : 'border-slate-800 text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    <Upload className="h-3.5 w-3.5" /> 导入 auth.json / Cookie JSON
                  </button>
                </div>
              )}
              {activePool === 'cursor' && addMode === 'import' && (
                <form onSubmit={submitImportSession} className="space-y-2.5">
                  <div className="rounded-md border border-cyan-500/25 bg-cyan-500/10 px-2.5 py-1.5 text-[11px] text-cyan-200">
                    支持直接粘贴 <span className="font-mono">WorkosCursorSessionToken (user_...::eyJ...)</span> 或 <span className="font-mono">~/.config/cursor/auth.json</span>（含 accessToken / refreshToken），自动隔离存储并兼容 <span className="font-mono">XDG_CONFIG_HOME</span> 探活与切号。
                  </div>
                  <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                    <input
                      type="text"
                      value={importForm.email}
                      onChange={(e) => setImportForm((p) => ({ ...p, email: e.target.value }))}
                      placeholder="Cursor 账号邮箱 (如 user@outlook.com)"
                      className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none"
                    />
                    <input
                      type="text"
                      value={importForm.note}
                      onChange={(e) => setImportForm((p) => ({ ...p, note: e.target.value }))}
                      placeholder="备注 / 套餐 (如 ultra / pro)"
                      className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none"
                    />
                  </div>
                  <textarea
                    rows={3}
                    value={importForm.infoText}
                    onChange={(e) => setImportForm((p) => ({ ...p, infoText: e.target.value }))}
                    placeholder='粘贴 WorkosCursorSessionToken (user_...::eyJ...) 或 auth.json 内容: {"accessToken": "...", "refreshToken": "..."}'
                    className="w-full rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-[11px] text-slate-200 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none"
                  />
                  <div className="flex justify-end gap-1.5">
                    <ActionBtn type="submit" variant="success" loading={importingSession}>
                      <Upload className="h-3 w-3" /> 导入 Cursor 账号
                    </ActionBtn>
                    <ActionBtn type="button" onClick={() => setAddOpen(false)}>取消</ActionBtn>
                  </div>
                </form>
              )}
              {activePool === 'workbuddy' && (
                <div className="flex flex-wrap items-center gap-2 border-b border-slate-800/80 pb-2">
                  <button
                    type="button"
                    onClick={() => setAddMode('local_oauth')}
                    className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-[11px] font-medium transition ${
                      addMode === 'local_oauth'
                        ? 'border-emerald-500/60 bg-emerald-500/15 text-emerald-200'
                        : 'border-slate-800 text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    <Globe className="h-3.5 w-3.5" /> 本机浏览器登录（跳转 WorkBuddy 页面）
                  </button>
                  <button
                    type="button"
                    onClick={() => setAddMode('server')}
                    className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-[11px] font-medium transition ${
                      addMode === 'server'
                        ? 'border-amber-500/60 bg-amber-500/15 text-amber-200'
                        : 'border-slate-800 text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    <Server className="h-3.5 w-3.5" /> 服务器自动 / 桌面登录（雷神沙箱）
                  </button>
                  <button
                    type="button"
                    onClick={() => setAddMode('import')}
                    className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-[11px] font-medium transition ${
                      addMode === 'import'
                        ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-200'
                        : 'border-slate-800 text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    <Upload className="h-3.5 w-3.5" /> 导入 .info 会话文件
                  </button>
                </div>
              )}

              {isWebPool && (
                <div className="flex flex-wrap items-center gap-2 border-b border-slate-800/80 pb-2">
                  <button
                    type="button"
                    onClick={() => setAddMode('local_browser')}
                    className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-[11px] font-medium transition ${
                      addMode === 'local_browser'
                        ? 'border-emerald-500/60 bg-emerald-500/15 text-emerald-200'
                        : 'border-slate-800 text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    <Globe className="h-3.5 w-3.5" /> 💻 本机浏览器登录并导入（ThinkBook 推荐）
                  </button>
                  <button
                    type="button"
                    onClick={() => setAddMode('sandbox')}
                    className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-[11px] font-medium transition ${
                      addMode === 'sandbox'
                        ? 'border-amber-500/60 bg-amber-500/15 text-amber-200'
                        : 'border-slate-800 text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    <Server className="h-3.5 w-3.5" /> 🖥️ 服务器沙箱登录（雷神节点 Xvfb/:0）
                  </button>
                </div>
              )}

              {isWebPool && addMode === 'local_browser' ? (
                <div className="space-y-3">
                  {/* Live channel probe bar */}
                  <div className="space-y-2 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-3 py-2.5 text-[11px] text-emerald-100">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5 font-semibold text-emerald-200">
                        <Shield className="h-3.5 w-3.5 shrink-0" />
                        浏览器 ↔ 本机直连（支持 Chrome 扩展跨站 Cookie / 本机 Companion :8046 / DSH :8791）
                      </div>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className={`rounded border px-1.5 py-0.5 text-[10px] ${localBridges?.extension?.ok ? 'border-emerald-400/50 bg-emerald-500/20 text-emerald-200' : 'border-slate-700 bg-slate-900/60 text-slate-400'}`}>
                          {localBridges?.extension?.ok ? '✅ Chrome 扩展在线' : 'Chrome 扩展未装'}
                        </span>
                        <span className={`rounded border px-1.5 py-0.5 text-[10px] ${localBridges?.companion?.ok ? 'border-emerald-400/50 bg-emerald-500/20 text-emerald-200' : 'border-slate-700 bg-slate-900/60 text-slate-400'}`}>
                          {localBridges?.companion?.ok ? `✅ Companion :8046 (${localBridges.companion.hostname || 'local'})` : 'Companion :8046 离线'}
                        </span>
                        <span className={`rounded border px-1.5 py-0.5 text-[10px] ${localBridges?.dsh?.thinkbook_reachable ? 'border-cyan-400/50 bg-cyan-500/20 text-cyan-200' : 'border-slate-700 bg-slate-900/60 text-slate-400'}`}>
                          {localBridges?.dsh?.thinkbook_reachable ? '✅ DSH ThinkBook 通' : 'DSH 离线'}
                        </span>
                        <ActionBtn type="button" size="xs" loading={probingBridges} onClick={() => refreshLocalBridges(activePool)}>
                          刷新通道
                        </ActionBtn>
                      </div>
                    </div>
                    <p className="leading-relaxed text-emerald-200/85">
                      已打通网页到本机 Chrome / Native Host 通道：如果你已在日常 Chrome 登录了目标账号，下方点<strong>一键直采</strong>即可免输密码/2FA 瞬间入池；如需新登其他号，点<strong>一键弹出本机隔离 Chrome</strong>完成登录自动回收并入池，无需手工复制命令。
                    </p>
                  </div>

                  {/* Option 1: Instant cookie extraction from already-logged-in local Chrome */}
                  <div className="rounded-lg border border-cyan-500/25 bg-[#0e1422] p-3 space-y-2.5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-semibold text-cyan-200">⚡ 方式 A（最快免重登）：直接从本机已登录 Chrome 采集会话并入池</span>
                      {!localBridges?.extension?.ok && (
                        <a
                          href="/api/bootstrap/browser-bridge-extension.zip"
                          download="aigroupchat-browser-bridge.zip"
                          className="inline-flex items-center gap-1 rounded border border-cyan-500/40 bg-cyan-500/15 px-2 py-0.5 text-[10px] text-cyan-200 hover:bg-cyan-500/25"
                        >
                          <Download className="h-3 w-3" /> 下载 Chrome 桥接扩展 (.zip)
                        </a>
                      )}
                    </div>
                    <div className="grid grid-cols-1 gap-2 md:grid-cols-4">
                      <select
                        value={selectedChromeProfile}
                        onChange={(e) => setSelectedChromeProfile(e.target.value)}
                        className="md:col-span-2 rounded-md border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-slate-100 focus:border-cyan-500 focus:outline-none"
                      >
                        {localBridges?.extension?.ok && (
                          <option value="__extension__">🌟 当前 Chrome 活动会话（扩展 chrome.cookies 跨站直采）</option>
                        )}
                        {(localBridges?.companion?.chrome_profiles || localBridges?.dsh?.chrome_profiles || []).map((prof) => {
                          const hasPool = (prof.detected_pools || []).includes(activePool);
                          const mailHint = prof.primary_email || (prof.emails || []).slice(0, 2).join(', ') || '未见邮箱';
                          return (
                            <option key={prof.id} value={prof.profile}>
                              {hasPool ? '🟢 ' : '⚪ '}{prof.profile} ({prof.display_name}) · {mailHint}
                            </option>
                          );
                        })}
                        {!(localBridges?.extension?.ok) && !(localBridges?.companion?.chrome_profiles || localBridges?.dsh?.chrome_profiles || []).length && (
                          <option value="">自动探测本机 Chrome 默认 Profile</option>
                        )}
                      </select>
                      <input
                        type="text"
                        value={importForm.email}
                        onChange={(e) => setImportForm((p) => ({ ...p, email: e.target.value }))}
                        placeholder="账号邮箱 (可留空自动识别)"
                        className="rounded-md border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none"
                      />
                      <ActionBtn
                        type="button"
                        variant="success"
                        loading={extractingChrome}
                        onClick={() => oneClickExtractChromeSession()}
                      >
                        <Sparkles className="h-3.5 w-3.5" /> 一键直采 Chrome 会话入池
                      </ActionBtn>
                    </div>
                  </div>

                  {/* Option 2: 1-click launch isolated ThinkBook Chrome window */}
                  <div className="rounded-lg border border-emerald-500/25 bg-[#0e1422] p-3 space-y-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <div className="font-semibold text-emerald-200">🌐 方式 B（新登账号）：一键在本机打开隔离 Chrome 窗口并自动采集</div>
                        <div className="text-[11px] text-slate-400">
                          自动对齐服务器专属独立 Clash 节点（Patchright + 同 IP / 同语言指纹隔离，严禁共用 AWS :7890），支持 Passkey / 2FA；登录完成后关闭窗口或点击「立即采集」自动同步 Cookie 与 localStorage 至持久 Profile。
                        </div>
                      </div>
                      <ActionBtn
                        type="button"
                        variant="primary"
                        loading={Boolean(localPopupJob && !['succeeded', 'failed', 'cancelled'].includes(localPopupJob.status))}
                        onClick={() => launchLocalChromeLoginPopup()}
                      >
                        <ExternalLink className="h-3.5 w-3.5" /> 一键弹出本机隔离 Chrome 登录
                      </ActionBtn>
                    </div>
                    {localPopupJob && (
                      <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-cyan-500/35 bg-cyan-500/10 px-3 py-2 text-[11px] text-cyan-100">
                        <div className="space-y-0.5">
                          <div className="font-semibold">
                            状态: <span className="font-mono">{localPopupJob.status}</span> · 已捕获 Cookie {localPopupJob.cookies_count || 0} 条
                            {(localPopupJob.auth_hits || []).length > 0 && ` · 核心票据: ${localPopupJob.auth_hits.join(', ')}`}
                          </div>
                          {(localPopupJob.proxy_node || localPopupJob.exit_ip) && (
                            <div className="text-[10px] text-emerald-300/90">
                              🔒 隔离出口: {localPopupJob.proxy_node || localPopupJob.proxy}
                              {localPopupJob.proxy_port ? ` (:${localPopupJob.proxy_port})` : ''}
                              {localPopupJob.exit_ip ? ` · ${localPopupJob.exit_country || ''} ${localPopupJob.exit_ip} (${localPopupJob.exit_isp || ''})` : ''}
                            </div>
                          )}
                          {localPopupJob.error && <div className="text-rose-300">{localPopupJob.error}</div>}
                        </div>
                        <div className="flex items-center gap-1.5">
                          {localPopupJob.status === 'succeeded' || localPopupJob.status === 'importing' ? (
                            <span className="text-[11px] text-emerald-300">正在写入账号池...</span>
                          ) : localPopupJob.status === 'failed' && localPopupJob.storage_state ? (
                            <ActionBtn type="button" variant="success" onClick={() => importCapturedLocalPopupJob(localPopupJob)}>
                              🔄 重新入池（已捕获 {localPopupJob.cookies_count || 0} 条 Cookie）
                            </ActionBtn>
                          ) : !['failed', 'cancelled'].includes(localPopupJob.status) && (
                            <ActionBtn type="button" variant="success" onClick={captureLocalPopupNow}>
                              ✅ 我已登录，立即采集入池
                            </ActionBtn>
                          )}
                          <ActionBtn type="button" variant="danger" onClick={cancelLocalPopupJob}>
                            {['succeeded', 'failed', 'cancelled'].includes(localPopupJob.status) ? '关闭' : '取消'}
                          </ActionBtn>
                        </div>
                      </div>
                    )}
                  </div>

                  {/* Option 3: Collapsible manual fallback */}
                  <details className="rounded-lg border border-slate-800 bg-[#0e1422] p-2.5 text-[11px]">
                    <summary className="cursor-pointer select-none font-medium text-slate-400 hover:text-slate-200">
                      高级 / 手工备用导入（原生文件选择器 / 上传 JSON / CLI 独立脚本）
                    </summary>
                    <form onSubmit={submitImportSession} className="mt-2.5 space-y-2">
                      <div className="flex flex-wrap items-center gap-2">
                        {localBridges?.fsAccessApi && (
                          <ActionBtn type="button" onClick={pickLocalCookieJsonFile}>
                            <Upload className="h-3.5 w-3.5" /> Chrome 文件选择器选取 JSON
                          </ActionBtn>
                        )}
                        <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-md border border-dashed border-cyan-500/40 bg-[#090d16] px-2.5 py-1 text-[11px] text-cyan-300 hover:bg-cyan-500/10">
                          <Upload className="h-3.5 w-3.5" /> 上传 storage_state.json
                          <input type="file" accept=".json,application/json" onChange={handleImportInfoFile} className="hidden" />
                        </label>
                        <a
                          href={`/api/pools/${encodeURIComponent(activePool)}/local-login-script`}
                          download={`local_web_login_${activePool}.py`}
                          className="inline-flex items-center gap-1 rounded border border-slate-700 px-2 py-1 text-slate-300 hover:bg-slate-800"
                        >
                          <Download className="h-3 w-3" /> 下载独立脚本
                        </a>
                      </div>
                      <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                        <input
                          type="text"
                          value={importForm.email}
                          onChange={(e) => setImportForm((p) => ({ ...p, email: e.target.value }))}
                          placeholder="账号邮箱 (可选)"
                          className="rounded-md border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none"
                        />
                        <input
                          type="text"
                          value={importForm.note}
                          onChange={(e) => setImportForm((p) => ({ ...p, note: e.target.value }))}
                          placeholder="来源备注"
                          className="rounded-md border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none"
                        />
                      </div>
                      <textarea
                        rows={3}
                        value={importForm.infoText}
                        onChange={(e) => setImportForm((p) => ({ ...p, infoText: e.target.value }))}
                        placeholder="在此粘贴 storage_state.json 或 Cookie JSON 数组..."
                        className="w-full rounded-md border border-slate-700 bg-[#090d16] px-2.5 py-1.5 font-mono text-[11px] text-slate-200 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none"
                      />
                      <div className="flex justify-end gap-1.5">
                        <ActionBtn type="submit" variant="primary" loading={importingSession}>
                          <Upload className="h-3 w-3" /> 手工导入 Cookie JSON
                        </ActionBtn>
                        <ActionBtn type="button" onClick={() => setAddOpen(false)}>取消</ActionBtn>
                      </div>
                    </form>
                  </details>
                </div>
              ) : activePool === 'workbuddy' && addMode === 'local_oauth' ? (
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    startWorkbuddyOAuth({ email: wbOauthForm.email, note: wbOauthForm.note, openPopup: true });
                  }}
                  className="space-y-2.5"
                >
                  <div className="space-y-1 rounded-md border border-emerald-500/25 bg-emerald-500/10 px-2.5 py-1.5 text-[11px] text-emerald-200">
                    <div className="flex flex-wrap items-center gap-2">
                      <Globe className="h-3.5 w-3.5 shrink-0" />
                      点击右侧生成或跳转 <span className="font-mono text-emerald-100">workbuddy.ai</span> 官方登录页面；完成登录后服务端自动获取凭证、分配独立 Clash 端口并同步到 <span className="font-mono">:8046</span>。
                    </div>
                    <div className="text-amber-200/95">
                      ⚠️ 如果当前 Chrome 普通窗口里已经登录过别的 WorkBuddy / Google 账号，直接新标签跳转会自动授权成那个旧号（导致只刷新不新增）。<b>添加新号推荐点「生成无痕用链接」并按 <span className="font-mono">Ctrl+Shift+N</span> 在无痕窗口打开</b>。
                    </div>
                  </div>
                  <div className="space-y-2">
                    <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                      <input
                        type="text"
                        value={wbOauthForm.email}
                        onChange={(e) => setWbOauthForm((p) => ({ ...p, email: e.target.value }))}
                        placeholder="账号邮箱 (可选；留空登录后自动识别)"
                        className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                      />
                      <input
                        type="text"
                        value={wbOauthForm.note}
                        onChange={(e) => setWbOauthForm((p) => ({ ...p, note: e.target.value }))}
                        placeholder="备注 (可选，如: 本机网页新登)"
                        className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                      />
                    </div>
                    <div className="flex flex-wrap items-center justify-end gap-2">
                      <ActionBtn
                        type="button"
                        variant="primary"
                        loading={wbOauthStarting}
                        onClick={() => startWorkbuddyOAuth({ email: wbOauthForm.email, note: wbOauthForm.note, openPopup: false })}
                      >
                        <Copy className="h-3.5 w-3.5" /> 生成无痕用链接
                      </ActionBtn>
                      <ActionBtn type="submit" variant="success" loading={wbOauthStarting}>
                        <ExternalLink className="h-3.5 w-3.5" /> 跳转 WorkBuddy 登录页
                      </ActionBtn>
                      <ActionBtn type="button" onClick={closeAddModal}>取消</ActionBtn>
                    </div>
                  </div>
                </form>
              ) : activePool === 'workbuddy' && addMode === 'import' ? (
                <form onSubmit={submitImportSession} className="space-y-2.5">
                  <div className="flex flex-wrap items-center gap-2 rounded-md border border-amber-500/25 bg-amber-500/10 px-2.5 py-1.5 text-[11px] text-amber-200">
                    <Shield className="h-3.5 w-3.5 shrink-0" />
                    如果你已在桌面客户端导出了 <span className="font-mono">workbuddy-desktop-ai.info</span>，上传或粘贴到下方即可分配独立端口入池（导入后请退出原客户端以防 11140 并发封号）。
                  </div>
                  <div className="grid grid-cols-1 gap-2 md:grid-cols-3">
                    <input
                      type="text"
                      value={importForm.email}
                      onChange={(e) => setImportForm((p) => ({ ...p, email: e.target.value }))}
                      placeholder="账号邮箱 (可选，自动从 JSON 读取)"
                      className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none"
                    />
                    <input
                      type="text"
                      value={importForm.note}
                      onChange={(e) => setImportForm((p) => ({ ...p, note: e.target.value }))}
                      placeholder="来源备注 (如: ThinkBook 桌面导出)"
                      className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none"
                    />
                    <label className="flex cursor-pointer items-center justify-center gap-1.5 rounded-md border border-dashed border-cyan-500/40 bg-[#0e1422] px-2.5 py-1.5 text-[11px] text-cyan-300 hover:bg-cyan-500/10">
                      <Upload className="h-3.5 w-3.5" /> 选择 workbuddy-desktop-ai.info 文件
                      <input type="file" accept=".info,.json,application/json" onChange={handleImportInfoFile} className="hidden" />
                    </label>
                  </div>
                  <textarea
                    rows={4}
                    value={importForm.infoText}
                    onChange={(e) => setImportForm((p) => ({ ...p, infoText: e.target.value }))}
                    placeholder='在此粘贴 workbuddy-desktop-ai.info 的完整 JSON 内容（含 account.uid 与 auth.accessToken）'
                    className="w-full rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-[11px] text-slate-200 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none"
                  />
                  <div className="flex items-center justify-end gap-1.5">
                    <ActionBtn type="submit" variant="primary" loading={importingSession}>
                      <Upload className="h-3 w-3" /> 安全导入并分配专属端口
                    </ActionBtn>
                    <ActionBtn type="button" onClick={() => setAddOpen(false)}>取消</ActionBtn>
                  </div>
                </form>
              ) : (activePool !== 'cursor' || addMode !== 'import') && (
                <form onSubmit={submitAddAccount} className="space-y-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-amber-500/25 bg-amber-500/10 px-2.5 py-1.5 text-[11px] text-amber-200">
                    <span>
                      {activePool === 'antigravity'
                        ? '🛡️ 绝对保活规范：经 ThinkBook DSH (:8791) 完成 Google OAuth 与校验后单次播种 ECS，雷神仅回拉并锁定 chmod 444。'
                        : activePool === 'chatgpt'
                          ? '🛡️ 绝对保活规范：隔离 CODEX_HOME OAuth → 校验 RT + wham/accounts/check → 单次播种 ECS 并回拉 chmod 444 → 挂载 :8047 洁净端口。'
                          : activePool === 'workbuddy'
                            ? '🛡️ 方案B 五维隔离：独立 Clash 端口 + 指纹沙箱，自动同步凭证至 ai-vault 并重启 :8046 网关。'
                            : activePool === 'claude'
                              ? '🔑 支持 Relay/官方 API Key（自动检测重复 Key）或隔离 HOME 下 Claude OAuth 登录验证。'
                              : activePool === 'cursor'
                                ? '⚡ 支持 邮箱+邮箱密码+Cursor密码 自动过 Turnstile/Outlook 接码，或直贴 WorkosCursorSessionToken / CURSOR_API_KEY 隔离入池。'
                                : activePool === 'google-web'
                                  ? '🌐 优先安全复用同邮箱 Gemini Web 已登录 Profile 克隆，否则自动 Google OAuth 并清理 :8798 冷却。'
                                  : activePool === 'social-mobile'
                                    ? '📱 五维硬件+网络+沙盒隔离：Golden Read-Only 底座 + OverlayFS 增量盘 + 固化机型指纹 + 容器内核透明代理 (0 Proxy Env Leak) + cgroup 秒级冻结。'
                                    : '🌐 隔离独立 Chrome Profile + Clash 代理自动登录/2FA/邮箱收码，成功后清理桥接冷却。'}
                    </span>
                    <div className="flex flex-wrap items-center gap-2">
                      <label className="inline-flex cursor-pointer items-center gap-1 rounded border border-slate-700 bg-[#0e1422] px-2 py-0.5 text-slate-200">
                        <input
                          type="radio"
                          name="poolAddLoginMode"
                          value="auto"
                          checked={(addForm.serverLoginMode || 'auto') === 'auto'}
                          onChange={() => setAddForm((p) => ({ ...p, serverLoginMode: 'auto' }))}
                        />
                        ⚡ 自动登录/校验 (用密码/2FA/Token)
                      </label>
                      <label className="inline-flex cursor-pointer items-center gap-1 rounded border border-slate-700 bg-[#0e1422] px-2 py-0.5 text-slate-200">
                        <input
                          type="radio"
                          name="poolAddLoginMode"
                          value="interactive"
                          checked={addForm.serverLoginMode === 'interactive'}
                          onChange={() => setAddForm((p) => ({ ...p, serverLoginMode: 'interactive' }))}
                        />
                        🖥️ 桌面/CLI 交互完成
                      </label>
                    </div>
                  </div>

                  {/* Quick multi-field line parser */}
                  <div className="flex flex-wrap items-center gap-2">
                    <input
                      type="text"
                      value={addForm.quickLine}
                      onChange={(e) => setAddForm((p) => ({ ...p, quickLine: e.target.value }))}
                      placeholder={
                        activePool === 'cursor'
                          ? '快贴整行：邮箱----邮箱密码----Cursor密码 或 邮箱----WorkosCursorSessionToken（提交也可自动解析）'
                          : activePool === 'claude'
                            ? '快贴整行：邮箱----sk-... 或 名称----sk-...（可选）'
                            : '快贴整行：邮箱----密码----2FA密钥----辅助邮箱----手机号（支持 ---- / 空格 / Tab / | 分隔）'
                      }
                      className="min-w-[260px] flex-1 rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-[11px] text-slate-100 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none"
                    />
                    <ActionBtn type="button" size="xs" loading={parsingQuickLine} onClick={parseQuickLineIntoForm}>
                      <Sparkles className="h-3 w-3" /> 一键解析填充
                    </ActionBtn>
                  </div>

                  {activePool === 'social-mobile' && (
                    <div className="grid grid-cols-1 gap-2 md:grid-cols-3">
                      <select
                        value={addForm.socialPlatform}
                        onChange={(e) => setAddForm((p) => ({ ...p, socialPlatform: e.target.value }))}
                        className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 focus:border-emerald-500 focus:outline-none"
                      >
                        {(detail?.extra?.platforms || [
                          { id: 'tiktok', label: 'TikTok' },
                          { id: 'instagram', label: 'Instagram' },
                          { id: 'facebook', label: 'Facebook' },
                          { id: 'x', label: 'X (Twitter)' },
                          { id: 'xiaohongshu', label: '小红书' },
                          { id: 'douyin', label: '抖音' },
                          { id: 'youtube', label: 'YouTube' },
                          { id: 'reddit', label: 'Reddit' },
                          { id: 'multi', label: '通用手机 (Chrome/多App)' },
                        ]).map((pl) => (
                          <option key={pl.id} value={pl.id}>
                            {pl.label}{pl.apk_cached ? ' (APK已缓存)' : ''}
                          </option>
                        ))}
                      </select>
                      <input
                        type="text"
                        value={addForm.handle}
                        onChange={(e) => setAddForm((p) => ({ ...p, handle: e.target.value }))}
                        placeholder="社媒账号 Handle / 用户名 (如 @brand_us)"
                        className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                      />
                      <input
                        type="text"
                        value={addForm.phone}
                        onChange={(e) => setAddForm((p) => ({ ...p, phone: e.target.value }))}
                        placeholder="绑定手机号 (可选)"
                        className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                      />
                      <select
                        value={addForm.deviceTemplate}
                        onChange={(e) => setAddForm((p) => ({ ...p, deviceTemplate: e.target.value }))}
                        className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 focus:border-emerald-500 focus:outline-none"
                      >
                        <option value="">硬件设备指纹：随机生成并永久固化</option>
                        {(detail?.extra?.device_templates || []).map((dt) => (
                          <option key={dt.id} value={dt.id}>{dt.label} ({dt.model})</option>
                        ))}
                      </select>
                      <input
                        type="number"
                        value={addForm.proxyPort}
                        onChange={(e) => setAddForm((p) => ({ ...p, proxyPort: e.target.value }))}
                        placeholder="专属 Clash 端口 (留空自动分配 179xx)"
                        className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                      />
                      <input
                        type="text"
                        value={addForm.customPackage}
                        onChange={(e) => setAddForm((p) => ({ ...p, customPackage: e.target.value }))}
                        placeholder="自定义包名 (可选，留空按所选平台)"
                        className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                      />
                    </div>
                  )}
                  {/* Primary identity fields */}
                  <div className="grid grid-cols-1 gap-2 md:grid-cols-4">
                    <input
                      type="text"
                      value={addForm.email}
                      onChange={(e) => setAddForm((p) => ({ ...p, email: e.target.value }))}
                      placeholder={activePool === 'claude' ? '账号邮箱 (可选，用于登录或标识)' : (activePool === 'social-mobile' ? '绑定邮箱 (可选，用于收码与标识)' : '账号邮箱 (必填，除非填快贴/Key/Token)')}
                      className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                    />
                    <input
                      type="text"
                      value={addForm.name}
                      onChange={(e) => setAddForm((p) => ({ ...p, name: e.target.value }))}
                      placeholder="账号槽位名 (留空自动生成)"
                      className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                    />
                    <input
                      type="text"
                      value={addForm.note}
                      onChange={(e) => setAddForm((p) => ({ ...p, note: e.target.value }))}
                      placeholder="备注 / 标签 (可选)"
                      className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                    />
                    {activePool === 'claude' && (
                      <input
                        type="text"
                        value={addForm.userLabel}
                        onChange={(e) => setAddForm((p) => ({ ...p, userLabel: e.target.value }))}
                        placeholder="持有人 / 显示名 (可选)"
                        className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                      />
                    )}
                  </div>

                  {/* Pool-specific key/token inputs */}
                  {['aistudio', 'onemin', 'apinex'].includes(activePool) && (
                    <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                      <input
                        type="password"
                        name="pool_free_plugin_api_key"
                        autoComplete="new-password"
                        data-lpignore="true"
                        data-1p-ignore="true"
                        value={addForm.apiKey}
                        onChange={(e) => setAddForm((p) => ({ ...p, apiKey: e.target.value }))}
                        placeholder={
                          activePool === 'aistudio'
                            ? 'Google AI Studio API Key (AIzaSy...，留空则用 Gmail 自动提取)'
                            : activePool === 'apinex'
                              ? 'APInex API Key (sk-apx-...，留空则用 Gmail 自动提取)'
                              : '1min.AI API Key（留空则用 Gmail 自动登录提取）'
                        }
                        className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                      />
                      {detail?.extra?.free_plugin?.urls?.api_key_url && (
                        <button
                          type="button"
                          onClick={() => window.open(detail.extra.free_plugin.urls.api_key_url, '_blank', 'noopener,noreferrer')}
                          className="inline-flex items-center justify-center gap-1.5 rounded-md border border-cyan-500/40 bg-cyan-500/10 px-3 py-1.5 text-xs text-cyan-200 hover:bg-cyan-500/20"
                        >
                          <ExternalLink className="h-3.5 w-3.5" /> 一键打开 {detail?.extra?.free_plugin?.name} API Key 获取网页
                        </button>
                      )}
                    </div>
                  )}

                  {activePool === 'claude' && (
                    <div className="grid grid-cols-1 gap-2 md:grid-cols-3">
                      <input
                        type="password"
                        name="pool_claude_api_key"
                        autoComplete="new-password"
                        data-lpignore="true"
                        data-1p-ignore="true"
                        value={addForm.apiKey}
                        onChange={(e) => setAddForm((p) => ({ ...p, apiKey: e.target.value }))}
                        placeholder="Claude / Relay API Key (sk-...，若用 OAuth 可留空)"
                        className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                      />
                      <input
                        type="text"
                        value={addForm.baseUrl}
                        onChange={(e) => setAddForm((p) => ({ ...p, baseUrl: e.target.value }))}
                        placeholder="Base URL (如 https://api.anthropic.com 或中转站)"
                        className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                      />
                      <input
                        type="text"
                        value={addForm.model}
                        onChange={(e) => setAddForm((p) => ({ ...p, model: e.target.value }))}
                        placeholder="默认模型 (如 claude-sonnet-4-6)"
                        className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                      />
                    </div>
                  )}

                  {activePool === 'cursor' && (
                    <div className="grid grid-cols-1 gap-2 md:grid-cols-3">
                      <input
                        type="password"
                        name="pool_cursor_session_token"
                        autoComplete="new-password"
                        data-lpignore="true"
                        data-1p-ignore="true"
                        value={addForm.sessionToken}
                        onChange={(e) => setAddForm((p) => ({ ...p, sessionToken: e.target.value }))}
                        placeholder="WorkosCursorSessionToken (可选，user_...::eyJ...)"
                        className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                      />
                      <input
                        type="password"
                        name="pool_cursor_api_key"
                        autoComplete="new-password"
                        data-lpignore="true"
                        data-1p-ignore="true"
                        value={addForm.apiKey}
                        onChange={(e) => setAddForm((p) => ({ ...p, apiKey: e.target.value }))}
                        placeholder="CURSOR_API_KEY (key_...，可选)"
                        className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                      />
                      <input
                        type="password"
                        name="pool_cursor_site_password"
                        autoComplete="new-password"
                        data-lpignore="true"
                        data-1p-ignore="true"
                        value={addForm.cursorPassword}
                        onChange={(e) => setAddForm((p) => ({ ...p, cursorPassword: e.target.value }))}
                        placeholder="Cursor 站点密码 (与主密码不同时填写)"
                        className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                      />
                    </div>
                  )}

                  {/* Credential fields for automated login (encrypted into state/ui_credentials.json) */}
                  {activePool !== 'claude' && (
                    <div className="grid grid-cols-1 gap-2 md:grid-cols-5">
                      <input
                        type="password"
                        name="pool_acct_primary_password"
                        autoComplete="new-password"
                        data-lpignore="true"
                        data-1p-ignore="true"
                        value={addForm.password}
                        onChange={(e) => setAddForm((p) => ({ ...p, password: e.target.value }))}
                        placeholder="主登录密码 (自动登录用)"
                        className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                      />
                      <input
                        type="password"
                        name="pool_acct_email_password"
                        autoComplete="new-password"
                        data-lpignore="true"
                        data-1p-ignore="true"
                        value={addForm.emailPassword}
                        onChange={(e) => setAddForm((p) => ({ ...p, emailPassword: e.target.value }))}
                        placeholder="邮箱密码 (Outlook/iCloud 自动接码)"
                        className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                      />
                      <input
                        type="password"
                        name="pool_acct_totp_secret"
                        autoComplete="new-password"
                        data-lpignore="true"
                        data-1p-ignore="true"
                        value={addForm.totpSecret}
                        onChange={(e) => setAddForm((p) => ({ ...p, totpSecret: e.target.value }))}
                        placeholder="2FA 密钥 (Base32 / otpauth://)"
                        className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                      />
                      <input
                        type="text"
                        value={addForm.recoveryEmail}
                        onChange={(e) => setAddForm((p) => ({ ...p, recoveryEmail: e.target.value }))}
                        placeholder="辅助验证邮箱 (可选)"
                        className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                      />
                      <input
                        type="text"
                        value={addForm.recoverySms}
                        onChange={(e) => setAddForm((p) => ({ ...p, recoverySms: e.target.value }))}
                        placeholder="绑定/接码手机 (可选)"
                        className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                      />
                    </div>
                  )}

                  <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                    <label className="flex items-center gap-1.5 text-[11px] text-slate-300">
                      <input
                        type="checkbox"
                        checked={addForm.thenLogin}
                        onChange={(e) => setAddForm((p) => ({ ...p, thenLogin: e.target.checked }))}
                        className="h-3.5 w-3.5 rounded border-slate-600 bg-slate-800"
                      />
                      {activePool === 'social-mobile' ? '创建后立即拉起隔离手机并打开屏幕' : '添加后立即启动全自动登录 / 保活入池校验'}
                    </label>
                    <div className="flex items-center justify-end gap-1.5">
                      <ActionBtn type="submit" variant="success" loading={addingAccount}>
                        <UserPlus className="h-3 w-3" /> {activePool === 'social-mobile' ? (addForm.thenLogin ? '创建并启动隔离手机' : '仅创建隔离槽位') : (addForm.thenLogin ? '添加并自动登录入池' : '仅确认添加')}
                      </ActionBtn>
                      <ActionBtn type="button" onClick={closeAddModal}>取消</ActionBtn>
                    </div>
                  </div>
                </form>
              )}
              {activePool === 'workbuddy' && wbOauthSession && renderWorkbuddyOAuthCard()}
              </div>
            </div>
          )}

          {showSwitchAndPolicy && editableFields.filter((f) => f !== 'prefer_accounts').length > 0 && (
            <div className="flex flex-wrap items-end gap-3 rounded-lg border border-slate-800/80 bg-[#090d16]/85 p-3 text-xs">
              {editableFields.filter((f) => f !== 'prefer_accounts').map((field) => (
                <label key={field} className="block text-[11px] text-slate-400">
                  <span className="mb-1 block">{field}</span>
                  <input
                    type="text"
                    value={policyDraft[field] ?? ''}
                    onChange={(e) => setPolicyDraft({ ...policyDraft, [field]: e.target.value })}
                    className="w-36 rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1 text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
                  />
                </label>
              ))}
              <ActionBtn variant="primary" loading={savingPolicy} onClick={savePolicy}>
                <CheckCircle2 className="h-3.5 w-3.5" /> 保存策略
              </ActionBtn>
            </div>
          )}

          {probeOutput && (
            <pre className="max-h-44 overflow-auto rounded-lg border border-slate-800 bg-[#070a12] p-3 font-mono text-[11px] text-slate-300">
              {probeOutput}
            </pre>
          )}
        </div>
      )}

      {/* WorkBuddy Browser OAuth Jump Modal (when triggered outside Add Account modal, e.g. row relogin) */}
      {!addOpen && activePool === 'workbuddy' && wbOauthSession && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
          onClick={(e) => {
            if (e.target === e.currentTarget && wbOauthSession.status !== 'waiting') {
              dismissWorkbuddyOAuth();
            }
          }}
        >
          <div className="w-full max-w-2xl">
            {renderWorkbuddyOAuthCard()}
          </div>
        </div>
      )}



      {activePool === 'google-media' && detail?.extra?.google_media_split && (
        <GoogleMediaSplitPanel
          split={detail.extra.google_media_split}
          activeFilter={mediaDomainFilter}
          onSelectFilter={setMediaDomainFilter}
          onBatchColabLogin={(accts, emails) => runBatchGoogleMediaSubLogin('colab', accts, emails)}
          onBatchKaggleLogin={(accts, emails) => runBatchGoogleMediaSubLogin('kaggle', accts, emails)}
          onSingleSubLogin={(acct, em, subP) => startAutoLoginFlow(acct, em, subP)}
          busySubPlatform={busySubPlatform}
        />
      )}

      {/* Media Compute & Claimed Instances Ledger (relocated from old VideoBasesTab) */}
      {activePool === 'google-media' && <MediaComputeLedger notify={notify} onOpenRemoteDesktop={onOpenRemoteDesktop} />}

      {activePool === 'social-mobile' && (() => {
        const sr = detail?.extra?.social_runtime || {};
        return (
          <div className="rounded-xl border border-emerald-500/35 bg-[#0a131f] p-3.5 text-xs space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <Smartphone className="h-4 w-4 text-emerald-400" />
                <span className="font-semibold text-slate-100">Redroid 社交媒体多开隔离沙盒与三级热温冷调度</span>
                <span className={`rounded border px-2 py-0.5 text-[10px] font-medium ${sr.base_ready ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200' : 'border-amber-500/45 bg-amber-500/15 text-amber-200'}`}>
                  {sr.base_ready ? 'Golden Base 底座就绪' : '底座未初始化'}
                </span>
                <span className={`rounded border px-2 py-0.5 text-[10px] font-medium ${sr.tproxy_ready ? 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200' : 'border-rose-500/40 bg-rose-500/15 text-rose-200'}`}>
                  {sr.tproxy_ready ? 'agui-tproxy 透明代理就绪' : 'agui-tproxy 未就绪'}
                </span>
                <span className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 font-mono text-[10px] text-slate-300">
                  GPU: {sr.gpu_mode || 'host'} · 热态上限 {sr.max_hot ?? 3} · 温态上限 {sr.max_warm ?? 12}
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                <ActionBtn size="xs" variant={sr.base_ready ? 'default' : 'primary'} loading={socialBusyKey === 'init-base'} onClick={initSocialBase}>
                  <Server className="h-3 w-3" /> {sr.base_ready ? '校验底座' : '初始化底座'}
                </ActionBtn>
                <ActionBtn size="xs" variant="warning" loading={socialBusyKey === 'freeze-all'} onClick={freezeAllSocialSlots}>
                  <Pause className="h-3 w-3" /> 一键全部冻结 (0% CPU)
                </ActionBtn>
                <ActionBtn
                  size="xs"
                  variant="primary"
                  loading={startingImportSlot === '__all__'}
                  onClick={() => openGmailImportModal({ mode: 'sealed' })}
                  title="从邮箱总账选择已永久固化 Gmail 导入为独立隔离手机槽位，自动复用专属代理并注入手机 Chrome 登录态"
                >
                  <Lock className="h-3 w-3" /> 导入已固化 Gmail
                </ActionBtn>
                <ActionBtn size="xs" variant="success" onClick={openSocialDiscoverModal}>
                  <Upload className="h-3 w-3" /> 扫描导入本机社媒账号
                </ActionBtn>
              </div>
            </div>
            <div className="grid grid-cols-2 gap-2 md:grid-cols-6">
              <div className="rounded-lg border border-emerald-500/25 bg-emerald-500/5 px-2.5 py-1.5">
                <div className="text-[10px] text-slate-400">热态运行 (Hot)</div>
                <div className="mt-0.5 text-sm font-semibold text-emerald-300 tabular-nums">{sr.hot_count ?? 0} / {sr.max_hot ?? 3}</div>
              </div>
              <div className="rounded-lg border border-cyan-500/25 bg-cyan-500/5 px-2.5 py-1.5">
                <div className="text-[10px] text-slate-400">温态冻结 (0% CPU)</div>
                <div className="mt-0.5 text-sm font-semibold text-cyan-300 tabular-nums">{sr.warm_count ?? 0} / {sr.max_warm ?? 12}</div>
              </div>
              <div className="rounded-lg border border-slate-700/80 bg-[#070b14] px-2.5 py-1.5">
                <div className="text-[10px] text-slate-400">冷态归档 (0MB 内存)</div>
                <div className="mt-0.5 text-sm font-semibold text-slate-200 tabular-nums">{sr.cold_count ?? 0}</div>
              </div>
              <div className="rounded-lg border border-indigo-500/25 bg-indigo-500/5 px-2.5 py-1.5">
                <div className="text-[10px] text-slate-400">永久固化快照</div>
                <div className="mt-0.5 text-sm font-semibold text-indigo-300 tabular-nums">{sr.sealed_count ?? 0}</div>
              </div>
              <div className="rounded-lg border border-slate-700/80 bg-[#070b14] px-2.5 py-1.5">
                <div className="text-[10px] text-slate-400">实时总内存</div>
                <div className="mt-0.5 text-sm font-semibold text-slate-200 tabular-nums">{sr.total_mem_mb ?? 0} MB</div>
              </div>
              <div className="rounded-lg border border-slate-700/80 bg-[#070b14] px-2.5 py-1.5">
                <div className="text-[10px] text-slate-400">OverlayFS 增量盘</div>
                <div className="mt-0.5 text-sm font-semibold text-slate-200 tabular-nums">{sr.total_disk_mb ?? 0} MB</div>
              </div>
            </div>
          </div>
        );
      })()}

      {/* WorkBuddy Gateway :8046 Live Pool Panel */}
      {wbGw && (() => {
        const models = (wbGw.models || []).filter(
          (m) => m.owned_by !== 'codex-pool' && !String(m.description || '').startsWith('Alias ->')
        );
        const desktopLockedCount = (detail?.accounts || []).filter((x) => x.desktop_exclusive).length;
        const wbCredits = detail?.extra?.workbuddy_credits;
        const wbTierSummary = detail?.extra?.workbuddy_tier_summary || {};
        const lastRun = checkinReport || wbCredits?.checkin_history?.runs?.[0] || null;
        const timeStr = `${String(checkinCfgDraft.hour ?? 8).padStart(2, '0')}:${String(checkinCfgDraft.minute ?? 30).padStart(2, '0')}`;
        const resolveWbModelTier = (m) => {
          const up = String(m.upstream_model || m.id || '').replace(/^workbuddy_/, '');
          const t = m.access_tier || '';
          if (t) return { tier: t, up };
          const desc = String(m.description || '');
          const cred = String(m.credits || '').toLowerCase();
          if (up === 'hy4flash-free' || desc.includes('0积分直通')) return { tier: 'free_0cr', up };
          if (up === 'deepseek-v4.1-flash' || cred === 'x0.00') return { tier: 'free_zero_rate', up };
          if (up === 'quick-answer' || desc.includes('11102')) return { tier: 'unavailable', up };
          if (m.requires_pro || desc.includes('Pro Only') || desc.includes('需正式Pro') || desc.includes('需Pro')) return { tier: 'pro_required', up };
          return { tier: 'credits', up };
        };
        const mCounts = { all: models.length, free_0cr: 0, free_zero_rate: 0, credits: 0, pro_required: 0, unavailable: 0 };
        for (const m of models) {
          const { tier } = resolveWbModelTier(m);
          if (mCounts[tier] !== undefined) mCounts[tier] += 1;
        }
        const filteredModels = wbModelTierFilter === 'all'
          ? models
          : models.filter((m) => resolveWbModelTier(m).tier === wbModelTierFilter);
        return (
          <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-sm font-semibold text-slate-100">
                  WorkBuddy API 共享网关 (:8046) 实时池 · 前缀 workbuddy_*
                </h3>
                <p className="text-xs text-slate-400">
                  默认免费兜底: {wbGw.default_model || '-'} / {wbGw.fallback_model || '-'}
                  {wbGw.worker_mode ? ` · 沙箱模式: ${wbGw.worker_mode}` : ''}
                  {desktopLockedCount > 0 ? ` · 🔒 桌面独占锁定 ${desktopLockedCount} 个（已停止共享）` : ''}
                  {wbGw.tunnel_url ? ` · 公网隧道: ${wbGw.tunnel_url}` : ''}
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <ActionBtn
                  onClick={() => {
                    const nextOpen = !showModelsCatalog;
                    setShowModelsCatalog(nextOpen);
                    if (nextOpen) probePoolModels('workbuddy');
                  }}
                  loading={modelsProbeBusy}
                >
                  {showModelsCatalog ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                  共享模型目录 ({models.length})
                </ActionBtn>
                <ActionBtn onClick={() => setShowGwDetails((v) => !v)}>
                  {showGwDetails ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                  {showGwDetails ? '收起明细' : `展开明细 (${wbGw.accounts?.length || 0})`}
                </ActionBtn>
                <StatusBadge status={wbGw.online ? 'active' : 'offline'} label={wbGw.online ? `在线 (${wbGw.accounts?.length || 0})` : '离线'} />
              </div>
            </div>

            {/* Official WorkBuddy Credits Aggregate & Daily Check-in Panel */}
            <div className="rounded-lg border border-emerald-500/25 bg-emerald-500/5 p-3 space-y-2.5 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex flex-wrap items-center gap-3 tabular-nums">
                  <span className="inline-flex items-center gap-1.5 font-semibold text-emerald-300">
                    <Coins className="h-4 w-4" />
                    官方有效池总积分:
                    <span className="text-sm text-emerald-200">{fmtQuotaNum(wbCredits?.valid_remaining ?? 0)}</span>
                    <span className="text-slate-400">/ {fmtQuotaNum(wbCredits?.valid_total ?? 0)}</span>
                  </span>
                  <span className="text-slate-400">
                    已用 {fmtQuotaNum(wbCredits?.valid_used ?? 0)} · 有效账号 {wbCredits?.valid_accounts_count ?? 0} 个 · 日活奖励包 {wbCredits?.daily_rewards_count ?? 0} 个
                  </span>
                  {wbCredits?.updated_at && (
                    <span className="text-[11px] text-slate-500">同步: {fmtTs(wbCredits.updated_at)}</span>
                  )}
                  {Array.isArray(wbCredits?.last_errors) && wbCredits.last_errors.length > 0 && (
                    <span
                      className="rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 text-[10px] text-amber-300"
                      title={wbCredits.last_errors.map((e) => `${e.account || e.email}: ${e.error}`).join('\n')}
                    >
                      异常 {wbCredits.last_errors.length} 个 ({wbCredits.last_errors[0].account || wbCredits.last_errors[0].email})
                    </span>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <ActionBtn
                    variant="secondary"
                    disabled={creditsBusy !== ''}
                    onClick={() => refreshWorkbuddyCredits('')}
                  >
                    <RefreshCw className={`h-3.5 w-3.5 ${creditsBusy === '__all__' ? 'animate-spin' : ''}`} />
                    {creditsBusy === '__all__' ? '刷新中...' : '刷新积分'}
                  </ActionBtn>
                  <ActionBtn
                    variant="primary"
                    disabled={checkinBusy !== ''}
                    onClick={() => runWorkbuddyCheckin('')}
                  >
                    <CalendarCheck className="h-3.5 w-3.5" />
                    {checkinBusy === '__all__' ? '领分中...' : '立即领分 / 检测签到'}
                  </ActionBtn>
                </div>
              </div>

              {showGwDetails && (
                <>
              <WbHistoryStrip
                history={wbCredits?.history_7d}
                used7d={wbCredits?.used_7d ?? 0}
                usedToday={wbCredits?.used_today ?? 0}
                reward7d={wbCredits?.reward_7d ?? 0}
                fmtNum={fmtQuotaNum}
              />

              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-emerald-500/15 pt-2 text-[11px]">
                <div className="flex flex-wrap items-center gap-3 text-slate-300">
                  <label className="inline-flex items-center gap-1.5 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={Boolean(checkinCfgDraft.enabled)}
                      onChange={(e) => setCheckinCfgDraft((p) => ({ ...p, enabled: e.target.checked }))}
                      className="h-3.5 w-3.5 accent-emerald-500"
                    />
                    <span>每日自动领分 (CST)</span>
                  </label>
                  <input
                    type="time"
                    aria-label="每日自动领分时间"
                    value={timeStr}
                    onChange={(e) => {
                      const [hh, mm] = String(e.target.value || '08:30').split(':');
                      setCheckinCfgDraft((p) => ({
                        ...p,
                        hour: Math.max(0, Math.min(23, Number(hh) || 0)),
                        minute: Math.max(0, Math.min(59, Number(mm) || 0)),
                      }));
                    }}
                    className="rounded border border-slate-700 bg-[#090d16] px-2 py-0.5 font-mono text-slate-200 focus:border-emerald-500 focus:outline-none"
                  />
                  <label
                    className="inline-flex items-center gap-1.5 cursor-pointer text-slate-400"
                    title="官方签到活动关闭时，自动通过各账号独立 Clash 端口发送极小免费探针触发日常活跃奖励 (+30积分)"
                  >
                    <input
                      type="checkbox"
                      checked={Boolean(checkinCfgDraft.active_poke)}
                      onChange={(e) => setCheckinCfgDraft((p) => ({ ...p, active_poke: e.target.checked }))}
                      className="h-3.5 w-3.5 accent-cyan-500"
                    />
                    <span>含独立端口保活奖励 (+30)</span>
                  </label>
                  <ActionBtn size="xs" disabled={savingCheckinCfg} onClick={saveWorkbuddyCheckinConfig}>
                    {savingCheckinCfg ? '保存中...' : '保存定时'}
                  </ActionBtn>
                </div>

                {lastRun && (
                  <button
                    type="button"
                    onClick={() => setShowCheckinDetails((v) => !v)}
                    className="inline-flex items-center gap-1 text-slate-400 hover:text-emerald-200"
                  >
                    <span>
                      最近执行 ({lastRun.trigger === 'auto' ? '自动' : '手动'} {lastRun.date}):
                      {lastRun.checked_in > 0 ? ` 到账 ${lastRun.checked_in}` : ''}
                      {lastRun.already_checked_in > 0 ? ` 已签 ${lastRun.already_checked_in}` : ''}
                      {lastRun.activity_inactive > 0 ? ` 活动未开启 ${lastRun.activity_inactive}` : ''}
                      {lastRun.poked > 0 ? ` · 保活 ${lastRun.poked}` : ''}
                      {lastRun.errors > 0 ? ` · 异常 ${lastRun.errors}` : ''}
                      {lastRun.rewards_delta > 0 ? ` · +${fmtQuotaNum(lastRun.rewards_delta)}分` : ''}
                    </span>
                    {showCheckinDetails ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                  </button>
                )}
              </div>

              {showCheckinDetails && lastRun?.accounts?.length > 0 && (
                <div className="rounded border border-slate-800 bg-[#090d16] p-2 space-y-1 text-[11px]">
                  {lastRun.accounts.map((r) => (
                    <div key={r.account} className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/60 pb-1 last:border-b-0 last:pb-0">
                      <div className="flex items-center gap-2">
                        <span className="font-mono text-slate-200">{r.email || r.account}</span>
                        <span className="font-mono text-[10px] text-cyan-400">:{r.proxy_port}</span>
                      </div>
                      <div className="flex items-center gap-2 text-slate-400">
                        <span>{r.message}</span>
                        <span className="font-mono text-slate-300 tabular-nums">
                          {fmtQuotaNum(r.remaining_before)} → {fmtQuotaNum(r.remaining_after)}
                          {r.delta > 0 ? <span className="text-emerald-300"> (+{fmtQuotaNum(r.delta)})</span> : ''}
                        </span>
                      </div>
                    </div>
                  ))}
                </div>
              )}
                </>
              )}
            </div>

            {/* Verified WorkBuddy Model Tier Readiness Bar */}
            {showGwDetails && models.length > 0 && (
              <div className="rounded-lg border border-slate-800 bg-[#090d16] px-3 py-2 text-[11px] flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="font-semibold text-slate-300">实测模型可用分级:</span>
                  {[
                    { id: 'free_0cr', label: `🟢 Free·0分直通 (${mCounts.free_0cr})`, cls: 'border-emerald-500/35 bg-emerald-500/10 text-emerald-200 hover:border-emerald-400' },
                    { id: 'free_zero_rate', label: `🩵 x0.00需余额>0 (${mCounts.free_zero_rate})`, cls: 'border-teal-500/35 bg-teal-500/10 text-teal-200 hover:border-teal-400' },
                    { id: 'credits', label: `🔵 积分可用 (${mCounts.credits})`, cls: 'border-sky-500/35 bg-sky-500/10 text-sky-200 hover:border-sky-400' },
                    { id: 'pro_required', label: `🟣 需Pro/付费 (${mCounts.pro_required})`, cls: 'border-purple-500/35 bg-purple-500/10 text-purple-200 hover:border-purple-400' },
                    { id: 'unavailable', label: `⚠️ 异常 (${mCounts.unavailable})`, cls: 'border-amber-500/35 bg-amber-500/10 text-amber-200 hover:border-amber-400' },
                  ].map((b) => (
                    <button
                      key={b.id}
                      type="button"
                      onClick={() => {
                        const wasClosed = !showModelsCatalog;
                        setWbModelTierFilter((prev) => (showModelsCatalog && prev === b.id ? 'all' : b.id));
                        setShowModelsCatalog(true);
                        if (wasClosed) probePoolModels('workbuddy');
                      }}
                      className={`rounded border px-1.5 py-0.5 transition ${b.cls} ${showModelsCatalog && wbModelTierFilter === b.id ? 'ring-1 ring-white/40' : ''}`}
                      title="点击展开并筛选此类模型"
                    >
                      {b.label}
                    </button>
                  ))}
                </div>
                <div className="flex flex-wrap items-center gap-2 text-slate-400 tabular-nums">
                  <span>
                    池内有效: Free {wbTierSummary.free_accounts ?? 0} · Trial(体验Pro) {wbTierSummary.trial_accounts ?? 0} · 正式Pro {wbTierSummary.pro_paid_accounts ?? 0}
                  </span>
                  {(wbTierSummary.pro_paid_accounts ?? 0) === 0 && (
                    <span className="text-purple-300">（无正式Pro号，16个Pro模型均报11158）</span>
                  )}
                </div>
              </div>
            )}

            {showModelsCatalog && (
              <div className="rounded-lg border border-cyan-500/25 bg-[#090d16] p-3 text-xs space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
                  <div className="flex flex-wrap items-center gap-2">
                    <span>
                      WorkBuddy 实时上游目录（经 <code className="font-mono text-cyan-300">:8046</code> 前缀 <code className="font-mono text-emerald-300">workbuddy_*</code> 路由）
                    </span>
                    {modelsProbeBusy && (
                      <span className="inline-flex items-center gap-1 rounded border border-cyan-500/40 bg-cyan-500/15 px-1.5 py-0.5 text-[10px] text-cyan-200">
                        <RefreshCw className="h-3 w-3 animate-spin" /> 正在实时探测上游 &amp; 同步网关...
                      </span>
                    )}
                    {!modelsProbeBusy && sharedModelsInfo?.probed_at > 0 && (
                      <span className="text-[10px] text-slate-500">最近探测: {fmtTs(sharedModelsInfo.probed_at)}</span>
                    )}
                    {Array.isArray(sharedModelsInfo?.added_models) && sharedModelsInfo.added_models.length > 0 && (
                      <span className="rounded border border-emerald-500/50 bg-emerald-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-200">
                        🆕 新发现 {sharedModelsInfo.added_models.length} 个: {sharedModelsInfo.added_models.join(', ')}
                      </span>
                    )}
                  </div>
                  <div className="flex flex-wrap items-center gap-1">
                    <ActionBtn size="xs" onClick={() => probePoolModels('workbuddy')} loading={modelsProbeBusy}>
                      <RefreshCw className="h-3 w-3" /> 实时探测
                    </ActionBtn>
                    {[
                      { id: 'all', label: `全部 (${mCounts.all})` },
                      { id: 'free_0cr', label: `🟢 0分免费 (${mCounts.free_0cr})` },
                      { id: 'free_zero_rate', label: `🩵 0倍率需分 (${mCounts.free_zero_rate})` },
                      { id: 'credits', label: `🔵 积分 (${mCounts.credits})` },
                      { id: 'pro_required', label: `🟣 需Pro (${mCounts.pro_required})` },
                      { id: 'unavailable', label: `⚠️ 异常 (${mCounts.unavailable})` },
                    ].map((opt) => (
                      <button
                        key={opt.id}
                        type="button"
                        onClick={() => setWbModelTierFilter(opt.id)}
                        className={`rounded border px-2 py-0.5 text-[10px] transition ${
                          wbModelTierFilter === opt.id
                            ? 'border-cyan-400 bg-cyan-500/20 text-cyan-100'
                            : 'border-slate-700 bg-slate-900 text-slate-400 hover:text-slate-200'
                        }`}
                      >
                        {opt.label}
                      </button>
                    ))}
                  </div>
                </div>
                {sharedModelsInfo?.warning && (
                  <div className="rounded border border-amber-500/35 bg-amber-500/10 px-2.5 py-1 text-[11px] text-amber-200">
                    {sharedModelsInfo.warning}
                  </div>
                )}
                <div className="flex flex-wrap gap-1.5">
                  {filteredModels.map((m) => {
                    const { tier, up } = resolveWbModelTier(m);
                    const cred = String(m.credits || '').trim();
                    const desc = String(m.description || '');
                    const isNewModel = Boolean(
                      (sharedModelsInfo?.added_models || []).includes(m.id)
                      || (sharedModelsInfo?.added_models || []).includes(up),
                    );
                    const chipCls =
                      tier === 'free_0cr'
                        ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200'
                        : tier === 'free_zero_rate'
                          ? 'border-teal-500/45 bg-teal-500/15 text-teal-200'
                          : tier === 'pro_required'
                            ? 'border-purple-500/40 bg-purple-500/15 text-purple-200'
                            : tier === 'unavailable'
                              ? 'border-amber-500/40 bg-amber-500/15 text-amber-200'
                              : 'border-sky-500/35 bg-sky-500/10 text-sky-200';
                    const icon =
                      tier === 'free_0cr' ? '🟢 '
                        : tier === 'free_zero_rate' ? '🩵 '
                          : tier === 'pro_required' ? '🟣 '
                            : tier === 'unavailable' ? '⚠️ ' : '🔵 ';
                    const tag =
                      tier === 'free_0cr' ? '0分可用'
                        : tier === 'free_zero_rate' ? 'x0.00·需>0分'
                          : tier === 'pro_required' ? (m.codex_alternative ? `${cred || ''}·需Pro / 可用${m.codex_alternative}` : `${cred || ''}·需Pro`)
                            : tier === 'unavailable' ? '11102异常'
                              : (cred || '积分');
                    return (
                      <span
                        key={m.id}
                        title={`${desc}${m.tested_basis ? `\n实测依据: ${m.tested_basis}` : ''}${m.context_window ? ` | ctx=${m.context_window}` : ''}`}
                        className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 font-mono text-[11px] ${chipCls} ${isNewModel ? 'ring-1 ring-emerald-400' : ''}`}
                      >
                        {isNewModel && <span className="text-[10px]">🆕</span>}
                        <span>{icon}{up}</span>
                        <span className="text-[10px] opacity-80">({tag})</span>
                      </span>
                    );
                  })}
                  {filteredModels.length === 0 && (
                    <span className="text-[11px] text-slate-500">
                      {modelsProbeBusy ? '正在探测 WorkBuddy 上游模型...' : '当前筛选无匹配模型'}
                    </span>
                  )}
                </div>
              </div>
            )}

            {showGwDetails && wbGw.accounts?.length > 0 && (
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
                {[...wbGw.accounts]
                  .sort((x, y) => Number(Boolean(y.available)) - Number(Boolean(x.available)))
                  .map((ga) => {
                    const hasWin = ga.ok_7d !== undefined;
                    const err24 = Number(ga.err_24h || 0);
                    const winTip = `累计成功 ${ga.success_count ?? 0} / 历史错误 ${ga.error_count ?? 0}${ga.last_error ? ` · ${ga.last_error}` : ''}`;
                    return (
                      <div key={ga.uid} className="rounded-lg border border-slate-800 bg-[#090d16] p-2.5 text-xs">
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate font-medium text-slate-200">{ga.slug}</span>
                          <StatusBadge status={ga.available ? 'ok' : ga.last_status} label={ga.available ? '可用' : ga.last_status} />
                        </div>
                        <div className="mt-1 flex justify-between gap-2 text-[11px] text-slate-400 tabular-nums" title={winTip}>
                          <span className="truncate">{ga.email}</span>
                          <span>
                            {hasWin ? (
                              <>
                                24h {ga.ok_24h ?? 0} · 7d {ga.ok_7d ?? 0}
                                {err24 > 0 ? <span className="text-amber-300"> · 错 {err24}</span> : ''}
                              </>
                            ) : (
                              <>成功 {ga.success_count}{ga.error_count > 0 ? ` / 历史错 ${ga.error_count}` : ''}</>
                            )}
                          </span>
                        </div>
                        {(ga.proxy_port > 0 || ga.proxy_node) && (
                          <div className="mt-1 truncate text-[10px] text-cyan-300/90 font-mono" title={ga.proxy_node || ''}>
                            端口 :{ga.proxy_port || '-'}{ga.proxy_node ? ` · ${ga.proxy_node}` : ''}
                          </div>
                        )}
                        {ga.cooldown_remaining_sec > 0 && (
                          <div className="mt-1 text-[11px] text-rose-300">全局冷却 {fmtSec(ga.cooldown_remaining_sec)}</div>
                        )}
                        {ga.model_cooldowns_sec && Object.keys(ga.model_cooldowns_sec).length > 0 && (
                          <div className="mt-1 text-[11px] text-amber-300">
                            模型冷却: {Object.entries(ga.model_cooldowns_sec).map(([m, s]) => `${m}(${fmtSec(s)})`).join(', ')}
                          </div>
                        )}
                      </div>
                    );
                  })}
              </div>
            )}
          </div>
        );
      })()}

      {/* Codex (ChatGPT) Gateway :8047 Live Pool Panel */}
      {codexGw && (() => {
        const models = codexGw.models || [];
        const accts = codexGw.accounts || [];
        const vacant = codexGw.vacant_slots || [];
        const usableCnt = codexGw.usable_count ?? accts.filter((a) => a.usable).length;
        return (
          <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-sm font-semibold text-slate-100">
                  Codex API 共享网关 (:8047) 实时池 · 单主控五维隔离 · 死号平替继承
                </h3>
                <p className="text-xs text-slate-400">
                  默认模型: <span className="font-mono text-slate-200">{codexGw.default_model || 'gpt-6-luna'}</span>
                  {' · '}模式: <span className="font-mono">{codexGw.mode || 'master'}</span>
                  {' · '}独立代理锁定: <span className="text-emerald-300">{codexGw.require_dedicated_proxy ? '开启 (禁回落7890)' : '关闭'}</span>
                  {' · '}单号并发锁: {codexGw.max_concurrent_per_account || 1}
                  {vacant.length > 0 ? ` · 可平替空闲槽位 ${vacant.length} 个 (${vacant.map((v) => `:${v.port}`).join(', ')})` : ''}
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <ActionBtn
                  onClick={() => {
                    const nextOpen = !showCodexModels;
                    setShowCodexModels(nextOpen);
                    if (nextOpen) probePoolModels('chatgpt');
                  }}
                  loading={modelsProbeBusy}
                >
                  {showCodexModels ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                  共享模型目录 ({models.length})
                </ActionBtn>
                <ActionBtn variant="primary" onClick={doPoolProbe} loading={probing}>
                  <Activity className="h-3.5 w-3.5" /> 在线探活 / 平替校准
                </ActionBtn>
                <ActionBtn onClick={() => setShowGwDetails((v) => !v)}>
                  {showGwDetails ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                  {showGwDetails ? '收起明细' : `展开明细 (${accts.length})`}
                </ActionBtn>
                <StatusBadge
                  status={codexGw.online ? 'active' : 'offline'}
                  label={codexGw.online ? `在线 (${usableCnt}/${accts.length})` : '离线'}
                />
              </div>
            </div>

            {showGwDetails && (
            <div className="rounded-lg border border-cyan-500/25 bg-cyan-500/5 p-3 text-xs flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-slate-300">
                <span>
                  OpenAI / Codex URL:{' '}
                  <code className="rounded bg-slate-900 px-1.5 py-0.5 font-mono text-cyan-300">http://127.0.0.1:{codexGw.port || 8047}/v1</code>
                </span>
                <span>
                  Anthropic (Claude Code):{' '}
                  <code className="rounded bg-slate-900 px-1.5 py-0.5 font-mono text-cyan-300">http://127.0.0.1:{codexGw.port || 8047}</code>
                </span>
                {codexGw.api_key_masked && (
                  <span>
                    Key: <code className="rounded bg-slate-900 px-1.5 py-0.5 font-mono text-slate-300">{codexGw.api_key_masked}</code>
                  </span>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => {
                    navigator.clipboard?.writeText('codex -c model_provider="codex_pool" -m gpt-6-luna');
                    notify('已复制 Codex CLI 临时切换命令', 'success');
                  }}
                  className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900/90 px-2 py-1 text-[11px] text-slate-200 hover:border-cyan-500/50"
                >
                  <Copy className="h-3 w-3" /> 复制 Codex 启动命令
                </button>
                <span className="text-[11px] text-slate-400">统一入口 :8046 中本池模型统一标记为 codex_* (如 codex_gpt-6-luna)；兼容裸名 gpt-6-luna</span>
              </div>
            </div>
            )}

            {showCodexModels && (
              <div className="rounded-lg border border-slate-800 bg-[#090d16] p-3 space-y-2 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2 text-slate-400">
                  <div className="flex flex-wrap items-center gap-2">
                    <span>以下模型由 Codex 网关按账号独立 Clash 节点轮转提供（含工具调用与推理透传）：</span>
                    {modelsProbeBusy && (
                      <span className="inline-flex items-center gap-1 rounded border border-cyan-500/40 bg-cyan-500/15 px-1.5 py-0.5 text-[10px] text-cyan-200">
                        <RefreshCw className="h-3 w-3 animate-spin" /> 实时探测 Codex &amp; 同步 :8046...
                      </span>
                    )}
                    {!modelsProbeBusy && sharedModelsInfo?.probed_at > 0 && (
                      <span className="text-[10px] text-slate-500">最近探测: {fmtTs(sharedModelsInfo.probed_at)}</span>
                    )}
                    {Array.isArray(sharedModelsInfo?.added_models) && sharedModelsInfo.added_models.length > 0 && (
                      <span className="rounded border border-emerald-500/50 bg-emerald-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-200">
                        🆕 新增 {sharedModelsInfo.added_models.join(', ')}
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-1.5">
                    {Array.isArray(sharedModelsInfo?.gateway_targets) && sharedModelsInfo.gateway_targets.map((gt) => (
                      <span key={gt} className="rounded border border-emerald-500/35 bg-emerald-500/10 px-1.5 py-0.5 text-[10px] text-emerald-200">
                        已同步 {gt}
                      </span>
                    ))}
                    <ActionBtn size="xs" onClick={() => probePoolModels('chatgpt')} loading={modelsProbeBusy}>
                      <RefreshCw className="h-3 w-3" /> 实时探测
                    </ActionBtn>
                  </div>
                </div>
                {sharedModelsInfo?.warning && (
                  <div className="rounded border border-amber-500/35 bg-amber-500/10 px-2.5 py-1 text-[11px] text-amber-200">
                    {sharedModelsInfo.warning}
                  </div>
                )}
                <div className="flex flex-wrap gap-1.5">
                  {models.map((m) => {
                    const isNew = (sharedModelsInfo?.added_models || []).includes(m.id);
                    return (
                      <span
                        key={m.id}
                        title={`${m.description || m.id}${m.context_window ? ` | ctx=${m.context_window}` : ''}`}
                        className={`rounded border border-cyan-500/30 bg-cyan-500/10 px-2 py-0.5 font-mono text-[11px] text-cyan-200 ${isNew ? 'ring-1 ring-emerald-400' : ''}`}
                      >
                        {isNew ? '🆕 ' : ''}{m.id}
                      </span>
                    );
                  })}
                  {models.length === 0 && (
                    <span className="text-[11px] text-slate-500">
                      {modelsProbeBusy ? '正在探测 Codex 上游模型...' : '暂无可用模型'}
                    </span>
                  )}
                </div>
              </div>
            )}

            {showGwDetails && accts.length > 0 && (
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
                {[...accts]
                  .sort((x, y) => Number(Boolean(y.usable)) - Number(Boolean(x.usable)) || naturalCompare(x.account, y.account))
                  .map((ca) => (
                    <div key={ca.account} className="rounded-lg border border-slate-800 bg-[#090d16] p-2.5 text-xs">
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate font-medium text-slate-200">{ca.account}</span>
                        <StatusBadge
                          status={ca.usable ? 'ok' : ca.reason}
                          label={ca.usable ? '可用' : (ca.reason || '不可用')}
                        />
                      </div>
                      <div className="mt-1 flex justify-between gap-2 text-[11px] text-slate-400 tabular-nums">
                        <span className="truncate">{ca.email || '-'}</span>
                        <span>成功 {ca.turns ?? 0}{ca.inflight > 0 ? ` · 并发 ${ca.inflight}` : ''}</span>
                      </div>
                      {(ca.proxy_port > 0 || ca.proxy_node) && (
                        <div className="mt-1 truncate text-[10px] text-cyan-300/90 font-mono" title={ca.proxy_node || ''}>
                          端口 :{ca.proxy_port || '-'}{ca.proxy_node ? ` · ${ca.proxy_node}` : ''}
                        </div>
                      )}
                      {ca.last_error && (
                        <div className="mt-1 truncate text-[11px] text-rose-300" title={ca.last_error}>
                          {ca.last_error}
                        </div>
                      )}
                    </div>
                  ))}
              </div>
            )}
          </div>
        );
      })()}

      {/* Unified Shared Models Real-time Catalog Banner (all other 7 pools) */}
      {activePool !== 'workbuddy' && activePool !== 'chatgpt' && (() => {
        const sm = sharedModelsInfo || {};
        const smModels = Array.isArray(sm.models) ? sm.models : [];
        const freeModelsCnt = smModels.filter((m) => m.free && !['disabled', 'unavailable'].includes(m.access_tier)).length;
        const addedSet = new Set(Array.isArray(sm.added_models) ? sm.added_models : []);
        const filteredSm = sharedModelFilter === 'free'
          ? smModels.filter((m) => m.free && !['disabled', 'unavailable'].includes(m.access_tier))
          : sharedModelFilter === 'new'
            ? smModels.filter((m) => m.is_new || addedSet.has(m.id))
            : smModels;
        return (
          <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="space-y-0.5">
                <div className="flex flex-wrap items-center gap-2">
                  <Sparkles className="h-4 w-4 text-cyan-400" />
                  <h3 className="text-sm font-semibold text-slate-100">
                    {detail?.label || activePool} · 共享模型目录（单击实时探测上游 &amp; 同步网关）
                  </h3>
                  {sm.probed_at > 0 && (
                    <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-400 tabular-nums">
                      最近探测: {fmtTs(sm.probed_at)}
                    </span>
                  )}
                  {addedSet.size > 0 && (
                    <span className="rounded border border-emerald-500/45 bg-emerald-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-200">
                      🆕 新增 {addedSet.size}
                    </span>
                  )}
                </div>
                <p className="text-xs text-slate-400 tabular-nums">
                  当前收录 <span className="text-slate-200 font-medium">{smModels.length}</span> 个模型
                  {' · '}免费/直通可用 <span className="text-emerald-300 font-medium">{freeModelsCnt}</span> 个
                  {sm.account_used ? ` · 探测通道: ${sm.account_used}` : ''}
                  {Array.isArray(sm.sync_notes) && sm.sync_notes.length > 0 ? ` · ${sm.sync_notes[0]}` : ''}
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {Array.isArray(sm.gateway_targets) && sm.gateway_targets.slice(0, 2).map((gt) => (
                  <span key={gt} className="rounded border border-emerald-500/35 bg-emerald-500/10 px-2 py-0.5 text-[10px] text-emerald-200">
                    已同步 {gt}
                  </span>
                ))}
                <ActionBtn
                  onClick={() => {
                    const nextOpen = !showSharedModelsDrawer;
                    setShowSharedModelsDrawer(nextOpen);
                    if (nextOpen) probePoolModels(activePool);
                  }}
                  loading={modelsProbeBusy}
                >
                  {showSharedModelsDrawer ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                  共享模型目录 ({smModels.length})
                </ActionBtn>
              </div>
            </div>

            {showSharedModelsDrawer && (
              <div className="rounded-lg border border-cyan-500/25 bg-[#090d16] p-3 text-xs space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
                  <div className="flex flex-wrap items-center gap-2">
                    <span>来源: <code className="font-mono text-cyan-300">{sm.source || '-'}</code></span>
                    {modelsProbeBusy && (
                      <span className="inline-flex items-center gap-1 rounded border border-cyan-500/40 bg-cyan-500/15 px-1.5 py-0.5 text-[10px] text-cyan-200">
                        <RefreshCw className="h-3 w-3 animate-spin" /> 正在实时探测上游模型...
                      </span>
                    )}
                  </div>
                  <div className="flex flex-wrap items-center gap-1">
                    <ActionBtn size="xs" onClick={() => probePoolModels(activePool)} loading={modelsProbeBusy}>
                      <RefreshCw className="h-3 w-3" /> 实时探测
                    </ActionBtn>
                    {[
                      { id: 'all', label: `全部 (${smModels.length})` },
                      { id: 'free', label: `🟢 免费可用 (${freeModelsCnt})` },
                      { id: 'new', label: `🆕 新发现 (${addedSet.size})` },
                    ].map((opt) => (
                      <button
                        key={opt.id}
                        type="button"
                        onClick={() => setSharedModelFilter(opt.id)}
                        className={`rounded border px-2 py-0.5 text-[10px] transition ${
                          sharedModelFilter === opt.id
                            ? 'border-cyan-400 bg-cyan-500/20 text-cyan-100'
                            : 'border-slate-700 bg-slate-900 text-slate-400 hover:text-slate-200'
                        }`}
                      >
                        {opt.label}
                      </button>
                    ))}
                  </div>
                </div>
                {(sm.error || sm.warning) && (
                  <div className={`rounded border px-2.5 py-1.5 text-[11px] ${sm.error && smModels.length === 0 ? 'border-rose-500/40 bg-rose-500/10 text-rose-200' : 'border-amber-500/35 bg-amber-500/10 text-amber-200'}`}>
                    {sm.error && smModels.length === 0 ? sm.error : sm.warning}
                  </div>
                )}
                <div className="flex flex-wrap gap-1.5">
                  {filteredSm.map((m) => {
                    const isNew = Boolean(m.is_new || addedSet.has(m.id));
                    const sup = String(m.support_status || '');
                    const isBad = sup === 'unsupported' || sup === 'disabled' || m.access_tier === 'disabled' || m.access_tier === 'unavailable';
                    const isCongested = sup === 'congested';
                    const isPending = sup === 'pending_login';
                    const cls = isBad
                      ? 'border-rose-500/35 bg-rose-500/10 text-rose-200/80'
                      : isCongested
                        ? 'border-amber-500/40 bg-amber-500/15 text-amber-200'
                        : isPending
                          ? 'border-slate-700 bg-slate-900/70 text-slate-300'
                          : m.free
                            ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200'
                            : m.requires_pro
                              ? 'border-purple-500/40 bg-purple-500/15 text-purple-200'
                              : 'border-cyan-500/35 bg-cyan-500/10 text-cyan-200';
                    const icon = isBad ? '❌ ' : isCongested ? '🟡 ' : isPending ? '⚪ ' : (m.free ? '🟢 ' : (m.requires_pro ? '🟣 ' : '🔵 '));
                    const quotaTag = m.credits || m.quota_label || m.access_label || '';
                    return (
                      <span
                        key={m.id}
                        title={[m.name !== m.id ? m.name : '', m.support_label, m.quota_label || m.description, m.reset_label ? `重置: ${m.reset_label}` : '', m.extra ? `余量/备注: ${m.extra}` : ''].filter(Boolean).join('\n')}
                        className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 font-mono text-[11px] ${cls} ${isNew ? 'ring-1 ring-emerald-400' : ''}`}
                      >
                        {isNew && <span className="text-[10px]">🆕</span>}
                        <span>{icon}{m.id}</span>
                        {quotaTag && <span className="text-[10px] opacity-85">({quotaTag})</span>}
                      </span>
                    );
                  })}
                  {filteredSm.length === 0 && (
                    <span className="text-[11px] text-slate-500">
                      {modelsProbeBusy ? '正在探测上游模型目录...' : '当前筛选无匹配模型'}
                    </span>
                  )}
                </div>
              </div>
            )}
          </div>
        );
      })()}

      {/* Web MCP Bindings */}
      {bridgeProvider && (() => {
        const groupedBindings = groupBindingEntries(bindings, bindSort);
        const totalBindingCount = Object.keys(bindings || {}).length;
        const activeFilter = bindClientFilter !== 'all' && !groupedBindings.some((g) => g.meta.id === bindClientFilter)
          ? 'all'
          : bindClientFilter;
        const acctEmailMap = new Map(
          (detail?.accounts || [])
            .filter((a) => a?.name && a?.email && a.email !== '-')
            .map((a) => [a.name, a.email]),
        );
        const sortedFlat = sortBindingEntries(bindings, bindSort)
          .map(([ch, info]) => [ch, info, classifyChannelClient(ch, info)])
          .filter(([, , meta]) => activeFilter === 'all' || meta.id === activeFilter);
        const renderBindingCard = ([ch, info, meta]) => {
          const email = info.account_email || acctEmailMap.get(info.account) || '';
          const convShort = info.conv_url ? String(info.conv_url).replace(/^https?:\/\/[^/]+/, '') : '';
          return (
            <div key={ch} className="flex items-center justify-between gap-2 rounded-lg border border-slate-800 bg-[#090d16] px-3 py-2 text-xs">
              <div className="min-w-0 flex-1 space-y-0.5">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className={`rounded border px-1.5 py-0.2 text-[10px] font-medium ${meta.badgeCls}`}>
                    {meta.label}
                  </span>
                  {meta.is_legacy && (
                    <span className="rounded border border-slate-700 bg-slate-800/80 px-1 py-0.2 text-[9px] text-slate-400">
                      旧名
                    </span>
                  )}
                  <span className="truncate font-mono font-semibold text-slate-100">{ch}</span>
                  <span className="text-slate-500">→</span>
                  <span className="font-medium text-cyan-300">{info.account}</span>
                </div>
                {(email || meta.room_id || meta.room_title) && (
                  <div className="flex flex-wrap items-center gap-1.5 truncate text-[11px] text-slate-400">
                    {email && <span className="truncate">{email}</span>}
                    {email && (meta.room_title || meta.room_id) && <span className="text-slate-600">·</span>}
                    {(meta.room_title || meta.room_id) && (
                      <span className="truncate text-indigo-300" title={meta.room_id}>
                        群: {meta.room_title || meta.room_id}
                      </span>
                    )}
                  </div>
                )}
                <div className="flex items-center gap-1.5 truncate text-[10px] text-slate-500" title={info.conv_url || ''}>
                  <span>{fmtTs(info.updated_at)}</span>
                  {convShort && (
                    <>
                      <span>·</span>
                      <span className="truncate font-mono text-slate-500">{convShort}</span>
                    </>
                  )}
                </div>
              </div>
              <div className="flex shrink-0 items-center gap-1">
                <ActionBtn
                  onClick={() => openBindForm(ch, info.account, info.conv_url || '', true)}
                  title="更换此频道绑定的账号"
                >
                  <Link2 className="h-3 w-3" /> 换绑
                </ActionBtn>
                <ActionBtn
                  variant="warning"
                  onClick={() => unbindChannel(bridgeProvider, ch)}
                >
                  <Unlink className="h-3 w-3" /> 解绑
                </ActionBtn>
              </div>
            </div>
          );
        };
        const isMcpOpen = showMcpBindings || bindFormOpen;
        const toggleMcpOpen = () => {
          if (isMcpOpen) {
            setShowMcpBindings(false);
            setBindFormOpen(false);
          } else {
            setShowMcpBindings(true);
          }
        };
        return (
          <div className="rounded-xl border border-slate-800 bg-[#0e1422] px-4 py-3">
            <div className={`${isMcpOpen ? 'mb-2.5' : ''} flex flex-wrap items-center justify-between gap-2`}>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={toggleMcpOpen}
                  className="inline-flex items-center gap-1.5 text-left hover:opacity-90"
                >
                  {isMcpOpen ? <ChevronUp className="h-4 w-4 text-cyan-400" /> : <ChevronDown className="h-4 w-4 text-cyan-400" />}
                  <h3 className="text-sm font-semibold text-slate-100">
                    MCP 频道固定绑定 ({totalBindingCount})
                  </h3>
                </button>
                {!isMcpOpen && groupedBindings.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1">
                    {groupedBindings.map(({ meta, entries }) => (
                      <button
                        key={meta.id}
                        type="button"
                        onClick={() => {
                          setBindClientFilter(meta.id);
                          setShowMcpBindings(true);
                        }}
                        className={`rounded border px-1.5 py-0.2 text-[10px] transition hover:opacity-90 ${meta.badgeCls}`}
                        title={`点击展开并筛选 ${meta.label}`}
                      >
                        {meta.label} {entries.length}
                      </button>
                    ))}
                  </div>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                {isMcpOpen && (
                  <>
                    <span className="inline-flex items-center gap-1 text-[11px] text-slate-500">
                      <ArrowUpDown className="h-3 w-3" /> 排序:
                    </span>
                    {[
                      ['group', '分组自然序'],
                      ['account', '按账号'],
                      ['updated', '按活跃时间'],
                    ].map(([mode, lbl]) => (
                      <button
                        key={mode}
                        type="button"
                        onClick={() => setBindSort(mode)}
                        className={`rounded-md border px-2 py-0.5 text-[11px] ${
                          bindSort === mode
                            ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-200'
                            : 'border-slate-800 text-slate-400 hover:text-slate-200'
                        }`}
                      >
                        {lbl}
                      </button>
                    ))}
                  </>
                )}
                <ActionBtn variant="primary" onClick={() => openBindForm('', '', '', false)}>
                  <Plus className="h-3 w-3" /> 新增绑定
                </ActionBtn>
                <ActionBtn onClick={toggleMcpOpen}>
                  {isMcpOpen ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
                  {isMcpOpen ? '收起' : '展开明细'}
                </ActionBtn>
              </div>
            </div>

            {isMcpOpen && (
              <>
            {groupedBindings.length > 0 && (
              <div className="mb-3 flex flex-wrap items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => setBindClientFilter('all')}
                  className={`rounded-md border px-2 py-0.5 text-[11px] ${
                    activeFilter === 'all'
                      ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-200'
                      : 'border-slate-800 bg-[#090d16] text-slate-400 hover:text-slate-200'
                  }`}
                >
                  全部 ({totalBindingCount})
                </button>
                {groupedBindings.map(({ meta, entries }) => (
                  <button
                    key={meta.id}
                    type="button"
                    onClick={() => setBindClientFilter(activeFilter === meta.id ? 'all' : meta.id)}
                    className={`rounded-md border px-2 py-0.5 text-[11px] transition-colors ${
                      activeFilter === meta.id
                        ? meta.badgeCls
                        : 'border-slate-800 bg-[#090d16] text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    {meta.label} ({entries.length})
                  </button>
                ))}
              </div>
            )}

            {bindFormOpen && (
              <form onSubmit={submitBinding} className="mb-3 space-y-2 rounded-lg border border-cyan-500/30 bg-[#090d16] p-3 text-xs">
                {!bindForm.isRebind && (
                  <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                    <span className="text-slate-500">客户端前缀模板:</span>
                    {MCP_CHANNEL_PREFIX_PRESETS.map((p) => (
                      <button
                        key={p.id}
                        type="button"
                        onClick={() => setBindForm((prev) => ({
                          ...prev,
                          channel: prev.channel.replace(/^(?:agy|cursor|codex|wb|vscode|webui)-mcp-/, '')
                            ? `${p.prefix}${prev.channel.replace(/^(?:agy|cursor|codex|wb|vscode|webui)-mcp-/, '')}`
                            : `${p.prefix}1`,
                        }))}
                        className={`rounded border px-2 py-0.5 ${MCP_CLIENT_META[p.id]?.badgeCls || 'border-slate-700 text-slate-300'}`}
                      >
                        {p.label} ({p.prefix}N)
                      </button>
                    ))}
                  </div>
                )}
                <div className="grid grid-cols-1 gap-2 md:grid-cols-4">
                  <input
                    type="text"
                    value={bindForm.channel}
                    disabled={bindForm.isRebind}
                    onChange={(e) => setBindForm((p) => ({ ...p, channel: e.target.value }))}
                    placeholder="频道名 (如 agy-mcp-7 / cursor-mcp-2)"
                    className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 disabled:opacity-60 focus:border-cyan-500 focus:outline-none"
                  />
                  <select
                    value={bindForm.account}
                    onChange={(e) => setBindForm((p) => ({ ...p, account: e.target.value }))}
                    className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 focus:border-cyan-500 focus:outline-none"
                  >
                    {(detail?.accounts || []).map((a) => (
                      <option key={a.name} value={a.name}>
                        {a.name} ({a.status}{a.email && a.email !== '-' ? ` · ${a.email}` : ''})
                      </option>
                    ))}
                  </select>
                  <input
                    type="text"
                    value={bindForm.conv_url}
                    onChange={(e) => setBindForm((p) => ({ ...p, conv_url: e.target.value }))}
                    placeholder="可选 conv_url (https://...)"
                    className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100 focus:border-cyan-500 focus:outline-none"
                  />
                  <div className="flex items-center justify-end gap-1.5">
                    <ActionBtn type="submit" variant="primary" loading={savingBind}>
                      <Link2 className="h-3 w-3" /> {bindForm.isRebind ? '确认换绑' : '保存绑定'}
                    </ActionBtn>
                    <ActionBtn type="button" onClick={() => setBindFormOpen(false)}>取消</ActionBtn>
                  </div>
                </div>
              </form>
            )}

            {totalBindingCount > 0 ? (
              bindSort === 'group' && activeFilter === 'all' ? (
                <div className="space-y-3">
                  {groupedBindings.map(({ meta, entries }) => (
                    <div key={meta.id} className="space-y-1.5">
                      <div className="flex items-center gap-2 text-[11px]">
                        <span className={`rounded border px-1.5 py-0.2 font-medium ${meta.badgeCls}`}>
                          {meta.label}
                        </span>
                        <span className="text-slate-500">{entries.length} 个固定绑定</span>
                      </div>
                      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
                        {entries.map(renderBindingCard)}
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
                  {sortedFlat.map(renderBindingCard)}
                </div>
              )
            ) : (
              <p className="text-xs text-slate-500">暂无频道绑定记录，可点击右上角「新增绑定」创建</p>
            )}
              </>
            )}
          </div>
        );
      })()}

      {/* Concurrent Live Sealed Gmail Import / ThinkBook Harvest Tasks */}
      {activePoolToolJobs.length > 0 && (
        <div ref={poolToolPanelRef} className="space-y-3">
          {activePoolToolJobs.length > 1 && (
            <div className="flex items-center justify-between px-1 text-[11px] text-slate-400">
              <span>
                并发固化/导入任务 ({activePoolToolJobs.filter((x) => x.job?.status === 'running').length} 个运行中 / 共 {activePoolToolJobs.length} 个)
              </span>
              {activePoolToolJobs.some((x) => x.job?.status !== 'running') && (
                <button
                  type="button"
                  onClick={() => setPoolToolJobs((prev) => prev.filter((x) => x.job?.status === 'running'))}
                  className="text-slate-400 hover:text-slate-100 underline"
                >
                  清空已完成
                </button>
              )}
            </div>
          )}
          {activePoolToolJobs.map((item) => {
            const j = item.job;
            const isImport = item.kind === 'import';
            const failedCnt = Number(j.failed_count || j.error_count || 0);
            const isOkEnd = j.status === 'done' && (isImport
              ? ((j.ok_count || 0) > 0 && failedCnt === 0)
              : ((j.error_count || 0) === 0 && (j.imported_count || j.sealed_count || 0) > 0));
            const isPartialEnd = j.status === 'done' && isImport && (j.ok_count || 0) > 0 && failedCnt > 0;
            const isFailEnd = j.status !== 'running' && !isOkEnd && !isPartialEnd;
            const failedRows = (
              Array.isArray(j.result?.results)
                ? j.result.results.filter((r) => r && !r.ok)
                : (Array.isArray(j.failed_items) ? j.failed_items : [])
            );
            const retryRows = failedRows.filter((r) => !r.provider_banned && r.state !== 'provider_banned');
            const retryAccts = retryRows.map((r) => r.slot).filter(Boolean);
            const retryEmails = retryRows.map((r) => r.email).filter(Boolean);
            const hPhase = j.handoff_phase || 'waiting_human';
            const isQueued = hPhase === 'queued';
            const isResuming = hPhase === 'resuming';
            const curAcct = j.current_account || j.handoff_account || '';
            const curEmail = j.current_email || j.handoff_email || (Array.isArray(item.emails) && item.emails[0]) || '';
            const hEmail = j.handoff_email || curEmail;
            const hTarget = j.handoff_target || 'recovery';
            const cardBorder = (j.status === 'running' && j.handoff_required && !isQueued) || isPartialEnd
              ? 'border-amber-400/75 bg-amber-950/15 shadow-[0_0_24px_rgba(245,158,11,0.12)]'
              : isFailEnd
              ? 'border-rose-500/55 bg-rose-950/10'
              : j.status === 'running'
              ? 'border-cyan-500/40 bg-[#0b1120]'
              : 'border-emerald-500/40 bg-[#0b1120]';
            const iconColor = (j.status === 'running' && j.handoff_required) || isPartialEnd
              ? 'text-amber-400'
              : isFailEnd
              ? 'text-rose-400'
              : j.status === 'running'
              ? 'text-cyan-400'
              : 'text-emerald-400';
            const barColor = isFailEnd ? 'bg-rose-400' : (isPartialEnd ? 'bg-amber-400' : 'bg-emerald-400');
            return (
              <div
                key={j.job_id}
                id={`pool-tool-job-${j.job_id}`}
                className={`rounded-xl border p-4 shadow-lg space-y-2.5 ${cardBorder}`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-2">
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    <Terminal className={`h-4 w-4 ${iconColor}`} />
                    <span className="font-semibold text-slate-100">
                      {isImport
                        ? `导入固化 Gmail 并在线登录 · ${item.targetPool}${item.targetLabel ? ` · ${item.targetLabel}` : ''} (${j.done_count || 0}/${j.total || 0})`
                        : `ThinkBook Chrome 采集固化 (${j.done_count || 0}/${j.total || 0})`}
                    </span>
                    <StatusBadge
                      status={j.status === 'running' ? 'working' : (isOkEnd ? 'ok' : (isPartialEnd ? 'limited' : 'invalid'))}
                      label={j.status === 'running' ? '进行中' : (isOkEnd ? '全部成功' : (isPartialEnd ? '部分成功' : (j.status === 'cancelled' ? '已取消' : '未成功')))}
                    />
                    {isImport ? (
                      <span className={`tabular-nums ${(j.ok_count || 0) > 0 ? 'text-emerald-300' : 'text-slate-400'}`}>
                        在线 ok {j.ok_count || 0}
                      </span>
                    ) : (
                      <span className="text-emerald-300 tabular-nums">导入/保留 {j.imported_count || 0}</span>
                    )}
                    {failedCnt > 0 && (
                      <span className="rounded bg-rose-500/20 px-1.5 py-0.5 font-semibold text-rose-300 tabular-nums">
                        失败/待人工 {failedCnt}
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-2">
                    {j.total > 0 && (
                      <div className="w-36 h-1.5 rounded-full bg-slate-800 overflow-hidden">
                        <div
                          className={`h-full ${barColor} transition-all duration-300`}
                          style={{ width: `${Math.min(100, Math.round(((j.done_count || 0) / j.total) * 100))}%` }}
                        />
                      </div>
                    )}
                    {j.status === 'running' && isImport && (curAcct || curEmail) && (
                      <>
                        <span className="hidden sm:inline font-mono text-[11px] text-slate-300" title={curEmail || curAcct}>
                          当前: {curAcct || curEmail}
                        </span>
                        <ActionBtn
                          size="xs"
                          variant="warning"
                          onClick={() => sendPoolToolHandoffAction(item, 'ban_and_next', curEmail, hTarget)}
                          title="将当前正在处理的账号标记为被该模型服务商禁止（禁用并跳过），立即继续下一个账号"
                        >
                          <Ban className="h-3 w-3" /> 标记禁止·继续下个
                        </ActionBtn>
                      </>
                    )}
                    {j.status === 'running' && item.cancelUrl && (
                      <ActionBtn size="xs" variant="danger" onClick={() => cancelPoolToolJob(item)} title="终止整个批量导入任务">
                        取消
                      </ActionBtn>
                    )}
                    <button
                      type="button"
                      onClick={() => {
                        if (j.status === 'running' && item.cancelUrl) cancelPoolToolJob(item);
                        setPoolToolJobs((prev) => prev.filter((x) => x.job?.job_id !== j.job_id));
                      }}
                      className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
                      title="关闭此任务日志"
                    >
                      <X className="h-4 w-4" />
                    </button>
                  </div>
                </div>
                {(j.logs || []).length > 0 && (
                  <AutoScrollPre
                    text={j.logs.join('\n')}
                    className="max-h-52 overflow-auto rounded-lg bg-[#070a12] p-2.5 font-mono text-[11px] leading-relaxed text-slate-200 whitespace-pre-wrap"
                  />
                )}
                {j.status === 'running' && j.handoff_required && isQueued && (
                  <RecoveryQueueBanner
                    job={j}
                    selfLabel={j.handoff_account || item.targetLabel || j.handoff_email}
                    preemptBusy={preemptingJobId === j.job_id}
                    onPreempt={preemptRecoveryHandoffJob}
                    onCancel={() => cancelPoolToolJob(item)}
                  />
                )}
                {j.status === 'running' && j.handoff_required && !isQueued && (
                  <div className={`rounded-xl border p-3 space-y-2.5 ${
                    isResuming ? 'border-cyan-400/65 bg-cyan-950/20' : 'border-amber-500/50 bg-[#070a12]'
                  }`}>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className={`flex items-center gap-2 text-xs font-semibold ${isResuming ? 'text-cyan-200' : 'text-amber-200'}`}>
                        <AlertTriangle className={`h-4 w-4 shrink-0 ${isResuming ? 'text-cyan-400 animate-pulse' : 'text-amber-400'}`} />
                        <span>
                          {isResuming
                            ? `🔄 ${j.handoff_reason || '已检测到验证通过，正在自动续接填写密码 / 2FA 并保存...'}`
                            : `👉 最后一步请您操作 (${j.handoff_account || item.targetLabel}${j.sub_platform ? ` · ${j.sub_platform.toUpperCase()}` : ''})：${j.handoff_reason || '请在下方画面点击完成验证，通过后将自动续接并保存'}`}
                        </span>
                        {!isResuming && (j.handoff_deadline_at > 0 || j.handoff_remaining_sec > 0) && (() => {
                          const cd = fmtHandoffCountdown(j.handoff_deadline_at, j.handoff_remaining_sec, liveClockSec);
                          return (
                            <span className={`inline-flex items-center gap-1 rounded px-2 py-0.5 font-mono text-[11px] tabular-nums ${
                              cd.rem <= 60 ? 'bg-rose-500/25 text-rose-200 animate-pulse' : 'bg-amber-500/20 text-amber-100'
                            }`}>
                              <Clock className="h-3 w-3" /> 剩余 {cd.text}
                            </span>
                          );
                        })()}
                      </div>
                      <div className="flex flex-wrap items-center gap-1.5">
                        {hEmail && (
                          <>
                            <ActionBtn size="xs" onClick={() => sendPoolToolHandoffAction(item, 'email', hEmail, hTarget)}>
                              填邮箱+回车
                            </ActionBtn>
                            <ActionBtn size="xs" variant="primary" onClick={() => sendPoolToolHandoffAction(item, 'password', hEmail, hTarget)}>
                              <KeyRound className="h-3 w-3" /> 填密码+回车
                            </ActionBtn>
                            <ActionBtn size="xs" onClick={() => sendPoolToolHandoffAction(item, 'password_only', hEmail, hTarget)} title="仅填入密码不提交，适合带图片验证码页面">
                              仅填密码
                            </ActionBtn>
                            <ActionBtn size="xs" variant="success" onClick={() => sendPoolToolHandoffAction(item, 'totp', hEmail, hTarget)}>
                              填 2FA 码+回车
                            </ActionBtn>
                          </>
                        )}
                        <ActionBtn size="xs" onClick={() => sendPoolToolHandoffAction(item, 'enter', '', hTarget)}>
                          回车继续
                        </ActionBtn>
                        <ActionBtn size="xs" variant="success" onClick={() => sendPoolToolHandoffAction(item, 'complete', hEmail, hTarget)} title="检测是否已登录完成并保存关闭窗口（未完成时窗口保持为您开启）">
                          我已完成·检测保存
                        </ActionBtn>
                        {isImport && (
                          <>
                            <ActionBtn size="xs" onClick={() => sendPoolToolHandoffAction(item, 'extend_timeout', hEmail, hTarget, { extend_sec: 300 })} title="延长当前确认倒计时 5 分钟">
                              <Clock className="h-3 w-3" /> 延长 +5m
                            </ActionBtn>
                            <ActionBtn size="xs" onClick={() => sendPoolToolHandoffAction(item, 'skip_and_next', hEmail, hTarget)} title="暂不处理此账号，直接跳过并继续下一个">
                              跳过·继续下个
                            </ActionBtn>
                          </>
                        )}
                        {isImport && (
                          <ActionBtn
                            size="xs"
                            variant="warning"
                            onClick={() => sendPoolToolHandoffAction(item, 'ban_and_next', hEmail, hTarget)}
                            title="当前账号有问题或被模型服务商禁止：标记为被模型服务商禁止，关闭当前登录窗口并继续下一个账号"
                          >
                            <Ban className="h-3 w-3" /> 标记服务商禁止·继续下个
                          </ActionBtn>
                        )}
                        <ActionBtn size="xs" variant="danger" onClick={() => cancelPoolToolJob(item)} title="用户手动关闭交互窗口并终止整批任务">
                          关闭窗口
                        </ActionBtn>
                      </div>
                    </div>
                    <div className="w-full">
                      <RemoteDesktopViewer
                        key={`${j.job_id}:${hTarget}`}
                        active={isActive}
                        target={hTarget}
                        lockedTarget={String(hTarget || '').startsWith('vdesk:')}
                        hideTargetBar={String(hTarget || '').startsWith('vdesk:')}
                        onClose={() => cancelPoolToolJob(item)}
                      />
                    </div>
                  </div>
                )}
                {j.status !== 'running' && (
                  <div className={`rounded-xl border px-3 py-2.5 text-xs space-y-2 ${
                    isOkEnd
                      ? 'border-emerald-500/50 bg-emerald-950/25 text-emerald-100'
                      : isPartialEnd
                      ? 'border-amber-500/55 bg-amber-950/20 text-amber-100'
                      : 'border-rose-500/55 bg-rose-950/25 text-rose-100'
                  }`}>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="min-w-0 flex-1">
                        {isOkEnd ? (
                          <span className="font-semibold text-emerald-200">
                            ✅ {isImport ? `导入并登录成功！(${j.ok_count || 0}/${j.total || 0})` : `采集固化成功！(${j.imported_count || 0} 个)`}
                          </span>
                        ) : (
                          <span>
                            <span className={`font-semibold ${isPartialEnd ? 'text-amber-200' : 'text-rose-200'}`}>
                              {isPartialEnd ? '⚠️' : '❌'} {isImport ? (isPartialEnd ? `部分激活（成功 ${j.ok_count || 0} / 失败 ${failedCnt}）` : '固化导入登录未成功') : '采集固化未成功'}
                            </span>
                            <span className={`ml-2 ${isPartialEnd ? 'text-amber-200/90' : 'text-rose-200/90'}`}>
                              {j.error || (j.logs || []).slice(-1)[0] || '请展开日志查看详情'}
                            </span>
                          </span>
                        )}
                      </div>
                      {!isOkEnd && isImport && (
                        <ActionBtn
                          size="xs"
                          variant="primary"
                          onClick={() => {
                            const baseOpts = { ...(item.retryOpts || {}), pool: item.targetPool || activePool };
                            if (retryRows.length > 0) {
                              const allHaveSlot = retryAccts.length === retryRows.length;
                              const allHaveEmail = retryEmails.length === retryRows.length;
                              if (allHaveSlot && retryAccts.length > 0) {
                                return startImportSealedGmails(
                                  retryAccts,
                                  retryEmails.length > 0 ? retryEmails : null,
                                  baseOpts,
                                );
                              }
                              if (allHaveEmail && retryEmails.length > 0) {
                                return startImportSealedGmails(null, retryEmails, { ...baseOpts, force_relogin: true });
                              }
                              return startImportSealedGmails(
                                retryAccts.length > 0 ? retryAccts : null,
                                retryEmails.length > 0 ? retryEmails : null,
                                { ...baseOpts, force_relogin: true },
                              );
                            }
                            return startImportSealedGmails(
                              Array.isArray(item.accounts) && item.accounts.length > 0 ? item.accounts : null,
                              Array.isArray(item.emails) && item.emails.length > 0 ? item.emails : null,
                              baseOpts,
                            );
                          }}
                        >
                          <RefreshCw className="h-3 w-3" /> {retryRows.length > 0 ? `重试失败项 (${retryRows.length})` : '重新尝试'}
                        </ActionBtn>
                      )}
                    </div>
                    {isImport && failedRows.length > 0 && (
                      <div className="space-y-1.5 border-t border-slate-800/70 pt-2">
                        {failedRows.slice(0, 10).map((fr, idxF) => {
                          const jobPool = item.targetPool || activePool;
                          const isAgyJob = jobPool === 'antigravity';
                          const needsInteractive = [
                            'needs_human_verification', 'recaptcha_challenge', 'wrong_password', 'missing_password',
                            'handoff_timeout', 'colab_needs_login', 'kaggle_needs_login',
                            'timeout', 'cancelled', 'login_rc_1', 'login_rc_2', 'login_rc_4',
                            'validation_required', 'tos_violation', 'unsupported_location', 'ineligible',
                            'subscription_required', 'invalid_grant', 'oauth_failed',
                          ].includes(fr.state);
                          const isQr = fr.state === 'google_qr_verify';
                          const shotUrl = fr.challenge_screenshot
                            ? `/api/pools/challenge-screenshot?path=${encodeURIComponent(fr.challenge_screenshot)}`
                            : '';
                          const stateBadgeMap = {
                            handoff_timeout: '人工确认超时 (可重新发起继续)',
                            colab_needs_login: 'Colab 待单独登录',
                            kaggle_needs_login: 'Kaggle 待单独登录',
                            needs_human_verification: '需人机验证 (hCaptcha/CF)',
                            validation_required: '需 Google 账号验证 (VALIDATION_REQUIRED)',
                            tos_violation: 'ToS 违规封禁 (TOS_VIOLATION)',
                            unsupported_location: '地区不支持 (UNSUPPORTED_LOCATION)',
                            ineligible: '账号无 Antigravity 资格 (INELIGIBLE)',
                            subscription_required: '需要订阅 (SUBSCRIPTION_REQUIRED)',
                            invalid_grant: '授权失效 (INVALID_GRANT)',
                            provider_banned: '被模型服务商禁止',
                            skipped: '已跳过',
                          };
                          return (
                            <div
                              key={`${fr.slot || fr.email || idxF}`}
                              className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800/90 bg-[#070a12]/90 px-2.5 py-2 text-[11px]"
                            >
                              <div className="min-w-0 flex-1 space-y-0.5">
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <span className="font-mono font-semibold text-slate-100">{fr.slot || '-'}</span>
                                  {fr.email && <span className="text-slate-400">{fr.email}</span>}
                                  <span className="rounded bg-rose-500/20 px-1.5 py-0.5 font-mono text-[10px] text-rose-200">
                                    {stateBadgeMap[fr.state] || fr.state}
                                  </span>
                                </div>
                                {fr.detail && (
                                  <div className="text-[10px] leading-snug text-rose-200/90 whitespace-pre-wrap break-words">{fr.detail}</div>
                                )}
                              </div>
                              <div className="flex flex-wrap items-center gap-1.5 shrink-0">
                                {shotUrl && (
                                  <a
                                    href={shotUrl}
                                    target="_blank"
                                    rel="noreferrer"
                                    className="inline-flex items-center gap-1 rounded border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 text-[10px] text-amber-200 hover:bg-amber-500/20"
                                    title="查看触发人机挑战时的现场截图"
                                  >
                                    <Eye className="h-3 w-3" /> 验证截图
                                  </a>
                                )}
                                {fr.slot && fr.validation_url && (
                                  <ActionBtn
                                    size="xs"
                                    variant="warning"
                                    onClick={() => openAccountInRemoteDesktop(fr.slot, fr.email || '', fr.validation_url)}
                                    title="在服务器远程桌面 (:98) 使用该账号保存的登录态与专属代理打开 Google 验证页"
                                  >
                                    <Monitor className="h-3 w-3" /> 远程桌面打开验证
                                  </ActionBtn>
                                )}
                                {fr.slot && fr.appeal_url && (
                                  <ActionBtn
                                    size="xs"
                                    variant="danger"
                                    onClick={() => openAccountInRemoteDesktop(fr.slot, fr.email || '', fr.appeal_url)}
                                    title="在服务器远程桌面 (:98) 打开 ToS 申诉页"
                                  >
                                    <Monitor className="h-3 w-3" /> 远程桌面打开申诉
                                  </ActionBtn>
                                )}
                                {fr.slot && (needsInteractive || isQr) && (
                                  <ActionBtn
                                    size="xs"
                                    variant="primary"
                                    onClick={() => handoffToRemoteDesktop(fr.slot, fr.email || '')}
                                    title="在服务器远程桌面 :98 打开交互浏览器完成登录/验证"
                                  >
                                    <Monitor className="h-3 w-3" /> {isAgyJob ? '远程桌面登录' : '桌面过盾'}
                                  </ActionBtn>
                                )}
                                {!isAgyJob && fr.slot && needsInteractive && (
                                  <ActionBtn
                                    size="xs"
                                    variant="success"
                                    onClick={() => launchLocalChromeLoginPopup(fr.slot, fr.email || '')}
                                    title="弹出本机独立 Chrome 登录后自动采集回写"
                                  >
                                    <ExternalLink className="h-3 w-3" /> 本机采集
                                  </ActionBtn>
                                )}
                                {fr.slot && isQr && (
                                  <ActionBtn
                                    size="xs"
                                    variant="warning"
                                    onClick={() => openAndroidRecoveryPanel('', fr.slot)}
                                  >
                                    <ShieldCheck className="h-3 w-3" /> 扫码恢复
                                  </ActionBtn>
                                )}
                                {(fr.provider_banned || fr.state === 'provider_banned') ? (
                                  <ActionBtn
                                    size="xs"
                                    variant="primary"
                                    onClick={() => setProviderBanForPool(jobPool, { email: fr.email || '', account: fr.slot || '', banned: false })}
                                    title="解除该账号在当前模型服务商的禁止标记"
                                  >
                                    <Unlock className="h-3 w-3" /> 解除禁止
                                  </ActionBtn>
                                ) : (
                                  <>
                                    {(fr.email || fr.slot) && (
                                      <ActionBtn
                                        size="xs"
                                        variant="danger"
                                        onClick={() => setProviderBanForPool(jobPool, { email: fr.email || '', account: fr.slot || '', banned: true, reason: fr.detail || fr.state || '' })}
                                        title="将该账号标记为被当前模型服务商禁止，后续批量导入自动跳过"
                                      >
                                        <Ban className="h-3 w-3" /> 标记服务商禁止
                                      </ActionBtn>
                                    )}
                                    {(fr.slot || fr.email) && (
                                      <ActionBtn
                                        size="xs"
                                        onClick={() => startImportSealedGmails(
                                          fr.slot ? [fr.slot] : null,
                                          fr.email ? [fr.email] : null,
                                          {
                                            ...(item.retryOpts || {}),
                                            pool: item.targetPool || activePool,
                                            ...(!fr.slot ? { force_relogin: true } : {}),
                                          },
                                        )}
                                      >
                                        <RefreshCw className="h-3 w-3" /> 单号重试
                                      </ActionBtn>
                                    )}
                                  </>
                                )}
                              </div>
                            </div>
                          );
                        })}
                        {failedRows.length > 10 && (
                          <div className="text-[10px] text-slate-400">仅展示前 10 条失败项（共 {failedRows.length} 条），其余请查看上方日志或下方账号行</div>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {/* Concurrent Live Relogin Log Drawers */}
      {activePoolReloginJobs.length > 0 && (
        <div ref={reloginPanelRef} id="relogin-job-panel" className="space-y-3">
          {activePoolReloginJobs.length > 1 && (
            <div className="flex items-center justify-between px-1 text-[11px] text-slate-400">
              <span>
                并发重登任务 ({activePoolReloginJobs.filter((x) => x.status === 'running').length} 个运行中 / 共 {activePoolReloginJobs.length} 个)
              </span>
              {activePoolReloginJobs.some((x) => x.status !== 'running') && (
                <button
                  type="button"
                  onClick={() => setReloginJobs((prev) => prev.filter((x) => x.pool !== activePool || x.status === 'running'))}
                  className="text-slate-400 hover:text-slate-100 underline"
                >
                  清空已完成
                </button>
              )}
            </div>
          )}
          {activePoolReloginJobs.map((rj) => {
            const matchedRow = (detail?.accounts || []).find((x) => x.name === rj.account);
            const cleanJobEmail = matchedRow?.email && matchedRow.email !== '-' ? matchedRow.email : '';
            const showWebManualActions =
              isWebPool &&
              (rj.status === 'needs_manual' ||
                ['recaptcha_challenge', 'about_you_required', 'phone_verify_required'].includes(rj.error_code));
            const hTarget = rj.handoff_target || 'recovery';
            const hEmail = rj.handoff_email || cleanJobEmail;
            const rjQueued = rj.handoff_phase === 'queued';
            return (
              <div
                key={rj.job_id}
                id={`relogin-job-${rj.job_id}`}
                className={`rounded-xl border p-4 shadow-lg ${
                  rj.status === 'running' && rj.handoff_required && !rjQueued
                    ? 'border-amber-400/70 bg-amber-950/15 shadow-[0_0_24px_rgba(245,158,11,0.12)]'
                    : 'border-cyan-500/35 bg-[#0b1120]'
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-2.5">
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    <Terminal className="h-4 w-4 text-cyan-400" />
                    <span className="font-semibold text-slate-100">
                      重登实时日志 · {rj.pool}/{rj.account}
                    </span>
                    <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                      {rj.mode === 'auto' ? '自动模式' : '桌面交互'}
                    </span>
                    <span
                      className={`rounded px-2 py-0.5 text-[10px] font-semibold ${
                        rj.status === 'running'
                          ? 'bg-cyan-500/20 text-cyan-300'
                          : rj.status === 'succeeded'
                          ? 'bg-emerald-500/20 text-emerald-300'
                          : rj.status === 'needs_manual'
                          ? 'bg-amber-500/20 text-amber-300'
                          : 'bg-rose-500/20 text-rose-300'
                      }`}
                    >
                      {rj.status === 'running'
                        ? (rjQueued ? '排队等待 :98...' : '运行中...')
                        : rj.status === 'succeeded'
                        ? '重登成功'
                        : rj.status === 'needs_manual'
                        ? '需人工/验证码'
                        : `失败 (exit=${rj.exit_code})`}
                    </span>
                    <span className="text-[11px] text-slate-500 tabular-nums">耗时 {rj.elapsed_sec}s</span>
                  </div>
                  <div className="flex items-center gap-1.5">
                    <ActionBtn
                      size="xs"
                      variant="warning"
                      loading={androidBusy === `import:${rj.pool}:${rj.account || cleanJobEmail}`}
                      onClick={() => importSessionToAndroidChrome(rj.account || '', cleanJobEmail, rj.pool || activePool)}
                      title="实时同步此账号当前登录态与固定代理，并固化到手机模拟器 Chrome"
                    >
                      <Smartphone className="h-3 w-3" /> 手机Chrome
                    </ActionBtn>
                    {rj.status === 'running' && (
                      <ActionBtn size="xs" variant="danger" onClick={() => cancelReloginJob(rj.pool, rj.job_id)}>
                        取消重登
                      </ActionBtn>
                    )}
                    <button
                      type="button"
                      onClick={() => {
                        if (rj.status === 'running') cancelReloginJob(rj.pool, rj.job_id);
                        setReloginJobs((prev) => prev.filter((x) => x.job_id !== rj.job_id));
                      }}
                      className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
                      title="关闭此日志面板"
                    >
                      <X className="h-4 w-4" />
                    </button>
                  </div>
                </div>
                {(rj.error_code || rj.needs_manual_hint || showWebManualActions) && (
                  <>
                    {rj.error_code && (
                      <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-rose-500/35 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
                        <div className="flex flex-wrap items-center gap-2">
                          <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-rose-400" />
                          <span className="font-semibold">错误识别: {rj.error_title || rj.error_code}</span>
                          {rj.verify_url && (
                            <code className="rounded bg-slate-900/80 px-1.5 py-0.5 text-[11px] text-amber-300">
                              {rj.verify_url}
                            </code>
                          )}
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5">
                          {rj.error_code === 'google_qr_verify' && (
                            <>
                              <ActionBtn size="xs" variant="warning" onClick={() => openAndroidRecoveryPanel(rj.verify_url || '', rj.account || '')}>
                                <ShieldCheck className="h-3 w-3" /> 启动安卓模拟器扫码恢复
                              </ActionBtn>
                              <ActionBtn size="xs" variant="default" onClick={() => { setRemoteDesktopTarget('recovery'); setRemoteDesktopOpen(true); }}>
                                <Monitor className="h-3 w-3" /> 打开远程恢复桌面
                              </ActionBtn>
                            </>
                          )}
                          {rj.error_code === 'wrong_password' && (
                            <ActionBtn size="xs" variant="primary" onClick={() => openCredDrawer(rj.account)}>
                              <KeyRound className="h-3 w-3" /> 核对账号凭证/2FA
                            </ActionBtn>
                          )}
                        </div>
                      </div>
                    )}
                    {(rj.needs_manual_hint || showWebManualActions) && (
                      <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
                        <div className="flex items-start gap-2">
                          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                          <span>{rj.needs_manual_hint || '检测到需要人工验证（Cloudflare / 图片验证码 / 个人资料确认），请选择远程桌面或本机浏览器完成，完成后将自动保存 storage_state.json 并清理冷却。'}</span>
                        </div>
                        {showWebManualActions && (
                          <div className="flex flex-wrap items-center gap-1.5">
                            <ActionBtn size="xs" variant="primary" onClick={() => handoffToRemoteDesktop(rj.account, cleanJobEmail)}>
                              <Monitor className="h-3 w-3" /> 切桌面交互并打开远程桌面
                            </ActionBtn>
                            <ActionBtn size="xs" variant="success" onClick={() => launchLocalChromeLoginPopup(rj.account, cleanJobEmail)}>
                              <ExternalLink className="h-3 w-3" /> 本机 Chrome 登录并采集
                            </ActionBtn>
                            <ActionBtn size="xs" variant="default" loading={extractingChrome} onClick={() => oneClickExtractChromeSession(rj.account, cleanJobEmail)}>
                              <Sparkles className="h-3 w-3" /> 一键直采 Chrome 会话
                            </ActionBtn>
                          </div>
                        )}
                      </div>
                    )}
                  </>
                )}
                <AutoScrollPre
                  text={(rj.log_lines || []).join('\n') || '等待输出...'}
                  className="mt-2.5 max-h-56 overflow-auto rounded-lg border border-slate-800 bg-[#060911] p-3 font-mono text-[11px] leading-relaxed text-slate-300"
                />
                {rj.status === 'running' && rjQueued && (
                  <RecoveryQueueBanner
                    className="mt-3"
                    job={rj}
                    selfLabel={`${rj.pool}/${rj.account}`}
                    preemptBusy={preemptingJobId === rj.job_id}
                    onPreempt={preemptRecoveryHandoffJob}
                    onCancel={() => cancelReloginJob(rj.pool, rj.job_id)}
                  />
                )}
                {rj.status === 'running' && rj.handoff_required && !rjQueued && (
                  <div className="mt-3 rounded-xl border border-amber-500/50 bg-[#070a12] p-3 space-y-2.5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2 text-xs font-semibold text-amber-200">
                        <AlertTriangle className="h-4 w-4 text-amber-400 shrink-0" />
                        <span>
                          {(rj.handoff_phase || '') === 'resuming'
                            ? `🔄 ${rj.handoff_reason || '已检测到验证通过，正在自动续接填写密码 / 2FA 并保存...'}`
                            : `👉 最后一步请您操作：${rj.handoff_reason || '请在下方画面点击或输入完成验证，完成后将自动续接并保存'}`}
                        </span>
                        {(rj.handoff_deadline_at > 0 || rj.handoff_remaining_sec > 0) && (() => {
                          const cd = fmtHandoffCountdown(rj.handoff_deadline_at, rj.handoff_remaining_sec, liveClockSec);
                          return (
                            <span className={`inline-flex items-center gap-1 rounded px-2 py-0.5 font-mono text-[11px] tabular-nums ${
                              cd.rem <= 60 ? 'bg-rose-500/25 text-rose-200 animate-pulse' : 'bg-amber-500/20 text-amber-100'
                            }`}>
                              <Clock className="h-3 w-3" /> 剩余 {cd.text}
                            </span>
                          );
                        })()}
                      </div>
                      <div className="flex flex-wrap items-center gap-1.5">
                        {hEmail && (
                          <>
                            <ActionBtn size="xs" onClick={() => sendReloginSecretToDesktop('email', hEmail, hTarget)}>
                              填邮箱+回车
                            </ActionBtn>
                            <ActionBtn size="xs" variant="primary" onClick={() => sendReloginSecretToDesktop('password', hEmail, hTarget)}>
                              <KeyRound className="h-3 w-3" /> 填密码+回车
                            </ActionBtn>
                            <ActionBtn size="xs" variant="success" onClick={() => sendReloginSecretToDesktop('totp', hEmail, hTarget)}>
                              填 2FA 码+回车
                            </ActionBtn>
                          </>
                        )}
                        <ActionBtn size="xs" onClick={() => sendReloginSecretToDesktop('enter', '', hTarget)}>
                          回车继续
                        </ActionBtn>
                        <ActionBtn size="xs" variant="danger" onClick={() => cancelReloginJob(rj.pool, rj.job_id)}>
                          取消重登
                        </ActionBtn>
                      </div>
                    </div>
                    <div className="w-full">
                      <RemoteDesktopViewer
                        key={`${rj.job_id}:${hTarget}`}
                        active={isActive}
                        target={hTarget}
                        lockedTarget={String(hTarget || '').startsWith('vdesk:')}
                        hideTargetBar={String(hTarget || '').startsWith('vdesk:')}
                        onClose={() => cancelReloginJob(rj.pool, rj.job_id)}
                      />
                    </div>
                  </div>
                )}
                {rj.status !== 'running' && (
                  <div className={`mt-2.5 flex flex-wrap items-center justify-between gap-2 rounded-xl border px-3 py-2 text-xs ${
                    rj.status === 'succeeded'
                      ? 'border-emerald-500/50 bg-emerald-950/25 text-emerald-100'
                      : 'border-rose-500/55 bg-rose-950/25 text-rose-100'
                  }`}>
                    <div className="min-w-0 flex-1">
                      {rj.status === 'succeeded' ? (
                        <span className="font-semibold text-emerald-200">
                          ✅ {rj.pool}/{rj.account} 重登并校验成功！已清理冷却并持久化会话
                        </span>
                      ) : (
                        <span>
                          <span className="font-semibold text-rose-200">❌ {rj.pool}/{rj.account} 重登未成功</span>
                          <span className="ml-2 text-rose-200/85">
                            {rj.error_title || (rj.log_lines || []).slice(-1)[0] || `exit=${rj.exit_code}`}
                          </span>
                        </span>
                      )}
                    </div>
                    {rj.status !== 'succeeded' && (
                      <ActionBtn size="xs" variant="primary" onClick={() => startRelogin(rj.account, 'auto')}>
                        <RefreshCw className="h-3 w-3" /> {rj.handoff_timed_out || rj.error_code === 'handoff_timeout' ? '超时·重新发起继续操作' : '重新尝试重登'}
                      </ActionBtn>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {localPopupJob && (!localPopupJob.pool || localPopupJob.pool === activePool) && !addOpen && (
        <div className={`flex flex-wrap items-center justify-between gap-2 rounded-xl border px-4 py-3 text-xs ${
          localPopupJob.status === 'failed'
            ? 'border-amber-500/45 bg-amber-500/10 text-amber-100'
            : 'border-cyan-500/40 bg-cyan-500/10 text-cyan-100'
        }`}>
          <div>
            <div className="font-semibold">
              🌐 本机隔离 Chrome 重登 ({localPopupJob.pool} / {localPopupJob.targetAccount || '新账号'}) · 状态: <span className="font-mono">{localPopupJob.status}</span>
            </div>
            <div className="mt-0.5 text-[11px] text-cyan-200/80">
              已捕获 Cookie {localPopupJob.cookies_count || 0} 条{(localPopupJob.auth_hits || []).length > 0 ? ` · 核心票据: ${localPopupJob.auth_hits.join(', ')}` : ''}
              {localPopupJob.detected_email ? ` · 识别邮箱: ${localPopupJob.detected_email}` : ''}
            </div>
            {localPopupJob.email_mismatch && (
              <div className="mt-1 text-[11px] text-amber-300">
                ⚠️ Chrome 当前登录邮箱与目标 ({localPopupJob.targetEmail}) 不一致，请切换或使用目标账号重登
              </div>
            )}
            {localPopupJob.error && <div className="mt-1 text-[11px] text-rose-300">{localPopupJob.error}</div>}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {localPopupJob.status === 'failed' && localPopupJob.targetAccount && (
              <ActionBtn
                type="button"
                variant="primary"
                onClick={() => {
                  const ta = localPopupJob.targetAccount;
                  const te = localPopupJob.targetEmail || '';
                  setLocalPopupJob(null);
                  setReloginMode('interactive');
                  handoffToRemoteDesktop(ta, te);
                }}
              >
                <Monitor className="h-3 w-3" /> 改用桌面交互直登
              </ActionBtn>
            )}
            {(localPopupJob.status === 'succeeded' || localPopupJob.status === 'importing') ? (
              <span className="text-[11px] text-emerald-300">正在写入账号池并服务器探活...</span>
            ) : !['failed', 'cancelled'].includes(localPopupJob.status) && (
              <ActionBtn type="button" variant="success" onClick={captureLocalPopupNow}>
                ✅ 我已登录，立即采集入池
              </ActionBtn>
            )}
            <ActionBtn type="button" variant="danger" onClick={cancelLocalPopupJob}>
              {['succeeded', 'importing', 'failed', 'cancelled'].includes(localPopupJob.status) ? '关闭' : '取消'}
            </ActionBtn>
          </div>
        </div>
      )}

      {/* Search & Accounts Table */}
      <div className="rounded-xl border border-slate-800 bg-[#0e1422]">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-4 py-3">
          {supportsRelogin && (
            <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-400">
              <span>重登模式:</span>
              {activePool === 'workbuddy' && (
                <button
                  type="button"
                  onClick={() => setReloginMode('local_oauth')}
                  className={`rounded border px-2 py-0.5 ${
                    reloginMode === 'local_oauth'
                      ? 'border-emerald-500/50 bg-emerald-500/15 text-emerald-200'
                      : 'border-slate-800 text-slate-400 hover:text-slate-200'
                  }`}
                >
                  本机跳转
                </button>
              )}
              {isWebPool && (
                <button
                  type="button"
                  onClick={() => setReloginMode('local_browser')}
                  className={`rounded border px-2 py-0.5 ${
                    reloginMode === 'local_browser'
                      ? 'border-emerald-500/50 bg-emerald-500/15 text-emerald-200'
                      : 'border-slate-800 text-slate-400 hover:text-slate-200'
                  }`}
                >
                  💻 本机 Chrome
                </button>
              )}
              <button
                type="button"
                onClick={() => setReloginMode('auto')}
                className={`rounded border px-2 py-0.5 ${
                  reloginMode === 'auto'
                    ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-200'
                    : 'border-slate-800 text-slate-400 hover:text-slate-200'
                }`}
              >
                {activePool === 'workbuddy' ? '服务器自动' : '自动'}
              </button>
              <button
                type="button"
                onClick={() => setReloginMode('interactive')}
                className={`rounded border px-2 py-0.5 ${
                  reloginMode === 'interactive'
                    ? 'border-amber-500/50 bg-amber-500/15 text-amber-200'
                    : 'border-slate-800 text-slate-400 hover:text-slate-200'
                }`}
              >
                {activePool === 'workbuddy' ? '服务器桌面' : '桌面交互'}
              </button>
            </div>
          )}
          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
            <input
              type="text"
              placeholder="搜索账号 / 邮箱 / 备注 / 详情..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              className="w-64 rounded-lg border border-slate-700 bg-[#090d16] py-1.5 pl-8 pr-3 text-xs text-slate-100 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none"
            />
          </div>
          <div className="flex flex-wrap gap-1.5">
            {[
              ['all', `全部 (${detail?.summary?.total ?? 0})`],
              ['valid', `有效 (${summaryValid})`],
              ['limited', `受限/冷却 (${summaryLimited})`],
              ['invalid', `无效需重登 (${summaryInvalid})`],
              ['disabled', `已禁用 (${summaryDisabled})`],
            ].map(([id, lbl]) => (
              <button
                key={id}
                onClick={() => setStatusFilter(id)}
                className={`rounded-md border px-2.5 py-1 text-[11px] font-medium tabular-nums ${
                  statusFilter === id ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-200' : 'border-slate-800 text-slate-400 hover:text-slate-200'
                }`}
              >
                {lbl}
              </button>
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <label className="flex items-center gap-1.5 text-[11px] text-slate-400">
              <ArrowUpDown className="h-3.5 w-3.5" /> 排序
              <select
                value={accountSort}
                onChange={(e) => setAccountSort(e.target.value)}
                className="rounded-lg border border-slate-700 bg-[#090d16] px-2 py-1 text-[11px] text-slate-100 focus:border-cyan-500 focus:outline-none"
              >
                <option value="default">默认（后端状态）</option>
                <option value="usage7d_time">7天使用时长 ↓</option>
                <option value="usage7d_pct">7天耗额比例 ↓</option>
                <option value="usage7d_calls">7天调用/切号 ↓</option>
                <option value="name">账号名</option>
                <option value="status">状态分组</option>
                <option value="used">额度已用 ↓</option>
                <option value="remaining">剩余额度 ↑</option>
                <option value="turns24h">24h 轮次 ↓</option>
                <option value="last_ok">最近正常 ↓</option>
              </select>
            </label>
            <label className="flex items-center gap-1.5 text-[11px] text-slate-400">
              <ListFilter className="h-3.5 w-3.5" /> 额度筛选
              <select
                value={quotaFilter}
                onChange={(e) => setQuotaFilter(e.target.value)}
                className="rounded-lg border border-slate-700 bg-[#090d16] px-2 py-1 text-[11px] text-slate-100 focus:border-cyan-500 focus:outline-none"
              >
                <option value="all">全部</option>
                <option value="used7d">近7天我已使用</option>
                <option value="unused7d">近7天闲置未用</option>
                <option value="manual">手动额度</option>
                <option value="derived">状态统计</option>
                <option value="low">剩余 ≤ 10</option>
                <option value="abnormal">异常状态</option>
              </select>
            </label>
            {refreshing && <span className="text-[11px] text-cyan-400">后台刷新中...</span>}
          </div>
          {activePool === 'antigravity' && (
            <div className="flex flex-wrap items-center gap-1.5 w-full pt-1.5 border-t border-slate-800/70">
              <span className="text-[10px] text-slate-400 mr-1">业务分组:</span>
              <button
                type="button"
                onClick={() => setAgyGroupFilter('all')}
                className={`rounded-md border px-2 py-0.5 text-[10px] font-medium transition ${
                  agyGroupFilter === 'all'
                    ? 'border-cyan-500/55 bg-cyan-500/15 text-cyan-200'
                    : 'border-slate-800 bg-[#090d16] text-slate-400 hover:text-slate-200'
                }`}
              >
                全部 ({(detail?.accounts || []).length})
              </button>
              {(detail?.extra?.custom_groups || []).map((g) => (
                <span
                  key={g.name}
                  className={`inline-flex items-center overflow-hidden rounded-md border text-[10px] font-medium transition ${
                    agyGroupFilter === g.name
                      ? 'border-indigo-500/60 bg-indigo-500/20 text-indigo-200'
                      : 'border-slate-800 bg-[#090d16] text-slate-400 hover:border-slate-700 hover:text-slate-200'
                  }`}
                >
                  <button
                    type="button"
                    onClick={() => setAgyGroupFilter(g.name)}
                    className="px-2 py-0.5 text-left"
                    title={`筛选分组「${g.name}」`}
                  >
                    {g.name} ({g.count ?? 0})
                  </button>
                  <button
                    type="button"
                    disabled={agyBusyKey !== ''}
                    onClick={(e) => { e.stopPropagation(); renameAgyGroupPrompt(g); }}
                    className="border-l border-slate-800/80 px-1 py-0.5 text-slate-500 hover:bg-slate-800 hover:text-amber-300 disabled:opacity-40"
                    title={`重命名分组「${g.name}」`}
                  >
                    <Edit3 className="h-2.5 w-2.5" />
                  </button>
                  <button
                    type="button"
                    disabled={agyBusyKey !== ''}
                    onClick={(e) => { e.stopPropagation(); deleteAgyGroup(g); }}
                    className="border-l border-slate-800/80 px-1 py-0.5 text-slate-500 hover:bg-rose-500/20 hover:text-rose-300 disabled:opacity-40"
                    title={`删除分组「${g.name}」`}
                  >
                    <X className="h-2.5 w-2.5" />
                  </button>
                </span>
              ))}
              <button
                type="button"
                onClick={() => setAgyGroupFilter('__ungrouped__')}
                className={`rounded-md border px-2 py-0.5 text-[10px] font-medium transition ${
                  agyGroupFilter === '__ungrouped__'
                    ? 'border-slate-500/55 bg-slate-700/30 text-slate-200'
                    : 'border-slate-800 bg-[#090d16] text-slate-500 hover:text-slate-300'
                }`}
              >
                未分组 ({(detail?.accounts || []).filter((x) => !x.custom_group).length})
              </button>
              <button
                type="button"
                onClick={() => createAgyGroupPrompt()}
                className="rounded-md border border-dashed border-cyan-500/40 px-2 py-0.5 text-[10px] text-cyan-300 hover:bg-cyan-500/10"
              >
                + 新建分组
              </button>
              <span className="ml-auto text-[10px] text-slate-500">
                支持行内下拉直接设组，或勾选左侧多选框（Shift 连选）批量分组/并发刷新
              </span>
            </div>
          )}
          {activePool === 'social-mobile' && (
            <div className="flex flex-wrap items-center gap-1.5 w-full pt-1 border-t border-slate-800/70">
              <span className="text-[10px] text-slate-400 mr-1">社媒平台与状态:</span>
              {[
                ['all', '全部'],
                ['hot_warm', '运行/冻结中'],
                ['tiktok', 'TikTok'],
                ['instagram', 'Instagram'],
                ['facebook', 'Facebook'],
                ['x', 'X (Twitter)'],
                ['xiaohongshu', '小红书'],
                ['douyin', '抖音'],
                ['youtube', 'YouTube'],
                ['reddit', 'Reddit'],
                ['multi', '通用多App'],
              ].map(([fid, flbl]) => (
                <button
                  key={fid}
                  type="button"
                  onClick={() => setSocialPlatformFilter(fid)}
                  className={`rounded-md border px-2 py-0.5 text-[10px] font-medium transition ${socialPlatformFilter === fid ? 'border-emerald-500/55 bg-emerald-500/15 text-emerald-200' : 'border-slate-800 bg-[#090d16] text-slate-400 hover:text-slate-200'}`}
                >
                  {flbl}
                </button>
              ))}
            </div>
          )}
          {activePool === 'google-media' && (
            <div className="flex flex-wrap items-center gap-1.5 w-full pt-1 border-t border-slate-800/70">
              <span className="text-[10px] text-slate-400 mr-1">多模态能力筛选:</span>
              {[
                ['all', '全部账号'],
                ['colab_live', 'Colab 已登录'],
                ['colab_needs_login', 'Colab 待单独登录'],
                ['kaggle_claimed', 'Kaggle 已登录'],
                ['kaggle_needs_login', 'Kaggle 待单独登录'],
                ['kaggle_banned', 'Kaggle 已封禁'],
                ['video_live', '视频/图像 Flow 直通'],
                ['audio_pro', '音频 Lyria (Pro/Ultra)'],
              ].map(([fid, flbl]) => (
                <button
                  key={fid}
                  type="button"
                  onClick={() => setMediaDomainFilter(fid)}
                  className={`rounded-md border px-2 py-0.5 text-[10px] font-medium transition ${
                    mediaDomainFilter === fid
                      ? 'border-fuchsia-500/55 bg-fuchsia-500/15 text-fuchsia-200'
                      : 'border-slate-800 bg-[#090d16] text-slate-400 hover:text-slate-200'
                  }`}
                >
                  {flbl}
                </button>
              ))}
            </div>
          )}
        </div>

        {activePool === 'antigravity' && agyQuotaProgress && (
          <div className="rounded-lg border border-emerald-500/35 bg-emerald-950/25 px-3 py-2 text-xs text-emerald-200 space-y-1.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <RefreshCw className="h-3.5 w-3.5 animate-spin text-emerald-300" />
                <span>
                  正在并发刷新账号额度（<strong className="text-emerald-100">{agyQuotaProgress.concurrency ?? 12} 并发</strong>）：
                  <strong className="ml-1 tabular-nums">{agyQuotaProgress.completed ?? 0} / {agyQuotaProgress.total || '?'}</strong>
                  <span className="ml-2 text-emerald-300/90">实时有效 {agyQuotaProgress.ok_count ?? 0}</span>
                  {(agyQuotaProgress.failed ?? 0) + (agyQuotaProgress.skipped ?? 0) > 0 && (
                    <span className="ml-2 text-amber-300/90">异常/跳过 {(agyQuotaProgress.failed ?? 0) + (agyQuotaProgress.skipped ?? 0)}</span>
                  )}
                  {agyQuotaProgress.last_account && (
                    <span className="ml-2 text-slate-400">最新: {agyQuotaProgress.last_account}</span>
                  )}
                </span>
              </div>
              <div className="flex items-center gap-2">
                <span className="tabular-nums text-[11px] text-slate-400">{Number(agyQuotaProgress.elapsed_sec || 0).toFixed(1)}s</span>
                <button
                  type="button"
                  onClick={cancelAgyQuotaRefresh}
                  className="rounded border border-rose-500/40 bg-rose-950/40 px-2 py-0.5 text-[10px] text-rose-200 hover:bg-rose-500/20"
                  title="立即中止本次刷新并恢复界面状态"
                >
                  取消
                </button>
              </div>
            </div>
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
              <div
                className="h-full bg-emerald-400 transition-all duration-300"
                style={{
                  width: `${agyQuotaProgress.total > 0 ? Math.min(100, Math.round(((agyQuotaProgress.completed || 0) / agyQuotaProgress.total) * 100)) : 8}%`,
                }}
              />
            </div>
          </div>
        )}
        {selectedAccounts.size > 0 && (
          <div className="sticky top-2 z-30 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-cyan-500/45 bg-[#0b1526]/95 px-3 py-2 text-xs text-cyan-200 shadow-xl shadow-black/50 backdrop-blur-md">
            <div className="flex items-center gap-2">
              <Check className="h-4 w-4" /> 已选择 <span className="font-semibold tabular-nums">{selectedAccounts.size}</span> 个账号
              <button
                type="button"
                onClick={toggleSelectAllVisible}
                className="ml-1 rounded border border-cyan-500/35 px-1.5 py-0.5 text-[10px] text-cyan-300 hover:bg-cyan-500/15"
              >
                {allVisibleSelected ? '取消全选可见' : `全选当前可见 (${selectableAccounts.length})`}
              </button>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {activePool === 'antigravity' && (
                <>
                  <select
                    value={agyBulkGroupTarget}
                    onChange={(e) => {
                      const val = e.target.value;
                      if (val === '__NEW__') {
                        setAgyBulkGroupTarget('');
                        createAgyGroupPrompt(Array.from(selectedAccounts));
                        return;
                      }
                      setAgyBulkGroupTarget(val);
                    }}
                    className="rounded-lg border border-slate-700 bg-[#090d16] px-2 py-1 text-[11px] text-slate-100"
                  >
                    <option value="">移入业务分组...</option>
                    <option value="__CLEAR__">（清除分组 / 设为未分组）</option>
                    {(detail?.extra?.custom_groups || []).map((g) => (
                      <option key={g.name} value={g.name}>{g.name} ({g.count ?? 0})</option>
                    ))}
                    <option value="__NEW__">+ 新建分组并移入...</option>
                  </select>
                  <ActionBtn
                    variant="primary"
                    disabled={!agyBulkGroupTarget}
                    loading={agyBusyKey === 'assign_grp'}
                    onClick={() => assignAgyGroup(Array.from(selectedAccounts), agyBulkGroupTarget === '__CLEAR__' ? '' : agyBulkGroupTarget)}
                  >
                    应用分组
                  </ActionBtn>
                  <ActionBtn
                    variant="success"
                    loading={agyQuotaBusy === '__batch__'}
                    disabled={agyQuotaBusy !== ''}
                    onClick={() => refreshAntigravityQuotas('', Array.from(selectedAccounts))}
                  >
                    <RefreshCw className="h-3.5 w-3.5" /> 并发刷新所选额度
                  </ActionBtn>
                  <ActionBtn
                    variant="success"
                    loading={agyBusyKey === 'wake:__batch__'}
                    onClick={() => triggerAgyWakeup(Array.from(selectedAccounts))}
                  >
                    <Clock className="h-3.5 w-3.5" /> 批量唤醒 5h
                  </ActionBtn>
                </>
              )}
              <ActionBtn variant="danger" onClick={() => setBulkDeleteOpen(true)}>
                <Trash2 className="h-3.5 w-3.5" /> {activePool === 'antigravity' ? '批量移入回收站' : '批量删除'}
              </ActionBtn>
              <ActionBtn onClick={() => setSelectedAccounts(new Set())}>取消选择</ActionBtn>
            </div>
          </div>
        )}
        {testChatResult && (
          <div className={`rounded-lg border px-3 py-2 text-xs ${testChatResult.ok ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-200' : 'border-rose-500/30 bg-rose-500/10 text-rose-200'}`}>
            <div className="font-semibold">
              测试会话 · {testChatResult.account} · {testChatResult.ok ? 'OK（已确认可回复）' : `失败（${testChatResult.state || 'error'}）`}
            </div>
            {testChatResult.response && <div className="mt-1 break-all">回复：{testChatResult.response}</div>}
            {testChatResult.detail && <div className="mt-0.5 opacity-80">{testChatResult.detail}</div>}
          </div>
        )}

        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 bg-[#0b101b] text-slate-400">
              <tr>
                <th className="w-10 px-3 py-2.5 font-medium">
                  <button
                    type="button"
                    onClick={toggleSelectAllVisible}
                    disabled={selectableAccounts.length === 0}
                    title={allVisibleSelected ? '取消全选当前可见账号' : '全选当前可见账号'}
                    className="inline-flex h-4 w-4 items-center justify-center rounded border border-slate-600 bg-slate-800 text-cyan-300 disabled:opacity-40"
                  >
                    {allVisibleSelected ? <Check className="h-3 w-3" /> : (someVisibleSelected ? <span className="h-1 w-1 rounded-full bg-cyan-400" /> : null)}
                  </button>
                </th>
                <th className="px-4 py-2.5 font-medium">账号</th>
                <th className="px-4 py-2.5 font-medium">状态 / 冷却</th>
                <th className="px-4 py-2.5 font-medium">规格 / 模型</th>
                <th className="px-4 py-2.5 font-medium">额度 / 用量</th>
                <th className="px-3.5 py-2.5 font-medium whitespace-nowrap">
                  <button
                    type="button"
                    onClick={() => setAccountSort((prev) => (prev === 'usage7d_pct' ? 'usage7d_time' : 'usage7d_pct'))}
                    className="inline-flex items-center gap-1 hover:text-cyan-300 transition"
                    title="点击切换按 7天耗额比例 ↓ / 7天使用时长 ↓ 排序（仅统计最近7天）"
                  >
                    <span>7天我的使用</span>
                    <ArrowUpDown className={`h-3 w-3 ${accountSort === 'usage7d_pct' || accountSort === 'usage7d_time' ? 'text-cyan-400' : 'text-slate-600'}`} />
                  </button>
                </th>
                <th className="px-4 py-2.5 font-medium">详情 / 备注</th>
                <th className="px-4 py-2.5 text-right font-medium">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60">
              {accounts.map((a, rowIdx) => (
                <tr key={a.name} className={`hover:bg-slate-800/30 ${selectedAccounts.has(a.name) ? 'bg-cyan-500/5' : ''}`}>
                  <td className="px-3 py-2.5 align-top">
                    {a.mode === 'system' ? (
                      <span className="inline-block h-4 w-4" title="系统账号不可删除" />
                    ) : (
                      <button
                        type="button"
                        onClick={(e) => toggleAccountSelected(a.name, rowIdx, e.shiftKey)}
                        title={selectedAccounts.has(a.name) ? '取消选择（支持 Shift 连选）' : '选择账号（支持 Shift 连选）'}
                        className={`inline-flex h-4 w-4 items-center justify-center rounded border ${
                          selectedAccounts.has(a.name)
                            ? 'border-cyan-500 bg-cyan-500/20 text-cyan-200'
                            : 'border-slate-500 bg-slate-800 text-transparent hover:border-cyan-400'
                        }`}
                      >
                        {selectedAccounts.has(a.name) ? <Check className="h-3 w-3" /> : <Square className="h-2.5 w-2.5" />}
                      </button>
                    )}
                  </td>
                  <td className="px-4 py-2.5">
                    <div className="flex flex-wrap items-center gap-1.5 font-medium text-slate-100">
                      {a.name}
                      <StatusBadge
                        status={a.provider_banned ? 'provider_banned' : (a.group || 'valid')}
                        label={a.provider_banned ? '被服务商禁止' : ({ valid: '有效', limited: '受限', invalid: '无效', disabled: '禁用' }[a.group || 'valid'])}
                      />
                      {isRowActiveOnHost(a, 'server') && (
                        <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.2 text-[10px] font-medium text-emerald-200">
                          🖥️ 服务器当前
                        </span>
                      )}
                      {isRowActiveOnHost(a, 'client') && (
                        <span className="rounded border border-cyan-500/40 bg-cyan-500/15 px-1.5 py-0.2 text-[10px] font-medium text-cyan-200">
                          💻 本机当前
                        </span>
                      )}
                      {localBridges?.dsh?.thinkbook_reachable && isRowActiveOnHost(a, 'thinkbook_dsh') && (
                        <span className="rounded border border-indigo-500/40 bg-indigo-500/15 px-1.5 py-0.2 text-[10px] font-medium text-indigo-200">
                          🛰️ ThinkBook当前
                        </span>
                      )}
                      {a.active && !isRowActiveOnHost(a, 'server') && <span className="rounded bg-cyan-500/20 px-1.5 py-0.2 text-[10px] text-cyan-300">ACTIVE</span>}
                      {a.preferred && <span className="rounded bg-indigo-500/20 px-1.5 py-0.2 text-[10px] text-indigo-300">PREFER</span>}
                      {a.proxy_port && (
                        <span className="rounded bg-slate-800 px-1.5 py-0.2 font-mono text-[10px] text-cyan-300" title={a.proxy_node || ''}>
                          :{a.proxy_port}{a.proxy_node ? ` · ${a.proxy_node.split('|')[0].trim()}` : ''}
                        </span>
                      )}
                      {a.sso_anchor && (() => {
                        const lv = a.sso_anchor.seal_level || 'unsealed';
                        const cls = lv === 'sealed'
                          ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200'
                          : lv === 'staged'
                            ? 'border-amber-500/45 bg-amber-500/15 text-amber-200'
                            : 'border-slate-700 bg-slate-900 text-slate-400';
                        const icon = lv === 'sealed' ? '🔒' : lv === 'staged' ? '🟡' : '⚪';
                        const tip = (a.sso_anchor.seal_reasons || []).join(' · ') || a.sso_anchor.seal_label;
                        return (
                          <span className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.2 text-[10px] ${cls}`} title={tip}>
                            {icon} Gmail{a.sso_anchor.seal_label || (lv === 'sealed' ? '已永久固化' : lv === 'staged' ? '待固化' : '未固化')}
                            {a.sso_anchor.remaining_days > 0 ? ` · ${a.sso_anchor.remaining_days}天` : ''}
                          </span>
                        );
                      })()}
                      {a.app_auth && (
                        <span
                          className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.2 text-[10px] ${
                            a.app_auth.locked
                              ? 'border-cyan-500/45 bg-cyan-500/15 text-cyan-200'
                              : 'border-amber-500/40 bg-amber-500/10 text-amber-200'
                          }`}
                          title={a.app_auth.locked ? '目标站内凭证/Token 已真实落盘锁存' : '只有 Google 账号并不足以直接对话，需走一次 Google OAuth 完成目标站会话锁存'}
                        >
                          {a.app_auth.label}
                        </span>
                      )}
                      {a.desktop_exclusive && (
                        <span className="inline-flex items-center gap-1 rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.2 text-[10px] text-amber-200">
                          <Lock className="h-2.5 w-2.5" /> 桌面独占 ({a.desktop_host || '外部主机'}) · 已停共享
                        </span>
                      )}
                      {a.wb_slot && <span className="rounded bg-slate-800 px-1.5 py-0.2 font-mono text-[10px] text-slate-400">{a.wb_slot}</span>}
                      {activePool === 'antigravity' ? (
                        <select
                          value={a.custom_group || ''}
                          disabled={agyRowGroupBusy === a.name}
                          onChange={(e) => {
                            const val = e.target.value;
                            if (val === '__NEW__') {
                              createAgyGroupPrompt([a.name]);
                              return;
                            }
                            assignAgyGroup([a.name], val, { keepSelection: true, singleRowAcct: a.name });
                          }}
                          title="点击直接设置或切换该账号所属业务分组"
                          className={`rounded border px-1.5 py-0.2 text-[10px] focus:border-cyan-500 focus:outline-none ${
                            a.custom_group
                              ? 'border-indigo-500/45 bg-indigo-500/15 text-indigo-200'
                              : 'border-slate-700/80 bg-[#090d16] text-slate-400 hover:text-slate-200'
                          }`}
                        >
                          <option value="">未分组</option>
                          {(detail?.extra?.custom_groups || []).map((g) => (
                            <option key={g.name} value={g.name}>{g.name}</option>
                          ))}
                          {a.custom_group && !(detail?.extra?.custom_groups || []).some((g) => g.name === a.custom_group) && (
                            <option value={a.custom_group}>{a.custom_group}</option>
                          )}
                          <option value="__NEW__">+ 新建分组...</option>
                        </select>
                      ) : (
                        a.custom_group && (
                          <span className="rounded border border-indigo-500/35 bg-indigo-500/15 px-1.5 py-0.2 text-[10px] text-indigo-200" title="业务分组">
                            {a.custom_group}
                          </span>
                        )
                      )}
                      {a.has_token === false && <span className="rounded bg-rose-500/20 px-1.5 py-0.2 text-[10px] text-rose-300">无 Token</span>}
                    </div>
                    <div className="text-[11px] text-slate-400">{a.email}</div>
                    {activePool === 'google-media' && a.media_locks && (
                      <div className="mt-1 flex flex-wrap items-center gap-1">
                        {[
                          {
                            k: 'flow',
                            lbl: a.media_locks.flow_locked ? '视频/图 已锁' : (a.media_locks.gmail_sid ? '视频/图 SSO待核' : '视频/图 未登'),
                            tone: a.media_locks.flow_locked ? 'ok' : (a.media_locks.gmail_sid ? 'ready' : 'off'),
                          },
                          {
                            k: 'audio',
                            lbl: a.media_locks.audio_locked
                              ? `音频 ${a.plan === 'Ultra 20x' ? 'Lyria4' : (['Pro', 'Pro (18m Pending)', 'Plus'].includes(a.plan || '') ? 'Lyria3.5' : 'Lyria试用')} 已锁`
                              : (['Ultra 20x', 'Pro', 'Pro (18m Pending)', 'Plus'].includes(a.plan || '') ? '音频 付费池待核' : '音频 基础'),
                            tone: a.media_locks.audio_locked ? 'ok' : (['Ultra 20x', 'Pro', 'Plus'].includes(a.plan || '') ? 'ready' : 'off'),
                          },
                          {
                            k: 'colab',
                            lbl: a.media_locks.colab_locked ? 'Colab: 已单独登录' : (a.media_locks.gmail_sid ? 'Colab: 待单独进站确认' : 'Colab: 未登录'),
                            tone: a.media_locks.colab_locked ? 'ok' : (a.media_locks.gmail_sid ? 'warn' : 'off'),
                          },
                          {
                            k: 'kaggle',
                            lbl: a.media_locks.kaggle_banned
                              ? `Kaggle: ${a.media_locks.kaggle_username ? `@${a.media_locks.kaggle_username} ` : ''}已封禁`
                              : (a.media_locks.kaggle_locked || a.media_locks.kaggle_phone_verified)
                                ? `Kaggle: ${a.media_locks.kaggle_username ? `@${a.media_locks.kaggle_username} ` : ''}已登录`
                                : 'Kaggle: 待单独登录',
                            tone: a.media_locks.kaggle_banned ? 'err' : ((a.media_locks.kaggle_locked || a.media_locks.kaggle_phone_verified) ? 'ok' : 'ready'),
                          },
                        ].map((b) => {
                          const cls =
                            b.tone === 'err'
                              ? 'border-rose-500/45 bg-rose-500/15 text-rose-200'
                              : b.tone === 'ok'
                                ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200'
                                : b.tone === 'warn'
                                  ? 'border-amber-500/45 bg-amber-500/15 text-amber-200'
                                  : b.tone === 'ready'
                                    ? 'border-sky-500/35 bg-sky-500/10 text-sky-200'
                                    : 'border-slate-800 bg-slate-900 text-slate-500';
                          return (
                            <span key={b.k} className={`rounded border px-1.5 py-0.2 text-[10px] font-medium ${cls}`}>
                              {b.lbl}
                            </span>
                          );
                        })}
                      </div>
                    )}
                    {activePool === 'social-mobile' && (
                      <div className="mt-1 flex flex-wrap items-center gap-1">
                        <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.2 text-[10px] font-medium text-emerald-200">
                          {a.platform_label || a.platform}
                        </span>
                        {a.handle && (
                          <span className="rounded border border-cyan-500/35 bg-cyan-500/10 px-1.5 py-0.2 font-mono text-[10px] text-cyan-200">
                            {a.handle.startsWith('@') ? a.handle : `@${a.handle}`}
                          </span>
                        )}
                        {a.phone && (
                          <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.2 font-mono text-[10px] text-slate-300">
                            📱 {a.phone}
                          </span>
                        )}
                      </div>
                    )}
                    {a.username && a.username !== a.email && (
                      <div className="text-[10px] text-slate-500">登录名: {a.username}</div>
                    )}
                    {localPopupJob && (!localPopupJob.pool || localPopupJob.pool === activePool) && localPopupJob.targetAccount === a.name && (
                      <div className={`mt-1 rounded border px-2 py-1 text-[10px] ${
                        localPopupJob.status === 'failed'
                          ? 'border-amber-500/40 bg-amber-500/10 text-amber-200'
                          : 'border-cyan-500/40 bg-cyan-500/10 text-cyan-200'
                      }`}>
                        <span className="font-semibold">
                          {localPopupJob.status === 'failed'
                            ? '⚠️ 本机采集未过检'
                            : localPopupJob.status === 'importing'
                              ? '⏳ 写入并探活中...'
                              : `🌐 本机 Chrome 待采集 (${localPopupJob.cookies_count || 0} cookies)`}
                        </span>
                        {localPopupJob.error && <div className="mt-0.5 text-rose-300">{localPopupJob.error}</div>}
                      </div>
                    )}
                    {a.bound_channels && a.bound_channels.length > 0 && (
                      <div className="mt-1 flex flex-wrap gap-1">
                        {a.bound_channels.map((ch) => {
                          const det = (a.bound_channel_details || []).find((d) => d.channel === ch);
                          const cmeta = classifyChannelClient(ch, det || null);
                          const tip = [
                            cmeta.label,
                            det?.room_title ? `群: ${det.room_title}` : '',
                            det?.conv_url || '',
                          ].filter(Boolean).join(' · ');
                          return (
                            <span
                              key={ch}
                              title={tip}
                              className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.2 text-[10px] ${cmeta.badgeCls}`}
                            >
                              <span className="opacity-80">{cmeta.short}</span>
                              <span className="font-mono font-medium">{ch}</span>
                            </span>
                          );
                        })}
                      </div>
                    )}
                  </td>
                  <td className="px-4 py-2.5">
                    <StatusBadge
                      status={a.status}
                      label={a.desktop_exclusive ? '桌面独占 · 停共享' : undefined}
                    />
                    {activePool === 'social-mobile' && (
                      <div className="mt-1 flex flex-wrap gap-1">
                        <span className={`rounded border px-1.5 py-0.2 text-[10px] font-medium ${
                          a.container_state === 'running'
                            ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200'
                            : a.container_state === 'paused'
                              ? 'border-cyan-500/45 bg-cyan-500/15 text-cyan-200'
                              : 'border-slate-700 bg-slate-900 text-slate-400'
                        }`}>
                          {a.container_state === 'running'
                            ? `🟢 热态 ${a.anon_mb || a.memory_mb || 0}MB`
                            : a.container_state === 'paused'
                              ? `❄️ 冻结 0%CPU (${a.anon_mb || a.memory_mb || 0}MB)`
                              : '⚫ 冷态 0MB'}
                        </span>
                        <span className={`rounded border px-1.5 py-0.2 text-[10px] ${a.sealed ? 'border-indigo-500/45 bg-indigo-500/15 text-indigo-200' : 'border-slate-800 bg-slate-900 text-slate-500'}`}>
                          {a.sealed ? `🔒 快照 ${a.snapshot_mb || 0}MB` : '未固化快照'}
                        </span>
                        {a.gmail_injected ? (
                          <span className="rounded border border-emerald-500/45 bg-emerald-500/15 px-1.5 py-0.2 text-[10px] text-emerald-200" title="已将 Master Vault 固化 Gmail Cookie 注入此手机 Chrome">
                            ✅ Gmail已注入{a.gmail_cookie_count ? ` (${a.gmail_cookie_count})` : ''}
                          </span>
                        ) : a.gmail_pending_inject ? (
                          <span className="rounded border border-cyan-500/45 bg-cyan-500/15 px-1.5 py-0.2 text-[10px] text-cyan-200" title="首次启动手机时将自动把固化 Gmail Cookie 注入手机 Chrome">
                            ⏳ 待启动注入Gmail
                          </span>
                        ) : null}
                      </div>
                    )}
                    {a.cooldown_sec > 0 && <div className="mt-1 text-[11px] text-amber-300 tabular-nums">剩 {fmtSec(a.cooldown_sec)}</div>}
                    {a.last_ok && <div className="mt-1 text-[10px] text-slate-500">正常: {fmtTs(a.last_ok)}</div>}
                    {a.last_error_ts && a.status !== 'ok' && <div className="text-[10px] text-rose-400/80">异常: {fmtTs(a.last_error_ts)}</div>}
                    {a.model_cooldowns && Object.keys(a.model_cooldowns).length > 0 && (
                      <div className="mt-1 text-[11px] text-amber-300">
                        {Object.entries(a.model_cooldowns).map(([m, info]) => `${m}:${fmtSec(info.cooldown_sec)}`).join(' · ')}
                      </div>
                    )}
                  </td>
                  <td className="px-4 py-2.5 text-[11px] text-slate-300">
                    <div className="flex flex-wrap items-center gap-1">
                      {a.plan ? (
                        <span className={`inline-block rounded px-1.5 py-0.5 text-[10px] font-medium ${
                          String(a.plan).toLowerCase().includes('ultra')
                            ? 'bg-amber-500/20 text-amber-200 border border-amber-400/45'
                            : String(a.plan).toLowerCase().includes('restricted')
                              ? 'bg-rose-500/15 text-rose-300 border border-rose-500/35'
                              : String(a.plan).toLowerCase().includes('trial')
                                ? 'bg-amber-500/15 text-amber-300 border border-amber-500/30'
                                : String(a.plan).toLowerCase().includes('pro')
                                  ? 'bg-purple-500/15 text-purple-300 border border-purple-500/30'
                                  : String(a.plan).toLowerCase().includes('plus')
                                    ? 'bg-cyan-500/15 text-cyan-200 border border-cyan-500/30'
                                    : 'bg-slate-800 text-slate-300'
                        }`}>
                          {a.plan}
                        </span>
                      ) : (a.model || '-')}
                      {a.storage && a.storage !== '-' && (
                        <span className="rounded border border-slate-700/80 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-300">
                          {a.storage}
                        </span>
                      )}
                    </div>
                    {activePool === 'google-media' && Array.isArray(a.media_domains) && a.media_domains.length > 0 ? (
                      <div className="mt-1.5 space-y-1 min-w-[205px]">
                        {a.media_domains.slice(0, 5).map((d) => {
                          const dTone = d.status === 'locked'
                            ? 'border-emerald-500/35 bg-emerald-500/10 text-emerald-200'
                            : d.status === 'partial'
                              ? 'border-amber-500/35 bg-amber-500/10 text-amber-200'
                              : d.status === 'disabled'
                                ? 'border-rose-500/30 bg-rose-500/5 text-rose-300/80'
                                : 'border-slate-800 bg-[#0b101d] text-slate-300';
                          return (
                            <div key={d.key} className={`flex items-center justify-between gap-2 rounded border px-1.5 py-0.5 text-[10px] ${dTone}`}>
                              <span className="font-semibold shrink-0">{d.label}</span>
                              <span className="truncate font-mono opacity-90" title={(d.models || []).join(' · ')}>
                                {d.models && d.models.length > 0 ? d.models.join(' · ') : '不可用'}
                              </span>
                            </div>
                          );
                        })}
                      </div>
                    ) : (
                      a.plan && a.model && a.plan !== a.model && <div className="mt-0.5 text-slate-400">{a.model}</div>
                    )}
                    {activePool === 'workbuddy' && a.wb_access_label && (
                      <div className="mt-1 space-y-0.5" title={a.wb_access_hint || ''}>
                        <span className={`inline-block rounded border px-1.5 py-0.5 text-[10px] font-medium ${
                          a.wb_access_scope === 'pro_all'
                            ? 'border-purple-500/40 bg-purple-500/15 text-purple-200'
                            : a.wb_access_scope === 'free_and_credits'
                              ? 'border-sky-500/40 bg-sky-500/15 text-sky-200'
                              : a.wb_access_scope === 'free_0cr_only'
                                ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200'
                                : a.wb_access_scope === 'disabled_or_restricted'
                                  ? 'border-rose-500/35 bg-rose-500/10 text-rose-300'
                                  : 'border-slate-700 bg-slate-800/80 text-slate-300'
                        }`}>
                          {a.wb_access_label}
                        </span>
                        {(a.wb_access_scope === 'free_and_credits' || a.wb_access_scope === 'free_0cr_only') && (
                          <div className="text-[10px] text-slate-500">
                            {a.wb_access_scope === 'free_0cr_only' ? '缺积分(14018) · 16个Pro(11158)' : '16个Pro专属模型不可用(11158)'}
                          </div>
                        )}
                      </div>
                    )}
                    {a.free_token && (
                      <div className="mt-1 flex flex-wrap gap-1">
                        {a.free_token.api_key_masked && (
                          <span className="rounded border border-emerald-500/35 bg-emerald-500/12 px-1.5 py-0.5 font-mono text-[10px] text-emerald-200">
                            Key: {a.free_token.api_key_masked}
                          </span>
                        )}
                        {a.free_token.has_jwt && (
                          <span className="rounded border border-cyan-500/35 bg-cyan-500/12 px-1.5 py-0.5 text-[10px] text-cyan-200">
                            JWT 已固化
                          </span>
                        )}
                        {!a.free_token.api_key_masked && !a.free_token.has_jwt && a.free_token.session_ok && (
                          <span className="rounded border border-violet-500/35 bg-violet-500/12 px-1.5 py-0.5 text-[10px] text-violet-200">
                            Web 会话已固化
                          </span>
                        )}
                        {a.free_token.weaned_google_cookies && (
                          <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
                            Google 已断奶
                          </span>
                        )}
                      </div>
                    )}
                    {activePool === 'social-mobile' && (
                      <div className="mt-1 space-y-0.5 text-[10px] text-slate-400">
                        {a.device_serial && <div className="font-mono text-slate-300">SN: {a.device_serial}</div>}
                        <div>ADB :{a.adb_port || '-'} · 增量盘 {a.upper_mb ?? 0}MB</div>
                        {a.exit_ip && <div className="font-mono text-emerald-300">出口 IP: {a.exit_ip}</div>}
                      </div>
                    )}
                    {a.has_key_masked && <div className="font-mono text-slate-500">{a.has_key_masked}</div>}
                    {a.available_models_count > 0 && <div className="text-slate-500">{a.available_models_count} 个模型</div>}
                  </td>
                  <td className="px-4 py-2.5 text-[11px] tabular-nums">
                    {(() => {
                      const q = a.quota || {};
                      const cr = a.credits;
                      const isFreePoolCredits = !q.manual && (q.source === 'free-pool-credits' || q.source === 'free-pool-tier');
                      const isCursorCockpit = !q.manual && q.source === 'cursor-cockpit';
                      const isChatgptWham = !q.manual && (q.source === 'chatgpt-wham' || Boolean(q.chatgpt_wham));
                      const isClaudeRelay = !q.manual && q.source === 'claude-relay';
                      const isWbCredits = !q.manual && !isFreePoolCredits && !isCursorCockpit && !isChatgptWham && !isClaudeRelay && (q.source === 'workbuddy-billing' || Boolean(cr && cr.total !== undefined));
                      const gw = a.gateway_stats;
                      const has = q.has_usage_data || isFreePoolCredits || isCursorCockpit || isChatgptWham || isClaudeRelay || (q.turns_24h || 0) > 0 || (q.turns_7d || 0) > 0 || (q.quota_hits_24h || 0) > 0 || (q.quota_hits_7d || 0) > 0 || Boolean(cr?.history_7d) || gw;
                      const pct = q.percent_used !== null && q.percent_used !== undefined
                        ? Number(q.percent_used)
                        : (q.used !== null && q.used !== undefined && q.total ? (Number(q.used) / Number(q.total)) * 100 : null);
                      const pctNum = Number.isFinite(pct) ? Math.max(0, Math.min(100, pct)) : null;
                      return (
                        <div className="space-y-1 text-slate-300">
                          {q.manual && (
                            <div className="rounded-lg border border-indigo-500/25 bg-indigo-500/5 p-2">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="rounded bg-indigo-500/20 px-1.5 py-0.2 text-[10px] text-indigo-300">
                                  {q.label || q.period || 'manual'}
                                </span>
                                {q.tier && <span className="rounded bg-slate-800 px-1.5 py-0.2 text-[10px] text-slate-300">{q.tier}</span>}
                                <span className="text-[10px] text-slate-500">来源: 手动额度</span>
                              </div>
                              <div className="mt-1 flex items-center justify-between gap-2">
                                <span className="font-medium text-slate-100">已用 {fmtQuotaNum(q.used)} / 总 {fmtQuotaNum(q.total)}</span>
                                <span className={pctNum !== null && pctNum >= 90 ? 'text-rose-300' : 'text-cyan-300'}>
                                  剩余 {fmtQuotaNum(q.remaining)}{pctNum !== null ? ` · ${pctNum.toFixed(0)}%` : ''}
                                </span>
                              </div>
                              {pctNum !== null && (
                                <div className="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                                  <div
                                    className={`h-full transition-all ${pctNum >= 90 ? 'bg-rose-500' : pctNum >= 70 ? 'bg-amber-500' : 'bg-emerald-500'}`}
                                    style={{ width: `${pctNum}%` }}
                                  />
                                </div>
                              )}
                              {q.reset_at && <div className="mt-1 text-[10px] text-slate-500">重置: {fmtTs(q.reset_at)}</div>}
                            </div>
                          )}
                          {isWbCredits && (() => {
                            const crObj = cr || {};
                            const remVal = crObj.remaining ?? q.remaining;
                            const totVal = crObj.total ?? q.total;
                            const usedVal = crObj.used ?? q.used;
                            const parts = [];
                            if (Number(crObj.plan_base_total || 0) > 0) parts.push(`基础 ${fmtQuotaNum(crObj.plan_base_remaining)}/${fmtQuotaNum(crObj.plan_base_total)}`);
                            if (Number(crObj.daily_reward_count || 0) > 0) parts.push(`日活奖励 ${fmtQuotaNum(crObj.daily_reward_remaining)} (${crObj.daily_reward_count}包)`);
                            if (Number(crObj.trial_bonus_total || 0) > 0) parts.push(`体验包 ${fmtQuotaNum(crObj.trial_bonus_remaining)}/${fmtQuotaNum(crObj.trial_bonus_total)}`);
                            if (Number(crObj.paid_remaining || 0) > 0) parts.push(`付费 ${fmtQuotaNum(crObj.paid_remaining)}`);
                            return (
                              <div className="rounded-lg border border-emerald-500/25 bg-emerald-500/5 p-2 space-y-1 min-w-[215px]">
                                <div className="flex items-center justify-between gap-1.5">
                                  <div className="flex flex-wrap items-center gap-1">
                                    <span className="rounded bg-emerald-500/20 px-1.5 py-0.2 text-[10px] text-emerald-300">官方积分</span>
                                    {crObj.checkin_active && (
                                      <span className={`rounded px-1.5 py-0.2 text-[10px] ${crObj.today_checked_in ? 'bg-slate-800 text-slate-400' : 'bg-amber-500/20 text-amber-300'}`}>
                                        {crObj.today_checked_in ? '今日已签' : `可签 +${crObj.daily_credit || 0}`}
                                      </span>
                                    )}
                                  </div>
                                  <div className="flex items-center gap-1">
                                    <button
                                      type="button"
                                      title="刷新此账号官方积分"
                                      disabled={creditsBusy !== ''}
                                      onClick={() => refreshWorkbuddyCredits(a.name)}
                                      className="rounded p-0.5 text-slate-400 hover:bg-slate-800 hover:text-cyan-300 disabled:opacity-40"
                                    >
                                      <RefreshCw className={`h-3 w-3 ${creditsBusy === a.name ? 'animate-spin' : ''}`} />
                                    </button>
                                    {!a.desktop_exclusive && a.status !== 'restricted_403' && (
                                      <button
                                        type="button"
                                        title="触发此账号今日领分 / 独立端口保活"
                                        disabled={checkinBusy !== ''}
                                        onClick={() => runWorkbuddyCheckin(a.name)}
                                        className="rounded p-0.5 text-slate-400 hover:bg-slate-800 hover:text-emerald-300 disabled:opacity-40"
                                      >
                                        <Sparkles className="h-3 w-3" />
                                      </button>
                                    )}
                                  </div>
                                </div>
                                <div className="flex items-center justify-between gap-2">
                                  <span className="font-semibold text-emerald-200">
                                    剩 {fmtQuotaNum(remVal)} / {fmtQuotaNum(totVal)}
                                  </span>
                                  <span className="text-[10px] text-slate-400">
                                    已用 {fmtQuotaNum(usedVal)}{pctNum !== null ? ` (${pctNum.toFixed(1)}%)` : ''}
                                  </span>
                                </div>
                                {pctNum !== null && (
                                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                                    <div
                                      className={`h-full transition-all ${pctNum >= 90 ? 'bg-rose-500' : pctNum >= 70 ? 'bg-amber-500' : 'bg-emerald-500'}`}
                                      style={{ width: `${Math.max(0, 100 - pctNum)}%` }}
                                    />
                                  </div>
                                )}
                                {parts.length > 0 && <div className="text-[10px] text-slate-400">{parts.join(' · ')}</div>}
                                {(crObj.last_reward_at || crObj.next_reset_str) && (
                                  <div className="text-[10px] text-slate-500">
                                    {crObj.last_reward_at ? `最近领分 ${crObj.last_reward_at.slice(0, 10)}` : ''}
                                    {crObj.last_reward_at && crObj.next_reset_str ? ' · ' : ''}
                                    {crObj.next_reset_str ? `到期 ${crObj.next_reset_str.slice(0, 10)}` : ''}
                                  </div>
                                )}
                                <WbHistoryStrip
                                  compact
                                  history={crObj.history_7d}
                                  used7d={crObj.used_7d ?? 0}
                                  usedToday={crObj.used_today ?? 0}
                                  reward7d={crObj.reward_7d ?? 0}
                                  fmtNum={fmtQuotaNum}
                                />
                              </div>
                            );
                          })()}
                          {isFreePoolCredits && (() => {
                            const hasBal = q.total !== null && q.total !== undefined && q.remaining !== null && q.remaining !== undefined;
                            const remVal = Number(q.remaining || 0);
                            const totVal = Number(q.total || 0);
                            const usedPctVal = pctNum !== null ? pctNum : (totVal > 0 ? Math.max(0, Math.min(100, ((totVal - remVal) / totVal) * 100)) : null);
                            return (
                              <div className="rounded-lg border border-emerald-500/25 bg-emerald-500/5 p-2 min-w-[215px]">
                                <div className="flex flex-wrap items-center justify-between gap-1.5">
                                  <div className="flex items-center gap-1.5">
                                    <span className="rounded bg-emerald-500/20 px-1.5 py-0.2 text-[10px] text-emerald-200 font-medium">
                                      {q.tier || 'free'}
                                    </span>
                                    {q.api_key_valid === true && (
                                      <span className="rounded bg-cyan-500/20 px-1.5 py-0.2 text-[10px] text-cyan-200">Key 200 有效</span>
                                    )}
                                    {q.api_key_valid === false && (
                                      <span className="rounded bg-rose-500/20 px-1.5 py-0.2 text-[10px] text-rose-200">Key 异常</span>
                                    )}
                                  </div>
                                  {a.has_token && (
                                    <button
                                      type="button"
                                      onClick={() => refreshPoolCredits(activePool, a.name)}
                                      disabled={creditsBusy !== ''}
                                      className="inline-flex items-center gap-0.5 text-[10px] text-cyan-300 hover:text-cyan-200 disabled:opacity-40"
                                      title="实时查询该账号最新余额或 Key 状态"
                                    >
                                      <RefreshCw className={`h-2.5 w-2.5 ${creditsBusy === a.name ? 'animate-spin' : ''}`} /> 刷新
                                    </button>
                                  )}
                                </div>
                                {hasBal ? (
                                  <>
                                    <div className="mt-1 flex items-center justify-between gap-2">
                                      <span className="font-semibold text-emerald-300">
                                        剩 {fmtQuotaNum(remVal)} / {fmtQuotaNum(totVal)} {q.unit || ''}
                                      </span>
                                      <span className={usedPctVal !== null && usedPctVal >= 90 ? 'text-rose-300' : 'text-slate-300'}>
                                        已用 {fmtQuotaNum(q.used)} ({usedPctVal !== null ? `${usedPctVal.toFixed(1)}%` : '-'})
                                      </span>
                                    </div>
                                    {usedPctVal !== null && (
                                      <div className="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                                        <div
                                          className={`h-full transition-all ${usedPctVal >= 90 ? 'bg-rose-500' : usedPctVal >= 70 ? 'bg-amber-500' : 'bg-emerald-500'}`}
                                          style={{ width: `${usedPctVal}%` }}
                                        />
                                      </div>
                                    )}
                                  </>
                                ) : (
                                  <div className="mt-1 text-[11px] text-slate-200">
                                    {q.live_models_count > 0
                                      ? `在列 ${q.live_models_count} 个模型 · ${q.unit || 'RPM/RPD'}`
                                      : (q.quota_label || `${q.unit || '每日免费额度'}`)}
                                  </div>
                                )}
                                <div className="mt-1 flex flex-wrap items-center gap-x-2 text-[10px] text-slate-400">
                                  {(q.ok_calls > 0 || q.err_calls > 0) && (
                                    <span className="text-cyan-300">:8048 成功 {q.ok_calls} · 错 {q.err_calls}</span>
                                  )}
                                  {q.reset_label && <span>{q.reset_label}</span>}
                                  {q.fetched_at && <span>· {fmtTs(q.fetched_at)}</span>}
                                </div>
                                {q.error && (
                                  <div className="mt-0.5 truncate text-[10px] text-rose-300" title={q.error}>{q.error}</div>
                                )}
                              </div>
                            );
                          })()}
                          {isChatgptWham && (() => {
                            const wham = q.chatgpt_wham || {};
                            const pw = wham.primary_window;
                            const sw = wham.secondary_window;
                            const pwPct = pw && pw.used_percent !== undefined ? Math.max(0, Math.min(100, Number(pw.used_percent))) : (pctNum ?? 0);
                            const swPct = sw && sw.used_percent !== undefined ? Math.max(0, Math.min(100, Number(sw.used_percent))) : null;
                            const winLabel = (sec) => {
                              const s = Number(sec || 0);
                              if (!s) return '周期';
                              if (s <= 21600) return `${Math.round(s / 3600)}h`;
                              if (s <= 604800) return `${Math.round(s / 86400)}d`;
                              return `${Math.round(s / 86400)}d`;
                            };
                            return (
                              <div className="rounded-lg border border-cyan-500/25 bg-cyan-500/5 p-2 min-w-[215px]">
                                <div className="flex items-center justify-between gap-2 text-[10px]">
                                  <span className="rounded bg-cyan-500/20 px-1.5 py-0.2 text-cyan-200 font-medium">
                                    {wham.plan_type || q.tier || 'free'} · {winLabel(pw?.limit_window_seconds)}窗口
                                  </span>
                                  <span className={wham.limit_reached || pwPct >= 90 ? 'text-rose-300 font-semibold' : 'text-emerald-300'}>
                                    已用 {pwPct.toFixed(1)}% · 剩 {(100 - pwPct).toFixed(1)}%
                                  </span>
                                </div>
                                <div className="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                                  <div
                                    className={`h-full transition-all ${pwPct >= 90 ? 'bg-rose-500' : pwPct >= 65 ? 'bg-amber-400' : 'bg-cyan-400'}`}
                                    style={{ width: `${pwPct}%` }}
                                  />
                                </div>
                                <div className="mt-1 flex flex-wrap gap-x-2 text-[10px] text-slate-400">
                                  {swPct !== null && <span>{winLabel(sw?.limit_window_seconds)}: {swPct.toFixed(0)}%</span>}
                                  {q.reset_at && <span>重置 {fmtTs(q.reset_at)}</span>}
                                  {(q.turns_24h > 0 || q.quota_hits_24h > 0) && (
                                    <span>· 24h {q.turns_24h}次{q.quota_hits_24h > 0 ? ` · 429 ${q.quota_hits_24h}` : ''}</span>
                                  )}
                                </div>
                              </div>
                            );
                          })()}
                          {isCursorCockpit && (() => {
                            const cu = q.cursor_usage || {};
                            const hasPct = pctNum !== null;
                            return (
                              <div className="rounded-lg border border-sky-500/25 bg-sky-500/5 p-2 min-w-[210px]">
                                <div className="flex items-center justify-between gap-2 text-[10px]">
                                  <span className="rounded bg-sky-500/20 px-1.5 py-0.2 text-sky-200">{q.tier || 'Free'}</span>
                                  {hasPct && (
                                    <span className={pctNum >= 90 ? 'text-rose-300 font-semibold' : 'text-sky-200'}>
                                      总已用 {pctNum.toFixed(1)}% · 剩 {(100 - pctNum).toFixed(1)}%
                                    </span>
                                  )}
                                </div>
                                {hasPct && (
                                  <div className="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                                    <div
                                      className={`h-full transition-all ${pctNum >= 90 ? 'bg-rose-500' : pctNum >= 65 ? 'bg-amber-400' : 'bg-sky-400'}`}
                                      style={{ width: `${pctNum}%` }}
                                    />
                                  </div>
                                )}
                                <div className="mt-1 flex flex-wrap gap-x-2 text-[10px] text-slate-400">
                                  {cu.api_percent_used !== undefined && cu.api_percent_used !== null && <span>API {cu.api_percent_used}%</span>}
                                  {cu.auto_percent_used !== undefined && cu.auto_percent_used !== null && <span>Auto {cu.auto_percent_used}%</span>}
                                  {cu.bonus_spend !== undefined && cu.bonus_spend !== null && <span>Bonus {cu.bonus_spend}</span>}
                                  {q.reset_at && <span>· 重置 {fmtTs(q.reset_at)}</span>}
                                </div>
                                {cu.last_error && (
                                  <div className="mt-0.5 truncate text-[10px] text-amber-300/80" title={cu.last_error}>{cu.last_error}</div>
                                )}
                              </div>
                            );
                          })()}
                          {isClaudeRelay && (
                            <div className={`rounded-lg border p-2 min-w-[195px] ${
                              q.quota_status === 'valid'
                                ? 'border-emerald-500/25 bg-emerald-500/5'
                                : q.quota_status === 'expired'
                                  ? 'border-rose-500/25 bg-rose-500/5'
                                  : 'border-slate-800 bg-[#090d16]'
                            }`}>
                              <div className="flex items-center justify-between gap-2">
                                <span className={`font-medium ${
                                  q.quota_status === 'valid'
                                    ? 'text-emerald-300'
                                    : q.quota_status === 'expired'
                                      ? 'text-rose-300'
                                      : 'text-slate-400'
                                }`}>
                                  {q.label || '未绑定卡密'}
                                </span>
                                {q.quota_status !== 'no_key' && (
                                  <button
                                    type="button"
                                    onClick={() => refreshPoolCredits('claude', a.name)}
                                    disabled={creditsBusy !== ''}
                                    className="text-[10px] text-cyan-300 hover:underline disabled:opacity-40"
                                  >
                                    检测
                                  </button>
                                )}
                              </div>
                              {q.fetched_at && <div className="mt-0.5 text-[10px] text-slate-500">同步: {fmtTs(q.fetched_at)}</div>}
                            </div>
                          )}
                          {!isWbCredits && !isFreePoolCredits && cr?.history_7d && (
                            <div className="rounded-lg border border-slate-800 bg-[#090d16] p-2 min-w-[205px]">
                              <WbHistoryStrip
                                compact
                                history={cr.history_7d}
                                used7d={cr.used_7d ?? 0}
                                usedToday={cr.used_today ?? 0}
                                reward7d={cr.reward_7d ?? 0}
                                fmtNum={fmtQuotaNum}
                              />
                            </div>
                          )}
                          {gw && (() => {
                            const hasWin = Boolean(gw.has_windowed_stats);
                            const err24 = Number(gw.err_24h || 0);
                            const err7d = Number(gw.err_7d || 0);
                            const tierDeniedCnt = Object.keys(gw.tier_denied_models_sec || {}).length;
                            const gwTip = [
                              `累计 成功 ${gw.success_count ?? 0} / 历史错 ${gw.error_count ?? 0}`,
                              hasWin ? `7d 成功 ${gw.ok_7d ?? 0} / 7d 错 ${err7d}` : '',
                              gw.last_status ? `最近状态: ${gw.last_status}` : '',
                              gw.last_error ? `最近信息: ${gw.last_error}` : '',
                            ].filter(Boolean).join('\n');
                            return (
                              <div className="space-y-0.5" title={gwTip}>
                                <div className="text-cyan-300">
                                  {hasWin ? (
                                    <>
                                      :8046 24h {gw.ok_24h ?? 0} · 7d {gw.ok_7d ?? 0}
                                      {err24 > 0 && <span className="text-amber-300"> · 24h错 {err24}</span>}
                                      {gw.credits_exhausted_sec > 0 && <span className="text-slate-400"> · 积分已尽</span>}
                                    </>
                                  ) : (
                                    <>
                                      :8046 成功 {gw.success_count}{gw.error_count > 0 ? ` · 历史错 ${gw.error_count}` : ''}
                                    </>
                                  )}
                                </div>
                                {tierDeniedCnt > 0 && (
                                  <div
                                    className="text-[10px] text-slate-500"
                                    title={`当前账号等级 (Free/Trial) 不支持 Pro 模型 (${Object.keys(gw.tier_denied_models_sec || {}).join(', ')})，网关自动跳过不计入失败`}
                                  >
                                    Pro模型限用跳过 {tierDeniedCnt} 个
                                  </div>
                                )}
                              </div>
                            );
                          })()}
                          {!q.manual && Array.isArray(q.media_quotas) && q.media_quotas.length > 0 && (
                            <div className="rounded-lg border border-slate-800 bg-[#090d16] p-2 space-y-1 min-w-[235px]">
                              {q.media_quotas.map((mq) => {
                                const dotCls = mq.status === 'locked'
                                  ? 'bg-emerald-400'
                                  : mq.status === 'partial'
                                    ? 'bg-amber-400'
                                    : mq.status === 'sso_ready'
                                      ? 'bg-sky-400'
                                      : mq.status === 'disabled'
                                        ? 'bg-rose-500'
                                        : 'bg-slate-600';
                                return (
                                  <div key={mq.key} className="flex items-center justify-between gap-2 text-[10px]">
                                    <span className="inline-flex items-center gap-1.5 text-slate-400 shrink-0">
                                      <span className={`h-1.5 w-1.5 rounded-full ${dotCls}`} />
                                      {mq.label}
                                    </span>
                                    <span className={`truncate font-mono ${mq.status === 'locked' ? 'text-emerald-200' : 'text-slate-200'}`} title={mq.quota}>
                                      {mq.quota}
                                    </span>
                                  </div>
                                );
                              })}
                            </div>
                          )}
                          {!q.manual && q.agy_quota && (() => {
                            const aq = q.agy_quota || {};
                            const groups = Array.isArray(aq.groups) ? aq.groups : [];
                            const summary = aq.summary || {};
                            const mdMap = aq.model_details && typeof aq.model_details === 'object' ? aq.model_details : {};
                            const mdEntries = Object.entries(mdMap).filter(([, mv]) => mv && mv.remaining_fraction !== null && mv.remaining_fraction !== undefined);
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
                            return (
                              <div className="rounded-lg border border-cyan-500/25 bg-[#090d16] p-2 space-y-1.5 min-w-[268px]">
                                <div className="flex items-center justify-between gap-1.5">
                                  <div className="flex flex-wrap items-center gap-1">
                                    {aq.tier && (
                                      <span className="rounded bg-indigo-500/20 px-1.5 py-0.2 text-[10px] font-medium text-indigo-200">
                                        {aq.tier}
                                      </span>
                                    )}
                                    {summary.weekly_trap && (
                                      <span className="rounded bg-amber-500/20 px-1.5 py-0.2 text-[10px] text-amber-300" title="5h > 0% 但周额度已归零，上游无法响应">
                                        周耗尽陷阱
                                      </span>
                                    )}
                                    {Array.isArray(aq.shared_quota_peers) && aq.shared_quota_peers.length > 0 && (
                                      <span
                                        className="rounded bg-purple-500/20 px-1.5 py-0.2 text-[10px] text-purple-200"
                                        title={`与 ${aq.shared_quota_peers.join(', ')} 共用同一 Google 订阅/家庭组后端配额（非界面串号，一方消耗会同步扣减另一方）`}
                                      >
                                        同源共享({aq.shared_quota_peers.join(',')})
                                      </span>
                                    )}
                                    {aq.stale && (
                                      <span className="rounded bg-slate-700/70 px-1.5 py-0.2 text-[10px] text-amber-200" title={`最近一次刷新失败，已保留旧快照且不参与选优 (${aq.stale_reason || 'stale'})`}>
                                        缓存快照
                                      </span>
                                    )}
                                    {aq.error_code && (
                                      <span className="rounded bg-rose-500/20 px-1.5 py-0.2 text-[10px] text-rose-300" title={aq.error_message || aq.error_code}>
                                        {aq.error_code}
                                      </span>
                                    )}
                                  </div>
                                  <button
                                    type="button"
                                    title="立即刷新该账号 Cockpit 实时额度"
                                    disabled={agyQuotaBusy !== ''}
                                    onClick={() => refreshAntigravityQuotas(a.name)}
                                    className="rounded p-0.5 text-slate-400 hover:bg-slate-800 hover:text-cyan-300 disabled:opacity-40"
                                  >
                                    <RefreshCw className={`h-3 w-3 ${agyQuotaBusy === a.name ? 'animate-spin' : ''}`} />
                                  </button>
                                </div>
                                {groups.length > 0 ? (
                                  <div className="space-y-1.5">
                                    {groups.map((grp) => {
                                      const wins = Array.isArray(grp.windows) ? grp.windows : [];
                                      const h5 = wins.find((w) => w.period === '5h');
                                      const wk = wins.find((w) => w.period === 'weekly');
                                      const grpLbl = grp.id === 'claude' ? 'Claude/3P' : 'Gemini';
                                      return (
                                        <div key={grp.id || grp.name} className="space-y-1 rounded border border-slate-800/80 bg-[#070a12] px-2 py-1.5">
                                          <div className="flex items-center justify-between text-[10px]">
                                            <span className="font-semibold text-slate-200">{grpLbl}</span>
                                          </div>
                                          <div className="grid grid-cols-2 gap-2.5">
                                            {[
                                              { key: '5h', label: '5h', w: h5, emptyText: '停' },
                                              { key: 'weekly', label: '周', w: wk, emptyText: '-' },
                                            ].map(({ key, label, w, emptyText }) => {
                                              const cdStr = w ? fmtQuotaCountdown(w.reset_ts, w.reset_time) : '';
                                              const hasPct = w && w.percentage !== null && w.percentage !== undefined;
                                              const pctTxt = hasPct ? `${Math.round(w.percentage)}%` : (w ? emptyText : '-');
                                              const barW = hasPct ? Math.max(0, Math.min(100, w.percentage)) : 0;
                                              return (
                                                <div key={key} className="min-w-0 space-y-1">
                                                  <div className="flex items-center justify-between gap-1 text-[10px] leading-none">
                                                    <span className="shrink-0 text-slate-400">{label}</span>
                                                    <span
                                                      className={`truncate tabular-nums ${textColor(w?.percentage)}`}
                                                      title={`${label} ${pctTxt}${cdStr ? ` (${cdStr})` : ''}`}
                                                    >
                                                      {pctTxt}{cdStr ? ` (${cdStr})` : ''}
                                                    </span>
                                                  </div>
                                                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                                                    <div
                                                      className={`h-full transition-all ${barColor(w?.percentage)}`}
                                                      style={{ width: `${barW}%` }}
                                                    />
                                                  </div>
                                                </div>
                                              );
                                            })}
                                          </div>
                                        </div>
                                      );
                                    })}
                                  </div>
                                ) : (
                                  !aq.error_code && <div className="text-[10px] text-slate-500">点击右侧刷新获取 5h / 周额度明细</div>
                                )}
                                {aq.error_code && aq.error_message && (
                                  <div className="rounded border border-rose-500/35 bg-rose-950/35 px-1.5 py-1 text-[10px] leading-snug text-rose-200 whitespace-pre-wrap break-words">
                                    {aq.error_message}
                                  </div>
                                )}
                                {(aq.validation_url || aq.appeal_url) && (
                                  <div className="flex flex-wrap items-center gap-2 text-[10px]">
                                    {aq.validation_url && (
                                      <span className="inline-flex items-center gap-1">
                                        <button
                                          type="button"
                                          disabled={openingAcct === a.name}
                                          onClick={() => openAccountInRemoteDesktop(a.name, a.email, aq.validation_url)}
                                          className="inline-flex items-center gap-1 rounded border border-amber-500/45 bg-amber-500/15 px-1.5 py-0.5 font-medium text-amber-200 hover:bg-amber-500/25 disabled:opacity-50"
                                          title="在服务器远程桌面 (:98) 使用该账号已保存的登录态与专属代理打开 Google 验证页"
                                        >
                                          <Monitor className="h-2.5 w-2.5" />
                                          {openingAcct === a.name ? '正在远程打开...' : '在远程桌面打开 Google 验证'}
                                        </button>
                                        <a
                                          href={aq.validation_url}
                                          target="_blank"
                                          rel="noreferrer"
                                          className="text-slate-500 hover:text-slate-300"
                                          title="仅在本地浏览器打开（无服务器登录态/代理）"
                                        >
                                          ↗
                                        </a>
                                      </span>
                                    )}
                                    {aq.appeal_url && (
                                      <span className="inline-flex items-center gap-1">
                                        <button
                                          type="button"
                                          disabled={openingAcct === a.name}
                                          onClick={() => openAccountInRemoteDesktop(a.name, a.email, aq.appeal_url)}
                                          className="inline-flex items-center gap-1 rounded border border-rose-500/45 bg-rose-500/15 px-1.5 py-0.5 font-medium text-rose-200 hover:bg-rose-500/25 disabled:opacity-50"
                                          title="在服务器远程桌面 (:98) 使用该账号已保存的登录态与专属代理打开 ToS 申诉页"
                                        >
                                          <Monitor className="h-2.5 w-2.5" />
                                          {openingAcct === a.name ? '正在远程打开...' : '在远程桌面打开 ToS 申诉'}
                                        </button>
                                        <a
                                          href={aq.appeal_url}
                                          target="_blank"
                                          rel="noreferrer"
                                          className="text-slate-500 hover:text-slate-300"
                                          title="仅在本地浏览器打开（无服务器登录态/代理）"
                                        >
                                          ↗
                                        </a>
                                      </span>
                                    )}
                                  </div>
                                )}
                                {aq.forecast?.headline && groups.length > 0 && (
                                  <div className={`truncate text-[10px] ${aq.forecast.risk_before_reset ? 'text-amber-300' : 'text-slate-400'}`} title={aq.forecast.headline}>
                                    速率预估: {aq.forecast.headline}
                                  </div>
                                )}
                                {mdEntries.length > 0 && (
                                  <details className="text-[10px] text-slate-400">
                                    <summary className="cursor-pointer select-none text-cyan-300/90 hover:text-cyan-200">
                                      模型明细 ({mdEntries.length}) {aq.updated_at ? `· ${fmtTs(aq.updated_at)}` : ''}
                                    </summary>
                                    <div className="mt-1 max-h-36 space-y-0.5 overflow-y-auto rounded border border-slate-800 bg-[#070a12] p-1.5">
                                      {mdEntries.map(([mid, mv]) => {
                                        const mpct = Math.round(Number(mv.remaining_fraction) * 100);
                                        const cdStr = fmtQuotaCountdown(mv.reset_ts, mv.reset_time);
                                        return (
                                          <div key={mid} className="flex items-center justify-between gap-2">
                                            <span className="truncate text-slate-300" title={mid}>{mv.display_name || mid}</span>
                                            <span className={`shrink-0 ${textColor(mpct)}`}>
                                              {mpct}%{cdStr ? ` · ${cdStr}` : ''}
                                            </span>
                                          </div>
                                        );
                                      })}
                                    </div>
                                  </details>
                                )}
                              </div>
                            );
                          })()}
                          {activePool === 'antigravity' && !q.manual && !q.agy_quota && (
                            <div className="flex items-center justify-between gap-2 rounded-lg border border-slate-800 bg-[#090d16] px-2 py-1 text-[10px] text-slate-400">
                              <span>暂无实时 5h/周额度快照</span>
                              <button
                                type="button"
                                title="立即刷新该账号 Cockpit 实时额度"
                                disabled={agyQuotaBusy !== ''}
                                onClick={() => refreshAntigravityQuotas(a.name)}
                                className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-cyan-300 hover:bg-slate-800 disabled:opacity-40"
                              >
                                <RefreshCw className={`h-3 w-3 ${agyQuotaBusy === a.name ? 'animate-spin' : ''}`} /> 刷新
                              </button>
                            </div>
                          )}
                          {!q.manual && !q.agy_quota && !isFreePoolCredits && !isCursorCockpit && !isChatgptWham && !isClaudeRelay && !(isWbCredits && gw) && (!isWbCredits ? (q.has_usage_data || (q.turns_24h || 0) > 0 || (q.turns_7d || 0) > 0 || (q.quota_hits_24h || 0) > 0 || (q.quota_hits_7d || 0) > 0) : ((q.turns_24h || 0) > 0 || (q.turns_7d || 0) > 0 || (q.quota_hits_24h || 0) > 0 || (q.quota_hits_7d || 0) > 0)) && !(Array.isArray(q.media_quotas) && q.media_quotas.length > 0 && !q.manual) && (
                            <>
                              <div className="flex flex-wrap gap-x-2">
                                {q.tier && !q.manual && !isWbCredits && <span className="rounded bg-indigo-500/15 px-1.5 py-0.2 text-indigo-300">{q.tier}</span>}
                                <span>24h {q.turns_24h ?? a.turns_24h ?? 0} / 7d {q.turns_7d ?? 0}</span>
                              </div>
                              <div className="text-slate-400">429 命中 24h {q.quota_hits_24h ?? 0} · 7d {q.quota_hits_7d ?? 0}</div>
                            </>
                          )}
                          {(q.available_models > 0 || q.verified_models > 0) && (
                            <div className="text-slate-400">模型 可用 {q.available_models ?? 0} / 已验证 {q.verified_models ?? 0}</div>
                          )}
                          {q.model_cooldowns_count > 0 && (
                            <div className="text-amber-300">冷却模型 {q.model_cooldowns_count} · 最长 {fmtSec(q.model_cooldown_max_sec)}</div>
                          )}
                          {q.until && <div className="text-rose-300/80">恢复: {fmtTs(q.until)}</div>}
                          {q.account_ineligible && <div className="text-rose-300">账号不可用 (ineligible)</div>}
                          {!q.manual && !has && !(q.model_cooldowns_count > 0) && (
                            <span className="text-slate-500">暂无用量数据</span>
                          )}
                        </div>
                      );
                    })()}
                  </td>
                  <td className="min-w-[198px] max-w-[235px] px-3.5 py-2.5 align-top text-[11px] tabular-nums">
                    {a.usage_7d ? (
                      <AccountUsage7dStrip
                        usage={a.usage_7d}
                        poolName={activePool}
                        fmtTsFn={fmtTs}
                      />
                    ) : (
                      <span className="text-slate-600">-</span>
                    )}
                  </td>
                  <td className="max-w-[165px] px-3 py-2.5 text-[11px] text-slate-400">
                    {(() => {
                      const fullText = a.full_detail || a.detail || a.note || '-';
                      const isLong = fullText.length > 70;
                      const expanded = !!expandedRows[a.name];
                      return (
                        <div>
                          <div className={expanded ? 'whitespace-pre-wrap break-all text-slate-300' : 'truncate'} title={fullText}>
                            {fullText}
                          </div>
                          {a.note && a.detail && a.note !== a.detail && (
                            <div className="mt-0.5 truncate text-[10px] text-slate-500">备注: {a.note}</div>
                          )}
                          {isLong && (
                            <button
                              type="button"
                              onClick={() => setExpandedRows((p) => ({ ...p, [a.name]: !p[a.name] }))}
                              className="mt-0.5 inline-flex items-center gap-0.5 text-[10px] text-cyan-400 hover:underline"
                            >
                              {expanded ? <><ChevronUp className="h-3 w-3" /> 收起</> : <><ChevronDown className="h-3 w-3" /> 展开全文</>}
                            </button>
                          )}
                        </div>
                      );
                    })()}
                  </td>
                  <td className="px-3 py-2.5 align-top">
                      <div className="flex flex-wrap justify-end gap-1 [&_button]:whitespace-nowrap">
                        {activePool === 'social-mobile' ? (
                          <>
                            <ActionBtn
                              variant="primary"
                              loading={openingAcct === a.name}
                              onClick={() => openAccountInRemoteDesktop(a.name, a.email)}
                              title="启动/唤醒该隔离手机槽位并打开实时触控画面"
                            >
                              <Smartphone className="h-3 w-3" /> 手机屏幕
                            </ActionBtn>
                            {a.container_state === 'running' ? (
                              <ActionBtn
                                variant="warning"
                                loading={busyKey === `${a.name}:freeze`}
                                onClick={() => doAcctAction(a.name, 'freeze')}
                                title="cgroup 冻结保活（0% CPU · 秒醒不断线）"
                              >
                                <Pause className="h-3 w-3" /> 冻结
                              </ActionBtn>
                            ) : a.container_state === 'paused' ? (
                              <ActionBtn
                                variant="success"
                                loading={busyKey === `${a.name}:unfreeze`}
                                onClick={() => doAcctAction(a.name, 'unfreeze')}
                                title="秒级解冻唤醒该手机槽位"
                              >
                                <Play className="h-3 w-3" /> 解冻
                              </ActionBtn>
                            ) : null}
                            {a.container_state !== 'stopped' && (
                              <ActionBtn
                                loading={busyKey === `${a.name}:stop`}
                                onClick={() => doAcctAction(a.name, 'stop')}
                                title="冷态停机并释放全部内存（OverlayFS 增量固化在盘）"
                              >
                                <Power className="h-3 w-3" /> 停机(0MB)
                              </ActionBtn>
                            )}
                            <ActionBtn
                              variant="success"
                              loading={busyKey === `${a.name}:snapshot`}
                              onClick={() => doAcctAction(a.name, 'snapshot')}
                              title="将当前 app_data + Keystore + SSAID + GMS 登录态打包固化为 tar.gz"
                            >
                              <Shield className="h-3 w-3" /> 固化快照
                            </ActionBtn>
                            {a.sealed && (
                              <ActionBtn
                                loading={busyKey === `${a.name}:restore`}
                                onClick={() => doAcctAction(a.name, 'restore')}
                                title="从已保存固化快照无损还原（含 Keystore 与登录态）"
                              >
                                <RotateCcw className="h-3 w-3" /> 还原快照
                              </ActionBtn>
                            )}
                            {a.email && a.email !== '-' && String(a.email).includes('@') && (
                              <ActionBtn
                                variant="default"
                                loading={socialBusyKey === `${a.name}:inject-gmail`}
                                onClick={() => injectSocialGmail(a)}
                                title="将邮箱总账已固化的 Google Cookie 立即注入该手机槽位的 Chromium 浏览器"
                              >
                                <Lock className="h-3 w-3 text-cyan-300" /> 注入Gmail
                              </ActionBtn>
                            )}
                            <ActionBtn
                              loading={socialBusyKey === `${a.name}:install`}
                              onClick={() => installSocialAppPrompt(a)}
                              title="自动安装对应社交 App APK/XAPK 或指定自定义 APK"
                            >
                              <Download className="h-3 w-3" /> 装App
                            </ActionBtn>
                            <ActionBtn
                              loading={socialBusyKey === `${a.name}:rebind`}
                              onClick={() => rebindSocialProxyPrompt(a)}
                              title="动态换绑该隔离手机容器的专属透明代理 Clash 端口"
                            >
                              <Link2 className="h-3 w-3" /> 换代理
                            </ActionBtn>
                            <ActionBtn
                              onClick={() => setSocialCredModal({
                                open: true,
                                account: a,
                                email: a.email && a.email !== '-' ? a.email : '',
                                phone: a.phone || '',
                                handle: a.handle || '',
                                password: '',
                                totp_secret: '',
                                note: a.note || '',
                                saving: false,
                              })}
                              title="录入或更新该社媒账号密码 / 2FA 密钥 / 绑定手机"
                            >
                              <Edit3 className="h-3 w-3" /> 改凭据
                            </ActionBtn>
                          </>
                        ) : activePool === 'google-media' ? (
                          <>
                            <ActionBtn
                              variant={a.media_locks?.kaggle_banned ? 'danger' : ((a.media_locks?.kaggle_locked || a.media_locks?.kaggle_phone_verified) ? 'success' : 'default')}
                              loading={startingFlowKey === `kaggle:${a.name}`}
                              onClick={() => startAutoLoginFlow(a.name, a.email, 'kaggle')}
                              title="弹出远程桌面并自动完成 Kaggle 登录与状态核验写回"
                            >
                              <Monitor className="h-3 w-3" /> {a.media_locks?.kaggle_banned ? 'Kaggle 已封禁' : ((a.media_locks?.kaggle_locked || a.media_locks?.kaggle_phone_verified) ? 'Kaggle 复核' : 'Kaggle 登录')}
                            </ActionBtn>
                            <ActionBtn
                              variant={a.media_locks?.colab_locked ? 'success' : 'primary'}
                              loading={startingFlowKey === `colab:${a.name}`}
                              onClick={() => startAutoLoginFlow(a.name, a.email, 'colab')}
                              title="弹出远程桌面并自动完成 Colab Google SSO 登录与状态核验"
                            >
                              <Monitor className="h-3 w-3" /> {a.media_locks?.colab_locked ? 'Colab 复核' : 'Colab 登录'}
                            </ActionBtn>
                          </>
                        ) : (
                          <ActionBtn
                            variant="primary"
                            loading={startingFlowKey === `${activePool}:${a.name}`}
                            onClick={() => startAutoLoginFlow(a.name, a.email, activePool)}
                            title="弹出远程桌面并启动统一 5 步自动登录流，仅在需要人工验证时暂停"
                          >
                            <Monitor className="h-3 w-3" /> 登录 / 去验证
                          </ActionBtn>
                        )}
                        {activePool !== 'social-mobile' && (
                          <ActionBtn
                            variant="default"
                            loading={openingAcct === a.name}
                            onClick={() => openAccountInRemoteDesktop(a.name, a.email)}
                            title="先校验/登录绑定 Gmail -> 打开该账号所属网页 -> 自动完成登录（仅人机/2FA 时暂停接管）并保持浏览器窗口开启"
                          >
                            <Monitor className="h-3 w-3" /> 打开账号
                          </ActionBtn>
                        )}
                        {!isWebPool && activePool === 'antigravity' ? (() => {
                          const isActiveClient = isRowActiveOnHost(a, 'client');
                          const isActiveServer = isRowActiveOnHost(a, 'server');
                          const isSwitchingThis = switchingAcct === a.name;
                          const needsOauth = a.has_token === false || (a.status === 'invalid' && String(a.full_detail || a.detail || '').toLowerCase().includes('invalid_grant'));
                          return (
                            <>
                              {needsOauth ? (
                                <ActionBtn
                                  variant="warning"
                                  loading={startingFlowKey === `antigravity:${a.name}`}
                                  onClick={() => startAutoLoginFlow(a.name, a.email, 'antigravity')}
                                  title="在服务器远程桌面 (:98) 使用该账号专属代理发起 Google OAuth 登录并校验 Antigravity 资格"
                                >
                                  <LogIn className="h-3 w-3" /> 远程 OAuth 登录
                                </ActionBtn>
                              ) : (
                                <>
                                  <ActionBtn
                                    variant={isActiveClient ? 'success' : 'primary'}
                                    loading={isSwitchingThis}
                                    onClick={() => requestSwitchAccount(a, 'client')}
                                    title={`在当前浏览器所在系统登录/切换本机 Antigravity (IDE + CLI + Keyring) 到 ${a.name} (${a.email || ''})，默认无感热重载不关窗口`}
                                  >
                                    {isActiveClient ? <CheckCircle2 className="h-3 w-3" /> : <Monitor className="h-3 w-3" />}
                                    {isSwitchingThis ? '切换中...' : isActiveClient ? '本机已登录' : '登录本机 Antigravity'}
                                  </ActionBtn>
                                  <ActionBtn
                                    variant="default"
                                    loading={agyBusyKey === `iso:${a.name}`}
                                    onClick={() => launchIsolatedAgyCli(a, { openTerminal: true })}
                                    title="在当前电脑开启该账号独立 HOME 隔离的并行 agy 终端（主桌面保持原账号 A，独立终端同时跑账号 B/C，互不串号）"
                                  >
                                    <Terminal className="h-3 w-3 text-cyan-300" /> 隔离 CLI
                                  </ActionBtn>
                                  {a.group === 'valid' && (
                                    <ActionBtn
                                      variant="default"
                                      loading={agyBusyKey === `wake:${a.name}`}
                                      onClick={() => triggerAgyWakeup([a.name])}
                                      title="发送一次极简隔离探测请求，提前启动该账号的 5 小时配额重置倒计时"
                                    >
                                      <Clock className="h-3 w-3 text-amber-300" /> 唤醒 5h
                                    </ActionBtn>
                                  )}
                                  <ActionBtn
                                    variant="default"
                                    loading={startingFlowKey === `antigravity:${a.name}`}
                                    onClick={() => startAutoLoginFlow(a.name, a.email, 'antigravity')}
                                    title="在服务器远程桌面 (:98) 重新走一遍 Google OAuth 登录并校验资格"
                                  >
                                    <KeyRound className="h-3 w-3" /> 远程重刷 OAuth
                                  </ActionBtn>
                                </>
                              )}
                              {switchTarget === 'thinkbook_dsh' && (
                                <ActionBtn
                                  variant="default"
                                  loading={isSwitchingThis}
                                  onClick={() => requestSwitchAccount(a, 'thinkbook_dsh')}
                                  title={`通过雷神 DSH 隧道切换 ThinkBook 到 ${a.name}`}
                                >
                                  <Play className="h-3 w-3" /> 切到 DSH
                                </ActionBtn>
                              )}
                              <ActionBtn
                                variant={isActiveServer ? 'success' : 'default'}
                                loading={isSwitchingThis}
                                onClick={() => requestSwitchAccount(a, 'server')}
                                title={`将雷神服务器设为当前账号 ${a.name}`}
                              >
                                <Server className="h-3 w-3" /> {isActiveServer ? '服务器当前' : '切到服务器'}
                              </ActionBtn>
                            </>
                          );
                        })() : !isWebPool && (() => {
                          const isActiveTarget = isRowActiveOnHost(a, switchTarget);
                          const isSwitchingThis = switchingAcct === a.name;
                          const targetLabel =
                            activePool === 'workbuddy'
                              ? switchTarget === 'server'
                                ? '切到服务器'
                                : switchTarget === 'thinkbook_dsh'
                                ? '切到 DSH'
                                : '切到本机桌面'
                              : switchTarget === 'server'
                              ? '切到服务器'
                              : switchTarget === 'thinkbook_dsh'
                              ? '切到 DSH'
                              : '切到本机';
                          return (
                            <ActionBtn
                              variant={isActiveTarget ? 'success' : 'primary'}
                              loading={isSwitchingThis}
                              onClick={() => requestSwitchAccount(a)}
                              title={`切换 ${switchTarget === 'server' ? '服务器 (leishen)' : switchTarget === 'thinkbook_dsh' ? 'ThinkBook (DSH)' : '本机客户端'} 到 ${a.name}`}
                            >
                              {isActiveTarget ? <CheckCircle2 className="h-3 w-3" /> : <Play className="h-3 w-3" />}
                              {isSwitchingThis ? '切换中' : isActiveTarget ? (activePool === 'workbuddy' ? '当前桌面' : '当前使用') : targetLabel}
                            </ActionBtn>
                          );
                        })()}
                        {supportsRelogin && (
                          <ActionBtn
                            variant="success"
                            loading={startingImportSlot === a.name || activePoolToolJobs.some((x) => x.kind === 'import' && x.targetPool === activePool && x.job?.status === 'running' && (x.accounts || []).includes(a.name))}
                            onClick={() => {
                              const rowEmail = a.email && a.email !== '-' ? String(a.email).trim() : '';
                              if (rowEmail && rowEmail.toLowerCase().includes('@gmail.')) {
                                startImportSealedGmails([a.name], [rowEmail], { only_sealed: false });
                              } else {
                                openGmailImportModal({ slot: a.name, email: rowEmail, mode: 'creds' });
                              }
                            }}
                            title={a.email && a.email !== '-' && String(a.email).toLowerCase().includes('@gmail.')
                              ? '使用已固化 Gmail 或 账密+2FA 自动登录当前平台（遇验证码将打开 :98 并保持等待您操作）'
                              : '为当前槽位绑定并登录指定 Gmail（支持已固化 Gmail 或 直接填写邮箱+密码+2FA）'}
                          >
                            <Lock className="h-3 w-3" /> {a.email && a.email !== '-' && String(a.email).toLowerCase().includes('@gmail.') ? '固化Gmail登录' : '绑定Gmail登录'}
                          </ActionBtn>
                        )}
                        {!!bridgeProvider && (
                          <ActionBtn
                            variant="primary"
                            loading={testChatBusy === a.name}
                            onClick={() => runTestChat(a.name)}
                            title="发送一条测试消息，只有真实收到回复才会标记为 OK"
                          >
                            <FlaskConical className="h-3 w-3" /> {testChatBusy === a.name ? '测试中' : '测试会话'}
                          </ActionBtn>
                        )}
                        {activePool !== 'social-mobile' && (
                          <ActionBtn
                            onClick={() => openQuotaEditor(a.name)}
                            title="设置额度总额与已使用量"
                          >
                            <Edit3 className="h-3 w-3" /> 额度
                          </ActionBtn>
                        )}
                        <ActionBtn
                          variant={a.has_totp ? 'success' : (a.has_password ? 'primary' : 'default')}
                          onClick={() => openCredDrawer(a.name)}
                          title="查看登录用户名、密码与实时 2FA 验证码"
                        >
                          <KeyRound className="h-3 w-3" /> {a.has_totp ? '凭证/2FA' : '凭证'}
                        </ActionBtn>
                        {supportsRelogin && (() => {
                          const isAbnormal = ABNORMAL_STATUSES.includes(a.status);
                          const isRunningThis = activePoolReloginJobs.some((rj) => rj.account === a.name && rj.status === 'running');
                          const isLocalPopupThis = Boolean(localPopupJob && (!localPopupJob.pool || localPopupJob.pool === activePool) && localPopupJob.targetAccount === a.name);
                          const isLocalActiveThis = isLocalPopupThis && !['failed', 'cancelled'].includes(localPopupJob.status);
                          const modeTitle =
                            reloginMode === 'local_oauth'
                              ? '本机网页跳转 WorkBuddy'
                              : reloginMode === 'local_browser'
                                ? 'ThinkBook 本机隔离 Chrome'
                                : reloginMode === 'auto'
                                  ? '服务器自动'
                                  : '服务器桌面交互';
                          return (
                            <>
                              <ActionBtn
                                variant={isAbnormal ? 'warning' : 'default'}
                                loading={reloginStarting === a.name || isRunningThis || isLocalActiveThis}
                                disabled={isRunningThis || isLocalActiveThis}
                                onClick={() => startRelogin(a.name, reloginMode, a.email)}
                                title={`使用${modeTitle}模式重新登录 ${a.name}`}
                              >
                                <LogIn className="h-3 w-3" /> {isRunningThis ? '重登中' : isLocalActiveThis ? (localPopupJob.status === 'importing' ? '验证中' : '待采集') : '重登'}
                              </ActionBtn>
                              {isLocalActiveThis && localPopupJob.status !== 'importing' && localPopupJob.status !== 'succeeded' && (
                                <ActionBtn
                                  variant="success"
                                  onClick={captureLocalPopupNow}
                                  title="已完成登录，立即采集 Cookie 并服务器探活"
                                >
                                  采集入池
                                </ActionBtn>
                              )}
                              {isLocalPopupThis && localPopupJob.status === 'failed' && (
                                <ActionBtn
                                  variant="primary"
                                  onClick={() => {
                                    setLocalPopupJob(null);
                                    setReloginMode('interactive');
                                    handoffToRemoteDesktop(a.name, a.email === '-' ? '' : a.email);
                                  }}
                                  title="跨机 Cookie 已被 Google 吊销时，直接打开服务器桌面交互登录"
                                >
                                  <Monitor className="h-3 w-3" /> 桌面直登
                                </ActionBtn>
                              )}
                              {isLocalPopupThis && (
                                <ActionBtn
                                  variant="danger"
                                  onClick={cancelLocalPopupJob}
                                  title="取消/关闭本次本机 Chrome 重登"
                                >
                                  {['failed', 'cancelled'].includes(localPopupJob.status) ? '关闭' : '取消'}
                                </ActionBtn>
                              )}
                            </>
                          );
                        })()}
                        {isWebPool && (a.status === 'cf_wall' || a.status === 'awaiting_recaptcha' || ['recaptcha_challenge', 'about_you_required'].includes(a.login_error_code)) && (
                          <>
                            <ActionBtn
                              variant="primary"
                              onClick={() => handoffToRemoteDesktop(a.name, a.email === '-' ? '' : a.email)}
                              title="启动服务器桌面交互模式并在下方实时交互桌面中人工完成 Cloudflare/验证码"
                            >
                              <Monitor className="h-3 w-3" /> 桌面过盾
                            </ActionBtn>
                            <ActionBtn
                              variant="success"
                              onClick={() => launchLocalChromeLoginPopup(a.name, a.email === '-' ? '' : a.email)}
                              title="弹出 ThinkBook 本机隔离 Chrome 完成登录后自动保存 storage_state.json 并清冷却"
                            >
                              <ExternalLink className="h-3 w-3" /> 本机采集
                            </ActionBtn>
                          </>
                        )}
                        {(a.login_error_code === 'google_qr_verify' || a.status === 'google_qr_verify') && (
                          <ActionBtn
                            variant="warning"
                            onClick={() => openAndroidRecoveryPanel(a.verify_url || '', a.name)}
                            title="打开 Google g.co/verify 扫码发短信恢复面板"
                          >
                            <ShieldCheck className="h-3 w-3" /> 扫码恢复
                          </ActionBtn>
                        )}
                        {a.mode === 'system' || (activePool === 'cursor' && a.source === 'cockpit') || (activePool === 'antigravity' && a.source === 'cockpit') ? (
                          <span
                            className="inline-flex items-center rounded-md border border-slate-700 bg-slate-800/50 px-1.5 py-0.5 text-[10px] text-slate-400"
                            title={a.source === 'cockpit' ? '由 Cockpit 工具管理，可在 Cockpit 中维护' : '系统账号不能删除，请改用禁用'}
                          >
                            {a.source === 'cockpit' ? 'Cockpit' : '系统账号'}
                          </span>
                        ) : (
                          <ActionBtn
                            variant="danger"
                            onClick={() => { setDeleteTarget(a); setDeletePurge(false); }}
                            title="删除此账号"
                          >
                            <Trash2 className="h-3 w-3" /> 删除
                          </ActionBtn>
                        )}
                        {activePool === 'workbuddy' && !a.desktop_exclusive && a.has_token !== false && (
                          <ActionBtn
                            variant="warning"
                            onClick={() => setCheckoutModal({
                              open: true,
                              account: a,
                              desktopHost: switchTarget === 'thinkbook_dsh'
                                ? (localBridges?.dsh?.hostname || 'ThinkBook')
                                : (clientAppsSnap?.hostname || localBridges?.companion?.hostname || '本机 WorkBuddy AI'),
                              busy: false,
                              result: null,
                              error: '',
                            })}
                            title="锁定从 :8046 共享池暂停防 11140，并可下载 .tar.gz 离线导入包给未装插件的主机使用"
                          >
                            <Download className="h-3 w-3" /> 离线导出包
                          </ActionBtn>
                        )}
                        {activePool === 'workbuddy' && a.desktop_exclusive && (
                          <ActionBtn
                            variant="success"
                            onClick={() => setReleaseModal({ open: true, account: a, infoText: '', busy: false, error: '' })}
                            title="在桌面端退出该号后，解除独占锁定并恢复 :8046 共享池调度"
                          >
                            <Unlock className="h-3 w-3" /> 归还共享池
                          </ActionBtn>
                        )}
                        {activePool !== 'social-mobile' && (
                          <ActionBtn
                            loading={busyKey === `${a.name}:reset`}
                            onClick={() => doAcctAction(a.name, 'reset')}
                            title="清除冷却或错误状态"
                          >
                            <RotateCcw className="h-3 w-3" /> 清冷却
                          </ActionBtn>
                        )}
                        {a.desktop_exclusive ? null : a.provider_banned ? (
                          <ActionBtn
                            variant="primary"
                            onClick={() => setProviderBanForPool(activePool, { email: a.email && a.email !== '-' ? a.email : '', account: a.name, banned: false })}
                            title={a.provider_ban_reason ? `解除服务商禁止 (${a.provider_ban_reason})` : '解除该账号的服务商禁止标记并重新启用'}
                          >
                            <Unlock className="h-3 w-3" /> 解除禁止
                          </ActionBtn>
                        ) : a.enabled ? (
                          <ActionBtn
                            variant="danger"
                            loading={busyKey === `${a.name}:disable`}
                            onClick={() => doAcctAction(a.name, 'disable')}
                            title="暂停调度该账号（保留凭证与浏览器缓存）"
                          >
                            禁用
                          </ActionBtn>
                        ) : (
                          <ActionBtn
                            variant="success"
                            loading={busyKey === `${a.name}:enable`}
                            onClick={() => doAcctAction(a.name, 'enable')}
                            title="重新启用该账号参与可用池调度"
                          >
                            启用
                          </ActionBtn>
                        )}
                        {!a.desktop_exclusive && !a.provider_banned && (a.group === 'invalid' || a.group === 'disabled' || a.status === 'restricted_403') && (
                          <ActionBtn
                            variant="danger"
                            onClick={() => setProviderBanForPool(activePool, { email: a.email && a.email !== '-' ? a.email : '', account: a.name, banned: true, reason: a.detail || a.status || '' })}
                            title="将该账号标记为被当前模型服务商禁止（禁用且后续批量导入自动跳过）"
                          >
                            <Ban className="h-3 w-3" /> 服务商禁止
                          </ActionBtn>
                        )}
                        {(activePool === 'workbuddy' || activePool === 'antigravity') && !a.active && a.enabled && !a.desktop_exclusive && (
                          <ActionBtn
                            variant="primary"
                            loading={busyKey === `${a.name}:use`}
                            onClick={() => doAcctAction(a.name, 'use')}
                            title={
                              activePool === 'workbuddy'
                                ? '仅调整雷神 :8046 共享 API 网关优先调度此号，不影响任何桌面端登录账号'
                                : '仅调整服务端共享网关优先账号'
                            }
                          >
                            {activePool === 'workbuddy' ? '设为 :8046 优先' : '设为网关优先'}
                          </ActionBtn>
                        )}
                      </div>
                    </td>
                </tr>
              ))}
              {accounts.length === 0 && (
                <tr>
                  <td colSpan={8} className="px-4 py-8 text-center text-xs text-slate-500">
                    {loading ? '加载中...' : '没有匹配的账号记录'}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
        {activePool === 'cursor' && Array.isArray(detail?.extra?.acp_projects) && detail.extra.acp_projects.length > 0 && (
          <details className="border-t border-slate-800 px-4 py-3 text-xs">
            <summary className="cursor-pointer select-none font-medium text-slate-300 hover:text-cyan-200">
              Cursor ACP 群聊项目根工作区 ({detail?.summary?.acp_project_count || detail.extra.acp_projects.length})
            </summary>
            <div className="mt-2 grid grid-cols-1 gap-1.5 md:grid-cols-2 lg:grid-cols-3">
              {detail.extra.acp_projects.map((pr) => (
                <div key={pr.name} className="rounded border border-slate-800 bg-[#090d16] px-2.5 py-1.5 text-[11px]">
                  <div className="flex items-center justify-between gap-2 font-mono text-slate-200">
                    <span className="truncate">{pr.name}</span>
                    <StatusBadge status={pr.status} />
                  </div>
                  <div className="mt-0.5 truncate font-mono text-[10px] text-slate-400" title={pr.workspace}>
                    {pr.workspace}
                  </div>
                </div>
              ))}
            </div>
          </details>
        )}
      </div>
      {/* Credentials & Live TOTP 2FA Drawer */}
      <DrawerModal
        open={credDrawer.open && isActive}
        title={`账号登录凭证与 2FA · ${credDrawer.pool}/${credDrawer.account}`}
        subtitle={credDrawer.data?.email && credDrawer.data.email !== '-' ? credDrawer.data.email : undefined}
        onClose={closeCredDrawer}
      >
        {credDrawer.loading && (
          <div className="py-10 text-center text-xs text-slate-400">正在安全加载凭证元数据...</div>
        )}
        {credDrawer.error && (
          <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-xs text-rose-200">
            加载失败: {credDrawer.error}
          </div>
        )}
        {!credDrawer.loading && credDrawer.data && (() => {
          const cd = credDrawer.data;
          const totp = cd.totp || {};
          const period = Number(totp.period || 30);
          const rem = Number(totp.remaining_sec || 0);
          const pct = totp.available ? Math.max(0, Math.min(100, (rem / period) * 100)) : 0;
          const formattedCode = totp.code && totp.code.length === 6 ? `${totp.code.slice(0, 3)} ${totp.code.slice(3)}` : (totp.code || '------');
          return (
            <div className="space-y-4 text-xs">
              {cd.hint && (
                <div className="flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2.5 text-amber-200">
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                  <span>{cd.hint}</span>
                </div>
              )}

              <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4 space-y-3">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-slate-400">登录用户名 / 邮箱</span>
                  <div className="flex flex-wrap items-center gap-1">
                    {(cd.sources || []).map((s) => (
                      <span key={s} className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                        {s}
                      </span>
                    ))}
                  </div>
                </div>
                <div className="flex items-center justify-between gap-2 rounded-lg border border-slate-800 bg-[#070a12] px-3 py-2">
                  <span className="font-mono text-sm text-slate-100 select-all">{cd.username || '-'}</span>
                  <ActionBtn onClick={() => copyCredValue('username', cd.username)} disabled={!cd.username || cd.username === '-'}>
                    {credDrawer.copiedKey === 'username' ? <><Check className="h-3 w-3 text-emerald-400" /> 已复制</> : <><Copy className="h-3 w-3" /> 复制</>}
                  </ActionBtn>
                </div>

                {cd.recovery_email && (
                  <>
                    <div className="text-slate-400 pt-1">辅助验证邮箱 (Recovery)</div>
                    <div className="flex items-center justify-between gap-2 rounded-lg border border-slate-800 bg-[#070a12] px-3 py-2">
                      <span className="font-mono text-slate-200 select-all">{cd.recovery_email}</span>
                      <ActionBtn onClick={() => copyCredValue('recovery', cd.recovery_email)}>
                        {credDrawer.copiedKey === 'recovery' ? <><Check className="h-3 w-3 text-emerald-400" /> 已复制</> : <><Copy className="h-3 w-3" /> 复制</>}
                      </ActionBtn>
                    </div>
                  </>
                )}
              </div>

              <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4 space-y-3">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-slate-400">{cd.secret_kind === 'api_key' ? 'API Key' : '登录密码'}</span>
                  {credDrawer.revealedPassword && (
                    <span className="inline-flex items-center gap-1 text-[11px] text-amber-300 tabular-nums">
                      <Clock className="h-3 w-3" /> {credDrawer.revealLeftSec}s 后自动隐藏
                    </span>
                  )}
                </div>
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-[#070a12] px-3 py-2.5">
                  <span className="font-mono text-sm text-slate-100 break-all">
                    {!cd.has_password
                      ? <span className="text-xs text-slate-500">未存储明文密码</span>
                      : (credDrawer.revealedPassword || cd.password_masked || '••••••••••••')}
                  </span>
                  {cd.has_password && (
                    <div className="flex items-center gap-1.5">
                      {credDrawer.revealedPassword ? (
                        <>
                          <ActionBtn onClick={() => copyCredValue('password', credDrawer.revealedPassword)}>
                            {credDrawer.copiedKey === 'password' ? <><Check className="h-3 w-3 text-emerald-400" /> 已复制</> : <><Copy className="h-3 w-3" /> 复制密码</>}
                          </ActionBtn>
                          <ActionBtn onClick={() => setCredDrawer((p) => ({ ...p, revealedPassword: '', revealLeftSec: 0 }))}>
                            <EyeOff className="h-3 w-3" /> 隐藏
                          </ActionBtn>
                        </>
                      ) : (
                        <ActionBtn variant="primary" loading={credDrawer.revealing} onClick={revealPassword}>
                          <Eye className="h-3 w-3" /> 显示密码
                        </ActionBtn>
                      )}
                    </div>
                  )}
                </div>
              </div>

              <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4 space-y-3">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 text-slate-200 font-medium">
                    <ShieldCheck className="h-4 w-4 text-emerald-400" /> 2FA 动态验证码 (TOTP · 后端实时计算)
                  </div>
                  <ActionBtn onClick={() => fetchCredentials(credDrawer.pool, credDrawer.account, true)}>
                    <RefreshCw className="h-3 w-3" /> 立即刷新
                  </ActionBtn>
                </div>

                {totp.available ? (
                  <div className="space-y-2.5 rounded-lg border border-emerald-500/25 bg-[#070a12] p-4">
                    <div className="flex items-center justify-between gap-3">
                      <span className="font-mono text-3xl font-bold tracking-widest text-emerald-300 tabular-nums select-all">
                        {formattedCode}
                      </span>
                      <div className="flex items-center gap-2">
                        <span className={`rounded-md px-2 py-1 font-mono text-xs tabular-nums ${rem <= 5 ? 'bg-rose-500/20 text-rose-300' : 'bg-slate-800 text-slate-300'}`}>
                          {rem > 0 ? `剩 ${rem}s` : '刷新中...'}
                        </span>
                        <ActionBtn variant="success" onClick={() => copyCredValue('totp', totp.code)}>
                          {credDrawer.copiedKey === 'totp' ? <><Check className="h-3 w-3" /> 已复制</> : <><Copy className="h-3 w-3" /> 复制验证码</>}
                        </ActionBtn>
                      </div>
                    </div>
                    <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                      <div
                        className={`h-full transition-all duration-500 ${rem <= 5 ? 'bg-rose-500' : 'bg-emerald-500'}`}
                        style={{ width: `${pct}%` }}
                      />
                    </div>
                    <p className="text-[11px] text-slate-500">
                      安全保护：TOTP 密钥仅保留在后端内存，每隔 {period}s 换期自动向后端请求最新 6 位验证码，绝不下发原始种子到浏览器。
                    </p>
                  </div>
                ) : (
                  <div className="rounded-lg border border-slate-800 bg-[#070a12] px-3 py-3 text-slate-500">
                    该账号暂未配置 2FA TOTP 密钥（登录如需验证请检查辅助邮箱或手机）。
                  </div>
                )}
              </div>
            </div>
          );
        })()}
      </DrawerModal>

      {/* Bulk Delete Confirmation */}
      {isActive && bulkDeleteOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-xs" onClick={() => setBulkDeleteOpen(false)}>
          <div
            className="w-full max-w-lg rounded-xl border border-rose-500/30 bg-[#0e1422] p-5 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center gap-2 text-sm font-semibold text-rose-300">
              <Trash2 className="h-4 w-4" /> 批量删除账号
            </div>
            <p className="mt-3 text-xs text-slate-300">
              即将从 <span className="font-mono text-cyan-300">{activePool}</span> 删除{' '}
              <span className="font-semibold text-slate-100">{selectedAccounts.size}</span> 个账号。此操作不可撤销。
            </p>
            <div className="mt-3 max-h-40 overflow-y-auto rounded-lg border border-slate-800 bg-[#090d16] p-2 text-[11px] text-slate-400">
              {[...selectedAccounts].map((name) => <div key={name} className="py-0.5 font-mono">{name}</div>)}
            </div>
            <label className="mt-3 flex items-start gap-2 rounded-lg border border-slate-800 bg-[#090d16] p-2.5 text-[11px] text-slate-400">
              <input
                type="checkbox"
                checked={bulkDeletePurge}
                onChange={(e) => setBulkDeletePurge(e.target.checked)}
                className="mt-0.5 h-3.5 w-3.5 rounded border-slate-600 bg-slate-800"
              />
              <span>同时归档状态记录到 <span className="font-mono text-slate-300">state/account-tombstones/</span></span>
            </label>
            <div className="mt-4 flex justify-end gap-2">
              <ActionBtn type="button" onClick={() => setBulkDeleteOpen(false)} disabled={bulkDeleting}>取消</ActionBtn>
              <ActionBtn type="button" variant="danger" loading={bulkDeleting} onClick={confirmBulkDelete}>
                <Trash2 className="h-3.5 w-3.5" /> 确认删除 {selectedAccounts.size} 个
              </ActionBtn>
            </div>
          </div>
        </div>
      )}

      {/* Quota Editor */}
      {isActive && quotaEditing && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-xs" onClick={() => setQuotaEditing('')}>
          <form
            onSubmit={saveQuota}
            className="w-full max-w-lg rounded-xl border border-indigo-500/30 bg-[#0e1422] p-5 shadow-2xl space-y-3"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center gap-2 text-sm font-semibold text-indigo-200">
              <Edit3 className="h-4 w-4" /> 编辑账号额度 · {activePool}/{quotaEditing}
            </div>
            <p className="text-[11px] text-slate-500">
              字段参考 cockpit-tools：used / total / remaining / period / reset_at / label / tier。留空表示不设置对应数值。
            </p>
            <div className="grid grid-cols-2 gap-3 text-xs">
              <label className="space-y-1">
                <span className="text-slate-400">已用 (used)</span>
                <input type="number" min="0" step="any" value={quotaForm.used} onChange={(e) => setQuotaForm((p) => ({ ...p, used: e.target.value }))} className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-slate-100 focus:border-cyan-500 focus:outline-none" />
              </label>
              <label className="space-y-1">
                <span className="text-slate-400">总额度 (total)</span>
                <input type="number" min="1" step="any" value={quotaForm.total} onChange={(e) => setQuotaForm((p) => ({ ...p, total: e.target.value }))} className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-slate-100 focus:border-cyan-500 focus:outline-none" />
              </label>
              <label className="space-y-1">
                <span className="text-slate-400">剩余 (remaining)</span>
                <input type="number" min="0" step="any" value={quotaForm.remaining} onChange={(e) => setQuotaForm((p) => ({ ...p, remaining: e.target.value }))} className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-slate-100 focus:border-cyan-500 focus:outline-none" />
              </label>
              <label className="space-y-1">
                <span className="text-slate-400">周期 (period)</span>
                <select value={quotaForm.period} onChange={(e) => setQuotaForm((p) => ({ ...p, period: e.target.value }))} className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-slate-100 focus:border-cyan-500 focus:outline-none">
                  <option value="monthly">monthly</option>
                  <option value="weekly">weekly</option>
                  <option value="daily">daily</option>
                  <option value="custom">custom</option>
                </select>
              </label>
              <label className="space-y-1">
                <span className="text-slate-400">重置时间戳 (reset_at)</span>
                <input type="number" step="1" value={quotaForm.reset_at} onChange={(e) => setQuotaForm((p) => ({ ...p, reset_at: e.target.value }))} className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-slate-100 focus:border-cyan-500 focus:outline-none" />
              </label>
              <label className="space-y-1">
                <span className="text-slate-400">档位 (tier)</span>
                <input type="text" value={quotaForm.tier} onChange={(e) => setQuotaForm((p) => ({ ...p, tier: e.target.value }))} className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-slate-100 focus:border-cyan-500 focus:outline-none" />
              </label>
              <label className="col-span-2 space-y-1">
                <span className="text-slate-400">标签 (label)</span>
                <input type="text" value={quotaForm.label} onChange={(e) => setQuotaForm((p) => ({ ...p, label: e.target.value }))} className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-slate-100 focus:border-cyan-500 focus:outline-none" />
              </label>
            </div>
            <div className="flex justify-end gap-2 pt-1">
              <ActionBtn type="button" onClick={() => setQuotaEditing('')} disabled={quotaSaving}>取消</ActionBtn>
              <ActionBtn type="submit" variant="primary" loading={quotaSaving}>保存额度</ActionBtn>
            </div>
          </form>
        </div>
      )}

      {/* Delete Account Confirmation */}
      {isActive && deleteTarget && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-xs" onClick={() => setDeleteTarget(null)}>
          <div
            className="w-full max-w-md rounded-xl border border-rose-500/30 bg-[#0e1422] p-5 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center gap-2 text-sm font-semibold text-rose-300">
              <Trash2 className="h-4 w-4" /> 确认删除账号
            </div>
            <p className="mt-3 text-xs text-slate-300">
              即将从 <span className="font-mono text-cyan-300">{activePool}</span> 删除账号{' '}
              <span className="font-mono text-slate-100">{deleteTarget.name}</span>
              {deleteTarget.email && deleteTarget.email !== '-' && (
                <span className="text-slate-400">（{deleteTarget.email}）</span>
              )}
              。此操作不可撤销。
            </p>
            <label className="mt-3 flex items-start gap-2 rounded-lg border border-slate-800 bg-[#090d16] p-2.5 text-[11px] text-slate-400">
              <input
                type="checkbox"
                checked={deletePurge}
                onChange={(e) => setDeletePurge(e.target.checked)}
                className="mt-0.5 h-3.5 w-3.5 rounded border-slate-600 bg-slate-800"
              />
              <span>同时归档状态记录到 <span className="font-mono text-slate-300">state/account-tombstones/</span>（用于日后追溯，默认建议勾选）</span>
            </label>
            <div className="mt-4 flex justify-end gap-2">
              <ActionBtn type="button" onClick={() => setDeleteTarget(null)}>取消</ActionBtn>
              <ActionBtn type="button" variant="danger" loading={deletingAccount === deleteTarget.name} onClick={confirmDeleteAccount}>
                <Trash2 className="h-3 w-3" /> 确认删除
              </ActionBtn>
            </div>
          </div>
        </div>
      )}

      {/* WorkBuddy Automatic Desktop Exclusive Switch Modal */}
      {isActive && checkoutModal.open && checkoutModal.account && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-xs"
          onClick={() => setCheckoutModal({ open: false, account: null, desktopHost: '', busy: false, result: null, error: '' })}
        >
          <div
            className="w-full max-w-xl rounded-xl border border-amber-500/35 bg-[#0e1422] p-5 shadow-2xl space-y-3 text-xs"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-sm font-semibold text-amber-200">
                <Monitor className="h-4 w-4" /> 一键自动导入并独占切换 WorkBuddy AI · {checkoutModal.account.name}
              </div>
              <button
                type="button"
                onClick={() => setCheckoutModal({ open: false, account: null, desktopHost: '', busy: false, result: null, error: '' })}
                className="text-slate-400 hover:text-slate-200"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-amber-200">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
              <div>
                为避免主控网关与桌面客户端双 IP/多设备并发触发 <span className="font-mono">11140</span> 封号，确认后系统会<strong>立即从 :8046 共享池暂停该号</strong>，并<strong>自动写入凭证 + device-id + 专属代理后重启切换到本机 WorkBuddy AI</strong>（无需手工导出或执行脚本）；用完点击「归还共享池」即可恢复池调度。
              </div>
            </div>

            {!checkoutModal.result ? (
              <form onSubmit={submitDesktopCheckout} className="space-y-3">
                <label className="block space-y-1">
                  <span className="text-slate-400">目标独占主机备注（已自动识别当前主机，可直接提交）</span>
                  <input
                    type="text"
                    value={checkoutModal.desktopHost}
                    onChange={(e) => setCheckoutModal((p) => ({ ...p, desktopHost: e.target.value }))}
                    placeholder="如: ThinkBook-本机 / 家里Win11台式机 / MacBook"
                    className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-slate-100 placeholder:text-slate-500 focus:border-amber-500 focus:outline-none"
                  />
                </label>
                {checkoutModal.error && <div className="text-rose-300">{checkoutModal.error}</div>}
                <div className="flex justify-end gap-2">
                  <ActionBtn
                    type="button"
                    onClick={() => setCheckoutModal({ open: false, account: null, desktopHost: '', busy: false, result: null, error: '' })}
                  >
                    取消
                  </ActionBtn>
                  <ActionBtn type="submit" variant="warning" loading={checkoutModal.busy}>
                    <Monitor className="h-3 w-3" /> 确认锁定并自动导入切换 WorkBuddy AI
                  </ActionBtn>
                </div>
              </form>
            ) : (
              <div className="space-y-3">
                <div className={`rounded-lg border px-3 py-2 ${checkoutModal.result.auto_applied ? 'border-emerald-500/35 bg-emerald-500/10 text-emerald-200' : 'border-amber-500/35 bg-amber-500/10 text-amber-200'}`}>
                  <div>
                    已锁定 <span className="font-mono">{checkoutModal.result.account}</span>（主机标记: <span className="font-mono">{checkoutModal.result.desktop_host}</span>），:8046 共享池已实时停止调度该号。
                  </div>
                  {checkoutModal.result.auto_applied ? (
                    <div className="mt-1.5 space-y-0.5 font-semibold text-emerald-100">
                      <div>
                        ✅ 已自动写入凭证与 device-id（通道: <span className="font-mono">{checkoutModal.result.apply_result?.via || 'companion'}</span> · 代理: <span className="font-mono">{checkoutModal.result.apply_result?.proxy_used || 'auto'}</span>），并重启切换 WorkBuddy AI 桌面端{checkoutModal.result.apply_result?.launched_pid ? ` (PID ${checkoutModal.result.apply_result.launched_pid})` : ''}！
                      </div>
                      {checkoutModal.result.apply_result?.email && (
                        <div className="text-[11px] font-normal text-emerald-200/90">
                          当前桌面登录身份: <span className="font-mono">{checkoutModal.result.apply_result.email}</span>
                        </div>
                      )}
                    </div>
                  ) : (
                    <div className="mt-1.5 text-[11px] text-amber-100">
                      ⚠️ 自动下发本机 WorkBuddy AI 未完成：{checkoutModal.result.companion_err || '本机 Companion (:8046)、Chrome 扩展与 ThinkBook DSH 均未就绪'}。请检查本机 <span className="font-mono">wb-gateway :8046</span> 或展开下方离线备用包手动导入。
                    </div>
                  )}
                </div>

                <details className="rounded-lg border border-slate-800 bg-[#090d16] p-2.5 text-[11px] text-slate-400">
                  <summary className="cursor-pointer select-none text-slate-300 hover:text-cyan-200">
                    离线备用：仅当切换到另一台未连 Companion/DSH 的离线电脑时使用 (.tar.gz)
                  </summary>
                  <div className="mt-2.5 space-y-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <a
                        href={checkoutModal.result.download_url}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3 py-1 font-medium text-cyan-100 hover:bg-cyan-500/25"
                      >
                        <Download className="h-3.5 w-3.5" /> 下载离线导入包 (.tar.gz)
                      </a>
                      <span>内含 <span className="font-mono">workbuddy-desktop-ai.info</span>、<span className="font-mono">device-id</span> 与双平台脚本</span>
                    </div>
                    <div className="rounded border border-slate-800/80 bg-[#070a12] p-2 font-mono text-slate-300 space-y-1">
                      <div># Linux / macOS: 解压后运行 bash apply-login.sh ，再打开 WorkBuddy AI</div>
                      <div># Windows PowerShell: 解压后运行 .\apply-login.ps1 ，再打开 WorkBuddy AI</div>
                    </div>
                  </div>
                </details>

                <div className="flex justify-end">
                  <ActionBtn
                    type="button"
                    variant="primary"
                    onClick={() => setCheckoutModal({ open: false, account: null, desktopHost: '', busy: false, result: null, error: '' })}
                  >
                    完成并关闭
                  </ActionBtn>
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {/* WorkBuddy Release Desktop Lock Modal */}
      {isActive && releaseModal.open && releaseModal.account && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-xs"
          onClick={() => setReleaseModal({ open: false, account: null, infoText: '', busy: false, error: '' })}
        >
          <form
            onSubmit={submitDesktopRelease}
            className="w-full max-w-lg rounded-xl border border-emerald-500/35 bg-[#0e1422] p-5 shadow-2xl space-y-3 text-xs"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center gap-2 text-sm font-semibold text-emerald-200">
              <Unlock className="h-4 w-4" /> 归还共享池 · {releaseModal.account.name}
            </div>
            <p className="text-slate-300">
              请确认已在 <span className="font-mono text-amber-300">{releaseModal.account.desktop_host || '外部桌面端'}</span> 上退出/关闭 WorkBuddy AI 中的该账号，随后解除桌面独占锁并恢复 :8046 共享。
            </p>
            <textarea
              rows={3}
              value={releaseModal.infoText}
              onChange={(e) => setReleaseModal((p) => ({ ...p, infoText: e.target.value }))}
              placeholder="(可选) 若桌面端刷新了凭证，可粘贴最新 workbuddy-desktop-ai.info JSON 一并回写入池"
              className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 font-mono text-[11px] text-slate-200 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
            />
            {releaseModal.error && <div className="text-rose-300">{releaseModal.error}</div>}
            <div className="flex justify-end gap-2">
              <ActionBtn
                type="button"
                onClick={() => setReleaseModal({ open: false, account: null, infoText: '', busy: false, error: '' })}
              >
                取消
              </ActionBtn>
              <ActionBtn type="submit" variant="success" loading={releaseModal.busy}>
                <Unlock className="h-3 w-3" /> 确认已退出桌面端并恢复共享
              </ActionBtn>
            </div>
          </form>
        </div>
      )}

      {/* Restart-GUI Confirmation Modal before killing live IDE processes */}
      {isActive && switchConfirmModal?.row && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-xs"
          onClick={() => setSwitchConfirmModal(null)}
        >
          <div
            className="w-full max-w-md rounded-xl border border-amber-500/45 bg-[#0e1422] p-5 shadow-2xl space-y-3 text-xs"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center gap-2 text-sm font-semibold text-amber-200">
              <AlertTriangle className="h-4 w-4 text-amber-400" />
              确认重启正在运行的 {activePool} 桌面端？
            </div>
            <p className="text-slate-300 leading-relaxed">
              检测到目标主机上共有 <span className="font-mono text-amber-300">{switchConfirmModal.runningPids.length}</span> 个{' '}
              <span className="font-mono">{activePool}</span> GUI 进程正在运行（PID: {switchConfirmModal.runningPids.slice(0, 4).join(', ')}）。
              若选择「重启生效」，将先结束这些窗口并重新启动；也可选择「仅热写凭据，稍后手动 Reload Window」。
            </p>
            <div className="flex flex-wrap justify-end gap-2 pt-1">
              <ActionBtn type="button" onClick={() => setSwitchConfirmModal(null)}>取消</ActionBtn>
              {activePool === 'antigravity' && (
                <ActionBtn
                  type="button"
                  variant="success"
                  onClick={() => {
                    const { row, target } = switchConfirmModal;
                    setSwitchConfirmModal(null);
                    performSwitchAccount(row, true, target, 'hot');
                  }}
                >
                  无感热重载（推荐·不关窗口）
                </ActionBtn>
              )}
              <ActionBtn
                type="button"
                variant="primary"
                onClick={() => {
                  const { row, target } = switchConfirmModal;
                  setSwitchConfirmModal(null);
                  performSwitchAccount(row, false, target, 'none');
                }}
              >
                仅热写凭据（不重启窗口）
              </ActionBtn>
              <ActionBtn
                type="button"
                variant="warning"
                onClick={() => {
                  const { row, target } = switchConfirmModal;
                  setSwitchConfirmModal(null);
                  performSwitchAccount(row, true, target, 'full_restart');
                }}
              >
                完整重启窗口 → {switchConfirmModal.row.name}
              </ActionBtn>
            </div>
          </div>
        </div>
      )}

      {/* Local Antigravity OAuth Login Modal */}
      {isActive && localAgyOauthModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-xs">
          <div className="w-full max-w-lg rounded-xl border border-cyan-500/40 bg-[#0e1422] p-5 shadow-2xl space-y-3 text-xs">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 text-sm font-semibold text-cyan-200">
                <LogIn className="h-4 w-4 text-cyan-400" />
                本机 Antigravity Google OAuth 登录 · {localAgyOauthModal.account}
              </div>
              <button
                type="button"
                onClick={async () => {
                  try {
                    await callCompanion(`/local/antigravity/oauth-cancel/${encodeURIComponent(localAgyOauthModal.job_id)}`, 'POST', {});
                  } catch {}
                  setLocalAgyOauthModal(null);
                }}
                className="text-slate-400 hover:text-slate-200"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="rounded-lg border border-slate-800 bg-[#090d16] p-3 space-y-1.5 text-slate-300">
              <div>目标账号: <span className="font-mono text-cyan-300">{localAgyOauthModal.expectedEmail || localAgyOauthModal.account}</span></div>
              <div>
                状态:{' '}
                <span className={localAgyOauthModal.status === 'failed' ? 'text-rose-300' : 'text-emerald-300'}>
                  {localAgyOauthModal.importing
                    ? 'OAuth 授权成功，正在自动导入 ECS/Leishen 并切换本机 Antigravity...'
                    : localAgyOauthModal.status === 'exchanging'
                      ? '正在交换 Google OAuth Refresh Token...'
                      : localAgyOauthModal.status === 'failed'
                        ? `失败: ${localAgyOauthModal.error || '未知错误'}`
                        : '等待您在当前电脑浏览器完成 Google 授权登录...'}
                </span>
              </div>
            </div>
            {localAgyOauthModal.auth_url && localAgyOauthModal.status === 'waiting_oauth' && (
              <div className="flex flex-wrap items-center gap-2">
                <a
                  href={localAgyOauthModal.auth_url}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/50 bg-cyan-500/20 px-3 py-1.5 font-medium text-cyan-100 hover:bg-cyan-500/30"
                >
                  <ExternalLink className="h-3.5 w-3.5" /> 重新打开 Google 授权页
                </a>
                <ActionBtn
                  type="button"
                  onClick={() => {
                    navigator.clipboard?.writeText(localAgyOauthModal.auth_url);
                    notify('已复制 OAuth 授权链接', 'success');
                  }}
                >
                  <Copy className="h-3 w-3" /> 复制授权链接
                </ActionBtn>
              </div>
            )}
            <div className="flex justify-end gap-2">
              <ActionBtn
                type="button"
                variant="danger"
                onClick={async () => {
                  try {
                    await callCompanion(`/local/antigravity/oauth-cancel/${encodeURIComponent(localAgyOauthModal.job_id)}`, 'POST', {});
                  } catch {}
                  setLocalAgyOauthModal(null);
                }}
              >
                取消登录
              </ActionBtn>
            </div>
          </div>
        </div>
      )}

      {/* Isolated Parallel Antigravity CLI Modal */}
      {isActive && agyIsolatedModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-xs" onClick={() => setAgyIsolatedModal(null)}>
          <div className="w-full max-w-xl rounded-xl border border-cyan-500/40 bg-[#0e1422] p-5 shadow-2xl space-y-3 text-xs" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 text-sm font-semibold text-cyan-200">
                <Terminal className="h-4 w-4 text-cyan-400" />
                并行隔离 Antigravity CLI 已就绪 · {agyIsolatedModal.account} ({agyIsolatedModal.email})
              </div>
              <button type="button" onClick={() => setAgyIsolatedModal(null)} className="text-slate-400 hover:text-slate-200">
                <X className="h-4 w-4" />
              </button>
            </div>
            <p className="text-slate-300 leading-relaxed">
              {agyIsolatedModal.terminal_launched
                ? `已在本机自动拉起独立终端 (${agyIsolatedModal.terminal_method})。该终端使用独立 HOME 并屏蔽系统 Keyring 串号，主桌面 IDE 仍保持原账号不受影响。`
                : '已在当前电脑生成独立隔离 Profile（已自动挂载您的全局 Skills 与规则，但凭据与会话完全隔离）。在任意终端粘贴下方命令即可并行运行该账号：'}
            </p>
            <div className="rounded-lg border border-slate-800 bg-[#070a12] p-3 space-y-1.5">
              <div className="flex items-center justify-between text-[11px] text-slate-400">
                <span>启动命令（可在任意终端 / IDE 内置终端直接运行）</span>
                <button
                  type="button"
                  onClick={() => {
                    navigator.clipboard?.writeText(agyIsolatedModal.copy_command);
                    notify('已复制隔离 agy 启动命令', 'success');
                  }}
                  className="text-cyan-300 hover:underline"
                >
                  复制命令
                </button>
              </div>
              <div className="font-mono text-[11px] text-emerald-300 break-all select-all">{agyIsolatedModal.copy_command}</div>
              <div className="text-[10px] text-slate-500">隔离目录: {agyIsolatedModal.profile_home}</div>
            </div>
            <div className="flex justify-end gap-2">
              <ActionBtn type="button" onClick={() => setAgyIsolatedModal(null)}>关闭</ActionBtn>
            </div>
          </div>
        </div>
      )}

      {/* Cockpit+ Hub Modal (Smart Router, Periodic Patrol, Wakeup, Switch Audit History, Batch Import/Export, Recycle Bin) */}
      {isActive && agyHubModal && (() => {
        const autoCfg = agyAutoDraft || detail?.extra?.automation || {};
        const rpol = autoCfg.router_policy || {};
        const aspol = autoCfg.auto_switch_policy || {};
        const wpol = autoCfg.wakeup_policy || {};
        const asStatus = detail?.extra?.auto_switch_status || {};
        const smartPreview = agySmartLivePreview || detail?.extra?.smart_router || {};
        const swHist = detail?.extra?.switch_history || [];
        const wkHist = detail?.extra?.wakeup_history || [];
        const patchRpol = (kv) => setAgyAutoDraft((prev) => {
          const base = prev || autoCfg;
          return { ...base, router_policy: { ...(base.router_policy || {}), ...kv } };
        });
        const patchAspol = (kv) => setAgyAutoDraft((prev) => {
          const base = prev || autoCfg;
          return { ...base, auto_switch_policy: { ...(base.auto_switch_policy || {}), ...kv } };
        });
        const patchWpol = (kv) => setAgyAutoDraft((prev) => {
          const base = prev || autoCfg;
          return { ...base, wakeup_policy: { ...(base.wakeup_policy || {}), ...kv } };
        });
        const savedAutoCfg = detail?.extra?.automation || {};
        const hasUnsavedStrategy = Boolean(agyAutoDraft && JSON.stringify(agyAutoDraft) !== JSON.stringify(savedAutoCfg));
        const liveQ = asStatus?.live_quotas || null;
        const guardState = !aspol.enabled
          ? 'disabled'
          : (asStatus?.daemon_state === 'none_available' || asStatus?.last_action === 'none_available'
            ? 'none_available'
            : (asStatus?.daemon_state || 'monitoring'));
        const guardBadgeTxt = guardState === 'disabled'
          ? '未开启'
          : (guardState === 'none_available'
            ? '已触发 · 无达标候选'
            : (guardState === 'waiting_idle' ? '等待对话空闲' : '监控中'));
        const guardBadgeCls = guardState === 'disabled'
          ? 'bg-slate-800 text-slate-300'
          : (guardState === 'none_available'
            ? 'bg-amber-500/20 text-amber-200 border border-amber-500/45'
            : 'bg-emerald-500/20 text-emerald-200 border border-emerald-500/40');
        const famNow = String(rpol.family || 'both');
        const geminiDim = famNow === 'claude' ? 'opacity-50' : '';
        const claudeDim = famNow === 'gemini' ? 'opacity-50' : '';
        return (
          <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-xs p-4" onClick={() => setAgyHubModal(null)}>
            <div className="w-full max-w-3xl max-h-[88vh] overflow-y-auto rounded-xl border border-cyan-500/40 bg-[#0e1422] p-4 shadow-2xl space-y-3 text-xs" onClick={(e) => e.stopPropagation()}>
              <div className="flex items-center justify-between gap-2 border-b border-slate-800 pb-2.5">
                <div className="flex items-center gap-2 text-sm font-semibold text-cyan-200">
                  <Sparkles className="h-4 w-4 text-cyan-400" />
                  Antigravity 智慧调度
                </div>
                <button type="button" onClick={() => setAgyHubModal(null)} className="text-slate-400 hover:text-slate-200">
                  <X className="h-4 w-4" />
                </button>
              </div>

              <div className="flex flex-wrap gap-1.5">
                {[
                  ['strategy', '自动切号 & 阈值'],
                  ['usage7d', '7天统计'],
                  ['wakeup', '5h 预热'],
                  ['history', '切号记录'],
                  ['transfer', '导入导出'],
                  ['recycle', `回收站 (${detail?.extra?.recycle_bin_count ?? agyRecycleItems.length})`],
                ].map(([tid, tlbl]) => (
                  <button
                    key={tid}
                    type="button"
                    onClick={() => openAgyHub(tid)}
                    className={`rounded-lg border px-2.5 py-1 font-medium ${
                      agyHubModal === tid
                        ? 'border-cyan-500/60 bg-cyan-500/20 text-cyan-100'
                        : 'border-slate-800 bg-[#090d16] text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    {tlbl}
                  </button>
                ))}
              </div>

              {agyHubModal === 'strategy' && (
                <div className="space-y-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-[#090d16] px-3 py-2 text-[11px]">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-slate-400">本机:</span>
                      <span className="font-mono font-semibold text-cyan-200">{asStatus?.active_account || asStatus?.active_email || '-'}</span>
                      <span className={`rounded px-2 py-0.5 text-[10px] font-medium ${guardBadgeCls}`}>{guardBadgeTxt}</span>
                      {liveQ?.reachable && (
                        <span className="tabular-nums text-slate-300">
                          {liveQ?.gemini?.present ? `G:${liveQ.gemini.pct}%` : ''}
                          {liveQ?.claude?.present ? ` C:${liveQ.claude.pct}%` : ''}
                        </span>
                      )}
                      {asStatus?.last_check_at && <span className="text-slate-500">{fmtTs(asStatus.last_check_at)}</span>}
                    </div>
                    <span className="text-slate-400">触发: 剩余 &lt; 阈值 或 0% / 429</span>
                  </div>

                  <div className="rounded-lg border border-emerald-500/30 bg-[#090d16] p-3 space-y-2.5">
                    <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
                      <label className="inline-flex items-center gap-1.5 font-semibold text-emerald-200">
                        <input
                          type="checkbox"
                          disabled={agyBusyKey === 'save_auto'}
                          checked={Boolean(aspol.enabled ?? false)}
                          onChange={(e) => {
                            const nextEnabled = e.target.checked;
                            const base = agyAutoDraft || autoCfg;
                            const nextDraft = {
                              ...base,
                              auto_switch_policy: { ...(base.auto_switch_policy || {}), enabled: nextEnabled },
                            };
                            setAgyAutoDraft(nextDraft);
                            saveAgyAutomationDraft(nextDraft, nextEnabled ? '✅ 已开启自动切号' : '⏸ 已关闭自动切号');
                          }}
                          className="accent-emerald-500"
                        />
                        开启自动切号
                      </label>
                      <label className="inline-flex items-center gap-1 text-slate-300">
                        间隔
                        <input
                          type="number"
                          min={1}
                          max={60}
                          value={aspol.check_interval_minutes ?? 3}
                          onChange={(e) => patchAspol({ check_interval_minutes: Math.max(1, Number(e.target.value || 3)) })}
                          className="w-12 rounded border border-slate-700 bg-[#0e1422] px-1.5 py-0.5 text-center text-slate-100"
                        />
                        分
                      </label>
                      <label className="inline-flex items-center gap-1.5 text-cyan-200">
                        <input
                          type="checkbox"
                          checked={Boolean(aspol.wait_idle ?? true)}
                          onChange={(e) => patchAspol({ wait_idle: e.target.checked })}
                          className="accent-cyan-500"
                        />
                        等对话空闲
                      </label>
                      <label className="inline-flex items-center gap-1.5 text-amber-200">
                        <input
                          type="checkbox"
                          checked={Boolean(aspol.on_quota_error ?? true)}
                          onChange={(e) => patchAspol({ on_quota_error: e.target.checked })}
                          className="accent-amber-500"
                        />
                        429/0% 立即切
                      </label>
                      <label className="inline-flex items-center gap-1.5 text-emerald-200">
                        <input
                          type="checkbox"
                          checked={Boolean(aspol.resume_interrupted ?? true)}
                          onChange={(e) => patchAspol({ resume_interrupted: e.target.checked })}
                          className="accent-emerald-500"
                        />
                        切后自动续跑
                      </label>
                    </div>

                    <div className="border-t border-slate-800/80 pt-2.5 space-y-2">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-semibold text-slate-200">切号阈值 (%)</span>
                        <span className="text-[11px] text-slate-400">当前号低于即切（新号需 ≥ 此值）</span>
                      </div>
                      <div className="grid grid-cols-2 sm:grid-cols-5 gap-2">
                        <label className="block text-slate-400 col-span-2 sm:col-span-1">
                          监控模型
                          <select
                            value={famNow}
                            onChange={(e) => patchRpol({ family: e.target.value })}
                            className="mt-1 w-full rounded border border-slate-700 bg-[#0e1422] px-2 py-1 text-slate-100"
                          >
                            <option value="gemini">仅 Gemini</option>
                            <option value="claude">仅 Claude</option>
                            <option value="both">G+C 双达标</option>
                            <option value="any">G/C 任一达标</option>
                          </select>
                        </label>
                        <label className={`block text-slate-400 ${geminiDim}`}>
                          Gemini 5h &lt; %
                          <input
                            type="number"
                            min={0}
                            max={100}
                            value={rpol.gemini_5h_threshold ?? 10}
                            onChange={(e) => patchRpol({ gemini_5h_threshold: e.target.value === '' ? 0 : Number(e.target.value) })}
                            className="mt-1 w-full rounded border border-slate-700 bg-[#0e1422] px-2 py-1 text-slate-100"
                          />
                        </label>
                        <label className={`block text-slate-400 ${geminiDim}`}>
                          Gemini 周 &lt; %
                          <input
                            type="number"
                            min={0}
                            max={100}
                            value={rpol.gemini_weekly_threshold ?? 5}
                            onChange={(e) => patchRpol({ gemini_weekly_threshold: e.target.value === '' ? 0 : Number(e.target.value) })}
                            className="mt-1 w-full rounded border border-slate-700 bg-[#0e1422] px-2 py-1 text-slate-100"
                          />
                        </label>
                        <label className={`block text-slate-400 ${claudeDim}`}>
                          Claude 5h &lt; %
                          <input
                            type="number"
                            min={0}
                            max={100}
                            value={rpol.claude_5h_threshold ?? 10}
                            onChange={(e) => patchRpol({ claude_5h_threshold: e.target.value === '' ? 0 : Number(e.target.value) })}
                            className="mt-1 w-full rounded border border-slate-700 bg-[#0e1422] px-2 py-1 text-slate-100"
                          />
                        </label>
                        <label className={`block text-slate-400 ${claudeDim}`}>
                          Claude 周 &lt; %
                          <input
                            type="number"
                            min={0}
                            max={100}
                            value={rpol.claude_weekly_threshold ?? 5}
                            onChange={(e) => patchRpol({ claude_weekly_threshold: e.target.value === '' ? 0 : Number(e.target.value) })}
                            className="mt-1 w-full rounded border border-slate-700 bg-[#0e1422] px-2 py-1 text-slate-100"
                          />
                        </label>
                      </div>
                    </div>
                  </div>

                  <div className="rounded-lg border border-slate-800 bg-[#090d16] p-3 space-y-2.5">
                    <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5">
                      <label className="inline-flex items-center gap-1.5 text-cyan-200">
                        <input
                          type="checkbox"
                          checked={Boolean(rpol.require_paid_pro_4lines ?? true)}
                          onChange={(e) => patchRpol({ require_paid_pro_4lines: e.target.checked })}
                          className="accent-cyan-500"
                        />
                        仅 Pro 四线
                      </label>
                      <label className="inline-flex items-center gap-1.5 text-slate-300">
                        <input
                          type="checkbox"
                          checked={Boolean(rpol.include_ultra ?? false)}
                          onChange={(e) => patchRpol({ include_ultra: e.target.checked })}
                          className="accent-indigo-500"
                        />
                        含 Ultra 四线
                      </label>
                      <label className="inline-flex items-center gap-1.5 text-amber-200">
                        <input
                          type="checkbox"
                          checked={Boolean(rpol.block_weekly_trap ?? true)}
                          onChange={(e) => patchRpol({ block_weekly_trap: e.target.checked })}
                          className="accent-amber-500"
                        />
                        禁周限 0%
                      </label>
                      <label className="inline-flex items-center gap-1.5 text-emerald-200">
                        <input
                          type="checkbox"
                          checked={Boolean(rpol.weekly_reset_first ?? false)}
                          onChange={(e) => patchRpol({ weekly_reset_first: e.target.checked })}
                          className="accent-emerald-500"
                        />
                        周重置优先
                      </label>
                    </div>

                    {(() => {
                      const customGroups = Array.isArray(detail?.extra?.custom_groups) ? detail.extra.custom_groups : [];
                      const curAllowed = Array.isArray(rpol.allowed_groups) ? rpol.allowed_groups : [];
                      const curBlocked = Array.isArray(rpol.blocked_groups) ? rpol.blocked_groups : ['dead账号', '需要修复'];
                      const ungroupedCount = (detail?.accounts || []).filter((x) => !x.custom_group).length;
                      const groupNamesAll = Array.from(new Set([
                        ...customGroups.map((g) => g.name),
                        ...curAllowed.filter((g) => g !== '__ungrouped__'),
                        ...curBlocked,
                      ])).filter(Boolean);

                      const applyGroupChanges = (nextAllowed, nextBlocked, toastTxt) => {
                        const base = agyAutoDraft || autoCfg;
                        const nextRpol = {
                          ...(base.router_policy || {}),
                          allowed_groups: nextAllowed,
                          blocked_groups: nextBlocked,
                        };
                        const nextDraft = { ...base, router_policy: nextRpol };
                        setAgyAutoDraft(nextDraft);
                        previewAgyRouterPolicy(nextRpol);
                        saveAgyAutomationDraft(nextDraft, toastTxt);
                      };

                      return (
                        <div className="space-y-2 border-t border-slate-800/80 pt-2">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="text-cyan-200 font-medium mr-1">允许分组:</span>
                            <button
                              type="button"
                              disabled={agyBusyKey === 'save_auto'}
                              onClick={() => applyGroupChanges([], curBlocked, '✅ 已恢复全部非屏蔽分组')}
                              className={`rounded border px-2 py-0.5 text-[11px] transition ${
                                curAllowed.length === 0
                                  ? 'border-cyan-500/60 bg-cyan-500/20 text-cyan-100 font-medium'
                                  : 'border-slate-700 bg-[#0e1422] text-slate-400 hover:text-slate-200'
                              }`}
                            >
                              {curAllowed.length === 0 ? '✓ 全部非屏蔽' : '全部非屏蔽'}
                            </button>
                            {groupNamesAll.map((gName) => {
                              const cnt = customGroups.find((g) => g.name === gName)?.count;
                              const isAllowed = curAllowed.includes(gName);
                              const isDeadLike = String(gName).toLowerCase().includes('dead') || gName === '需要修复';
                              return (
                                <button
                                  key={`allow:${gName}`}
                                  type="button"
                                  disabled={agyBusyKey === 'save_auto'}
                                  onClick={() => {
                                    const nextAllowed = isAllowed
                                      ? curAllowed.filter((x) => x !== gName)
                                      : [...curAllowed, gName];
                                    const nextBlocked = isAllowed
                                      ? curBlocked
                                      : curBlocked.filter((b) => String(b).trim().toLowerCase() !== String(gName).trim().toLowerCase());
                                    const lbl = nextAllowed.length > 0
                                      ? `✅ 仅选分组：${nextAllowed.map((g) => (g === '__ungrouped__' ? '未分组' : g)).join('、')}`
                                      : '✅ 已恢复全部非屏蔽分组';
                                    applyGroupChanges(nextAllowed, nextBlocked, lbl);
                                  }}
                                  className={`rounded border px-2 py-0.5 text-[11px] transition ${
                                    isAllowed
                                      ? 'border-emerald-500/65 bg-emerald-500/20 text-emerald-100 font-medium'
                                      : (isDeadLike
                                        ? 'border-slate-800 bg-[#090d16] text-slate-500 hover:border-slate-600'
                                        : 'border-slate-700 bg-[#0e1422] text-slate-300 hover:border-cyan-500/50 hover:text-cyan-200')
                                  }`}
                                >
                                  {isAllowed ? `✓ ${gName}` : gName}{cnt !== undefined ? ` (${cnt})` : ''}
                                </button>
                              );
                            })}
                            <button
                              type="button"
                              disabled={agyBusyKey === 'save_auto'}
                              onClick={() => {
                                const isAllowed = curAllowed.includes('__ungrouped__');
                                const nextAllowed = isAllowed
                                  ? curAllowed.filter((x) => x !== '__ungrouped__')
                                  : [...curAllowed, '__ungrouped__'];
                                applyGroupChanges(nextAllowed, curBlocked, nextAllowed.length > 0 ? '✅ 已更新允许分组' : '✅ 已恢复全部非屏蔽分组');
                              }}
                              className={`rounded border px-2 py-0.5 text-[11px] transition ${
                                curAllowed.includes('__ungrouped__')
                                  ? 'border-emerald-500/65 bg-emerald-500/20 text-emerald-100 font-medium'
                                  : 'border-slate-700 bg-[#0e1422] text-slate-400 hover:text-slate-200'
                              }`}
                            >
                              {curAllowed.includes('__ungrouped__') ? '✓ 未分组' : '未分组'} ({ungroupedCount})
                            </button>
                          </div>

                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="text-rose-200 font-medium mr-1">排除分组:</span>
                            {groupNamesAll.map((gName) => {
                              const isBlocked = curBlocked.some((b) => String(b).trim().toLowerCase() === String(gName).trim().toLowerCase());
                              return (
                                <button
                                  key={`block:${gName}`}
                                  type="button"
                                  disabled={agyBusyKey === 'save_auto'}
                                  onClick={() => {
                                    const nextBlocked = isBlocked
                                      ? curBlocked.filter((b) => String(b).trim().toLowerCase() !== String(gName).trim().toLowerCase())
                                      : [...curBlocked, gName];
                                    const nextAllowed = isBlocked
                                      ? curAllowed
                                      : curAllowed.filter((x) => x !== gName);
                                    applyGroupChanges(
                                      nextAllowed,
                                      nextBlocked,
                                      isBlocked ? `✅ 已移出排除: ${gName}` : `✅ 已排除: ${gName}`,
                                    );
                                  }}
                                  className={`rounded border px-2 py-0.5 text-[11px] transition ${
                                    isBlocked
                                      ? 'border-rose-500/60 bg-rose-500/20 text-rose-200'
                                      : 'border-slate-700 bg-[#0e1422] text-slate-400 hover:text-slate-200'
                                  }`}
                                >
                                  {isBlocked ? `✕ ${gName}` : gName}
                                </button>
                              );
                            })}
                          </div>
                        </div>
                      );
                    })()}

                    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/80 pt-2">
                      <div className="flex flex-wrap items-center gap-2.5 text-[11px] text-slate-300">
                        <label className="inline-flex items-center gap-1.5">
                          <input
                            type="checkbox"
                            checked={Boolean(autoCfg.auto_refresh_enabled ?? true)}
                            onChange={(e) => setAgyAutoDraft((p) => ({ ...(p || autoCfg), auto_refresh_enabled: e.target.checked }))}
                            className="accent-cyan-500"
                          />
                          后台刷额度
                        </label>
                        <label className="inline-flex items-center gap-1">
                          每
                          <input
                            type="number"
                            min={5}
                            max={720}
                            value={autoCfg.auto_refresh_minutes ?? 30}
                            onChange={(e) => setAgyAutoDraft((p) => ({ ...(p || autoCfg), auto_refresh_minutes: Number(e.target.value || 30) }))}
                            className="w-12 rounded border border-slate-700 bg-[#0e1422] px-1.5 py-0.5 text-center text-slate-100"
                          />
                          分
                        </label>
                        <select
                          value={autoCfg.auto_refresh_scope || 'ok_and_cooldown'}
                          onChange={(e) => setAgyAutoDraft((p) => ({ ...(p || autoCfg), auto_refresh_scope: e.target.value }))}
                          className="rounded border border-slate-700 bg-[#0e1422] px-2 py-0.5 text-slate-100"
                        >
                          <option value="ok_and_cooldown">仅有效/冷却</option>
                          <option value="all_enabled">全部启用号</option>
                        </select>
                      </div>
                      <div className="flex items-center gap-2">
                        <ActionBtn
                          variant={hasUnsavedStrategy ? 'warning' : 'primary'}
                          loading={agyBusyKey === 'save_auto'}
                          onClick={() => {
                            saveAgyAutomationDraft();
                            if (agyAutoDraft?.router_policy) previewAgyRouterPolicy(agyAutoDraft.router_policy);
                          }}
                        >
                          {hasUnsavedStrategy ? '保存设置 *' : '保存设置'}
                        </ActionBtn>
                        <ActionBtn loading={agyBusyKey === 'smart:server'} onClick={() => runSmartPickAgy('server', rpol.family || '')}>
                          切最优号到服务器
                        </ActionBtn>
                      </div>
                    </div>
                  </div>

                  <div className="rounded-lg border border-slate-800 bg-[#090d16] p-3 space-y-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-semibold text-slate-200">
                        实时候选 Top {Math.min(6, (smartPreview.candidates || []).length)}
                      </span>
                      <span className="text-[11px] text-slate-400">
                        达标 {(smartPreview.candidates || []).length} · 过滤 {smartPreview.skipped_count ?? 0}
                      </span>
                    </div>
                    {(smartPreview.candidates || []).length === 0 ? (
                      <div className="rounded border border-amber-500/35 bg-amber-950/20 px-3 py-2 text-[11px] text-amber-200 flex flex-wrap items-center justify-between gap-2">
                        <div>
                          <div>暂无达标候选，所以触发自动切号时也会跳过。</div>
                          {(smartPreview.skipped || []).length > 0 && (
                            <div className="text-[10px] text-amber-300/80 mt-0.5">
                              过滤示例：{(smartPreview.skipped || []).slice(0, 4).map((s) => `${s.account}(${s.reason})`).join(' · ')}
                            </div>
                          )}
                        </div>
                        {(rpol.blocked_groups || []).includes('自己的账号') && (
                          <ActionBtn
                            size="xs"
                            variant="warning"
                            onClick={() => {
                              const base = agyAutoDraft || autoCfg;
                              const nextBlocked = (base.router_policy?.blocked_groups || []).filter((x) => x !== '自己的账号');
                              const nextRpol = { ...(base.router_policy || {}), blocked_groups: nextBlocked };
                              const nextDraft = { ...base, router_policy: nextRpol };
                              setAgyAutoDraft(nextDraft);
                              previewAgyRouterPolicy(nextRpol);
                              saveAgyAutomationDraft(nextDraft, '✅ 已解除「自己的账号」排除');
                            }}
                          >
                            放行「自己的账号」
                          </ActionBtn>
                        )}
                      </div>
                    ) : (
                      (smartPreview.candidates || []).slice(0, 6).map((c, idx) => (
                        <div key={c.account} className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-800/80 bg-[#070a12] px-2.5 py-1.5">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="font-mono font-semibold text-cyan-300">#{idx + 1} {c.account}</span>
                            <span className="text-slate-300">{c.email}</span>
                            {c.tier && <span className="rounded bg-indigo-500/20 px-1.5 py-0.2 text-[10px] text-indigo-200">{c.tier}</span>}
                            {c.custom_group && <span className="rounded bg-slate-800 px-1.5 py-0.2 text-[10px] text-slate-300">{c.custom_group}</span>}
                          </div>
                          <div className="flex items-center gap-3 text-[11px] tabular-nums">
                            <span className="text-emerald-300">G: {c.gemini_5h ?? '-'}% / 周 {c.gemini_weekly ?? '-'}%</span>
                            {c.claude_weekly !== null && c.claude_weekly !== undefined && (
                              <span className="text-cyan-300">C: {c.claude_5h ?? '-'}% / 周 {c.claude_weekly ?? '-'}%</span>
                            )}
                            <span className="rounded bg-amber-500/15 px-1.5 py-0.2 text-amber-200">
                              {c.score}分{c.urgency_bonus > 0 ? ` (+${c.urgency_bonus})` : ''}
                            </span>
                          </div>
                        </div>
                      ))
                    )}
                  </div>
                </div>
              )}

              {agyHubModal === 'wakeup' && (
                <div className="space-y-3">
                  <div className="rounded-lg border border-slate-800 bg-[#090d16] p-3 space-y-2.5">
                    <div className="font-semibold text-slate-200">每日定时唤醒（提前触发 5h 重置计时器，上班即享快重置周期）</div>
                    <div className="flex flex-wrap items-center gap-4">
                      <label className="inline-flex items-center gap-1.5 text-emerald-200">
                        <input
                          type="checkbox"
                          checked={Boolean(wpol.enabled)}
                          onChange={(e) => patchWpol({ enabled: e.target.checked })}
                          className="accent-emerald-500"
                        />
                        启用每日定时自动唤醒
                      </label>
                      <label className="inline-flex items-center gap-1.5 text-slate-300">
                        每日时间点(逗号分隔 HH:MM):
                        <input
                          type="text"
                          value={(wpol.times || ['08:30', '13:45']).join(', ')}
                          onChange={(e) => patchWpol({ times: e.target.value.split(',').map((s) => s.trim()).filter(Boolean) })}
                          className="w-44 rounded border border-slate-700 bg-[#0e1422] px-2 py-1 font-mono text-slate-100"
                        />
                      </label>
                      <label className="inline-flex items-center gap-1.5 text-slate-300">
                        <input
                          type="checkbox"
                          checked={Boolean(wpol.on_5h_reset_idle ?? true)}
                          onChange={(e) => patchWpol({ on_5h_reset_idle: e.target.checked })}
                          className="accent-cyan-500"
                        />
                        仅唤醒 5h 尚未开始倒计时的满额号（零额外损耗）
                      </label>
                      <label className="inline-flex items-center gap-1.5 text-slate-300">
                        限定分组(逗号分隔，留空不限):
                        <input
                          type="text"
                          value={(wpol.target_groups || []).join(', ')}
                          onChange={(e) => patchWpol({ target_groups: e.target.value.split(',').map((s) => s.trim()).filter(Boolean) })}
                          placeholder="例如: 自己的账号, 21元shared"
                          className="w-52 rounded border border-slate-700 bg-[#0e1422] px-2 py-1 text-slate-100"
                        />
                      </label>
                    </div>
                    <div className="flex justify-end gap-2">
                      <ActionBtn variant="primary" loading={agyBusyKey === 'save_auto'} onClick={() => saveAgyAutomationDraft()}>
                        保存唤醒配置
                      </ActionBtn>
                      <ActionBtn variant="success" loading={agyBusyKey === 'wake:__batch__'} onClick={() => triggerAgyWakeup(null)}>
                        立即唤醒所有符合条件账号
                      </ActionBtn>
                    </div>
                  </div>
                  <div className="rounded-lg border border-slate-800 bg-[#090d16] p-3 space-y-1.5">
                    <div className="font-semibold text-slate-200">最近唤醒执行记录 ({wkHist.length})</div>
                    {wkHist.length === 0 ? (
                      <div className="text-slate-500">暂无唤醒记录</div>
                    ) : wkHist.map((h, i) => (
                      <div key={i} className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-800/70 bg-[#070a12] px-2.5 py-1 text-[11px]">
                        <div>
                          <span className={h.ok ? 'text-emerald-300 font-semibold' : 'text-rose-300 font-semibold'}>{h.ok ? '✓' : '✗'} {h.account}</span>
                          <span className="ml-2 text-slate-400">{h.email}</span>
                          <span className="ml-2 text-slate-500">[{h.trigger}]</span>
                        </div>
                        <div className="text-slate-400">
                          {h.duration_ms}ms · {h.ok ? `回复: ${h.reply}` : h.error} · {fmtTs(h.ts)}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {agyHubModal === 'usage7d' && (() => {
                const uSum = detail?.extra?.usage_7d_summary || {};
                const rankedRows = [...(detail?.accounts || [])].sort((ra, rb) => {
                  const ua = ra.usage_7d || {};
                  const ub = rb.usage_7d || {};
                  return (
                    Number(ub.used_pct_7d || 0) - Number(ua.used_pct_7d || 0)
                    || Number(ub.mounted_sec_7d || 0) - Number(ua.mounted_sec_7d || 0)
                    || Number(ub.switches_7d || 0) - Number(ua.switches_7d || 0)
                  );
                });
                return (
                  <div className="rounded-lg border border-slate-800 bg-[#090d16] p-3 space-y-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <div className="font-semibold text-slate-100">近 7 天每账号我的使用时长与额度消耗排行（严格仅统计最近 7 天）</div>
                        <div className="text-[11px] text-slate-400 mt-0.5">
                          已用 {uSum.used_accounts_7d ?? 0}/{uSum.total_accounts ?? rankedRows.length} 号 · 7d闲置有效 {uSum.unused_valid_accounts_7d ?? 0} 号 ·
                          累计挂载 {fmtUsageDur7d(uSum.total_mounted_sec_7d)}（活跃消耗 {fmtUsageDur7d(uSum.total_active_sec_7d)}）·
                          我的周额度累计消耗 {Number(uSum.total_my_used_pct_7d || 0).toFixed(1)}%（折合 {Number(uSum.equivalent_accounts_used_7d || 0).toFixed(2)} 个满额周号）
                        </div>
                      </div>
                    </div>
                    <div className="max-h-[52vh] overflow-y-auto rounded border border-slate-800">
                      <table className="w-full text-left text-[11px] tabular-nums">
                        <thead className="sticky top-0 bg-[#0b111e] text-slate-400 border-b border-slate-800">
                          <tr>
                            <th className="px-2.5 py-2">账号 / 分组</th>
                            <th className="px-2.5 py-2">7d挂载时长 (占比)</th>
                            <th className="px-2.5 py-2">活跃耗额时段</th>
                            <th className="px-2.5 py-2">我的周耗额 (占池消耗)</th>
                            <th className="px-2.5 py-2">G周 / C周 / 5h累计</th>
                            <th className="px-2.5 py-2">切号 / 对话</th>
                            <th className="px-2.5 py-2">外部/同源扣减</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-800/70">
                          {rankedRows.map((r) => {
                            const u = r.usage_7d || {};
                            const extTot = Math.max(
                              Number(u.peer_gw_used_pct || 0) + Number(u.ext_gw_used_pct || 0),
                              Number(u.peer_cw_used_pct || 0) + Number(u.ext_cw_used_pct || 0),
                            );
                            return (
                              <tr key={r.name} className={u.used_in_7d ? 'bg-cyan-500/[0.03]' : 'opacity-60'}>
                                <td className="px-2.5 py-1.5">
                                  <div className="font-mono font-medium text-slate-100">
                                    {r.name}
                                    {r.custom_group && (
                                      <span className="ml-1.5 rounded bg-slate-800 px-1 py-0.2 font-sans text-[10px] text-slate-300">
                                        {r.custom_group}
                                      </span>
                                    )}
                                  </div>
                                  <div className="text-[10px] text-slate-500 truncate max-w-[170px]">{r.email}</div>
                                </td>
                                <td className="px-2.5 py-1.5 text-cyan-300 font-medium">
                                  {fmtUsageDur7d(u.mounted_sec_7d)}
                                  {Number(u.time_share_pct_7d || 0) > 0 && (
                                    <span className="ml-1 text-[10px] text-slate-400">({Number(u.time_share_pct_7d).toFixed(1)}%)</span>
                                  )}
                                </td>
                                <td className="px-2.5 py-1.5 text-slate-300">{fmtUsageDur7d(u.active_sec_7d)}</td>
                                <td className="px-2.5 py-1.5">
                                  <span className={Number(u.used_pct_7d || 0) > 0 ? 'text-emerald-300 font-semibold' : 'text-slate-500'}>
                                    {Number(u.used_pct_7d || 0).toFixed(1)}%
                                  </span>
                                  {Number(u.quota_share_pct_7d || 0) > 0 && (
                                    <span className="ml-1 text-[10px] text-slate-400">({Number(u.quota_share_pct_7d).toFixed(1)}%)</span>
                                  )}
                                </td>
                                <td className="px-2.5 py-1.5 text-[10px] text-slate-300">
                                  G {Number(u.my_gw_used_pct || 0).toFixed(1)}%
                                  {u.my_cw_used_pct !== null && u.my_cw_used_pct !== undefined ? ` / C ${Number(u.my_cw_used_pct).toFixed(1)}%` : ''}
                                  {` / 5h ${Number(u.my_g5_used_pct || 0).toFixed(0)}%`}
                                </td>
                                <td className="px-2.5 py-1.5 text-slate-300">
                                  {u.switches_7d || 0}次{(u.turns_7d || 0) > 0 ? ` · ${u.turns_7d}轮` : ''}
                                </td>
                                <td className="px-2.5 py-1.5 text-[10px]">
                                  {extTot > 0.1 ? <span className="text-amber-300">-{extTot.toFixed(1)}%</span> : <span className="text-slate-600">-</span>}
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  </div>
                );
              })()}

              {agyHubModal === 'history' && (
                <div className="rounded-lg border border-slate-800 bg-[#090d16] p-3 space-y-2">
                  <div className="flex items-center justify-between">
                    <span className="font-semibold text-slate-200">本机 / 服务器切号审计时间线 ({swHist.length})</span>
                    {swHist.length > 0 && (
                      <ActionBtn
                        variant="danger"
                        onClick={async () => {
                          await apiFetch('/api/pools/antigravity/switch-history', { method: 'DELETE' });
                          notify('已清空切号记录', 'success');
                          await loadPool('antigravity');
                        }}
                      >
                        清空记录
                      </ActionBtn>
                    )}
                  </div>
                  {swHist.length === 0 ? (
                    <div className="text-slate-500">暂无切号历史</div>
                  ) : swHist.map((it) => (
                    <div key={it.id} className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-800/80 bg-[#070a12] px-2.5 py-1.5 text-[11px]">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className={it.ok ? 'text-emerald-300 font-mono font-semibold' : 'text-amber-300 font-mono'}>{it.account}</span>
                        <span className="text-slate-300">{it.email}</span>
                        <span className="rounded bg-cyan-500/15 px-1.5 py-0.2 text-[10px] text-cyan-200">{it.target}</span>
                        {it.reload_mode && <span className="rounded bg-slate-800 px-1.5 py-0.2 text-[10px] text-slate-300">{it.reload_mode}</span>}
                        <span className="text-slate-500">({it.trigger})</span>
                      </div>
                      <div className="text-slate-400">{it.note} · {fmtTs(it.ts)}</div>
                    </div>
                  ))}
                </div>
              )}

              {agyHubModal === 'transfer' && (
                <div className="space-y-3">
                  <div className="rounded-lg border border-slate-800 bg-[#090d16] p-3 space-y-2">
                    <div className="font-semibold text-slate-200">1. 导出备份（兼容 Cockpit v2 JSON 结构，无需保留 Cockpit 客户端）</div>
                    <div className="flex flex-wrap gap-2">
                      <ActionBtn variant="primary" loading={agyBusyKey === 'export'} onClick={() => downloadAgyExport(false)}>
                        <Download className="h-3.5 w-3.5" /> 导出脱敏账号与额度清单 (不含密钥)
                      </ActionBtn>
                      <ActionBtn variant="warning" loading={agyBusyKey === 'export'} onClick={() => downloadAgyExport(true)}>
                        <KeyRound className="h-3.5 w-3.5" /> 导出完整迁移包 (含 Refresh Token)
                      </ActionBtn>
                    </div>
                  </div>
                  <div className="rounded-lg border border-slate-800 bg-[#090d16] p-3 space-y-2">
                    <div className="font-semibold text-slate-200">2. 批量导入（支持 Cockpit JSON / 单账号 JSON / 每行一条 RefreshToken 或 email----rt）</div>
                    <textarea
                      rows={5}
                      value={agyBatchImportText}
                      onChange={(e) => setAgyBatchImportText(e.target.value)}
                      placeholder={'粘贴 Cockpit accounts.json / antigravity.json，或每行一条:\nuser@gmail.com----1//0g...\n1//0e...'}
                      className="w-full rounded-lg border border-slate-700 bg-[#070a12] p-2.5 font-mono text-[11px] text-slate-200"
                    />
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <input
                        type="text"
                        value={agyBatchImportGroup}
                        onChange={(e) => setAgyBatchImportGroup(e.target.value)}
                        placeholder="可选：导入后自动归入分组（如 g2g）"
                        className="w-64 rounded border border-slate-700 bg-[#070a12] px-2.5 py-1 text-slate-100"
                      />
                      <ActionBtn variant="success" loading={agyBusyKey === 'batch_import'} onClick={submitAgyBatchImport}>
                        <Upload className="h-3.5 w-3.5" /> 立即验证并批量入池
                      </ActionBtn>
                    </div>
                  </div>
                </div>
              )}

              {agyHubModal === 'recycle' && (
                <div className="rounded-lg border border-slate-800 bg-[#090d16] p-3 space-y-2">
                  <div className="font-semibold text-slate-200">软删除回收站（完整保留 OAuth Token、状态与历史配额，随时一键还原）</div>
                  {agyRecycleItems.length === 0 ? (
                    <div className="text-slate-500">回收站为空</div>
                  ) : agyRecycleItems.map((it) => (
                    <div key={it.recycle_id} className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-800 bg-[#070a12] px-3 py-2">
                      <div>
                        <span className="font-mono font-semibold text-cyan-300">{it.account}</span>
                        <span className="ml-2 text-slate-200">{it.email}</span>
                        {it.tier && <span className="ml-2 rounded bg-indigo-500/20 px-1.5 py-0.2 text-[10px] text-indigo-200">{it.tier}</span>}
                        {it.custom_group && <span className="ml-2 rounded bg-slate-800 px-1.5 py-0.2 text-[10px] text-slate-300">{it.custom_group}</span>}
                        <div className="text-[10px] text-slate-500">删除于 {fmtTs(it.deleted_at)} · Token: {it.has_token ? '已封存' : '无'}</div>
                      </div>
                      <div className="flex gap-2">
                        <ActionBtn
                          variant="success"
                          onClick={async () => {
                            await apiFetch(`/api/pools/antigravity/recycle-bin/${encodeURIComponent(it.recycle_id)}/restore`, { method: 'POST' });
                            notify(`✅ 已还原账号 ${it.account} (${it.email})`, 'success');
                            await openAgyHub('recycle');
                            await loadPool('antigravity');
                            onRefreshOverview();
                          }}
                        >
                          <RotateCcw className="h-3 w-3" /> 无损还原
                        </ActionBtn>
                        <ActionBtn
                          variant="danger"
                          onClick={async () => {
                            await apiFetch(`/api/pools/antigravity/recycle-bin/${encodeURIComponent(it.recycle_id)}`, { method: 'DELETE' });
                            notify(`已永久清理回收站项 ${it.account}`, 'info');
                            await openAgyHub('recycle');
                            await loadPool('antigravity');
                          }}
                        >
                          <Trash2 className="h-3 w-3" /> 彻底清除
                        </ActionBtn>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        );
      })()}

      {/* Companion (:8046) Missing Guide Modal for Arbitrary Client OS */}
      {isActive && companionGuideOpen && (() => {
        const origin = typeof window !== 'undefined' ? window.location.origin : 'http://127.0.0.1:8090';
        const shCmd = `curl -fsSL "${origin}/api/bootstrap/companion.sh" | bash`;
        const psCmd = `irm "${origin}/api/bootstrap/companion.ps1" | iex`;
        return (
          <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-xs" onClick={() => setCompanionGuideOpen(null)}>
            <div className="w-full max-w-xl rounded-xl border border-cyan-500/40 bg-[#0e1422] p-5 shadow-2xl space-y-3 text-xs" onClick={(e) => e.stopPropagation()}>
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2 text-sm font-semibold text-cyan-200">
                  <Terminal className="h-4 w-4 text-cyan-400" />
                  在当前浏览器电脑启用本机切换助手 (:8046)
                </div>
                <button type="button" onClick={() => setCompanionGuideOpen(null)} className="text-slate-400 hover:text-slate-200">
                  <X className="h-4 w-4" />
                </button>
              </div>
              <p className="text-slate-300">
                要直接操作<strong>当前浏览器所在电脑</strong>的本机 Antigravity (CLI + IDE <span className="font-mono">state.vscdb</span>) 切换与 OAuth 登录，请先在当前电脑终端执行一次安装命令（Linux / macOS / Windows 通用）：
              </p>
              <div className="space-y-2">
                <div className="rounded-lg border border-slate-800 bg-[#070a12] p-2.5 space-y-1">
                  <div className="flex items-center justify-between text-[11px] text-slate-400">
                    <span>Linux / macOS (Bash)</span>
                    <button
                      type="button"
                      onClick={() => { navigator.clipboard?.writeText(shCmd); notify('已复制 Bash 安装命令', 'success'); }}
                      className="text-cyan-300 hover:underline"
                    >
                      复制命令
                    </button>
                  </div>
                  <div className="font-mono text-[11px] text-emerald-300 break-all select-all">{shCmd}</div>
                </div>
                <div className="rounded-lg border border-slate-800 bg-[#070a12] p-2.5 space-y-1">
                  <div className="flex items-center justify-between text-[11px] text-slate-400">
                    <span>Windows (PowerShell)</span>
                    <button
                      type="button"
                      onClick={() => { navigator.clipboard?.writeText(psCmd); notify('已复制 PowerShell 安装命令', 'success'); }}
                      className="text-cyan-300 hover:underline"
                    >
                      复制命令
                    </button>
                  </div>
                  <div className="font-mono text-[11px] text-cyan-300 break-all select-all">{psCmd}</div>
                </div>
              </div>
              <div className="flex justify-end gap-2">
                <ActionBtn type="button" onClick={() => setCompanionGuideOpen(null)}>关闭</ActionBtn>
                <ActionBtn
                  type="button"
                  variant="primary"
                  onClick={async () => {
                    await refreshSwitchTargets();
                    setCompanionGuideOpen(null);
                  }}
                >
                  <RefreshCw className="h-3 w-3" /> 已运行，重新检测本机 (:8046)
                </ActionBtn>
              </div>
            </div>
          </div>
        );
      })()}

      {socialDiscoverModal.open && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
          onClick={(e) => {
            if (e.target === e.currentTarget && !socialDiscoverModal.importing) {
              setSocialDiscoverModal((p) => ({ ...p, open: false }));
            }
          }}
        >
          <div className="w-full max-w-2xl rounded-xl border border-emerald-500/40 bg-[#0d1424] p-5 shadow-2xl space-y-3 text-xs">
            <div className="flex items-center justify-between border-b border-slate-800 pb-2">
              <div className="flex items-center gap-2">
                <Smartphone className="h-4 w-4 text-emerald-400" />
                <span className="text-sm font-semibold text-slate-100">扫描导入本机零散社媒账号到隔离手机池</span>
              </div>
              <button
                type="button"
                onClick={() => setSocialDiscoverModal((p) => ({ ...p, open: false }))}
                className="text-slate-400 hover:text-slate-200"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <p className="text-[11px] text-slate-400">
              自动扫描 <span className="font-mono">~/.tiktok-accounts</span>、<span className="font-mono">~/.douyin-accounts</span>、<span className="font-mono">~/.x-auto-publish</span> 与 <span className="font-mono">~/.ai-social-mcp/*-profile</span>，为每个选定账号创建独立硬件指纹 + 独立 Clash 透明代理槽位。
            </p>
            <div className="max-h-72 overflow-y-auto rounded-lg border border-slate-800 bg-[#080d18] divide-y divide-slate-800/70">
              {socialDiscoverModal.loading ? (
                <div className="p-6 text-center text-slate-400">正在扫描本机社媒配置...</div>
              ) : socialDiscoverModal.items.length === 0 ? (
                <div className="p-6 text-center text-slate-500">未发现可导入的本机社媒账号记录</div>
              ) : socialDiscoverModal.items.map((it, idx) => {
                const checked = socialDiscoverModal.selected.includes(idx);
                return (
                  <label key={`${it.platform}:${it.handle}:${idx}`} className="flex items-center justify-between gap-2 px-3 py-2 hover:bg-slate-800/30 cursor-pointer">
                    <div className="flex items-center gap-2 min-w-0">
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={it.already_imported}
                        onChange={() => setSocialDiscoverModal((p) => ({
                          ...p,
                          selected: checked ? p.selected.filter((x) => x !== idx) : [...p.selected, idx],
                        }))}
                        className="h-3.5 w-3.5 rounded border-slate-600 bg-slate-800"
                      />
                      <span className="rounded border border-emerald-500/35 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-200">{it.platform_label}</span>
                      <span className="font-mono text-slate-100 truncate">{it.handle || it.email || it.phone}</span>
                      {it.email && <span className="text-slate-400 truncate">{it.email}</span>}
                    </div>
                    <div className="flex items-center gap-1.5 shrink-0 text-[10px]">
                      <span className="text-slate-500 font-mono">{it.source}</span>
                      {it.already_imported && <span className="rounded bg-slate-800 px-1.5 py-0.5 text-slate-400">已在池</span>}
                    </div>
                  </label>
                );
              })}
            </div>
            <div className="flex justify-end gap-2 pt-1">
              <ActionBtn type="button" onClick={() => setSocialDiscoverModal((p) => ({ ...p, open: false }))}>取消</ActionBtn>
              <ActionBtn
                variant="success"
                loading={socialDiscoverModal.importing}
                disabled={socialDiscoverModal.loading || socialDiscoverModal.selected.length === 0}
                onClick={confirmImportSocialLocal}
              >
                <Upload className="h-3.5 w-3.5" /> 导入选中 ({socialDiscoverModal.selected.length})
              </ActionBtn>
            </div>
          </div>
        </div>
      )}

      {socialCredModal.open && socialCredModal.account && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
          onClick={(e) => {
            if (e.target === e.currentTarget && !socialCredModal.saving) {
              setSocialCredModal((p) => ({ ...p, open: false }));
            }
          }}
        >
          <form onSubmit={saveSocialCredentialsModal} className="w-full max-w-lg rounded-xl border border-cyan-500/40 bg-[#0d1424] p-5 shadow-2xl space-y-3 text-xs">
            <div className="flex items-center justify-between border-b border-slate-800 pb-2">
              <div className="flex items-center gap-2">
                <KeyRound className="h-4 w-4 text-cyan-400" />
                <span className="text-sm font-semibold text-slate-100">更新社媒槽位凭据 · {socialCredModal.account.name}</span>
              </div>
              <button
                type="button"
                onClick={() => setSocialCredModal((p) => ({ ...p, open: false }))}
                className="text-slate-400 hover:text-slate-200"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
              <input
                type="text"
                value={socialCredModal.handle}
                onChange={(e) => setSocialCredModal((p) => ({ ...p, handle: e.target.value }))}
                placeholder="Handle / 用户名"
                className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100"
              />
              <input
                type="text"
                value={socialCredModal.phone}
                onChange={(e) => setSocialCredModal((p) => ({ ...p, phone: e.target.value }))}
                placeholder="绑定手机号"
                className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100"
              />
              <input
                type="text"
                value={socialCredModal.email}
                onChange={(e) => setSocialCredModal((p) => ({ ...p, email: e.target.value }))}
                placeholder="绑定邮箱"
                className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100"
              />
              <input
                type="text"
                value={socialCredModal.note}
                onChange={(e) => setSocialCredModal((p) => ({ ...p, note: e.target.value }))}
                placeholder="备注"
                className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100"
              />
              <input
                type="password"
                value={socialCredModal.password}
                onChange={(e) => setSocialCredModal((p) => ({ ...p, password: e.target.value }))}
                placeholder="登录密码 (留空保持不变)"
                className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 text-slate-100"
              />
              <input
                type="password"
                value={socialCredModal.totp_secret}
                onChange={(e) => setSocialCredModal((p) => ({ ...p, totp_secret: e.target.value }))}
                placeholder="2FA 密钥 Base32 (留空保持不变)"
                className="rounded-md border border-slate-700 bg-[#0e1422] px-2.5 py-1.5 font-mono text-slate-100"
              />
            </div>
            <div className="flex justify-end gap-2 pt-1">
              <ActionBtn type="button" onClick={() => setSocialCredModal((p) => ({ ...p, open: false }))}>取消</ActionBtn>
              <ActionBtn type="submit" variant="primary" loading={socialCredModal.saving}>保存凭据</ActionBtn>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
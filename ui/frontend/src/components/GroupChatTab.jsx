import React, { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowDown, Bot, Check, CheckCircle2, ChevronDown, ChevronLeft, ChevronRight, ChevronsDownUp, ChevronsUpDown,
  CircleAlert, Clock, Copy, Crown, Download, Eraser, Eye, EyeOff, FileText, FolderTree, GitBranch, GripHorizontal, GripVertical, History,
  Loader2, Maximize2, MessageSquare, Minimize2, Monitor, PanelLeftClose, PanelLeftOpen, PanelRightClose, PanelRightOpen, Paperclip, Pencil,
  Play, Plus, RefreshCw, Save, Send, ShieldCheck, Sparkles, Trash2, Users, Wrench, X,
} from 'lucide-react';
import { apiFetch } from '../api';
import { ActionBtn, DrawerModal, StatusBadge } from './UiPrimitives';
import BotAvatar, { BotMentionPill } from './BotAvatar';
import MarkdownContent, { MermaidDiagram } from './MarkdownContent';
import BotVirtualDesktopPane from './BotVirtualDesktopPane';

const DEPTH_OPTIONS = [
  { id: 'low', label: '低 (8轮)' },
  { id: 'mid', label: '中 (16轮)' },
  { id: 'high', label: '高 (32轮)' },
  { id: 'extra_high', label: '极高 (64轮)' },
];

const MODE_OPTIONS = [
  { id: 'debate', label: '团队辩论 (逐位点名·逆否质询)' },
  { id: 'collab', label: '团队分工 (多工共做·防独占)' },
  { id: 'casual', label: '普通群聊 (@卡座发布订阅)' },
];

const LISTEN_MODE_OPTIONS = [
  { id: 'all_hear_all', label: '🔊 全员订阅全群发言 (每条必听·思考并@)' },
  { id: 'captain_only', label: '👑 只订阅群主/队长 (仅回队长)' },
];

const STANCE_BADGES = {
  affirm: { label: '👍 肯定', cls: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300' },
  rebut: { label: '⚡ 反驳', cls: 'border-rose-500/40 bg-rose-500/15 text-rose-300' },
  suggest: { label: '💡 建议', cls: 'border-amber-500/40 bg-amber-500/15 text-amber-200' },
  supplement: { label: '➕ 补充', cls: 'border-indigo-500/40 bg-indigo-500/15 text-indigo-200' },
  closing: { label: '🔒 采纳/拒绝闭环', cls: 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200' },
  final_report: { label: '📋 最终汇总结论', cls: 'border-emerald-400/60 bg-emerald-500/20 text-emerald-200' },
  rubber_stamp: { label: '⚠ 空赞敷衍', cls: 'border-rose-500/40 bg-rose-500/20 text-rose-300' },
};

const RESOLUTION_BADGES = {
  accepted: { label: '✅ 已采纳', cls: 'bg-emerald-500/20 text-emerald-300' },
  rejected: { label: '❌ 已拒绝', cls: 'bg-rose-500/20 text-rose-300' },
  denied_process: { label: '⚖️ 过程留存', cls: 'bg-amber-500/20 text-amber-200' },
  pending: { label: '⏳ 待回应', cls: 'bg-slate-800 text-slate-300' },
  no_action_needed: { label: '✓ 无需修改', cls: 'bg-slate-800/80 text-emerald-300/90' },
};

const REFLECTION_BADGES = {
  acknowledged: { label: '✅ 已反省并认可问题', cls: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300' },
  partial: { label: '⚠ 部分认可/待深化', cls: 'border-amber-500/40 bg-amber-500/15 text-amber-200' },
  rejected: { label: '❌ 否认/不认可问题', cls: 'border-rose-500/40 bg-rose-500/20 text-rose-300' },
  absent: { label: '🚫 未参会/失败', cls: 'border-rose-500/30 bg-rose-950/30 text-rose-300' },
  pending: { label: '⏳ 待成员自省', cls: 'border-slate-700 bg-slate-800 text-slate-300' },
};

const ENDORSEMENT_BADGES = {
  endorsed: { label: '✅ 已认可经验总结', cls: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300' },
  conditional: { label: '⚠ 附条件认可', cls: 'border-amber-500/40 bg-amber-500/15 text-amber-200' },
  rejected: { label: '❌ 不认可经验总结', cls: 'border-rose-500/40 bg-rose-500/20 text-rose-300' },
  absent: { label: '🚫 未确认/失败', cls: 'border-rose-500/30 bg-rose-950/30 text-rose-300' },
  pending: { label: '⏳ 待认可确认', cls: 'border-slate-700 bg-slate-800 text-slate-300' },
};

function fmtTime(ts) {
  if (!ts) return '-';
  try {
    return new Date(ts * 1000).toLocaleTimeString();
  } catch {
    return '-';
  }
}

function fmtShortDateTime(ts) {
  if (!ts) return '';
  try {
    const d = new Date(ts * 1000);
    if (Number.isNaN(d.getTime())) return '';
    const now = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    const hhmm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
    const hhmmss = `${hhmm}:${pad(d.getSeconds())}`;
    if (
      d.getFullYear() === now.getFullYear() &&
      d.getMonth() === now.getMonth() &&
      d.getDate() === now.getDate()
    ) {
      return `今天 ${hhmmss}`;
    }
    if (d.getFullYear() === now.getFullYear()) {
      return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hhmm}`;
    }
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hhmm}`;
  } catch {
    return '';
  }
}

function fmtFullDateTime(ts) {
  if (!ts) return '';
  try {
    const d = new Date(ts * 1000);
    if (Number.isNaN(d.getTime())) return '';
    const pad = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  } catch {
    return '';
  }
}

function DualVisualBlock({ dual, currentCaptain = '', formerCaptains = null, onJumpRoom = null }) {
  const hv = dual?.human_visual;
  if (!hv || !hv.kind) return null;

  if (hv.kind === 'checklist' && Array.isArray(hv.items)) {
    return (
      <div className="mt-2 rounded-lg border border-emerald-500/30 bg-[#090d16] p-2.5 text-xs">
        <div className="mb-1.5 font-semibold text-emerald-300">✅ 最终定稿议程清单 ({hv.items.length})</div>
        <div className="space-y-1">
          {hv.items.map((it, idx) => (
            <div key={idx} className="flex items-start gap-2 rounded bg-slate-900/70 px-2 py-1 text-slate-200">
              <span className="font-mono text-emerald-400">{idx + 1}.</span>
              <span>{it}</span>
            </div>
          ))}
        </div>
      </div>
    );
  }

  if (hv.kind === 'scorecard' && hv.scorecard) {
    const entries = Object.entries(hv.scorecard);
    const matrix = Array.isArray(hv.interaction_matrix) ? hv.interaction_matrix : [];
    const topicMatrix = Array.isArray(hv.topic_response_matrix) ? hv.topic_response_matrix : [];
    const refSum = hv.reflection_summary || {};
    const hostCap = hv.host_captain || refSum.host_captain || currentCaptain || '-';
    const ackCnt = Number(refSum.acknowledged_count ?? entries.filter(([, s]) => s.reflection_status === 'acknowledged').length);
    const endCnt = Number(refSum.endorsed_count ?? entries.filter(([, s]) => s.endorsement_status === 'endorsed').length);
    const totMem = Number(refSum.total_members ?? entries.length);
    return (
      <div className="mt-2 space-y-2.5 overflow-x-auto rounded-lg border border-cyan-500/30 bg-[#090d16] p-2.5 text-xs">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2 font-semibold text-cyan-300">
            <Sparkles className="h-3.5 w-3.5" />
            <span>队长复盘统计报表 · 自省认可 &amp; Skill 归档</span>
            <span className="inline-flex items-center gap-1 rounded border border-amber-400/40 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] text-amber-200">
              👑 复盘负责人: 队长 {hostCap} <BotAvatar bot={hostCap} size="xs" crownRole="captain" />
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
            <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 font-mono text-emerald-300">
              反省认可 {ackCnt}/{totMem}
            </span>
            <span className="rounded bg-cyan-500/15 px-1.5 py-0.5 font-mono text-cyan-200">
              经验认可 {endCnt}/{totMem}
            </span>
            {hv.retro_room_id && onJumpRoom && (
              <button
                type="button"
                onClick={() => onJumpRoom(hv.retro_room_id)}
                className="rounded border border-violet-500/50 bg-violet-500/15 px-1.5 py-0.5 font-mono text-violet-200 hover:bg-violet-500/25"
              >
                🎓 打开复盘子群
              </button>
            )}
          </div>
        </div>
        <table className="w-full text-left text-[11px]">
          <thead>
            <tr className="border-b border-slate-800 text-slate-400">
              <th className="py-1 pr-2">Bot</th>
              <th className="py-1 pr-2">总分</th>
              <th className="py-1 pr-2">对谁发言 (from→to)</th>
              <th className="py-1 pr-2">补充 (议题 / 任务)</th>
              <th className="py-1 pr-2">思考回复 (肯/驳/建/空)</th>
              <th className="py-1 pr-2">采纳 / 拒绝</th>
              <th className="py-1 pr-2">签字</th>
              <th className="py-1 pr-2">自省认领问题</th>
              <th className="py-1 pr-2">认可经验总结</th>
              <th className="py-1">Skill 文件</th>
            </tr>
          </thead>
          <tbody>
            {entries.map(([bot, sc]) => {
              const sentEntries = Object.entries(sc.peer_interactions_sent || {});
              const sup = sc.supplements || {};
              const tr = sc.thought_replies || {};
              const ap = sc.adoption_stats?.as_proposer || {};
              const tgt = sc.adoption_stats?.as_target || {};
              const refB = REFLECTION_BADGES[sc.reflection_status || 'pending'] || REFLECTION_BADGES.pending;
              const endB = ENDORSEMENT_BADGES[sc.endorsement_status || 'pending'] || ENDORSEMENT_BADGES.pending;
              return (
                <tr key={bot} className="border-b border-slate-900 text-slate-200 align-top">
                  <td className="py-1.5 pr-2 font-mono font-semibold">
                    <span className="inline-flex items-center gap-1">
                      <span>{bot}</span>
                      <BotAvatar bot={bot} size="xs" />
                    </span>
                  </td>
                  <td className="py-1.5 pr-2 font-mono text-cyan-300">{sc.score} ({sc.verdict})</td>
                  <td className="py-1.5 pr-2 font-mono text-[10px] text-slate-300">
                    {sentEntries.length ? (
                      <div className="flex flex-wrap gap-1">
                        {sentEntries.map(([tb, n]) => (
                          <BotMentionPill key={tb} bot={tb} label={`@${tb}:${n}`} className="text-[10px] px-1 py-0" />
                        ))}
                      </div>
                    ) : '-'}
                  </td>
                  <td className="py-1.5 pr-2 font-mono text-[10px] text-indigo-200">
                    议题 {sup.topic_proposed || 0} (纳{sup.topic_accepted || 0}/拒{sup.topic_rejected || 0})<br />
                    任务 {sup.task_proposed || 0} (纳{sup.task_accepted || 0}/拒{sup.task_rejected || 0})
                  </td>
                  <td className="py-1.5 pr-2 font-mono text-[10px] text-slate-200">
                    总{tr.total || 0} (肯{tr.affirm || 0}/驳{tr.rebut || 0}/建{tr.suggest || 0}/空{tr.rubber_stamps ?? sc.rubber_stamps ?? 0})
                  </td>
                  <td className="py-1.5 pr-2 font-mono text-[10px]">
                    <span className="text-emerald-300">提出纳{ap.accepted || 0}</span>/
                    <span className="text-rose-300">拒{ap.rejected || 0}</span>/
                    <span className="text-amber-200">留{ap.denied_process || 0}</span>
                    {tgt.received_rebuts ? (
                      <div className="text-slate-400">被评{tgt.received_rebuts}: 受{tgt.accepted_fixes || 0}/拒{tgt.rejected_fixes || 0}</div>
                    ) : null}
                  </td>
                  <td className="py-1.5 pr-2">{sc.signed ? '✅' : '❌'}</td>
                  <td className="py-1.5 pr-2 text-[10px]">
                    <span className={`inline-block rounded border px-1 py-0.5 font-semibold ${refB.cls}`} title={sc.reflection_text || ''}>
                      {refB.label}
                    </span>
                    {sc.reflection_text && (
                      <div className="mt-0.5 max-w-[170px] truncate text-slate-400" title={sc.reflection_text}>{sc.reflection_text}</div>
                    )}
                  </td>
                  <td className="py-1.5 pr-2 text-[10px]">
                    <span className={`inline-block rounded border px-1 py-0.5 font-semibold ${endB.cls}`} title={sc.endorsement_text || ''}>
                      {endB.label}
                    </span>
                  </td>
                  <td className="py-1.5 font-mono text-[10px] text-slate-400">{hv.distilled?.[bot] || '-'}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {topicMatrix.length > 0 && (
          <div className="border-t border-slate-800 pt-2">
            <div className="mb-1.5 text-[11px] font-semibold text-cyan-300">
              🎯 对谁的议题/发言做出回应统计报表（发言人 → 面向对象 · 所属议题/主贴 · 肯定 / 否定 / 建议 / 采纳）
            </div>
            <table className="w-full text-left text-[10px]">
              <thead>
                <tr className="border-b border-slate-800 text-slate-400">
                  <th className="py-1 pr-2">发言人 → 对象</th>
                  <th className="py-1 pr-2">所属议题 / 发言</th>
                  <th className="py-1 pr-2">回应数</th>
                  <th className="py-1 pr-2 text-emerald-300">👍 肯定</th>
                  <th className="py-1 pr-2 text-rose-300">⚡ 否定/反驳</th>
                  <th className="py-1 pr-2 text-amber-200">💡 建议/补充</th>
                  <th className="py-1">✅ 采纳 / ❌ 拒绝</th>
                </tr>
              </thead>
              <tbody>
                {topicMatrix.slice(0, 32).map((t, idx) => (
                  <tr key={`${t.from}-${t.to}-${t.topic_idx}-${idx}`} className="border-b border-slate-900/80 text-slate-200">
                    <td className="py-1 pr-2 font-mono">
                      <span className="inline-flex items-center gap-1">
                        <b className="text-cyan-300">{t.from}</b>
                        <BotAvatar bot={t.from} size="xs" />
                        <span className="text-slate-500">→</span>
                        <b className="text-amber-300">{t.to}</b>
                        <BotAvatar bot={t.to} size="xs" />
                      </span>
                    </td>
                    <td className="py-1 pr-2 max-w-[220px] truncate text-slate-300" title={t.topic_label}>{t.topic_label}</td>
                    <td className="py-1 pr-2 font-mono">{t.total || 0}</td>
                    <td className="py-1 pr-2 font-mono text-emerald-300">{t.affirm || 0}</td>
                    <td className="py-1 pr-2 font-mono text-rose-300">{t.rebut || 0}</td>
                    <td className="py-1 pr-2 font-mono text-amber-200">{(t.suggest || 0) + (t.supplement || 0)}</td>
                    <td className="py-1 font-mono">
                      <span className="text-emerald-300">纳{t.accepted || 0}</span> / <span className="text-rose-300">拒{t.rejected || 0}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {matrix.length > 0 && (
          <div className="border-t border-slate-800 pt-2">
            <div className="mb-1.5 text-[11px] font-semibold text-amber-300">
              📊 团队成员内部一对一互评与采纳表（面向对象 from → to · 肯定 / 否定 / 建议 / 采纳 / 拒绝）
            </div>
            <table className="w-full text-left text-[10px]">
              <thead>
                <tr className="border-b border-slate-800 text-slate-400">
                  <th className="py-1 pr-2">发言人 → 对象</th>
                  <th className="py-1 pr-2">总互动</th>
                  <th className="py-1 pr-2 text-emerald-300">👍 肯定</th>
                  <th className="py-1 pr-2 text-rose-300">⚡ 否定/反驳</th>
                  <th className="py-1 pr-2 text-amber-200">💡 建议/补充</th>
                  <th className="py-1 pr-2 text-rose-400">⚠ 空赞</th>
                  <th className="py-1">✅ 采纳 / ❌ 拒绝 / ⚖️ 留存</th>
                </tr>
              </thead>
              <tbody>
                {matrix.map((m, idx) => (
                  <tr key={`${m.from}-${m.to}-${idx}`} className="border-b border-slate-900/80 text-slate-200">
                    <td className="py-1 pr-2 font-mono">
                      <span className="inline-flex items-center gap-1">
                        <b className="text-cyan-300">{m.from}</b>
                        <BotAvatar bot={m.from} size="xs" />
                        <span className="text-slate-500">→</span>
                        <b className="text-amber-300">{m.to}</b>
                        <BotAvatar bot={m.to} size="xs" />
                      </span>
                    </td>
                    <td className="py-1 pr-2 font-mono">{m.total || 0}</td>
                    <td className="py-1 pr-2 font-mono text-emerald-300">{m.affirm || 0}</td>
                    <td className="py-1 pr-2 font-mono text-rose-300">{m.rebut || 0}</td>
                    <td className="py-1 pr-2 font-mono text-amber-200">{(m.suggest || 0) + (m.supplement || 0)}</td>
                    <td className="py-1 pr-2 font-mono text-rose-400">{m.rubber_stamps || 0}</td>
                    <td className="py-1 font-mono">
                      <span className="text-emerald-300">纳{m.accepted || 0}</span> /{' '}
                      <span className="text-rose-300">拒{m.rejected || 0}</span> /{' '}
                      <span className="text-amber-200">留{m.denied_process || 0}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    );
  }

  if (hv.kind === 'mermaid' && hv.code) {
    return <MermaidDiagram code={hv.code} />;
  }

  if (hv.kind === 'inherit') {
    return (
      <div className="mt-1.5 rounded border border-indigo-500/30 bg-indigo-500/10 px-2.5 py-1.5 text-[11px] text-indigo-200">
        🔗 已继承父群 <span className="font-mono">{hv.parent_id}</span> 的共享 Project 上下文至消息序号 #{hv.inherit_seq}
      </div>
    );
  }

  if (hv.kind === 'handover') {
    const fromRole = hv.from === currentCaptain ? 'captain' : 'former';
    const toRole = hv.to === currentCaptain ? 'captain' : (formerCaptains?.has?.(hv.to) ? 'former' : 'captain');
    return (
      <div className="mt-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-2.5 py-2 text-[11px] text-amber-100">
        <div className="flex flex-wrap items-center gap-2 font-semibold text-amber-300">
          <Crown className="h-3.5 w-3.5 text-amber-300" />
          <span>队长交接同步已完成</span>
          <span className="inline-flex items-center gap-1.5 font-mono">
            <BotAvatar bot={hv.from} size="xs" crownRole={fromRole} />
            <span className="text-slate-300">{hv.from}</span>
            <span className="text-amber-400">→</span>
            <BotAvatar bot={hv.to} size="xs" crownRole={toRole} />
            <span className="text-amber-200">{hv.to}</span>
          </span>
          {hv.vice_captain && (
            <span className="inline-flex items-center gap-1 rounded bg-slate-900/80 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
              副队长: {hv.vice_captain} <BotAvatar bot={hv.vice_captain} size="xs" />
            </span>
          )}
        </div>
        <div className="mt-1 text-[10px] text-amber-200/80">
          阶段: <span className="font-mono">{hv.phase || 'idle'}</span> · 锁定成员: <span className="font-mono">{(hv.members || []).join(', ')}</span> · 已同步底层 ai-group-chat 账本与心跳
        </div>
      </div>
    );
  }

  if (hv.kind === 'repair_link') {
    return (
      <div className="mt-2 rounded-lg border border-rose-500/40 bg-rose-950/20 px-3 py-2 text-[11px] text-slate-200">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5 font-semibold text-amber-200">
            <span>🔧 极速旁路修理子群</span>
            {hv.repair_room_id && (
              <span className="rounded bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300">
                {hv.repair_room_id}
              </span>
            )}
            {hv.repair_captain && (
              <span className="inline-flex items-center gap-1 rounded border border-amber-400/40 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] text-amber-200">
                👑 修理队长: {hv.repair_captain} <BotAvatar bot={hv.repair_captain} size="xs" />
              </span>
            )}
            <span className="rounded bg-indigo-500/20 px-1.5 py-0.5 font-mono text-[10px] text-indigo-200">
              模式: {hv.mode || 'fast_repair'} (单兵极速 · ≤{Math.round((hv.budget_sec || 300) / 60)}分钟)
            </span>
          </div>
          {hv.repair_room_id && onJumpRoom && (
            <button
              type="button"
              onClick={() => onJumpRoom(hv.repair_room_id)}
              className="rounded border border-cyan-500/50 bg-cyan-500/15 px-2 py-0.5 text-[10px] font-semibold text-cyan-200 hover:bg-cyan-500/25"
            >
              进入修理子群查看记录 →
            </button>
          )}
        </div>
        <div className="mt-1 flex flex-wrap items-center gap-2 text-[10px] text-slate-400">
          {hv.failed_bot && (
            <span className="inline-flex items-center gap-1">
              故障成员：<b className="font-mono text-rose-300">{hv.failed_bot}</b>
              <BotAvatar bot={hv.failed_bot} size="xs" />
            </span>
          )}
          {typeof hv.elapsed_s === 'number' && (
            <span>耗时：<b className="font-mono text-slate-200">{hv.elapsed_s}s</b></span>
          )}
          {typeof hv.recovered === 'boolean' && (
            <span className={hv.recovered ? 'text-emerald-300' : 'text-amber-300'}>
              {hv.recovered ? '🟢 已复测恢复' : '⚠ 仍需人工介入'}
            </span>
          )}
        </div>
      </div>
    );
  }

  if (hv.kind === 'report_link') {
    return (
      <div className="mt-2 rounded-lg border border-amber-500/45 bg-amber-950/20 px-3 py-2 text-[11px] text-slate-200">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5 font-semibold text-amber-200">
            <span>📋 专用任务汇报子群</span>
            {hv.report_room_id && (
              <span className="rounded bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300">
                {hv.report_room_id}
              </span>
            )}
            {hv.captain && (
              <span className="rounded border border-amber-400/40 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] text-amber-200">
                👑 汇报队长: {hv.captain}
              </span>
            )}
          </div>
          {hv.report_room_id && onJumpRoom && (
            <button
              type="button"
              onClick={() => onJumpRoom(hv.report_room_id)}
              className="rounded border border-amber-400/50 bg-amber-500/20 px-2 py-0.5 text-[10px] font-semibold text-amber-100 hover:bg-amber-500/30"
            >
              进入汇报子群查看最终成果 →
            </button>
          )}
        </div>
        {Array.isArray(hv.artifact_paths) && hv.artifact_paths.length > 0 && (
          <div className="mt-1 truncate font-mono text-[10px] text-slate-400">
            成果索引：{hv.artifact_paths.slice(0, 4).join(' · ')}
          </div>
        )}
      </div>
    );
  }

  if (hv.kind === 'subroom_link') {
    return (
      <div className="mt-2 rounded-lg border border-sky-500/40 bg-sky-950/20 px-3 py-2 text-[11px] text-slate-200">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5 font-semibold text-sky-200">
            <span>🌿 {hv.title || `独立议题/任务子群 ${hv.topic_idx || ''}`}</span>
            {hv.subroom_id && (
              <span className="rounded bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300">
                {hv.subroom_id}
              </span>
            )}
            <span className="rounded bg-sky-500/20 px-1.5 py-0.5 font-mono text-[10px] text-sky-200">
              {hv.status === 'done' ? '✅ 已定案' : '🔄 进行中'} · 共享 Project 记忆
            </span>
          </div>
          {hv.subroom_id && onJumpRoom && (
            <button
              type="button"
              onClick={() => onJumpRoom(hv.subroom_id)}
              className="rounded border border-sky-400/50 bg-sky-500/15 px-2 py-0.5 text-[10px] font-semibold text-sky-100 hover:bg-sky-500/25"
            >
              进入子群查看详细讨论 →
            </button>
          )}
        </div>
      </div>
    );
  }

  return null;
}

function splitExecutiveReportSections(rawText = '') {
  const txt = String(rawText || '').trim();
  if (!txt) {
    return { headline: '', solutionBody: '', auditBody: '', headings: [] };
  }
  const lines = txt.split(/\r?\n/);
  const firstNonEmpty = (lines.find((l) => l.trim()) || '').trim();
  const headline = /^(?:已完成|未完成)[:：]/.test(firstNonEmpty) ? firstNonEmpty.replace(/\*\*/g, '') : '';

  let solutionBody = txt;
  let auditBody = '';

  const appendixRe = /\n+(?:---+\s*\n+)?#{1,3}\s*(?:📎\s*)?(?:[六七八]、\s*)?(?:交付核验与协作审计附注|审计签字附注|审计与签字附注)[\s\S]*$/;
  const mApp = txt.match(appendixRe);
  if (mApp && mApp.index > 80) {
    solutionBody = txt.slice(0, mApp.index).trim();
    auditBody = txt.slice(mApp.index).replace(/^\n+---\s*\n+/, '').trim();
  } else {
    // Legacy format fallback: promote `3. 总结` (excluding scorecard & 4.问题 & 签字) up front
    const mSum = txt.match(/(?:^|\n)(?:\*\*3\.\s*总结\*\*|3\.\s*总结|#{1,3}\s*3\.\s*总结)\s*\n([\s\S]*)/);
    if (mSum && mSum[1] && mSum[1].trim().length > 160) {
      let inner = mSum[1].trim();
      const mTail = inner.match(/\n+(?:📊\s*(?:\*\*)?议题\/任务|\*\*(?:六、)?成员议题考核|(?:\*\*|#{1,3}\s*)?4\.\s*问题|\*\*?签字\*\*?)/);
      let extraTail = '';
      if (mTail && mTail.index > 80) {
        extraTail = inner.slice(mTail.index).trim();
        inner = inner.slice(0, mTail.index).trim();
      }
      const prefixAudit = txt.slice(0, mSum.index).replace(firstNonEmpty, '').trim();
      solutionBody = [headline, '', inner].filter(Boolean).join('\n');
      auditBody = [prefixAudit, extraTail].filter(Boolean).join('\n\n');
    }
  }

  const headings = solutionBody
    .split(/\r?\n/)
    .map((ln) => ln.trim())
    .filter((ln) => /^#{1,3}\s+/.test(ln) && !/^#\s*📋\s*最终结论与完整解决方案/.test(ln))
    .map((ln) => ln.replace(/^#{1,3}\s+/, '').trim())
    .slice(0, 10);

  return { headline, solutionBody, auditBody, headings };
}

function extractArtifactPathsFromReport(rawText = '', solutionFile = '', extraArtifacts = null) {
  const seen = new Set();
  const out = [];
  const add = (p) => {
    const clean = String(p || '').trim().replace(/^`|`$/g, '');
    if (!clean || clean.includes('/obs_') || clean.startsWith('obs_') || clean.endsWith('.js') || clean === '（无额外磁盘文件）') return;
    if (!seen.has(clean)) {
      seen.add(clean);
      out.push(clean);
    }
  };
  if (solutionFile) add(solutionFile);
  if (Array.isArray(extraArtifacts)) {
    extraArtifacts.forEach(add);
  }
  const filesBlockMatch = String(rawText || '').match(/(?:^|\n)2\.\s*要看的文件\s*\n([\s\S]*?)(?=\n+(?:3\.\s*总结|\n|$))/);
  const scanArea = filesBlockMatch ? filesBlockMatch[1] : String(rawText || '');
  const pathRe = /`((?:workspace|threads|team)\/[^`\s\n)]+)`|((?:workspace|threads|team)\/[A-Za-z0-9_.\-/]+\.[A-Za-z0-9]{1,8})/g;
  let m;
  while ((m = pathRe.exec(scanArea)) !== null) {
    add(m[1] || m[2]);
  }
  return out;
}

function summarizeReportSignoffs(rawText = '') {
  const lines = String(rawText || '').split(/\r?\n/);
  let signedCount = 0;
  let unsignedCount = 0;
  for (const ln of lines) {
    if (/✅\s*签字/.test(ln)) signedCount += 1;
    else if (/❌\s*未签字/.test(ln)) unsignedCount += 1;
  }
  return { signedCount, unsignedCount };
}

function ExecutiveReportView({
  text = '',
  roomId = '',
  captain = '',
  formerCaptains = null,
  solutionFile = '',
  artifactPaths = null,
  onOpenArtifact = null,
  compact = false,
  collapsed = false,
  onToggleCollapse = null,
  onEdit = null,
  onDelete = null,
}) {
  const [showAudit, setShowAudit] = useState(!compact);
  const [copied, setCopied] = useState(false);
  const bodyRef = useRef(null);
  const parsed = useMemo(() => splitExecutiveReportSections(text), [text]);
  const resolvedArtifacts = useMemo(
    () => extractArtifactPathsFromReport(text, solutionFile, artifactPaths),
    [text, solutionFile, artifactPaths],
  );
  const signoffStats = useMemo(() => summarizeReportSignoffs(text), [text]);

  function jumpToHeading(headingText) {
    const rootEl = bodyRef.current;
    if (!rootEl) return;
    const cleanTarget = String(headingText || '').replace(/^[🎯📊🏗️🚀⚖️📦]+\s*/u, '').replace(/\s+/g, '').trim();
    const nodes = rootEl.querySelectorAll('h1, h2, h3');
    for (const node of nodes) {
      const nTxt = String(node.textContent || '').replace(/^[🎯📊🏗️🚀⚖️📦]+\s*/u, '').replace(/\s+/g, '').trim();
      if (nTxt && (nTxt === cleanTarget || nTxt.includes(cleanTarget) || cleanTarget.includes(nTxt))) {
        node.scrollIntoView({ behavior: 'smooth', block: 'start' });
        break;
      }
    }
  }

  function handleCopy() {
    navigator.clipboard?.writeText(String(text || '')).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1600);
    }).catch(() => {});
  }

  function handleDownload() {
    if (roomId) {
      const url = `/api/group-chat/rooms/${encodeURIComponent(roomId)}/report-file?download=1`;
      const a = document.createElement('a');
      a.href = url;
      a.download = `FINAL_SOLUTION_${roomId}.md`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      return;
    }
    const blob = new Blob([parsed.solutionBody || text || ''], { type: 'text/markdown;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'FINAL_SOLUTION.md';
    a.click();
    URL.revokeObjectURL(url);
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-emerald-500/40 bg-gradient-to-r from-emerald-950/60 via-[#0d192a] to-cyan-950/40 px-3.5 py-2.5 text-xs">
        <div className="min-w-0 flex-1 space-y-0.5">
          <div className="flex flex-wrap items-center gap-2 font-bold text-emerald-200">
            <span>📋 最终方案与结论性报告</span>
            {captain && (
              <span className="inline-flex items-center gap-1 rounded border border-amber-400/40 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] font-medium text-amber-200">
                <BotAvatar bot={captain} size="xs" /> 执笔队长: {captain}
              </span>
            )}
            {(signoffStats.signedCount > 0 || signoffStats.unsignedCount > 0) && (
              <span className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[10px] font-medium ${
                signoffStats.unsignedCount > 0
                  ? 'border-amber-500/45 bg-amber-500/15 text-amber-200'
                  : 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200'
              }`}>
                ✅ 签字 {signoffStats.signedCount}{signoffStats.unsignedCount > 0 ? ` · ❌ 未签/缺席 ${signoffStats.unsignedCount}` : ''}
              </span>
            )}
            {solutionFile && (
              <button
                type="button"
                onClick={() => (onOpenArtifact && roomId ? onOpenArtifact(roomId, solutionFile) : handleDownload())}
                className="truncate rounded border border-cyan-500/35 bg-slate-900/90 px-1.5 py-0.5 font-mono text-[10px] font-normal text-cyan-300 hover:border-cyan-400 hover:text-cyan-100"
                title={`点击直开预览/下载：${solutionFile}`}
              >
                📄 {solutionFile}
              </button>
            )}
          </div>
          {parsed.headline && !compact && (
            <div className="mt-1 rounded-md border border-emerald-500/35 bg-emerald-950/50 px-2.5 py-1 text-[11px] font-medium text-emerald-100">
              {parsed.headline}
            </div>
          )}
          {parsed.headings.length > 0 && !compact && (
            <div className="flex flex-wrap items-center gap-1 pt-1">
              {parsed.headings.map((h, i) => (
                <button
                  key={`${h}_${i}`}
                  type="button"
                  onClick={() => jumpToHeading(h)}
                  className="rounded border border-slate-700/80 bg-[#090d16]/90 px-1.5 py-0.5 text-[10px] text-slate-300 transition-colors hover:border-cyan-400/60 hover:text-cyan-200"
                >
                  {h.replace(/^[🎯📊🏗️🚀⚖️📦]+\s*/u, '')}
                </button>
              ))}
            </div>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            onClick={handleCopy}
            className="inline-flex items-center gap-1 rounded border border-slate-700 bg-[#090d16] px-2 py-1 text-[11px] text-slate-200 hover:border-cyan-400"
          >
            {copied ? <><Check className="h-3 w-3 text-emerald-400" /> 已复制</> : <><Copy className="h-3 w-3" /> 复制 Markdown</>}
          </button>
          <button
            type="button"
            onClick={handleDownload}
            className="inline-flex items-center gap-1 rounded border border-cyan-500/45 bg-cyan-500/15 px-2 py-1 text-[11px] font-semibold text-cyan-200 hover:bg-cyan-500/25"
          >
            <Download className="h-3 w-3" /> 导出 .md
          </button>
          {parsed.auditBody && !collapsed && (
            <button
              type="button"
              onClick={() => setShowAudit((v) => !v)}
              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-300 hover:border-amber-400/60 hover:text-amber-200"
            >
              {showAudit ? <EyeOff className="h-3 w-3" /> : <Eye className="h-3 w-3" />}
              {showAudit ? '收起审计/签字附注' : '查看审计与签字附注'}
            </button>
          )}
          {onEdit && (
            <button
              type="button"
              onClick={onEdit}
              title="编辑报告 Markdown 内容"
              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-[#090d16] px-2 py-1 text-[11px] text-slate-200 hover:border-cyan-400"
            >
              <Pencil className="h-3 w-3" /> 编辑
            </button>
          )}
          {onDelete && (
            <button
              type="button"
              onClick={onDelete}
              title="删除该条报告消息"
              className="inline-flex items-center gap-1 rounded border border-rose-500/40 bg-rose-500/10 px-2 py-1 text-[11px] text-rose-300 hover:bg-rose-500/20"
            >
              <Trash2 className="h-3 w-3" />
            </button>
          )}
          {onToggleCollapse && (
            <button
              type="button"
              onClick={onToggleCollapse}
              title={collapsed ? '展开报告正文' : '折叠报告正文'}
              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-[#090d16] px-2 py-1 text-[11px] text-slate-300 hover:border-cyan-400"
            >
              {collapsed ? <ChevronRight className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
              {collapsed ? '展开' : '折叠'}
            </button>
          )}
        </div>
      </div>

      {collapsed ? (
        <button
          type="button"
          onClick={onToggleCollapse}
          className="w-full rounded-xl border border-slate-800 bg-[#090d16]/75 px-3.5 py-2 text-left text-[11px] text-slate-400 hover:border-cyan-500/40 hover:text-slate-200"
        >
          {parsed.headline || String(text || '').split(/\r?\n/).find((l) => l.trim()) || '（已折叠报告正文，点击展开）'}
        </button>
      ) : (
        <>
          <div ref={bodyRef} className="rounded-xl border border-slate-700/80 bg-[#090d16]/95 p-4 text-slate-100 shadow-inner">
            <MarkdownContent
              text={parsed.solutionBody || text}
              captain={captain}
              formerCaptains={formerCaptains}
            />
          </div>

          {resolvedArtifacts.length > 0 && (
            <div className="rounded-xl border border-cyan-500/30 bg-[#0a1322] p-3 text-xs">
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-[11px] font-semibold text-cyan-200">
                <span>📦 可直开交付物与核验台账 ({resolvedArtifacts.length})</span>
                <span className="font-normal text-[10px] text-slate-400">点击文件名即可在线预览或新标签页直开 / 下载</span>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {resolvedArtifacts.map((ap) => {
                  const shortName = ap.split('/').slice(-2).join('/');
                  const rawHref = roomId ? `/api/group-chat/rooms/${encodeURIComponent(roomId)}/artifact?path=${encodeURIComponent(ap)}&raw=1` : '#';
                  const dlHref = roomId ? `/api/group-chat/rooms/${encodeURIComponent(roomId)}/artifact?path=${encodeURIComponent(ap)}&download=1` : '#';
                  return (
                    <div key={ap} className="inline-flex max-w-full items-center overflow-hidden rounded-lg border border-slate-700/90 bg-[#0f182a] text-[11px]">
                      <button
                        type="button"
                        onClick={() => (onOpenArtifact && roomId ? onOpenArtifact(roomId, ap) : window.open(rawHref, '_blank', 'noopener'))}
                        title={`在线预览 ${ap}`}
                        className="inline-flex min-w-0 items-center gap-1 px-2 py-1 font-mono text-cyan-200 hover:bg-cyan-500/15 hover:text-white"
                      >
                        <FileText className="h-3 w-3 shrink-0 text-cyan-400" />
                        <span className="truncate max-w-[260px]">{shortName}</span>
                      </button>
                      {roomId && (
                        <a
                          href={dlHref}
                          title={`下载 ${ap}`}
                          className="border-l border-slate-700/80 px-1.5 py-1 text-slate-400 hover:bg-slate-800 hover:text-cyan-200"
                        >
                          <Download className="h-3 w-3" />
                        </a>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {parsed.auditBody && showAudit && (
            <div className="rounded-xl border border-slate-700/70 bg-[#0b111e] p-3.5 text-xs text-slate-300">
              <div className="mb-2 flex items-center justify-between border-b border-slate-800 pb-1.5 text-[11px] font-semibold text-amber-200">
                <span>📎 交付核验、成员履约与法定签字附注（默认展开 · 如实披露）</span>
                <button type="button" onClick={() => setShowAudit(false)} className="text-slate-400 hover:text-slate-200">收起</button>
              </div>
              <MarkdownContent text={parsed.auditBody} captain={captain} formerCaptains={formerCaptains} />
            </div>
          )}
        </>
      )}
    </div>
  );
}

const GROUP_STORAGE_KEY = 'agui.group_chat.state.v1';
const TREE_WIDTH_DEFAULT = 360;
const TREE_WIDTH_MIN = 220;
const TREE_WIDTH_MAX = 760;
const MEMBER_WIDTH_DEFAULT = 300;
const MEMBER_WIDTH_MIN = 220;
const MEMBER_WIDTH_MAX = 600;
const CENTER_WIDTH_MIN = 340;
const GROUP_DESK_WIDTH_DEFAULT = 540;
const GROUP_DESK_WIDTH_MIN = 360;
const GROUP_DESK_WIDTH_MAX = 900;

function loadGroupSaved() {
  try {
    return JSON.parse(localStorage.getItem(GROUP_STORAGE_KEY) || 'null') || {};
  } catch { return {}; }
}

function MemberModelGridEditor({ members, catalog, memberModels, accountModels, onChangeBotModel, onChangeAccountModel }) {
  const [openAcctsFor, setOpenAcctsFor] = useState({});
  if (!members || !members.length) return null;
  return (
    <div className="space-y-2 rounded-lg border border-slate-800 bg-[#090d16] p-2.5">
      <div className="flex items-center justify-between text-[11px] font-medium text-slate-300">
        <span>成员与账号模型配置（留空则沿用账号池默认模型）</span>
        <span className="font-mono text-[10px] text-slate-500">{members.length} 个成员</span>
      </div>
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
        {members.map((id) => {
          const info = catalog?.[id] || {};
          const opts = Array.isArray(info.models) ? info.models : [];
          const accts = Array.isArray(info.accounts) ? info.accounts : [];
          const acctCap = info.account_models || {};
          const curVal = String(memberModels?.[id] || '');
          const acctsOpen = Boolean(openAcctsFor[id]);
          const customAcctCount = accts.filter((a) => Boolean(accountModels?.[`${id}:${a.name}`])).length;
          return (
            <div key={id} className="rounded border border-slate-800 bg-[#0e1422] p-2">
              <div className="mb-1.5 flex items-center justify-between gap-1">
                <span className="flex min-w-0 items-center gap-1.5 font-mono text-[11px] text-slate-200">
                  <BotAvatar bot={id} size="xs" />
                  <span className="truncate">{id}</span>
                </span>
                {accts.length > 0 && (
                  <button
                    type="button"
                    onClick={() => setOpenAcctsFor((p) => ({ ...p, [id]: !p[id] }))}
                    className="shrink-0 rounded border border-slate-700 bg-[#090d16] px-1.5 py-0.5 text-[10px] text-cyan-300 hover:border-cyan-500/50"
                  >
                    {acctsOpen ? '收起账号' : `按账号(${accts.length}${customAcctCount ? `·已配${customAcctCount}` : ''})`}
                  </button>
                )}
              </div>
              <select
                value={curVal}
                onChange={(e) => onChangeBotModel(id, e.target.value)}
                className="w-full rounded border border-slate-700 bg-[#090d16] px-2 py-1 font-mono text-[11px] text-slate-100"
              >
                <option value="">默认 / 自动 ({opts.length} 个候选)</option>
                {curVal && !opts.some((m) => m.id === curVal) && (
                  <option value={curVal}>{curVal} (已选)</option>
                )}
                {opts.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.name || m.id}{m.access_label ? ` · ${m.access_label}` : ''}
                  </option>
                ))}
              </select>
              {acctsOpen && accts.length > 0 && (
                <div className="mt-2 max-h-40 space-y-1.5 overflow-y-auto border-t border-slate-800/80 pt-1.5 pr-1">
                  {accts.map((a) => {
                    const key = `${id}:${a.name}`;
                    const aval = String(accountModels?.[key] || '');
                    const specific = Array.isArray(acctCap[a.name]) && acctCap[a.name].length ? acctCap[a.name] : null;
                    const acctOpts = specific
                      ? specific.map((mid) => ({ id: mid, name: mid }))
                      : opts;
                    return (
                      <div key={key} className="flex items-center gap-1.5">
                        <span className="w-24 shrink-0 truncate font-mono text-[10px] text-slate-400" title={`${a.name}${a.email ? ` (${a.email})` : ''}`}>
                          {a.name}
                        </span>
                        <select
                          value={aval}
                          onChange={(e) => onChangeAccountModel(key, e.target.value)}
                          className="min-w-0 flex-1 rounded border border-slate-700/80 bg-[#090d16] px-1.5 py-0.5 font-mono text-[10px] text-slate-200"
                        >
                          <option value="">跟随成员默认{curVal ? ` (${curVal})` : ''}</option>
                          {aval && !acctOpts.some((x) => x.id === aval) && (
                            <option value={aval}>{aval}</option>
                          )}
                          {acctOpts.map((m) => (
                            <option key={m.id} value={m.id}>{m.name || m.id}</option>
                          ))}
                        </select>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

const CursorMemberCard = memo(function CursorMemberCard({
  c,
  role,
  isVice,
  roomKind,
  roomId,
  cat,
  botSelected,
  activeAcctSelected,
  mamMap,
  acctPanelOpen,
  capBusy,
  onSwitchCaptain,
  onRepair,
  onToggleAcctPanel,
  onSelectBotModel,
  onSelectAcctModel,
}) {
  const isCap = role === 'captain';
  const isFormer = role === 'former';
  const isDead = c.status === 'dead';
  const botModelOpts = Array.isArray(cat?.models) ? cat.models : [];
  const botAccts = Array.isArray(cat?.accounts) ? cat.accounts : [];
  const activeAcctKey = c.active_account ? `${c.bot}:${c.active_account}` : '';
  const activeAcctCap = activeAcctKey && Array.isArray(cat?.account_models?.[c.active_account]) && cat.account_models[c.active_account].length
    ? cat.account_models[c.active_account]
    : null;
  return (
    <div
      className={`rounded-lg border p-2 ${
        isDead
          ? 'border-rose-500/45 bg-rose-950/20'
          : isCap
            ? 'border-amber-400/50 bg-amber-500/5'
            : isFormer
              ? 'border-slate-600/70 bg-[#0b101b]'
              : 'border-slate-800 bg-[#090d16]'
      }`}
    >
      <div className="flex items-center justify-between gap-1.5">
        <span className="inline-flex flex-wrap items-center gap-1.5 font-mono font-semibold text-slate-200">
          <BotAvatar bot={c.bot} size="sm" crownRole={role} />
          <span>{c.bot}</span>
          {isCap && (
            <span className="inline-flex items-center gap-0.5 rounded-full border border-amber-400/40 bg-amber-500/15 px-1.5 py-0.5 text-[9px] font-semibold text-amber-200">
              <Crown className="h-2.5 w-2.5 text-amber-300" />
              队长
            </span>
          )}
          {!isCap && isFormer && (
            <span className="inline-flex items-center gap-0.5 rounded-full border border-slate-500/50 bg-slate-700/40 px-1.5 py-0.5 text-[9px] font-medium text-slate-300">
              <Crown className="h-2.5 w-2.5 text-slate-400" />
              前队长
            </span>
          )}
          {!isCap && isVice && <span title="副队长">🛡</span>}
        </span>
        <div className="flex items-center gap-1.5">
          {isDead ? (
            <>
              <span className="rounded border border-rose-500/40 bg-rose-500/15 px-1.5 py-0.5 text-[10px] font-medium text-rose-300">
                🚫 dead·禁呼叫
              </span>
              {roomKind !== 'repair' && roomKind !== 'retro' && roomKind !== 'report' && (
                <button
                  type="button"
                  onClick={() => onRepair(roomId, c.bot, c.last_error || c.probe_detail || `${c.bot} dead 失联`)}
                  title={`为失联成员 ${c.bot} 派生并运行极速旁路修理子群（优先强模型队长 ≤5分钟修复）`}
                  className="rounded border border-cyan-500/40 bg-cyan-500/10 px-1.5 py-0.5 text-[10px] text-cyan-200 hover:bg-cyan-500/25"
                >
                  🔧 派修理子群
                </button>
              )}
            </>
          ) : !isCap && (
            <button
              type="button"
              disabled={capBusy}
              onClick={() => onSwitchCaptain(c.bot, { reason: 'sidebar_quick_promote', wake: true, interrupt_running: true })}
              title={`一键将队长切换为 ${c.bot} 并无缝接管续跑`}
              className="rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 text-[10px] text-amber-200 transition hover:bg-amber-500/25 disabled:opacity-50"
            >
              设为队长
            </button>
          )}
          <StatusBadge status={c.status} label={c.status} />
        </div>
      </div>
      <div className="mt-1 flex flex-wrap items-center gap-1.5 font-mono text-[10px] text-slate-400">
        <span>seq:{c.last_seen_seq}</span>
        <span>连续失败:{c.fail_strikes}</span>
        <span>敷衍:{c.refusal_strikes}</span>
        {c.active_account && !isDead && (
          <span className="rounded border border-emerald-500/30 bg-emerald-500/10 px-1 py-0.5 text-emerald-300">
            账号:{c.active_account}
          </span>
        )}
        {c.probe_status && c.probe_status !== 'pending' && (
          <span className={`rounded px-1 py-0.5 ${
            c.probe_status === 'ok'
              ? 'bg-cyan-500/10 text-cyan-300'
              : c.probe_status === 'probing'
                ? 'bg-amber-500/10 text-amber-200'
                : 'bg-rose-500/10 text-rose-300'
          }`}>
            检活:{c.probe_status}{c.probe_latency_s ? `(${c.probe_latency_s}s)` : ''}
          </span>
        )}
      </div>
      {c.probe_detail && (
        <div className={`mt-1 truncate text-[10px] ${isDead ? 'text-rose-300' : 'text-cyan-300/90'}`} title={c.probe_detail}>
          {c.probe_detail}
        </div>
      )}
      {c.last_error && (
        <div className="mt-0.5 truncate text-[10px] text-rose-400" title={c.last_error}>{c.last_error}</div>
      )}
      <div className="mt-1.5 space-y-1 border-t border-slate-800/70 pt-1.5">
        <div className="flex items-center gap-1">
          <span className="shrink-0 text-[10px] text-slate-400">模型:</span>
          <select
            value={botSelected}
            onChange={(e) => onSelectBotModel(c.bot, e.target.value)}
            title={`实时切换 ${c.bot} 在本群使用的模型`}
            className="min-w-0 flex-1 rounded border border-slate-700 bg-[#090d16] px-1.5 py-0.5 font-mono text-[10px] text-cyan-200"
          >
            <option value="">默认 / 自动</option>
            {botSelected && !botModelOpts.some((m) => m.id === botSelected) && (
              <option value={botSelected}>{botSelected}</option>
            )}
            {botModelOpts.map((m) => (
              <option key={m.id} value={m.id}>
                {m.name || m.id}{m.access_label ? ` · ${m.access_label}` : ''}
              </option>
            ))}
          </select>
          {botAccts.length > 0 && (
            <button
              type="button"
              onClick={() => onToggleAcctPanel(c.bot)}
              title="展开/收起该成员各独立账号的模型选择"
              className="shrink-0 rounded border border-slate-700 bg-[#090d16] px-1.5 py-0.5 text-[10px] text-slate-300 hover:border-cyan-500/40 hover:text-cyan-200"
            >
              {acctPanelOpen ? '收起号' : `各号(${botAccts.length})`}
            </button>
          )}
        </div>
        {activeAcctKey && !acctPanelOpen && (
          <div className="flex items-center gap-1">
            <span className="max-w-[92px] shrink-0 truncate font-mono text-[10px] text-emerald-300/90" title={`当前绑定账号 ${c.active_account}`}>
              账号:{c.active_account}
            </span>
            <select
              value={activeAcctSelected}
              onChange={(e) => onSelectAcctModel(activeAcctKey, e.target.value)}
              title={`为账号 ${c.active_account} 单独指定模型（优先于成员默认）`}
              className="min-w-0 flex-1 rounded border border-emerald-500/30 bg-[#090d16] px-1.5 py-0.5 font-mono text-[10px] text-emerald-200"
            >
              <option value="">跟随成员模型{botSelected ? ` (${botSelected})` : ''}</option>
              {activeAcctSelected && !botModelOpts.some((m) => m.id === activeAcctSelected) && (
                <option value={activeAcctSelected}>{activeAcctSelected}</option>
              )}
              {(activeAcctCap ? activeAcctCap.map((mid) => ({ id: mid, name: mid })) : botModelOpts).map((m) => (
                <option key={m.id} value={m.id}>{m.name || m.id}</option>
              ))}
            </select>
          </div>
        )}
        {acctPanelOpen && botAccts.length > 0 && (
          <div className="max-h-36 space-y-1 overflow-y-auto rounded border border-slate-800 bg-[#090d16]/90 p-1.5">
            {botAccts.map((a) => {
              const aKey = `${c.bot}:${a.name}`;
              const aVal = String(mamMap?.[aKey] || '');
              const isCurAcct = c.active_account === a.name;
              const perCap = Array.isArray(cat?.account_models?.[a.name]) && cat.account_models[a.name].length
                ? cat.account_models[a.name].map((mid) => ({ id: mid, name: mid }))
                : botModelOpts;
              return (
                <div key={aKey} className="flex items-center gap-1">
                  <span className={`w-20 shrink-0 truncate font-mono text-[10px] ${isCurAcct ? 'text-emerald-300 font-semibold' : 'text-slate-400'}`} title={`${a.name}${a.email ? ` (${a.email})` : ''}`}>
                    {isCurAcct ? `● ${a.name}` : a.name}
                  </span>
                  <select
                    value={aVal}
                    onChange={(e) => onSelectAcctModel(aKey, e.target.value)}
                    className="min-w-0 flex-1 rounded border border-slate-700/80 bg-[#0e1422] px-1 py-0.5 font-mono text-[10px] text-slate-200"
                  >
                    <option value="">跟随成员{botSelected ? ` (${botSelected})` : ''}</option>
                    {aVal && !perCap.some((m) => m.id === aVal) && (
                      <option value={aVal}>{aVal}</option>
                    )}
                    {perCap.map((m) => (
                      <option key={m.id} value={m.id}>{m.name || m.id}</option>
                    ))}
                  </select>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}, (p, n) => {
  if (
    p.c.bot !== n.c.bot || p.c.status !== n.c.status || p.c.last_seen_seq !== n.c.last_seen_seq ||
    p.c.fail_strikes !== n.c.fail_strikes || p.c.refusal_strikes !== n.c.refusal_strikes ||
    p.c.active_account !== n.c.active_account || p.c.probe_status !== n.c.probe_status ||
    p.c.probe_latency_s !== n.c.probe_latency_s || p.c.probe_detail !== n.c.probe_detail ||
    p.c.last_error !== n.c.last_error || p.role !== n.role || p.isVice !== n.isVice ||
    p.roomKind !== n.roomKind || p.roomId !== n.roomId || p.cat !== n.cat ||
    p.botSelected !== n.botSelected || p.activeAcctSelected !== n.activeAcctSelected ||
    p.acctPanelOpen !== n.acctPanelOpen || p.capBusy !== n.capBusy
  ) return false;
  if (n.acctPanelOpen) {
    const accts = n.cat?.accounts || [];
    for (const a of accts) {
      const ak = `${n.c.bot}:${a.name}`;
      if ((p.mamMap?.[ak] || '') !== (n.mamMap?.[ak] || '')) return false;
    }
  }
  return true;
});


const THREAD_NOTICE_KINDS = new Set([
  'system_inherit', 'health_alert', 'repair_notice', 'repair_step',
  'repair_brief', 'repair_resolved', 'captain_handover', 'succession_notice',
]);

function buildTopicGroupedStream(visibleMsgs, interactionEvents = []) {
  const privateDrafts = [];
  const mainMsgs = [];
  const msgBySeq = new Map();
  for (const m of visibleMsgs || []) {
    if (!m) continue;
    msgBySeq.set(m.seq, m);
    if (m.msg_kind === 'private_understanding') {
      privateDrafts.push(m);
    } else {
      mainMsgs.push(m);
    }
  }

  // Index interaction_events by msg_seq & root_seq for accurate accept/reject status badges
  const resBySeq = new Map();
  const rankRes = { accepted: 5, rejected: 4, denied_process: 3, pending: 2, no_action_needed: 1 };
  for (const ev of interactionEvents || []) {
    const seq = Number(ev?.msg_seq || 0);
    const res = String(ev?.resolution || '');
    if (!seq || !res) continue;
    const prev = resBySeq.get(seq);
    if (!prev || (rankRes[res] || 0) > (rankRes[prev] || 0)) {
      resBySeq.set(seq, res);
    }
  }

  // Identify all root message seqs
  const rootSeqSet = new Set();
  for (const m of mainMsgs) {
    if (m.msg_kind === 'speaker_post') {
      rootSeqSet.add(m.seq);
    }
    const rseq = Number(m.root_seq || 0);
    if (rseq > 0 && msgBySeq.has(rseq) && msgBySeq.get(rseq)?.msg_kind !== 'private_understanding') {
      rootSeqSet.add(rseq);
    }
  }

  // Legacy fallback: bind un-rooted debate replies matching active speaker_post by (topic_idx, speaker_bot)
  const activeSpeakerPost = new Map();
  const inferredRoot = new Map();
  for (const m of mainMsgs) {
    if (m.msg_kind === 'speaker_post') {
      const k = `${Number(m.topic_idx || 0)}:${m.speaker_bot || m.sender_bot}`;
      activeSpeakerPost.set(k, m.seq);
      inferredRoot.set(m.seq, m.seq);
      continue;
    }
    const directRoot = Number(m.root_seq || 0);
    if (directRoot > 0 && rootSeqSet.has(directRoot)) {
      inferredRoot.set(m.seq, directRoot);
      continue;
    }
    let cur = Number(m.reply_to_seq || 0);
    const seen = new Set();
    let found = 0;
    while (cur > 0 && !seen.has(cur)) {
      seen.add(cur);
      if (rootSeqSet.has(cur)) {
        found = cur;
        break;
      }
      const p = msgBySeq.get(cur);
      if (!p) break;
      if (Number(p.root_seq || 0) > 0 && rootSeqSet.has(Number(p.root_seq))) {
        found = Number(p.root_seq);
        break;
      }
      cur = Number(p.reply_to_seq || 0);
    }
    if (!found && ['peer_rebuttal', 'peer_hearing', 'speaker_closing', 'captain_verdict'].includes(m.msg_kind)) {
      const k = `${Number(m.topic_idx || 0)}:${m.speaker_bot || ''}`;
      if (activeSpeakerPost.has(k)) {
        found = activeSpeakerPost.get(k);
        rootSeqSet.add(found);
      }
    }
    if (found > 0) {
      inferredRoot.set(m.seq, found);
    }
  }

  // Count children per rootSeq so lonely human messages stay as normal single cards
  const childrenByRoot = new Map();
  for (const m of mainMsgs) {
    const r = inferredRoot.get(m.seq);
    if (!r || m.seq === r) continue;
    if (!childrenByRoot.has(r)) childrenByRoot.set(r, []);
    childrenByRoot.get(r).push(m);
  }

  const timelineItems = [];
  const consumed = new Set();
  for (const m of mainMsgs) {
    if (consumed.has(m.seq)) continue;
    const isThreadRoot = rootSeqSet.has(m.seq) && (m.msg_kind === 'speaker_post' || (childrenByRoot.get(m.seq) || []).length > 0);
    if (isThreadRoot) {
      const kids = childrenByRoot.get(m.seq) || [];
      consumed.add(m.seq);
      const critiques = [];
      const hearings = [];
      const closings = [];
      const verdicts = [];
      for (const km of kids) {
        consumed.add(km.seq);
        if (km.msg_kind === 'speaker_closing') {
          closings.push(km);
        } else if (km.msg_kind === 'captain_verdict' || km.msg_kind === 'final_report') {
          verdicts.push(km);
        } else if (km.msg_kind === 'peer_hearing' || (Number(km.reply_to_seq || 0) > 0 && Number(km.reply_to_seq) !== m.seq)) {
          hearings.push(km);
        } else {
          critiques.push(km);
        }
      }
      // Attach hearings onto their parent critique
      const critiqueSeqSet = new Set(critiques.map((c) => c.seq));
      const hearingsByCritique = new Map();
      const orphanHearings = [];
      for (const hm of hearings) {
        const rep = Number(hm.reply_to_seq || 0);
        if (rep && critiqueSeqSet.has(rep)) {
          if (!hearingsByCritique.has(rep)) hearingsByCritique.set(rep, []);
          hearingsByCritique.get(rep).push(hm);
        } else {
          // If replying to another hearing whose parent is a critique, group under first found critique or orphan
          let attached = false;
          let cur = rep;
          const guard = new Set();
          while (cur > 0 && !guard.has(cur)) {
            guard.add(cur);
            if (critiqueSeqSet.has(cur)) {
              if (!hearingsByCritique.has(cur)) hearingsByCritique.set(cur, []);
              hearingsByCritique.get(cur).push(hm);
              attached = true;
              break;
            }
            cur = Number(msgBySeq.get(cur)?.reply_to_seq || 0);
          }
          if (!attached) orphanHearings.push(hm);
        }
      }

      // Compute summary stats across critiques + hearings
      let accepted = 0;
      let rejected = 0;
      let deniedProcess = 0;
      let pending = 0;
      let affirm = 0;
      for (const item of [...critiques, ...hearings]) {
        const effRes = String(item.resolution_status || resBySeq.get(item.seq) || '');
        if (effRes === 'accepted') accepted += 1;
        else if (effRes === 'rejected') rejected += 1;
        else if (effRes === 'denied_process') deniedProcess += 1;
        else if (effRes === 'pending') pending += 1;
        else if (item.stance === 'affirm' || effRes === 'no_action_needed') affirm += 1;
      }
      const substantiveCritiques = critiques.filter((c) => c.stance !== 'affirm' && c.resolution_status !== 'no_action_needed');
      const isClosed = verdicts.length > 0 || (closings.length > 0 && pending === 0 && critiques.length > 0);
      timelineItems.push({
        kind: 'thread',
        key: `thread_${m.seq}`,
        rootSeq: m.seq,
        topicIdx: Number(m.topic_idx || 0),
        originator: m.speaker_bot || m.sender_bot,
        rootMsg: m,
        critiques,
        substantiveCount: substantiveCritiques.length,
        hearingsByCritique,
        orphanHearings,
        closings,
        verdicts,
        resBySeq,
        stats: {
          totalResponses: critiques.length + hearings.length,
          critiquesCount: critiques.length,
          hearingsCount: hearings.length,
          accepted,
          rejected,
          deniedProcess,
          pending,
          affirm,
        },
        isClosed,
      });
    } else if (THREAD_NOTICE_KINDS.has(m.msg_kind)) {
      timelineItems.push({ kind: 'notice', key: `notice_${m.seq}`, msg: m });
    } else {
      timelineItems.push({ kind: 'single', key: `msg_${m.seq}`, msg: m, resBySeq });
    }
  }
  return { privateDrafts, items: timelineItems };
}

const GroupMessageItem = memo(function GroupMessageItem({
  m,
  roomId,
  roomKind,
  captain,
  formerCaptains,
  senderRole,
  showAccount,
  showSessionId,
  showColor,
  isEditing,
  editMsgText,
  editMsgBusy,
  msgCollapsed,
  solutionFile,
  artifactPaths = null,
  onOpenArtifact = null,
  resolutionOverride = '',
  variant = 'normal',
  getCrownRoleForTarget,
  onToggleCollapse,
  onStartEdit,
  onCancelEdit,
  onEditTextChange,
  onSaveEdit,
  onDeleteRequest,
  onJumpRoom,
}) {
  const isHuman = m.sender_bot === 'human';
  const isSys = m.sender_bot === 'system';
  const isFinalReport = m.msg_kind === 'final_report';
  const isRetroHost = m.msg_kind === 'retro_host';
  const isRetroReflect = m.msg_kind === 'retro_reflection';
  const isRetroFinal = m.msg_kind === 'retrospective';
  const uniqueAt = Array.isArray(m.at_targets) ? [...new Set(m.at_targets)] : [];
  const borderStyle = showColor && m.color_hex ? { borderLeftColor: m.color_hex } : {};
  const previewLine = m.dual?.agent_summary || String(m.text || '').split(/\r?\n/).find((l) => l.trim()) || '';
  const effResolution = m.resolution_status || resolutionOverride || '';

  if (roomKind === 'report' && isFinalReport && !isEditing) {
    return (
      <div id={`group-msg-${m.seq}`} className="space-y-2">
        <ExecutiveReportView
          text={m.text}
          roomId={roomId}
          captain={m.sender_bot || captain}
          formerCaptains={formerCaptains}
          solutionFile={solutionFile}
          artifactPaths={artifactPaths || m.dual?.human_visual?.artifact_paths || null}
          onOpenArtifact={onOpenArtifact}
          collapsed={msgCollapsed}
          onToggleCollapse={() => onToggleCollapse(m.seq)}
          onEdit={() => onStartEdit(m)}
          onDelete={() => onDeleteRequest(m)}
        />
      </div>
    );
  }

  const variantCls = variant === 'root'
    ? 'border-cyan-500/45 bg-[#101829]'
    : variant === 'critique'
      ? 'border-slate-700/90 bg-[#0d1423]'
      : variant === 'hearing'
        ? 'border-slate-800/90 bg-[#0a101c]'
        : variant === 'closing'
          ? 'border-indigo-500/45 bg-[#11162a]'
          : variant === 'verdict'
            ? 'border-amber-400/55 bg-gradient-to-br from-amber-950/30 via-[#121826] to-[#0d1423]'
            : isFinalReport
              ? 'border-emerald-400/60 bg-gradient-to-br from-emerald-950/35 via-[#0b1322] to-cyan-950/25 text-slate-100 ring-1 ring-emerald-500/30'
              : isRetroFinal || isRetroHost
                ? 'border-violet-400/50 bg-gradient-to-br from-violet-950/25 via-[#0b1322] to-cyan-950/20 text-slate-100 ring-1 ring-violet-500/25'
                : isRetroReflect
                  ? 'mr-2 border-indigo-400/40 bg-[#11172a] text-slate-100'
                  : isHuman
                    ? 'ml-8 border-cyan-500/40 bg-cyan-500/10 text-slate-100'
                    : isSys
                      ? 'border-slate-700/80 bg-[#090d16] text-slate-200'
                      : senderRole === 'captain'
                        ? 'mr-2 border-amber-500/35 bg-[#121826] text-slate-100'
                        : senderRole === 'former'
                          ? 'mr-2 border-slate-600/70 bg-[#0d1320] text-slate-100'
                          : 'mr-2 border-slate-800 bg-[#101726] text-slate-100';

  return (
    <div
      id={`group-msg-${m.seq}`}
      style={borderStyle}
      className={`rounded-xl border p-3 text-xs text-slate-100 shadow-sm ${showColor ? 'border-l-4' : ''} ${variantCls}`}
    >
      {isFinalReport && (
        <div className="mb-2 flex items-center justify-between rounded-lg border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-bold text-emerald-200">
          <span>📋 队长最终汇总汇报与最终结论（Final Report &amp; Conclusion）</span>
          <span className="font-mono text-[10px] text-emerald-300">定案汇总</span>
        </div>
      )}
      {(isRetroHost || isRetroFinal) && (
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-violet-500/40 bg-violet-500/15 px-2.5 py-1 text-[11px] font-bold text-violet-200">
          <span>
            {isRetroHost ? '👑 队长主持复盘大会开场（统计通报 & 唤醒成员自省）' : '🎓 队长复盘总结闭环与完整统计报表'}
          </span>
          <span className="inline-flex items-center gap-1 font-mono text-[10px] text-amber-300">
            负责人: 队长 {m.sender_bot} <BotAvatar bot={m.sender_bot} size="xs" crownRole={senderRole} />
          </span>
        </div>
      )}
      {isRetroReflect && (
        <div className="mb-1.5 flex items-center justify-between rounded border border-indigo-500/30 bg-indigo-500/10 px-2 py-0.5 text-[10px] font-semibold text-indigo-200">
          <span>🪞 成员复盘自省与经验总结认可表态</span>
          <span className="inline-flex items-center gap-1 font-mono">
            {m.sender_bot} <BotAvatar bot={m.sender_bot} size="xs" crownRole={senderRole} />
          </span>
        </div>
      )}
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-[10px] text-slate-400">
        <div className="flex flex-wrap items-center gap-1.5">
          <BotAvatar bot={m.sender_bot} size="md" crownRole={senderRole} />
          <span className="font-mono text-xs font-bold text-slate-100">{m.sender_bot}</span>
          {senderRole === 'captain' && (
            <span title="当前队长" className="inline-flex items-center gap-1 rounded-full border border-amber-400/40 bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-amber-200">
              <Crown className="h-3 w-3 text-amber-300" />
              队长
            </span>
          )}
          {senderRole === 'former' && (
            <span title="前队长（已在讨论中交接）" className="inline-flex items-center gap-1 rounded-full border border-slate-500/50 bg-slate-700/40 px-1.5 py-0.5 text-[10px] font-medium text-slate-300">
              <Crown className="h-3 w-3 text-slate-400" />
              前队长
            </span>
          )}
          <span className="font-mono text-slate-500">#{m.seq}</span>
          {showAccount && m.account && (
            <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-cyan-300">
              acct:{m.account}
            </span>
          )}
          {showSessionId && (
            <span className="rounded bg-slate-800/80 px-1.5 py-0.5 font-mono text-slate-300">
              {m.project_id}/{m.slot_name}{m.session_id ? `:${m.session_id.slice(0, 8)}` : ''}
            </span>
          )}
          {uniqueAt.length > 0 && (
            <span className="inline-flex flex-wrap items-center gap-1">
              {uniqueAt.map((t) => (
                <BotMentionPill
                  key={t}
                  bot={t}
                  label={`@${t}`}
                  crownRole={getCrownRoleForTarget(t)}
                  className="text-[10px] px-1.5 py-0"
                />
              ))}
            </span>
          )}
          <span className={`rounded px-1.5 py-0.5 font-mono ${isFinalReport ? 'bg-emerald-500/20 font-semibold text-emerald-200' : 'bg-slate-900 text-slate-400'}`}>
            {isFinalReport ? 'final_report · 最终汇总' : m.msg_kind}
          </span>
          {Number(m.reply_to_seq || 0) > 0 && (
            <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-sky-300">
              回复 #{m.reply_to_seq}
            </span>
          )}
          {m.stance && STANCE_BADGES[m.stance] && (
            <span className={`rounded border px-1.5 py-0.5 font-semibold ${STANCE_BADGES[m.stance].cls}`}>
              {STANCE_BADGES[m.stance].label}
            </span>
          )}
          {effResolution && RESOLUTION_BADGES[effResolution] && (
            <span className={`rounded px-1.5 py-0.5 font-semibold ${RESOLUTION_BADGES[effResolution].cls}`}>
              {RESOLUTION_BADGES[effResolution].label}
            </span>
          )}
          {m.rubber_stamp && m.stance !== 'rubber_stamp' && (
            <span className="rounded bg-rose-500/20 px-1.5 py-0.5 font-semibold text-rose-300">
              ⚠ 空手点赞/敷衍
            </span>
          )}
        </div>
        <div className="flex items-center gap-1.5">
          <span>{fmtTime(m.created_at)}</span>
          <button
            type="button"
            onClick={() => onToggleCollapse(m.seq)}
            title={msgCollapsed ? '展开消息内容' : '折叠消息内容'}
            className="inline-flex items-center gap-0.5 rounded border border-slate-700/80 bg-[#090d16] px-1.5 py-0.5 text-[10px] text-slate-300 hover:border-cyan-500/50 hover:text-cyan-200"
          >
            {msgCollapsed ? <ChevronRight className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
            <span>{msgCollapsed ? '展开' : '折叠'}</span>
          </button>
          <button
            type="button"
            onClick={() => (isEditing ? onCancelEdit() : onStartEdit(m))}
            title="编辑消息文本"
            className={`inline-flex items-center gap-0.5 rounded border px-1.5 py-0.5 text-[10px] ${
              isEditing
                ? 'border-cyan-500/60 bg-cyan-500/20 text-cyan-200'
                : 'border-slate-700/80 bg-[#090d16] text-slate-300 hover:border-cyan-500/50 hover:text-cyan-200'
            }`}
          >
            <Pencil className="h-2.5 w-2.5" />
            <span>{isEditing ? '编辑中' : '编辑'}</span>
          </button>
          <button
            type="button"
            onClick={() => onDeleteRequest(m)}
            title="删除该条消息"
            className="inline-flex items-center rounded border border-slate-700/80 bg-[#090d16] p-0.5 text-rose-400/75 hover:border-rose-500/50 hover:text-rose-300"
          >
            <Trash2 className="h-3 w-3" />
          </button>
        </div>
      </div>

      {isEditing ? (
        <div className="space-y-2 rounded-lg border border-cyan-500/40 bg-[#090d16] p-2.5">
          <textarea
            value={editMsgText}
            onChange={(e) => onEditTextChange(e.target.value)}
            onKeyDown={(e) => {
              if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
                e.preventDefault();
                onSaveEdit(m.seq);
              } else if (e.key === 'Escape') {
                e.preventDefault();
                onCancelEdit();
              }
            }}
            rows={Math.min(18, Math.max(4, editMsgText.split('\n').length + 1))}
            className="w-full rounded-lg border border-slate-700 bg-[#0b101b] px-2.5 py-2 font-mono text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
          />
          <div className="flex flex-wrap items-center justify-between gap-2 text-[10px] text-slate-400">
            <span>支持 Markdown · Cmd/Ctrl+Enter 保存 · Esc 取消</span>
            <div className="flex items-center gap-1.5">
              <ActionBtn onClick={onCancelEdit} disabled={editMsgBusy}>取消</ActionBtn>
              <ActionBtn variant="primary" loading={editMsgBusy} onClick={() => onSaveEdit(m.seq)}>
                <Save className="h-3 w-3" /> 保存修改
              </ActionBtn>
            </div>
          </div>
        </div>
      ) : msgCollapsed ? (
        <button
          type="button"
          onClick={() => onToggleCollapse(m.seq)}
          className="w-full truncate rounded border border-slate-800/80 bg-[#090d16]/70 px-2.5 py-1.5 text-left text-[11px] text-slate-400 hover:border-cyan-500/40 hover:text-slate-200"
          title="点击展开完整消息"
        >
          {previewLine || '（已折叠消息，点击展开）'}
        </button>
      ) : (
        <>
          {isFinalReport ? (
            <ExecutiveReportView
              text={m.text}
              roomId={roomId}
              captain={m.sender_bot || captain}
              formerCaptains={formerCaptains}
              solutionFile={solutionFile}
              artifactPaths={artifactPaths || m.dual?.human_visual?.artifact_paths || null}
              onOpenArtifact={onOpenArtifact}
              compact
            />
          ) : (
            <>
              {Array.isArray(m.dual?.human_visual?.attachments) && m.dual.human_visual.attachments.length > 0 && (
                <div className="mb-2 flex flex-wrap gap-2">
                  {m.dual.human_visual.attachments.map((att, aIdx) => (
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
                        {att.size ? (
                          <span className="font-mono text-[10px] opacity-60">
                            {att.size < 1024 ? `${att.size} B` : att.size < 1048576 ? `${(att.size / 1024).toFixed(1)} KB` : `${(att.size / 1048576).toFixed(1)} MB`}
                          </span>
                        ) : null}
                      </a>
                    )
                  ))}
                </div>
              )}
              <MarkdownContent
                text={m.text}
                captain={captain}
                formerCaptains={formerCaptains}
              />
            </>
          )}

          {!String(m.text || '').includes('```mermaid') && (
            <DualVisualBlock
              dual={m.dual}
              currentCaptain={captain}
              formerCaptains={formerCaptains}
              onJumpRoom={onJumpRoom}
            />
          )}

          {m.dual?.agent_summary && (
            <details className="mt-1.5 text-[10px] text-slate-500">
              <summary className="cursor-pointer hover:text-slate-300">AI 摘要视图 (&lt;agent_summary&gt;)</summary>
              <div className="mt-1 rounded bg-[#080c14] p-1.5 font-mono text-slate-400">
                {m.dual.agent_summary}
              </div>
            </details>
          )}
        </>
      )}
    </div>
  );
}, (p, n) => (
  p.m.seq === n.m.seq &&
  p.m.text === n.m.text &&
  p.m.msg_kind === n.m.msg_kind &&
  p.m.stance === n.m.stance &&
  p.m.resolution_status === n.m.resolution_status &&
  p.m.rubber_stamp === n.m.rubber_stamp &&
  p.m.account === n.m.account &&
  p.resolutionOverride === n.resolutionOverride &&
  p.variant === n.variant &&
  p.senderRole === n.senderRole &&
  p.captain === n.captain &&
  p.showAccount === n.showAccount &&
  p.showSessionId === n.showSessionId &&
  p.showColor === n.showColor &&
  p.msgCollapsed === n.msgCollapsed &&
  p.isEditing === n.isEditing &&
  (!n.isEditing || (p.editMsgText === n.editMsgText && p.editMsgBusy === n.editMsgBusy))
));

const TopicThreadCard = memo(function TopicThreadCard({
  thread,
  roomId,
  roomKind,
  captain,
  formerCaptains,
  showAccount,
  showSessionId,
  showColor,
  collapsed,
  onToggleThread,
  editingMsgSeq,
  editMsgText,
  editMsgBusy,
  collapsedMsgKeys,
  solutionFile,
  getRole,
  onToggleMsgCollapse,
  onStartEdit,
  onCancelEdit,
  onEditTextChange,
  onSaveEdit,
  onDeleteRequest,
  onJumpRoom,
}) {
  const [onlySubstantive, setOnlySubstantive] = useState(false);
  const [showClosingsDetail, setShowClosingsDetail] = useState(true);
  const { rootMsg, critiques, substantiveCount, hearingsByCritique, orphanHearings, closings, verdicts, stats, isClosed, resBySeq } = thread;
  const shownCritiques = onlySubstantive
    ? critiques.filter((c) => c.stance !== 'affirm' && c.resolution_status !== 'no_action_needed')
    : critiques;
  const hiddenAffirmCount = critiques.length - substantiveCount;
  const verdictLine = verdicts.length
    ? (String(verdicts[verdicts.length - 1]?.text || '').split(/\r?\n/).find((l) => l.trim()) || '').slice(0, 140)
    : '';
  const rootPreview = (String(rootMsg.text || '').split(/\r?\n/).find((l) => l.trim() && !l.trim().startsWith('@')) || rootMsg.text || '').slice(0, 120);

  const renderMsg = (msg, variant = 'normal') => {
    const isHuman = msg.sender_bot === 'human';
    const isSys = msg.sender_bot === 'system';
    const sRole = !isHuman && !isSys ? getRole(msg.sender_bot) : null;
    return (
      <GroupMessageItem
        key={msg.seq}
        m={msg}
        roomId={roomId}
        roomKind={roomKind}
        captain={captain}
        formerCaptains={formerCaptains}
        senderRole={sRole}
        showAccount={showAccount}
        showSessionId={showSessionId}
        showColor={showColor}
        isEditing={editingMsgSeq === msg.seq}
        editMsgText={editMsgText}
        editMsgBusy={editMsgBusy}
        msgCollapsed={editingMsgSeq !== msg.seq && Boolean(collapsedMsgKeys[`${roomId}:${msg.seq}`])}
        solutionFile={solutionFile}
        resolutionOverride={resBySeq.get(msg.seq) || ''}
        variant={variant}
        getCrownRoleForTarget={getRole}
        onToggleCollapse={onToggleMsgCollapse}
        onStartEdit={onStartEdit}
        onCancelEdit={onCancelEdit}
        onEditTextChange={onEditTextChange}
        onSaveEdit={onSaveEdit}
        onDeleteRequest={onDeleteRequest}
        onJumpRoom={onJumpRoom}
      />
    );
  };

  return (
    <div className={`rounded-xl border shadow-sm transition-colors ${
      isClosed
        ? 'border-emerald-500/35 bg-[#0b111e]'
        : 'border-cyan-500/45 bg-[#0c1324]'
    }`}>
      {/* Topic Thread Header (entire bar clickable to toggle subtopic discussion) */}
      <div
        role="button"
        tabIndex={0}
        onClick={() => onToggleThread(thread.rootSeq)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            onToggleThread(thread.rootSeq);
          }
        }}
        className={`flex cursor-pointer flex-wrap items-center justify-between gap-2 bg-[#090e1a] px-3 py-2.5 transition hover:bg-[#10182b] ${
          collapsed ? 'rounded-t-xl' : 'rounded-t-xl border-b border-slate-800/80'
        }`}
      >
        <div className="flex min-w-0 flex-wrap items-center gap-1.5 text-[11px]">
          <span className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded border border-slate-700 bg-slate-900 text-cyan-300">
            {collapsed ? <ChevronRight className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
          </span>
          <span className={`rounded border px-1.5 py-0.5 font-mono text-[10px] font-semibold ${
            isClosed ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200' : 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200'
          }`}>
            {thread.topicIdx > 0 ? `议题 #${thread.topicIdx} · 话题 #${thread.rootSeq}` : `讨论话题 #${thread.rootSeq}`}
          </span>
          <span className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-slate-200">
            <BotAvatar bot={thread.originator} size="xs" crownRole={getRole(thread.originator)} />
            <span>观点发起: {thread.originator}</span>
          </span>
          <span className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
            verdicts.length > 0
              ? 'bg-emerald-500/20 text-emerald-300'
              : isClosed
                ? 'bg-cyan-500/20 text-cyan-200'
                : 'bg-amber-500/20 text-amber-200'
          }`}>
            {verdicts.length > 0 ? '已闭环 · 队长定案' : isClosed ? '已闭环' : '辩论进行中'}
          </span>
          <span className="rounded bg-slate-800/90 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
            意见 {stats.critiquesCount}{stats.hearingsCount > 0 ? `+互听${stats.hearingsCount}` : ''}
          </span>
          {stats.accepted > 0 && (
            <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[10px] text-emerald-300">
              采纳 {stats.accepted}
            </span>
          )}
          {stats.rejected > 0 && (
            <span className="rounded bg-rose-500/15 px-1.5 py-0.5 font-mono text-[10px] text-rose-300">
              否定 {stats.rejected}
            </span>
          )}
          {stats.pending > 0 && (
            <span className="rounded bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] text-amber-200">
              待回应 {stats.pending}
            </span>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {!collapsed && hiddenAffirmCount > 0 && (
            <button
              type="button"
              onClick={(e) => { e.stopPropagation(); setOnlySubstantive((v) => !v); }}
              className={`rounded border px-1.5 py-0.5 text-[10px] ${
                onlySubstantive
                  ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-200'
                  : 'border-slate-700 bg-slate-900 text-slate-300 hover:border-slate-600'
              }`}
              title="过滤纯肯定/无异议回复，只聚焦反驳与建议"
            >
              {onlySubstantive ? `显示全部(${critiques.length})` : `只看异议/建议(${substantiveCount})`}
            </button>
          )}
          <button
            type="button"
            onClick={(e) => { e.stopPropagation(); onToggleThread(thread.rootSeq); }}
            className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[10px] text-slate-300 hover:border-cyan-500/50 hover:text-cyan-200"
          >
            {collapsed ? '点开讨论' : '收起子话题'}
          </button>
        </div>
      </div>

      {collapsed ? (
        <button
          type="button"
          onClick={() => onToggleThread(thread.rootSeq)}
          className="w-full space-y-1 rounded-b-xl border-t border-slate-800/60 px-3.5 py-2 text-left text-[11px] transition hover:bg-slate-900/60"
        >
          <div className="truncate text-slate-200">
            <span className="font-mono text-cyan-300">发起观点: </span>{rootPreview || '（点击展开查看发言内容）'}
          </div>
          {verdictLine ? (
            <div className="truncate text-emerald-200/90">
              <span className="font-mono text-emerald-300">定案结论: </span>{verdictLine}
            </div>
          ) : (
            <div className="text-[10px] text-slate-500">
              点击展开查看 {stats.critiquesCount} 条群友意见{stats.hearingsCount > 0 ? `（含 ${stats.hearingsCount} 条互听）` : ''}{closings.length > 0 ? ` · ${closings.length} 条发起人回应` : ''}
            </div>
          )}
        </button>
      ) : (
        <div className="space-y-2.5 p-3">
          {/* Stage 1: Root Speaker Viewpoint */}
          <div className="space-y-1">
            <div className="text-[10px] font-semibold tracking-wide text-cyan-300">
              1. 观点发起（{thread.originator}）
            </div>
            {renderMsg(rootMsg, 'root')}
          </div>

          {/* Stage 2: All Members Peer Rebuttals + Nested Peer Hearings */}
          {(shownCritiques.length > 0 || orphanHearings.length > 0 || (onlySubstantive && hiddenAffirmCount > 0)) && (
            <div className="space-y-2 border-l-2 border-cyan-500/35 pl-3">
              <div className="flex items-center justify-between text-[10px] font-semibold text-slate-300">
                <span>2. 全员听后意见与质询（{critiques.length} 条意见{hearingsByCritique.size ? ` · 含交叉互听` : ''}）</span>
                {onlySubstantive && hiddenAffirmCount > 0 && (
                  <span className="text-slate-400">已折叠 {hiddenAffirmCount} 条肯定/无异议</span>
                )}
              </div>
              {shownCritiques.map((cr) => {
                const subHearings = hearingsByCritique.get(cr.seq) || [];
                return (
                  <div key={cr.seq} className="space-y-1.5">
                    {renderMsg(cr, 'critique')}
                    {subHearings.length > 0 && (
                      <div className="ml-2 space-y-1.5 border-l border-slate-700/80 pl-3">
                        <div className="text-[10px] text-slate-400">
                          针对 #{cr.seq} ({cr.sender_bot}) 的交叉互听 ({subHearings.length})
                        </div>
                        {subHearings.map((hm) => renderMsg(hm, 'hearing'))}
                      </div>
                    )}
                  </div>
                );
              })}
              {orphanHearings.length > 0 && (
                <div className="space-y-1.5">
                  {orphanHearings.map((hm) => renderMsg(hm, 'hearing'))}
                </div>
              )}
            </div>
          )}

          {/* Stage 3: Originator / Peer Closing Decisions */}
          {closings.length > 0 && (
            <div className="space-y-1.5 border-l-2 border-indigo-400/50 pl-3">
              <div className="flex items-center justify-between">
                <span className="text-[10px] font-semibold text-indigo-300">
                  3. 发起人思考与回应闭环（接受 / 否定 · {closings.length} 条）
                </span>
                {closings.length > 1 && (
                  <button
                    type="button"
                    onClick={() => setShowClosingsDetail((v) => !v)}
                    className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-300"
                  >
                    {showClosingsDetail ? '仅看主回应' : `展开全部(${closings.length})`}
                  </button>
                )}
              </div>
              {(showClosingsDetail ? closings : closings.slice(0, 1)).map((cm) => renderMsg(cm, 'closing'))}
            </div>
          )}

          {/* Stage 4: Captain Final Verdict */}
          {verdicts.length > 0 && (
            <div className="space-y-1.5 border-l-2 border-amber-400/60 pl-3">
              <div className="text-[10px] font-semibold text-amber-300">
                4. 队长定案收口
              </div>
              {verdicts.map((vm) => renderMsg(vm, 'verdict'))}
            </div>
          )}
        </div>
      )}
    </div>
  );
});

const GroupChatTab = memo(function GroupChatTab({ isActive = true, notify }) {
  const _savedGrp = useMemo(() => loadGroupSaved(), []);
  const [rooms, setRooms] = useState([]);
  const [models, setModels] = useState([]);
  const [selectedRoomId, setSelectedRoomId] = useState(() => _savedGrp.selectedRoomId || '');
  const [detail, setDetail] = useState(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [deleteConfirmRoom, setDeleteConfirmRoom] = useState(null);
  const [deleteConfirmMsg, setDeleteConfirmMsg] = useState(null);

  const [input, setInput] = useState('');
  const [pendingAttachments, setPendingAttachments] = useState([]);
  const [uploadingAttach, setUploadingAttach] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const fileInputRef = useRef(null);
  const [sending, setSending] = useState(false);
  const [clearOffsets, setClearOffsets] = useState(() => _savedGrp.clearOffsets || {});
  const [collapsedTreeIds, setCollapsedTreeIds] = useState(() => _savedGrp.collapsedTreeIds || {});
  const [collapsedMsgKeys, setCollapsedMsgKeys] = useState(() => _savedGrp.collapsedMsgKeys || {});
  const [showTreeSidebar, setShowTreeSidebar] = useState(() => _savedGrp.showTreeSidebar !== false);
  const [showMemberSidebar, setShowMemberSidebar] = useState(() => _savedGrp.showMemberSidebar !== false);
  const [showRoomMeta, setShowRoomMeta] = useState(() => _savedGrp.showRoomMeta !== false);
  const [streamViewMode, setStreamViewMode] = useState(() => _savedGrp.streamViewMode || 'threads');
  const [expandedThreads, setExpandedThreads] = useState(() => _savedGrp.expandedThreads || {});
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [composerHeight, setComposerHeight] = useState(() => {
    const h = Number(_savedGrp.composerHeight || 76);
    return Number.isFinite(h) ? Math.max(68, Math.min(420, h)) : 76;
  });
  const [treeWidth, setTreeWidth] = useState(() => {
    const w = Number(_savedGrp.treeWidth || TREE_WIDTH_DEFAULT);
    return Number.isFinite(w) ? Math.max(TREE_WIDTH_MIN, Math.min(TREE_WIDTH_MAX, w)) : TREE_WIDTH_DEFAULT;
  });
  const [memberWidth, setMemberWidth] = useState(() => {
    const w = Number(_savedGrp.memberWidth || MEMBER_WIDTH_DEFAULT);
    return Number.isFinite(w) ? Math.max(MEMBER_WIDTH_MIN, Math.min(MEMBER_WIDTH_MAX, w)) : MEMBER_WIDTH_DEFAULT;
  });
  const [draggingPane, setDraggingPane] = useState('');
  const [showGroupDesktop, setShowGroupDesktop] = useState(() => Boolean(_savedGrp.showGroupDesktop));
  const [groupDesktopBot, setGroupDesktopBot] = useState(() => String(_savedGrp.groupDesktopBot || ''));
  const [groupDeskWidth, setGroupDeskWidth] = useState(() => {
    const w = Number(_savedGrp.groupDeskWidth || GROUP_DESK_WIDTH_DEFAULT);
    return Number.isFinite(w) ? Math.max(GROUP_DESK_WIDTH_MIN, Math.min(GROUP_DESK_WIDTH_MAX, w)) : GROUP_DESK_WIDTH_DEFAULT;
  });
  const splitContainerRef = useRef(null);
  const [memberModelsCatalog, setMemberModelsCatalog] = useState({});
  const [expandedAcctCursor, setExpandedAcctCursor] = useState({});
  const matchedDetail = detail?.room?.room_id === selectedRoomId ? detail : null;

  const [editingMsgSeq, setEditingMsgSeq] = useState(null);
  const [editMsgText, setEditMsgText] = useState('');
  const [editMsgBusy, setEditMsgBusy] = useState(false);

  const [editRoomTarget, setEditRoomTarget] = useState(null);
  const [editTitle, setEditTitle] = useState('');
  const [editTopicAnchor, setEditTopicAnchor] = useState('');
  const [editCaptain, setEditCaptain] = useState('');
  const [editViceCaptain, setEditViceCaptain] = useState('');
  const [editMode, setEditMode] = useState('debate');
  const [editDepth, setEditDepth] = useState('high');
  const [editListenMode, setEditListenMode] = useState('all_hear_all');
  const [editHearMaxRounds, setEditHearMaxRounds] = useState(2);
  const [editMembers, setEditMembers] = useState([]);
  const [editShowAccount, setEditShowAccount] = useState(true);
  const [editShowSessionId, setEditShowSessionId] = useState(true);
  const [editShowColor, setEditShowColor] = useState(true);
  const [editHealthInterval, setEditHealthInterval] = useState(0);
  const [editLinkedTs, setEditLinkedTs] = useState('');
  const [editMemberModels, setEditMemberModels] = useState({});
  const [editMemberAccountModels, setEditMemberAccountModels] = useState({});
  const [editRoomBusy, setEditRoomBusy] = useState(false);

  const [createOpen, setCreateOpen] = useState(false);
  const [creatingRoom, setCreatingRoom] = useState(false);
  const pollBusyRef = useRef(false);
  const [createKind, setCreateKind] = useState('root'); // 'root' | 'sub'
  const [formTitle, setFormTitle] = useState('');
  const [formCaptain, setFormCaptain] = useState('antigravity');
  const [formMode, setFormMode] = useState('debate');
  const [formDepth, setFormDepth] = useState('high');
  const [formListenMode, setFormListenMode] = useState('all_hear_all');
  const [formHearMaxRounds, setFormHearMaxRounds] = useState(2);
  const [formMembers, setFormMembers] = useState(['antigravity', 'claude', 'cursor', 'chatgpt', 'geminiweb']);
  const [formMemberModels, setFormMemberModels] = useState({});
  const [formMemberAccountModels, setFormMemberAccountModels] = useState({});
  const [formPreflight, setFormPreflight] = useState(true);

  const [preflightBusy, setPreflightBusy] = useState(false);
  const [retroBusy, setRetroBusy] = useState(false);
  const [reportBusy, setReportBusy] = useState(false);
  const [reportModalOpen, setReportModalOpen] = useState(false);
  const [showRepairNodes, setShowRepairNodes] = useState(false);
  const [showReportSidebar, setShowReportSidebar] = useState(false);
  const [showReportComposer, setShowReportComposer] = useState(true);
  const [artifactPreview, setArtifactPreview] = useState(null);

  const [orchOpen, setOrchOpen] = useState(false);
  const [orchMode, setOrchMode] = useState('debate');
  const [orchTask, setOrchTask] = useState('');
  const [orchTopics, setOrchTopics] = useState([
    '议题 1：审计单聊与多标签页工作区是否真实复用官方底座并支持 Clear 与在线安装',
    '议题 2：审计树形群聊与 @卡座及 Verifier 记分卡复盘闭环是否完整闭环',
  ]);
  const [orchBusy, setOrchBusy] = useState(false);

  const [capModalOpen, setCapModalOpen] = useState(false);
  const [capTarget, setCapTarget] = useState('antigravity');
  const [viceTarget, setViceTarget] = useState('');
  const [capWake, setCapWake] = useState(true);
  const [capInterrupt, setCapInterrupt] = useState(true);
  const [capSyncSub, setCapSyncSub] = useState(false);
  const [capLinkedTs, setCapLinkedTs] = useState('');
  const [capReason, setCapReason] = useState('manual_webui');
  const [capBusy, setCapBusy] = useState(false);

  const streamRef = useRef(null);
  const activeRoomRef = useRef(selectedRoomId);
  const detailAbortRef = useRef(null);
  const detailCacheRef = useRef({});
  const detailSigRef = useRef({});
  const roomsSigRef = useRef('');
  const modelsSigRef = useRef('');
  const catalogSigRef = useRef('');
  const detailReqSeqRef = useRef(0);
  const prevMsgStateRef = useRef({ rid: '', len: 0 });

  useEffect(() => {
    try {
      localStorage.setItem(
        GROUP_STORAGE_KEY,
        JSON.stringify({
          selectedRoomId,
          clearOffsets,
          collapsedTreeIds,
          collapsedMsgKeys,
          showTreeSidebar,
          showMemberSidebar,
          showRoomMeta,
          streamViewMode,
          showGroupDesktop,
          groupDesktopBot,
          groupDeskWidth,
          expandedThreads,
          composerHeight,
          treeWidth,
          memberWidth,
        }),
      );
    } catch {}
  }, [
    selectedRoomId,
    clearOffsets,
    collapsedTreeIds,
    collapsedMsgKeys,
    showTreeSidebar,
    showMemberSidebar,
    showRoomMeta,
    streamViewMode,
    expandedThreads,
    composerHeight,
    treeWidth,
    memberWidth,
  ]);

  useEffect(() => {
    if (!isFullscreen) return undefined;
    const onKey = (e) => {
      if (e.key === 'Escape' && !createOpen && !editRoomTarget && !capModalOpen && !orchOpen && !reportModalOpen && !artifactPreview && !deleteConfirmRoom) {
        setIsFullscreen(false);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [isFullscreen, createOpen, editRoomTarget, capModalOpen, orchOpen, reportModalOpen, artifactPreview, deleteConfirmRoom]);

  function expandAncestorsFor(rid, roomsList) {
    if (!rid || !Array.isArray(roomsList) || !roomsList.length) return;
    const parentById = new Map(roomsList.map((r) => [r.room_id, r.parent_id || '']));
    const ancestors = [];
    let cur = parentById.get(rid) || '';
    const guard = new Set();
    while (cur && !guard.has(cur)) {
      guard.add(cur);
      ancestors.push(cur);
      cur = parentById.get(cur) || '';
    }
    if (!ancestors.length) return;
    setCollapsedTreeIds((prev) => {
      if (!ancestors.some((a) => prev[a])) return prev;
      const next = { ...prev };
      ancestors.forEach((a) => {
        delete next[a];
      });
      return next;
    });
  }

  function selectRoomClean(rid, roomsHint = null) {
    setEditingMsgSeq(null);
    setEditMsgText('');
    if (!rid) {
      activeRoomRef.current = '';
      setSelectedRoomId('');
      setDetail(null);
      return;
    }
    if (detailAbortRef.current) {
      try { detailAbortRef.current.abort(); } catch {}
      detailAbortRef.current = null;
    }
    const list = roomsHint || rooms;
    expandAncestorsFor(rid, list);
    activeRoomRef.current = rid;
    setSelectedRoomId(rid);
    const cached = detailCacheRef.current[rid];
    if (cached && cached.room?.room_id === rid) {
      setDetail(cached);
    } else {
      const stub = list.find((r) => r.room_id === rid) || null;
      setDetail(stub ? { ok: true, room: stub, messages: [], cursors: [], wait_stalls: [], retrospective: null, running: false } : null);
    }
  }

  async function fetchRoomsOnly(silent = false) {
    try {
      const rmRes = await apiFetch('/api/group-chat/rooms');
      const rmList = Array.isArray(rmRes?.rooms) ? rmRes.rooms : [];
      const sig = JSON.stringify(rmList);
      if (sig !== roomsSigRef.current) {
        roomsSigRef.current = sig;
        setRooms(rmList);
      }
      const curId = activeRoomRef.current;
      if (!curId && rmList.length) {
        selectRoomClean(rmList[0].room_id, rmList);
      } else if (curId && rmList.length && !rmList.some((r) => r.room_id === curId)) {
        selectRoomClean(rmList[0].room_id, rmList);
      }
    } catch (e) {
      if (!silent) notify(`加载群聊列表失败: ${e.message}`, 'error');
    }
  }

  async function fetchModelsOnly() {
    try {
      const [mdRes, mmRes] = await Promise.all([
        apiFetch('/api/solo/models'),
        apiFetch('/api/group-chat/member-models').catch(() => null),
      ]);
      const mdList = Array.isArray(mdRes?.models) ? mdRes.models : [];
      const mdSig = JSON.stringify(mdList);
      if (mdSig !== modelsSigRef.current) {
        modelsSigRef.current = mdSig;
        setModels(mdList);
      }
      if (mmRes?.bots && typeof mmRes.bots === 'object') {
        const catSig = JSON.stringify(mmRes.bots);
        if (catSig !== catalogSigRef.current) {
          catalogSigRef.current = catSig;
          setMemberModelsCatalog(mmRes.bots);
        }
      }
    } catch {}
  }

  async function fetchRoomsAndModels() {
    await Promise.all([fetchRoomsOnly(false), fetchModelsOnly()]);
  }

  async function fetchDetail(rid, silent = false) {
    if (!rid) return;
    const mySeq = ++detailReqSeqRef.current;
    let ctrl = null;
    if (!silent) {
      if (detailAbortRef.current) {
        try { detailAbortRef.current.abort(); } catch {}
      }
      ctrl = new AbortController();
      detailAbortRef.current = ctrl;
      setLoadingDetail(true);
    }
    try {
      const res = await apiFetch(
        `/api/group-chat/rooms/${encodeURIComponent(rid)}`,
        ctrl ? { signal: ctrl.signal } : {},
      );
      if (activeRoomRef.current !== rid || (!silent && mySeq !== detailReqSeqRef.current)) return;
      if (res?.room?.room_id === rid) {
        const nextSig = JSON.stringify(res);
        if (!silent || nextSig !== detailSigRef.current[rid]) {
          detailSigRef.current[rid] = nextSig;
          detailCacheRef.current[rid] = res;
          setDetail(res);
        }
      }
    } catch (e) {
      if (e?.name === 'AbortError') return;
      if (!silent && activeRoomRef.current === rid) notify(`加载群聊详情失败: ${e.message}`, 'error');
    } finally {
      if (!silent && activeRoomRef.current === rid) setLoadingDetail(false);
    }
  }

  useEffect(() => {
    fetchRoomsAndModels();
    return () => {
      try { detailAbortRef.current?.abort(); } catch {}
    };
  }, []);

  useEffect(() => {
    activeRoomRef.current = selectedRoomId;
    if (selectedRoomId) {
      fetchDetail(selectedRoomId);
    } else {
      setDetail(null);
    }
  }, [selectedRoomId]);

  useEffect(() => {
    if (!selectedRoomId) return undefined;
    const fast = Boolean(matchedDetail?.running || matchedDetail?.preflight_running || matchedDetail?.room?.status === 'running');
    const ms = fast ? 1800 : 5000;
    const t = setInterval(() => {
      if (pollBusyRef.current) return;
      pollBusyRef.current = true;
      Promise.all([fetchDetail(selectedRoomId, true), fetchRoomsOnly(true)]).finally(() => {
        pollBusyRef.current = false;
      });
    }, ms);
    return () => clearInterval(t);
  }, [selectedRoomId, matchedDetail?.running, matchedDetail?.preflight_running, matchedDetail?.room?.status]);

  const reportModalScrollRef = useRef(null);

  useEffect(() => {
    if (!streamRef.current) return;
    const msgLen = Number(matchedDetail?.messages?.length || 0);
    const prev = prevMsgStateRef.current;
    const switched = prev.rid !== selectedRoomId;
    const grew = prev.rid === selectedRoomId && msgLen > prev.len;
    prevMsgStateRef.current = { rid: selectedRoomId, len: msgLen };
    if (!switched && !grew) return;
    const activeRoom = matchedDetail?.room || rooms.find((r) => r.room_id === selectedRoomId);
    const isReportRoom = activeRoom?.kind === 'report' || String(selectedRoomId || '').startsWith('rpt_');
    if (isReportRoom) {
      streamRef.current.scrollTop = 0;
    } else {
      streamRef.current.scrollTop = streamRef.current.scrollHeight;
    }
  }, [selectedRoomId, matchedDetail?.room?.kind, matchedDetail?.messages?.length]);

  useEffect(() => {
    if (reportModalOpen && reportModalScrollRef.current) {
      reportModalScrollRef.current.scrollTop = 0;
    }
  }, [reportModalOpen]);

  const roomTree = useMemo(() => {
    const byId = new Map();
    rooms.forEach((r) => byId.set(r.room_id, { ...r, children: [] }));
    const roots = [];
    rooms.forEach((r) => {
      const node = byId.get(r.room_id);
      if (r.parent_id && byId.has(r.parent_id)) {
        byId.get(r.parent_id).children.push(node);
      } else {
        roots.push(node);
      }
    });
    const kindRank = (k) => (k === 'report' ? 0 : k === 'retro' ? 1 : k === 'sub' ? 2 : k === 'repair' ? 3 : 4);
    const sortAndRollup = (node) => {
      const ownSpeakTs = Number(node.last_speak_at || 0);
      const ownMsgTs = Number(node.last_msg_at || 0);
      let subMaxSpeakTs = 0;
      let subMaxSpeaker = '';
      let subMaxMsgTs = 0;
      if (node.children?.length) {
        node.children.sort((a, b) => kindRank(a.kind) - kindRank(b.kind) || (a.created_at || 0) - (b.created_at || 0));
        node.children.forEach((ch) => {
          sortAndRollup(ch);
          const chEffSpeak = Math.max(Number(ch.last_speak_at || 0), Number(ch._subMaxSpeakTs || 0));
          if (chEffSpeak > subMaxSpeakTs) {
            subMaxSpeakTs = chEffSpeak;
            subMaxSpeaker = Number(ch.last_speak_at || 0) >= Number(ch._subMaxSpeakTs || 0)
              ? (ch.last_speaker || '')
              : (ch._subMaxSpeaker || '');
          }
          const chEffMsg = Math.max(Number(ch.last_msg_at || 0), Number(ch._subMaxMsgTs || 0));
          if (chEffMsg > subMaxMsgTs) subMaxMsgTs = chEffMsg;
        });
      }
      node._ownSpeakTs = ownSpeakTs;
      node._ownMsgTs = ownMsgTs;
      node._subMaxSpeakTs = subMaxSpeakTs;
      node._subMaxSpeaker = subMaxSpeaker;
      node._subMaxMsgTs = subMaxMsgTs;
    };
    roots.forEach(sortAndRollup);
    return roots;
  }, [rooms]);

  const collapsibleTreeIds = useMemo(() => {
    const ids = [];
    const walk = (node) => {
      if (node.kind === 'repair' && !showRepairNodes && node.room_id !== selectedRoomId) return;
      const vis = (node.children || []).filter((ch) => !(ch.kind === 'repair' && !showRepairNodes && ch.room_id !== selectedRoomId));
      if (vis.length > 0) ids.push(node.room_id);
      vis.forEach(walk);
    };
    roomTree.forEach(walk);
    return ids;
  }, [roomTree, showRepairNodes, selectedRoomId]);

  const allTreeCollapsed = collapsibleTreeIds.length > 0 && collapsibleTreeIds.every((id) => Boolean(collapsedTreeIds[id]));

  function toggleTreeNode(rid, e) {
    e?.stopPropagation?.();
    setCollapsedTreeIds((prev) => ({ ...prev, [rid]: !prev[rid] }));
  }

  function toggleCollapseAllTree() {
    if (allTreeCollapsed) {
      setCollapsedTreeIds({});
    } else {
      const next = {};
      collapsibleTreeIds.forEach((id) => {
        next[id] = true;
      });
      setCollapsedTreeIds(next);
    }
  }

  function openEditModal(node, e) {
    e?.stopPropagation?.();
    if (!node) return;
    const st = node.settings || {};
    const mList = Array.isArray(node.members) && node.members.length ? [...node.members] : [node.captain || 'antigravity'];
    setEditRoomTarget(node);
    setEditTitle(node.title || '');
    setEditTopicAnchor(node.topic_anchor || '');
    setEditMembers(mList);
    setEditCaptain(node.captain && mList.includes(node.captain) ? node.captain : mList[0]);
    setEditViceCaptain(node.vice_captain && mList.includes(node.vice_captain) && node.vice_captain !== node.captain ? node.vice_captain : '');
    setEditMode(node.mode || 'debate');
    setEditDepth(node.depth_level || 'high');
    setEditListenMode(node.listen_mode || st.listen_mode || 'all_hear_all');
    setEditHearMaxRounds(Number(node.hear_max_rounds || st.hear_max_rounds || 2));
    setEditShowAccount(st.show_account !== false);
    setEditShowSessionId(st.show_session_id !== false);
    setEditShowColor(st.show_color !== false);
    setEditHealthInterval(Number(st.health_check_interval_sec || 0));
    setEditLinkedTs(st.linked_thread_ts || '');
    setEditMemberModels({ ...(st.member_models || {}) });
    setEditMemberAccountModels({ ...(st.member_account_models || {}) });
    setEditRoomBusy(false);
    void fetchModelsOnly();
  }

  function toggleEditMember(id) {
    setEditMembers((prev) => {
      if (prev.includes(id)) {
        if (prev.length <= 1) {
          notify('至少保留 1 名群成员', 'warning');
          return prev;
        }
        const next = prev.filter((x) => x !== id);
        setEditCaptain((cur) => (next.includes(cur) ? cur : next[0]));
        setEditViceCaptain((cur) => (next.includes(cur) ? cur : ''));
        return next;
      }
      return [...prev, id];
    });
  }

  async function submitEditRoom(e) {
    e?.preventDefault?.();
    if (!editRoomTarget || editRoomBusy) return;
    const cleanTitle = editTitle.trim();
    if (!cleanTitle) {
      notify('群名称不能为空', 'warning');
      return;
    }
    if (!editMembers.length) {
      notify('至少保留 1 名群成员', 'warning');
      return;
    }
    const effCap = editMembers.includes(editCaptain) ? editCaptain : editMembers[0];
    const effVice = editViceCaptain && editMembers.includes(editViceCaptain) && editViceCaptain !== effCap ? editViceCaptain : '';
    setEditRoomBusy(true);
    try {
      const res = await apiFetch(`/api/group-chat/rooms/${encodeURIComponent(editRoomTarget.room_id)}`, {
        method: 'PATCH',
        body: JSON.stringify({
          title: cleanTitle,
          topic_anchor: editTopicAnchor.trim(),
          members: editMembers,
          captain: effCap,
          vice_captain: effVice,
          mode: editMode,
          depth_level: editDepth,
          listen_mode: editListenMode,
          hear_max_rounds: Number(editHearMaxRounds || 2),
          settings: {
            show_account: editShowAccount,
            show_session_id: editShowSessionId,
            show_color: editShowColor,
            member_models: editMemberModels,
            member_account_models: editMemberAccountModels,
            health_check_interval_sec: Number(editHealthInterval || 0),
            linked_thread_ts: editLinkedTs.trim(),
          },
        }),
      });
      const updatedRoom = res?.room;
      if (updatedRoom) {
        setRooms((prev) => prev.map((r) => (r.room_id === updatedRoom.room_id ? updatedRoom : r)));
        const cached = detailCacheRef.current[updatedRoom.room_id];
        if (cached) {
          detailCacheRef.current[updatedRoom.room_id] = { ...cached, room: updatedRoom };
        }
        if (selectedRoomId === updatedRoom.room_id) {
          setDetail((prev) => (prev ? { ...prev, room: updatedRoom } : prev));
        }
      }
      const rid = editRoomTarget.room_id;
      setEditRoomTarget(null);
      notify(`已保存群聊「${updatedRoom?.title || cleanTitle}」的编辑`, 'success');
      await fetchRoomsOnly(true);
      if (selectedRoomId === rid) {
        await fetchDetail(rid, true);
      }
    } catch (err) {
      notify(`保存编辑失败: ${err.message}`, 'error');
    } finally {
      setEditRoomBusy(false);
    }
  }

  function msgKey(seq) {
    return `${selectedRoomId}:${seq}`;
  }

  function isMsgCollapsed(seq) {
    return Boolean(collapsedMsgKeys[msgKey(seq)]);
  }

  function toggleMsgCollapse(seq) {
    const k = msgKey(seq);
    setCollapsedMsgKeys((prev) => ({ ...prev, [k]: !prev[k] }));
  }

  function startEditMsg(m) {
    if (!m) return;
    const k = msgKey(m.seq);
    setCollapsedMsgKeys((prev) => (prev[k] ? { ...prev, [k]: false } : prev));
    setEditingMsgSeq(m.seq);
    setEditMsgText(String(m.text || ''));
  }

  function cancelEditMsg() {
    setEditingMsgSeq(null);
    setEditMsgText('');
  }

  async function saveEditMsg(seq) {
    if (!curRoom || editMsgBusy) return;
    const clean = (editMsgText || '').trim();
    if (!clean) {
      notify('消息内容不能为空', 'warning');
      return;
    }
    setEditMsgBusy(true);
    try {
      const res = await apiFetch(
        `/api/group-chat/rooms/${encodeURIComponent(curRoom.room_id)}/messages/${encodeURIComponent(seq)}`,
        {
          method: 'PATCH',
          body: JSON.stringify({ text: clean }),
        },
      );
      if (res?.message) {
        setDetail((prev) => {
          if (!prev) return prev;
          const nextMsgs = (prev.messages || []).map((x) => (x.seq === seq ? res.message : x));
          const next = { ...prev, messages: nextMsgs };
          detailCacheRef.current[curRoom.room_id] = next;
          return next;
        });
      }
      setEditingMsgSeq(null);
      setEditMsgText('');
      notify(`已保存消息 #${seq} 的修改`, 'success');
      void fetchDetail(curRoom.room_id, true);
    } catch (err) {
      notify(`编辑消息失败: ${err.message}`, 'error');
    } finally {
      setEditMsgBusy(false);
    }
  }

  async function confirmDeleteMsg() {
    if (!curRoom || !deleteConfirmMsg) return;
    const seq = deleteConfirmMsg.seq;
    try {
      await apiFetch(
        `/api/group-chat/rooms/${encodeURIComponent(curRoom.room_id)}/messages/${encodeURIComponent(seq)}`,
        { method: 'DELETE' },
      );
      setDeleteConfirmMsg(null);
      if (editingMsgSeq === seq) cancelEditMsg();
      setDetail((prev) => {
        if (!prev) return prev;
        const nextMsgs = (prev.messages || []).filter((x) => x.seq !== seq);
        const next = { ...prev, messages: nextMsgs };
        detailCacheRef.current[curRoom.room_id] = next;
        return next;
      });
      notify(`已删除消息 #${seq}`, 'success');
      void fetchDetail(curRoom.room_id, true);
    } catch (err) {
      notify(`删除消息失败: ${err.message}`, 'error');
    }
  }

  const curRoom = matchedDetail?.room || null;
  const allMsgs = matchedDetail?.messages || [];
  const clearOffset = clearOffsets[selectedRoomId] || 0;
  const visibleMsgs = useMemo(() => allMsgs.slice(clearOffset), [allMsgs, clearOffset]);
  const interactionEvents = matchedDetail?.interaction_events || [];
  const groupedStream = useMemo(
    () => buildTopicGroupedStream(visibleMsgs, interactionEvents),
    [visibleMsgs, interactionEvents],
  );
  const hasAnyThreads = groupedStream.items.some((x) => x.kind === 'thread');
  const allThreadSeqs = useMemo(
    () => groupedStream.items.filter((x) => x.kind === 'thread').map((x) => x.rootSeq),
    [groupedStream],
  );
  const expandedCount = useMemo(
    () => allThreadSeqs.filter((seq) => Boolean(expandedThreads[`${selectedRoomId}:${seq}`])).length,
    [allThreadSeqs, expandedThreads, selectedRoomId],
  );
  const allThreadsExpanded = allThreadSeqs.length > 0 && expandedCount === allThreadSeqs.length;
  const toggleThreadCollapse = useCallback((rootSeq) => {
    if (!selectedRoomId) return;
    const k = `${selectedRoomId}:${rootSeq}`;
    setExpandedThreads((p) => ({ ...p, [k]: !p[k] }));
  }, [selectedRoomId]);
  const toggleAllThreads = useCallback(() => {
    if (!selectedRoomId || !allThreadSeqs.length) return;
    setExpandedThreads((prev) => {
      const next = { ...prev };
      if (allThreadsExpanded) {
        allThreadSeqs.forEach((seq) => { delete next[`${selectedRoomId}:${seq}`]; });
      } else {
        allThreadSeqs.forEach((seq) => { next[`${selectedRoomId}:${seq}`] = true; });
      }
      return next;
    });
  }, [selectedRoomId, allThreadSeqs, allThreadsExpanded]);
  const allMsgsCollapsed = visibleMsgs.length > 0 && visibleMsgs.every((m) => Boolean(collapsedMsgKeys[`${selectedRoomId}:${m.seq}`]));
  function toggleCollapseAllMsgs() {
    if (!selectedRoomId || !visibleMsgs.length) return;
    setCollapsedMsgKeys((prev) => {
      const next = { ...prev };
      if (allMsgsCollapsed) {
        visibleMsgs.forEach((m) => {
          delete next[`${selectedRoomId}:${m.seq}`];
        });
      } else {
        visibleMsgs.forEach((m) => {
          next[`${selectedRoomId}:${m.seq}`] = true;
        });
      }
      return next;
    });
  }
  const rightSidebarVisible = curRoom?.kind === 'report' ? showReportSidebar : showMemberSidebar;
  const effectiveGroupDesktopBot = groupDesktopBot || curRoom?.captain || curRoom?.members?.[0] || 'antigravity';
  const startGroupDeskResize = useCallback((e) => {
    if (e.button !== 0 && e.pointerType === 'mouse') return;
    e.preventDefault();
    e.stopPropagation();
    const startX = e.clientX;
    const startW = groupDeskWidth;
    const containerW = splitContainerRef.current?.getBoundingClientRect().width || window.innerWidth;
    const usedOther = (showTreeSidebar ? treeWidth + 12 : 0) + (rightSidebarVisible ? memberWidth + 12 : 0);
    const maxW = Math.min(GROUP_DESK_WIDTH_MAX, Math.max(GROUP_DESK_WIDTH_MIN, containerW - usedOther - CENTER_WIDTH_MIN - 12));
    setDraggingPane('botdesk');
    const prevCursor = document.body.style.cursor;
    const prevSelect = document.body.style.userSelect;
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';
    const onMove = (ev) => {
      const nextW = Math.round(Math.max(GROUP_DESK_WIDTH_MIN, Math.min(maxW, startW + (startX - ev.clientX))));
      setGroupDeskWidth(nextW);
    };
    const onUp = () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      window.removeEventListener('pointercancel', onUp);
      document.body.style.cursor = prevCursor;
      document.body.style.userSelect = prevSelect;
      setDraggingPane('');
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
  }, [groupDeskWidth, showTreeSidebar, treeWidth, rightSidebarVisible, memberWidth]);
  const startPaneResize = useCallback((side, e) => {
    if (e.button !== 0 && e.pointerType === 'mouse') return;
    e.preventDefault();
    e.stopPropagation();
    const startX = e.clientX;
    const startW = side === 'tree' ? treeWidth : memberWidth;
    const containerW = splitContainerRef.current?.getBoundingClientRect().width || window.innerWidth;
    const otherW = side === 'tree'
      ? (rightSidebarVisible ? memberWidth : 0)
      : (showTreeSidebar ? treeWidth : 0);
    const splittersW = (showTreeSidebar ? 12 : 0) + (rightSidebarVisible ? 12 : 0);
    const minW = side === 'tree' ? TREE_WIDTH_MIN : MEMBER_WIDTH_MIN;
    const maxByContainer = Math.max(minW, containerW - otherW - CENTER_WIDTH_MIN - splittersW);
    const maxW = Math.min(side === 'tree' ? TREE_WIDTH_MAX : MEMBER_WIDTH_MAX, maxByContainer);

    setDraggingPane(side);
    const prevCursor = document.body.style.cursor;
    const prevSelect = document.body.style.userSelect;
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';

    const onMove = (ev) => {
      const delta = side === 'tree' ? (ev.clientX - startX) : (startX - ev.clientX);
      const nextW = Math.round(Math.max(minW, Math.min(maxW, startW + delta)));
      if (side === 'tree') setTreeWidth(nextW);
      else setMemberWidth(nextW);
    };
    const onUp = () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      window.removeEventListener('pointercancel', onUp);
      document.body.style.cursor = prevCursor;
      document.body.style.userSelect = prevSelect;
      setDraggingPane('');
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
  }, [treeWidth, memberWidth, showTreeSidebar, rightSidebarVisible]);
  const settings = curRoom?.settings || { show_account: true, show_session_id: true, show_color: true };
  const progress = curRoom?.progress || {};
  const retroFromList = useMemo(
    () => (curRoom ? rooms.find((r) => r.parent_id === curRoom.room_id && r.kind === 'retro') || null : null),
    [rooms, curRoom?.room_id]
  );
  const reportFromList = useMemo(
    () => (curRoom ? rooms.find((r) => r.parent_id === curRoom.room_id && r.kind === 'report') || null : null),
    [rooms, curRoom?.room_id]
  );
  const retro = matchedDetail?.retrospective || (retroFromList ? { retro_room_id: retroFromList.room_id, host_captain: retroFromList.captain } : null);
  const reportRoomId = matchedDetail?.report_room_id || reportFromList?.room_id || '';
  const finalReportMsg = useMemo(() => {
    for (let i = allMsgs.length - 1; i >= 0; i -= 1) {
      if (allMsgs[i]?.msg_kind === 'final_report') return allMsgs[i];
    }
    return null;
  }, [allMsgs]);

  const captainRoleInfo = useMemo(() => {
    const cap = String(curRoom?.captain || '').trim();
    const former = new Set();
    const addFormer = (b) => {
      const name = String(b || '').trim();
      if (name && name !== cap) former.add(name);
    };
    (curRoom?.former_captains || []).forEach(addFormer);
    (curRoom?.progress?.captain_history || []).forEach((h) => {
      if (h && typeof h === 'object') {
        addFormer(h.from);
        addFormer(h.to);
      }
    });
    (allMsgs || []).forEach((m) => {
      if (m?.dual?.kind === 'handover' || m?.dual?.human_visual?.kind === 'handover') {
        const hv = m.dual?.human_visual || m.dual;
        addFormer(hv?.from);
        addFormer(hv?.to);
      } else if (m?.msg_kind === 'captain_handover' || m?.msg_kind === 'succession_notice') {
        const match = String(m.text || '').match(/`([^`]+)`\s*→\s*`([^`]+)`/);
        if (match) {
          addFormer(match[1]);
          addFormer(match[2]);
        }
      }
    });
    const getRole = (bot) => {
      const b = String(bot || '').trim();
      if (!b || b === 'human' || b === 'system') return null;
      if (b === cap) return 'captain';
      if (former.has(b)) return 'former';
      return null;
    };
    return { captain: cap, former, getRole };
  }, [curRoom?.room_id, curRoom?.captain, curRoom?.former_captains, curRoom?.progress?.captain_history, allMsgs]);

  function openCreateModal(kind = 'root') {
    setCreateKind(kind);
    const availIds = models.map((m) => m.id);
    if (kind === 'sub' && curRoom) {
      setFormTitle(`${curRoom.title} - 子议题`);
      setFormCaptain(curRoom.captain || availIds[0] || 'antigravity');
      setFormMembers([...(curRoom.members || [])]);
      setFormMode(curRoom.mode || 'debate');
      setFormDepth(curRoom.depth_level || 'high');
      setFormListenMode(curRoom.listen_mode || curRoom.settings?.listen_mode || 'all_hear_all');
      setFormHearMaxRounds(Number(curRoom.hear_max_rounds || curRoom.settings?.hear_max_rounds || 2));
      setFormMemberModels({ ...(curRoom.settings?.member_models || {}) });
      setFormMemberAccountModels({ ...(curRoom.settings?.member_account_models || {}) });
    } else {
      setFormTitle('AI 多议题联合评审群');
      const defList = availIds.length ? availIds.slice(0, 5) : ['antigravity', 'claude', 'cursor', 'chatgpt', 'geminiweb'];
      setFormMembers(defList);
      setFormCaptain(defList.includes('antigravity') ? 'antigravity' : defList[0]);
      setFormMode('debate');
      setFormDepth('high');
      setFormListenMode('all_hear_all');
      setFormHearMaxRounds(2);
      setFormMemberModels({});
      setFormMemberAccountModels({});
    }
    setFormPreflight(true);
    setCreateOpen(true);
    void fetchModelsOnly();
  }

  function toggleMember(id) {
    setFormMembers((prev) => {
      const next = prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id];
      setFormCaptain((cur) => (next.includes(cur) ? cur : (next[0] || '')));
      return next;
    });
  }

  async function submitCreateRoom(e) {
    e?.preventDefault?.();
    if (creatingRoom) return;
    if (!formMembers.length) {
      notify('至少保留 1 名群成员', 'warning');
      return;
    }
    const effCaptain = formMembers.includes(formCaptain) ? formCaptain : formMembers[0];
    setCreatingRoom(true);
    try {
      const res = await apiFetch('/api/group-chat/rooms', {
        method: 'POST',
        body: JSON.stringify({
          title: formTitle.trim() || 'AI 联合评审群',
          members: formMembers,
          captain: effCaptain,
          mode: formMode,
          depth_level: formDepth,
          listen_mode: formListenMode,
          hear_max_rounds: Number(formHearMaxRounds || 2),
          parent_room_id: createKind === 'sub' && curRoom ? curRoom.room_id : '',
          kind: createKind,
          preflight: formPreflight,
          member_models: formMemberModels,
          member_account_models: formMemberAccountModels,
        }),
      });
      setCreateOpen(false);
      if (res?.room?.room_id) {
        const nextList = [res.room, ...rooms.filter((r) => r.room_id !== res.room.room_id)];
        setRooms(nextList);
        selectRoomClean(res.room.room_id, nextList);
      }
      void fetchRoomsOnly(true);
      notify(
        `${createKind === 'sub' ? '已创建同 Project 子群' : '已创建新主群'}: ${res?.room?.title}${
          res?.preflight_started ? ' · 正在发送全员保活检活消息' : ''
        }`,
        'success',
      );
    } catch (err) {
      notify(`创建失败: ${err.message}`, 'error');
    } finally {
      setCreatingRoom(false);
    }
  }

  function removeRoom(node, e) {
    e?.stopPropagation?.();
    setDeleteConfirmRoom(node);
  }

  async function confirmDeleteRoom() {
    if (!deleteConfirmRoom) return;
    const rid = deleteConfirmRoom.room_id;
    try {
      await apiFetch(`/api/group-chat/rooms/${encodeURIComponent(rid)}`, { method: 'DELETE' });
      delete detailCacheRef.current[rid];
      setDeleteConfirmRoom(null);
      notify(`已删除群聊 ${rid}`, 'success');
      await fetchRoomsAndModels();
    } catch (err) {
      notify(`删除失败: ${err.message}`, 'error');
    }
  }

  async function triggerRetrospective(rid = selectedRoomId) {
    if (!rid) return;
    setRetroBusy(true);
    try {
      const res = await apiFetch(`/api/group-chat/rooms/${encodeURIComponent(rid)}/retrospective`, {
        method: 'POST',
        body: JSON.stringify({ emit_message: true, interactive: true, create_subroom: true }),
      });
      await fetchRoomsAndModels();
      const targetRet = res?.retro_room_id || rid;
      selectRoomClean(targetRet);
      const cnt = Object.keys(res?.scorecard || {}).length;
      const hostCap = res?.host_captain || curRoom?.captain || '队长';
      notify(`🎓 队长 ${hostCap} 已完成复盘会议与成员自省确认（${cnt} 名成员），已进入复盘子群 ${targetRet}`, 'success');
    } catch (err) {
      notify(`复盘打分失败: ${err.message}`, 'error');
    } finally {
      setRetroBusy(false);
    }
  }

  async function triggerReportRoom(rid = selectedRoomId, synthesize = true, refresh = false) {
    if (!rid) return;
    setReportBusy(true);
    try {
      const res = await apiFetch(`/api/group-chat/rooms/${encodeURIComponent(rid)}/report`, {
        method: 'POST',
        body: JSON.stringify({ synthesize, refresh }),
      });
      await fetchRoomsAndModels();
      const targetRpt = res?.report_room_id || rid;
      selectRoomClean(targetRpt);
      await fetchDetail(targetRpt, true);
      notify(`📋 已进入专用任务汇报子群 ${targetRpt}`, 'success');
    } catch (err) {
      notify(`生成汇报子群失败: ${err.message}`, 'error');
    } finally {
      setReportBusy(false);
    }
  }

  async function triggerPreflight(rid = selectedRoomId) {
    if (!rid) return;
    setPreflightBusy(true);
    try {
      await apiFetch(`/api/group-chat/rooms/${encodeURIComponent(rid)}/preflight`, {
        method: 'POST',
        body: JSON.stringify({ emit_report: true }),
      });
      await fetchDetail(rid, true);
      notify('🩺 已启动全员保活检活与自动切号', 'info');
    } catch (err) {
      notify(`保活检测失败: ${err.message}`, 'error');
    } finally {
      setPreflightBusy(false);
    }
  }

  async function triggerRepairRoom(rid = selectedRoomId, failedBot = '', reason = '') {
    if (!rid) return;
    try {
      const res = await apiFetch(`/api/group-chat/rooms/${encodeURIComponent(rid)}/repair`, {
        method: 'POST',
        body: JSON.stringify({ failed_bot: failedBot, reason }),
      });
      await fetchRoomsAndModels();
      const targetId = res?.repair_room_id || rid;
      selectRoomClean(targetId);
      notify(`🔧 已启动极速旁路修理子群 ${targetId}（fast_repair ≤5分钟）`, 'info');
    } catch (err) {
      notify(`启动修理子群失败: ${err.message}`, 'error');
    }
  }

  const patchRoomSettings = useCallback(async (patch) => {
    const rid = activeRoomRef.current;
    if (!rid) return;
    try {
      const res = await apiFetch(`/api/group-chat/rooms/${encodeURIComponent(rid)}/settings`, {
        method: 'POST',
        body: JSON.stringify(patch),
      });
      if (res?.room) {
        setDetail((prev) => {
          if (!prev || prev.room?.room_id !== rid) return prev;
          const next = { ...prev, room: res.room };
          detailCacheRef.current[rid] = next;
          detailSigRef.current[rid] = JSON.stringify(next);
          return next;
        });
      }
      fetchRoomsOnly(true);
    } catch (err) {
      notify(`保存群设置失败: ${err.message}`, 'error');
    }
  }, [notify]);

  function openCaptainModal(preselectBot = '') {
    if (!curRoom) return;
    const allBots = models.length ? models.map((m) => m.id) : [...(curRoom.members || [])];
    const fallback = allBots.find((b) => b !== curRoom.captain) || curRoom.captain;
    setCapTarget(preselectBot || (curRoom.vice_captain && curRoom.vice_captain !== curRoom.captain ? curRoom.vice_captain : fallback));
    setViceTarget(curRoom.vice_captain || '');
    setCapWake(true);
    setCapInterrupt(true);
    setCapSyncSub(false);
    setCapLinkedTs(curRoom.settings?.linked_thread_ts || '');
    setCapReason('manual_webui');
    setCapModalOpen(true);
  }

  async function switchRoomCaptain(targetBot, opts = {}) {
    if (!curRoom || !targetBot) return;
    setCapBusy(true);
    try {
      const res = await apiFetch(`/api/group-chat/rooms/${encodeURIComponent(curRoom.room_id)}/captain`, {
        method: 'POST',
        body: JSON.stringify({
          captain: targetBot,
          vice_captain: opts.vice_captain ?? '',
          reason: opts.reason || 'manual_webui',
          wake: opts.wake !== undefined ? opts.wake : true,
          interrupt_running: opts.interrupt_running !== undefined ? opts.interrupt_running : true,
          sync_subrooms: Boolean(opts.sync_subrooms),
          linked_thread_ts: opts.linked_thread_ts || '',
        }),
      });
      setCapModalOpen(false);
      await Promise.all([fetchDetail(curRoom.room_id, true), fetchRoomsAndModels()]);
      const msg = res?.changed
        ? `👑 已将队长从 ${res.old_captain} 切换为 ${res.new_captain}（${res?.waking ? '已唤醒新队长无缝接管续跑' : '底层机制已同步'}）`
        : `👑 已同步队长 ${res?.new_captain || targetBot} 设置`;
      notify(msg, 'success');
    } catch (err) {
      notify(`切换队长失败: ${err.message}`, 'error');
    } finally {
      setCapBusy(false);
    }
  }

  const openReportArtifact = useCallback(async (rId, artifactPath) => {
    if (!rId || !artifactPath) return;
    setArtifactPreview({ roomId: rId, path: artifactPath, loading: true, error: '', data: null });
    try {
      const data = await apiFetch(
        `/api/group-chat/rooms/${encodeURIComponent(rId)}/artifact?path=${encodeURIComponent(artifactPath)}`,
      );
      setArtifactPreview({ roomId: rId, path: artifactPath, loading: false, error: '', data });
    } catch (err) {
      setArtifactPreview({ roomId: rId, path: artifactPath, loading: false, error: err.message || '加载失败', data: null });
    }
  }, []);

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

  async function sendGroupMsg(e, opts = {}) {
    e?.preventDefault?.();
    const fallbackImpl = opts && opts.implementSolution
      ? '请按当前汇报/定案方案直接动手修改目标代码与配置，并运行测试输出实测验证结果'
      : '';
    const text = (input || '').trim() || fallbackImpl;
    const attsToSend = pendingAttachments.slice();
    if (!text && !attsToSend.length) return;
    setInput('');
    setPendingAttachments([]);
    if (text === 'clear' || text === '/clear') {
      setClearOffsets((prev) => ({ ...prev, [selectedRoomId]: allMsgs.length }));
      return;
    }
    if (!curRoom) {
      if (text.toLowerCase().startsWith('/ngc')) {
        try {
          const res = await apiFetch('/api/group-chat/rooms', {
            method: 'POST',
            body: JSON.stringify({ command: text }),
          });
          await fetchRoomsAndModels();
          if (res?.room?.room_id) selectRoomClean(res.room.room_id, [res.room, ...rooms]);
          notify('已按 /ngc 创建主群', 'success');
        } catch (err) {
          notify(err.message, 'error');
        }
      } else {
        notify('请先在左侧选择或创建一个群聊', 'warning');
      }
      return;
    }
    setSending(true);
    try {
      const payload = { message: text, ...(attsToSend.length ? { attachments: attsToSend } : {}) };
      if (opts && typeof opts.reviseReport === 'boolean') {
        payload.revise_report = opts.reviseReport;
      }
      if (opts && typeof opts.implementSolution === 'boolean') {
        payload.implement_solution = opts.implementSolution;
      }
      const res = await apiFetch(`/api/group-chat/rooms/${encodeURIComponent(curRoom.room_id)}/message`, {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      if (res?.ngc_created) {
        await fetchRoomsAndModels();
        selectRoomClean(res.ngc_created.room_id, [res.ngc_created, ...rooms]);
        notify(`/ngc 已创建并切换至：${res.ngc_created.title}`, 'success');
      } else {
        if (res?.captain_switched?.changed) {
          notify(`👑 已将队长切换为 ${res.captain_switched.new_captain} 并同步底层机制`, 'success');
          fetchRoomsAndModels();
        }
        await fetchDetail(curRoom.room_id, true);
      }
    } catch (err) {
      notify(`发送失败: ${err.message}`, 'error');
    } finally {
      setSending(false);
    }
  }

  async function launchOrchestrate(e) {
    e?.preventDefault?.();
    if (!curRoom) return;
    const cleanTopics = orchTopics.map((x) => x.trim()).filter(Boolean);
    if (!cleanTopics.length && !orchTask.trim()) {
      notify('请至少填写 1 个议题或总任务说明', 'warning');
      return;
    }
    setOrchBusy(true);
    try {
      await apiFetch(`/api/group-chat/rooms/${encodeURIComponent(curRoom.room_id)}/orchestrate`, {
        method: 'POST',
        body: JSON.stringify({
          task: orchTask.trim() || `请队长主导团队对 ${cleanTopics.length} 个议题依次完成拆解、成员补充、逐轮辩论/分工、核验签字与复盘 Skill 提炼。`,
          topics: cleanTopics,
          mode: orchMode,
        }),
      });
      setOrchOpen(false);
      notify('已启动队长多议题闭环流程', 'success');
      fetchDetail(curRoom.room_id, true);
    } catch (err) {
      notify(`启动失败: ${err.message}`, 'error');
    } finally {
      setOrchBusy(false);
    }
  }

  function renderTreeNode(node, depth = 0) {
    if (node.kind === 'repair' && !showRepairNodes && node.room_id !== selectedRoomId) {
      return null;
    }
    const act = node.room_id === selectedRoomId;
    const showCol = node.settings?.show_color !== false;
    const icon = node.kind === 'retro' ? '🎓' : node.kind === 'repair' ? '🔧' : node.kind === 'report' ? '📋' : node.parent_id ? '🌿' : '📁';
    const cleanTitle = String(node.title || '').replace(/^(?:🎓|🔧|📋|🌿|📁)\s*/u, '');
    const allChildren = node.children || [];
    const visibleChildren = allChildren.filter((ch) => !(ch.kind === 'repair' && !showRepairNodes && ch.room_id !== selectedRoomId));
    const hiddenRepairs = allChildren.filter((ch) => ch.kind === 'repair' && ch.room_id !== selectedRoomId).length;
    const hasVisibleChildren = visibleChildren.length > 0;
    const isCollapsed = hasVisibleChildren && Boolean(collapsedTreeIds[node.room_id]);
    return (
      <div key={node.room_id} className="space-y-1">
        <div
          onClick={() => selectRoomClean(node.room_id)}
          style={{
            marginLeft: `${depth * 14}px`,
            borderLeftColor: showCol ? (node.kind === 'retro' ? '#a78bfa' : node.kind === 'repair' ? '#fb7185' : node.kind === 'report' ? '#fbbf24' : node.parent_id ? '#38bdf8' : '#34d399') : undefined,
          }}
          className={`flex cursor-pointer items-center justify-between gap-1 rounded-lg border px-2 py-1.5 text-xs transition ${
            showCol ? 'border-l-4' : ''
          } ${
            act
              ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-100'
              : node.kind === 'report'
                ? 'border-amber-500/45 bg-amber-500/10 text-amber-100 hover:bg-amber-500/15'
                : 'border-slate-800 bg-[#090d16] text-slate-300 hover:bg-slate-800/50'
          }`}
        >
          <div className="flex min-w-0 flex-1 items-start gap-1">
            {hasVisibleChildren ? (
              <button
                type="button"
                onClick={(e) => toggleTreeNode(node.room_id, e)}
                title={isCollapsed ? `展开 ${visibleChildren.length} 个子群` : `折叠 ${visibleChildren.length} 个子群`}
                className="mt-0.5 shrink-0 rounded p-0.5 text-slate-400 transition hover:bg-slate-700/70 hover:text-cyan-200"
              >
                {isCollapsed ? <ChevronRight className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
              </button>
            ) : (
              <span className="mt-0.5 w-4 shrink-0" />
            )}
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-1.5">
                <span>{icon}</span>
                <span className="truncate font-semibold">{cleanTitle}</span>
              </div>
              <div className="mt-0.5 flex flex-wrap items-center gap-1 text-[10px] text-slate-400">
                <span className="font-mono">{node.project_id}/{node.slot_name}</span>
                {node.captain && (
                  <span className="inline-flex items-center gap-0.5 font-mono text-amber-300" title="当前队长 / 复盘负责人">
                    <Crown className="h-2.5 w-2.5 fill-amber-400/30" />
                    {node.captain}
                  </span>
                )}
                {node.kind === 'retro' ? (
                  <span className="rounded bg-violet-500/20 px-1 text-violet-200">复盘子群</span>
                ) : node.kind === 'repair' ? (
                  <span className="rounded bg-rose-500/20 px-1 text-rose-200">修理子群 · {node.mode}</span>
                ) : node.kind === 'report' ? (
                  <span className="rounded bg-amber-500/25 px-1 font-semibold text-amber-200">汇报子群</span>
                ) : node.kind === 'sub' ? (
                  <span className="rounded bg-sky-500/20 px-1 text-sky-200">议题子群</span>
                ) : (
                  <span>· 深度{node.depth_limit}</span>
                )}
                <span className="rounded bg-slate-800 px-1 text-slate-300">{node.phase || node.status}</span>
                {isCollapsed && hasVisibleChildren && (
                  <button
                    type="button"
                    onClick={(e) => toggleTreeNode(node.room_id, e)}
                    title="点击展开已折叠的子群"
                    className="rounded border border-cyan-500/35 bg-cyan-500/15 px-1 text-cyan-200 hover:bg-cyan-500/25"
                  >
                    +{visibleChildren.length} 子群
                  </button>
                )}
                {hiddenRepairs > 0 && !showRepairNodes && (
                  <span className="rounded bg-rose-500/15 px-1 text-rose-300" title="已在左侧折叠修理旁路，点击目录树顶部可展开">
                    🔧×{hiddenRepairs}
                  </span>
                )}
              </div>
              {(() => {
                const hasStats = Object.prototype.hasOwnProperty.call(node, 'last_speak_at');
                const cachedMsgs = detailCacheRef.current?.[node.room_id]?.messages;
                let cachedSpeakTs = 0;
                let cachedSpeaker = '';
                if (!hasStats && Array.isArray(cachedMsgs) && cachedMsgs.length) {
                  for (let i = cachedMsgs.length - 1; i >= 0; i -= 1) {
                    const cm = cachedMsgs[i];
                    if (
                      cm &&
                      cm.sender_bot !== 'system' &&
                      !['system_inherit', 'preflight_report', 'health_alert', 'repair_notice', 'repair_step', 'repair_brief', 'repair_resolved', 'captain_handover', 'succession_notice'].includes(cm.msg_kind)
                    ) {
                      cachedSpeakTs = Number(cm.created_at || 0);
                      cachedSpeaker = String(cm.sender_bot || '');
                      break;
                    }
                  }
                }
                const speakTs = hasStats ? Number(node._ownSpeakTs || 0) : cachedSpeakTs;
                const speakerName = hasStats ? String(node.last_speaker || '') : cachedSpeaker;
                const msgTs = Number(node._ownMsgTs || 0);
                const fallbackTs = Number(node.progress?.updated_at || node.updated_at || 0);
                const subSpeakTs = Number(node._subMaxSpeakTs || 0);
                const showSubLatest = isCollapsed && subSpeakTs > speakTs;
                const tipParts = [];
                if (speakTs > 0) tipParts.push(`本群末次发言: ${fmtFullDateTime(speakTs)}${speakerName ? ` (${speakerName})` : ''}`);
                else if (hasStats && msgTs > 0) tipParts.push(`本群末次系统消息: ${fmtFullDateTime(msgTs)}${node.last_msg_sender ? ` (${node.last_msg_sender})` : ''}`);
                else if (hasStats) tipParts.push('本群暂无发言记录');
                else if (fallbackTs > 0) tipParts.push(`末次更新: ${fmtFullDateTime(fallbackTs)}（等待后端重启返回精确末次发言时间）`);
                if (hasStats) tipParts.push(`发言 ${node.speak_count || 0} 条 / 共 ${node.message_count || 0} 条`);
                if (subSpeakTs > 0) tipParts.push(`子群最新发言: ${fmtFullDateTime(subSpeakTs)}${node._subMaxSpeaker ? ` (${node._subMaxSpeaker})` : ''}`);
                return (
                  <div
                    className="mt-0.5 flex flex-wrap items-center gap-x-1.5 gap-y-0.5 font-mono text-[10px] tabular-nums text-slate-400"
                    title={tipParts.join('\n')}
                  >
                    {speakTs > 0 ? (
                      <span className="inline-flex items-center gap-1 text-cyan-300/85">
                        <Clock className="h-2.5 w-2.5 shrink-0" />
                        <span>{fmtShortDateTime(speakTs)}</span>
                        {speakerName && <span className="text-slate-400">· {speakerName}</span>}
                      </span>
                    ) : hasStats && msgTs > 0 ? (
                      <span className="inline-flex items-center gap-1 text-slate-500">
                        <Clock className="h-2.5 w-2.5 shrink-0" />
                        <span>系统 {fmtShortDateTime(msgTs)}</span>
                      </span>
                    ) : hasStats ? (
                      <span className="text-slate-600">暂无发言</span>
                    ) : fallbackTs > 0 ? (
                      <span className="inline-flex items-center gap-1 text-slate-400">
                        <Clock className="h-2.5 w-2.5 shrink-0" />
                        <span>更新 {fmtShortDateTime(fallbackTs)}</span>
                      </span>
                    ) : null}
                    {showSubLatest && (
                      <span className="rounded bg-emerald-500/10 px-1 text-emerald-300/90">
                        子群最新 {fmtShortDateTime(subSpeakTs)}
                      </span>
                    )}
                  </div>
                );
              })()}
            </div>
          </div>
          <div className="flex shrink-0 items-center gap-0.5">
            <button
              type="button"
              onClick={(e) => openEditModal(node, e)}
              className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-cyan-300"
              title="编辑群聊（名称 / 成员 / 队长 / 模式 / 深度）"
            >
              <Pencil className="h-3 w-3" />
            </button>
            <button
              type="button"
              onClick={(e) => removeRoom(node, e)}
              className="rounded p-1 text-rose-400/70 hover:bg-slate-800 hover:text-rose-300"
              title="删除群聊"
            >
              <Trash2 className="h-3 w-3" />
            </button>
          </div>
        </div>
        {!isCollapsed && visibleChildren.map((ch) => renderTreeNode(ch, depth + 1))}
      </div>
    );
  }

  const paneHeightCls = isFullscreen
    ? 'min-h-0 lg:h-full'
    : 'lg:h-[calc(100vh-11rem)] lg:min-h-[640px] lg:max-h-[840px]';

  return (
    <div className={isFullscreen ? 'fixed inset-0 z-50 flex flex-col gap-3 overflow-hidden bg-[#070b14] p-3' : 'space-y-3'}>
      {/* Top Action Header */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-[#0e1422] px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <ActionBtn
            className="lg:hidden"
            onClick={() => setShowTreeSidebar((v) => !v)}
            title={showTreeSidebar ? '折叠左侧群聊目录树' : '展开左侧群聊目录树'}
          >
            {showTreeSidebar ? <PanelLeftClose className="h-3.5 w-3.5 text-slate-300" /> : <PanelLeftOpen className="h-3.5 w-3.5 text-cyan-300" />}
            {showTreeSidebar ? '折叠目录树' : '展开目录树'}
          </ActionBtn>
          <Users className="h-4 w-4 text-cyan-400" />
          <span className="text-sm font-semibold text-slate-100">树形群聊与队长协同总线</span>
          <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-slate-300">
            主群 {roomTree.length} · 全部房间 {rooms.length}
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <ActionBtn variant="primary" onClick={() => openCreateModal('root')}>
            <Plus className="h-3.5 w-3.5" /> 新建主群
          </ActionBtn>
          {curRoom && (
            <>
              <ActionBtn onClick={() => openEditModal(curRoom)} title="编辑当前群聊名称、议题、成员、队长与运行参数">
                <Pencil className="h-3.5 w-3.5" /> 编辑群聊
              </ActionBtn>
              <ActionBtn onClick={() => openCreateModal('sub')} title="同 Project 新开会话子群，可重选成员并继承完整历史">
                <FolderTree className="h-3.5 w-3.5" /> /ngc 新开子群
              </ActionBtn>
              <ActionBtn variant="success" onClick={() => setOrchOpen(true)}>
                <Play className="h-3.5 w-3.5" /> 发起多议题闭环
              </ActionBtn>
            </>
          )}
          <ActionBtn
            className="lg:hidden"
            onClick={() => (curRoom?.kind === 'report' ? setShowReportSidebar((v) => !v) : setShowMemberSidebar((v) => !v))}
            title={rightSidebarVisible ? '折叠右侧成员游标面板' : '展开右侧成员游标与健康池'}
          >
            {rightSidebarVisible ? <PanelRightClose className="h-3.5 w-3.5 text-slate-300" /> : <PanelRightOpen className="h-3.5 w-3.5 text-emerald-300" />}
            {rightSidebarVisible ? '折叠成员栏' : '展开成员栏'}
          </ActionBtn>
          <ActionBtn
            variant={showGroupDesktop ? 'success' : 'default'}
            onClick={() => setShowGroupDesktop((v) => !v)}
            title="开启/收起群成员虚拟桌面分屏（实时展示任意群成员 Bot 的原生软件与受控浏览器）"
          >
            <Monitor className="h-3.5 w-3.5 text-cyan-300" />
            {showGroupDesktop ? '收起虚拟桌面' : 'Bot 虚拟桌面'}
          </ActionBtn>
          <ActionBtn
            onClick={() => setIsFullscreen((v) => !v)}
            title={isFullscreen ? '退出全屏群聊 (Esc)' : '将群聊区域全屏展开'}
          >
            {isFullscreen ? <Minimize2 className="h-3.5 w-3.5 text-amber-300" /> : <Maximize2 className="h-3.5 w-3.5 text-cyan-300" />}
            {isFullscreen ? '退出全屏' : '全屏'}
          </ActionBtn>
          <ActionBtn onClick={() => { fetchRoomsAndModels(); if (selectedRoomId) fetchDetail(selectedRoomId); }}>
            <RefreshCw className="h-3.5 w-3.5" /> 刷新
          </ActionBtn>
        </div>
      </div>

      {/* Main 3-Column Resizable Split Layout */}
      <div
        ref={splitContainerRef}
        style={{ '--tree-w': `${treeWidth}px`, '--member-w': `${memberWidth}px`, '--gdesk-w': `${groupDeskWidth}px` }}
        className={`flex flex-col gap-3 lg:flex-row lg:items-stretch lg:gap-0 ${isFullscreen ? 'min-h-0 flex-1' : ''}`}
      >
        {/* Left: Room Tree */}
        {showTreeSidebar && (
        <>
        <aside className={`flex min-w-0 flex-col space-y-2 rounded-xl border border-slate-800 bg-[#0e1422] p-3 lg:w-[var(--tree-w)] lg:shrink-0 ${paneHeightCls}`}>
          <div className="flex flex-wrap items-center justify-between gap-1.5 text-xs font-semibold text-slate-300">
            <span className="inline-flex items-center gap-1.5">
              <span>📂 群聊目录树</span>
              <span className="hidden rounded bg-slate-900/90 px-1 py-0.5 font-mono text-[10px] font-normal tabular-nums text-slate-500 lg:inline" title="拖动右侧竖条可调整目录树宽度，双击竖条恢复默认">
                {treeWidth}px
              </span>
            </span>
            <div className="flex flex-wrap items-center gap-1">
              {collapsibleTreeIds.length > 0 && (
                <button
                  type="button"
                  onClick={toggleCollapseAllTree}
                  title={allTreeCollapsed ? '全部展开目录树子节点' : '全部折叠目录树子节点'}
                  className="inline-flex items-center gap-1 rounded border border-slate-700 bg-[#090d16] px-1.5 py-0.5 text-[10px] font-normal text-slate-300 hover:border-cyan-500/40 hover:text-cyan-200"
                >
                  {allTreeCollapsed ? <ChevronsUpDown className="h-3 w-3" /> : <ChevronsDownUp className="h-3 w-3" />}
                  {allTreeCollapsed ? '全部展开' : '全部折叠'}
                </button>
              )}
              {rooms.some((r) => r.kind === 'repair') && (
                <button
                  type="button"
                  onClick={() => setShowRepairNodes((v) => !v)}
                  className="inline-flex items-center gap-1 rounded border border-slate-700 bg-[#090d16] px-1.5 py-0.5 text-[10px] font-normal text-slate-300 hover:border-rose-500/40"
                >
                  {showRepairNodes ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
                  {showRepairNodes ? '折叠修理' : `修理(${rooms.filter((r) => r.kind === 'repair').length})`}
                </button>
              )}
              <button
                type="button"
                onClick={() => setShowTreeSidebar(false)}
                title="折叠左侧目录树面板（加宽主对话区）"
                className="inline-flex items-center gap-1 rounded border border-slate-700 bg-[#090d16] px-1.5 py-0.5 text-[10px] font-normal text-slate-300 hover:border-cyan-500/40 hover:text-cyan-200"
              >
                <PanelLeftClose className="h-3 w-3" /> 收起
              </button>
            </div>
          </div>
          <div className="min-h-0 flex-1 space-y-1.5 overflow-y-auto pr-1">
            {roomTree.length === 0 ? (
              <div className="rounded-lg border border-dashed border-slate-800 p-4 text-center text-xs text-slate-500">
                暂无群聊。点击上方「新建主群」或直接输入 `/ngc --root 群名` 创建。
              </div>
            ) : (
              roomTree.map((rt) => renderTreeNode(rt, 0))
            )}
          </div>
        </aside>
        <div
          role="separator"
          aria-orientation="vertical"
          aria-label="拖动调整群聊目录树宽度"
          tabIndex={0}
          title={`按住左右拖动调整目录树宽度（当前 ${treeWidth}px，双击恢复 ${TREE_WIDTH_DEFAULT}px）`}
          onPointerDown={(e) => startPaneResize('tree', e)}
          onDoubleClick={() => setTreeWidth(TREE_WIDTH_DEFAULT)}
          onKeyDown={(e) => {
            if (e.key === 'ArrowLeft') { e.preventDefault(); setTreeWidth((w) => Math.max(TREE_WIDTH_MIN, w - 16)); }
            if (e.key === 'ArrowRight') { e.preventDefault(); setTreeWidth((w) => Math.min(TREE_WIDTH_MAX, w + 16)); }
          }}
          className="group relative hidden w-3 shrink-0 cursor-col-resize select-none items-center justify-center touch-none focus:outline-none lg:flex"
        >
          <div
            className={`h-full w-px transition-colors ${
              draggingPane === 'tree'
                ? 'bg-cyan-400 shadow-[0_0_8px_rgba(34,211,238,0.65)]'
                : 'bg-slate-800/70 group-hover:bg-cyan-400/80'
            }`}
          />
          <span
            className={`pointer-events-none absolute top-1/2 -translate-y-24 rounded border px-0.5 py-2 transition ${
              draggingPane === 'tree'
                ? 'border-cyan-400 bg-cyan-950 text-cyan-200'
                : 'border-slate-700/80 bg-[#0f1627] text-slate-500 opacity-75 group-hover:border-cyan-400/70 group-hover:text-cyan-300 group-hover:opacity-100'
            }`}
          >
            <GripVertical className="h-3.5 w-2.5" />
          </span>
          {draggingPane === 'tree' && (
            <span className="pointer-events-none absolute top-3 z-40 rounded border border-cyan-500/60 bg-[#070b14]/95 px-1.5 py-0.5 font-mono text-[10px] text-cyan-200 shadow-lg">
              {treeWidth}px
            </span>
          )}
        </div>
        </>
        )}

        {/* Center: Live Stream, Sticky Progress & Stall */}
        <section className={`relative flex min-w-0 flex-1 flex-col rounded-xl border border-slate-800 bg-[#0e1422] ${isFullscreen ? 'min-h-0' : 'min-h-[640px]'} ${paneHeightCls}`}>
          {/* Mid-Left Edge Handle: Collapse / Expand Room Tree */}
          <button
            type="button"
            onPointerDown={(e) => e.stopPropagation()}
            onClick={() => setShowTreeSidebar((v) => !v)}
            title={showTreeSidebar ? '折叠左侧群聊目录树' : '展开左侧群聊目录树'}
            aria-label={showTreeSidebar ? '折叠左侧群聊目录树' : '展开左侧群聊目录树'}
            className={`hidden lg:flex fixed-edge-handle absolute top-1/2 z-30 h-16 w-5 -translate-y-1/2 items-center justify-center rounded-full border shadow-lg transition ${
              showTreeSidebar
                ? '-left-2.5 border-slate-600/90 bg-[#131c31]/95 text-slate-300 hover:border-cyan-400 hover:bg-cyan-950/90 hover:text-cyan-200'
                : 'left-1 border-cyan-500/60 bg-cyan-950/90 text-cyan-200 hover:border-cyan-400 hover:bg-cyan-900'
            }`}
          >
            {showTreeSidebar ? <ChevronLeft className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
          </button>
          {/* Mid-Right Edge Handle: Collapse / Expand Member Cursors */}
          <button
            type="button"
            onPointerDown={(e) => e.stopPropagation()}
            onClick={() => (curRoom?.kind === 'report' ? setShowReportSidebar((v) => !v) : setShowMemberSidebar((v) => !v))}
            title={rightSidebarVisible ? '折叠右侧成员游标面板' : '展开右侧成员游标与健康池'}
            aria-label={rightSidebarVisible ? '折叠右侧成员游标面板' : '展开右侧成员游标与健康池'}
            className={`hidden lg:flex fixed-edge-handle absolute top-1/2 z-30 h-16 w-5 -translate-y-1/2 items-center justify-center rounded-full border shadow-lg transition ${
              rightSidebarVisible
                ? '-right-2.5 border-slate-600/90 bg-[#131c31]/95 text-slate-300 hover:border-emerald-400 hover:bg-emerald-950/90 hover:text-emerald-200'
                : 'right-1 border-emerald-500/60 bg-emerald-950/90 text-emerald-200 hover:border-emerald-400 hover:bg-emerald-900'
            }`}
          >
            {rightSidebarVisible ? <ChevronRight className="h-3.5 w-3.5" /> : <ChevronLeft className="h-3.5 w-3.5" />}
          </button>
          {!curRoom ? (
            <div className="flex flex-1 flex-col items-center justify-center p-8 text-center text-sm text-slate-500">
              请在左侧选择一个群聊，或点击「新建主群」开始团队讨论。
            </div>
          ) : (
            <>
              {/* Room Settings & Visibility Controls */}
              <div className="border-b border-slate-800 px-3.5 py-2.5 text-xs">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2 font-semibold text-slate-100">
                      <span>{curRoom.title}</span>
                      <button
                        type="button"
                        onClick={() => openEditModal(curRoom)}
                        title="编辑群名称、议题锚点、群成员、队长与调度参数"
                        className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] font-normal text-slate-300 transition hover:border-cyan-500/60 hover:text-cyan-200"
                      >
                        <Pencil className="h-2.5 w-2.5" /> 编辑
                      </button>
                      <button
                        type="button"
                        onClick={() => openCaptainModal()}
                        disabled={capBusy}
                        title="点击切换队长（同步底层 ai-group-chat 机制并无缝接管续跑）"
                        className="inline-flex items-center gap-1 rounded border border-cyan-500/40 bg-cyan-500/15 px-2 py-0.5 font-mono text-[10px] text-cyan-200 transition hover:bg-cyan-500/25"
                      >
                        <Crown className="h-3 w-3 text-amber-300" />
                        <span>{curRoom.captain}</span>
                        <span className="text-cyan-400">· 换队长</span>
                      </button>
                      {curRoom.vice_captain && (
                        <span
                          title="法定副队长（队长失能时自动接棒）"
                          className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-slate-300"
                        >
                          🛡 副:{curRoom.vice_captain}
                        </span>
                      )}
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                        {curRoom.project_id}/{curRoom.slot_name}
                      </span>
                      {curRoom.parent_id && (
                        <button
                          type="button"
                          onClick={() => selectRoomClean(curRoom.parent_id)}
                          className="rounded border border-cyan-500/40 bg-cyan-500/10 px-1.5 py-0.5 text-[10px] text-cyan-200 hover:bg-cyan-500/20"
                        >
                          ← 返回原群聊
                        </button>
                      )}
                      {curRoom.kind === 'repair' && (
                        <button
                          type="button"
                          onClick={() => triggerRepairRoom(curRoom.room_id)}
                          title="在当前修理子群中执行/重跑极速单兵修复（≤5分钟，禁止多Bot深度拉锯）"
                          className="rounded border border-rose-500/40 bg-rose-500/15 px-1.5 py-0.5 text-[10px] text-rose-200 hover:bg-rose-500/25"
                        >
                          🔧 执行/重跑极速修复 ({curRoom.mode})
                        </button>
                      )}
                      {curRoom.kind === 'report' && (
                        <>
                          <button
                            type="button"
                            disabled={reportBusy}
                            onClick={() => triggerReportRoom(curRoom.room_id, true, true)}
                            title="由队长按「结论前置 + 决策矩阵 + 完整方案」重新提炼刷新本汇报子群"
                            className="rounded border border-amber-500/50 bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-200 hover:bg-amber-500/25 disabled:opacity-50"
                          >
                            {reportBusy ? '⏳ 汇总中...' : '🔄 重新汇总方案报告'}
                          </button>
                          <button
                            type="button"
                            onClick={() => setShowReportSidebar((v) => !v)}
                            className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-300 hover:border-cyan-400"
                          >
                            {showReportSidebar ? '宽屏阅读方案' : '📊 成员状态栏'}
                          </button>
                          <button
                            type="button"
                            onClick={() => setShowReportComposer((v) => !v)}
                            className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-300 hover:border-cyan-400"
                          >
                            {showReportComposer ? '隐藏对话栏' : '💬 展开对话栏'}
                          </button>
                        </>
                      )}
                      {curRoom.kind !== 'report' && curRoom.kind !== 'repair' && curRoom.kind !== 'retro' && (
                        <button
                          type="button"
                          disabled={reportBusy}
                          onClick={() => (reportRoomId ? selectRoomClean(reportRoomId) : triggerReportRoom(curRoom.room_id, true, false))}
                          title="打开或由队长一键汇总生成专用任务汇报子群（最终结论、完整方案与产物路径）"
                          className="rounded border border-amber-500/50 bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-200 hover:bg-amber-500/25 disabled:opacity-50"
                        >
                          {reportBusy ? '⏳ 生成中...' : (reportRoomId ? '📋 汇报子群' : '📋 生成汇报子群')}
                        </button>
                      )}
                      {curRoom.kind !== 'retro' && curRoom.kind !== 'repair' && curRoom.kind !== 'report' && (
                        retro?.retro_room_id ? (
                          <button
                            type="button"
                            onClick={() => selectRoomClean(retro.retro_room_id)}
                            title={`进入由队长 ${retro.host_captain || curRoom.captain} 主持的复盘会议子群`}
                            className="rounded border border-violet-500/50 bg-violet-500/15 px-1.5 py-0.5 text-[10px] text-violet-200 hover:bg-violet-500/25"
                          >
                            🎓 复盘子群 (队长 {retro.host_captain || curRoom.captain})
                          </button>
                        ) : (
                          <button
                            type="button"
                            disabled={retroBusy}
                            onClick={() => triggerRetrospective(curRoom.room_id)}
                            title="由队长在专用复盘子群主持召开自省认可与统计报表"
                            className="rounded border border-violet-500/40 bg-violet-500/10 px-1.5 py-0.5 text-[10px] text-violet-200 hover:bg-violet-500/20 disabled:opacity-50"
                          >
                            {retroBusy ? '⏳ 复盘中...' : '✨ 召开复盘子群'}
                          </button>
                        )
                      )}
                    </div>
                  </div>
                  <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                    {visibleMsgs.length > 0 && curRoom.kind !== 'report' && (
                      <div className="inline-flex items-center rounded border border-slate-700 bg-slate-900 p-0.5 text-[10px]">
                        <button
                          type="button"
                          onClick={() => setStreamViewMode('threads')}
                          className={`rounded px-1.5 py-0.5 transition ${streamViewMode === 'threads' ? 'bg-cyan-500/25 font-semibold text-cyan-200' : 'text-slate-400 hover:text-slate-200'}`}
                          title="按「观点发起 -> 群友提意见 -> 发起人回应闭环 -> 队长定案」话题集合展示"
                        >
                          话题集合
                        </button>
                        <button
                          type="button"
                          onClick={() => setStreamViewMode('timeline')}
                          className={`rounded px-1.5 py-0.5 transition ${streamViewMode === 'timeline' ? 'bg-cyan-500/25 font-semibold text-cyan-200' : 'text-slate-400 hover:text-slate-200'}`}
                          title="按消息发送时间顺序平铺显示"
                        >
                          时间线
                        </button>
                      </div>
                    )}
                    {streamViewMode === 'threads' && allThreadSeqs.length > 0 && (
                      <button
                        type="button"
                        onClick={toggleAllThreads}
                        title={allThreadsExpanded ? '一键折叠全部讨论子话题为摘要目录' : '一键展开本群全部讨论子话题详情'}
                        className="inline-flex items-center gap-1 rounded border border-cyan-500/35 bg-cyan-500/10 px-1.5 py-0.5 text-[10px] text-cyan-200 hover:bg-cyan-500/20"
                      >
                        {allThreadsExpanded ? `收起全部子话题(${allThreadSeqs.length})` : `展开全部子话题(${allThreadSeqs.length})`}
                      </button>
                    )}
                    {visibleMsgs.length > 0 && (
                      <button
                        type="button"
                        onClick={toggleCollapseAllMsgs}
                        title={allMsgsCollapsed ? '全部展开本群消息正文' : '全部折叠本群消息为单行摘要'}
                        className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-300 hover:border-cyan-500/60 hover:text-cyan-200"
                      >
                        {allMsgsCollapsed ? <ChevronsUpDown className="h-3 w-3" /> : <ChevronsDownUp className="h-3 w-3" />}
                        {allMsgsCollapsed ? '展开消息' : '折叠消息'}
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => setShowRoomMeta((v) => !v)}
                      title={showRoomMeta ? '折叠群成员与设置/进度栏' : '展开群成员与设置/进度栏'}
                      className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-300 hover:border-cyan-500/60 hover:text-cyan-200"
                    >
                      {showRoomMeta ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
                      {showRoomMeta ? '收起栏' : '展开栏'}
                    </button>
                  </div>
                </div>

                {showRoomMeta && (
                  <div className="mt-2 flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/70 pt-2">
                    <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-400">
                      <span>群成员：</span>
                      {(curRoom.members || []).map((bm) => {
                        const role = captainRoleInfo.getRole(bm);
                        return (
                          <button
                            key={bm}
                            type="button"
                            onClick={() => {
                              setGroupDesktopBot(bm);
                              setShowGroupDesktop(true);
                            }}
                            title={`点击打开 ${bm} 的虚拟桌面 (${role === 'captain' ? '现任队长' : role === 'former' ? '前队长' : '群成员'})`}
                            className={`inline-flex cursor-pointer items-center gap-1.5 rounded px-1.5 py-0.5 ring-1 transition hover:ring-cyan-400 ${
                              showGroupDesktop && effectiveGroupDesktopBot === bm
                                ? 'bg-cyan-500/25 text-cyan-100 ring-cyan-400'
                                : role === 'captain'
                                  ? 'bg-amber-500/15 text-amber-200 ring-amber-400/60'
                                  : role === 'former'
                                    ? 'bg-slate-800/80 text-slate-300 ring-slate-500/60'
                                    : 'bg-slate-900/80 text-slate-200 ring-slate-800'
                            }`}
                          >
                            <BotAvatar bot={bm} size="xs" crownRole={role} />
                            {role === 'captain' && <Crown className="h-3 w-3 shrink-0 fill-amber-400/35 text-amber-300" />}
                            {role === 'former' && <Crown className="h-3 w-3 shrink-0 fill-slate-400/30 text-slate-400" />}
                            <span className="font-mono">{bm}</span>
                            <Monitor className="h-2.5 w-2.5 opacity-70" />
                          </button>
                        );
                      })}
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      <label className="flex cursor-pointer items-center gap-1 text-[11px] text-slate-300">
                        <input
                          type="checkbox"
                          checked={Boolean(settings.show_account)}
                          onChange={(e) => patchRoomSettings({ settings: { ...settings, show_account: e.target.checked } })}
                          className="accent-cyan-500"
                        />
                        账号
                      </label>
                      <label className="flex cursor-pointer items-center gap-1 text-[11px] text-slate-300">
                        <input
                          type="checkbox"
                          checked={Boolean(settings.show_session_id)}
                          onChange={(e) => patchRoomSettings({ settings: { ...settings, show_session_id: e.target.checked } })}
                          className="accent-cyan-500"
                        />
                        会话ID
                      </label>
                      <label className="flex cursor-pointer items-center gap-1 text-[11px] text-slate-300">
                        <input
                          type="checkbox"
                          checked={Boolean(settings.show_color)}
                          onChange={(e) => patchRoomSettings({ settings: { ...settings, show_color: e.target.checked } })}
                          className="accent-cyan-500"
                        />
                        同色
                      </label>
                      {curRoom.kind !== 'report' && (
                        <>
                          <select
                            value={curRoom.listen_mode || settings.listen_mode || 'all_hear_all'}
                            onChange={(e) => patchRoomSettings({ listen_mode: e.target.value })}
                            className={`rounded border px-1.5 py-1 text-[11px] font-semibold ${
                              (curRoom.listen_mode || settings.listen_mode || 'all_hear_all') === 'all_hear_all'
                                ? 'border-emerald-500/50 bg-emerald-500/15 text-emerald-200'
                                : 'border-amber-500/40 bg-amber-500/10 text-amber-200'
                            }`}
                            title="切换全员订阅全群发言（每条必听并思考@发言人）或只订阅群主/队长"
                          >
                            <option value="all_hear_all">🔊 全员订阅全群</option>
                            <option value="captain_only">👑 只订阅群主</option>
                          </select>
                          {(curRoom.listen_mode || settings.listen_mode || 'all_hear_all') === 'all_hear_all' && (
                            <select
                              value={Number(curRoom.hear_max_rounds || settings.hear_max_rounds || 2)}
                              onChange={(e) => patchRoomSettings({ hear_max_rounds: Number(e.target.value) })}
                              className="rounded border border-slate-700 bg-[#090d16] px-1.5 py-1 text-[11px] text-slate-200"
                              title="开启全员订阅后，单次发言听后互评的最大接力轮数"
                            >
                              <option value={1}>互评 1轮</option>
                              <option value={2}>互评 2轮</option>
                              <option value={3}>互评 3轮</option>
                              <option value={4}>互评 4轮</option>
                            </select>
                          )}
                          <select
                            value={curRoom.depth_level || 'high'}
                            onChange={(e) => patchRoomSettings({ depth_level: e.target.value })}
                            className="rounded border border-slate-700 bg-[#090d16] px-1.5 py-1 text-[11px] text-slate-200"
                            title="设置单议题最大辩论/反驳深度"
                          >
                            {DEPTH_OPTIONS.map((d) => (
                              <option key={d.id} value={d.id}>{d.label}</option>
                            ))}
                          </select>
                          <select
                            value={curRoom.mode || 'debate'}
                            onChange={(e) => patchRoomSettings({ mode: e.target.value })}
                            className="rounded border border-slate-700 bg-[#090d16] px-1.5 py-1 text-[11px] text-slate-200"
                          >
                            <option value="debate">团队辩论</option>
                            <option value="collab">团队分工</option>
                            <option value="casual">普通群聊</option>
                          </select>
                        </>
                      )}
                      <ActionBtn
                        onClick={() => setClearOffsets((p) => ({ ...p, [curRoom.room_id]: allMsgs.length }))}
                        title="Clear 清屏（可随时恢复）"
                      >
                        <Eraser className="h-3 w-3" /> clear
                      </ActionBtn>
                      {clearOffset > 0 && (
                        <ActionBtn onClick={() => setClearOffsets((p) => ({ ...p, [curRoom.room_id]: 0 }))}>
                          <History className="h-3 w-3" /> 恢复({clearOffset})
                        </ActionBtn>
                      )}
                    </div>
                  </div>
                )}
              </div>

              {/* Sticky Live Progress Banner */}
              {showRoomMeta && (
              <div className="border-b border-slate-800 bg-[#0a101d] px-3.5 py-2 text-xs">
                <div className="flex items-center justify-between gap-2 text-[11px]">
                  <span className="font-semibold text-cyan-300">
                    {matchedDetail?.running && <Loader2 className="mr-1 inline h-3 w-3 animate-spin" />}
                    阶段：{progress.phase || curRoom.phase || 'idle'}
                    {progress.total_topics ? ` · 议题 ${progress.topic || 0}/${progress.total_topics}` : ''}
                    {progress.round ? ` · 深度 ${progress.round}/${progress.depth_limit || curRoom.depth_limit}` : ''}
                  </span>
                  <span className="font-mono text-slate-400">{progress.percent || 0}%</span>
                </div>
                <div className="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                  <div
                    className="h-full rounded-full bg-gradient-to-r from-cyan-500 to-emerald-400 transition-all duration-500"
                    style={{ width: `${Math.max(4, Number(progress.percent || 0))}%` }}
                  />
                </div>
                {progress.note && <div className="mt-1 truncate text-[11px] text-slate-400">{progress.note}</div>}
              </div>
              )}

              {/* Sticky Work Report Quick Banner */}
              {(finalReportMsg || reportRoomId) && curRoom.kind !== 'report' && (
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-emerald-500/35 bg-gradient-to-r from-emerald-950/55 via-[#0c1624] to-amber-950/35 px-3.5 py-2 text-xs">
                  <div className="flex min-w-0 items-center gap-2">
                    <FileText className="h-4 w-4 shrink-0 text-emerald-300" />
                    <span className="truncate font-semibold text-emerald-200">
                      📋 最终方案与结论性报告已归档{finalReportMsg ? ` (#${finalReportMsg.seq})` : ''}
                    </span>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    {finalReportMsg && (
                      <>
                        <button
                          type="button"
                          onClick={() => setReportModalOpen(true)}
                          className="inline-flex items-center gap-1 rounded border border-emerald-400/60 bg-emerald-500/20 px-2 py-0.5 text-[11px] font-semibold text-emerald-100 hover:bg-emerald-500/30"
                        >
                          <FileText className="h-3 w-3" /> 阅读完整方案报告
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            const el = document.getElementById(`group-msg-${finalReportMsg.seq}`);
                            if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
                          }}
                          className="inline-flex items-center gap-1 rounded border border-cyan-500/45 bg-cyan-500/15 px-2 py-0.5 text-[11px] text-cyan-200 hover:bg-cyan-500/25"
                        >
                          <ArrowDown className="h-3 w-3" /> 定位报告
                        </button>
                      </>
                    )}
                    {reportRoomId && curRoom.room_id !== reportRoomId && (
                      <button
                        type="button"
                        onClick={() => selectRoomClean(reportRoomId)}
                        className="inline-flex items-center gap-1 rounded border border-amber-400/55 bg-amber-500/20 px-2 py-0.5 text-[11px] font-semibold text-amber-100 hover:bg-amber-500/30"
                      >
                        📋 打开汇报子群
                      </button>
                    )}
                  </div>
                </div>
              )}

              {/* Evidence-Chain Closure Strip (subroom trace & root/report matrix) */}
              {matchedDetail?.evidence_chain?.current_sub && (() => {
                const ec = matchedDetail.evidence_chain;
                const cs = ec.current_sub;
                const rptState = cs.exact_report_ref ? 'exact' : (cs.in_report_final ? 'sem' : 'miss');
                const solState = cs.exact_solution_ref ? 'exact' : (cs.in_final_solution ? 'sem' : 'miss');
                const pillCls = (st) => st === 'exact'
                  ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200'
                  : st === 'sem'
                    ? 'border-cyan-500/45 bg-cyan-500/15 text-cyan-200'
                    : 'border-rose-500/45 bg-rose-500/15 text-rose-200';
                return (
                  <div className="flex flex-wrap items-center gap-1.5 border-b border-slate-800 bg-[#080d18] px-3.5 py-1.5 text-[10px]">
                    <span className="font-semibold text-slate-300">证据链闭环:</span>
                    <button
                      type="button"
                      onClick={() => selectRoomClean(ec.target_parent_id)}
                      className="rounded border border-slate-600 bg-slate-900 px-1.5 py-0.5 text-slate-200 hover:border-cyan-500/60 hover:text-cyan-200"
                    >
                      主群分解 ({ec.target_parent_id})
                    </button>
                    <span className="text-slate-500">→</span>
                    <span className={`rounded border px-1.5 py-0.5 ${cs.verdict_count > 0 ? pillCls('exact') : pillCls('miss')}`}>
                      本议题定案 {cs.verdict_count > 0 ? `(${cs.verdict_count}次·#${cs.last_verdict_seq})` : '(未定案)'}
                    </span>
                    <span className="text-slate-500">→</span>
                    <button
                      type="button"
                      onClick={() => selectRoomClean(ec.target_parent_id)}
                      className={`rounded border px-1.5 py-0.5 ${cs.parent_digest_seq > 0 ? pillCls('exact') : pillCls('miss')}`}
                    >
                      主群回传 {cs.parent_digest_seq > 0 ? `(#${cs.parent_digest_seq})` : '(未回传)'}
                    </button>
                    <span className="text-slate-500">→</span>
                    {ec.report_room_id ? (
                      <button
                        type="button"
                        onClick={() => selectRoomClean(ec.report_room_id)}
                        className={`rounded border px-1.5 py-0.5 ${pillCls(rptState)}`}
                      >
                        汇报子群 ({ec.report_room_id}: {rptState === 'exact' ? '精确ID溯源' : (rptState === 'sem' ? '语义命中/无ID' : '未命中')})
                      </button>
                    ) : (
                      <span className={`rounded border px-1.5 py-0.5 ${pillCls('miss')}`}>汇报子群 (未生成)</span>
                    )}
                    <span className="text-slate-500">→</span>
                    <span className={`rounded border px-1.5 py-0.5 ${pillCls(solState)}`} title={ec.final_solution_path || '尚未生成终稿'}>
                      FINAL_SOLUTION ({solState === 'exact' ? '精确ID溯源' : (solState === 'sem' ? '语义命中/无ID' : (ec.final_solution_exists ? '未引用' : '无文件'))})
                    </span>
                  </div>
                );
              })()}
              {!matchedDetail?.evidence_chain?.current_sub && (matchedDetail?.evidence_chain?.items?.length || 0) > 0 && (() => {
                const ec = matchedDetail.evidence_chain;
                const sm = ec.summary || {};
                return (
                  <details open className="border-b border-slate-800 bg-[#080d18] px-3.5 py-1.5 text-[10px] text-slate-300">
                    <summary className="flex cursor-pointer flex-wrap items-center gap-2 select-none hover:text-cyan-200">
                      <span className="font-semibold text-cyan-300">议题结论闭环证据链</span>
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono">子议题 {sm.total_subs || 0}</span>
                      <span className={`rounded px-1.5 py-0.5 font-mono ${sm.verdict_done === sm.total_subs ? 'bg-emerald-500/15 text-emerald-300' : 'bg-amber-500/15 text-amber-200'}`}>
                        定案 {sm.verdict_done}/{sm.total_subs}
                      </span>
                      <span className={`rounded px-1.5 py-0.5 font-mono ${sm.digest_to_parent === sm.total_subs ? 'bg-emerald-500/15 text-emerald-300' : 'bg-amber-500/15 text-amber-200'}`}>
                        回传主群 {sm.digest_to_parent}/{sm.total_subs}
                      </span>
                      <span className={`rounded px-1.5 py-0.5 font-mono ${sm.in_report === sm.total_subs ? 'bg-emerald-500/15 text-emerald-300' : 'bg-rose-500/15 text-rose-200'}`}>
                        入汇报 {sm.in_report}/{sm.total_subs} (ID {sm.exact_report_refs})
                      </span>
                      <span className={`rounded px-1.5 py-0.5 font-mono ${sm.in_solution === sm.total_subs ? 'bg-emerald-500/15 text-emerald-300' : 'bg-rose-500/15 text-rose-200'}`}>
                        入终稿 {sm.in_solution}/{sm.total_subs} (ID {sm.exact_solution_refs})
                      </span>
                    </summary>
                    <div className="mt-2 overflow-x-auto pb-1">
                      <table className="w-full min-w-[640px] border-collapse text-left text-[10px]">
                        <thead>
                          <tr className="border-b border-slate-800 text-slate-400">
                            <th className="px-2 py-1">议题 / 子群</th>
                            <th className="px-2 py-1">定案状态</th>
                            <th className="px-2 py-1">主群回传</th>
                            <th className="px-2 py-1">结论归属</th>
                            <th className="px-2 py-1">汇报子群</th>
                            <th className="px-2 py-1">FINAL_SOLUTION</th>
                            <th className="px-2 py-1">定案摘要</th>
                          </tr>
                        </thead>
                        <tbody>
                          {ec.items.map((it) => (
                            <tr key={it.subroom_id} className="border-b border-slate-800/60 hover:bg-slate-900/60">
                              <td className="px-2 py-1 whitespace-nowrap">
                                <button
                                  type="button"
                                  onClick={() => selectRoomClean(it.subroom_id)}
                                  className="font-mono text-cyan-300 hover:underline"
                                >
                                  议题{it.topic_idx} ({it.subroom_id})
                                </button>
                              </td>
                              <td className="px-2 py-1 whitespace-nowrap">{it.verdict_count > 0 ? `已定案 #${it.last_verdict_seq}` : '未定案'}</td>
                              <td className="px-2 py-1 whitespace-nowrap">{it.parent_digest_seq > 0 ? `#${it.parent_digest_seq}` : '未回传'}</td>
                              <td className="px-2 py-1 whitespace-nowrap font-mono text-cyan-200">{it.owner || curRoom.captain || '-'}</td>
                              <td className={`px-2 py-1 whitespace-nowrap ${it.exact_report_ref ? 'text-emerald-300' : (it.in_report_final ? 'text-cyan-300' : 'text-rose-300')}`}>
                                {it.exact_report_ref ? '精确ID' : (it.in_report_final ? '语义命中' : '未命中')}
                              </td>
                              <td className={`px-2 py-1 whitespace-nowrap ${it.exact_solution_ref ? 'text-emerald-300' : (it.in_final_solution ? 'text-cyan-300' : 'text-rose-300')}`}>
                                {it.exact_solution_ref ? '精确ID' : (it.in_final_solution ? '语义命中' : '未命中')}
                              </td>
                              <td className="max-w-[320px] truncate px-2 py-1 text-slate-300" title={it.verdict_preview}>
                                {it.has_placeholder_verdict ? '[占位] ' : ''}{it.verdict_preview || '-'}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </details>
                );
              })()}

              {/* Message Stream */}
              <div ref={streamRef} className="flex-1 space-y-2.5 overflow-y-auto p-3.5">
                {loadingDetail && !allMsgs.length ? (
                  <div className="py-10 text-center text-xs text-slate-400">加载群消息中...</div>
                ) : visibleMsgs.length === 0 ? (
                  <div className="py-10 text-center text-xs text-slate-500">
                    {curRoom.kind === 'report'
                      ? '本汇报子群尚未生成方案报告，请点击上方「🔄 重新汇总方案报告」。'
                      : '当前屏幕为空。可直接发送 `@all 问题`，或点右上角「发起多议题闭环」。'}
                  </div>
                ) : (streamViewMode === 'threads' && curRoom.kind !== 'report' && (hasAnyThreads || groupedStream.privateDrafts.length > 0)) ? (
                  <>
                    {groupedStream.privateDrafts.length > 0 && (
                      <details className="rounded-lg border border-slate-800 bg-[#090d16]/90 px-3 py-2 text-[11px] text-slate-300">
                        <summary className="cursor-pointer select-none font-medium text-slate-300 hover:text-cyan-200">
                          会前独立思考底稿（已收拢 {groupedStream.privateDrafts.length} 条 private_understanding，不干扰主辩论流）
                        </summary>
                        <div className="mt-2 space-y-2 border-t border-slate-800 pt-2">
                          {groupedStream.privateDrafts.map((dm) => (
                            <GroupMessageItem
                              key={dm.seq}
                              m={dm}
                              roomId={curRoom.room_id}
                              roomKind={curRoom.kind}
                              captain={curRoom.captain}
                              formerCaptains={captainRoleInfo.former}
                              senderRole={captainRoleInfo.getRole(dm.sender_bot)}
                              showAccount={settings.show_account}
                              showSessionId={settings.show_session_id}
                              showColor={settings.show_color}
                              isEditing={editingMsgSeq === dm.seq}
                              editMsgText={editMsgText}
                              editMsgBusy={editMsgBusy}
                              msgCollapsed={editingMsgSeq !== dm.seq && Boolean(collapsedMsgKeys[`${curRoom.room_id}:${dm.seq}`])}
                              solutionFile={matchedDetail?.project_context?.final_solution_path || dm.dual?.human_visual?.solution_file || ''}
                              getCrownRoleForTarget={captainRoleInfo.getRole}
                              onToggleCollapse={toggleMsgCollapse}
                              onStartEdit={startEditMsg}
                              onCancelEdit={cancelEditMsg}
                              onEditTextChange={setEditMsgText}
                              onSaveEdit={saveEditMsg}
                              onDeleteRequest={setDeleteConfirmMsg}
                              onJumpRoom={selectRoomClean}
                            />
                          ))}
                        </div>
                      </details>
                    )}
                    {allThreadSeqs.length > 0 && (
                      <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-[#090f1d] px-3 py-1.5 text-[11px] text-slate-300">
                        <span>
                          讨论子话题目录：共 <span className="font-mono font-semibold text-cyan-300">{allThreadSeqs.length}</span> 个子话题（当前已展开 <span className="font-mono text-emerald-300">{expandedCount}</span> 个 · 单击任一子话题卡片展开完整辩论过程）
                        </span>
                        <button
                          type="button"
                          onClick={toggleAllThreads}
                          className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[10px] text-slate-200 hover:border-cyan-500/50 hover:text-cyan-200"
                        >
                          {allThreadsExpanded ? '全部收起' : '全部展开'}
                        </button>
                      </div>
                    )}
                    {groupedStream.items.map((item) => {
                      if (item.kind === 'thread') {
                        return (
                          <TopicThreadCard
                            key={item.key}
                            thread={item}
                            roomId={curRoom.room_id}
                            roomKind={curRoom.kind}
                            captain={curRoom.captain}
                            formerCaptains={captainRoleInfo.former}
                            showAccount={settings.show_account}
                            showSessionId={settings.show_session_id}
                            showColor={settings.show_color}
                            collapsed={!expandedThreads[`${curRoom.room_id}:${item.rootSeq}`]}
                            onToggleThread={toggleThreadCollapse}
                            editingMsgSeq={editingMsgSeq}
                            editMsgText={editMsgText}
                            editMsgBusy={editMsgBusy}
                            collapsedMsgKeys={collapsedMsgKeys}
                            solutionFile={matchedDetail?.project_context?.final_solution_path || ''}
                            getRole={captainRoleInfo.getRole}
                            onToggleMsgCollapse={toggleMsgCollapse}
                            onStartEdit={startEditMsg}
                            onCancelEdit={cancelEditMsg}
                            onEditTextChange={setEditMsgText}
                            onSaveEdit={saveEditMsg}
                            onDeleteRequest={setDeleteConfirmMsg}
                            onJumpRoom={selectRoomClean}
                          />
                        );
                      }
                      const m = item.msg;
                      if (item.kind === 'notice') {
                        return (
                          <div key={item.key} id={`group-msg-${m.seq}`} className="rounded-lg border border-slate-800/80 bg-[#090d16]/85 px-3 py-1.5 text-[11px] text-slate-300">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <span className="font-mono text-[10px] text-slate-400">[{m.msg_kind}] #{m.seq} · {m.sender_bot}</span>
                              <span className="text-[10px] text-slate-500">{fmtTime(m.created_at)}</span>
                            </div>
                            <div className="mt-1">
                              <MarkdownContent text={m.text} captain={curRoom.captain} formerCaptains={captainRoleInfo.former} />
                              <DualVisualBlock dual={m.dual} currentCaptain={curRoom.captain} formerCaptains={captainRoleInfo.former} onJumpRoom={selectRoomClean} />
                            </div>
                          </div>
                        );
                      }
                      const isHuman = m.sender_bot === 'human';
                      const isSys = m.sender_bot === 'system';
                      const sRole = !isHuman && !isSys ? captainRoleInfo.getRole(m.sender_bot) : null;
                      return (
                        <GroupMessageItem
                          key={m.seq}
                          m={m}
                          roomId={curRoom.room_id}
                          roomKind={curRoom.kind}
                          captain={curRoom.captain}
                          formerCaptains={captainRoleInfo.former}
                          senderRole={sRole}
                          showAccount={settings.show_account}
                          showSessionId={settings.show_session_id}
                          showColor={settings.show_color}
                          isEditing={editingMsgSeq === m.seq}
                          editMsgText={editMsgText}
                          editMsgBusy={editMsgBusy}
                          msgCollapsed={editingMsgSeq !== m.seq && Boolean(collapsedMsgKeys[`${curRoom.room_id}:${m.seq}`])}
                          solutionFile={matchedDetail?.project_context?.final_solution_path || m.dual?.human_visual?.solution_file || ''}
                          artifactPaths={matchedDetail?.artifact_paths || m.dual?.human_visual?.artifact_paths || null}
                          onOpenArtifact={openReportArtifact}
                          resolutionOverride={item.resBySeq?.get(m.seq) || ''}
                          getCrownRoleForTarget={captainRoleInfo.getRole}
                          onToggleCollapse={toggleMsgCollapse}
                          onStartEdit={startEditMsg}
                          onCancelEdit={cancelEditMsg}
                          onEditTextChange={setEditMsgText}
                          onSaveEdit={saveEditMsg}
                          onDeleteRequest={setDeleteConfirmMsg}
                          onJumpRoom={selectRoomClean}
                        />
                      );
                    })}
                  </>
                ) : (
                  visibleMsgs.map((m) => {
                    if (curRoom.kind === 'report' && finalReportMsg && m.msg_kind === 'system_inherit') {
                      return null;
                    }
                    const isHuman = m.sender_bot === 'human';
                    const isSys = m.sender_bot === 'system';
                    const sRole = !isHuman && !isSys ? captainRoleInfo.getRole(m.sender_bot) : null;
                    return (
                      <GroupMessageItem
                        key={m.seq}
                        m={m}
                        roomId={curRoom.room_id}
                        roomKind={curRoom.kind}
                        captain={curRoom.captain}
                        formerCaptains={captainRoleInfo.former}
                        senderRole={sRole}
                        showAccount={settings.show_account}
                        showSessionId={settings.show_session_id}
                        showColor={settings.show_color}
                        isEditing={editingMsgSeq === m.seq}
                        editMsgText={editMsgText}
                        editMsgBusy={editMsgBusy}
                        msgCollapsed={editingMsgSeq !== m.seq && Boolean(collapsedMsgKeys[`${curRoom.room_id}:${m.seq}`])}
                        solutionFile={matchedDetail?.project_context?.final_solution_path || m.dual?.human_visual?.solution_file || ''}
                        artifactPaths={matchedDetail?.artifact_paths || m.dual?.human_visual?.artifact_paths || null}
                        onOpenArtifact={openReportArtifact}
                        getCrownRoleForTarget={captainRoleInfo.getRole}
                        onToggleCollapse={toggleMsgCollapse}
                        onStartEdit={startEditMsg}
                        onCancelEdit={cancelEditMsg}
                        onEditTextChange={setEditMsgText}
                        onSaveEdit={saveEditMsg}
                        onDeleteRequest={setDeleteConfirmMsg}
                        onJumpRoom={selectRoomClean}
                      />
                    );
                  })
                )}
              </div>

              {/* Active Wait Stall Bar */}
              {(matchedDetail?.wait_stalls || []).length > 0 && (
                <div className="border-t border-slate-800 bg-[#090d16] px-3.5 py-2 text-[11px]">
                  {matchedDetail.wait_stalls.slice(0, 1).map((st) => (
                    <div key={st.stall_id} className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-amber-300">
                        🎫 卡座 {st.completed ? '已放行' : '等待应答中'} (发起: {st.initiator})
                      </span>
                      {Object.entries(st.acks || {}).map(([bot, info]) => (
                        <span
                          key={bot}
                          className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[10px] ${
                            info.state === 'done' || info.state === 'signed'
                              ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                              : info.state === 'pending'
                                ? 'border-amber-500/40 bg-amber-500/15 text-amber-200'
                                : 'border-rose-500/40 bg-rose-500/15 text-rose-300'
                          }`}
                        >
                          <span>{bot}:{info.state}{info.latency_s ? `(${info.latency_s}s)` : ''}</span>
                          <BotAvatar bot={bot} size="xs" />
                        </span>
                      ))}
                    </div>
                  ))}
                </div>
              )}

              {/* Bottom Composer (always open in report mode for Captain Q&A + live report revision) */}
              {(curRoom.kind !== 'report' || showReportComposer) && (
              <form
                onSubmit={sendGroupMsg}
                onDragOver={(e) => { e.preventDefault(); if (!dragOver) setDragOver(true); }}
                onDragLeave={(e) => { if (e.currentTarget === e.target) setDragOver(false); }}
                onDrop={handleDropFiles}
                className={`space-y-1.5 border-t border-slate-800 p-3 transition-colors ${dragOver ? 'ring-2 ring-inset ring-cyan-500/70 bg-cyan-950/20' : ''}`}
              >
                <input
                  ref={fileInputRef}
                  type="file"
                  multiple
                  onChange={(e) => uploadAttachmentFiles(e.target.files)}
                  className="hidden"
                />
                {curRoom.kind === 'report' && (
                  <div className="flex flex-wrap items-center gap-1.5 rounded-lg border border-emerald-500/30 bg-emerald-950/30 px-2.5 py-1.5 text-[10px]">
                    <span className="font-semibold text-emerald-200">💬 任务汇报交互对话：</span>
                    <button
                      type="button"
                      onClick={() => setInput((v) => `${v ? `${v} ` : ''}@${curRoom.captain} 请核对工作区代码与验证命令实证（给出精确 file:line 与真实输出）：`)}
                      className="rounded border border-cyan-500/40 bg-cyan-500/10 px-1.5 py-0.5 text-cyan-200 hover:bg-cyan-500/20"
                    >
                      🔍 核对代码与实证
                    </button>
                    <button
                      type="button"
                      onClick={() => setInput((v) => `${v ? `${v} ` : ''}@${curRoom.captain} 请如实说明未签字或失败成员的具体报错与影响边界：`)}
                      className="rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 text-amber-200 hover:bg-amber-500/20"
                    >
                      ⚠️ 追查失败/缺席细节
                    </button>
                    <button
                      type="button"
                      onClick={() => setInput('/revise 请吸收以上追问与核查结论更新任务汇报终稿并同步 FINAL_SOLUTION：')}
                      className="rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 text-emerald-200 hover:bg-emerald-500/25"
                    >
                      📝 预填修订终稿模板
                    </button>
                    <span className="ml-auto hidden text-slate-400 sm:inline">回车直问队长/成员 · 点右侧「修订终稿」可覆盖更新报告与 .md</span>
                  </div>
                )}
                <div className="flex flex-wrap items-center gap-1">
                  <button
                    type="button"
                    onClick={() => setInput((v) => `${v ? `${v} ` : ''}@all `)}
                    className="rounded border border-cyan-500/40 bg-cyan-500/10 px-2 py-0.5 text-[10px] text-cyan-300 hover:bg-cyan-500/20"
                  >
                    @all
                  </button>
                  {(curRoom.members || []).map((m) => {
                    const role = captainRoleInfo.getRole(m);
                    return (
                      <button
                        key={m}
                        type="button"
                        onClick={() => setInput((v) => `${v ? `${v} ` : ''}@${m} `)}
                        title={
                          role === 'captain'
                            ? `现任队长：${m}（点击插入 @${m}）`
                            : role === 'former'
                              ? `前任队长：${m}（点击插入 @${m}）`
                              : `点击插入 @${m}`
                        }
                        className={`inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-[10px] transition ${
                          role === 'captain'
                            ? 'border-amber-400/70 bg-amber-500/15 font-semibold text-amber-200 hover:bg-amber-500/25'
                            : role === 'former'
                              ? 'border-slate-500/70 bg-slate-800/80 text-slate-300 hover:bg-slate-800'
                              : 'border-slate-700 bg-slate-900 text-slate-300 hover:bg-slate-800'
                        }`}
                      >
                        <BotAvatar bot={m} size="xs" crownRole={role} />
                        {role === 'captain' && <Crown className="h-3 w-3 shrink-0 fill-amber-400/35 text-amber-300" />}
                        {role === 'former' && <Crown className="h-3 w-3 shrink-0 fill-slate-400/30 text-slate-400" />}
                        <span className="font-mono">@{m}</span>
                        {role === 'former' && <span className="text-[9px] text-slate-400">前</span>}
                      </button>
                    );
                  })}
                  <button
                    type="button"
                    onClick={() => setInput('/ngc @claude @cursor 专项子群')}
                    className="rounded border border-indigo-500/40 bg-indigo-500/10 px-2 py-0.5 text-[10px] text-indigo-300 hover:bg-indigo-500/20"
                  >
                    /ngc 模板
                  </button>
                  <button
                    type="button"
                    onClick={() => openCaptainModal()}
                    className="rounded border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 text-[10px] text-amber-300 hover:bg-amber-500/20"
                    title="弹窗切换队长并无缝续跑，或在输入框直接输入 /captain cursor"
                  >
                    👑 切换队长
                  </button>
                  <button
                    type="button"
                    onClick={() => setComposerHeight((h) => (h > 140 ? 76 : 220))}
                    className="ml-auto rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[10px] text-slate-300 hover:border-cyan-500/50 hover:text-cyan-200"
                    title="一键放大或还原输入区域高度（也可拖动输入框上沿手柄或右下角）"
                  >
                    {composerHeight > 140 ? '收窄输入' : '放大输入'}
                  </button>
                </div>
                <div
                  role="separator"
                  aria-orientation="horizontal"
                  title="按住上下拖动调整输入框高度（双击恢复默认）"
                  onDoubleClick={() => setComposerHeight(76)}
                  onMouseDown={(e) => {
                    e.preventDefault();
                    const startY = e.clientY;
                    const startH = composerHeight;
                    const onMove = (ev) => {
                      const nextH = Math.max(68, Math.min(420, startH + (startY - ev.clientY)));
                      setComposerHeight(nextH);
                    };
                    const onUp = () => {
                      window.removeEventListener('mousemove', onMove);
                      window.removeEventListener('mouseup', onUp);
                    };
                    window.addEventListener('mousemove', onMove);
                    window.addEventListener('mouseup', onUp);
                  }}
                  className="mb-1 flex h-2.5 cursor-ns-resize items-center justify-center rounded border border-slate-800/80 bg-[#090d16]/70 text-slate-500 transition hover:border-cyan-500/40 hover:text-cyan-300"
                >
                  <GripHorizontal className="h-3 w-3" />
                </div>
                {pendingAttachments.length > 0 && (
                  <div className="mb-1 flex flex-wrap gap-2">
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
                    onPaste={handlePasteFiles}
                    style={{ height: `${composerHeight}px` }}
                    onMouseUp={(e) => {
                      const h = Math.round(e.currentTarget.offsetHeight || 0);
                      if (h >= 68 && h <= 420 && Math.abs(h - composerHeight) > 4) {
                        setComposerHeight(h);
                      }
                    }}
                    onChange={(e) => setInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' && !e.shiftKey) {
                        e.preventDefault();
                        sendGroupMsg();
                      }
                    }}
                    placeholder={curRoom.kind === 'report'
                      ? `向队长 @${curRoom.captain} 或指定 @成员 追问方案细节、要求核对 file:line / 实测验证；或点右侧「修订终稿」更新报告与 FINAL_SOLUTION...`
                      : '输入 @all / @bot 消息，或 /captain bot（@bot 你是队长）无缝切换队长，或 /ngc @成员 子群名，或 clear 清屏...'}
                    className="min-h-[68px] max-h-[420px] flex-1 resize-y rounded-lg border border-slate-700 bg-[#090d16] px-3 py-2 text-xs text-slate-100 placeholder-slate-500 focus:border-cyan-500 focus:outline-none"
                  />
                  <div className="flex flex-col gap-1.5">
                    <ActionBtn type="submit" variant="primary" loading={sending}>
                      <Send className="h-3.5 w-3.5" /> {curRoom.kind === 'report' ? '追问/发送' : '发送'}
                    </ActionBtn>
                    {curRoom.kind === 'report' && (
                      <>
                        <ActionBtn
                          type="button"
                          variant="success"
                          loading={sending}
                          onClick={() => sendGroupMsg(null, { implementSolution: true })}
                          title="按当前定案方案派工工具席位直接修改代码并运行实测验证"
                        >
                          <Wrench className="h-3.5 w-3.5" /> 按定案落地执行
                        </ActionBtn>
                        <ActionBtn
                          type="button"
                          variant="warning"
                          loading={sending}
                          onClick={() => sendGroupMsg(null, { reviseReport: true })}
                          title="要求队长按当前输入框要求重写/修订任务汇报终稿，并同步更新 FINAL_SOLUTION_*.md"
                        >
                          <Sparkles className="h-3.5 w-3.5" /> 修订终稿
                        </ActionBtn>
                      </>
                    )}
                  </div>
                </div>
              </form>
              )}
            </>
          )}
        </section>

        {/* Resizable Per-Bot Virtual Desktop Split Pane */}
        {showGroupDesktop && (
          <>
            <div
              role="separator"
              aria-orientation="vertical"
              aria-label="拖动调整群成员虚拟桌面宽度"
              tabIndex={0}
              title={`按住左右拖动调整虚拟桌面宽度（当前 ${groupDeskWidth}px，双击恢复 ${GROUP_DESK_WIDTH_DEFAULT}px）`}
              onPointerDown={startGroupDeskResize}
              onDoubleClick={() => setGroupDeskWidth(GROUP_DESK_WIDTH_DEFAULT)}
              className="group relative hidden w-3 shrink-0 cursor-col-resize select-none items-center justify-center touch-none focus:outline-none lg:flex"
            >
              <div
                className={`h-full w-px transition-colors ${
                  draggingPane === 'botdesk'
                    ? 'bg-cyan-400 shadow-[0_0_8px_rgba(34,211,238,0.65)]'
                    : 'bg-slate-800/70 group-hover:bg-cyan-400/80'
                }`}
              />
              <span
                className={`pointer-events-none absolute top-1/2 -translate-y-12 rounded border px-0.5 py-2 transition ${
                  draggingPane === 'botdesk'
                    ? 'border-cyan-400 bg-cyan-950 text-cyan-200'
                    : 'border-slate-700/80 bg-[#0f1627] text-slate-500 opacity-75 group-hover:border-cyan-400/70 group-hover:text-cyan-300 group-hover:opacity-100'
                }`}
              >
                <GripVertical className="h-3.5 w-2.5" />
              </span>
            </div>
            <div className={`min-w-0 lg:w-[var(--gdesk-w)] lg:shrink-0 ${paneHeightCls}`}>
              <BotVirtualDesktopPane
                botId={effectiveGroupDesktopBot}
                active={isActive && showGroupDesktop}
                workspacePath={matchedDetail?.project_context?.project_path || ''}
                roomMembers={curRoom?.members || []}
                onSelectBot={(b) => setGroupDesktopBot(b)}
                onClose={() => setShowGroupDesktop(false)}
                notify={notify}
                fillHeight
              />
            </div>
          </>
        )}

        {/* Right: Member Health Cursors & Retrospective Panel */}
        {rightSidebarVisible && (
        <>
        <div
          role="separator"
          aria-orientation="vertical"
          aria-label="拖动调整右侧成员游标面板宽度"
          tabIndex={0}
          title={`按住左右拖动调整成员栏宽度（当前 ${memberWidth}px，双击恢复 ${MEMBER_WIDTH_DEFAULT}px）`}
          onPointerDown={(e) => startPaneResize('member', e)}
          onDoubleClick={() => setMemberWidth(MEMBER_WIDTH_DEFAULT)}
          onKeyDown={(e) => {
            if (e.key === 'ArrowLeft') { e.preventDefault(); setMemberWidth((w) => Math.min(MEMBER_WIDTH_MAX, w + 16)); }
            if (e.key === 'ArrowRight') { e.preventDefault(); setMemberWidth((w) => Math.max(MEMBER_WIDTH_MIN, w - 16)); }
          }}
          className="group relative hidden w-3 shrink-0 cursor-col-resize select-none items-center justify-center touch-none focus:outline-none lg:flex"
        >
          <div
            className={`h-full w-px transition-colors ${
              draggingPane === 'member'
                ? 'bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.65)]'
                : 'bg-slate-800/70 group-hover:bg-emerald-400/80'
            }`}
          />
          <span
            className={`pointer-events-none absolute top-1/2 -translate-y-24 rounded border px-0.5 py-2 transition ${
              draggingPane === 'member'
                ? 'border-emerald-400 bg-emerald-950 text-emerald-200'
                : 'border-slate-700/80 bg-[#0f1627] text-slate-500 opacity-75 group-hover:border-emerald-400/70 group-hover:text-emerald-300 group-hover:opacity-100'
            }`}
          >
            <GripVertical className="h-3.5 w-2.5" />
          </span>
          {draggingPane === 'member' && (
            <span className="pointer-events-none absolute top-3 z-40 rounded border border-emerald-500/60 bg-[#070b14]/95 px-1.5 py-0.5 font-mono text-[10px] text-emerald-200 shadow-lg">
              {memberWidth}px
            </span>
          )}
        </div>
        <aside className={`min-w-0 space-y-3 rounded-xl border border-slate-800 bg-[#0e1422] p-3 text-xs lg:w-[var(--member-w)] lg:shrink-0 lg:overflow-y-auto ${paneHeightCls}`}>
          <div>
            <div className="mb-2 flex flex-wrap items-center justify-between gap-1.5">
              <span className="flex items-center gap-1.5 whitespace-nowrap font-semibold text-slate-200">
                <ShieldCheck className="h-4 w-4 shrink-0 text-emerald-400" /> 成员游标与健康池
              </span>
              <div className="flex flex-wrap items-center gap-1">
                {curRoom && (() => {
                  const roomDone = curRoom.status === 'done' || curRoom.phase === 'done';
                  return (
                  <>
                    <select
                      disabled={roomDone}
                      value={roomDone ? '0' : String(settings.health_check_interval_sec || 0)}
                      onChange={(e) =>
                        patchRoomSettings({
                          settings: { ...settings, health_check_interval_sec: Number(e.target.value) },
                        })
                      }
                      title={roomDone ? '辩论已结束（done），定时健康巡检已自动停止' : '设置群聊定时自动探测成员健康并自动切号'}
                      className="rounded border border-slate-700 bg-[#090d16] px-1.5 py-0.5 text-[10px] text-slate-200 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      <option value="0">定时: 关闭</option>
                      <option value="180">定时: 3分钟</option>
                      <option value="300">定时: 5分钟</option>
                      <option value="600">定时: 10分钟</option>
                      <option value="1800">定时: 30分钟</option>
                    </select>
                    <button
                      type="button"
                      disabled={preflightBusy || Boolean(matchedDetail?.preflight_running)}
                      onClick={() => triggerPreflight(curRoom.room_id)}
                      title="向所有成员发送真实保活消息检测账号连通性，异常自动切换池内健康号"
                      className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded border border-emerald-500/40 bg-emerald-500/10 px-2 py-0.5 text-[10px] text-emerald-200 transition hover:bg-emerald-500/20 disabled:opacity-50"
                    >
                      {(preflightBusy || matchedDetail?.preflight_running) ? <Loader2 className="h-3 w-3 animate-spin" /> : <RefreshCw className="h-3 w-3" />}
                      全员检活 &amp; 切号
                    </button>
                  </>
                  );
                })()}
                <button
                  type="button"
                  onClick={() => (curRoom?.kind === 'report' ? setShowReportSidebar(false) : setShowMemberSidebar(false))}
                  title="折叠右侧成员游标面板（加宽主对话区）"
                  className="inline-flex items-center gap-1 rounded border border-slate-700 bg-[#090d16] px-1.5 py-0.5 text-[10px] font-normal text-slate-300 hover:border-cyan-500/40 hover:text-cyan-200"
                >
                  <PanelRightClose className="h-3 w-3" /> 收起
                </button>
              </div>
            </div>
            {curRoom && curRoom.status !== 'done' && curRoom.phase !== 'done' && Number(settings.health_check_interval_sec || 0) >= 60 && (
              <div className="mb-1.5 flex items-center justify-between rounded border border-cyan-500/25 bg-cyan-500/5 px-2 py-0.5 text-[10px] text-cyan-200">
                <span>⏱️ 已开启定时巡检：每 {Math.round(Number(settings.health_check_interval_sec) / 60)} 分钟</span>
                <span className="font-mono text-slate-400">
                  {settings.last_auto_probe_at ? `上次 ${fmtTime(settings.last_auto_probe_at)}` : '待首轮'}
                </span>
              </div>
            )}
            {matchedDetail?.preflight_running && (
              <div className="mb-2 rounded border border-amber-500/40 bg-amber-500/10 px-2 py-1 text-[10px] text-amber-200">
                ⏳ 正在向各选中成员发送保活消息检测账号状态（异常号将自动切换）...
              </div>
            )}
            <div className="space-y-1.5">
              {(matchedDetail?.cursors || []).length === 0 ? (
                <div className="text-slate-500">选择群聊后显示各 Bot 游标同步状态</div>
              ) : (
                (matchedDetail?.cursors || []).map((c) => {
                  const mmMap = settings.member_models || {};
                  const mamMap = settings.member_account_models || {};
                  const botSelected = String(mmMap[c.bot] || '');
                  const activeAcctKey = c.active_account ? `${c.bot}:${c.active_account}` : '';
                  const activeAcctSelected = activeAcctKey ? String(mamMap[activeAcctKey] || '') : '';
                  return (
                    <CursorMemberCard
                      key={c.bot}
                      c={c}
                      role={captainRoleInfo.getRole(c.bot)}
                      isVice={curRoom?.vice_captain === c.bot}
                      roomKind={curRoom?.kind || ''}
                      roomId={curRoom?.room_id || ''}
                      cat={memberModelsCatalog?.[c.bot]}
                      botSelected={botSelected}
                      activeAcctSelected={activeAcctSelected}
                      mamMap={mamMap}
                      acctPanelOpen={Boolean(expandedAcctCursor[c.bot])}
                      capBusy={capBusy}
                      onSwitchCaptain={switchRoomCaptain}
                      onRepair={triggerRepairRoom}
                      onToggleAcctPanel={(b) => setExpandedAcctCursor((p) => ({ ...p, [b]: !p[b] }))}
                      onSelectBotModel={(b, val) => patchRoomSettings({ settings: { ...settings, member_models: { ...mmMap, [b]: val } } })}
                      onSelectAcctModel={(akey, val) => patchRoomSettings({ settings: { ...settings, member_account_models: { ...mamMap, [akey]: val } } })}
                    />
                  );
                })
              )}
            </div>
          </div>
        </aside>
        </>
        )}
      </div>

      {/* Create Root / NGC Sub Room Modal */}
      {createOpen && (
        <DrawerModal open={createOpen} title={createKind === 'sub' ? '创建同 Project 子群 (/ngc)' : '创建新主群'} onClose={() => !creatingRoom && setCreateOpen(false)}>
          <form onSubmit={submitCreateRoom} className="space-y-3 text-xs">
            <div>
              <label className="mb-1 block text-slate-400">群名称</label>
              <input
                type="text"
                value={formTitle}
                onChange={(e) => setFormTitle(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-3 py-2 text-slate-100"
              />
            </div>
            <div className="grid grid-cols-3 gap-2">
              <div>
                <label className="mb-1 block text-slate-400">队长</label>
                <select value={formCaptain} onChange={(e) => setFormCaptain(e.target.value)} className="w-full rounded border border-slate-700 bg-[#090d16] px-2 py-1.5 text-slate-100">
                  {formMembers.map((m) => <option key={m} value={m}>{m}</option>)}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-slate-400">默认模式</label>
                <select value={formMode} onChange={(e) => setFormMode(e.target.value)} className="w-full rounded border border-slate-700 bg-[#090d16] px-2 py-1.5 text-slate-100">
                  {MODE_OPTIONS.map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-slate-400">辩论深度上限</label>
                <select value={formDepth} onChange={(e) => setFormDepth(e.target.value)} className="w-full rounded border border-slate-700 bg-[#090d16] px-2 py-1.5 text-slate-100">
                  {DEPTH_OPTIONS.map((d) => <option key={d.id} value={d.id}>{d.label}</option>)}
                </select>
              </div>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <div>
                <label className="mb-1 block text-slate-400">消息订阅与回复模式</label>
                <select value={formListenMode} onChange={(e) => setFormListenMode(e.target.value)} className="w-full rounded border border-slate-700 bg-[#090d16] px-2 py-1.5 text-slate-100">
                  {LISTEN_MODE_OPTIONS.map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-slate-400">全员听后互评轮数上限</label>
                <select value={formHearMaxRounds} onChange={(e) => setFormHearMaxRounds(Number(e.target.value))} className="w-full rounded border border-slate-700 bg-[#090d16] px-2 py-1.5 text-slate-100">
                  <option value={1}>1 轮 (快速收口)</option>
                  <option value={2}>2 轮 (默认均衡)</option>
                  <option value={3}>3 轮 (充分辩论)</option>
                  <option value={4}>4 轮 (深度交锋)</option>
                </select>
              </div>
            </div>
            <div>
              <label className="mb-1 block text-slate-400">选择群成员（/ngc 子群可自由重选新成员名单）</label>
              <div className="flex flex-wrap gap-2">
                {(models.length ? models.map((m) => m.id) : ['antigravity', 'claude', 'cursor', 'chatgpt', 'geminiweb', 'workbuddy', 'chatgptweb', 'deepseekweb', 'googleweb']).map((id) => {
                  const chk = formMembers.includes(id);
                  const mMeta = models.find((x) => x.id === id);
                  const hasPoolCnt = mMeta && Number(mMeta.total_count) > 0;
                  const okCnt = Number(mMeta?.ok_count || 0);
                  const totCnt = Number(mMeta?.total_count || 0);
                  return (
                    <label
                      key={id}
                      className={`flex cursor-pointer items-center gap-1.5 rounded-lg border px-2.5 py-1.5 ${
                        chk ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-200' : 'border-slate-700 bg-[#090d16] text-slate-400'
                      }`}
                    >
                      <input type="checkbox" checked={chk} onChange={() => toggleMember(id)} className="accent-cyan-500" />
                      <BotAvatar bot={id} size="xs" />
                      <span className="font-mono">{id}</span>
                      {hasPoolCnt && (
                        <span className={`rounded px-1 font-mono text-[10px] ${
                          okCnt > 0 ? 'bg-emerald-500/15 text-emerald-300' : 'bg-rose-500/20 text-rose-300'
                        }`}>
                          {okCnt}/{totCnt}
                        </span>
                      )}
                    </label>
                  );
                })}
              </div>
            </div>
            <MemberModelGridEditor
              members={formMembers}
              catalog={memberModelsCatalog}
              memberModels={formMemberModels}
              accountModels={formMemberAccountModels}
              onChangeBotModel={(bid, val) => setFormMemberModels((p) => ({ ...p, [bid]: val }))}
              onChangeAccountModel={(key, val) => setFormMemberAccountModels((p) => ({ ...p, [key]: val }))}
            />
            <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-emerald-500/30 bg-emerald-500/5 px-3 py-2 text-[11px] text-emerald-200">
              <input
                type="checkbox"
                checked={formPreflight}
                onChange={(e) => setFormPreflight(e.target.checked)}
                className="accent-emerald-500"
              />
              <span>开团后自动向所有选中成员发送保活消息检测账号可用性（异常号自动切换池内健康号，无号可用立即标 dead 禁呼叫）</span>
            </label>
            <div className="flex justify-end gap-2 pt-2">
              <ActionBtn disabled={creatingRoom} onClick={() => setCreateOpen(false)}>取消</ActionBtn>
              <ActionBtn type="submit" variant="primary" loading={creatingRoom} disabled={creatingRoom || !formMembers.length}>
                {creatingRoom ? '创建中...' : '确认创建'}
              </ActionBtn>
            </div>
          </form>
        </DrawerModal>
      )}

      {/* Multi-Topic Orchestration Modal */}
      {orchOpen && curRoom && (
        <DrawerModal open={orchOpen} title={`发起多议题闭环 · ${curRoom.title}`} onClose={() => setOrchOpen(false)}>
          <form onSubmit={launchOrchestrate} className="space-y-3 text-xs">
            <div className="flex items-center gap-3">
              <label className="text-slate-400">流程模式：</label>
              <select value={orchMode} onChange={(e) => setOrchMode(e.target.value)} className="rounded border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-slate-100">
                <option value="debate">团队辩论（队长点名·逐位发言·逆否跟贴·深度 {curRoom.depth_limit}）</option>
                <option value="collab">团队分工（多工防独占·非自审互查）</option>
              </select>
            </div>
            <div>
              <label className="mb-1 block text-slate-400">总背景说明（可选）</label>
              <input
                type="text"
                value={orchTask}
                onChange={(e) => setOrchTask(e.target.value)}
                placeholder="例如：围绕 ai-group-chat 控制台开展全面源码审核与测试"
                className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-3 py-1.5 text-slate-100"
              />
            </div>
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <label className="font-semibold text-slate-300">议题清单 ({orchTopics.length})</label>
                <ActionBtn onClick={() => setOrchTopics((p) => [...p, `议题 ${p.length + 1}：`])}>
                  <Plus className="h-3 w-3" /> 添加议题
                </ActionBtn>
              </div>
              {orchTopics.map((tp, idx) => (
                <div key={idx} className="flex items-center gap-2">
                  <span className="w-5 font-mono text-slate-400">{idx + 1}.</span>
                  <input
                    type="text"
                    value={tp}
                    onChange={(e) => setOrchTopics((p) => p.map((x, i) => (i === idx ? e.target.value : x)))}
                    className="flex-1 rounded border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-slate-100"
                  />
                  {orchTopics.length > 1 && (
                    <button type="button" onClick={() => setOrchTopics((p) => p.filter((_, i) => i !== idx))} className="text-rose-400">
                      <X className="h-3.5 w-3.5" />
                    </button>
                  )}
                </div>
              ))}
            </div>
            <div className="flex justify-end gap-2 pt-2">
              <ActionBtn onClick={() => setOrchOpen(false)}>取消</ActionBtn>
              <ActionBtn type="submit" variant="success" loading={orchBusy}>🚀 启动团队闭环</ActionBtn>
            </div>
          </form>
        </DrawerModal>
      )}

      {deleteConfirmRoom && (
        <DrawerModal open={Boolean(deleteConfirmRoom)} title="确认删除群聊" onClose={() => setDeleteConfirmRoom(null)}>
          <div className="space-y-3 text-xs text-slate-200">
            <p>
              确认永久删除群聊 <span className="font-semibold text-white">{deleteConfirmRoom.title}</span>
              （<span className="font-mono text-cyan-300">{deleteConfirmRoom.room_id}</span>）？
            </p>
            {(deleteConfirmRoom.children || []).length > 0 && (
              <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-2.5 text-amber-200">
                ⚠️ 注意：该主群下还有 <b>{deleteConfirmRoom.children.length}</b> 个子群聊，删除主群会级联删除所有子群与消息。若仅想删某子群，请点击子群行右侧的删除按钮。
              </div>
            )}
            <div className="flex justify-end gap-2 pt-2">
              <ActionBtn onClick={() => setDeleteConfirmRoom(null)}>取消</ActionBtn>
              <ActionBtn variant="danger" onClick={confirmDeleteRoom}>确认永久删除</ActionBtn>
            </div>
          </div>
        </DrawerModal>
      )}

      {deleteConfirmMsg && (
        <DrawerModal open={Boolean(deleteConfirmMsg)} title={`确认删除消息 #${deleteConfirmMsg.seq}`} onClose={() => setDeleteConfirmMsg(null)}>
          <div className="space-y-3 text-xs text-slate-200">
            <p>
              确认从当前群聊中永久删除 <span className="font-mono text-cyan-300">{deleteConfirmMsg.sender_bot}</span> 的消息{' '}
              <span className="font-mono text-slate-400">#{deleteConfirmMsg.seq}</span>？
            </p>
            <div className="max-h-40 overflow-y-auto rounded-lg border border-slate-800 bg-[#090d16] p-2.5 font-mono text-[11px] text-slate-300">
              {String(deleteConfirmMsg.text || '').slice(0, 400)}
            </div>
            <div className="flex justify-end gap-2 pt-2">
              <ActionBtn onClick={() => setDeleteConfirmMsg(null)}>取消</ActionBtn>
              <ActionBtn variant="danger" onClick={confirmDeleteMsg}>确认删除消息</ActionBtn>
            </div>
          </div>
        </DrawerModal>
      )}

      {editRoomTarget && (
        <DrawerModal
          open={Boolean(editRoomTarget)}
          title={`✏️ 编辑群聊 · ${editRoomTarget.title}`}
          subtitle={`${editRoomTarget.room_id} · ${editRoomTarget.project_id}/${editRoomTarget.slot_name}`}
          onClose={() => !editRoomBusy && setEditRoomTarget(null)}
        >
          <form onSubmit={submitEditRoom} className="space-y-3 text-xs text-slate-200">
            <div>
              <label className="mb-1 block text-slate-400">群名称</label>
              <input
                type="text"
                value={editTitle}
                onChange={(e) => setEditTitle(e.target.value)}
                maxLength={80}
                className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-3 py-2 text-slate-100 focus:border-cyan-500 focus:outline-none"
              />
            </div>

            <div>
              <label className="mb-1 block text-slate-400">议题锚点 / 群说明（topic_anchor）</label>
              <textarea
                rows={3}
                value={editTopicAnchor}
                onChange={(e) => setEditTopicAnchor(e.target.value)}
                maxLength={300}
                placeholder="输入该群或子群的核心议题/目标锚点..."
                className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-3 py-2 text-slate-100 focus:border-cyan-500 focus:outline-none"
              />
            </div>

            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              <div>
                <label className="mb-1 block text-slate-400">队长</label>
                <select
                  value={editCaptain}
                  onChange={(e) => {
                    const nextCap = e.target.value;
                    setEditCaptain(nextCap);
                    if (editViceCaptain === nextCap) setEditViceCaptain('');
                  }}
                  className="w-full rounded border border-slate-700 bg-[#090d16] px-2 py-1.5 text-slate-100"
                >
                  {editMembers.map((m) => (
                    <option key={m} value={m}>{m}</option>
                  ))}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-slate-400">法定副队长</label>
                <select
                  value={editViceCaptain}
                  onChange={(e) => setEditViceCaptain(e.target.value)}
                  className="w-full rounded border border-slate-700 bg-[#090d16] px-2 py-1.5 text-slate-100"
                >
                  <option value="">自动顺位分配</option>
                  {editMembers
                    .filter((m) => m !== editCaptain)
                    .map((m) => (
                      <option key={m} value={m}>{m}</option>
                    ))}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-slate-400">默认模式</label>
                <select
                  value={editMode}
                  onChange={(e) => setEditMode(e.target.value)}
                  className="w-full rounded border border-slate-700 bg-[#090d16] px-2 py-1.5 text-slate-100"
                >
                  {MODE_OPTIONS.map((o) => (
                    <option key={o.id} value={o.id}>{o.label}</option>
                  ))}
                  {editMode === 'fast_repair' && <option value="fast_repair">极速旁路修复 (fast_repair)</option>}
                  {editMode === 'report' && <option value="report">任务汇报 (report)</option>}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-slate-400">辩论深度上限</label>
                <select
                  value={editDepth}
                  onChange={(e) => setEditDepth(e.target.value)}
                  className="w-full rounded border border-slate-700 bg-[#090d16] px-2 py-1.5 text-slate-100"
                >
                  {DEPTH_OPTIONS.map((d) => (
                    <option key={d.id} value={d.id}>{d.label}</option>
                  ))}
                </select>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
              <div>
                <label className="mb-1 block text-slate-400">消息订阅模式</label>
                <select
                  value={editListenMode}
                  onChange={(e) => setEditListenMode(e.target.value)}
                  className="w-full rounded border border-slate-700 bg-[#090d16] px-2 py-1.5 text-slate-100"
                >
                  {LISTEN_MODE_OPTIONS.map((o) => (
                    <option key={o.id} value={o.id}>{o.label}</option>
                  ))}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-slate-400">互评接力轮数</label>
                <select
                  value={editHearMaxRounds}
                  onChange={(e) => setEditHearMaxRounds(Number(e.target.value))}
                  className="w-full rounded border border-slate-700 bg-[#090d16] px-2 py-1.5 text-slate-100"
                >
                  <option value={1}>1 轮</option>
                  <option value={2}>2 轮</option>
                  <option value={3}>3 轮</option>
                  <option value={4}>4 轮</option>
                  <option value={6}>6 轮</option>
                  <option value={8}>8 轮</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-slate-400">定时健康巡检</label>
                <select
                  disabled={editRoomTarget?.status === 'done' || editRoomTarget?.phase === 'done'}
                  value={(editRoomTarget?.status === 'done' || editRoomTarget?.phase === 'done') ? '0' : String(editHealthInterval)}
                  onChange={(e) => setEditHealthInterval(Number(e.target.value))}
                  className="w-full rounded border border-slate-700 bg-[#090d16] px-2 py-1.5 text-slate-100 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <option value="0">关闭</option>
                  <option value="180">每 3 分钟</option>
                  <option value="300">每 5 分钟</option>
                  <option value="600">每 10 分钟</option>
                  <option value="1800">每 30 分钟</option>
                </select>
              </div>
            </div>

            <div>
              <label className="mb-1 block text-slate-400">
                群成员名单（已选 {editMembers.length} 名，可增删成员并同步游标）
              </label>
              <div className="flex flex-wrap gap-2">
                {Array.from(
                  new Set([
                    ...(models.length
                      ? models.map((m) => m.id)
                      : ['antigravity', 'claude', 'cursor', 'chatgpt', 'geminiweb', 'workbuddy', 'chatgptweb', 'deepseekweb', 'googleweb']),
                    ...editMembers,
                  ]),
                ).map((id) => {
                  const chk = editMembers.includes(id);
                  const mMeta = models.find((x) => x.id === id);
                  const hasPoolCnt = mMeta && Number(mMeta.total_count) > 0;
                  const okCnt = Number(mMeta?.ok_count || 0);
                  const totCnt = Number(mMeta?.total_count || 0);
                  return (
                    <label
                      key={id}
                      className={`flex cursor-pointer items-center gap-1.5 rounded-lg border px-2.5 py-1.5 ${
                        chk ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-200' : 'border-slate-700 bg-[#090d16] text-slate-400'
                      }`}
                    >
                      <input type="checkbox" checked={chk} onChange={() => toggleEditMember(id)} className="accent-cyan-500" />
                      <BotAvatar bot={id} size="xs" />
                      <span className="font-mono">{id}</span>
                      {id === editCaptain && <Crown className="h-3 w-3 text-amber-300" />}
                      {hasPoolCnt && (
                        <span
                          className={`rounded px-1 font-mono text-[10px] ${
                            okCnt > 0 ? 'bg-emerald-500/15 text-emerald-300' : 'bg-rose-500/20 text-rose-300'
                          }`}
                        >
                          {okCnt}/{totCnt}
                        </span>
                      )}
                    </label>
                  );
                })}
              </div>
            </div>

            <MemberModelGridEditor
              members={editMembers}
              catalog={memberModelsCatalog}
              memberModels={editMemberModels}
              accountModels={editMemberAccountModels}
              onChangeBotModel={(bid, val) => setEditMemberModels((p) => ({ ...p, [bid]: val }))}
              onChangeAccountModel={(key, val) => setEditMemberAccountModels((p) => ({ ...p, [key]: val }))}
            />
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <div className="flex flex-wrap items-center gap-3 rounded-lg border border-slate-800 bg-[#090d16] px-3 py-2">
                <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-slate-300">
                  <input type="checkbox" checked={editShowAccount} onChange={(e) => setEditShowAccount(e.target.checked)} className="accent-cyan-500" />
                  显示账号
                </label>
                <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-slate-300">
                  <input type="checkbox" checked={editShowSessionId} onChange={(e) => setEditShowSessionId(e.target.checked)} className="accent-cyan-500" />
                  显示会话ID
                </label>
                <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-slate-300">
                  <input type="checkbox" checked={editShowColor} onChange={(e) => setEditShowColor(e.target.checked)} className="accent-cyan-500" />
                  同色标识
                </label>
              </div>
              <div>
                <input
                  type="text"
                  value={editLinkedTs}
                  onChange={(e) => setEditLinkedTs(e.target.value)}
                  placeholder="关联 Slack Thread TS（可选）"
                  className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-3 py-2 font-mono text-xs text-slate-100"
                />
              </div>
            </div>

            <div className="flex justify-end gap-2 pt-2">
              <ActionBtn disabled={editRoomBusy} onClick={() => setEditRoomTarget(null)}>取消</ActionBtn>
              <ActionBtn type="submit" variant="primary" loading={editRoomBusy} disabled={editRoomBusy || !editMembers.length}>
                <Save className="h-3.5 w-3.5" /> 保存群聊编辑
              </ActionBtn>
            </div>
          </form>
        </DrawerModal>
      )}

      {capModalOpen && curRoom && (
        <DrawerModal open={capModalOpen} title={`👑 切换群队长 · ${curRoom.title}`} onClose={() => setCapModalOpen(false)}>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              switchRoomCaptain(capTarget, {
                vice_captain: viceTarget,
                wake: capWake,
                interrupt_running: capInterrupt,
                sync_subrooms: capSyncSub,
                linked_thread_ts: capLinkedTs.trim(),
                reason: capReason.trim() || 'manual_webui',
              });
            }}
            className="space-y-3 text-xs text-slate-200"
          >
            <div className="rounded-lg border border-slate-800 bg-[#090d16] p-2.5 text-[11px] text-slate-300">
              当前队长：<span className="font-mono font-semibold text-cyan-300">{curRoom.captain}</span> · 法定副队长：
              <span className="font-mono text-slate-200">{curRoom.vice_captain || '-'}</span> · 当前阶段：
              <span className="font-mono text-amber-300">{progress.phase || curRoom.phase || 'idle'}</span>
            </div>

            <div>
              <label className="mb-1.5 block font-semibold text-slate-300">选择新任队长（非成员将自动入群并继承增量总线）</label>
              <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-3">
                {(models.length ? models.map((m) => m.id) : [...new Set([...(curRoom.members || []), 'antigravity', 'claude', 'cursor', 'chatgpt', 'geminiweb', 'chatgptweb', 'deepseekweb', 'googleweb', 'workbuddy'])]).map((id) => {
                  const cursor = (matchedDetail?.cursors || []).find((c) => c.bot === id);
                  const inRoom = (curRoom.members || []).includes(id);
                  const role = captainRoleInfo.getRole(id);
                  const selected = capTarget === id;
                  return (
                    <button
                      key={id}
                      type="button"
                      onClick={() => setCapTarget(id)}
                      className={`flex items-center justify-between gap-1.5 rounded-lg border px-2.5 py-2 text-left transition ${
                        selected
                          ? 'border-cyan-500 bg-cyan-500/15 text-cyan-100'
                          : 'border-slate-800 bg-[#090d16] text-slate-300 hover:border-slate-700'
                      }`}
                    >
                      <span className="inline-flex min-w-0 items-center gap-1.5">
                        <BotAvatar bot={id} size="xs" crownRole={role} />
                        <span className="truncate font-mono">{id}</span>
                      </span>
                      <span className={`shrink-0 text-[10px] ${
                        role === 'captain' ? 'text-amber-300' : 'text-slate-400'
                      }`}>
                        {role === 'captain' ? '现任队长' : role === 'former' ? '前队长' : cursor ? cursor.status : inRoom ? '成员' : '+入群'}
                      </span>
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <div>
                <label className="mb-1 block text-slate-400">法定副队长（可选）</label>
                <select
                  value={viceTarget}
                  onChange={(e) => setViceTarget(e.target.value)}
                  className="w-full rounded border border-slate-700 bg-[#090d16] px-2 py-1.5 text-slate-100"
                >
                  <option value="">自动顺位协调</option>
                  {(models.length ? models.map((m) => m.id) : (curRoom.members || []))
                    .filter((b) => b !== capTarget)
                    .map((b) => (
                      <option key={b} value={b}>{b}</option>
                    ))}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-slate-400">关联 Slack Thread TS（可选，同步底层线程）</label>
                <input
                  type="text"
                  value={capLinkedTs}
                  onChange={(e) => setCapLinkedTs(e.target.value)}
                  placeholder="如 1796000000.123456"
                  className="w-full rounded border border-slate-700 bg-[#090d16] px-2.5 py-1.5 font-mono text-slate-100"
                />
              </div>
            </div>

            <div>
              <label className="mb-1 block text-slate-400">切换原因 / 交接备注</label>
              <input
                type="text"
                value={capReason}
                onChange={(e) => setCapReason(e.target.value)}
                placeholder="例如：原队长 401 鉴权异常，手动切换续跑"
                className="w-full rounded border border-slate-700 bg-[#090d16] px-2.5 py-1.5 text-slate-100"
              />
            </div>

            <div className="space-y-1.5 rounded-lg border border-slate-800 bg-[#090d16] p-2.5 text-[11px]">
              <label className="flex cursor-pointer items-center gap-2 text-slate-200">
                <input type="checkbox" checked={capWake} onChange={(e) => setCapWake(e.target.checked)} className="accent-cyan-500" />
                <span>切换后立即唤醒新队长无缝接管续跑（自动承接未完成任务或断点闭环）</span>
              </label>
              {matchedDetail?.running && (
                <label className="flex cursor-pointer items-center gap-2 text-amber-200">
                  <input type="checkbox" checked={capInterrupt} onChange={(e) => setCapInterrupt(e.target.checked)} className="accent-amber-500" />
                  <span>中断当前卡住的调度轮次，由新队长从断点接管</span>
                </label>
              )}
              <label className="flex cursor-pointer items-center gap-2 text-slate-300">
                <input type="checkbox" checked={capSyncSub} onChange={(e) => setCapSyncSub(e.target.checked)} className="accent-cyan-500" />
                <span>同步切换本群名下所有非修理子群 (`/ngc`) 的队长</span>
              </label>
            </div>

            <div className="flex justify-end gap-2 pt-2">
              <ActionBtn onClick={() => setCapModalOpen(false)}>取消</ActionBtn>
              <ActionBtn type="submit" variant="primary" loading={capBusy}>👑 确认切换并同步底层</ActionBtn>
            </div>
          </form>
        </DrawerModal>
      )}
      {artifactPreview && (
        <DrawerModal
          open={Boolean(artifactPreview)}
          title={`📦 交付产物预览 · ${artifactPreview.path || ''}`}
          onClose={() => setArtifactPreview(null)}
        >
          <div className="space-y-3 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-cyan-500/35 bg-cyan-950/30 px-3 py-2 text-[11px] text-cyan-200">
              <div className="min-w-0 flex-1 truncate font-mono" title={artifactPreview.path}>{artifactPreview.path}</div>
              <div className="flex flex-wrap items-center gap-1.5">
                {artifactPreview.data?.size != null && (
                  <span className="rounded bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                    {artifactPreview.data.size} B
                  </span>
                )}
                {artifactPreview.data?.content && (
                  <button
                    type="button"
                    onClick={() => {
                      navigator.clipboard?.writeText(String(artifactPreview.data.content || '')).then(() => notify('已复制文件内容', 'success')).catch(() => {});
                    }}
                    className="inline-flex items-center gap-1 rounded border border-slate-700 bg-[#090d16] px-2 py-0.5 text-[11px] text-slate-200 hover:border-cyan-400"
                  >
                    <Copy className="h-3 w-3" /> 复制全文
                  </button>
                )}
                <a
                  href={`/api/group-chat/rooms/${encodeURIComponent(artifactPreview.roomId)}/artifact?path=${encodeURIComponent(artifactPreview.path)}&raw=1`}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 rounded border border-cyan-500/45 bg-cyan-500/15 px-2 py-0.5 text-[11px] text-cyan-200 hover:bg-cyan-500/25"
                >
                  <Eye className="h-3 w-3" /> 新标签页直开
                </a>
                <a
                  href={`/api/group-chat/rooms/${encodeURIComponent(artifactPreview.roomId)}/artifact?path=${encodeURIComponent(artifactPreview.path)}&download=1`}
                  className="inline-flex items-center gap-1 rounded border border-emerald-500/45 bg-emerald-500/15 px-2 py-0.5 text-[11px] text-emerald-200 hover:bg-emerald-500/25"
                >
                  <Download className="h-3 w-3" /> 下载
                </a>
              </div>
            </div>
            {artifactPreview.loading ? (
              <div className="flex items-center justify-center gap-2 py-12 text-slate-400">
                <Loader2 className="h-4 w-4 animate-spin" /> 正在读取交付物内容...
              </div>
            ) : artifactPreview.error ? (
              <div className="rounded-lg border border-rose-500/40 bg-rose-950/30 p-4 text-rose-200">
                读取失败：{artifactPreview.error}
              </div>
            ) : artifactPreview.data?.kind === 'image' ? (
              <div className="max-h-[72vh] overflow-auto rounded-lg border border-slate-800 bg-[#090d16] p-3 text-center">
                <img
                  src={`/api/group-chat/rooms/${encodeURIComponent(artifactPreview.roomId)}/artifact?path=${encodeURIComponent(artifactPreview.path)}&raw=1`}
                  alt={artifactPreview.path}
                  className="mx-auto max-h-[66vh] rounded"
                />
              </div>
            ) : artifactPreview.data?.kind === 'binary' ? (
              <div className="rounded-lg border border-slate-800 bg-[#090d16] p-4 text-slate-300">
                该产物为二进制文件（{artifactPreview.data.mime || 'binary'}），请点击上方「新标签页直开」或「下载」。
              </div>
            ) : (
              <div className="max-h-[72vh] overflow-y-auto rounded-lg border border-slate-800 bg-[#090d16] p-4 leading-relaxed text-slate-100">
                {artifactPreview.data?.truncated && (
                  <div className="mb-2 rounded border border-amber-500/40 bg-amber-500/10 px-2.5 py-1 text-[11px] text-amber-200">
                    文件超过 512KB，当前显示前 512KB 预览；完整内容请点击「下载」或「新标签页直开」。
                  </div>
                )}
                {String(artifactPreview.path || '').toLowerCase().endsWith('.md') ? (
                  <MarkdownContent text={artifactPreview.data?.content || ''} />
                ) : (
                  <pre className="whitespace-pre-wrap break-words font-mono text-[11px] text-slate-200">
                    {artifactPreview.data?.content || ''}
                  </pre>
                )}
              </div>
            )}
          </div>
        </DrawerModal>
      )}
      {reportModalOpen && finalReportMsg && (
        <DrawerModal
          open={reportModalOpen}
          title={`📋 最终方案与结论性报告 · ${curRoom?.title || ''}`}
          onClose={() => setReportModalOpen(false)}
        >
          <div className="space-y-3 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-emerald-500/35 bg-emerald-500/10 px-3 py-2 text-[11px] text-emerald-200">
              <span>负责人：{finalReportMsg.sender_bot} · 消息 #{finalReportMsg.seq} · {fmtTime(finalReportMsg.created_at)}</span>
              {reportRoomId && curRoom?.room_id !== reportRoomId && (
                <ActionBtn size="xs" variant="warning" onClick={() => { setReportModalOpen(false); selectRoomClean(reportRoomId); }}>
                  进入汇报子群 ({reportRoomId})
                </ActionBtn>
              )}
            </div>
            <div ref={reportModalScrollRef} className="max-h-[72vh] overflow-y-auto rounded-lg border border-slate-800 bg-[#090d16] p-4 leading-relaxed text-slate-100">
              <ExecutiveReportView
                text={finalReportMsg.text}
                roomId={curRoom?.room_id || reportRoomId || ''}
                captain={finalReportMsg.sender_bot || curRoom?.captain || ''}
                formerCaptains={captainRoleInfo.former}
                solutionFile={matchedDetail?.project_context?.final_solution_path || finalReportMsg.dual?.human_visual?.solution_file || ''}
                artifactPaths={matchedDetail?.artifact_paths || finalReportMsg.dual?.human_visual?.artifact_paths || null}
                onOpenArtifact={openReportArtifact}
              />
            </div>
          </div>
        </DrawerModal>
      )}
    </div>
  );
});

export default GroupChatTab;

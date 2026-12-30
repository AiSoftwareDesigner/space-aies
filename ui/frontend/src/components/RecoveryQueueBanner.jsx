import React, { useState } from 'react';
import { Clock, Crosshair, Eye, EyeOff, StopCircle, Users, Zap } from 'lucide-react';
import { fmtSec } from '../api';
import { ActionBtn } from './UiPrimitives';
import RemoteDesktopViewer from './RemoteDesktopViewer';

const PHASE_LABELS = {
  starting: '启动中',
  waiting_human: '等待人工点击',
  resuming: '自动续接中',
  saving: '保存固化中',
  queued: '排队中',
};

function findHolderCardElement(jobId) {
  if (!jobId || typeof document === 'undefined') return null;
  return (
    document.getElementById(`pool-tool-job-${jobId}`) ||
    document.getElementById(`relogin-job-${jobId}`) ||
    document.getElementById(`seal-job-${jobId}`)
  );
}

export default function RecoveryQueueBanner({
  job,
  selfLabel = '',
  onPreempt,
  onCancel,
  preemptBusy = false,
  className = '',
}) {
  const [previewOpen, setPreviewOpen] = useState(false);

  const hq = job?.handoff_queue || null;
  const holder = hq?.holder || null;
  const queue = Array.isArray(hq?.queue) ? hq.queue : [];
  const x98Wins = Array.isArray(hq?.x98_windows) ? hq.x98_windows : [];
  const myEntry = queue.find((q) => q?.job_id && q.job_id === job?.job_id) || null;
  const myPos = hq?.my_position || myEntry?.position || null;
  const myWaitSec = Number(myEntry?.wait_sec || 0);
  const holderDomEl = holder?.job_id ? findHolderCardElement(holder.job_id) : null;
  const isAlreadyPreemptingMe = Boolean(holder?.preempting && holder?.preempt_by_job_id === job?.job_id);

  const holderName = holder
    ? [holder.pool, holder.account || holder.email || holder.job_id].filter(Boolean).join(' / ')
    : '';
  const holderEmailExtra =
    holder?.email && holder?.account && holder.email !== holder.account ? ` (${holder.email})` : '';
  const holderDisp = holder?.display || ':98';
  const activeCount = Number(hq?.active_count || (holder ? 1 : 0));
  const maxSlots = Number(hq?.max_slots || 1);
  const waitReason = String(hq?.wait_reason || '');
  const holderPhaseText = holder?.preempting
    ? `正在让出 ${holderDisp}...`
    : PHASE_LABELS[holder?.handoff_phase] || holder?.handoff_phase || '运行中';

  return (
    <div className={`rounded-xl border border-amber-500/45 bg-amber-950/20 p-3 text-xs text-amber-100 space-y-2.5 ${className}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 text-amber-200 font-medium">
          <Clock className="h-3.5 w-3.5 text-amber-400 animate-spin shrink-0" />
          <span>
            {selfLabel || job?.handoff_account || job?.account || job?.handoff_email || '当前任务'} 正在排队等待{waitReason === 'profile_busy' ? '同账号配置目录释放' : `空闲虚拟桌面（${activeCount}/${maxSlots}）`}
            {myPos ? `（第 ${myPos} / 共 ${Math.max(queue.length, myPos)} 位` : ''}
            {myWaitSec > 0 ? `${myPos ? ' · ' : '（'}已等 ${fmtSec(myWaitSec)}` : ''}
            {myPos || myWaitSec > 0 ? '）' : ''}
          </span>
          {myEntry?.is_priority && (
            <span className="rounded border border-cyan-400/50 bg-cyan-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-cyan-200">
              已插队提至队首
            </span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {typeof onPreempt === 'function' && job?.job_id && (
            <ActionBtn
              variant="primary"
              loading={preemptBusy}
              disabled={isAlreadyPreemptingMe}
              onClick={() => onPreempt(job.job_id, 'preempt')}
              title="将当前任务提至队首，并让前方占用者安全让出 :98 画面退回排队"
            >
              <Zap className="h-3 w-3" />
              {isAlreadyPreemptingMe ? '正在插队接管...' : '直接插队（立即接管）'}
            </ActionBtn>
          )}
          <ActionBtn
            variant="default"
            onClick={() => setPreviewOpen((v) => !v)}
            title="实时预览当前 :98 桌面画面，查看前方任务正在处理什么"
          >
            {previewOpen ? <EyeOff className="h-3 w-3" /> : <Eye className="h-3 w-3" />}
            {previewOpen ? '收起 {holderDisp} 画面' : '看一眼 {holderDisp} 画面'}
          </ActionBtn>
          {holderDomEl && (
            <ActionBtn
              variant="default"
              onClick={() => holderDomEl.scrollIntoView({ behavior: 'smooth', block: 'center' })}
              title="滚动定位到当前占用 :98 的任务卡片"
            >
              <Crosshair className="h-3 w-3" />
              定位前方任务
            </ActionBtn>
          )}
          {typeof onPreempt === 'function' && holder && holder.job_id !== job?.job_id && (
            <ActionBtn
              variant="warning"
              loading={preemptBusy}
              onClick={() => onPreempt(job.job_id, 'cancel_holder')}
              title="直接强制取消前方正在占用 {holderDisp} 的任务（不再退回排队）并立即接管"
            >
              <StopCircle className="h-3 w-3" />
              强制结束前方
            </ActionBtn>
          )}
          <ActionBtn variant="danger" onClick={onCancel}>
            取消排队
          </ActionBtn>
        </div>
      </div>

      <div className="rounded-lg border border-amber-500/30 bg-[#080d18]/90 px-3 py-2 space-y-1.5 text-[11px]">
        {holder ? (
          <>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="rounded border border-amber-400/40 bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-amber-200">
                  前方正在占用 {holderDisp}
                </span>
                <span className="rounded border border-slate-700 bg-slate-800/80 px-1.5 py-0.5 text-[10px] text-slate-300">
                  {holder.job_kind_label || '桌面接管'}
                </span>
                <span className="font-semibold text-slate-100">
                  {holderName}
                  {holderEmailExtra && <span className="font-normal text-slate-400">{holderEmailExtra}</span>}
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-2 text-[10px]">
                <span className={`rounded px-1.5 py-0.5 font-medium ${
                  holder.preempting
                    ? 'bg-cyan-500/20 text-cyan-200'
                    : holder.handoff_phase === 'saving'
                    ? 'bg-emerald-500/20 text-emerald-200'
                    : 'bg-amber-500/20 text-amber-200'
                }`}>
                  {holderPhaseText}
                </span>
                <span className="text-slate-400 tabular-nums">已占用 {fmtSec(holder.held_sec)}</span>
              </div>
            </div>
            {holder.reason && (
              <div className="text-slate-300 break-all">
                原因：{holder.reason}
              </div>
            )}
            {x98Wins.length > 0 && (
              <div className="text-slate-400 truncate" title={x98Wins.map((w) => w.title).filter(Boolean).join(' | ')}>
                桌面窗口：{x98Wins.map((w) => w.title).filter(Boolean).join(' | ')}
              </div>
            )}
          </>
        ) : (
          <div className="flex flex-wrap items-center justify-between gap-2 text-slate-300">
            <span>
              {x98Wins.length > 0
                ? `当前 :98 存在未托管桌面窗口：${x98Wins.map((w) => w.title).filter(Boolean).join(' | ')}`
                : (job?.handoff_reason || '前方任务正在释放 :98 桌面，即将自动轮到本任务...')}
            </span>
          </div>
        )}

        {queue.length > 1 && (
          <div className="flex flex-wrap items-center gap-1.5 border-t border-slate-800/90 pt-1.5 text-[10px] text-slate-300">
            <span className="inline-flex items-center gap-1 text-slate-400">
              <Users className="h-3 w-3" /> 排队队列 ({queue.length})：
            </span>
            {queue.map((q) => {
              const isMe = q.job_id === job?.job_id;
              const qLabel = q.account || q.email || q.job_id;
              return (
                <span
                  key={q.ticket_id || q.job_id}
                  className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 tabular-nums ${
                    isMe
                      ? 'border-cyan-400/50 bg-cyan-500/15 text-cyan-200 font-semibold'
                      : 'border-slate-700/80 bg-slate-900/80 text-slate-300'
                  }`}
                >
                  #{q.position} {qLabel}
                  {q.wait_sec > 0 && <span className="text-slate-400">({fmtSec(q.wait_sec)})</span>}
                  {isMe && <span className="text-cyan-300">· 我</span>}
                </span>
              );
            })}
          </div>
        )}
      </div>

      {previewOpen && (
        <div className="space-y-1.5 rounded-xl border border-slate-700/80 bg-[#060911] p-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-300">
            <span>
              当前预览为 :98 实时画面（占用者：{holderName || '桌面窗口'}）。点击上方「直接插队」即可切换为本任务。
            </span>
          </div>
          <RemoteDesktopViewer target="recovery" onClose={() => setPreviewOpen(false)} />
        </div>
      )}
    </div>
  );
}

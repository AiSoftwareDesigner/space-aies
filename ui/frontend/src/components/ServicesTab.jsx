import React, { useState } from 'react';
import { FileText, Play, RotateCw, Square } from 'lucide-react';
import { apiFetch } from '../api';
import { ActionBtn, DrawerModal, StatusBadge } from './UiPrimitives';

const GROUPS = [
  { id: 'all', label: '全部单元' },
  { id: 'bots', label: 'Slack Bots' },
  { id: 'gateways', label: '网关与网桥' },
  { id: 'orchestration', label: '进度与并发分发' },
  { id: 'selfheal', label: '定时与自愈' },
];

export default function ServicesTab({ services, onRefresh, notify }) {
  const [group, setGroup] = useState('all');
  const [busyUnit, setBusyUnit] = useState('');
  const [logModal, setLogModal] = useState({ open: false, unit: '', lines: [], loading: false });

  const filtered = (services || []).filter((s) => group === 'all' || s.group === group);

  async function doAction(unit, action) {
    setBusyUnit(`${unit}:${action}`);
    try {
      const res = await apiFetch(`/api/services/${encodeURIComponent(unit)}/action`, {
        method: 'POST',
        body: JSON.stringify({ action }),
      });
      notify(`${unit} 执行 ${action} ${res.ok ? '成功' : '失败'}${res.output ? `: ${res.output}` : ''}`, res.ok ? 'success' : 'error');
      await onRefresh();
    } catch (e) {
      notify(`操作失败: ${e.message}`, 'error');
    } finally {
      setBusyUnit('');
    }
  }

  async function openLogs(unit) {
    setLogModal({ open: true, unit, lines: [], loading: true });
    try {
      const res = await apiFetch(`/api/services/${encodeURIComponent(unit)}/logs?lines=150`);
      setLogModal({ open: true, unit, lines: res.lines || [], loading: false });
    } catch (e) {
      notify(`读取日志失败: ${e.message}`, 'error');
      setLogModal({ open: false, unit: '', lines: [], loading: false });
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap gap-1.5">
          {GROUPS.map((g) => (
            <button
              key={g.id}
              onClick={() => setGroup(g.id)}
              className={`rounded-lg border px-3 py-1.5 text-xs font-medium transition ${
                group === g.id
                  ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-200'
                  : 'border-slate-800 bg-[#0e1422] text-slate-400 hover:text-slate-200'
              }`}
            >
              {g.label}
            </button>
          ))}
        </div>
        <p className="text-xs text-slate-400 tabular-nums">共 {filtered.length} 个 systemd 用户服务 / 定时器</p>
      </div>

      <div className="overflow-hidden rounded-xl border border-slate-800 bg-[#0e1422]">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 bg-[#0b101b] text-slate-400">
              <tr>
                <th className="px-4 py-3 font-medium">服务 / Unit</th>
                <th className="px-4 py-3 font-medium">状态</th>
                <th className="px-4 py-3 font-medium">PID</th>
                <th className="px-4 py-3 font-medium">内存</th>
                <th className="px-4 py-3 font-medium">自启</th>
                <th className="px-4 py-3 font-medium">Slack UID</th>
                <th className="px-4 py-3 text-right font-medium">控制与日志</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {filtered.map((s) => {
                const isSelf = s.unit === 'aigroupchat-ui.service';
                return (
                  <tr key={s.unit} className="hover:bg-slate-800/30">
                    <td className="px-4 py-3">
                      <div className="font-medium text-slate-100">{s.label}</div>
                      <div className="font-mono text-[11px] text-slate-500">{s.unit}</div>
                    </td>
                    <td className="px-4 py-3">
                      <StatusBadge status={s.active_state} label={`${s.active_state}/${s.sub_state}`} />
                    </td>
                    <td className="px-4 py-3 font-mono text-slate-300 tabular-nums">{s.pid || '-'}</td>
                    <td className="px-4 py-3 text-slate-300 tabular-nums">{s.memory_mb ? `${s.memory_mb} MB` : '-'}</td>
                    <td className="px-4 py-3 text-slate-400">{s.unit_file_state || '-'}</td>
                    <td className="px-4 py-3 font-mono text-[11px] text-slate-400">{s.bot_id || '-'}</td>
                    <td className="px-4 py-3">
                      <div className="flex justify-end gap-1.5">
                        {!s.active && (
                          <ActionBtn
                            variant="success"
                            loading={busyUnit === `${s.unit}:start`}
                            onClick={() => doAction(s.unit, 'start')}
                          >
                            <Play className="h-3 w-3" /> 启动
                          </ActionBtn>
                        )}
                        <ActionBtn
                          variant="primary"
                          loading={busyUnit === `${s.unit}:restart`}
                          onClick={() => doAction(s.unit, 'restart')}
                        >
                          <RotateCw className="h-3 w-3" /> 重启
                        </ActionBtn>
                        {s.active && !isSelf && (
                          <ActionBtn
                            variant="danger"
                            loading={busyUnit === `${s.unit}:stop`}
                            onClick={() => doAction(s.unit, 'stop')}
                          >
                            <Square className="h-3 w-3" /> 停止
                          </ActionBtn>
                        )}
                        <ActionBtn onClick={() => openLogs(s.unit)}>
                          <FileText className="h-3 w-3" /> 日志
                        </ActionBtn>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      <DrawerModal
        open={logModal.open}
        title={`journalctl 日志 · ${logModal.unit}`}
        subtitle={`最近 ${logModal.lines.length} 行`}
        onClose={() => setLogModal({ open: false, unit: '', lines: [], loading: false })}
      >
        {logModal.loading ? (
          <p className="text-xs text-slate-400">正在读取日志...</p>
        ) : (
          <pre className="whitespace-pre-wrap break-all rounded-lg border border-slate-800 bg-[#070a12] p-3 font-mono text-[11px] leading-relaxed text-slate-300">
            {logModal.lines.length ? logModal.lines.join('\n') : '暂无日志输出'}
          </pre>
        )}
      </DrawerModal>
    </div>
  );
}

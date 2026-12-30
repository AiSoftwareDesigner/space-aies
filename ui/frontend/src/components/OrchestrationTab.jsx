import React, { useEffect, useState } from 'react';
import { BookOpen, Crown, FileText, RefreshCw, Search, ShieldAlert, Trash2, Users } from 'lucide-react';
import { apiFetch, fmtSec, fmtTs } from '../api';
import { ActionBtn, DrawerModal, StatusBadge } from './UiPrimitives';

const CAPTAIN_BOTS = ['antigravity', 'cursor', 'claude', 'chatgpt', 'geminiweb', 'chatgptweb', 'deepseekweb', 'googleweb', 'workbuddy'];

export default function OrchestrationTab({ notify }) {
  const [data, setData] = useState(null);
  const [query, setQuery] = useState('');
  const [subTab, setSubTab] = useState('threads');
  const [cleaning, setCleaning] = useState(false);
  const [ledgerDrawer, setLedgerDrawer] = useState({ open: false, title: '', kind: '', threadTs: '', content: '', loading: false });
  const [focusText, setFocusText] = useState('');
  const [selectedCaptainBot, setSelectedCaptainBot] = useState({});
  const [selectedRoomCaptain, setSelectedRoomCaptain] = useState({});
  const [wakeOnSwitch, setWakeOnSwitch] = useState(true);
  const [roleBusy, setRoleBusy] = useState(false);

  async function load(q = query) {
    try {
      const res = await apiFetch(`/api/orchestration?q=${encodeURIComponent(q)}`);
      setData(res);
    } catch (e) {
      notify(`加载协作数据失败: ${e.message}`, 'error');
    }
  }

  useEffect(() => {
    load('');
  }, []);

  async function cleanLocks() {
    setCleaning(true);
    try {
      const res = await apiFetch('/api/concurrency/cleanup', { method: 'POST', body: JSON.stringify({ include_zombies: true }) });
      notify(`已清理陈旧锁 ${res.removed_stale} 个、僵尸锁 ${res.removed_zombie} 个`, 'success');
      load();
    } catch (e) {
      notify(`清理锁失败: ${e.message}`, 'error');
    } finally {
      setCleaning(false);
    }
  }

  async function setCaptain(ts, bot, action = 'set') {
    try {
      const res = await apiFetch('/api/captains', {
        method: 'POST',
        body: JSON.stringify({ thread_ts: ts, bot, action, wake: wakeOnSwitch, reason: 'orchestration_tab' }),
      });
      if (action === 'clear') {
        notify(`已清除线程 ${ts} 指定队长（回退默认）`, 'success');
      } else if (action === 'set_default') {
        notify(`已将全局默认队长设为 ${bot}（已同步 rules/CAPTAIN 与 DEFAULT_CAPTAIN）`, 'success');
      } else if (action === 'set_vice') {
        notify(`已将法定副队长设为 ${bot}（已同步 VICE_CAPTAIN）`, 'success');
      } else {
        notify(`已将线程 ${ts} 队长设为 ${bot}${wakeOnSwitch ? '（已同步团队锁/进度交接/心跳并触发唤醒）' : ''}`, 'success');
      }
      load();
      return res;
    } catch (e) {
      notify(`切换队长失败: ${e.message}`, 'error');
    }
  }

  async function setGlobalRole(action, bot) {
    if (!bot) return;
    setRoleBusy(true);
    try {
      await setCaptain('', bot, action);
    } finally {
      setRoleBusy(false);
    }
  }

  async function setRoomCaptain(roomId, bot) {
    if (!roomId || !bot) return;
    try {
      const res = await apiFetch(`/api/group-chat/rooms/${encodeURIComponent(roomId)}/captain`, {
        method: 'POST',
        body: JSON.stringify({ captain: bot, wake: wakeOnSwitch, interrupt_running: true, reason: 'orchestration_tab' }),
      });
      notify(`群聊 ${roomId} 队长已切换为 ${res?.new_captain || bot}`, 'success');
      load();
    } catch (e) {
      notify(`切换群聊队长失败: ${e.message}`, 'error');
    }
  }

  async function setDebateMode(ts, enabled, level) {
    try {
      await apiFetch('/api/debates/mode', { method: 'POST', body: JSON.stringify({ thread_ts: ts, enabled, level }) });
      notify(`线程 ${ts} 辩论模式: ${enabled ? '开启' : '关闭'} (${level})`, 'success');
      load();
    } catch (e) {
      notify(`切换辩论开关失败: ${e.message}`, 'error');
    }
  }

  async function openLedger(kind, filename, threadTs) {
    setLedgerDrawer({ open: true, title: filename, kind, threadTs, content: '', loading: true });
    setFocusText('');
    try {
      const res = await apiFetch(`/api/ledgers/${kind}/${encodeURIComponent(filename)}`);
      setLedgerDrawer({ open: true, title: filename, kind, threadTs, content: res.content || '', loading: false });
    } catch (e) {
      notify(`读取账本失败: ${e.message}`, 'error');
      setLedgerDrawer({ open: false, title: '', kind: '', threadTs: '', content: '', loading: false });
    }
  }

  async function runDebateCmd(action) {
    if (!ledgerDrawer.threadTs) return;
    try {
      const payload = { action };
      if (action === 'focus') payload.text = focusText;
      const res = await apiFetch(`/api/debates/${encodeURIComponent(ledgerDrawer.threadTs)}/action`, {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      notify(res.output || `${action} 执行成功`, res.ok ? 'success' : 'warning');
      openLedger(ledgerDrawer.kind, ledgerDrawer.title, ledgerDrawer.threadTs);
      load();
    } catch (e) {
      notify(`辩论指令失败: ${e.message}`, 'error');
    }
  }

  if (!data) return <div className="p-8 text-center text-xs text-slate-400">正在加载并发、队长与协作台账...</div>;

  const busy = data.concurrency?.busy || {};
  const side = data.concurrency?.side || {};
  const repairman = data.repairman || {};
  const aliveList = repairman.alive || [];
  const jobsList = Object.entries(repairman.jobs || {}).slice(-8).reverse();
  const botOptions = (Array.isArray(data.available_bots) && data.available_bots.length) ? data.available_bots : CAPTAIN_BOTS;
  const groupRooms = Array.isArray(data.group_rooms) ? data.group_rooms : [];

  return (
    <div className="space-y-5">
      {/* Concurrency & Repairman Summary */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4">
          <div className="flex items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold text-slate-100">64 串 / 16 旁路并发槽位与锁状态</h3>
              <p className="mt-0.5 text-xs text-slate-400 tabular-nums">
                主路活跃 {busy.active?.length || 0}/64 · 旁路活跃 {side.active?.length || 0}/16 · 僵尸锁{' '}
                {(busy.zombie?.length || 0) + (side.zombie?.length || 0)} · 陈旧 .stale {(busy.stale_count || 0) + (side.stale_count || 0)}
              </p>
            </div>
            <ActionBtn variant="warning" loading={cleaning} onClick={cleanLocks}>
              <Trash2 className="h-3.5 w-3.5" /> 清理死锁/陈旧文件
            </ActionBtn>
          </div>
          <div className="mt-3 max-h-44 space-y-1.5 overflow-auto text-xs">
            {[...(busy.active || []), ...(side.active || []), ...(busy.zombie || []), ...(side.zombie || [])].slice(0, 20).map((item) => (
              <div key={item.file} className="flex items-center justify-between rounded-md border border-slate-800/80 bg-[#090d16] px-2.5 py-1.5">
                <div className="min-w-0 truncate">
                  <span className="mr-1.5 rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">{item.kind}</span>
                  <span className="font-mono text-[11px] text-slate-200">{item.thread_ts || item.file}</span>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <span className="text-[11px] text-slate-400 tabular-nums">PID {item.pid || '-'} · {fmtSec(item.age_sec)}</span>
                  <StatusBadge status={item.zombie ? 'offline' : 'working'} label={item.zombie ? '僵尸锁' : '运行中'} />
                </div>
              </div>
            ))}
            {(busy.active?.length || 0) + (side.active?.length || 0) + (busy.zombie?.length || 0) + (side.zombie?.length || 0) === 0 && (
              <p className="py-4 text-center text-xs text-slate-500">当前无运行中并发锁</p>
            )}
          </div>
        </div>

        {/* Repairman Alive Roster */}
        <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold text-slate-100">
                Repairman 在线花名册与全局队长配置
              </h3>
              <p className="mt-0.5 text-xs text-slate-400">
                默认队长: <span className="text-cyan-300">{data.default_captain}</span> · 副队长:{' '}
                <span className="text-slate-200">{data.vice_captain || '-'}</span> · 执勤维修工:{' '}
                <span className="text-emerald-300">{repairman.repairman || '-'}</span>
              </p>
            </div>
            <ActionBtn onClick={() => load()}><RefreshCw className="h-3.5 w-3.5" /></ActionBtn>
          </div>
          <div className="mt-2.5 flex flex-wrap items-center gap-2 rounded-lg border border-slate-800/80 bg-[#090d16] px-2.5 py-2 text-[11px]">
            <label className="flex items-center gap-1.5 text-slate-300">
              <span>全局默认队长:</span>
              <select
                disabled={roleBusy}
                value={data.default_captain || 'antigravity'}
                onChange={(e) => setGlobalRole('set_default', e.target.value)}
                className="rounded border border-slate-700 bg-[#0e1422] px-1.5 py-1 text-[11px] text-cyan-200"
              >
                {botOptions.map((b) => <option key={b} value={b}>{b}</option>)}
              </select>
            </label>
            <label className="flex items-center gap-1.5 text-slate-300">
              <span>法定副队长:</span>
              <select
                disabled={roleBusy}
                value={data.vice_captain || 'cursor'}
                onChange={(e) => setGlobalRole('set_vice', e.target.value)}
                className="rounded border border-slate-700 bg-[#0e1422] px-1.5 py-1 text-[11px] text-slate-200"
              >
                {botOptions.map((b) => <option key={b} value={b}>{b}</option>)}
              </select>
            </label>
            <label className="ml-auto flex cursor-pointer items-center gap-1.5 text-slate-300">
              <input
                type="checkbox"
                checked={wakeOnSwitch}
                onChange={(e) => setWakeOnSwitch(e.target.checked)}
                className="accent-cyan-500"
              />
              <span>换队长自动唤醒续跑</span>
            </label>
          </div>
          <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
            {aliveList.map((r) => (
              <div key={r.name} className="rounded-lg border border-slate-800 bg-[#090d16] p-2 text-xs">
                <div className="flex items-center justify-between gap-1">
                  <span className="truncate font-medium text-slate-200">{r.name}</span>
                  <StatusBadge status={r.alive ? 'active' : 'offline'} label={r.alive ? '存活' : '离线'} />
                </div>
                <div className="mt-1 text-[10px] text-slate-500">
                  unit:{r.unit_ok ? '✓' : '✗'} sock:{r.socket_ok ? '✓' : '✗'} auth:{r.auth_ok ? '✓' : '✗'}
                </div>
              </div>
            ))}
          </div>
          {jobsList.length > 0 && (
            <div className="mt-2.5 text-[11px] text-slate-400">
              最近自愈记录: {jobsList.slice(0, 2).map(([k, v]) => `${v.dead}(${v.status})`).join(' · ')}
            </div>
          )}
        </div>
      </div>

      {/* Sub-tabs */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap gap-1.5">
          {[
            ['threads', `线程队长 & 辩论开关 (${data.threads_total})`, Crown],
            ['rooms', `Web 群聊房间队长 (${groupRooms.length})`, Users],
            ['debates', `DEBATE 辩论台账 (${data.debates_total})`, ShieldAlert],
            ['collabs', `COLLAB 分工台账 (${data.collabs_total})`, Users],
            ['memories', `THREAD 线程记忆 (${data.memories_total})`, BookOpen],
          ].map(([id, lbl, Icon]) => (
            <button
              key={id}
              onClick={() => setSubTab(id)}
              className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium transition ${
                subTab === id
                  ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-200'
                  : 'border-slate-800 bg-[#0e1422] text-slate-400 hover:text-slate-200'
              }`}
            >
              <Icon className="h-3.5 w-3.5" /> {lbl}
            </button>
          ))}
        </div>

        {subTab === 'threads' && (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              load(query);
            }}
            className="flex gap-1.5"
          >
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
              <input
                type="text"
                placeholder="搜 thread_ts / 名称 / 队长..."
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                className="w-56 rounded-lg border border-slate-700 bg-[#0e1422] py-1.5 pl-8 pr-3 text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
              />
            </div>
            <ActionBtn type="submit" onClick={() => load(query)}>筛选</ActionBtn>
          </form>
        )}
      </div>

      {/* Sub-tab 1: Thread Captain & Debate Switch */}
      {subTab === 'threads' && (
        <div className="overflow-hidden rounded-xl border border-slate-800 bg-[#0e1422]">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 bg-[#0b101b] text-slate-400">
                <tr>
                  <th className="px-4 py-2.5 font-medium">线程 Thread TS / 名称</th>
                  <th className="px-4 py-2.5 font-medium">当前队长</th>
                  <th className="px-4 py-2.5 font-medium">辩论机制</th>
                  <th className="px-4 py-2.5 text-right font-medium">快速操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60">
                {(data.threads || []).map((t) => {
                  const selBot = selectedCaptainBot[t.thread_ts] || t.captain || 'antigravity';
                  return (
                    <tr key={t.thread_ts} className="hover:bg-slate-800/30">
                      <td className="px-4 py-2.5">
                        <div className="font-medium text-slate-100">{t.name || `Thread ${t.thread_ts}`}</div>
                        <div className="font-mono text-[11px] text-slate-500">{t.thread_ts} · {t.captain_at || '-'}</div>
                      </td>
                      <td className="px-4 py-2.5">
                        <span className="rounded-md border border-cyan-500/30 bg-cyan-500/10 px-2 py-0.5 text-[11px] text-cyan-200">
                          {t.captain}
                        </span>
                      </td>
                      <td className="px-4 py-2.5">
                        <StatusBadge
                          status={t.debate_enabled ? 'working' : 'disabled'}
                          label={t.debate_enabled ? `ON (${t.debate_level})` : `OFF (${t.debate_level})`}
                        />
                      </td>
                      <td className="px-4 py-2.5">
                        <div className="flex flex-wrap items-center justify-end gap-1.5">
                          <select
                            value={selBot}
                            onChange={(e) => setSelectedCaptainBot({ ...selectedCaptainBot, [t.thread_ts]: e.target.value })}
                            className="rounded border border-slate-700 bg-[#090d16] px-1.5 py-1 text-[11px] text-slate-200"
                          >
                            {botOptions.map((b) => <option key={b} value={b}>{b}</option>)}
                          </select>
                          <ActionBtn variant="primary" onClick={() => setCaptain(t.thread_ts, selBot, 'set')}>设队长</ActionBtn>
                          <ActionBtn onClick={() => setCaptain(t.thread_ts, '', 'clear')}>清指定</ActionBtn>
                          <ActionBtn
                            variant={t.debate_enabled ? 'warning' : 'success'}
                            onClick={() => setDebateMode(t.thread_ts, !t.debate_enabled, t.debate_level || 'mid')}
                          >
                            {t.debate_enabled ? '关辩论' : '开辩论'}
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
      )}

      {subTab === 'rooms' && (
        <div className="overflow-hidden rounded-xl border border-slate-800 bg-[#0e1422]">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 bg-[#0b101b] text-slate-400">
                <tr>
                  <th className="px-4 py-2.5 font-medium">房间名称 / ID</th>
                  <th className="px-4 py-2.5 font-medium">当前队长 / 副队长</th>
                  <th className="px-4 py-2.5 font-medium">模式与阶段</th>
                  <th className="px-4 py-2.5 text-right font-medium">切换队长</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60">
                {groupRooms.length === 0 ? (
                  <tr>
                    <td colSpan={4} className="px-4 py-6 text-center text-slate-500">暂无 Web 树形群聊房间</td>
                  </tr>
                ) : (
                  groupRooms.map((rm) => {
                    const selBot = selectedRoomCaptain[rm.room_id] || rm.captain || 'antigravity';
                    return (
                      <tr key={rm.room_id} className="hover:bg-slate-800/30">
                        <td className="px-4 py-2.5">
                          <div className="font-medium text-slate-100">{rm.title}</div>
                          <div className="font-mono text-[11px] text-slate-500">{rm.room_id} · {rm.project_id}/{rm.slot_name}</div>
                        </td>
                        <td className="px-4 py-2.5">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="rounded-md border border-cyan-500/30 bg-cyan-500/10 px-2 py-0.5 font-mono text-[11px] text-cyan-200">
                              👑 {rm.captain}
                            </span>
                            {rm.vice_captain && (
                              <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                                🛡 {rm.vice_captain}
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="px-4 py-2.5 font-mono text-[11px] text-slate-300">
                          {rm.mode} · {rm.phase || rm.status}
                        </td>
                        <td className="px-4 py-2.5">
                          <div className="flex flex-wrap items-center justify-end gap-1.5">
                            <select
                              value={selBot}
                              onChange={(e) => setSelectedRoomCaptain({ ...selectedRoomCaptain, [rm.room_id]: e.target.value })}
                              className="rounded border border-slate-700 bg-[#090d16] px-1.5 py-1 text-[11px] text-slate-200"
                            >
                              {botOptions.map((b) => <option key={b} value={b}>{b}</option>)}
                            </select>
                            <ActionBtn variant="primary" onClick={() => setRoomCaptain(rm.room_id, selBot)}>切换队长</ActionBtn>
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
      )}

      {/* Sub-tabs 2/3/4: Ledgers */}
      {subTab !== 'threads' && subTab !== 'rooms' && (
        <div className="overflow-hidden rounded-xl border border-slate-800 bg-[#0e1422]">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 bg-[#0b101b] text-slate-400">
                <tr>
                  <th className="px-4 py-2.5 font-medium">台账文件 / 线程名</th>
                  {subTab === 'debates' && <th className="px-4 py-2.5 font-medium">审议状态</th>}
                  <th className="px-4 py-2.5 font-medium">大小</th>
                  <th className="px-4 py-2.5 font-medium">更新时间</th>
                  <th className="px-4 py-2.5 text-right font-medium">查看</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60">
                {(subTab === 'debates' ? data.debates : subTab === 'collabs' ? data.collabs : data.memories || []).map((row) => {
                  const kind = subTab === 'debates' ? 'debate' : subTab === 'collabs' ? 'collab' : 'memory';
                  return (
                    <tr key={row.filename} className="hover:bg-slate-800/30">
                      <td className="px-4 py-2.5">
                        <div className="font-medium text-slate-100">{row.name || row.thread_ts}</div>
                        <div className="font-mono text-[11px] text-slate-500">{row.filename}</div>
                      </td>
                      {subTab === 'debates' && (
                        <td className="px-4 py-2.5 text-[11px] text-slate-300 tabular-nums">
                          参与 {row.participants?.length || 0} · 签字 {row.signatures_count || 0} · 问题 {row.issues_open}/{row.issues_total}
                        </td>
                      )}
                      <td className="px-4 py-2.5 tabular-nums text-slate-400">{row.size_kb} KB</td>
                      <td className="px-4 py-2.5 tabular-nums text-slate-400">{fmtTs(row.mtime)}</td>
                      <td className="px-4 py-2.5 text-right">
                        <ActionBtn onClick={() => openLedger(kind, row.filename, row.thread_ts)}>
                          <FileText className="h-3 w-3" /> 打开阅读
                        </ActionBtn>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      <DrawerModal
        open={ledgerDrawer.open}
        title={ledgerDrawer.title}
        subtitle={ledgerDrawer.threadTs ? `Thread: ${ledgerDrawer.threadTs}` : ''}
        onClose={() => setLedgerDrawer({ open: false, title: '', kind: '', threadTs: '', content: '', loading: false })}
      >
        {ledgerDrawer.kind === 'debate' && ledgerDrawer.threadTs && (
          <div className="mb-4 flex flex-wrap items-center gap-2 rounded-lg border border-slate-800 bg-[#090d16] p-3">
            <input
              type="text"
              placeholder="设定核心主矛盾 (debate.py focus)..."
              value={focusText}
              onChange={(e) => setFocusText(e.target.value)}
              className="min-w-52 flex-1 rounded border border-slate-700 bg-[#0b101b] px-2.5 py-1 text-xs text-slate-100"
            />
            <ActionBtn variant="primary" onClick={() => runDebateCmd('focus')}>锁定主矛盾</ActionBtn>
            <ActionBtn onClick={() => runDebateCmd('status')}>查辩论状态</ActionBtn>
            <ActionBtn onClick={() => runDebateCmd('signatures')}>核验签字</ActionBtn>
          </div>
        )}
        {ledgerDrawer.loading ? (
          <p className="text-xs text-slate-400">加载台账内容...</p>
        ) : (
          <pre className="whitespace-pre-wrap break-words rounded-lg border border-slate-800 bg-[#070a12] p-4 font-mono text-xs leading-relaxed text-slate-200">
            {ledgerDrawer.content || '内容为空'}
          </pre>
        )}
      </DrawerModal>
    </div>
  );
}

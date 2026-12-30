import React, { useEffect, useState } from 'react';
import { CheckCircle2, Cpu, Download, Loader2, Plug, Server, Trash2, XCircle } from 'lucide-react';
import { apiFetch } from '../api';
import { ActionBtn, StatusBadge } from './UiPrimitives';
import DshMarketplace from './DshMarketplace';
import HostCompanionConsole from './HostCompanionConsole';

const STEPS = [
  { n: 1, label: '写入配置', hint: '追加到 mcp_servers.json' },
  { n: 2, label: '重启底座', hint: 'systemctl --user restart openab-dsh-tools' },
  { n: 3, label: '等待 /health', hint: '轮询工具底座恢复' },
  { n: 4, label: '校验完成', hint: '确认新 server 出现在 health' },
];

export default function DshBasePanel({ notify, onRefresh }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [form, setForm] = useState({ serverName: '', command: '', args: '', env: '' });
  const [installing, setInstalling] = useState(false);
  const [installResult, setInstallResult] = useState(null);
  const [plan, setPlan] = useState(null);
  const [removing, setRemoving] = useState('');
  const [expanded, setExpanded] = useState('');

  async function load() {
    setLoading(true);
    try {
      const d = await apiFetch('/api/dsh');
      setData(d);
    } catch (e) {
      notify(`读取 DSH 状态失败: ${e.message}`, 'error');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { load(); }, []);

  function parseBody() {
    const body = {
      serverName: (form.serverName || '').trim(),
      command: (form.command || '').trim(),
      args: (form.args || '').trim(),
      env: {},
    };
    if (!body.serverName || !body.command) {
      notify('请填写 serverName 和 command', 'error');
      return null;
    }
    if (form.env.trim()) {
      try {
        body.env = JSON.parse(form.env);
      } catch {
        notify('环境变量必须是合法 JSON 对象', 'error');
        return null;
      }
    }
    return body;
  }

  async function doInstall(e) {
    e.preventDefault();
    const body = parseBody();
    if (!body) return;
    setInstalling(true);
    setInstallResult(null);
    try {
      const res = await apiFetch('/api/dsh/mcp/install', { method: 'POST', body: JSON.stringify(body) });
      setInstallResult(res);
      if (res?.verified) {
        notify(`已安装并校验通过: ${res.installed}（中断 ${res.downtime_sec}s）`, 'success');
        setForm({ serverName: '', command: '', args: '', env: '' });
      } else {
        notify(`安装已写入但校验未通过: ${JSON.stringify(res).slice(0, 160)}`, 'warning');
      }
      await load();
      onRefresh?.();
    } catch (err) {
      notify(`在线安装失败: ${err.message}`, 'error');
    } finally {
      setInstalling(false);
    }
  }

  async function doPreview() {
    const body = parseBody();
    if (!body) return;
    try {
      const p = await apiFetch('/api/dsh/mcp/plan', { method: 'POST', body: JSON.stringify(body) });
      setPlan(p);
    } catch (err) {
      notify(`预览失败: ${err.message}`, 'error');
    }
  }

  async function doRemove(name) {
    setRemoving(name);
    try {
      const res = await apiFetch(`/api/dsh/mcp/${encodeURIComponent(name)}`, { method: 'DELETE' });
      notify(res?.ok ? `已卸载 ${name}` : `卸载 ${name} 未完全校验通过`, res?.ok ? 'success' : 'warning');
      await load();
      onRefresh?.();
    } catch (err) {
      notify(`卸载失败: ${err.message}`, 'error');
    } finally {
      setRemoving('');
    }
  }

  const tools = data?.tools || {};
  const gateway = data?.gateway || {};
  const servers = data?.mcp_servers || [];
  const installedName = installResult?.installed;

  return (
    <div className="space-y-4">
      {/* 底座概览 */}
      <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4">
        <div className="flex items-center justify-between">
          <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-100"><Cpu className="h-4 w-4 text-cyan-400" /> DSH 工具底座（在线安装 MCP · 方案 A）</h3>
          <div className="flex items-center gap-2">
            <StatusBadge status={tools.online ? 'active' : 'offline'} label={tools.online ? ':8792 ONLINE' : ':8792 DOWN'} />
            <ActionBtn onClick={load} loading={loading}><span className="flex items-center gap-1"><Download className="h-3 w-3" />刷新</span></ActionBtn>
          </div>
        </div>
        <div className="mt-3 grid grid-cols-2 gap-2 text-[11px] md:grid-cols-6">
          {[
            ['服务', tools.service || '-'],
            ['dsh 版本', tools.dsh_pkg || '-'],
            ['Node', tools.node || '-'],
            ['工具总数', tools.tools_count ?? '-'],
            ['内置工具', tools.builtin_count ?? '-'],
            ['Gateway :8791', gateway.online ? 'ONLINE' : 'DOWN'],
          ].map(([k, v]) => (
            <div key={k} className="rounded-lg border border-slate-800 bg-[#090d16] px-2.5 py-2">
              <div className="text-slate-500">{k}</div>
              <div className="mt-0.5 truncate font-semibold text-slate-100">{v}</div>
            </div>
          ))}
        </div>
        <p className="mt-2 text-[11px] leading-relaxed text-slate-500">
          内置工具写在 <span className="font-mono text-slate-400">server.mjs</span>；自定义 MCP 追加到{' '}
          <span className="font-mono text-slate-400">{data?.config_path || 'dsh-tools-daemon/mcp_servers.json'}</span>。
          在线安装会自动重启 <span className="font-mono text-slate-400">{data?.restart_unit || 'openab-dsh-tools'}</span>，工具底座会中断约 2–6 秒。
        </p>
      </div>

      {/* 浏览器 ↔ 本机 4 重穿透通道：Chrome 扩展 · Native Messaging · Companion :8046 · DSH :8791 */}
      <HostCompanionConsole notify={notify} />

      {/* 插件市场：官方 Registry + 社区发现，一键安装 */}
      <DshMarketplace notify={notify} onInstalled={onRefresh} />

      {/* MCP server 表 */}
      <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4">
        <h4 className="flex items-center gap-2 text-xs font-semibold text-slate-200"><Plug className="h-3.5 w-3.5 text-violet-400" /> 已挂载 MCP server（{servers.length}）</h4>
        <div className="mt-2 overflow-x-auto">
          <table className="w-full min-w-[640px] text-left text-[11px]">
            <thead>
              <tr className="border-b border-slate-800 text-slate-500">
                <th className="px-2 py-2 font-medium">Server</th>
                <th className="px-2 py-2 font-medium">来源</th>
                <th className="px-2 py-2 font-medium">工具数</th>
                <th className="px-2 py-2 font-medium">状态</th>
                <th className="px-2 py-2 font-medium">工具（前若干）</th>
                <th className="px-2 py-2 font-medium">操作</th>
              </tr>
            </thead>
            <tbody>
              {servers.map((s) => (
                <React.Fragment key={s.server}>
                  <tr className="border-b border-slate-800/60">
                    <td className="px-2 py-2 font-mono text-cyan-300">{s.server}</td>
                    <td className="px-2 py-2 text-slate-300">{s.source === 'custom' ? '自定义' : '内置'}</td>
                    <td className="px-2 py-2 tabular-nums text-slate-200">{s.tool_count}</td>
                    <td className="px-2 py-2"><StatusBadge status={s.online ? 'active' : 'offline'} label={s.online ? 'ONLINE' : 'DOWN'} /></td>
                    <td className="px-2 py-2 text-slate-400">{(s.tools || []).slice(0, 6).join(', ')}{s.tool_count > 6 ? ' …' : ''}</td>
                    <td className="px-2 py-2">
                      <div className="flex items-center gap-1.5">
                        <ActionBtn onClick={() => setExpanded(expanded === s.server ? '' : s.server)}>{expanded === s.server ? '收起' : '详情'}</ActionBtn>
                        {s.source === 'custom' && (
                          <ActionBtn variant="danger" loading={removing === s.server} onClick={() => doRemove(s.server)}><Trash2 className="h-3 w-3" />卸载</ActionBtn>
                        )}
                      </div>
                    </td>
                  </tr>
                  {expanded === s.server && (
                    <tr className="border-b border-slate-800/60 bg-[#090d16]">
                      <td colSpan={6} className="px-3 py-2 text-[11px] leading-relaxed text-slate-400">
                        <div>全部工具：{(s.tools || []).join(', ') || '（无）'}</div>
                        {s.config && <div className="mt-1 font-mono text-[10px] text-slate-500">配置：{JSON.stringify(s.config)}</div>}
                      </td>
                    </tr>
                  )}
                </React.Fragment>
              ))}
              {servers.length === 0 && <tr><td colSpan={6} className="px-2 py-6 text-center text-slate-500">暂无 MCP server</td></tr>}
            </tbody>
          </table>
        </div>
      </div>

      {/* 在线安装 */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <form onSubmit={doInstall} className="rounded-xl border border-slate-800 bg-[#0e1422] p-4">
          <h4 className="flex items-center gap-2 text-xs font-semibold text-slate-200"><Download className="h-3.5 w-3.5 text-emerald-400" /> 在线安装 MCP（写入 → 重启 → 校验）</h4>
          <div className="mt-3 grid grid-cols-1 gap-2 text-xs">
            <label className="block">
              <span className="mb-1 block text-slate-500">serverName *</span>
              <input value={form.serverName} onChange={(e) => setForm({ ...form, serverName: e.target.value })} placeholder="context7" className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 font-mono text-slate-100 outline-none focus:border-cyan-500/60" />
            </label>
            <label className="block">
              <span className="mb-1 block text-slate-500">command *</span>
              <input value={form.command} onChange={(e) => setForm({ ...form, command: e.target.value })} placeholder="npx" className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 font-mono text-slate-100 outline-none focus:border-cyan-500/60" />
            </label>
            <label className="block">
              <span className="mb-1 block text-slate-500">args（空格分隔或 JSON 数组）</span>
              <input value={form.args} onChange={(e) => setForm({ ...form, args: e.target.value })} placeholder="-y @upstash/context7-mcp" className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 font-mono text-slate-100 outline-none focus:border-cyan-500/60" />
            </label>
            <label className="block">
              <span className="mb-1 block text-slate-500">env（JSON 对象，可留空）</span>
              <textarea value={form.env} onChange={(e) => setForm({ ...form, env: e.target.value })} placeholder={'{"API_KEY":"..."}'} rows={2} className="w-full rounded-lg border border-slate-700 bg-[#090d16] px-2.5 py-1.5 font-mono text-slate-100 outline-none focus:border-cyan-500/60" />
            </label>
            <div className="flex flex-wrap items-center gap-2 pt-1">
              <ActionBtn type="button" onClick={doPreview}>预览变更</ActionBtn>
              <ActionBtn type="submit" variant="primary" loading={installing}><Download className="h-3 w-3" />一键安装</ActionBtn>
              <span className="text-[11px] text-slate-500">安装会中断工具底座约 2–6 秒</span>
            </div>
          </div>
        </form>

        <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4">
          <h4 className="flex items-center gap-2 text-xs font-semibold text-slate-200"><Server className="h-3.5 w-3.5 text-amber-400" /> 安装进度 / 结果</h4>
          <div className="mt-3 grid grid-cols-2 gap-2">
            {STEPS.map((s) => {
              const done = installResult?.verified && installing === false;
              const activeStep = installing && s.n <= 2;
              return (
                <div key={s.n} className={`relative rounded-lg border p-2.5 ${done ? 'border-emerald-500/40 bg-emerald-500/5' : activeStep ? 'border-cyan-500/40 bg-cyan-500/5' : 'border-slate-800 bg-[#090d16]'}`}>
                  <span className="absolute -top-2 left-2 rounded-full border border-slate-700 bg-[#0b111d] px-1.5 text-[9px] text-cyan-300">{s.n}</span>
                  <div className="mt-1 flex items-center gap-1.5 text-[11px] font-semibold text-slate-200">
                    {done ? <CheckCircle2 className="h-3 w-3 text-emerald-400" /> : activeStep ? <Loader2 className="h-3 w-3 animate-spin text-cyan-400" /> : <span className="h-3 w-3" />}
                    {s.label}
                  </div>
                  <div className="mt-1 text-[10px] leading-snug text-slate-500">{s.hint}</div>
                </div>
              );
            })}
          </div>
          {installResult && (
            <div className={`mt-3 rounded-lg border p-2.5 text-[11px] ${installResult.verified ? 'border-emerald-500/40 bg-emerald-500/5 text-emerald-200' : 'border-rose-500/40 bg-rose-500/5 text-rose-200'}`}>
              <div className="flex items-center gap-1.5 font-semibold">
                {installResult.verified ? <CheckCircle2 className="h-3.5 w-3.5" /> : <XCircle className="h-3.5 w-3.5" />}
                {installResult.verified ? '安装成功并已校验' : '已写入但未校验通过'}
              </div>
              <div className="mt-1 text-[10px] opacity-80">server: {installResult.installed} · 中断 {installResult.downtime_sec}s · restart_rc={installResult.restart_rc}</div>
              {installResult.restart_output && <div className="mt-1 max-h-16 overflow-auto font-mono text-[10px] opacity-70">{installResult.restart_output}</div>}
            </div>
          )}
          {plan && (
            <div className="mt-3 rounded-lg border border-slate-800 bg-[#090d16] p-2.5">
              <div className="text-[11px] font-semibold text-slate-200">变更预览（不会执行）</div>
              <div className="mt-1 text-[10px] text-slate-400">server: {plan.entry?.serverName} · servers {plan.before_count} → {plan.after_count}{plan.clash ? ' · ⚠️ 名称冲突' : ''}</div>
              <pre className="mt-1 max-h-40 overflow-auto font-mono text-[10px] leading-relaxed text-cyan-300">{plan.diff_preview}</pre>
              <div className="mt-1 font-mono text-[10px] text-slate-500">{plan.commands?.join('\n')}</div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

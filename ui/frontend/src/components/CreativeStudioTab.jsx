import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  ArrowRightLeft,
  Check,
  Clapperboard,
  Cpu,
  Database,
  Download,
  ExternalLink,
  Film,
  Image as ImageIcon,
  Layers,
  Loader2,
  Music,
  PanelLeftClose,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
  Paperclip,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Scissors,
  Send,
  Sparkles,
  Square,
  Trash2,
  Video,
  Wand2,
  X,
} from 'lucide-react';
import { apiFetch } from '../api';
import MarkdownContent from './MarkdownContent';
import { ActionBtn, StatusBadge } from './UiPrimitives';

const STUDIO_STORAGE_KEY = 'agui.creative_studio.state.v1';

const MODE_PILLS = [
  { id: 'auto', label: '自动导演' },
  { id: 'video', label: '视频 (Veo / H3)' },
  { id: 'image', label: '图像 (Banana 3)' },
  { id: 'music', label: '配乐 (Lyria)' },
  { id: 'research', label: '脚本 / 3D' },
];

const ASPECT_OPTIONS = ['16:9', '9:16', '1:1'];
const DURATION_OPTIONS = [4, 8, 15, 30];

function loadSavedState() {
  try {
    return JSON.parse(localStorage.getItem(STUDIO_STORAGE_KEY) || 'null') || {};
  } catch {
    return {};
  }
}

function fmtMsgTime(ts) {
  const n = Number(ts || 0);
  if (!n) return '';
  try {
    return new Date(n * 1000).toLocaleTimeString('zh-CN', { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' });
  } catch {
    return '';
  }
}

function fmtRelTime(ts) {
  const diff = Math.max(0, Math.floor(Date.now() / 1000 - Number(ts || 0)));
  if (!ts) return '';
  if (diff < 60) return '刚刚';
  if (diff < 3600) return `${Math.floor(diff / 60)}m前`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h前`;
  return `${Math.floor(diff / 86400)}d前`;
}

function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(new Error('读取文件失败'));
    reader.readAsDataURL(file);
  });
}

export default function CreativeStudioTab({ notify, onNavigate, handoffDraft, onConsumeHandoff }) {
  const saved = useMemo(() => loadSavedState(), []);
  const [sessions, setSessions] = useState([]);
  const [selectedSessionId, setSelectedSessionId] = useState(() => saved.selectedSessionId || '');
  const [detail, setDetail] = useState(null);
  const [context, setContext] = useState({
    summary: {},
    hardware_bases: [],
    platforms: [],
    switch_options: [],
    engines: [],
    templates: [],
  });
  const [loading, setLoading] = useState(true);
  const [sending, setSending] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [composing, setComposing] = useState(false);
  const [probingNodes, setProbingNodes] = useState(false);
  const [switchingPlatform, setSwitchingPlatform] = useState('');

  const [showLeftPane, setShowLeftPane] = useState(() => saved.showLeftPane !== false);
  const [showRightDrawer, setShowRightDrawer] = useState(() => Boolean(saved.showRightDrawer));
  const [drawerTab, setDrawerTab] = useState('assets');

  const [mode, setMode] = useState('auto');
  const [engine, setEngine] = useState('auto');
  const [account, setAccount] = useState('demopro01@gmail.com');
  const [aspect, setAspect] = useState('16:9');
  const [durationSec, setDurationSec] = useState(8);
  const [nodePref, setNodePref] = useState('auto');
  const [autoRenderDirector, setAutoRenderDirector] = useState(false);
  const [prompt, setPrompt] = useState('');
  const [pendingAttachments, setPendingAttachments] = useState([]);
  const [composeQueue, setComposeQueue] = useState([]);
  const [platformDrafts, setPlatformDrafts] = useState({});

  const streamRef = useRef(null);
  const fileInputRef = useRef(null);
  const selectedSidRef = useRef(selectedSessionId);
  selectedSidRef.current = selectedSessionId;

  useEffect(() => {
    try {
      localStorage.setItem(
        STUDIO_STORAGE_KEY,
        JSON.stringify({ selectedSessionId, showLeftPane, showRightDrawer })
      );
    } catch {}
  }, [selectedSessionId, showLeftPane, showRightDrawer]);

  const loadBootstrapAndSessions = useCallback(async (keepSelection = true) => {
    try {
      const res = await apiFetch('/api/creative/sessions', { timeoutMs: 20000 });
      const list = Array.isArray(res?.sessions) ? res.sessions : [];
      setSessions(list);
      setContext({
        summary: res?.summary || {},
        hardware_bases: res?.hardware_bases || [],
        platforms: res?.platforms || [],
        switch_options: res?.switch_options || [],
        engines: res?.engines || [],
        templates: res?.templates || [],
      });
      const drafts = {};
      for (const p of res?.platforms || []) {
        drafts[p.id] = p.active_account?.email || '';
      }
      setPlatformDrafts(drafts);

      const cur = selectedSidRef.current;
      if (!keepSelection || !cur || !list.some((s) => s.session_id === cur)) {
        if (list.length) setSelectedSessionId(list[0].session_id);
      }
      return list;
    } catch (err) {
      notify?.(`加载创作工坊失败: ${err.message}`, 'error');
      return [];
    } finally {
      setLoading(false);
    }
  }, [notify]);

  const loadSessionDetail = useCallback(async (sid, silent = false) => {
    if (!sid) return;
    try {
      const res = await apiFetch(`/api/creative/sessions/${encodeURIComponent(sid)}`, { timeoutMs: 15000 });
      if (selectedSidRef.current !== sid) return;
      setDetail(res);
      const s = res?.session;
      if (s && !silent) {
        setMode(s.mode || 'auto');
        setEngine(s.engine || 'auto');
        if (s.account) setAccount(s.account);
        setAspect(s.aspect || '16:9');
        setDurationSec(Number(s.duration_sec || 8));
        setNodePref(s.node_pref || 'auto');
      }
    } catch (err) {
      if (!silent) notify?.(`加载对话详情失败: ${err.message}`, 'error');
    }
  }, [notify]);

  useEffect(() => {
    loadBootstrapAndSessions(true);
  }, [loadBootstrapAndSessions]);

  useEffect(() => {
    if (selectedSessionId) {
      loadSessionDetail(selectedSessionId, false);
    }
  }, [selectedSessionId, loadSessionDetail]);

  // Consume cross-tab handoff draft from AgentChatTab or GroupChatTab
  useEffect(() => {
    if (!handoffDraft || !handoffDraft.prompt) return;
    if (handoffDraft.engine) setEngine(handoffDraft.engine);
    if (handoffDraft.mode) setMode(handoffDraft.mode);
    if (handoffDraft.aspect) setAspect(handoffDraft.aspect);
    if (handoffDraft.duration_sec) setDurationSec(Number(handoffDraft.duration_sec) || 8);
    setPrompt(handoffDraft.prompt);
    notify?.('已从对话导入分镜脚本到创作工坊输入框', 'success');
    onConsumeHandoff?.();
  }, [handoffDraft, notify, onConsumeHandoff]);

  const runningJobs = useMemo(
    () => (detail?.jobs || []).filter((j) => j.status === 'running' || j.status === 'queued'),
    [detail?.jobs]
  );

  // Poll when any job in active session is running
  useEffect(() => {
    if (!selectedSessionId || runningJobs.length === 0) return undefined;
    const timer = setInterval(() => {
      loadSessionDetail(selectedSessionId, true);
      loadBootstrapAndSessions(true);
    }, 2200);
    return () => clearInterval(timer);
  }, [selectedSessionId, runningJobs.length, loadSessionDetail, loadBootstrapAndSessions]);

  useEffect(() => {
    if (streamRef.current) {
      streamRef.current.scrollTop = streamRef.current.scrollHeight;
    }
  }, [selectedSessionId, detail?.messages?.length]);

  async function handleCreateSession() {
    try {
      const res = await apiFetch('/api/creative/sessions', {
        method: 'POST',
        body: JSON.stringify({ mode, engine, account, aspect, duration_sec: durationSec, node_pref: nodePref }),
      });
      if (res?.session?.session_id) {
        await loadBootstrapAndSessions(true);
        setSelectedSessionId(res.session.session_id);
        setPendingAttachments([]);
        setComposeQueue([]);
      }
    } catch (err) {
      notify?.(`新建创作对话失败: ${err.message}`, 'error');
    }
  }

  async function handleDeleteSession(sid, title, e) {
    e?.stopPropagation?.();
    if (!window.confirm(`确认删除创作会话「${title}」？`)) return;
    try {
      await apiFetch(`/api/creative/sessions/${encodeURIComponent(sid)}`, { method: 'DELETE' });
      const next = await loadBootstrapAndSessions(false);
      if (next.length && selectedSidRef.current === sid) {
        setSelectedSessionId(next[0].session_id);
      }
      notify?.('已删除创作会话', 'success');
    } catch (err) {
      notify?.(`删除失败: ${err.message}`, 'error');
    }
  }

  async function uploadFilesToSession(files, roleTag = 'reference') {
    const sid = selectedSessionId;
    if (!sid || !files || !files.length) return;
    setUploading(true);
    try {
      for (const file of files) {
        const b64 = await fileToBase64(file);
        const res = await apiFetch('/api/creative/upload', {
          method: 'POST',
          body: JSON.stringify({
            session_id: sid,
            filename: file.name || `paste_${Date.now()}.png`,
            mime: file.type || '',
            data_b64: b64,
            role_tag: roleTag,
          }),
        });
        if (res?.asset) {
          setPendingAttachments((prev) => [...prev, res.asset]);
        }
      }
      await loadSessionDetail(sid, true);
    } catch (err) {
      notify?.(`上传参考素材失败: ${err.message}`, 'error');
    } finally {
      setUploading(false);
    }
  }

  function handlePaste(e) {
    const items = Array.from(e.clipboardData?.items || []);
    const files = items.filter((it) => it.kind === 'file').map((it) => it.getAsFile()).filter(Boolean);
    if (files.length) {
      e.preventDefault();
      uploadFilesToSession(files, 'first_frame');
    }
  }

  function handleDrop(e) {
    e.preventDefault();
    const files = Array.from(e.dataTransfer?.files || []);
    if (files.length) uploadFilesToSession(files, 'first_frame');
  }

  async function handleSend(e, overridePayload = null) {
    e?.preventDefault?.();
    const text = (overridePayload?.prompt ?? prompt).trim();
    if (!text) return;
    const useEngine = overridePayload?.engine || engine;
    const useAutoRender = overridePayload?.auto_render !== undefined
      ? Boolean(overridePayload.auto_render)
      : (useEngine !== 'auto' && useEngine !== 'notebook') || autoRenderDirector;

    if (!overridePayload) setPrompt('');
    setSending(true);
    try {
      const res = await apiFetch('/api/creative/chat', {
        method: 'POST',
        body: JSON.stringify({
          session_id: selectedSessionId,
          prompt: text,
          mode: overridePayload?.mode || mode,
          engine: useEngine,
          account: overridePayload?.account || account,
          aspect: overridePayload?.aspect || aspect,
          duration_sec: overridePayload?.duration_sec || durationSec,
          node_pref: overridePayload?.node_pref || nodePref,
          auto_render: useAutoRender,
          attachment_ids: overridePayload?.attachment_ids || pendingAttachments.map((a) => a.asset_id),
        }),
      });
      if (!overridePayload) setPendingAttachments([]);
      if (res?.session_id) setSelectedSessionId(res.session_id);
      setDetail(res);
      await loadBootstrapAndSessions(true);
    } catch (err) {
      notify?.(`发起创作失败: ${err.message}`, 'error');
    } finally {
      setSending(false);
    }
  }

  async function handleCancelJob(jobId) {
    try {
      await apiFetch(`/api/creative/jobs/${encodeURIComponent(jobId)}/cancel`, { method: 'POST', body: '{}' });
      notify?.('已取消任务', 'info');
      await loadSessionDetail(selectedSessionId, true);
    } catch (err) {
      notify?.(`取消失败: ${err.message}`, 'error');
    }
  }

  async function handleRetryJob(jobId, patch = {}) {
    try {
      const res = await apiFetch(`/api/creative/jobs/${encodeURIComponent(jobId)}/retry`, {
        method: 'POST',
        body: JSON.stringify(patch),
      });
      setDetail(res);
      notify?.(patch.account ? `已切换账号 ${patch.account} 重跑` : '已用下一个可用账号/节点发起重跑', 'success');
    } catch (err) {
      notify?.(`重试失败: ${err.message}`, 'error');
    }
  }

  async function handleProbeNodes() {
    setProbingNodes(true);
    try {
      await apiFetch('/api/video-bases/probe-nodes', { method: 'POST', body: '{}', timeoutMs: 45000 });
      await loadBootstrapAndSessions(true);
      notify?.('已完成 5 大视频与算力底座实时探活', 'success');
    } catch (err) {
      notify?.(`节点探活失败: ${err.message}`, 'error');
    } finally {
      setProbingNodes(false);
    }
  }

  async function handleSwitchPlatformAccount(platformId, targetEmail) {
    if (!targetEmail) return;
    setSwitchingPlatform(platformId);
    try {
      const res = await apiFetch('/api/video-bases/platform/switch', {
        method: 'POST',
        body: JSON.stringify({ platform_id: platformId, account: targetEmail }),
      });
      if (res.ok) {
        if (platformId === 'flow-video') setAccount(res.email);
        notify?.(`[${platformId}] 已切换服务号 -> ${res.email}`, 'success');
        await loadBootstrapAndSessions(true);
      }
    } catch (err) {
      notify?.(`切换账号失败: ${err.message}`, 'error');
    } finally {
      setSwitchingPlatform('');
    }
  }

  function addAssetToComposeQueue(asset) {
    setShowRightDrawer(true);
    setDrawerTab('assets');
    setComposeQueue((prev) => (prev.some((a) => a.asset_id === asset.asset_id) ? prev : [...prev, asset]));
  }

  function useAssetAsReference(asset) {
    setPendingAttachments((prev) => (prev.some((a) => a.asset_id === asset.asset_id) ? prev : [...prev, asset]));
    notify?.(`已将「${asset.filename}」挂载到输入框参考槽`, 'info');
  }

  async function handleCompose() {
    if (!selectedSessionId || composeQueue.length === 0) {
      notify?.('请先点击资产卡片上的「加入合成队列」', 'warning');
      return;
    }
    setComposing(true);
    try {
      const res = await apiFetch(`/api/creative/sessions/${encodeURIComponent(selectedSessionId)}/compose`, {
        method: 'POST',
        body: JSON.stringify({ asset_ids: composeQueue.map((a) => a.asset_id) }),
        timeoutMs: 90000,
      });
      setDetail(res);
      notify?.('已完成多轨合成导出！', 'success');
    } catch (err) {
      notify?.(`合成失败: ${err.message}`, 'error');
    } finally {
      setComposing(false);
    }
  }

  function applyTemplate(tpl) {
    setMode(tpl.mode || 'auto');
    setEngine(tpl.engine || 'auto');
    setPrompt(tpl.prompt || '');
  }

  function handleModePillClick(pillId) {
    setMode(pillId);
    if (pillId === 'video' && engine === 'auto') setEngine('flow-video');
    if (pillId === 'image') setEngine('flow-image');
    if (pillId === 'music') setEngine('flow-music');
    if (pillId === 'research') setEngine('notebook');
    if (pillId === 'auto') setEngine('auto');
  }

  const activeSession = detail?.session || sessions.find((s) => s.session_id === selectedSessionId);
  const messages = detail?.messages || [];
  const assets = detail?.assets || [];
  const bases = context.hardware_bases || [];
  const platforms = context.platforms || [];
  const switchOptions = context.switch_options || [];

  const winOmen = bases.find((b) => b.id === 'win-omen');
  const vm01 = bases.find((b) => b.id === 'gpu-vm01');
  const winUp = (winOmen?.probe?.status || winOmen?.default_status) === 'running';
  const vmStatus = vm01?.probe?.status || vm01?.default_status || 'standby';

  if (loading && sessions.length === 0) {
    return (
      <div className="flex h-[70vh] items-center justify-center rounded-xl border border-slate-800 bg-[#0e1422] text-xs text-slate-300">
        <Loader2 className="mr-2 h-4 w-4 animate-spin text-cyan-400" />
        正在加载 AI 创作工坊...
      </div>
    );
  }

  return (
    <div className="flex h-[calc(100vh-5.75rem)] min-h-[620px] flex-col overflow-hidden rounded-xl border border-slate-800/90 bg-[#090d16]">
      {/* Compact Top Workspace Strip */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 bg-[#0b101b] px-3.5 py-2 text-xs">
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          {!showLeftPane && (
            <button
              type="button"
              onClick={() => setShowLeftPane(true)}
              className="rounded-md border border-slate-700 bg-[#090d16] p-1 text-slate-300 hover:border-cyan-500/50 hover:text-cyan-200"
              title="展开创作会话列表"
            >
              <PanelLeftOpen className="h-3.5 w-3.5" />
            </button>
          )}
          <span className="inline-flex items-center gap-1.5 font-semibold text-slate-100">
            <Clapperboard className="h-4 w-4 text-cyan-400" />
            <span className="truncate max-w-[200px]">{activeSession?.title || 'AI 创作工坊'}</span>
          </span>
          <div className="flex flex-wrap items-center gap-1 rounded-lg border border-slate-800 bg-[#090d16] p-0.5">
            {MODE_PILLS.map((mp) => (
              <button
                key={mp.id}
                type="button"
                onClick={() => handleModePillClick(mp.id)}
                className={`rounded-md px-2 py-0.5 text-[11px] transition ${
                  mode === mp.id
                    ? 'border border-cyan-500/45 bg-cyan-500/15 font-semibold text-cyan-200'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                {mp.label}
              </button>
            ))}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => { setShowRightDrawer(true); setDrawerTab('compute'); }}
            className="hidden sm:inline-flex items-center gap-2 rounded-lg border border-slate-800 bg-[#0e1422] px-2.5 py-1 text-[11px] text-slate-300 hover:border-cyan-500/40"
            title="查看 5 大视频与算力底座状态"
          >
            <span className={`h-2 w-2 rounded-full ${winUp ? 'bg-emerald-400' : 'bg-amber-400'}`} />
            <span>win-omen</span>
            <span className="text-slate-600">|</span>
            <span className={`h-2 w-2 rounded-full ${vmStatus === 'running' ? 'bg-emerald-400' : 'bg-amber-400'}`} />
            <span>gpu-vm01</span>
            <span className="text-slate-600">|</span>
            <span className="text-cyan-300">Colab {context.summary?.colab_live_count || 0}通</span>
          </button>

          <select
            value={account}
            onChange={(e) => setAccount(e.target.value)}
            className="max-w-[190px] rounded-lg border border-slate-700 bg-[#0e1422] px-2 py-1 font-mono text-[11px] text-emerald-300 focus:border-cyan-500 focus:outline-none"
            title="当前创作绑定的 google-media 服务账号"
          >
            {(switchOptions.length ? switchOptions : [{ email: 'demopro01@gmail.com', tier: 'Pro', live: true }]).map((opt) => (
              <option key={opt.email} value={opt.email}>
                {opt.email} [{opt.tier}]{opt.live ? ' ★' : ''}
              </option>
            ))}
          </select>

          <button
            type="button"
            onClick={() => setShowRightDrawer((v) => !v)}
            className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11px] font-medium transition ${
              showRightDrawer
                ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-200'
                : 'border-slate-700 bg-[#0e1422] text-slate-300 hover:border-cyan-500/40'
            }`}
          >
            {showRightDrawer ? <PanelRightClose className="h-3.5 w-3.5" /> : <PanelRightOpen className="h-3.5 w-3.5" />}
            <span>资产与算力抽屉 ({assets.length})</span>
          </button>
        </div>
      </div>

      {/* Main 3-Zone Studio Grid */}
      <div className="flex min-h-0 flex-1">
        {/* Left Sessions & Templates */}
        {showLeftPane && (
          <aside className="flex w-60 shrink-0 flex-col border-r border-slate-800 bg-[#0b101b]/80 p-3 space-y-3">
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                onClick={handleCreateSession}
                className="flex flex-1 items-center justify-center gap-1.5 rounded-lg bg-cyan-500 px-3 py-1.5 text-xs font-semibold text-slate-950 transition hover:bg-cyan-400"
              >
                <Plus className="h-3.5 w-3.5" /> 新建创作对话
              </button>
              <button
                type="button"
                onClick={() => setShowLeftPane(false)}
                className="rounded-lg border border-slate-800 p-1.5 text-slate-400 hover:text-slate-200"
                title="折叠左侧栏"
              >
                <PanelLeftClose className="h-3.5 w-3.5" />
              </button>
            </div>

            <div className="flex items-center justify-between text-[11px] text-slate-400">
              <span className="font-semibold">创作项目会话</span>
              <span className="font-mono">{sessions.length} 组</span>
            </div>

            <div className="min-h-0 flex-1 space-y-1.5 overflow-y-auto pr-0.5">
              {sessions.map((s) => {
                const act = s.session_id === selectedSessionId;
                return (
                  <div
                    key={s.session_id}
                    onClick={() => setSelectedSessionId(s.session_id)}
                    className={`group flex cursor-pointer items-center justify-between gap-2 rounded-lg border px-2.5 py-2 transition ${
                      act
                        ? 'border-cyan-500/50 bg-cyan-500/12 text-cyan-100'
                        : 'border-slate-800/80 bg-[#090d16] text-slate-300 hover:border-slate-700'
                    }`}
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1.5">
                        {s.running_jobs > 0 ? (
                          <Loader2 className="h-3 w-3 shrink-0 animate-spin text-amber-400" />
                        ) : s.mode === 'image' ? (
                          <ImageIcon className="h-3 w-3 shrink-0 text-indigo-300" />
                        ) : s.mode === 'music' ? (
                          <Music className="h-3 w-3 shrink-0 text-violet-300" />
                        ) : (
                          <Film className="h-3 w-3 shrink-0 text-cyan-300" />
                        )}
                        <span className="truncate text-xs font-medium">{s.title}</span>
                      </div>
                      <div className="mt-1 flex items-center justify-between text-[10px] text-slate-500">
                        <span className="truncate">{s.engine || 'auto'}</span>
                        <span className="shrink-0">{s.asset_count || 0}资产 · {fmtRelTime(s.updated_at)}</span>
                      </div>
                    </div>
                    {sessions.length > 1 && (
                      <button
                        type="button"
                        onClick={(e) => handleDeleteSession(s.session_id, s.title, e)}
                        className="shrink-0 rounded p-1 text-slate-500 opacity-0 hover:bg-slate-800 hover:text-rose-300 group-hover:opacity-100"
                        title="删除会话"
                      >
                        <Trash2 className="h-3 w-3" />
                      </button>
                    )}
                  </div>
                );
              })}
            </div>

            <div className="border-t border-slate-800 pt-2.5 space-y-1.5">
              <div className="text-[11px] font-semibold text-slate-400">快捷创作模板</div>
              {(context.templates || []).map((tpl) => (
                <button
                  key={tpl.id}
                  type="button"
                  onClick={() => applyTemplate(tpl)}
                  className="flex w-full items-center justify-between gap-2 rounded-lg border border-slate-800 bg-[#0e1422] px-2.5 py-1.5 text-left text-[11px] text-slate-300 hover:border-cyan-500/40 hover:text-cyan-100"
                >
                  <span className="truncate">{tpl.title}</span>
                  <span className="shrink-0 rounded bg-indigo-500/15 px-1.5 py-0.5 text-[10px] text-indigo-300">{tpl.tag}</span>
                </button>
              ))}
            </div>
          </aside>
        )}

        {/* Center Immersive Chat Stream + Docked Composer */}
        <section
          className="flex min-w-0 flex-1 flex-col bg-[#090d16]"
          onDragOver={(e) => e.preventDefault()}
          onDrop={handleDrop}
        >
          <div ref={streamRef} className="min-h-0 flex-1 overflow-y-auto px-4 py-5">
            <div className="mx-auto max-w-4xl space-y-4">
              {messages.length === 0 && (
                <div className="rounded-2xl border border-dashed border-slate-800 bg-[#0e1422]/70 p-8 text-center space-y-3">
                  <div className="mx-auto flex h-11 w-11 items-center justify-center rounded-xl border border-cyan-500/35 bg-cyan-500/15 text-cyan-300">
                    <Wand2 className="h-5 w-5" />
                  </div>
                  <div className="space-y-1">
                    <h3 className="text-sm font-semibold text-slate-100">直接像聊天一样开始创作视频、分镜、图像或配乐</h3>
                    <p className="text-xs text-slate-400">
                      支持拖拽或 Ctrl+V 粘贴首尾帧参考图；可在下方一键选择 Veo 3.1 / MiniMax H3 双卡 / Nano Banana 3 / Lyria 配乐 / Auto 导演拆解
                    </p>
                  </div>
                  <div className="flex flex-wrap justify-center gap-2 pt-1">
                    {(context.templates || []).map((tpl) => (
                      <button
                        key={tpl.id}
                        type="button"
                        onClick={() => applyTemplate(tpl)}
                        className="rounded-lg border border-slate-700 bg-[#090d16] px-3 py-1.5 text-xs text-slate-300 hover:border-cyan-500/50 hover:text-cyan-200"
                      >
                        {tpl.title}
                      </button>
                    ))}
                  </div>
                </div>
              )}

              {messages.map((msg) => {
                const isUser = msg.role === 'user';
                const job = msg.job;
                const isRunning = job && (job.status === 'running' || job.status === 'queued');
                const spec = msg.meta?.trace?.spec;
                return (
                  <div key={msg.id} className={`flex ${isUser ? 'justify-end' : 'justify-start'}`}>
                    <div
                      className={`w-full rounded-2xl border px-4 py-3 text-xs space-y-2.5 ${
                        isUser
                          ? 'max-w-[82%] border-cyan-500/35 bg-cyan-950/25 text-cyan-50'
                          : 'border-slate-800 bg-[#0e1422] text-slate-100 shadow-lg'
                      }`}
                    >
                      {/* Bubble Header */}
                      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className={`inline-flex h-5 w-5 items-center justify-center rounded-md font-bold text-[10px] ${
                            isUser ? 'bg-cyan-500/20 text-cyan-300' : 'bg-indigo-500/25 text-indigo-200'
                          }`}>
                            {isUser ? 'R' : 'S'}
                          </span>
                          <span className="font-semibold text-slate-200">{isUser ? 'Rhys' : 'AI Studio 导演引擎'}</span>
                          {msg.meta?.engine && (
                            <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300">{msg.meta.engine}</span>
                          )}
                          {msg.meta?.aspect && (
                            <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                              {msg.meta.aspect} · {msg.meta.duration_sec || 8}s
                            </span>
                          )}
                          {msg.meta?.account && (
                            <span className="font-mono text-[10px] text-emerald-300">{msg.meta.account}</span>
                          )}
                        </div>
                        <span className="font-mono text-[10px]">{fmtMsgTime(msg.created_at)}</span>
                      </div>

                      {/* Attached Refs (User Bubble) */}
                      {Array.isArray(msg.attachments) && msg.attachments.length > 0 && (
                        <div className="flex flex-wrap gap-2">
                          {msg.attachments.map((att) => (
                            <div key={att.asset_id} className="inline-flex items-center gap-2 rounded-lg border border-slate-700/80 bg-[#090d16] px-2 py-1 text-[11px]">
                              {att.kind === 'image' && (
                                <img src={att.url} alt={att.filename} className="h-6 w-6 rounded object-cover" />
                              )}
                              <span className="max-w-[160px] truncate text-slate-200">{att.filename}</span>
                              <span className="text-[10px] text-indigo-300">{att.role_tag}</span>
                            </div>
                          ))}
                        </div>
                      )}

                      {/* Live Job Progress */}
                      {isRunning && (
                        <div className="rounded-xl border border-amber-500/35 bg-amber-950/20 p-3 space-y-2">
                          <div className="flex items-center justify-between gap-2 text-[11px] text-amber-200">
                            <span className="inline-flex items-center gap-1.5 font-medium">
                              <Loader2 className="h-3.5 w-3.5 animate-spin" />
                              {job.stage || '渲染中...'}
                            </span>
                            <div className="flex items-center gap-2">
                              <span className="font-mono">{job.progress || 0}%</span>
                              <button
                                type="button"
                                onClick={() => handleCancelJob(job.job_id)}
                                className="inline-flex items-center gap-1 rounded border border-rose-500/40 px-2 py-0.5 text-[10px] text-rose-300 hover:bg-rose-500/15"
                              >
                                <Square className="h-2.5 w-2.5" /> 取消
                              </button>
                            </div>
                          </div>
                          <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                            <div
                              className="h-full rounded-full bg-gradient-to-r from-amber-400 to-cyan-400 transition-all"
                              style={{ width: `${Math.max(6, Number(job.progress || 0))}%` }}
                            />
                          </div>
                        </div>
                      )}

                      {/* Message Markdown Content */}
                      {msg.text && <MarkdownContent text={msg.text} />}

                      {/* Director JSON Quick-Render CTA */}
                      {!isUser && spec && spec.visual_prompt && (
                        <div className="flex flex-wrap items-center gap-2 rounded-lg border border-cyan-500/30 bg-cyan-950/20 px-3 py-2">
                          <span className="text-[11px] text-cyan-200">
                            推荐引擎: <strong className="font-mono">{spec.recommended_engine || 'flow-video'}</strong>
                          </span>
                          <ActionBtn
                            variant="primary"
                            onClick={() => handleSend(null, {
                              prompt: spec.visual_prompt,
                              engine: spec.recommended_engine || 'flow-video',
                              mode: 'video',
                              aspect: spec.aspect || aspect,
                              duration_sec: spec.duration_sec || durationSec,
                              auto_render: true,
                            })}
                          >
                            <Play className="h-3 w-3" /> 按此导演方案立即渲染
                          </ActionBtn>
                          {spec.bgm_prompt && (
                            <ActionBtn
                              onClick={() => handleSend(null, {
                                prompt: spec.bgm_prompt,
                                engine: 'flow-music',
                                mode: 'music',
                                auto_render: true,
                              })}
                            >
                              <Music className="h-3 w-3" /> 同步生成推荐配乐
                            </ActionBtn>
                          )}
                        </div>
                      )}

                      {/* Rendered Output Assets (Video / Image / Audio) */}
                      {Array.isArray(msg.assets) && msg.assets.length > 0 && (
                        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                          {msg.assets.map((a) => (
                            <div key={a.asset_id} className="overflow-hidden rounded-xl border border-slate-700/80 bg-[#090d16]">
                              {a.kind === 'video' ? (
                                <video controls preload="metadata" src={a.url} className="aspect-video w-full bg-black" />
                              ) : a.kind === 'audio' ? (
                                <div className="p-3 space-y-2">
                                  <div className="flex items-center justify-between text-[11px] text-violet-200">
                                    <span className="font-medium truncate">{a.filename}</span>
                                    <span className="font-mono">{a.duration_sec ? `${a.duration_sec}s` : 'audio'}</span>
                                  </div>
                                  <audio controls src={a.url} className="w-full" />
                                </div>
                              ) : (
                                <a href={a.url} target="_blank" rel="noreferrer" className="block">
                                  <img src={a.url} alt={a.filename} className="max-h-72 w-full object-contain bg-black/40" />
                                </a>
                              )}
                              <div className="flex flex-wrap items-center justify-between gap-1.5 border-t border-slate-800 px-2.5 py-2 text-[11px]">
                                <span className="truncate font-mono text-slate-400">{a.filename}</span>
                                <div className="flex flex-wrap items-center gap-1">
                                  <button
                                    type="button"
                                    onClick={() => useAssetAsReference(a)}
                                    className="rounded border border-slate-700 px-1.5 py-0.5 text-[10px] text-slate-300 hover:border-cyan-500/50 hover:text-cyan-200"
                                  >
                                    引用二创
                                  </button>
                                  <button
                                    type="button"
                                    onClick={() => addAssetToComposeQueue(a)}
                                    className="rounded border border-emerald-500/40 bg-emerald-500/10 px-1.5 py-0.5 text-[10px] text-emerald-300 hover:bg-emerald-500/20"
                                  >
                                    + 合成队列
                                  </button>
                                  <a
                                    href={`${a.url}?download=1`}
                                    className="inline-flex items-center gap-0.5 rounded border border-slate-700 px-1.5 py-0.5 text-[10px] text-slate-300 hover:text-white"
                                  >
                                    <Download className="h-2.5 w-2.5" /> 下载
                                  </a>
                                </div>
                              </div>
                            </div>
                          ))}
                        </div>
                      )}

                      {/* Job Error Retry Actions */}
                      {!isUser && job && job.status === 'error' && (
                        <div className="flex flex-wrap items-center gap-2 pt-1">
                          <ActionBtn onClick={() => handleRetryJob(job.job_id)}>
                            <RotateCcw className="h-3 w-3" /> 换下一个可用账号重试
                          </ActionBtn>
                          {job.engine !== 'h3-gpu' && (
                            <ActionBtn variant="primary" onClick={() => handleRetryJob(job.job_id, { engine: 'h3-gpu', node_pref: 'auto' })}>
                              <Cpu className="h-3 w-3" /> 改用本地双卡 H3 节点生成
                            </ActionBtn>
                          )}
                        </div>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          {/* Docked Floating Composer */}
          <form onSubmit={(e) => handleSend(e)} className="border-t border-slate-800 bg-[#090d16] px-4 py-3">
            <div className="mx-auto max-w-4xl rounded-2xl border border-slate-700/80 bg-[#0e1422] p-3 shadow-2xl focus-within:border-cyan-500/60 space-y-2">
              <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                <select
                  value={engine}
                  onChange={(e) => setEngine(e.target.value)}
                  className="rounded-lg border border-cyan-500/40 bg-cyan-500/10 px-2 py-1 font-medium text-cyan-200 focus:outline-none"
                >
                  {(context.engines || []).map((eng) => (
                    <option key={eng.id} value={eng.id}>{eng.label}</option>
                  ))}
                </select>
                <select
                  value={aspect}
                  onChange={(e) => setAspect(e.target.value)}
                  className="rounded-lg border border-slate-700 bg-[#090d16] px-2 py-1 text-slate-200 focus:outline-none"
                >
                  {ASPECT_OPTIONS.map((ar) => (
                    <option key={ar} value={ar}>画幅 {ar}</option>
                  ))}
                </select>
                <select
                  value={durationSec}
                  onChange={(e) => setDurationSec(Number(e.target.value))}
                  className="rounded-lg border border-slate-700 bg-[#090d16] px-2 py-1 text-slate-200 focus:outline-none"
                >
                  {DURATION_OPTIONS.map((d) => (
                    <option key={d} value={d}>时长 {d}s</option>
                  ))}
                </select>
                {engine === 'h3-gpu' && (
                  <select
                    value={nodePref}
                    onChange={(e) => setNodePref(e.target.value)}
                    className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-2 py-1 text-amber-200 focus:outline-none"
                  >
                    <option value="auto">GPU: 自动选空闲节点</option>
                    <option value="gpu-vm01">gpu-vm01 (2x3080)</option>
                    <option value="win-omen">win-omen (3070Ti :8188)</option>
                  </select>
                )}
                {engine === 'auto' && (
                  <label className="inline-flex cursor-pointer items-center gap-1 rounded-lg border border-slate-700 bg-[#090d16] px-2 py-1 text-slate-300">
                    <input
                      type="checkbox"
                      checked={autoRenderDirector}
                      onChange={(e) => setAutoRenderDirector(e.target.checked)}
                      className="accent-cyan-500"
                    />
                    拆解后自动派发渲染
                  </label>
                )}
                <input
                  ref={fileInputRef}
                  type="file"
                  multiple
                  accept="image/*,video/*,audio/*"
                  className="hidden"
                  onChange={(e) => {
                    const fs = Array.from(e.target.files || []);
                    if (fs.length) uploadFilesToSession(fs, 'first_frame');
                    e.target.value = '';
                  }}
                />
                <button
                  type="button"
                  onClick={() => fileInputRef.current?.click()}
                  disabled={uploading}
                  className="inline-flex items-center gap-1 rounded-lg border border-dashed border-slate-600 px-2 py-1 text-slate-300 hover:border-cyan-400 hover:text-cyan-200"
                >
                  {uploading ? <Loader2 className="h-3 w-3 animate-spin" /> : <Paperclip className="h-3 w-3" />}
                  上传参考图/音频
                </button>
              </div>

              {pendingAttachments.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {pendingAttachments.map((att) => (
                    <span key={att.asset_id} className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-500/40 bg-indigo-500/15 px-2 py-1 text-[11px] text-indigo-100">
                      {att.kind === 'image' && <img src={att.url} alt="" className="h-4 w-4 rounded object-cover" />}
                      <span className="max-w-[140px] truncate">{att.filename}</span>
                      <button
                        type="button"
                        onClick={() => setPendingAttachments((prev) => prev.filter((x) => x.asset_id !== att.asset_id))}
                        className="text-indigo-300 hover:text-white"
                      >
                        <X className="h-3 w-3" />
                      </button>
                    </span>
                  ))}
                </div>
              )}

              <div className="flex items-end gap-2">
                <textarea
                  value={prompt}
                  onChange={(e) => setPrompt(e.target.value)}
                  onPaste={handlePaste}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && !e.shiftKey) {
                      e.preventDefault();
                      handleSend(e);
                    }
                  }}
                  rows={2}
                  disabled={sending}
                  placeholder="像聊天一样描述要创作的视频、分镜、图像或音乐（支持拖拽 / Ctrl+V 粘贴参考图，Enter 发送，Shift+Enter 换行）..."
                  className="flex-1 resize-none bg-transparent px-1 py-1 text-xs text-slate-100 placeholder:text-slate-500 focus:outline-none"
                />
                <ActionBtn type="submit" variant="primary" loading={sending} disabled={sending || !prompt.trim()}>
                  <Send className="h-3.5 w-3.5" /> 生成 / 发送
                </ActionBtn>
              </div>
            </div>
          </form>
        </section>

        {/* Right Collapsible Asset Gallery & Compute Switcher Drawer */}
        {showRightDrawer && (
          <aside className="flex w-80 shrink-0 flex-col border-l border-slate-800 bg-[#0b101b]">
            <div className="grid grid-cols-2 gap-1.5 border-b border-slate-800 p-2.5 text-xs">
              <button
                type="button"
                onClick={() => setDrawerTab('assets')}
                className={`rounded-lg border py-1.5 font-medium transition ${
                  drawerTab === 'assets'
                    ? 'border-cyan-500/45 bg-cyan-500/15 text-cyan-200'
                    : 'border-transparent text-slate-400 hover:text-slate-200'
                }`}
              >
                本会话资产 ({assets.length})
              </button>
              <button
                type="button"
                onClick={() => setDrawerTab('compute')}
                className={`rounded-lg border py-1.5 font-medium transition ${
                  drawerTab === 'compute'
                    ? 'border-cyan-500/45 bg-cyan-500/15 text-cyan-200'
                    : 'border-transparent text-slate-400 hover:text-slate-200'
                }`}
              >
                算力与切号
              </button>
            </div>

            {drawerTab === 'assets' ? (
              <div className="flex min-h-0 flex-1 flex-col">
                <div className="min-h-0 flex-1 overflow-y-auto p-3 space-y-3">
                  <div className="grid grid-cols-2 gap-2">
                    {assets.map((a) => (
                      <div key={a.asset_id} className="overflow-hidden rounded-lg border border-slate-800 bg-[#090d16]">
                        <div className="flex h-20 items-center justify-center bg-black/50">
                          {a.kind === 'image' ? (
                            <img src={a.url} alt={a.filename} className="h-full w-full object-cover" />
                          ) : a.kind === 'video' ? (
                            <Video className="h-6 w-6 text-cyan-400" />
                          ) : (
                            <Music className="h-6 w-6 text-violet-400" />
                          )}
                        </div>
                        <div className="p-1.5 space-y-1 text-[10px]">
                          <div className="truncate text-slate-200">{a.filename}</div>
                          <div className="flex items-center justify-between gap-1">
                            <button
                              type="button"
                              onClick={() => addAssetToComposeQueue(a)}
                              className="rounded border border-emerald-500/40 bg-emerald-500/10 px-1.5 py-0.5 text-emerald-300"
                            >
                              + 队列
                            </button>
                            <button
                              type="button"
                              onClick={() => useAssetAsReference(a)}
                              className="rounded border border-slate-700 px-1.5 py-0.5 text-slate-300"
                            >
                              引用
                            </button>
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>

                  <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-2.5 space-y-2 text-[11px]">
                    <div className="flex items-center justify-between">
                      <span className="font-semibold text-slate-200">
                        <Scissors className="mr-1 inline h-3 w-3 text-emerald-400" />
                        HyperFrames / FFmpeg 合成队列
                      </span>
                      {composeQueue.length > 0 && (
                        <button type="button" onClick={() => setComposeQueue([])} className="text-[10px] text-slate-400 hover:text-rose-300">
                          清空
                        </button>
                      )}
                    </div>
                    {composeQueue.length === 0 ? (
                      <div className="text-[10px] text-slate-500">点击上方资产「+ 队列」即可按顺序拼接视频并混入 BGM。</div>
                    ) : (
                      <div className="space-y-1">
                        {composeQueue.map((item, idx) => (
                          <div key={item.asset_id} className="flex items-center justify-between gap-1 rounded border border-slate-800 bg-[#090d16] px-2 py-1 text-[10px]">
                            <span className="truncate text-slate-200">{idx + 1}. {item.filename}</span>
                            <button
                              type="button"
                              onClick={() => setComposeQueue((prev) => prev.filter((x) => x.asset_id !== item.asset_id))}
                              className="text-slate-500 hover:text-rose-300"
                            >
                              <X className="h-3 w-3" />
                            </button>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
                <div className="border-t border-slate-800 p-3">
                  <ActionBtn
                    variant="success"
                    loading={composing}
                    disabled={composeQueue.length === 0}
                    onClick={handleCompose}
                    className="w-full justify-center"
                  >
                    <Layers className="h-3.5 w-3.5" /> 一键合成导出成片 MP4
                  </ActionBtn>
                </div>
              </div>
            ) : (
              <div className="flex min-h-0 flex-1 flex-col">
                <div className="min-h-0 flex-1 overflow-y-auto p-3 space-y-3 text-xs">
                  <div className="flex items-center justify-between">
                    <span className="font-semibold text-slate-300">5 大视频与合成底座</span>
                    <ActionBtn loading={probingNodes} onClick={handleProbeNodes} className="px-2 py-0.5 text-[10px]">
                      <Activity className="h-3 w-3" /> 实测探活
                    </ActionBtn>
                  </div>
                  <div className="space-y-1.5">
                    {bases.map((b) => {
                      const st = b.probe?.status || b.default_status || 'standby';
                      const ok = st === 'running' || st === 'cloud_ready';
                      return (
                        <div key={b.id} className="rounded-lg border border-slate-800 bg-[#0e1422] p-2 space-y-1 text-[11px]">
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-medium text-slate-100 truncate">{b.name}</span>
                            <StatusBadge status={ok ? 'ok' : st === 'standby' ? 'limited' : 'offline'} label={st} />
                          </div>
                          <div className="text-[10px] text-slate-400 truncate">{b.gpu_spec}</div>
                        </div>
                      );
                    })}
                  </div>

                  <div className="border-t border-slate-800 pt-2.5 space-y-2">
                    <div className="font-semibold text-slate-300">Google 创作平台快捷切号</div>
                    {platforms.slice(0, 5).map((p) => (
                      <div key={p.id} className="rounded-lg border border-slate-800 bg-[#0e1422] p-2 space-y-1.5 text-[11px]">
                        <div className="flex items-center justify-between gap-1">
                          <span className="font-medium text-slate-200 truncate">{p.name}</span>
                          <a href={p.url} target="_blank" rel="noreferrer" className="text-cyan-400 hover:text-cyan-200">
                            <ExternalLink className="h-3 w-3" />
                          </a>
                        </div>
                        <div className="flex items-center gap-1">
                          <select
                            value={platformDrafts[p.id] ?? p.active_account?.email ?? ''}
                            onChange={(e) => setPlatformDrafts((prev) => ({ ...prev, [p.id]: e.target.value }))}
                            className="min-w-0 flex-1 rounded border border-slate-700 bg-[#090d16] px-1.5 py-1 font-mono text-[10px] text-slate-200"
                          >
                            {switchOptions.map((opt) => (
                              <option key={opt.email} value={opt.email}>
                                {opt.email} [{opt.tier}]{opt.live ? ' ★' : ''}
                              </option>
                            ))}
                          </select>
                          <ActionBtn
                            loading={switchingPlatform === p.id}
                            onClick={() => handleSwitchPlatformAccount(p.id, platformDrafts[p.id] ?? p.active_account?.email)}
                            className="px-2 py-1 text-[10px]"
                          >
                            <ArrowRightLeft className="h-3 w-3" />
                          </ActionBtn>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
                {onNavigate && (
                  <div className="border-t border-slate-800 p-3">
                    <ActionBtn onClick={() => onNavigate('pools', 'google-media')} className="w-full justify-center">
                      <Database className="h-3.5 w-3.5" /> 去账号池中心管理 49 槽台账 & X 存档
                    </ActionBtn>
                  </div>
                )}
              </div>
            )}
          </aside>
        )}
      </div>
    </div>
  );
}

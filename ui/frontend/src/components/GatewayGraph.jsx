import React, { useState } from 'react';
import { Network } from 'lucide-react';

const SVG_W = 1160;
const SVG_H = 490;

const INFO = {
  entry: {
    title: 'WebUI / IDE / MCP Client',
    role: '用户与调用入口',
    service: '直接发起单聊、多标签智能体、群聊或外部 MCP 调用，绕开 Slack 中转限制。',
    upstream: 'Leishen UI (:8090) + Cursor / Codex / Antigravity MCP Client',
    peers: '直连 4 个独立 Web MCP Bridge (:8795–:8798) 与 WorkBuddy 网关 (:8046)。',
  },
  cg: {
    title: 'ChatGPT Web MCP Bridge',
    role: '独立协议桥接 (:8795)',
    service: '持久化多频道会话池，执行 Web 轮询、并发隔离与 DSH 工具闭环。',
    upstream: 'OpenAI ChatGPT Web (chatgpt.com)',
    peers: '消费 chatgpt-web 账号池 + 调用 DSH Tools (:8792)。',
  },
  gm: {
    title: 'Gemini Web MCP Bridge',
    role: '独立协议桥接 (:8796)',
    service: '持久化多频道会话池，支持 4 Neon / 模型切换与 DSH 闭环。',
    upstream: 'Google Gemini Web (gemini.google.com)',
    peers: '消费 gemini-web 账号池 + 调用 DSH Tools (:8792)。',
  },
  ds: {
    title: 'DeepSeek Web MCP Bridge',
    role: '独立协议桥接 (:8797)',
    service: '完全脱离 Slack，直接使用持久浏览器池提供 DeepSeek-R1 多频道 MCP 与 WebUI 单聊/群聊。',
    upstream: 'DeepSeek Web (chat.deepseek.com)',
    peers: '消费 deepseek-web 账号池 + 调用 DSH Tools (:8792)。',
  },
  gg: {
    title: 'Google AI Mode MCP Bridge',
    role: '独立协议桥接 (:8798)',
    service: '对接 Google 搜索 AI 模式 (google.com/search?udm=50)，共享 Gemini Google Cookie。',
    upstream: 'Google Search AI Mode (google.com/search?udm=50)',
    peers: '消费 google-web 账号池 + 调用 DSH Tools (:8792)。',
  },
  dsh: {
    title: 'DSH Tools 工具底座',
    role: '零 LLM 工具执行层 (:8792)',
    service: '提供文件、浏览器、代码执行等 133+ 工具，给所有 Web MCP Bridge 自动调用。',
    upstream: '本机 Node.js 服务 + MCP Servers',
    peers: '被 DSH Gateway / 4 个 MCP Bridge 并行调用。',
  },
  dshgw: {
    title: 'DSH Gateway',
    role: '工具网关 (:8791)',
    service: '统一管理 DSH 工具的访问入口、审计日志与权限边界。',
    upstream: '本机 DSH Tools (:8792)',
    peers: '连接 DSH Tools 与各 Bridge 工具调用。',
  },
  wbgw: {
    title: 'WorkBuddy Gateway',
    role: 'API 共享网关 (:8046)',
    service: 'V3 跨主机共享池，支持本机/Think16/雷神统一 OAuth 入池与额度调度。',
    upstream: 'WorkBuddy 服务 + Clash 多端口隔离',
    peers: '连接 workbuddy 账号池。',
  },
  poolCg: { title: 'chatgpt-web 池', role: '凭证调度', service: '保存 ChatGPT Web 会话与频道占用。', upstream: 'chatgpt.com', peers: '服务 :8795' },
  poolGm: { title: 'gemini-web 池', role: '凭证调度', service: '保存 Gemini Google 会话与 Tier 状态。', upstream: 'gemini.google.com', peers: '服务 :8796' },
  poolDs: { title: 'deepseek-web 池', role: '凭证调度', service: '保存 DeepSeek 浏览器 profile 与 storage_state。', upstream: 'chat.deepseek.com', peers: '服务 :8797' },
  poolGg: { title: 'google-web 池', role: '凭证调度', service: '独立 profile 隔离锁，支持一键从 gemini-web 同步 Google SSO Cookie。', upstream: 'google.com/search?udm=50', peers: '服务 :8798' },
  poolWb: { title: 'workbuddy 池', role: '凭证调度', service: 'WorkBuddy Token + 7 日积分追踪。', upstream: 'workbuddy.ai', peers: '服务 :8046' },
};

function statusOf(bridge) {
  return bridge?.online ? 'ok' : 'down';
}

function poolOnline(pools, name) {
  const p = (pools || []).find((x) => x.pool === name || x.name === name);
  if (!p) return false;
  if (typeof p.online === 'boolean') return p.online;
  const s = p.summary || {};
  return (s.valid || s.ok || s.active || 0) > 0;
}

function Edge({ id, d, status = 'ok', label }) {
  const color = status === 'ok' ? '#34d399' : status === 'warn' ? '#fbbf24' : '#64748b';
  return (
    <g>
      <path d={d} fill="none" stroke={color} strokeWidth="2.8" strokeLinecap="round" opacity="0.45" />
      <path d={d} fill="none" stroke={color} strokeWidth="1.8" strokeLinecap="round" className="gg-flow" />
      {label && (
        <text fontSize="9.5" fill="#64748b" textAnchor="middle">
          <textPath href={`#${id}`} startOffset="50%">{label}</textPath>
        </text>
      )}
    </g>
  );
}

function Node({ id, x, y, w, h, title, subtitle, tone = 'cyan', status = 'ok', onClick, onEnter, onLeave }) {
  const accent = tone === 'emerald' ? '#34d399' : tone === 'violet' ? '#a78bfa' : tone === 'amber' ? '#fbbf24' : '#22d3ee';
  const dot = status === 'ok' ? '#34d399' : status === 'warn' ? '#fbbf24' : '#64748b';
  return (
    <g transform={`translate(${x},${y})`} onClick={onClick} onMouseEnter={onEnter} onMouseLeave={onLeave} style={{ cursor: 'pointer' }}>
      <rect width={w} height={h} rx="11" fill="#0e1422" stroke={accent} strokeOpacity="0.45" strokeWidth="1.4" />
      <rect x="0" y="0" width="4" height={h} rx="2" fill={accent} />
      <circle cx={w - 14} cy="14" r="3.8" fill={dot} className={status === 'ok' ? 'gg-pulse' : ''} />
      <text x="13" y="20" fill="#e2e8f0" fontSize="12" fontWeight="600">{title}</text>
      <text x="13" y="38" fill="#94a3b8" fontSize="10">{subtitle}</text>
      <title>{INFO[id] ? `${INFO[id].title}\n${INFO[id].role}\n\n${INFO[id].service}` : ''}</title>
    </g>
  );
}

export default function GatewayGraph({ bridges, pools }) {
  const [hover, setHover] = useState(null);
  const [pinned, setPinned] = useState(null);
  const active = pinned || hover;
  const info = active ? INFO[active] : null;

  const stCg = statusOf(bridges?.chatgpt_mcp);
  const stGm = statusOf(bridges?.gemini_mcp);
  const stDs = statusOf(bridges?.deepseek_mcp);
  const stGg = statusOf(bridges?.google_mcp);
  const stDsh = statusOf(bridges?.dsh_tools);
  const stDshGw = statusOf(bridges?.dsh_gateway);
  const stWb = statusOf(bridges?.wb_gateway);

  const stPoolCg = poolOnline(pools, 'chatgpt-web') ? 'ok' : 'down';
  const stPoolGm = poolOnline(pools, 'gemini-web') ? 'ok' : 'down';
  const stPoolDs = poolOnline(pools, 'deepseek-web') ? 'ok' : 'down';
  const stPoolGg = poolOnline(pools, 'google-web') ? 'ok' : 'down';
  const stPoolWb = poolOnline(pools, 'workbuddy') ? 'ok' : 'down';

  return (
    <div className="rounded-xl border border-slate-800 bg-[#0e1422] p-4">
      <style>{`
        @keyframes ggDash { to { stroke-dashoffset: -32; } }
        @keyframes ggPulse { 0%,100% { opacity: .35; } 50% { opacity: 1; } }
        .gg-flow { stroke-dasharray: 7 9; animation: ggDash 1.3s linear infinite; }
        .gg-pulse { animation: ggPulse 1.8s ease-in-out infinite; }
      `}</style>
      <div className="flex items-center justify-between">
        <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-100"><Network className="h-4 w-4 text-cyan-400" /> MCP Web Bridge 4 通道动态拓扑图（无 Slack 依赖）</h3>
        <div className="flex items-center gap-3 text-[11px] text-slate-400">
          <span><span className="mr-1 inline-block h-2 w-2 rounded-full bg-emerald-400" />在线</span>
          <span><span className="mr-1 inline-block h-2 w-2 rounded-full bg-slate-500" />离线</span>
        </div>
      </div>

      <div className="mt-3 overflow-x-auto">
        <svg width={SVG_W} height={SVG_H} viewBox={`0 0 ${SVG_W} ${SVG_H}`} className="mx-auto">
          <defs>
            <path id="gg-1" d="M220 135 C300 135 300 66 370 66" />
            <path id="gg-2" d="M220 148 C300 148 300 124 370 124" />
            <path id="gg-3" d="M220 162 C300 162 300 182 370 182" />
            <path id="gg-4" d="M220 175 C300 175 300 240 370 240" />
            <path id="gg-u1" d="M750 66 C840 66 840 66 930 66" />
            <path id="gg-u2" d="M750 124 C840 124 840 124 930 124" />
            <path id="gg-u3" d="M750 182 C840 182 840 182 930 182" />
            <path id="gg-u4" d="M750 240 C840 240 840 240 930 240" />
            <path id="gg-d1" d="M560 266 C560 292 480 292 480 318" />
            <path id="gg-d2" d="M560 266 C560 292 670 292 670 318" />
          </defs>

          <text x="16" y="22" fill="#475569" fontSize="10">调用入口</text>
          <text x="370" y="22" fill="#475569" fontSize="10">独立 FastMCP Web Bridges (:8795–:8798)</text>
          <text x="930" y="22" fill="#475569" fontSize="10">官网网页端（实际推理）</text>
          <text x="16" y="422" fill="#475569" fontSize="10">账号池（凭证 / 额度）</text>

          <Edge id="gg-1" d="M220 135 C300 135 300 66 370 66" status={stCg} />
          <Edge id="gg-2" d="M220 148 C300 148 300 124 370 124" status={stGm} />
          <Edge id="gg-3" d="M220 162 C300 162 300 182 370 182" status={stDs} />
          <Edge id="gg-4" d="M220 175 C300 175 300 240 370 240" status={stGg} />
          <Edge id="gg-u1" d="M750 66 C840 66 840 66 930 66" status={stCg} label="Playwright" />
          <Edge id="gg-u2" d="M750 124 C840 124 840 124 930 124" status={stGm} label="Playwright" />
          <Edge id="gg-u3" d="M750 182 C840 182 840 182 930 182" status={stDs} label="Playwright" />
          <Edge id="gg-u4" d="M750 240 C840 240 840 240 930 240" status={stGg} label="udm=50" />
          <Edge id="gg-d1" d="M560 266 C560 292 480 292 480 318" status={stDsh} />
          <Edge id="gg-d2" d="M560 266 C560 292 670 292 670 318" status={stDshGw} />

          <Node id="entry" x={16} y={115} w={204} h={80} title="WebUI / MCP Clients" subtitle="单聊 · 群聊 · 外部 MCP" tone="violet" status="ok" onEnter={() => setHover('entry')} onLeave={() => setHover(null)} onClick={() => setPinned(pinned === 'entry' ? null : 'entry')} />
          <Node id="cg" x={370} y={40} w={380} h={52} title="ChatGPT Web MCP Bridge" subtitle="FastMCP · :8795 · state/" tone="cyan" status={stCg} onEnter={() => setHover('cg')} onLeave={() => setHover(null)} onClick={() => setPinned(pinned === 'cg' ? null : 'cg')} />
          <Node id="gm" x={370} y={98} w={380} h={52} title="Gemini Web MCP Bridge" subtitle="FastMCP · :8796 · state-gemini/" tone="cyan" status={stGm} onEnter={() => setHover('gm')} onLeave={() => setHover(null)} onClick={() => setPinned(pinned === 'gm' ? null : 'gm')} />
          <Node id="ds" x={370} y={156} w={380} h={52} title="DeepSeek Web MCP Bridge" subtitle="FastMCP · :8797 · state-deepseek/" tone="cyan" status={stDs} onEnter={() => setHover('ds')} onLeave={() => setHover(null)} onClick={() => setPinned(pinned === 'ds' ? null : 'ds')} />
          <Node id="gg" x={370} y={214} w={380} h={52} title="Google AI Mode MCP Bridge" subtitle="FastMCP · :8798 · state-google/" tone="cyan" status={stGg} onEnter={() => setHover('gg')} onLeave={() => setHover(null)} onClick={() => setPinned(pinned === 'gg' ? null : 'gg')} />

          <Node id="upCg" x={930} y={40} w={210} h={52} title="ChatGPT Web" subtitle="chatgpt.com" tone="emerald" status={stCg} />
          <Node id="upGm" x={930} y={98} w={210} h={52} title="Gemini Web" subtitle="gemini.google.com" tone="emerald" status={stGm} />
          <Node id="upDs" x={930} y={156} w={210} h={52} title="DeepSeek Web" subtitle="chat.deepseek.com" tone="emerald" status={stDs} />
          <Node id="upGg" x={930} y={214} w={210} h={52} title="Google Search AI Mode" subtitle="google.com/search?udm=50" tone="emerald" status={stGg} />

          <Node id="dsh" x={370} y={318} w={184} h={50} title="DSH Tools :8792" subtitle="133+ 零 LLM 工具" tone="amber" status={stDsh} onEnter={() => setHover('dsh')} onLeave={() => setHover(null)} onClick={() => setPinned(pinned === 'dsh' ? null : 'dsh')} />
          <Node id="dshgw" x={566} y={318} w={184} h={50} title="DSH Gateway :8791" subtitle="工具审计网关" tone="amber" status={stDshGw} onEnter={() => setHover('dshgw')} onLeave={() => setHover(null)} onClick={() => setPinned(pinned === 'dshgw' ? null : 'dshgw')} />
          <Node id="wbgw" x={930} y={318} w={210} h={50} title="WorkBuddy Gateway :8046" subtitle="V3 共享 API 池" tone="violet" status={stWb} onEnter={() => setHover('wbgw')} onLeave={() => setHover(null)} onClick={() => setPinned(pinned === 'wbgw' ? null : 'wbgw')} />

          <Node id="poolCg" x={16} y={432} w={210} h={46} title="chatgpt-web 池" subtitle="凭证 / 频道调度" tone="cyan" status={stPoolCg} onEnter={() => setHover('poolCg')} onLeave={() => setHover(null)} onClick={() => setPinned(pinned === 'poolCg' ? null : 'poolCg')} />
          <Node id="poolGm" x={242} y={432} w={210} h={46} title="gemini-web 池" subtitle="Google SSO 凭证池" tone="cyan" status={stPoolGm} onEnter={() => setHover('poolGm')} onLeave={() => setHover(null)} onClick={() => setPinned(pinned === 'poolGm' ? null : 'poolGm')} />
          <Node id="poolDs" x={468} y={432} w={210} h={46} title="deepseek-web 池" subtitle="DeepSeek 会话池" tone="cyan" status={stPoolDs} onEnter={() => setHover('poolDs')} onLeave={() => setHover(null)} onClick={() => setPinned(pinned === 'poolDs' ? null : 'poolDs')} />
          <Node id="poolGg" x={694} y={432} w={210} h={46} title="google-web 池" subtitle="独立 profile · 同步 Gemini" tone="cyan" status={stPoolGg} onEnter={() => setHover('poolGg')} onLeave={() => setHover(null)} onClick={() => setPinned(pinned === 'poolGg' ? null : 'poolGg')} />
          <Node id="poolWb" x={920} y={432} w={220} h={46} title="workbuddy 池" subtitle="Token + 7日积分" tone="violet" status={stPoolWb} onEnter={() => setHover('poolWb')} onLeave={() => setHover(null)} onClick={() => setPinned(pinned === 'poolWb' ? null : 'poolWb')} />
        </svg>
      </div>

      <div className="mt-2 min-h-[60px] rounded-lg border border-slate-800 bg-[#090d16] p-3 text-xs">
        {info ? (
          <div className="grid grid-cols-1 gap-1.5 md:grid-cols-2">
            <div><span className="text-slate-500">节点：</span><span className="font-semibold text-cyan-300">{info.title}</span> <span className="text-slate-500">({info.role})</span></div>
            <div><span className="text-slate-500">上游：</span><span className="text-slate-200">{info.upstream}</span></div>
            <div className="md:col-span-2"><span className="text-slate-500">服务：</span><span className="text-slate-200">{info.service}</span></div>
            <div className="md:col-span-2"><span className="text-slate-500">连接：</span><span className="text-slate-200">{info.peers}</span></div>
          </div>
        ) : (
          <div className="text-slate-500">把鼠标悬停或点击任意节点，查看各独立 MCP Bridge（:8795–:8798）、DSH 工具底座与账号池实时链路状态。</div>
        )}
      </div>
    </div>
  );
}

import React, { createContext, memo, useContext, useEffect, useId, useMemo, useState } from 'react';

const MentionCrownContext = createContext(null);

function MentionText({ children }) {
  const getCrownRole = useContext(MentionCrownContext);
  return injectBotMentions(children, getCrownRole);
}

function MarkdownCodeRenderer({ inline, className: cls, children, ...props }) {
  const getCrownRole = useContext(MentionCrownContext);
  const m = /language-([\w-]+)/.exec(cls || '');
  const lang = m ? m[1].toLowerCase() : '';
  const str = String(children || '');
  if (!inline && (m || str.includes('\n'))) {
    return <CodeBlock language={lang}>{children}</CodeBlock>;
  }
  const mentionOnly = str.trim().match(/^@([A-Za-z][A-Za-z0-9_-]{1,32})$/);
  if (mentionOnly) {
    const canon = resolveBotAvatarKey(mentionOnly[1]);
    if (canon) {
      return <BotMentionPill bot={mentionOnly[1]} label={`@${mentionOnly[1]}`} crownRole={typeof getCrownRole === 'function' ? getCrownRole(canon, mentionOnly[1]) : null} />;
    }
  }
  return (
    <code className="mx-0.5 rounded border border-slate-700/70 bg-slate-800/90 px-1.5 py-0.5 font-mono text-[11.5px] text-cyan-300" {...props}>
      {children}
    </code>
  );
}

const STATIC_MARKDOWN_COMPONENTS = {
  h1: ({ children }) => <h1 className="mt-3 mb-2 border-b border-slate-700/70 pb-1 text-base font-bold text-white"><MentionText>{children}</MentionText></h1>,
  h2: ({ children }) => <h2 className="mt-2.5 mb-1.5 border-b border-slate-800 pb-0.5 text-sm font-bold text-cyan-200"><MentionText>{children}</MentionText></h2>,
  h3: ({ children }) => <h3 className="mt-2 mb-1 text-[13px] font-bold text-emerald-200"><MentionText>{children}</MentionText></h3>,
  h4: ({ children }) => <h4 className="mt-1.5 mb-1 text-xs font-bold text-slate-200"><MentionText>{children}</MentionText></h4>,
  p: ({ children }) => <p className="my-1.5 leading-relaxed"><MentionText>{children}</MentionText></p>,
  ul: ({ children }) => <ul className="my-1.5 list-disc space-y-1 pl-5 text-slate-200">{children}</ul>,
  ol: ({ children }) => <ol className="my-1.5 list-decimal space-y-1 pl-5 text-slate-200">{children}</ol>,
  li: ({ children }) => <li className="leading-relaxed"><MentionText>{children}</MentionText></li>,
  strong: ({ children }) => <strong className="font-semibold text-white"><MentionText>{children}</MentionText></strong>,
  em: ({ children }) => <em className="italic text-slate-200"><MentionText>{children}</MentionText></em>,
  del: ({ children }) => <del className="text-slate-400"><MentionText>{children}</MentionText></del>,
  blockquote: ({ children }) => (
    <blockquote className="my-2 rounded-r-lg border-l-2 border-cyan-500/70 bg-slate-900/60 px-3 py-1.5 text-slate-300">
      <MentionText>{children}</MentionText>
    </blockquote>
  ),
  hr: () => <hr className="my-2.5 border-slate-800" />,
  a: ({ href, children }) => (
    <a href={href} target="_blank" rel="noreferrer" className="text-cyan-400 underline decoration-cyan-500/50 hover:text-cyan-300">
      <MentionText>{children}</MentionText>
    </a>
  ),
  table: ({ children }) => (
    <div className="my-2 overflow-x-auto rounded-lg border border-slate-700/80">
      <table className="w-full border-collapse text-left text-xs">{children}</table>
    </div>
  ),
  thead: ({ children }) => <thead className="bg-slate-900/90 text-slate-300">{children}</thead>,
  th: ({ children }) => <th className="border-b border-slate-700 px-2.5 py-1.5 font-semibold"><MentionText>{children}</MentionText></th>,
  td: ({ children }) => <td className="border-b border-slate-800/80 px-2.5 py-1.5 text-slate-200"><MentionText>{children}</MentionText></td>,
  code: MarkdownCodeRenderer,
  pre: ({ children }) => <>{children}</>,
};
const STATIC_REMARK_PLUGINS = [remarkGfm];
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Check, Clapperboard, Copy, GitBranch } from 'lucide-react';
import { BotMentionPill, resolveBotAvatarKey } from './BotAvatar';

const BOT_MENTION_RE = /(^|[^A-Za-z0-9_.%+-])@([A-Za-z][A-Za-z0-9_-]{1,32})(?![A-Za-z0-9_-]|\.[A-Za-z]{2,})/g;

function renderMentionText(str, getCrownRole) {
  if (!str || str.indexOf('@') === -1) return str;
  BOT_MENTION_RE.lastIndex = 0;
  let match;
  let lastIdx = 0;
  const parts = [];
  let hitIdx = 0;
  while ((match = BOT_MENTION_RE.exec(str)) !== null) {
    const prefix = match[1] || '';
    const rawName = match[2] || '';
    const canon = resolveBotAvatarKey(rawName);
    if (!canon) continue;
    const atStart = match.index + prefix.length;
    if (atStart > lastIdx) {
      parts.push(str.slice(lastIdx, atStart));
    }
    const role = typeof getCrownRole === 'function' ? getCrownRole(canon, rawName) : null;
    parts.push(
      <BotMentionPill
        key={`m_${hitIdx++}_${atStart}`}
        bot={rawName}
        label={`@${rawName}`}
        crownRole={role}
      />,
    );
    lastIdx = match.index + match[0].length;
  }
  if (!parts.length) return str;
  if (lastIdx < str.length) {
    parts.push(str.slice(lastIdx));
  }
  return parts;
}

function injectBotMentions(children, getCrownRole) {
  if (children === null || children === undefined || typeof children === 'boolean') return children;
  if (typeof children === 'string') return renderMentionText(children, getCrownRole);
  if (Array.isArray(children)) {
    let changed = false;
    const mapped = children.map((ch) => {
      if (typeof ch === 'string') {
        const res = renderMentionText(ch, getCrownRole);
        if (res !== ch) changed = true;
        return res;
      }
      return ch;
    });
    return changed ? mapped : children;
  }
  return children;
}

let mermaidPromise = null;
async function ensureMermaid() {
  if (!mermaidPromise) {
    mermaidPromise = import('mermaid').then((mod) => {
      const m = mod?.default || mod;
      m.initialize({
        startOnLoad: false,
        theme: 'dark',
        securityLevel: 'loose',
        fontFamily: 'ui-sans-serif, system-ui, sans-serif',
      });
      return m;
    });
  }
  return mermaidPromise;
}

export const MermaidDiagram = memo(function MermaidDiagram({ code }) {
  const rawId = useId().replace(/[^a-zA-Z0-9_-]/g, '');
  const [svg, setSvg] = useState('');
  const [err, setErr] = useState('');
  const [showRaw, setShowRaw] = useState(false);

  useEffect(() => {
    let alive = true;
    if (!code || !code.trim()) return undefined;
    const id = `mmd_${rawId}_${Math.floor(Math.random() * 1e6)}`;
    ensureMermaid()
      .then((m) => m.render(id, code.trim()))
      .then((res) => {
        if (alive) {
          setSvg(res?.svg || '');
          setErr('');
        }
      })
      .catch((e) => {
        if (alive) {
          setErr(String(e?.message || e || 'Mermaid parse error'));
          setSvg('');
        }
      });
    return () => {
      alive = false;
    };
  }, [code, rawId]);

  return (
    <div className="my-2 rounded-lg border border-violet-500/35 bg-[#070b13] p-2.5">
      <div className="mb-1.5 flex items-center justify-between text-[11px] text-violet-300">
        <span className="flex items-center gap-1.5 font-semibold">
          <GitBranch className="h-3.5 w-3.5" /> Mermaid 架构/流程图
        </span>
        <button
          type="button"
          onClick={() => setShowRaw((v) => !v)}
          className="rounded border border-slate-700 px-1.5 py-0.5 text-[10px] text-slate-300 hover:border-violet-400"
        >
          {showRaw ? '看渲染图' : '看源码'}
        </button>
      </div>
      {svg && !showRaw ? (
        <div
          className="overflow-x-auto [&_svg]:mx-auto [&_svg]:max-w-full"
          dangerouslySetInnerHTML={{ __html: svg }}
        />
      ) : (
        <pre className="overflow-x-auto whitespace-pre-wrap font-mono text-[11px] text-slate-300">
          {err && !showRaw ? `/* Mermaid 渲染回退: ${err} */\n` : ''}{code}
        </pre>
      )}
    </div>
  );
});

function CodeBlock({ language, children }) {
  const [copied, setCopied] = useState(false);
  const text = String(children || '').replace(/\n$/, '');

  if (language === 'mermaid') {
    return <MermaidDiagram code={text} />;
  }

  function copyCode() {
    navigator.clipboard?.writeText(text).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    }).catch(() => {});
  }

  function sendToStudio() {
    let payload = { prompt: text };
    try {
      const parsed = JSON.parse(text);
      if (parsed && typeof parsed === 'object') {
        const promptVal = parsed.visual_prompt || parsed.prompt || parsed.bgm_prompt || text;
        const rawEng = parsed.recommended_engine || parsed.engine || '';
        const eng = rawEng.includes('veo') || rawEng.includes('flow-video') ? 'flow-video'
          : rawEng.includes('h3') ? 'h3-gpu'
          : rawEng.includes('banana') || rawEng.includes('image') ? 'flow-image'
          : rawEng.includes('lyria') || rawEng.includes('music') ? 'flow-music'
          : rawEng;
        payload = {
          prompt: String(promptVal),
          engine: eng || undefined,
          aspect: parsed.aspect || undefined,
          duration_sec: parsed.duration_sec || (parsed.duration ? parseInt(String(parsed.duration), 10) : undefined),
        };
      }
    } catch {}
    window.dispatchEvent(new CustomEvent('agui:send-to-studio', { detail: payload }));
  }

  return (
    <div className="my-2 overflow-hidden rounded-lg border border-slate-700/80 bg-[#060911]">
      <div className="flex items-center justify-between border-b border-slate-800 bg-slate-900/70 px-3 py-1 text-[10px] text-slate-400">
        <span className="font-mono uppercase">{language || 'code'}</span>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={sendToStudio}
            title="将此脚本 / 提示词直接发送到 AI 创作工坊输入框"
            className="inline-flex items-center gap-1 rounded border border-cyan-500/35 bg-cyan-500/10 px-1.5 py-0.5 text-cyan-200 hover:bg-cyan-500/20"
          >
            <Clapperboard className="h-3 w-3" /> 发送到创作工坊
          </button>
          <button
            type="button"
            onClick={copyCode}
            className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-slate-300 hover:bg-slate-800"
          >
            {copied ? <><Check className="h-3 w-3 text-emerald-400" /> 已复制</> : <><Copy className="h-3 w-3" /> 复制</>}
          </button>
        </div>
      </div>
      <pre className="overflow-x-auto p-3 font-mono text-[11.5px] leading-relaxed text-slate-200">
        <code>{text}</code>
      </pre>
    </div>
  );
}

const COMPLEX_MD_RE = /(?:```|~~~|`[^`\n]+`|\*\*[^*\n]+\*\*|^#{1,6}\s|^\s*[-*+]\s|^\s*\d+\.\s|^\s*>\s|\[[^\]]+\]\([^)]+\)|^\|.+\|\s*$|@)/m;

const MarkdownContent = memo(function MarkdownContent({
  text = '',
  className = '',
  captain = '',
  formerCaptains = null,
}) {
  const cleaned = useMemo(() => {
    return String(text || '')
      .replace(/<agent_summary>[\s\S]*?<\/agent_summary>/gi, '')
      .trim();
  }, [text]);

  const isPlainFast = useMemo(() => cleaned.length > 0 && cleaned.length < 1200 && !COMPLEX_MD_RE.test(cleaned), [cleaned]);

  const formerListKey = Array.isArray(formerCaptains)
    ? formerCaptains.join('|')
    : formerCaptains instanceof Set
      ? [...formerCaptains].sort().join('|')
      : '';

  const getCrownRole = useMemo(() => {
    const capCanon = resolveBotAvatarKey(captain);
    const formerSet = new Set(
      formerListKey
        ? formerListKey.split('|').map((x) => resolveBotAvatarKey(x) || String(x || '').toLowerCase())
        : [],
    );
    return (canon, rawName) => {
      const k = canon || String(rawName || '').toLowerCase();
      if (capCanon && k === capCanon) return 'captain';
      if (k && formerSet.has(k)) return 'former';
      return null;
    };
  }, [captain, formerListKey]);

  if (!cleaned) return null;

  if (isPlainFast) {
    return (
      <div className={`markdown-body whitespace-pre-wrap text-[13px] leading-relaxed text-slate-100 break-words ${className}`}>
        {cleaned}
      </div>
    );
  }

  return (
    <MentionCrownContext.Provider value={getCrownRole}>
      <div className={`markdown-body text-[13px] leading-relaxed text-slate-100 break-words ${className}`}>
        <ReactMarkdown remarkPlugins={STATIC_REMARK_PLUGINS} components={STATIC_MARKDOWN_COMPONENTS}>
          {cleaned}
        </ReactMarkdown>
      </div>
    </MentionCrownContext.Provider>
  );
}, (prev, next) => {
  if (prev.text !== next.text || prev.className !== next.className || prev.captain !== next.captain) return false;
  const pk = Array.isArray(prev.formerCaptains) ? prev.formerCaptains.join('|') : (prev.formerCaptains instanceof Set ? [...prev.formerCaptains].sort().join('|') : '');
  const nk = Array.isArray(next.formerCaptains) ? next.formerCaptains.join('|') : (next.formerCaptains instanceof Set ? [...next.formerCaptains].sort().join('|') : '');
  return pk === nk;
});

export default MarkdownContent;

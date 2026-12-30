import React, { useState } from 'react';
import { Bot, Crown, Shield, User, Users } from 'lucide-react';

const AVATAR_ALIAS = {
  antigravity: 'antigravity',
  agy: 'antigravity',
  cursor: 'cursor',
  cursoracp: 'cursor',
  'cursor-acp': 'cursor',
  claude: 'claude',
  chatgpt: 'chatgpt',
  codex: 'chatgpt',
  'chatgpt-codex-new': 'chatgpt',
  'chatgpt-codex': 'chatgpt',
  geminiweb: 'geminiweb',
  'gemini-web': 'geminiweb',
  gemini_web: 'geminiweb',
  gemini: 'geminiweb',
  chatgptweb: 'chatgptweb',
  'chatgpt-web': 'chatgptweb',
  chatgpt_web: 'chatgptweb',
  gptweb: 'chatgptweb',
  deepseekweb: 'deepseekweb',
  'deepseek-web': 'deepseekweb',
  deepseek_web: 'deepseekweb',
  deepseek: 'deepseekweb',
  googleweb: 'googleweb',
  'google-web': 'googleweb',
  google_web: 'googleweb',
  'google-ai': 'googleweb',
  google: 'googleweb',
  workbuddy: 'workbuddy',
  'workbuddy-ai': 'workbuddy',
  codebuddy: 'workbuddy',
  wb: 'workbuddy',
};

const MENTION_CHIP_TONES = {
  antigravity: 'border-sky-500/45 bg-sky-500/15 text-sky-200',
  cursor: 'border-slate-500/50 bg-slate-700/40 text-slate-100',
  claude: 'border-amber-500/45 bg-amber-500/15 text-amber-200',
  chatgpt: 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200',
  geminiweb: 'border-violet-500/45 bg-violet-500/15 text-violet-200',
  chatgptweb: 'border-teal-500/45 bg-teal-500/15 text-teal-200',
  deepseekweb: 'border-blue-500/50 bg-blue-500/15 text-blue-200',
  googleweb: 'border-emerald-400/45 bg-sky-500/15 text-sky-100',
  workbuddy: 'border-cyan-500/45 bg-cyan-500/15 text-cyan-200',
  human: 'border-cyan-500/40 bg-cyan-500/10 text-cyan-200',
  system: 'border-amber-500/40 bg-amber-500/10 text-amber-200',
  all: 'border-cyan-400/50 bg-cyan-500/15 text-cyan-200',
};

export function resolveBotAvatarKey(raw = '') {
  const low = String(raw || '').trim().toLowerCase();
  if (!low) return '';
  if (low === 'human' || low === 'system' || low === 'all') return low;
  return AVATAR_ALIAS[low] || '';
}

const COLOR_FALLBACK = {
  antigravity: 'from-sky-500 to-indigo-600',
  cursor: 'from-slate-600 to-zinc-800',
  claude: 'from-amber-500 to-orange-600',
  chatgpt: 'from-emerald-500 to-teal-700',
  geminiweb: 'from-blue-500 to-violet-600',
  chatgptweb: 'from-teal-500 to-emerald-700',
  deepseekweb: 'from-blue-600 to-indigo-700',
  googleweb: 'from-sky-500 to-emerald-600',
  workbuddy: 'from-cyan-500 to-blue-600',
};

const SIZE_CLS = {
  xs: 'h-4 w-4 rounded',
  sm: 'h-5 w-5 rounded-md',
  md: 'h-7 w-7 rounded-lg',
  lg: 'h-9 w-9 rounded-xl',
};

const CROWN_BADGE_CLS = {
  xs: '-top-1 -right-1 h-3 w-3',
  sm: '-top-1 -right-1 h-3.5 w-3.5',
  md: '-top-1.5 -right-1.5 h-4 w-4',
  lg: '-top-1.5 -right-1.5 h-4 w-4',
};

const CROWN_ICON_CLS = {
  xs: 'h-2 w-2',
  sm: 'h-2.5 w-2.5',
  md: 'h-2.5 w-2.5',
  lg: 'h-3 w-3',
};

export default function BotAvatar({ bot = '', size = 'md', crownRole = null, className = '' }) {
  const [imgErr, setImgErr] = useState(false);
  const sz = SIZE_CLS[size] || SIZE_CLS.md;
  const low = String(bot || '').trim().toLowerCase();

  if (low === 'human') {
    return (
      <span className={`inline-flex shrink-0 items-center justify-center bg-cyan-500/20 text-cyan-300 ring-1 ring-cyan-500/40 ${sz} ${className}`}>
        <User className="h-[65%] w-[65%]" />
      </span>
    );
  }
  if (low === 'system') {
    return (
      <span className={`inline-flex shrink-0 items-center justify-center bg-amber-500/20 text-amber-300 ring-1 ring-amber-500/40 ${sz} ${className}`}>
        <Shield className="h-[65%] w-[65%]" />
      </span>
    );
  }

  const isCaptain = crownRole === 'captain';
  const isFormer = crownRole === 'former';
  const ringCls = isCaptain
    ? 'ring-2 ring-amber-400 shadow-[0_0_8px_rgba(251,191,36,0.45)]'
    : isFormer
      ? 'grayscale opacity-75 ring-2 ring-slate-400/80'
      : 'ring-1 ring-white/15 shadow-sm';

  const canon = AVATAR_ALIAS[low];
  let coreEl;
  if (canon && !imgErr) {
    coreEl = (
      <img
        src={`/avatars/${canon}.png`}
        alt={bot}
        title={isCaptain ? `${bot}（现任队长）` : isFormer ? `${bot}（前队长）` : bot}
        onError={() => setImgErr(true)}
        className={`inline-block shrink-0 bg-slate-900 object-cover ${ringCls} ${sz} ${isCaptain || isFormer ? '' : className}`}
      />
    );
  } else {
    const grad = COLOR_FALLBACK[canon] || 'from-slate-600 to-slate-800';
    coreEl = (
      <span
        title={isCaptain ? `${bot}（现任队长）` : isFormer ? `${bot}（前队长）` : bot}
        className={`inline-flex shrink-0 items-center justify-center bg-gradient-to-br ${grad} text-[10px] font-bold uppercase text-white ${ringCls} ${sz} ${isCaptain || isFormer ? '' : className}`}
      >
        {low ? low.slice(0, 2) : <Bot className="h-3 w-3" />}
      </span>
    );
  }

  if (!isCaptain && !isFormer) {
    return coreEl;
  }

  const badgeSz = CROWN_BADGE_CLS[size] || CROWN_BADGE_CLS.md;
  const iconSz = CROWN_ICON_CLS[size] || CROWN_ICON_CLS.md;
  return (
    <span
      className={`relative inline-flex shrink-0 items-center justify-center ${className}`}
      data-crown-role={crownRole}
      title={isCaptain ? `${bot} · 现任队长` : `${bot} · 前队长`}
    >
      {coreEl}
      <span
        className={`pointer-events-none absolute flex items-center justify-center rounded-full border border-slate-950 shadow-sm ${badgeSz} ${
          isCaptain ? 'bg-amber-400 text-slate-950' : 'bg-slate-500 text-slate-100'
        }`}
      >
        <Crown className={`${iconSz} fill-current`} />
      </span>
    </span>
  );
}

export function BotMentionPill({
  bot = '',
  label = '',
  crownRole = null,
  prefix = '',
  suffix = '',
  className = '',
}) {
  const canon = resolveBotAvatarKey(bot);
  const tone = MENTION_CHIP_TONES[canon] || 'border-slate-600/60 bg-slate-800/75 text-slate-200';
  const txt = label || (bot ? `@${bot}` : '');
  const capRing = crownRole === 'captain'
    ? 'ring-1 ring-amber-400/50'
    : crownRole === 'former'
      ? 'opacity-85'
      : '';

  return (
    <span
      className={`mx-0.5 inline-flex items-center gap-1 rounded-md border px-1.5 py-[1px] align-baseline font-mono text-[11.5px] font-semibold leading-tight shadow-sm ${tone} ${capRing} ${className}`}
      title={crownRole === 'captain' ? `${txt} · 现任队长` : crownRole === 'former' ? `${txt} · 前队长` : txt}
    >
      {prefix}
      <span>{txt}</span>
      {canon === 'all' ? (
        <Users className="h-3.5 w-3.5 shrink-0 text-cyan-300" />
      ) : (
        <BotAvatar bot={canon || bot} size="xs" crownRole={crownRole} />
      )}
      {suffix}
    </span>
  );
}

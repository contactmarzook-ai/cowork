/** v2.7 (SPEC §38): pure helpers for web scraping, online code help, desktop control and Teams chat settings. */
import type { OnlineHelpMode, TeamsChatState } from '../api/types';

/** Regulator and market sites with ready-made start pages (mirrors tools/web.py PRESETS). */
export const WEB_PRESETS: { id: string; label: string; domain: string }[] = [
  { id: 'sebi', label: 'SEBI', domain: 'sebi.gov.in' },
  { id: 'rbi', label: 'RBI', domain: 'rbi.org.in' },
  { id: 'nse', label: 'NSE', domain: 'nseindia.com' },
  { id: 'bse', label: 'BSE', domain: 'bseindia.com' },
  { id: 'mca', label: 'MCA', domain: 'mca.gov.in' },
  { id: 'irdai', label: 'IRDAI', domain: 'irdai.gov.in' },
  { id: 'pfrda', label: 'PFRDA', domain: 'pfrda.org.in' },
  { id: 'egazette', label: 'e-Gazette', domain: 'egazette.gov.in' },
  { id: 'pib', label: 'PIB', domain: 'pib.gov.in' },
];

export function togglePreset(list: string[], id: string, on: boolean): string[] {
  const s = new Set(list);
  if (on) s.add(id);
  else s.delete(id);
  return WEB_PRESETS.map((p) => p.id).filter((p) => s.has(p));
}

/** Google Programmable Search engine IDs are short tokens like "0123456789abcdef0:abc123xyz". */
export function cxProblem(cx: string): string | null {
  const v = cx.trim();
  if (!v) return 'Paste the search engine ID (cx) from Programmable Search';
  return /^[A-Za-z0-9:_-]{5,100}$/.test(v) ? null : 'That does not look like a search engine ID';
}

/** Program names as the backend stores them: lower case, ending in .exe, de-duplicated, sorted. */
export function parseApps(text: string): string[] {
  const out = new Set<string>();
  for (const raw of text.split(/[\n,;]+/)) {
    let a = raw.trim().toLowerCase();
    if (!a) continue;
    a = a.split(/[\\/]/).pop() ?? a;
    if (!a.endsWith('.exe')) a += '.exe';
    out.add(a);
  }
  return [...out].sort();
}

export function appsProblem(apps: string[]): string | null {
  const bad = apps.find((a) => !/^[a-z0-9 _.-]{1,80}$/.test(a));
  return bad ? `"${bad}" is not a program name (like excel.exe)` : null;
}

export const ONLINE_HELP_LABEL: Record<OnlineHelpMode, string> = {
  off: 'Off — only the local model writes code',
  ask: 'Ask me first (shows exactly what is sent)',
  auto: 'Automatically when the local code fails',
};

/** The chat message the "Not what I wanted" button sends (SPEC §38.2). */
export function betterCodeRequest(problem: string): string {
  const p = problem.trim();
  return `Ask the online model for better code: the last Python result is not what I wanted${p ? ` — ${p}` : ''}. Use the same input files.`;
}

/** One status line for Settings → Teams chat. */
export function teamsChatStatus(st: TeamsChatState | null): { text: string; tone: 'ok' | 'bad' | 'idle' } {
  if (!st) return { text: 'Loading…', tone: 'idle' };
  if (!st.enabled) return { text: 'Off', tone: 'idle' };
  if (st.last_error) return { text: `Problem: ${st.last_error}`, tone: 'bad' };
  if (!st.ready) return { text: st.problem ?? 'Not ready', tone: 'bad' };
  if (st.waiting) return { text: `Waiting for your answer in Teams: ${st.waiting}`, tone: 'ok' };
  if (st.running) return { text: 'Working on a request from Teams…', tone: 'ok' };
  return { text: `Listening in “${st.chat_label || 'the chosen chat'}”`, tone: 'ok' };
}

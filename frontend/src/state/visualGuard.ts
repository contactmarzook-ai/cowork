/** v2.10 (SPEC §42.6): pure helpers for the Electron shell's visual-control guard (bundled into electron/main.ts
 *  and unit tested here): the double-Esc detector and the floating badge's page. */

export const DOUBLE_ESC_MS = 600;
export const VISUAL_POLL_MS = 1000;
/** The badge's Stop link navigates here (a .invalid name never resolves); the shell catches the navigation in
 *  will-navigate, refuses it and aborts — no script runs in the badge. */
export const STOP_URL = 'https://stardesk.invalid/visual-stop';

/** Stop is clickable only when no session drives desktop apps: the desktop runner clicks with the real mouse, and a
 *  clickable badge on top of a target would take that click. Desktop runs keep Esc twice and the corner fail-safe. */
export function badgeClickable(sessions: { kinds?: string[] }[] | undefined): boolean {
  return !(sessions ?? []).some((s) => (s.kinds ?? []).includes('desktop'));
}

/** Returns ``press()``: true on the second press within ``windowMs`` of the first (then it starts over). */
export function createDoublePress(windowMs = DOUBLE_ESC_MS, now: () => number = Date.now): () => boolean {
  let last = -Infinity;
  return () => {
    const t = now();
    if (t - last <= windowMs) {
      last = -Infinity;
      return true;
    }
    last = t;
    return false;
  };
}

function esc(s: string): string {
  return s.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]!);
}

/** The badge window's whole page: static text and an optional Stop link, no script (loaded as a data: URL). */
export function badgeHtml(text: string, stopping = false, stop = false): string {
  const body = stopping ? 'Stopping visual control…' : text;
  const link = stop && !stopping ? `<a class="s" href="${STOP_URL}" title="Stop visual control now">Stop</a>` : '';
  return (
    '<!doctype html><html><head><meta charset="utf-8">' +
    `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">` +
    '<style>html,body{margin:0;background:transparent;overflow:hidden;font:600 13px "Segoe UI",system-ui,sans-serif}' +
    '.b{display:flex;align-items:center;gap:8px;margin:4px;padding:8px 14px;border-radius:999px;color:#1f1300;' +
    'background:#f5b301;box-shadow:0 0 0 3px rgba(245,179,1,.35),0 4px 14px rgba(0,0,0,.25);white-space:nowrap}' +
    '.d{width:9px;height:9px;border-radius:50%;background:#b91c1c;animation:p 1s infinite}' +
    '.s{margin-left:6px;padding:3px 12px;border-radius:999px;background:#7f1d1d;color:#fff;text-decoration:none;cursor:pointer}' +
    '.s:hover{background:#991b1b}' +
    '@keyframes p{50%{opacity:.25}}</style></head>' +
    `<body><div class="b" role="status"><span class="d"></span>${esc(body)}${link}</div></body></html>`
  );
}

export const SLOW_MO_CHOICES: { ms: number; label: string }[] = [
  { ms: 0, label: 'Off' },
  { ms: 250, label: '250 ms (default)' },
  { ms: 500, label: '500 ms' },
  { ms: 1000, label: '1 s' },
];

/** Settings → Visual mode values with their defaults (older configs have no ``visual`` block). */
export function visualSettings(s: { visual?: { enabled?: boolean; slow_mo?: number; browser_path?: string } } | null | undefined) {
  const v = s?.visual ?? {};
  return { enabled: v.enabled !== false, slow_mo: typeof v.slow_mo === 'number' ? v.slow_mo : 250, browser_path: v.browser_path ?? '' };
}

export function badgeUrl(text: string, stopping = false, stop = false): string {
  return 'data:text/html;charset=utf-8,' + encodeURIComponent(badgeHtml(text, stopping, stop));
}

/** v2.10 (SPEC §42.6): pure helpers for the Electron shell's visual-control guard (bundled into electron/main.ts
 *  and unit tested here): the double-Esc detector and the floating badge's page. */

export const DOUBLE_ESC_MS = 600;
export const VISUAL_POLL_MS = 1000;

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

/** The badge window's whole page: static text, no script (loaded as a data: URL). */
export function badgeHtml(text: string, stopping = false): string {
  const body = stopping ? 'Stopping visual control…' : text;
  return (
    '<!doctype html><html><head><meta charset="utf-8">' +
    `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">` +
    '<style>html,body{margin:0;background:transparent;overflow:hidden;font:600 13px "Segoe UI",system-ui,sans-serif}' +
    '.b{display:flex;align-items:center;gap:8px;margin:4px;padding:8px 14px;border-radius:999px;color:#1f1300;' +
    'background:#f5b301;box-shadow:0 0 0 3px rgba(245,179,1,.35),0 4px 14px rgba(0,0,0,.25);white-space:nowrap}' +
    '.d{width:9px;height:9px;border-radius:50%;background:#b91c1c;animation:p 1s infinite}' +
    '@keyframes p{50%{opacity:.25}}</style></head>' +
    `<body><div class="b" role="status"><span class="d"></span>${esc(body)}</div></body></html>`
  );
}

export function badgeUrl(text: string, stopping = false): string {
  return 'data:text/html;charset=utf-8,' + encodeURIComponent(badgeHtml(text, stopping));
}

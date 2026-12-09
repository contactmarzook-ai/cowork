/** v2.3 connected features (SPEC §34): pure helpers for the Settings → Connected section. */

/** Normalise what the user typed into the allow-list box: one domain per entry, no scheme/path/port, lower case. */
export function parseDomains(text: string): string[] {
  const out = new Set<string>();
  for (const raw of text.split(/[\s,;]+/)) {
    let d = raw.trim().toLowerCase();
    if (!d) continue;
    d = d.replace(/^https?:\/\//, '').split('/')[0].split(':')[0].replace(/\.$/, '');
    if (d.startsWith('*.')) d = d.slice(2);
    if (d) out.add(d);
  }
  return [...out].sort();
}

const DOMAIN = /^[a-z0-9]([a-z0-9-]{0,62})(\.[a-z0-9]([a-z0-9-]{0,62}))*$/;

export function domainProblem(domains: string[]): string | null {
  const bad = domains.find((d) => !DOMAIN.test(d));
  return bad ? `"${bad}" is not a domain name` : null;
}

export function searchUrlProblem(url: string): string | null {
  if (!url.trim()) return null;
  if (!/^https?:\/\//i.test(url.trim())) return 'Start the address with https://';
  if (!url.includes('{q}')) return 'Put {q} where the search words go';
  return null;
}

/** Is the search page's host on the allow-list? (the backend refuses it otherwise) */
export function searchHostAllowed(url: string, domains: string[]): boolean {
  const m = /^https?:\/\/([^/:?#]+)/i.exec(url.trim());
  if (!m) return false;
  const host = m[1].toLowerCase();
  return domains.some((d) => host === d || host.endsWith('.' + d));
}

export type ConnectedBadge = { label: string; tone: 'off' | 'waiting' | 'on' };

/** One status line per feature: offline beats everything, then the switch, then sign-in. */
export function badge(opts: { online: boolean; enabled: boolean; needsSignIn?: boolean; signedIn?: boolean }): ConnectedBadge {
  if (!opts.enabled) return { label: 'Off', tone: 'off' };
  if (!opts.online) return { label: 'Online mode only', tone: 'off' };
  if (opts.needsSignIn && !opts.signedIn) return { label: 'Sign in needed', tone: 'waiting' };
  return { label: 'On', tone: 'on' };
}

/** Seconds left on a device code, as "m:ss". */
export function countdown(expiresAt: number, now: number): string {
  const s = Math.max(0, Math.round((expiresAt - now) / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

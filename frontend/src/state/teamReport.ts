/** v2.5 team reporting (SPEC §36): pure helpers for Settings → Team reporting. */
import type { TeamReportState } from '../api/types';

export const TEAM_SOURCES: { id: string; label: string }[] = [
  { id: 'schedule', label: 'Schedules' },
  { id: 'hot_folder', label: 'Hot folders' },
  { id: 'email_trigger', label: 'Email triggers' },
  { id: 'flow', label: 'Flows' },
  { id: 'skill', label: 'Skill runs (▶ Run)' },
];

const WORKFLOW = ['.logic.azure.com', '.powerplatform.com', '.powerautomate.com'];

/** Mirrors core/team_report.url_kind: why the pasted address will be refused, or null. */
export function webhookProblem(url: string): string | null {
  const u = url.trim();
  if (!u) return 'Paste the webhook address';
  let p: URL;
  try {
    p = new URL(u);
  } catch {
    return 'This is not a web address';
  }
  const host = p.hostname.toLowerCase();
  if (host === 'localhost' || host === '127.0.0.1') return null;
  if (p.protocol !== 'https:') return 'The webhook address must start with https://';
  if (host.endsWith('.webhook.office.com') || (host === 'outlook.office.com' && p.pathname.startsWith('/webhook'))) return null;
  if (WORKFLOW.some((w) => host.endsWith(w))) return null;
  return 'This is not a Teams webhook address';
}

export function webhookKindLabel(kind: TeamReportState['kind']): string {
  return kind === 'workflow' ? 'Teams Workflows (Adaptive Card)' : kind === 'legacy' ? 'Incoming Webhook (legacy)' : '';
}

/** "Last sent 09:41 ✓" / "Last try failed: HTTP 404 …" / "Nothing sent yet". */
export function lastDelivery(s: Pick<TeamReportState, 'last' | 'queued'>): { text: string; tone: 'ok' | 'bad' | 'idle' } {
  const q = s.queued ? ` · ${s.queued} waiting to send` : '';
  if (!s.last) return { text: `Nothing sent yet${q}`, tone: 'idle' };
  const at = new Date(s.last.at);
  const when = isNaN(at.getTime()) ? s.last.at : at.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  if (s.last.ok) return { text: `Last sent ${when} ✓ (${s.last.count} report${s.last.count === 1 ? '' : 's'})${q}`, tone: 'ok' };
  return { text: `Last try ${when} failed: ${s.last.error ?? 'unknown error'}${q}`, tone: 'bad' };
}

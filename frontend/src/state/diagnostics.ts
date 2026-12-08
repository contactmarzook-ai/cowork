import type { AuditFilters, AuditRow, DoctorCheck } from '../api/types';

/** Display labels and badge colours for the audit log and Doctor (SPEC §24.5). */
export const SOURCE_LABEL: Record<string, string> = {
  chat: 'Chat',
  quick_prompt: 'Quick-Prompt',
  skill: 'Skill',
  schedule: 'Schedule',
  hot_folder: 'Hot folder',
  email_trigger: 'Email trigger',
  mcp: 'MCP tool',
  flow: 'Flow',
};

export const APPROVAL_BADGE: Record<AuditRow['approval_status'], { label: string; cls: string }> = {
  auto: { label: 'auto', cls: 'bg-slate-100 text-slate-600' },
  approved: { label: 'approved', cls: 'bg-indigo-100 text-indigo-700' },
  edited: { label: 'edited', cls: 'bg-amber-100 text-amber-800' },
  rejected: { label: 'rejected', cls: 'bg-red-100 text-red-700' },
};

export const STATUS_BADGE: Record<DoctorCheck['status'], { label: string; cls: string; dot: string }> = {
  ok: { label: 'OK', cls: 'bg-emerald-100 text-emerald-800', dot: 'bg-emerald-500' },
  warn: { label: 'Check', cls: 'bg-amber-100 text-amber-800', dot: 'bg-amber-500' },
  fail: { label: 'Problem', cls: 'bg-red-100 text-red-700', dot: 'bg-red-500' },
};

export const FIX_LABEL: Record<string, string> = {
  restart_llama: 'Restart engine',
  clean_partial_downloads: 'Remove leftovers',
  clear_stuck_runs: 'Unlock runs',
  lower_ctx_size: 'Use less memory',
  prune_old_backups: 'Clean old backups',
};

/** 850 ms → "850 ms", 12 400 → "12.4 s", 125 000 → "2 min 5 s". */
export function fmtMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return '—';
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`;
  const m = Math.floor(ms / 60_000);
  return `${m} min ${Math.round((ms % 60_000) / 1000)} s`;
}

/** Seconds of uptime → "45 s", "12 min", "3 h 05 min", "2 d 4 h". */
export function fmtUptime(s: number): string {
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ${String(Math.floor((s % 3600) / 60)).padStart(2, '0')} min`;
  return `${Math.floor(s / 86400)} d ${Math.floor((s % 86400) / 3600)} h`;
}

/** 1536 MB → "1.5 GB", 512.3 → "512 MB". */
export function fmtMb(mb: number | null | undefined): string {
  if (mb === null || mb === undefined) return '—';
  return mb >= 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${Math.round(mb)} MB`;
}

/** The filters that are actually set (empty strings dropped) — what goes on the URL. */
export function activeFilters(f: AuditFilters): AuditFilters {
  return Object.fromEntries(Object.entries(f).filter(([, v]) => v !== undefined && String(v).trim() !== '')) as AuditFilters;
}

/** "Showing 51–100 of 230". */
export function pageLabel(offset: number, count: number, total: number): string {
  if (!total) return 'No entries';
  return `Showing ${offset + 1}–${offset + count} of ${total}`;
}

/** The worst status across checks (what the section header shows). */
export function worstStatus(checks: DoctorCheck[]): DoctorCheck['status'] {
  if (checks.some((c) => c.status === 'fail')) return 'fail';
  if (checks.some((c) => c.status === 'warn')) return 'warn';
  return 'ok';
}

/** "8 Dec 17:31" (this year) or "8 Dec 2025" — compact time for the audit table. */
export function fmtShort(iso: string, now: Date = new Date()): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const day = d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
  if (d.getFullYear() !== now.getFullYear()) return `${day} ${d.getFullYear()}`;
  return `${day} ${d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', hour12: false })}`;
}

/** The engine RAM tile when no engine process is running. */
export function engineLabel(state: string | null | undefined, mode?: string): string {
  if (mode === 'cloud') return 'Online mode';
  switch (state) {
    case 'no_model':
      return 'No model';
    case 'sleeping':
      return 'Asleep';
    case 'starting':
      return 'Starting…';
    case 'mock':
      return 'Demo';
    case 'error':
      return 'Error';
    default:
      return 'Not running';
  }
}

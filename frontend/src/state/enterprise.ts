/** v2.4 enterprise (SPEC §35): pure helpers for Group Policy locks, offline updates and the quality test set. */
import type { PolicyState, QualityStatus, UpdateListing } from '../api/types';

/** Is a dotted settings key (or anything above / below it) set by Group Policy? Mirrors core/policy.Policy.locked. */
export function isLocked(policy: PolicyState | null | undefined, key: string): boolean {
  if (!policy?.active) return false;
  return policy.locked.some((k) => k === key || k.startsWith(key + '.') || key.startsWith(k + '.'));
}

const NAMES: Record<string, string> = {
  'llm.mode': 'AI mode',
  'hitl.tier2_requires_approval': 'Ask before edits',
  'pii.mode': 'Privacy guard',
  'code_runner.enabled': 'Code runner',
  'web.enabled': 'Web access',
  'web.allowed_domains': 'Web sites allowed',
  'connectors.m365.enabled': 'Microsoft 365',
  'connectors.google.enabled': 'Google Drive',
  'connectors.m365.client_id': 'Microsoft 365 app ID',
  'connectors.m365.tenant': 'Microsoft 365 tenant',
  'connectors.google.client_id': 'Google app ID',
  'connectors.google.client_secret': 'Google app secret',
  'mcp.allow_remote': 'Remote external tools',
  'helpers.enabled': 'Parallel helpers',
  'updates.folder': 'Update folder',
  'updates.public_keys': 'Update signing keys',
  'updates.allow_unsigned': 'Unsigned updates',
};

/** Human names of what IT manages, for the "Managed by your organisation" banner. */
export function lockedNames(policy: PolicyState | null | undefined): string[] {
  if (!policy?.active) return [];
  const out = policy.locked.map((k) => NAMES[k] ?? k);
  if (policy.folders.length) out.push(policy.restrict_folders ? 'Approved folders (only these)' : 'Approved folders');
  if (policy.allowed_providers) out.push('Online providers');
  return [...new Set(out)];
}

/** Compare dotted versions ("2.10.0" > "2.9.1"). */
export function compareVersions(a: string, b: string): number {
  const pa = a.split(/[.-]/).map((x) => parseInt(x, 10) || 0);
  const pb = b.split(/[.-]/).map((x) => parseInt(x, 10) || 0);
  for (let i = 0; i < Math.max(pa.length, pb.length); i++) {
    const d = (pa[i] ?? 0) - (pb[i] ?? 0);
    if (d) return d < 0 ? -1 : 1;
  }
  return 0;
}

export function updateHeadline(l: UpdateListing | null): string {
  if (!l) return 'Checking…';
  if (l.available && compareVersions(l.available.version, l.current) > 0) {
    return `Version ${l.available.version} is ready to install (${l.available.signed ? 'signed' : 'unsigned'})`;
  }
  return `Star Desk ${l.current} is up to date${l.folder ? '' : ' (no update folder set)'}`;
}

export function formatSize(bytes: number): string {
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
  if (bytes >= 1024 ** 2) return `${Math.round(bytes / 1024 ** 2)} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

export function qualityProgress(s: QualityStatus | null): number {
  if (!s?.running || !s.total) return 0;
  return Math.min(100, Math.round((s.done / s.total) * 100));
}

/** Colour band for a score: ≥ 85 good, ≥ 60 fair, below that poor. */
export function scoreTone(score: number): 'good' | 'fair' | 'poor' {
  return score >= 85 ? 'good' : score >= 60 ? 'fair' : 'poor';
}

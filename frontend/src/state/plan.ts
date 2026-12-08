import type { ChecklistStep, Deliverable, StepEffect } from '../api/types';

/** Plan → do → check + whole-task preview helpers (SPEC §31). */

export const EFFECT_LABEL: Record<StepEffect, string> = {
  read: 'Reads',
  create: 'Creates',
  overwrite: 'Changes',
  move: 'Moves',
  delete: 'Deletes',
  email: 'Email',
  office: 'Open Office file',
};

export const RISKY_EFFECTS: string[] = ['overwrite', 'move', 'delete', 'email', 'office'];

export function effectLabel(e: string): string {
  return (EFFECT_LABEL as Record<string, string>)[e] ?? e;
}

/** "2/4 steps checked" — how far a plan has got. */
export function checklistProgress(steps: Pick<ChecklistStep, 'status'>[]): { done: number; total: number; failed: boolean } {
  return {
    done: steps.filter((s) => s.status === 'done').length,
    total: steps.length,
    failed: steps.some((s) => s.status === 'failed'),
  };
}

export interface ReviewRow {
  id: string;
  title: string;
  keep: boolean;
}

/** The edited plan to send back: kept steps in order, trimmed titles; null when nothing is left. */
export function reviewedSteps(rows: ReviewRow[]): { id: string; title: string }[] | null {
  const out = rows.filter((r) => r.keep && r.title.trim()).map((r) => ({ id: r.id, title: r.title.trim() }));
  return out.length ? out : null;
}

/** Move a row up (-1) or down (+1); out-of-range moves leave the list unchanged. */
export function moveRow<T>(rows: T[], i: number, dir: -1 | 1): T[] {
  const j = i + dir;
  if (j < 0 || j >= rows.length) return rows;
  const out = [...rows];
  [out[i], out[j]] = [out[j], out[i]];
  return out;
}

/** What the plan would change, counted by effect, for the preview header ("2 files created · 1 deleted"). */
export function changeSummary(steps: Pick<ChecklistStep, 'effect'>[]): string {
  const n = (e: string) => steps.filter((s) => s.effect === e).length;
  const parts: string[] = [];
  if (n('create')) parts.push(`${n('create')} new file${n('create') > 1 ? 's' : ''}`);
  if (n('overwrite')) parts.push(`${n('overwrite')} changed`);
  if (n('move')) parts.push(`${n('move')} moved`);
  if (n('delete')) parts.push(`${n('delete')} deleted`);
  if (n('email')) parts.push(`${n('email')} email`);
  if (n('office')) parts.push(`${n('office')} Office edit${n('office') > 1 ? 's' : ''}`);
  return parts.length ? parts.join(' · ') : 'Only reads your files';
}

export const DELIVERABLE_LABEL: Record<string, { icon: string; label: string }> = {
  created: { icon: '➕', label: 'New' },
  changed: { icon: '✏️', label: 'Changed' },
  moved: { icon: '↪️', label: 'Moved' },
  deleted: { icon: '🗑️', label: 'Deleted' },
  email_draft: { icon: '✉️', label: 'Email draft' },
  email_moved: { icon: '📨', label: 'Email moved' },
  office_edit: { icon: '🪟', label: 'Office edit' },
};

/** Which actions a deliverable offers in the panel. */
export function deliverableActions(d: Deliverable): { open: boolean; folder: boolean; compare: boolean; refresh: boolean; undo: boolean } {
  const file = !!d.path && d.exists && !d.undone;
  return {
    open: file,
    folder: file || (!!d.path && d.kind === 'deleted'),
    compare: d.comparable && !d.undone && d.exists,
    refresh: d.refreshable && !d.undone,
    undo: d.undoable && !d.undone && !!d.op_id,
  };
}

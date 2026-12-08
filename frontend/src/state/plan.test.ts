import { beforeEach, describe, expect, it } from 'vitest';
import type { Deliverable } from '../api/types';
import { useChat } from './chat';
import { changeSummary, checklistProgress, deliverableActions, effectLabel, moveRow, reviewedSteps } from './plan';

const step = (id: string, status = 'pending', effect = 'read') => ({ id, title: `Step ${id}`, effect, target: '', status, note: '' });

describe('plan → do → check (SPEC §31)', () => {
  beforeEach(() => useChat.setState({ items: [], plan: [], checklist: [], checklistPhase: null, planReview: null, threadId: 't1' }));

  it('counts progress and failures', () => {
    expect(checklistProgress([step('s1', 'done'), step('s2', 'running')])).toEqual({ done: 1, total: 2, failed: false });
    expect(checklistProgress([step('s1', 'done'), step('s2', 'failed'), step('s3', 'skipped')]).failed).toBe(true);
  });

  it('edits a reviewed plan: drop, rename, reorder', () => {
    const rows = [
      { id: 's1', title: 'Read', keep: true },
      { id: 's2', title: 'Delete old', keep: false },
      { id: 's3', title: '  Write totals  ', keep: true },
    ];
    expect(reviewedSteps(rows)).toEqual([
      { id: 's1', title: 'Read' },
      { id: 's3', title: 'Write totals' },
    ]);
    expect(reviewedSteps(rows.map((r) => ({ ...r, keep: false })))).toBeNull();
    expect(reviewedSteps([{ id: 's1', title: '   ', keep: true }])).toBeNull();
    expect(moveRow(['a', 'b', 'c'], 2, 1)).toEqual(['a', 'b', 'c']);
    expect(moveRow(['a', 'b', 'c'], 2, -1)).toEqual(['a', 'c', 'b']);
  });

  it('summarises what a plan would change', () => {
    expect(changeSummary([{ effect: 'read' }])).toBe('Only reads your files');
    expect(changeSummary([{ effect: 'create' }, { effect: 'create' }, { effect: 'delete' }, { effect: 'email' }])).toBe(
      '2 new files · 1 deleted · 1 email',
    );
    expect(effectLabel('overwrite')).toBe('Changes');
    expect(effectLabel('custom')).toBe('custom');
  });

  it('handles checklist and plan.review events', () => {
    const h = useChat.getState().handleEvent;
    h('checklist', { steps: [step('s1', 'running'), step('s2')], phase: 'steps' });
    expect(useChat.getState().checklist.map((s) => s.status)).toEqual(['running', 'pending']);
    h('plan.review', { review_id: 'ap_1', thread_id: 't1', steps: [step('s1'), step('s2', 'pending', 'delete')], risky: ['s2'] });
    expect(useChat.getState().planReview?.review_id).toBe('ap_1');
    expect(useChat.getState().checklistPhase).toBe('plan_review');
    useChat.getState().newThread();
    expect(useChat.getState().checklist).toEqual([]);
    expect(useChat.getState().planReview).toBeNull();
  });

  it('offers the right deliverable actions', () => {
    const base: Deliverable = {
      key: 'k', path: 'C:\\w\\a.xlsx', name: 'a.xlsx', kind: 'changed', from_path: null, op_id: 'op_1', tool: 'excel_transform',
      at: null, undone: false, undoable: true, comparable: true, exists: true, refreshable: true,
    };
    expect(deliverableActions(base)).toEqual({ open: true, folder: true, compare: true, refresh: true, undo: true });
    expect(deliverableActions({ ...base, undone: true })).toEqual({ open: false, folder: false, compare: false, refresh: false, undo: false });
    const draft = { ...base, path: null, kind: 'email_draft', comparable: false, refreshable: false, exists: false };
    expect(deliverableActions(draft)).toEqual({ open: false, folder: false, compare: false, refresh: false, undo: true });
    expect(deliverableActions({ ...base, kind: 'deleted', exists: false, comparable: false }).folder).toBe(true);
  });
});

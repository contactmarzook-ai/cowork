import { beforeEach, describe, expect, it, vi } from 'vitest';
import { COPY_BANNER, DELTA_BATCH_MS, messagesToItems, onCopyFromSummary, useChat } from './chat';
import { useUi } from './ui';

const ev = (e: string, d: any) => useChat.getState().handleEvent(e, d);

describe('chat event reducer', () => {
  beforeEach(() => {
    useChat.setState({ items: [], plan: [], approval: null, threadId: 't1' });
    useUi.setState({ preview: null, historyVersion: 0 });
  });

  it('streams deltas into one assistant bubble and finalises it', () => {
    ev('message.delta', { text: 'Hel' });
    ev('message.delta', { text: 'lo' });
    ev('message.final', { text: 'Hello', outputs: ['C:\\w\\out.xlsx'] });
    const items = useChat.getState().items;
    expect(items).toHaveLength(1);
    expect(items[0]).toMatchObject({ kind: 'assistant', text: 'Hello', streaming: false, outputs: ['C:\\w\\out.xlsx'] });
  });

  it('batches streamed tokens into one update per 50 ms', () => {
    vi.useFakeTimers();
    try {
      let updates = 0;
      const unsub = useChat.subscribe(() => updates++);
      for (const t of ['a', 'b', 'c', 'd']) ev('message.delta', { text: t });
      expect(useChat.getState().items).toHaveLength(0);
      vi.advanceTimersByTime(DELTA_BATCH_MS);
      expect(useChat.getState().items[0]).toMatchObject({ kind: 'assistant', text: 'abcd', streaming: true });
      expect(updates).toBe(1);
      ev('message.delta', { text: 'e' });
      ev('tool.call', { call_id: 'c1', tool: 'list_dir', tier: 1, args: {}, summary: 'List' }); // flushes first
      expect(useChat.getState().items.map((i: any) => i.text ?? i.tool)).toEqual(['abcde', 'list_dir']);
      unsub();
    } finally {
      vi.useRealTimers();
    }
  });

  it('tracks plan steps', () => {
    ev('plan', { steps: [{ id: 's1', title: 'Read', status: 'pending' }, { id: 's2', title: 'Write', status: 'pending' }] });
    ev('step.updated', { step_id: 's1', status: 'done' });
    expect(useChat.getState().plan.map((s) => s.status)).toEqual(['done', 'pending']);
  });

  it('tool lifecycle updates badge, preview and history', () => {
    ev('tool.call', { call_id: 'c1', tool: 'excel_inspect', tier: 1, args: { path: 'a.xlsx' }, summary: 'Inspect a.xlsx' });
    ev('tool.progress', { call_id: 'c1', message: 'page 1/2', pct: 50 });
    let t = useChat.getState().items[0];
    expect(t).toMatchObject({ kind: 'tool', status: 'running', progress: 'page 1/2', pct: 50 });
    ev('tool.result', { call_id: 'c1', ok: true, summary: '3 sheets', preview: { kind: 'text', text: 'x' }, op_id: 'op_1' });
    t = useChat.getState().items[0];
    expect(t).toMatchObject({ status: 'ok', resultSummary: '3 sheets', op_id: 'op_1' });
    expect(useUi.getState().preview).toEqual({ kind: 'text', text: 'x' });
    expect(useUi.getState().historyVersion).toBe(1);
  });

  it('approval.required marks tools awaiting and stores payload', () => {
    ev('tool.call', { call_id: 'c9', tool: 'delete_path', tier: 3, args: {}, summary: 'Delete x' });
    ev('approval.required', {
      approval_id: 'ap1',
      tier: 3,
      actions: [
        { call_id: 'c9', tool: 'delete_path', title: 'Delete x', risk: 'delete', details: { path: 'x' } },
        { call_id: 'c10', tool: 'outlook_send_draft', title: 'Send', risk: 'send', details: {} },
      ],
    });
    const s = useChat.getState();
    expect(s.approval?.approval_id).toBe('ap1');
    expect(s.items.filter((i) => i.kind === 'tool').map((i: any) => i.status)).toEqual(['awaiting', 'awaiting']);
  });

  it('copy-first results carry the "Completed on copy" banner, also after reload', () => {
    ev('tool.call', { call_id: 'c2', tool: 'excel_update_cells', tier: 2, args: {}, summary: 'Update' });
    const on_copy = { original: 'C:\\w\\B.xlsx', copy: 'C:\\w\\B_StarDesk_Copy.xlsx', banner: COPY_BANNER };
    ev('tool.result', { call_id: 'c2', ok: true, summary: 'Updated', on_copy });
    expect(useChat.getState().items[0]).toMatchObject({ status: 'ok', onCopy: on_copy });
    expect(COPY_BANNER).toBe('Completed on copy — your original file is untouched.');
    const s = 'Updated 1 cell — worked on a copy (B_StarDesk_Copy.xlsx); the original B.xlsx is untouched.';
    expect(onCopyFromSummary(s)).toEqual({ copy: 'B_StarDesk_Copy.xlsx', original: 'B.xlsx', banner: COPY_BANNER });
    expect(onCopyFromSummary('Updated 1 cell')).toBeNull();
  });

  it('error events become error items', () => {
    ev('error', { code: 'LLM_ERROR', message: 'boom', recoverable: true });
    expect(useChat.getState().items[0]).toMatchObject({ kind: 'error', message: 'boom' });
  });
});

describe('messagesToItems', () => {
  it('maps stored thread messages including tool results', () => {
    const items = messagesToItems([
      { role: 'user', content: 'hi' },
      { role: 'assistant', content: '', tool_calls: [{ id: 'c1', name: 'list_dir', args: { path: '.' } }] },
      { role: 'tool', content: 'User rejected this action', tool_call_id: 'c1' },
      { role: 'assistant', content: 'done' },
    ]);
    expect(items.map((i) => i.kind)).toEqual(['user', 'tool', 'assistant']);
    expect(items[1]).toMatchObject({ status: 'rejected', tool: 'list_dir' });
  });
});

describe('messagesToItems (reloaded threads)', () => {
  it('shows the tool summary, not the stored JSON', () => {
    const items = messagesToItems([
      { role: 'user', content: 'hi' },
      { role: 'assistant', content: '', tool_calls: [{ id: 't1', name: 'excel_live_edit', args: {} }] },
      { role: 'tool', content: JSON.stringify({ ok: true, summary: 'Updated Q3_Tracker.xlsx' }), tool_call_id: 't1' },
      { role: 'assistant', content: '', tool_calls: [{ id: 't2', name: 'office_live_save', args: {} }] },
      { role: 'tool', content: JSON.stringify({ ok: false, summary: 'never been saved' }), tool_call_id: 't2' },
    ] as any);
    const tools = items.filter((i) => i.kind === 'tool') as any[];
    expect(tools[0]).toMatchObject({ status: 'ok', resultSummary: 'Updated Q3_Tracker.xlsx' });
    expect(tools[1]).toMatchObject({ status: 'failed', resultSummary: 'never been saved' });
  });
});

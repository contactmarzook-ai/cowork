import { beforeEach, describe, expect, it } from 'vitest';
import { messagesToItems, useChat } from './chat';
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

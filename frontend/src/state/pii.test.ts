import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import { piiNotice, useChat } from './chat';
import { useUi } from './ui';

/** v1.7 cloud privacy check: pii.review pauses the send; Mask & Send / Send Anyway / Cancel (SPEC §22.1). */
describe('privacy review flow', () => {
  const sent: any[] = [];
  beforeEach(() => {
    sent.length = 0;
    useChat.setState({ items: [], plan: [], approval: null, piiReview: null, threadId: 't1', running: false });
    useUi.setState({ composerDraft: null });
    let first = true;
    vi.spyOn(api, 'chatStream').mockImplementation(async (body, onEvent) => {
      sent.push(body);
      if (first && !body.pii_decision) {
        first = false;
        onEvent('pii.review', { items: [{ category: 'PAN', label: 'PAN', count: 1 }], total: 1 });
        onEvent('run.completed', { pii_review: true });
        return;
      }
      onEvent('message.delta', { text: 'Done ' });
      onEvent('message.final', { text: 'Done ABCPE1234F', outputs: [] });
      onEvent('pii.masked', { items: [{ category: 'PAN', label: 'PAN', count: 1 }], total: 1 });
      onEvent('run.completed', {});
    });
    vi.spyOn(api, 'threads').mockResolvedValue([]);
  });
  afterEach(() => vi.restoreAllMocks());

  it('pauses, then resends with mask and shows the masked notice', async () => {
    await useChat.getState().send('PAN ABCPE1234F', ['C:\\w\\a.pdf']);
    const s = useChat.getState();
    expect(s.piiReview).toMatchObject({ total: 1, items: [{ label: 'PAN' }] });
    await s.resolvePii('mask');
    expect(sent.map((b) => b.pii_decision)).toEqual([undefined, 'mask']);
    expect(sent[1]).toMatchObject({ thread_id: 't1', message: 'PAN ABCPE1234F', context_files: ['C:\\w\\a.pdf'] });
    const items = useChat.getState().items;
    expect(items.filter((i) => i.kind === 'user')).toHaveLength(1); // no duplicate bubble
    expect(items.some((i) => i.kind === 'notice' && i.text.startsWith('Privacy: 1 sensitive item (PAN) masked'))).toBe(true);
    expect(items.filter((i) => i.kind === 'assistant')).toMatchObject([{ text: 'Done ABCPE1234F', streaming: false }]);
    expect(items[items.length - 1]).toMatchObject({ kind: 'notice' }); // after the answer, one bubble
    expect(useChat.getState().piiReview).toBeNull();
  });

  it('send anyway passes the decision through', async () => {
    await useChat.getState().send('PAN ABCPE1234F', []);
    await useChat.getState().resolvePii('send');
    expect(sent[1].pii_decision).toBe('send');
  });

  it('cancel sends nothing and puts the text back in the composer', async () => {
    await useChat.getState().send('PAN ABCPE1234F', ['C:\\w\\a.pdf']);
    await useChat.getState().resolvePii('cancel');
    expect(sent).toHaveLength(1);
    const items = useChat.getState().items;
    expect(items.some((i) => i.kind === 'user')).toBe(false);
    expect(items[0]).toMatchObject({ kind: 'notice' });
    expect(useUi.getState().composerDraft).toEqual({ text: 'PAN ABCPE1234F', files: ['C:\\w\\a.pdf'] });
  });

  it('formats the notice', () => {
    expect(
      piiNotice([
        { category: 'PAN', label: 'PAN', count: 1 },
        { category: 'PHONE', label: 'Phone', count: 2 },
      ]),
    ).toBe('Privacy: 3 sensitive items (PAN, Phone) masked before sending to the online model.');
  });
});

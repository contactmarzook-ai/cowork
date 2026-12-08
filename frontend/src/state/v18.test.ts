import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import { useChat } from './chat';
import { firstPlaceholder, GALLERY } from './gallery';
import { draftProblem, hotFolderLine } from './hotFolders';
import { statusBadge } from './schedules';

describe('Prompt Gallery (SPEC §23.4)', () => {
  it('has 12 cards in the 4 categories', () => {
    expect(GALLERY.map((c) => c.name)).toEqual(['Excel', 'Documents & PDFs', 'Email & Meetings', 'Presentations & Files']);
    const cards = GALLERY.flatMap((c) => c.cards);
    expect(cards).toHaveLength(12);
    const titles = cards.map((c) => c.title);
    for (const t of ['Clean & Reconcile Excel', 'Extract Scanned PDFs', 'Compare Two Contracts', 'Draft Outlook Follow-Up', 'Build Weekly Deck'])
      expect(titles).toContain(t);
  });
  it('every card has a [placeholder] to fill in', () => {
    for (const c of GALLERY.flatMap((g) => g.cards)) expect(firstPlaceholder(c.prompt), c.title).not.toBeNull();
  });
  it('selects the first placeholder, brackets included', () => {
    const t = 'Compare [old.docx] with [new.docx]';
    const r = firstPlaceholder(t)!;
    expect(t.slice(r[0], r[1])).toBe('[old.docx]');
    expect(firstPlaceholder('no placeholders here')).toBeNull();
    expect(firstPlaceholder('empty [] then [x]')).toEqual([14, 17]);
  });
});

describe('hot folder helpers (SPEC §23.1)', () => {
  const base = { name: 'Invoices', folder_path: 'C:\\Work\\Invoices\\In', glob_pattern: '*.pdf', skill_id: 'x', inputs: {}, enabled: true, debounce_seconds: 3 };
  it('summarises a rule as folder · pattern → skill', () => {
    expect(hotFolderLine(base, 'Extract invoices')).toBe('In · *.pdf → Extract invoices');
    expect(hotFolderLine({ folder_path: '/home/u/drop/', glob_pattern: '' })).toBe('drop · *');
  });
  it('validates the form', () => {
    expect(draftProblem(base)).toBeNull();
    expect(draftProblem({ ...base, name: ' ' })).toMatch(/name/);
    expect(draftProblem({ ...base, folder_path: '' })).toMatch(/folder/);
    expect(draftProblem({ ...base, skill_id: '' })).toMatch(/skill/);
    expect(draftProblem({ ...base, debounce_seconds: 0 })).toMatch(/1–300/);
    expect(draftProblem({ ...base, debounce_seconds: NaN })).toMatch(/1–300/);
  });
  it('shares the schedule status badges', () => {
    expect(statusBadge({ running: false, last_status: 'needs_approval' })?.label).toBe('needs approval');
    expect(statusBadge({ running: false, last_status: 'failed: locked' })?.label).toBe('failed');
  });
});

describe('↻ Refresh an output (SPEC §23.4)', () => {
  afterEach(() => vi.restoreAllMocks());
  it('reopens the origin thread and streams the refresh into it', async () => {
    vi.spyOn(api, 'thread').mockResolvedValue({ thread_id: 't9', title: 'x', messages: [{ role: 'user', content: 'Make the report' }] } as any);
    vi.spyOn(api, 'threads').mockResolvedValue([]);
    const refresh = vi.spyOn(api, 'refreshOutput').mockImplementation(async (_p, onEvent, _s, onThread) => {
      onThread?.('t9');
      onEvent('message.final', { text: 'Updated report.xlsx', outputs: ['C:\\w\\report.xlsx'] });
    });
    useChat.setState({ items: [], running: false, threadId: null });
    await useChat.getState().refreshOutput('C:\\w\\report.xlsx', 't9');
    expect(refresh).toHaveBeenCalledWith('C:\\w\\report.xlsx', expect.any(Function), expect.anything(), expect.any(Function));
    const st = useChat.getState();
    expect(st.threadId).toBe('t9');
    expect(st.items.map((i) => (i.kind === 'user' || i.kind === 'assistant' ? i.text : i.kind))).toEqual([
      'Make the report',
      '↻ Refresh report.xlsx',
      'Updated report.xlsx',
    ]);
    expect(st.running).toBe(false);
  });
});

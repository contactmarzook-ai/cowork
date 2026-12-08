import { describe, expect, it } from 'vitest';
import type { RagWorkspaceStatus } from '../api/types';
import { ragLabel } from './rag';

const base: RagWorkspaceStatus = {
  enabled: true, state: 'done', files_total: 40, files_done: 40, current: null, error: null, failed: [], files: 40,
  chunks: 1820, last_indexed: null,
};

describe('ragLabel', () => {
  it('describes each state', () => {
    expect(ragLabel({ ...base, enabled: false })).toBe('');
    expect(ragLabel(undefined)).toBe('');
    expect(ragLabel({ ...base, state: 'indexing', files_done: 12 })).toBe('indexing 12/40…');
    expect(ragLabel({ ...base, state: 'queued' })).toBe('waiting to index…');
    expect(ragLabel({ ...base, chunks: 1 })).toBe('indexed · 1 passage');
    expect(ragLabel(base)).toMatch(/^indexed · 1.820 passages$/);
    expect(ragLabel({ ...base, state: 'error', error: 'gone' })).toBe('index error: gone');
  });
});

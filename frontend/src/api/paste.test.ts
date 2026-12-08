import { describe, expect, it } from 'vitest';
import { clipboardImage } from './paste';

const file = (type: string) => ({ name: 'x', type }) as unknown as File;
const ev = (items: { kind: string; type: string }[]) => ({
  clipboardData: { items: items.map((i) => ({ ...i, getAsFile: () => file(i.type) })) },
});

describe('clipboardImage', () => {
  it('finds a pasted screenshot', () => {
    expect(clipboardImage(ev([{ kind: 'string', type: 'text/plain' }, { kind: 'file', type: 'image/png' }]))?.type).toBe('image/png');
  });
  it('ignores text and non-image files', () => {
    expect(clipboardImage(ev([{ kind: 'string', type: 'text/plain' }]))).toBeNull();
    expect(clipboardImage(ev([{ kind: 'file', type: 'application/pdf' }]))).toBeNull();
    expect(clipboardImage({ clipboardData: null })).toBeNull();
  });
});

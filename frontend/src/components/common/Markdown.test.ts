import { describe, expect, it } from 'vitest';
import { parseBlocks } from './Markdown';

describe('parseBlocks', () => {
  it('parses headings, lists, tables and paragraphs', () => {
    const b = parseBlocks('# Title\n\nSome **bold** text\nnext line\n\n- a\n- b\n\n1. one\n2. two\n\n| A | B |\n|---|---|\n| 1 | 2 |');
    expect(b.map((x) => x.t)).toEqual(['h', 'p', 'ul', 'ol', 'table']);
    expect(b[1]).toEqual({ t: 'p', lines: ['Some **bold** text', 'next line'] });
    expect(b[4]).toEqual({ t: 'table', rows: [['A', 'B'], ['1', '2']] });
  });
  it('handles fenced code', () => {
    expect(parseBlocks('```\nx = 1\n```')).toEqual([{ t: 'code', text: 'x = 1' }]);
  });
});

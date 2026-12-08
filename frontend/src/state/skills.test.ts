import { describe, expect, it } from 'vitest';
import type { Skill } from '../api/types';
import { initialInputs, matchSkills } from './skills';

const sk = (id: string, triggers: string[], extra: Partial<Skill> = {}): Skill => ({
  id,
  name: id,
  description: '',
  triggers,
  default_workspace: null,
  inputs: [],
  steps: ['x'],
  builtin: true,
  modified: false,
  ...extra,
});

describe('skill trigger matching', () => {
  const skills = [
    sk('invoices', ['invoice pdfs', 'invoices to excel']),
    sk('cleanup', ['clean up downloads', 'tidy']),
    sk('broken', ['invoice pdfs'], { error: 'bad yaml' }),
  ];

  it('suggests skills whose trigger appears in the text, longest match first', () => {
    expect(matchSkills('please put the Invoice PDFs  into my tracker', skills).map((s) => s.id)).toEqual(['invoices']);
    expect(matchSkills('tidy and clean up downloads', skills).map((s) => s.id)).toEqual(['cleanup']);
  });

  it('ignores short text, unknown phrases and skills with errors', () => {
    expect(matchSkills('tid', skills)).toEqual([]);
    expect(matchSkills('write a poem', skills)).toEqual([]);
    expect(matchSkills('invoice pdfs', skills).some((s) => s.id === 'broken')).toBe(false);
  });

  it('fills input defaults', () => {
    const s = sk('a', [], { inputs: [{ name: 'folder', prompt: 'Folder', default: 'Invoices' }, { name: 'x', prompt: 'X', default: null }] });
    expect(initialInputs(s)).toEqual({ folder: 'Invoices', x: '' });
  });
});

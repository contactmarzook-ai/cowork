import { describe, expect, it } from 'vitest';
import { codeLimitError, splitStepArgs } from './code';

describe('code runner helpers', () => {
  it('pulls the code out of a run_python step', () => {
    const s = splitStepArgs('run_python', { code: 'print(1)', inputs: ['a.csv'] });
    expect(s.code).toBe('print(1)');
    expect(s.rest).toEqual({ inputs: ['a.csv'] });
  });
  it('leaves other tools alone', () => {
    expect(splitStepArgs('excel_inspect', { path: 'a.xlsx', code: 'x' })).toEqual({ code: null, rest: { path: 'a.xlsx', code: 'x' } });
    expect(splitStepArgs('run_python', undefined)).toEqual({ code: null, rest: {} });
  });
  it('checks the limits', () => {
    expect(codeLimitError('timeout_seconds', 120)).toBeNull();
    expect(codeLimitError('timeout_seconds', 2)).toMatch(/5 to 1800 seconds/);
    expect(codeLimitError('memory_mb', 100.5)).toMatch(/256 to 16384 MB/);
    expect(codeLimitError('memory_mb', 4096)).toBeNull();
  });
});

import { describe, expect, it } from 'vitest';
import { fmtSeconds, mergeDictation, recorderMime } from './dictation';
import { addFiles, EMPTY_PROJECT, memoryLines, projectProblem } from './projects';

describe('dictation helpers', () => {
  it('appends dictated text with one space', () => {
    expect(mergeDictation('', ' Summarise the tracker ')).toBe('Summarise the tracker');
    expect(mergeDictation('Please', 'summarise it')).toBe('Please summarise it');
    expect(mergeDictation('Please ', 'summarise it')).toBe('Please summarise it');
    expect(mergeDictation('keep', '   ')).toBe('keep');
  });
  it('picks a supported recording format', () => {
    expect(recorderMime((t) => t === 'audio/webm')).toBe('audio/webm');
    expect(recorderMime(() => true)).toBe('audio/webm;codecs=opus');
    expect(recorderMime(() => false)).toBe('');
  });
  it('formats the timer', () => {
    expect(fmtSeconds(0)).toBe('0:00');
    expect(fmtSeconds(65_400)).toBe('1:05');
  });
});

describe('project helpers', () => {
  it('validates drafts', () => {
    expect(projectProblem(EMPTY_PROJECT)).toMatch(/name/);
    expect(projectProblem({ ...EMPTY_PROJECT, name: 'Q3' })).toBeNull();
    expect(projectProblem({ ...EMPTY_PROJECT, name: 'Q3', memory: 'x'.repeat(16001) })).toMatch(/Memory/);
    expect(projectProblem({ ...EMPTY_PROJECT, name: 'Q3', instructions: 'x'.repeat(4001) })).toMatch(/Instructions/);
    expect(projectProblem({ ...EMPTY_PROJECT, name: 'Q3', files: Array.from({ length: 21 }, (_, i) => `f${i}`) })).toMatch(/20/);
  });
  it('lists memory lines and merges files', () => {
    expect(memoryLines('- CFO is Anita\n\n* FY starts in April\nplain')).toEqual(['CFO is Anita', 'FY starts in April', 'plain']);
    expect(addFiles(['C:/a.xlsx'], ['c:/A.xlsx', 'C:/b.docx', ''])).toEqual(['C:/a.xlsx', 'C:/b.docx']);
  });
});

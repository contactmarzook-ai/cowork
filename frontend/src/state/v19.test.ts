import { describe, expect, it } from 'vitest';
import { fileNameFrom } from '../api/client';
import { activeFilters, APPROVAL_BADGE, engineLabel, FIX_LABEL, fmtMb, fmtMs, fmtShort, fmtUptime, pageLabel, worstStatus } from './diagnostics';

describe('diagnostics formatting (SPEC §24.5)', () => {
  it('formats durations', () => {
    expect(fmtMs(null)).toBe('—');
    expect(fmtMs(850)).toBe('850 ms');
    expect(fmtMs(12_400)).toBe('12.4 s');
    expect(fmtMs(125_000)).toBe('2 min 5 s');
  });
  it('formats uptime and memory', () => {
    expect(fmtUptime(45)).toBe('45 s');
    expect(fmtUptime(720)).toBe('12 min');
    expect(fmtUptime(3 * 3600 + 5 * 60)).toBe('3 h 05 min');
    expect(fmtUptime(2 * 86400 + 4 * 3600)).toBe('2 d 4 h');
    expect(fmtMb(512.3)).toBe('512 MB');
    expect(fmtMb(1536)).toBe('1.5 GB');
    expect(fmtMb(undefined)).toBe('—');
  });
  it('drops empty filters and labels pages', () => {
    expect(activeFilters({ q: '  ', source: 'skill', tool: '', ok: 'false' })).toEqual({ source: 'skill', ok: 'false' });
    expect(pageLabel(50, 50, 230)).toBe('Showing 51–100 of 230');
    expect(pageLabel(0, 0, 0)).toBe('No entries');
  });
  it('rolls up check status and names every fix', () => {
    const c = (status: 'ok' | 'warn' | 'fail') => ({ id: 'x', name: 'x', status, message: '' });
    expect(worstStatus([c('ok'), c('ok')])).toBe('ok');
    expect(worstStatus([c('ok'), c('warn')])).toBe('warn');
    expect(worstStatus([c('warn'), c('fail')])).toBe('fail');
    for (const f of ['restart_llama', 'clean_partial_downloads', 'clear_stuck_runs', 'lower_ctx_size', 'prune_old_backups'])
      expect(FIX_LABEL[f]).toBeTruthy();
    expect(Object.keys(APPROVAL_BADGE).sort()).toEqual(['approved', 'auto', 'edited', 'rejected']);
  });
  it('short times and engine labels', () => {
    const now = new Date(2026, 11, 8, 18, 0);
    expect(fmtShort(new Date(2026, 11, 8, 17, 31).toISOString(), now)).toMatch(/17:31/);
    expect(fmtShort(new Date(2025, 0, 2, 9, 0).toISOString(), now)).toMatch(/2025/);
    expect(engineLabel('no_model')).toBe('No model');
    expect(engineLabel('ready', 'cloud')).toBe('Online mode');
    expect(engineLabel('stopped')).toBe('Not running');
  });
  it('reads the download file name', () => {
    const h = new Headers({ 'content-disposition': 'attachment; filename="stardesk-audit-20261208-1710.csv"' });
    expect(fileNameFrom(h, 'x.csv')).toBe('stardesk-audit-20261208-1710.csv');
    expect(fileNameFrom(new Headers(), 'x.csv')).toBe('x.csv');
  });
});

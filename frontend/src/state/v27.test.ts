import { describe, expect, it } from 'vitest';
import type { TeamsChatState } from '../api/types';
import { appsProblem, betterCodeRequest, cxProblem, parseApps, teamsChatStatus, togglePreset, WEB_PRESETS } from './v27';

const ST: TeamsChatState = {
  enabled: true, ready: true, problem: null, signed_in: true, scope_ok: true, chat_id: 'c1', chat_label: 'Star Desk',
  last_poll: null, last_error: null, thread_id: null, running: false, waiting: null,
};

describe('v2.7 (SPEC §38)', () => {
  it('keeps presets in a fixed order', () => {
    expect(WEB_PRESETS.map((p) => p.id)).toContain('sebi');
    expect(togglePreset(['rbi'], 'sebi', true)).toEqual(['sebi', 'rbi']);
    expect(togglePreset(['sebi', 'rbi'], 'sebi', false)).toEqual(['rbi']);
    expect(togglePreset(['rbi'], 'rbi', true)).toEqual(['rbi']);
  });
  it('checks the Google search engine ID', () => {
    expect(cxProblem('0123456789abcdef0:abc123')).toBeNull();
    expect(cxProblem('')).toContain('Paste');
    expect(cxProblem('bad id!')).toContain('does not look');
  });
  it('normalises program names like the backend', () => {
    expect(parseApps('EXCEL.EXE\ntally, C:\\Program Files\\Notepad++\\notepad++.exe\nexcel')).toEqual(['excel.exe', 'notepad++.exe', 'tally.exe']);
    expect(appsProblem(['excel.exe'])).toBeNull();
    expect(appsProblem(['notepad++.exe'])).toContain('not a program name');
  });
  it('builds the better-code request', () => {
    expect(betterCodeRequest('  totals per month ')).toBe(
      'Ask the online model for better code: the last Python result is not what I wanted — totals per month. Use the same input files.');
    expect(betterCodeRequest('')).not.toContain('—');
  });
  it('describes the Teams chat state', () => {
    expect(teamsChatStatus(null).tone).toBe('idle');
    expect(teamsChatStatus({ ...ST, enabled: false }).text).toBe('Off');
    expect(teamsChatStatus(ST)).toEqual({ text: 'Listening in “Star Desk”', tone: 'ok' });
    expect(teamsChatStatus({ ...ST, ready: false, problem: 'Choose the Teams chat to use' }).text).toBe('Choose the Teams chat to use');
    expect(teamsChatStatus({ ...ST, last_error: 'HTTP 500' }).tone).toBe('bad');
    expect(teamsChatStatus({ ...ST, waiting: 'Approve: write file' }).text).toContain('Waiting');
    expect(teamsChatStatus({ ...ST, running: true }).text).toContain('Working');
  });
});

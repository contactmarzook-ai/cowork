import { describe, expect, it } from 'vitest';
import { fmtDuration, fmtTimer, IDLE, prettyAccel } from './meeting';

// SPEC §26.3 helpers for the pill timer, header button and Settings → Meeting recorder
describe('meeting recorder helpers', () => {
  it('formats the live timer', () => {
    expect(fmtTimer(0)).toBe('00:00');
    expect(fmtTimer(252_000)).toBe('04:12');
    expect(fmtTimer(3_725_000)).toBe('1:02:05');
    expect(fmtTimer(-5)).toBe('00:00');
  });
  it('formats recording lengths', () => {
    expect(fmtDuration(undefined)).toBe('—');
    expect(fmtDuration(42.4)).toBe('42 s');
    expect(fmtDuration(754.2)).toBe('12 min 34 s');
    expect(fmtDuration(7260)).toBe('2 h 1 min');
  });
  it('shows shortcuts the Windows way and starts idle', () => {
    expect(prettyAccel('CommandOrControl+Alt+R')).toBe('Ctrl+Alt+R');
    expect(prettyAccel(undefined)).toBe('');
    expect(IDLE.state).toBe('idle');
  });
});

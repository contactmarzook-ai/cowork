import { describe, expect, it } from 'vitest';
import { creep, fmtElapsed, SLOW_MS, splashView, VERY_SLOW_MS, type SplashState } from './model';

const base: SplashState = { phase: 'starting', step: 'boot', elapsedMs: 1000, attempt: 0, maxAttempts: 3, version: '1.11.0' };

describe('splash screen', () => {
  it('moves through the steps and creeps inside a step without passing the next', () => {
    expect(splashView(base).label).toBe('Starting the local engine…');
    expect(creep('boot', 0)).toBe(18);
    expect(creep('boot', 600_000)).toBe(48);
    expect(creep('imports', 3000)).toBeGreaterThan(50);
    expect(creep('imports', 3000)).toBeLessThan(70);
    expect(splashView({ ...base, phase: 'ready', step: 'ready' }).pct).toBe(100);
  });

  it('explains slow starts', () => {
    expect(splashView(base).hint).toBeNull();
    expect(splashView({ ...base, elapsedMs: SLOW_MS }).hint).toContain('first start');
    expect(splashView({ ...base, elapsedMs: VERY_SLOW_MS }).hint).toContain('Antivirus');
  });

  it('shows restarts and errors with actions', () => {
    expect(splashView({ ...base, phase: 'restarting', attempt: 2 }).label).toContain('attempt 2 of 3');
    const e = splashView({ ...base, phase: 'error', error: null });
    expect(e.showActions).toBe(true);
    expect(e.error).toContain('Try again');
    expect(splashView({ ...base, phase: 'error', error: 'boom' }).error).toBe('boom');
  });

  it('formats elapsed time', () => {
    expect(fmtElapsed(9_500)).toBe('9s');
    expect(fmtElapsed(75_000)).toBe('1m 15s');
  });
});

import { describe, expect, it } from 'vitest';
import { FALLBACK_PRESETS, fmtWhen, isPreset, statusBadge } from './schedules';

describe('schedule helpers', () => {
  const now = new Date(2026, 11, 14, 8, 0); // Mon 14 Dec 2026, local
  it('formats the next run relative to today', () => {
    expect(fmtWhen(new Date(2026, 11, 14, 9, 0).toISOString(), now)).toMatch(/^Today 09:00$/);
    expect(fmtWhen(new Date(2026, 11, 15, 17, 30).toISOString(), now)).toMatch(/^Tomorrow 17:30$/);
    expect(fmtWhen(new Date(2026, 11, 18, 17, 0).toISOString(), now)).toMatch(/18/);
    expect(fmtWhen(null, now)).toBe('—');
    expect(fmtWhen('nonsense', now)).toBe('—');
  });
  it('labels outcomes', () => {
    expect(statusBadge({ running: true, last_status: 'ok' })?.label).toBe('running');
    expect(statusBadge({ running: false, last_status: 'ok' })?.label).toBe('done');
    expect(statusBadge({ running: false, last_status: 'needs_approval' })?.label).toBe('needs approval');
    expect(statusBadge({ running: false, last_status: 'failed: skill gone' })?.label).toBe('failed');
    expect(statusBadge({ running: false, last_status: 'missed' })?.label).toBe('missed');
    expect(statusBadge({ running: false, last_status: null })).toBeNull();
  });
  it('tells presets from custom cron', () => {
    expect(isPreset('every friday at 17:00', FALLBACK_PRESETS)).toBe(true);
    expect(isPreset('30 8 * * 1-5', FALLBACK_PRESETS)).toBe(false);
  });
});

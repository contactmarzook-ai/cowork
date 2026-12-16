import { describe, expect, it } from 'vitest';
import { requestOptions } from './chatOptions';
import { badgeClickable, badgeHtml, SLOW_MO_CHOICES, STOP_URL, visualSettings } from './visualGuard';

describe('v2.10.1 hardening', () => {
  it('badge Stop is clickable only when no desktop session runs', () => {
    expect(badgeClickable([{ kinds: ['web'] }])).toBe(true);
    expect(badgeClickable([{ kinds: ['web'] }, { kinds: ['desktop'] }])).toBe(false);
    expect(badgeClickable([{ kinds: ['web', 'desktop'] }])).toBe(false);
    expect(badgeClickable(undefined)).toBe(true);
  });

  it('Stop is a plain link (no script) to a never-resolving address', () => {
    const html = badgeHtml('Star Desk is controlling the mouse — press Esc twice to stop.', false, true);
    expect(html).toContain(`href="${STOP_URL}"`);
    expect(STOP_URL).toMatch(/^https:\/\/[^/]+\.invalid\//);
    expect(html).not.toMatch(/<script|onclick=/i);
    expect(badgeHtml('x', false, false)).not.toContain(STOP_URL);
    expect(badgeHtml('x', true, true)).not.toContain(STOP_URL); // "Stopping…" has no button
  });

  it('visual settings defaults and the off switch', () => {
    expect(visualSettings(null)).toEqual({ enabled: true, slow_mo: 250, browser_path: '' });
    expect(visualSettings({ visual: { enabled: false, slow_mo: 0, browser_path: 'C:/e.exe' } })).toEqual({ enabled: false, slow_mo: 0, browser_path: 'C:/e.exe' });
    expect(SLOW_MO_CHOICES.map((c) => c.ms)).toEqual([0, 250, 500, 1000]);
    expect(requestOptions({ web: false, style: 'normal', visual: true }, false, false)).toEqual({ web: false, answer_style: 'normal' });
  });
});

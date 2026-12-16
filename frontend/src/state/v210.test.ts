import { describe, expect, it } from 'vitest';
import { looksLikeRunCommand, requestOptions, VISUAL_BANNER } from './chatOptions';
import { applyFlowEvent, emptyFlow, idleRun } from './flows';
import { badgeHtml, badgeUrl, createDoublePress } from './visualGuard';

describe('v2.10 visual flows', () => {
  it('double-Esc fires only on two presses within the window', () => {
    let t = 0;
    const press = createDoublePress(600, () => t);
    expect(press()).toBe(false);
    t = 400;
    expect(press()).toBe(true);
    t = 500;
    expect(press()).toBe(false); // starts over after firing
    t = 1500;
    expect(press()).toBe(false); // too slow: this one is a new first press
    t = 1700;
    expect(press()).toBe(true);
  });

  it('badge is static text with no script', () => {
    const html = badgeHtml('Star Desk is controlling the mouse — press Esc twice to stop.');
    expect(html).toContain('Star Desk is controlling the mouse');
    expect(html).not.toMatch(/<script/i);
    expect(html).toContain("default-src 'none'");
    expect(badgeHtml('<img src=x onerror=1>')).not.toContain('<img');
    expect(badgeUrl('x', true)).toContain(encodeURIComponent('Stopping visual control'));
  });

  it('visual goes with the request only when on', () => {
    expect(requestOptions({ web: false, style: 'normal', visual: true }, true)).toEqual({ web: false, answer_style: 'normal', visual: true });
    expect(requestOptions({ web: false, style: 'normal', visual: false }, true)).toEqual({ web: false, answer_style: 'normal' });
    expect(VISUAL_BANNER).toBe(
      'Visual mode controls your mouse and browser on screen. On 8 GB local PCs it runs slower than Background Flows and may pause on unexpected popups. Best used for repeatable tasks saved as a Flow. Press Esc twice anytime to stop.',
    );
  });

  it('spots run-a-flow commands (typed or dictated)', () => {
    expect(looksLikeRunCommand('Run the vendor upload flow')).toBe(true);
    expect(looksLikeRunCommand('replay GST filing')).toBe(true);
    expect(looksLikeRunCommand('Please start month-end')).toBe(true);
    expect(looksLikeRunCommand('What does this flow do?')).toBe(false);
    expect(looksLikeRunCommand('run')).toBe(false);
  });

  it('new flows are Background by default and highlight runs are tracked', () => {
    expect(emptyFlow().mode).toBe('background');
    const r = applyFlowEvent(idleRun(), 'run.started', { run_id: 'flow_1', highlight_only: true, visual: true });
    expect(r.highlightOnly).toBe(true);
    expect(r.running).toBe(true);
  });
});

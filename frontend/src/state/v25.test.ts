import { describe, expect, it } from 'vitest';
import { lastDelivery, TEAM_SOURCES, webhookKindLabel, webhookProblem } from './teamReport';

describe('team reporting (SPEC §36)', () => {
  it('accepts Teams webhook addresses only', () => {
    expect(webhookProblem('https://prod-12.westeurope.logic.azure.com/workflows/abc/triggers/manual/paths/invoke?sig=x')).toBeNull();
    expect(webhookProblem('https://default1.environment.api.powerplatform.com/powerautomate/x')).toBeNull();
    expect(webhookProblem('https://acme.webhook.office.com/webhookb2/a/IncomingWebhook/b')).toBeNull();
    expect(webhookProblem('https://outlook.office.com/webhook/abc')).toBeNull();
    expect(webhookProblem('http://acme.webhook.office.com/x')).toBe('The webhook address must start with https://');
    expect(webhookProblem('https://example.com/hook')).toBe('This is not a Teams webhook address');
    expect(webhookProblem('not a url')).toBe('This is not a web address');
    expect(webhookProblem('  ')).toBe('Paste the webhook address');
  });
  it('names the webhook kind', () => {
    expect(webhookKindLabel('workflow')).toContain('Adaptive Card');
    expect(webhookKindLabel('legacy')).toContain('legacy');
    expect(webhookKindLabel(null)).toBe('');
  });
  it('describes the last delivery', () => {
    expect(lastDelivery({ last: null, queued: 0 })).toEqual({ text: 'Nothing sent yet', tone: 'idle' });
    expect(lastDelivery({ last: null, queued: 3 }).text).toBe('Nothing sent yet · 3 waiting to send');
    const ok = lastDelivery({ last: { at: '2026-12-09T09:41:00+00:00', ok: true, status: 200, error: null, count: 2 }, queued: 0 });
    expect(ok.tone).toBe('ok');
    expect(ok.text).toMatch(/^Last sent .+ ✓ \(2 reports\)$/);
    const bad = lastDelivery({ last: { at: 'x', ok: false, status: null, error: 'ConnectError: no network', count: 1 }, queued: 1 });
    expect(bad).toEqual({ text: 'Last try x failed: ConnectError: no network · 1 waiting to send', tone: 'bad' });
  });
  it('lists every job source, and no chat source', () => {
    expect(TEAM_SOURCES.map((s) => s.id)).toEqual(['schedule', 'hot_folder', 'email_trigger', 'flow', 'skill']);
  });
});

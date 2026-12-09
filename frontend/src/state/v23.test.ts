import { describe, expect, it } from 'vitest';
import { badge, countdown, domainProblem, parseDomains, searchHostAllowed, searchUrlProblem } from './connected';

describe('v2.3 connected settings helpers', () => {
  it('normalises the allowed sites', () => {
    expect(parseDomains('https://Intranet.Acme.local/hr\n*.gov.in, rbi.org.in:443 ;  rbi.org.in')).toEqual([
      'gov.in',
      'intranet.acme.local',
      'rbi.org.in',
    ]);
    expect(parseDomains('  \n ')).toEqual([]);
    expect(domainProblem(['ok.example.com'])).toBeNull();
    expect(domainProblem(['not a domain!'])).toMatch(/not a domain/);
  });

  it('checks the search page', () => {
    expect(searchUrlProblem('')).toBeNull();
    expect(searchUrlProblem('search.acme.local/?q={q}')).toMatch(/https/);
    expect(searchUrlProblem('https://search.acme.local/')).toMatch(/\{q\}/);
    expect(searchUrlProblem('https://search.acme.local/?q={q}')).toBeNull();
    expect(searchHostAllowed('https://search.acme.local/?q={q}', ['acme.local'])).toBe(true);
    expect(searchHostAllowed('https://evilacme.local/?q={q}', ['acme.local'])).toBe(false);
  });

  it('shows one status per feature', () => {
    expect(badge({ online: true, enabled: false })).toEqual({ label: 'Off', tone: 'off' });
    expect(badge({ online: false, enabled: true }).label).toBe('Online mode only');
    expect(badge({ online: true, enabled: true, needsSignIn: true, signedIn: false }).tone).toBe('waiting');
    expect(badge({ online: true, enabled: true, needsSignIn: true, signedIn: true }).label).toBe('On');
  });

  it('counts down the device code', () => {
    expect(countdown(125_000, 0)).toBe('2:05');
    expect(countdown(0, 5000)).toBe('0:00');
  });
});

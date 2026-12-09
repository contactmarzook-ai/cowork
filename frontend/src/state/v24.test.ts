import { describe, expect, it } from 'vitest';
import type { PolicyState, QualityStatus, UpdateListing, UpdatePackage } from '../api/types';
import { compareVersions, formatSize, isLocked, lockedNames, qualityProgress, scoreTone, updateHeadline } from './enterprise';

const policy = (p: Partial<PolicyState> = {}): PolicyState => ({
  active: true, source: 'HKLM', values: {}, locked: [], folders: [], restrict_folders: false, allowed_providers: null, problems: [], ...p,
});

describe('Group Policy locks (SPEC §35.2)', () => {
  it('matches the key, its parents and its children', () => {
    const p = policy({ locked: ['llm.mode', 'connectors.m365.enabled'] });
    expect(isLocked(p, 'llm.mode')).toBe(true);
    expect(isLocked(p, 'llm')).toBe(true);
    expect(isLocked(p, 'connectors.m365.enabled')).toBe(true);
    expect(isLocked(p, 'connectors.google.enabled')).toBe(false);
    expect(isLocked(p, 'llm.modes')).toBe(false);
  });
  it('is never locked without an active policy', () => {
    expect(isLocked(undefined, 'llm.mode')).toBe(false);
    expect(isLocked(policy({ active: false, locked: ['llm.mode'] }), 'llm.mode')).toBe(false);
  });
  it('names what IT manages', () => {
    const n = lockedNames(policy({ locked: ['llm.mode', 'web.enabled', 'x.y'], folders: ['C:\\Finance'], restrict_folders: true, allowed_providers: ['anthropic'] }));
    expect(n).toEqual(['AI mode', 'Web access', 'x.y', 'Approved folders (only these)', 'Online providers']);
    expect(lockedNames(null)).toEqual([]);
  });
});

const pkg = (version: string, signed = true): UpdatePackage => ({
  version, notes: '', created: null, installer: 'StarDesk.msi', signed, signed_by: signed ? 'ab12cd34' : null, path: 'x', size: 300 * 1024 ** 2,
});

describe('offline updates (SPEC §35.3)', () => {
  it('compares versions numerically', () => {
    expect(compareVersions('2.10.0', '2.9.9')).toBe(1);
    expect(compareVersions('2.4', '2.4.0')).toBe(0);
    expect(compareVersions('2.4.0', '2.4.1')).toBe(-1);
  });
  it('headline says what is ready', () => {
    const l: UpdateListing = { current: '2.4.0', folder: null, imported: [], offered: [], problems: [], available: null };
    expect(updateHeadline(null)).toBe('Checking…');
    expect(updateHeadline(l)).toBe('Star Desk 2.4.0 is up to date (no update folder set)');
    expect(updateHeadline({ ...l, folder: '\\\\srv\\u', available: pkg('2.5.0') })).toBe('Version 2.5.0 is ready to install (signed)');
    expect(updateHeadline({ ...l, folder: '\\\\srv\\u', available: pkg('2.4.0') })).toBe('Star Desk 2.4.0 is up to date');
    expect(updateHeadline({ ...l, available: pkg('2.5.0', false) })).toContain('unsigned');
  });
  it('formats sizes', () => {
    expect(formatSize(300 * 1024 ** 2)).toBe('300 MB');
    expect(formatSize(2.5 * 1024 ** 3)).toBe('2.5 GB');
    expect(formatSize(10)).toBe('1 KB');
  });
});

describe('quality test set (SPEC §35.4)', () => {
  const st = (p: Partial<QualityStatus>): QualityStatus => ({
    running: true, done: 0, total: 0, current: null, error: null, tasks: 53, categories: {}, last: null, ...p,
  });
  it('progress', () => {
    expect(qualityProgress(null)).toBe(0);
    expect(qualityProgress(st({ done: 13, total: 53 }))).toBe(25);
    expect(qualityProgress(st({ running: false, done: 53, total: 53 }))).toBe(0);
  });
  it('score bands', () => {
    expect(scoreTone(100)).toBe('good');
    expect(scoreTone(85)).toBe('good');
    expect(scoreTone(70)).toBe('fair');
    expect(scoreTone(10)).toBe('poor');
  });
});

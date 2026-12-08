import { describe, expect, it } from 'vitest';
import { checkSummary, emailDraftProblem, emailTriggerLine, missedNote } from './emailTriggers';
import { statusBadge } from './schedules';

const draft = {
  name: 'Finance trackers',
  mail_folder: 'Inbox',
  sender: 'finance@acme.com',
  subject_contains: '',
  body_contains: '',
  attachment_pattern: '*.xlsx',
  save_folder: 'C:\\Work\\Mail',
  skill_id: 'excel-clean-and-summary',
  inputs: {},
  max_runs_per_hour: 10,
  process_backlog: false,
  enabled: true,
};

describe('email triggers (SPEC §30)', () => {
  it('summarises a rule in one line, like the backend', () => {
    expect(emailTriggerLine(draft, 'Excel cleanup')).toBe('from finance@acme.com · *.xlsx → Excel cleanup');
    expect(emailTriggerLine({ sender: '', subject_contains: 'Invoice', attachment_pattern: '' })).toBe('any sender · “Invoice”');
  });

  it('checks a draft before saving', () => {
    expect(emailDraftProblem(draft)).toBeNull();
    expect(emailDraftProblem({ ...draft, name: ' ' })).toMatch(/name/);
    expect(emailDraftProblem({ ...draft, sender: '', attachment_pattern: '' })).toMatch(/at least one condition/);
    expect(emailDraftProblem({ ...draft, sender: '', attachment_pattern: '', body_contains: 'tracker' })).toBeNull();
    expect(emailDraftProblem({ ...draft, save_folder: '' })).toMatch(/folder/);
    expect(emailDraftProblem({ ...draft, skill_id: '' })).toMatch(/skill/);
    expect(emailDraftProblem({ ...draft, max_runs_per_hour: 0 })).toMatch(/1–60/);
    expect(emailDraftProblem({ ...draft, max_runs_per_hour: 2.5 })).toMatch(/1–60/);
  });

  it('describes check-now results, missed mail and the rate limit', () => {
    expect(checkSummary({ run: 0, missed: 0, paused: 0, rate_limited: 0 })).toBe('No new matching email');
    expect(checkSummary({ run: 1, missed: 2, paused: 0, rate_limited: 3 })).toBe(
      '1 new email started · 3 over the hourly limit · 2 arrived while closed',
    );
    expect(missedNote({ missed_count: 2, process_backlog: false })).toBe('2 missed while closed');
    expect(missedNote({ missed_count: 2, process_backlog: true })).toBeNull();
    expect(statusBadge({ running: false, last_status: 'rate limited' })?.label).toBe('paused by rate limit');
  });
});

import { create } from 'zustand';
import { api, errMsg } from '../api/client';
import type { EmailTrigger, EmailTriggerInput, EmailTriggerStatus } from '../api/types';
import { useUi } from './ui';

/** An email-trigger rule being created (id null) or edited (SPEC §30). */
export interface EmailTriggerDraft extends EmailTriggerInput {
  id: string | null;
}

interface EmailTriggersState {
  rules: EmailTrigger[];
  status: EmailTriggerStatus | null;
  loaded: boolean;
  editing: EmailTriggerDraft | null;
  refresh(): Promise<void>;
  openEditor(d: EmailTriggerDraft): void;
  closeEditor(): void;
  save(d: EmailTriggerDraft): Promise<boolean>;
  toggle(r: EmailTrigger): Promise<void>;
  remove(r: Pick<EmailTrigger, 'id' | 'name'>): Promise<boolean>;
  checkNow(r: EmailTrigger): Promise<void>;
}

const fail = (e: unknown) => useUi.getState().toast('error', errMsg(e));

export const useEmailTriggers = create<EmailTriggersState>((set, get) => ({
  rules: [],
  status: null,
  loaded: false,
  editing: null,
  async refresh() {
    try {
      const [rules, status] = await Promise.all([api.emailTriggers(), api.emailTriggerStatus()]);
      set({ rules, status, loaded: true });
    } catch {
      set({ loaded: true });
    }
  },
  openEditor: (d) => set({ editing: d }),
  closeEditor: () => set({ editing: null }),
  async save(d) {
    const { id, ...body } = d;
    try {
      if (id) await api.updateEmailTrigger(id, body);
      else await api.createEmailTrigger(body);
      set({ editing: null });
      useUi.getState().toast('success', id ? 'Email trigger updated' : `Watching email for “${body.name}”`);
      await get().refresh();
      void window.cowork?.schedulesChanged?.();
      return true;
    } catch (e) {
      fail(e);
      return false;
    }
  },
  async toggle(r) {
    try {
      await api.updateEmailTrigger(r.id, { enabled: !r.enabled });
      await get().refresh();
      void window.cowork?.schedulesChanged?.();
    } catch (e) {
      fail(e);
    }
  },
  async remove(r) {
    try {
      await api.deleteEmailTrigger(r.id);
      set({ editing: null });
      useUi.getState().toast('info', `Stopped watching email for “${r.name}”`);
      await get().refresh();
      void window.cowork?.schedulesChanged?.();
      return true;
    } catch (e) {
      fail(e);
      return false;
    }
  },
  async checkNow(r) {
    try {
      const out = await api.checkEmailTrigger(r.id);
      useUi.getState().toast('info', checkSummary(out));
      await get().refresh();
    } catch (e) {
      fail(e);
    }
  },
}));

/** "from finance@acme.com · *.xlsx → Skill" — the one-line summary shown in the Left Pane (same as the backend). */
export function emailTriggerLine(
  r: Pick<EmailTriggerInput, 'sender' | 'subject_contains' | 'attachment_pattern'>,
  skillName?: string,
): string {
  const bits = [r.sender ? `from ${r.sender}` : 'any sender'];
  if (r.subject_contains) bits.push(`“${r.subject_contains}”`);
  if (r.attachment_pattern) bits.push(r.attachment_pattern);
  return bits.join(' · ') + (skillName ? ` → ${skillName}` : '');
}

/** Toast text after "Check now". */
export function checkSummary(o: { run: number; missed: number; paused: number; rate_limited: number }): string {
  const parts: string[] = [];
  if (o.run) parts.push(`${o.run} new email${o.run === 1 ? '' : 's'} started`);
  if (o.paused) parts.push(`${o.paused} skipped (paused)`);
  if (o.rate_limited) parts.push(`${o.rate_limited} over the hourly limit`);
  if (o.missed) parts.push(`${o.missed} arrived while closed`);
  return parts.length ? parts.join(' · ') : 'No new matching email';
}

/** Client-side checks before saving; the backend validates again. */
export function emailDraftProblem(d: EmailTriggerInput): string | null {
  if (!d.name.trim()) return 'Give the rule a name';
  if (!d.sender.trim() && !d.subject_contains.trim() && !d.body_contains.trim() && !d.attachment_pattern.trim())
    return 'Add at least one condition: a sender, subject, body word or attachment type';
  if (!d.save_folder.trim()) return 'Pick a folder for the attachments';
  if (!d.skill_id) return 'Pick a skill to run';
  if (!(Number.isInteger(d.max_runs_per_hour) && d.max_runs_per_hour >= 1 && d.max_runs_per_hour <= 60))
    return 'Runs per hour must be 1–60';
  return null;
}

/** Short badge for the list, beyond the shared run status. */
export function missedNote(r: Pick<EmailTrigger, 'missed_count' | 'process_backlog'>): string | null {
  return r.missed_count > 0 && !r.process_backlog ? `${r.missed_count} missed while closed` : null;
}

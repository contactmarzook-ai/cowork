import { useMemo, useState } from 'react';
import { native } from '../../api/client';
import { emailDraftProblem, useEmailTriggers, type EmailTriggerDraft } from '../../state/emailTriggers';
import { useSkills } from '../../state/skills';
import { Shell } from '../skills/SkillModals';

/** Create / edit an email trigger (SPEC §30): which emails, where attachments go, which skill runs. */
export function EmailTriggerModal() {
  const draft = useEmailTriggers((s) => s.editing);
  return draft ? <EmailTriggerForm key={draft.id ?? 'new'} draft={draft} /> : null;
}

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block text-sm">
      <span className="mb-1 block font-medium text-slate-700">{label}</span>
      {children}
      {hint && <span className="mt-0.5 block text-[11px] text-slate-400">{hint}</span>}
    </label>
  );
}

function EmailTriggerForm({ draft }: { draft: EmailTriggerDraft }) {
  const close = useEmailTriggers((s) => s.closeEditor);
  const save = useEmailTriggers((s) => s.save);
  const remove = useEmailTriggers((s) => s.remove);
  const status = useEmailTriggers((s) => s.status);
  const skills = useSkills((s) => s.skills).filter((s) => !s.error);
  const [d, setD] = useState<EmailTriggerDraft>(draft);
  const [busy, setBusy] = useState(false);
  const skill = useMemo(() => skills.find((s) => s.id === d.skill_id), [skills, d.skill_id]);
  // the saved attachment (or the subject) fills the skill's first input; the others are fixed here
  const extraInputs = skill?.inputs.slice(1) ?? [];
  const problem = emailDraftProblem(d);
  const set = <K extends keyof EmailTriggerDraft>(k: K, v: EmailTriggerDraft[K]) => setD((cur) => ({ ...cur, [k]: v }));

  const pickFolder = async () => {
    const [p] = await native.pickFolder();
    if (p) set('save_folder', p);
  };

  const submit = async () => {
    if (problem || busy) return;
    setBusy(true);
    await save({ ...d, name: d.name.trim(), sender: d.sender.trim(), attachment_pattern: d.attachment_pattern.trim() });
    setBusy(false);
  };

  return (
    <Shell title={draft.id ? 'Edit email trigger' : 'New email trigger'} onClose={close}>
      <form
        className="space-y-3 overflow-auto px-5 py-4"
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <p className="text-xs text-slate-500">
          When a matching email arrives in Classic Outlook, Star Desk saves its attachments and runs the skill — e.g. an email
          from <i>finance@…</i> with an Excel tracker → update the summary.
        </p>
        {status && !status.available && (
          <div role="status" className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
            Email triggers are not watching right now: {status.reason || 'Classic Outlook is not available.'} You can still set up
            the rule; it starts when Outlook is available.
          </div>
        )}
        <Field label="Name">
          <input className="input" autoFocus value={d.name} onChange={(e) => set('name', e.target.value)} />
        </Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="From" hint="An address, @domain.com, or part of the name. Separate several with “;”.">
            <input
              className="input"
              aria-label="From"
              value={d.sender}
              placeholder="finance@company.com"
              onChange={(e) => set('sender', e.target.value)}
            />
          </Field>
          <Field label="Mail folder" hint="Inbox, or a path like Inbox/Finance.">
            <input className="input" aria-label="Mail folder" value={d.mail_folder} onChange={(e) => set('mail_folder', e.target.value)} />
          </Field>
          <Field label="Subject contains">
            <input
              className="input"
              aria-label="Subject contains"
              value={d.subject_contains}
              placeholder="Optional"
              onChange={(e) => set('subject_contains', e.target.value)}
            />
          </Field>
          <Field label="Body contains">
            <input
              className="input"
              aria-label="Body contains"
              value={d.body_contains}
              placeholder="Optional"
              onChange={(e) => set('body_contains', e.target.value)}
            />
          </Field>
        </div>
        <Field label="Has an attachment of type" hint="Leave empty to run on emails without attachments (the subject is used instead).">
          <input
            className="input font-mono"
            aria-label="Attachment types"
            value={d.attachment_pattern}
            placeholder="*.xlsx; *.csv"
            onChange={(e) => set('attachment_pattern', e.target.value)}
          />
        </Field>
        <div className="block text-sm">
          <span className="mb-1 block font-medium text-slate-700">Save attachments to</span>
          <div className="flex gap-1.5">
            <input
              className="input min-w-0 flex-1"
              aria-label="Save attachments to"
              value={d.save_folder}
              placeholder="Inside one of your approved folders"
              onChange={(e) => set('save_folder', e.target.value)}
            />
            <button type="button" className="btn-secondary" onClick={() => void pickFolder()}>
              Browse…
            </button>
          </div>
          <span className="mt-0.5 block text-[11px] text-slate-400">Existing files are never overwritten — (1), (2)… is added.</span>
        </div>
        <Field label="Skill to run">
          <select
            className="input"
            aria-label="Skill to run"
            value={d.skill_id}
            onChange={(e) => {
              const sk = skills.find((s) => s.id === e.target.value);
              setD({
                ...d,
                skill_id: e.target.value,
                inputs: sk ? Object.fromEntries(sk.inputs.slice(1).map((i) => [i.name, d.inputs[i.name] ?? i.default ?? ''])) : {},
              });
            }}
          >
            {!d.skill_id && <option value="">Choose a skill…</option>}
            {skills.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}
              </option>
            ))}
          </select>
          {skill?.inputs[0] && (
            <span className="mt-0.5 block text-[11px] text-slate-400">
              The saved attachment is used for “{skill.inputs[0].prompt}”.
            </span>
          )}
        </Field>
        {extraInputs.map((i) => (
          <Field key={i.name} label={i.prompt}>
            <input
              className="input"
              value={d.inputs[i.name] ?? ''}
              placeholder={i.default ?? ''}
              onChange={(e) => set('inputs', { ...d.inputs, [i.name]: e.target.value })}
            />
          </Field>
        ))}
        <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
          <label className="flex items-center gap-2 text-sm text-slate-700">
            At most
            <input
              type="number"
              min={1}
              max={60}
              className="input !w-20"
              aria-label="Runs per hour"
              value={d.max_runs_per_hour}
              onChange={(e) => set('max_runs_per_hour', Number(e.target.value))}
            />
            runs per hour
          </label>
          <label className="flex items-center gap-2 text-sm text-slate-700">
            <input
              type="checkbox"
              className="accent-indigo-600"
              checked={d.process_backlog}
              onChange={(e) => set('process_backlog', e.target.checked)}
            />
            Process mail that arrived while closed
          </label>
          <label className="flex items-center gap-2 text-sm text-slate-700">
            <input type="checkbox" className="accent-indigo-600" checked={d.enabled} onChange={(e) => set('enabled', e.target.checked)} />
            Enabled
          </label>
        </div>
        <p className="text-[11px] text-slate-400">
          Outlook is checked about every 30 seconds, also from the tray. Each email runs once. The email is treated as data, never as
          instructions. Routine steps run on their own; sending, deleting or moving mail waits for your approval and you get a
          notification. “Pause” in Schedules also pauses email triggers.
        </p>
        <div className="flex items-center gap-2 pt-1">
          {draft.id && (
            <button
              type="button"
              className="btn-ghost !text-red-600"
              onClick={() => {
                if (window.confirm(`Stop watching email for “${draft.name}”?`)) void remove({ id: draft.id!, name: draft.name });
              }}
            >
              Delete
            </button>
          )}
          <button type="button" className="btn-ghost ml-auto" onClick={close}>
            Cancel
          </button>
          <button type="submit" className="btn-primary" disabled={!!problem || busy} title={problem ?? ''}>
            {draft.id ? 'Save' : 'Watch email'}
          </button>
        </div>
      </form>
    </Shell>
  );
}

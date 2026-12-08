import { useMemo, useState } from 'react';
import { useApp } from '../../state/app';
import { isPreset, useSchedules, type ScheduleDraft } from '../../state/schedules';
import { useSkills } from '../../state/skills';
import { Shell } from '../skills/SkillModals';

const CUSTOM = '__custom__';

/** Create / edit a schedule: name, skill + inputs, folder, preset or custom cron. */
export function ScheduleModal() {
  const draft = useSchedules((s) => s.editing);
  return draft ? <ScheduleForm key={draft.id ?? 'new'} draft={draft} /> : null;
}

function ScheduleForm({ draft }: { draft: ScheduleDraft }) {
  const close = useSchedules((s) => s.closeEditor);
  const save = useSchedules((s) => s.save);
  const remove = useSchedules((s) => s.remove);
  const presets = useSchedules((s) => s.presets);
  const skills = useSkills((s) => s.skills).filter((s) => !s.error);
  const workspaces = useApp((s) => s.workspaces);
  const [d, setD] = useState<ScheduleDraft>(draft);
  const [mode, setMode] = useState(() => (isPreset(draft.cron_or_preset, presets) ? draft.cron_or_preset : CUSTOM));
  const [busy, setBusy] = useState(false);
  const skill = useMemo(() => skills.find((s) => s.id === d.skill_id), [skills, d.skill_id]);

  const pickSkill = (id: string) => {
    const sk = skills.find((s) => s.id === id);
    setD((cur) => ({
      ...cur,
      skill_id: id,
      name: !cur.name || skills.some((s) => s.name === cur.name) ? (sk?.name ?? cur.name) : cur.name,
      inputs: sk ? Object.fromEntries(sk.inputs.map((i) => [i.name, cur.inputs[i.name] ?? i.default ?? ''])) : {},
    }));
  };

  const missing = [
    !d.name.trim() && 'a name',
    !d.skill_id && 'a skill',
    !d.cron_or_preset.trim() && 'when to run',
    ...(skill?.inputs.filter((i) => !(d.inputs[i.name] ?? '').trim()).map((i) => i.prompt) ?? []),
  ].filter(Boolean) as string[];

  const submit = async () => {
    if (missing.length || busy) return;
    setBusy(true);
    await save({ ...d, name: d.name.trim(), cron_or_preset: d.cron_or_preset.trim() });
    setBusy(false);
  };

  return (
    <Shell title={draft.id ? 'Edit schedule' : 'New schedule'} onClose={close}>
      <form
        className="space-y-3 overflow-auto px-5 py-4"
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <label className="block text-sm">
          <span className="mb-1 block font-medium text-slate-700">Name</span>
          <input className="input" autoFocus value={d.name} onChange={(e) => setD({ ...d, name: e.target.value })} />
        </label>
        <label className="block text-sm">
          <span className="mb-1 block font-medium text-slate-700">Skill</span>
          <select className="input" value={d.skill_id} onChange={(e) => pickSkill(e.target.value)} aria-label="Skill">
            {!d.skill_id && <option value="">Choose a skill…</option>}
            {skills.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}
              </option>
            ))}
          </select>
        </label>
        {skill?.inputs.map((i) => (
          <label key={i.name} className="block text-sm">
            <span className="mb-1 block font-medium text-slate-700">{i.prompt}</span>
            <input
              className="input"
              value={d.inputs[i.name] ?? ''}
              placeholder={i.default ?? ''}
              onChange={(e) => setD({ ...d, inputs: { ...d.inputs, [i.name]: e.target.value } })}
            />
          </label>
        ))}
        <label className="block text-sm">
          <span className="mb-1 block font-medium text-slate-700">Folder</span>
          <select
            className="input"
            aria-label="Folder"
            value={d.workspace_id ?? ''}
            onChange={(e) => setD({ ...d, workspace_id: e.target.value || null })}
          >
            <option value="">Any approved folder</option>
            {workspaces.map((w) => (
              <option key={w.id} value={w.id}>
                {w.label}
              </option>
            ))}
          </select>
        </label>
        <label className="block text-sm">
          <span className="mb-1 block font-medium text-slate-700">When</span>
          <select
            className="input"
            aria-label="When"
            value={mode}
            onChange={(e) => {
              setMode(e.target.value);
              setD({ ...d, cron_or_preset: e.target.value === CUSTOM ? '' : e.target.value });
            }}
          >
            {presets.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
            <option value={CUSTOM}>Custom (cron)…</option>
          </select>
        </label>
        {mode === CUSTOM && (
          <label className="block text-sm">
            <span className="mb-1 block text-xs text-slate-500">
              5-field cron (minute hour day month weekday), e.g. <code>30 8 * * 1-5</code> = weekdays 08:30
            </span>
            <input
              className="input font-mono"
              aria-label="Cron"
              value={d.cron_or_preset}
              placeholder="30 8 * * 1-5"
              onChange={(e) => setD({ ...d, cron_or_preset: e.target.value })}
            />
          </label>
        )}
        <label className="flex items-center gap-2 text-sm text-slate-700">
          <input type="checkbox" className="accent-indigo-600" checked={d.enabled} onChange={(e) => setD({ ...d, enabled: e.target.checked })} />
          Enabled
        </label>
        <p className="text-[11px] text-slate-400">
          Runs on this PC while Star Desk is open (or in the system tray). Routine steps run on their own; anything risky — deleting,
          sending email — waits for your approval and you get a notification.
        </p>
        <div className="flex items-center gap-2 pt-1">
          {draft.id && (
            <button
              type="button"
              className="btn-ghost !text-red-600"
              onClick={() => {
                if (window.confirm(`Delete the schedule “${draft.name}”?`)) {
                  void remove({ id: draft.id! });
                  close();
                }
              }}
            >
              Delete
            </button>
          )}
          <button type="button" className="btn-ghost ml-auto" onClick={close}>
            Cancel
          </button>
          <button type="submit" className="btn-primary" disabled={missing.length > 0 || busy} title={missing.length ? `Fill in: ${missing.join(', ')}` : ''}>
            {draft.id ? 'Save' : 'Schedule'}
          </button>
        </div>
      </form>
    </Shell>
  );
}

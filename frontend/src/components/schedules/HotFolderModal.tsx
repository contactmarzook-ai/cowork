import { useMemo, useState } from 'react';
import { native } from '../../api/client';
import { draftProblem, useHotFolders, type HotFolderDraft } from '../../state/hotFolders';
import { useSkills } from '../../state/skills';
import { Shell } from '../skills/SkillModals';

/** Create / edit a hot-folder rule (SPEC §23.1): name, folder, pattern, skill, wait time, enabled. */
export function HotFolderModal() {
  const draft = useHotFolders((s) => s.editing);
  return draft ? <HotFolderForm key={draft.id ?? 'new'} draft={draft} /> : null;
}

function HotFolderForm({ draft }: { draft: HotFolderDraft }) {
  const close = useHotFolders((s) => s.closeEditor);
  const save = useHotFolders((s) => s.save);
  const remove = useHotFolders((s) => s.remove);
  const skills = useSkills((s) => s.skills).filter((s) => !s.error);
  const [d, setD] = useState<HotFolderDraft>(draft);
  const [busy, setBusy] = useState(false);
  const skill = useMemo(() => skills.find((s) => s.id === d.skill_id), [skills, d.skill_id]);
  // the new file fills the skill's first input; the others are fixed here
  const extraInputs = skill?.inputs.slice(1) ?? [];
  const problem = draftProblem(d);

  const pickFolder = async () => {
    const [p] = await native.pickFolder();
    if (p) setD((cur) => ({ ...cur, folder_path: p, name: cur.name || (p.split(/[\\/]/).filter(Boolean).pop() ?? '') }));
  };

  const submit = async () => {
    if (problem || busy) return;
    setBusy(true);
    await save({ ...d, name: d.name.trim(), glob_pattern: d.glob_pattern.trim() || '*' });
    setBusy(false);
  };

  return (
    <Shell title={draft.id ? 'Edit hot folder' : 'New hot folder'} onClose={close}>
      <form
        className="space-y-3 overflow-auto px-5 py-4"
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <p className="text-xs text-slate-500">
          When a new file lands in the folder, Star Desk runs the skill on it — e.g. drop a PDF invoice into <i>Invoices\In</i> and
          get it extracted into Excel.
        </p>
        <label className="block text-sm">
          <span className="mb-1 block font-medium text-slate-700">Name</span>
          <input className="input" autoFocus value={d.name} onChange={(e) => setD({ ...d, name: e.target.value })} />
        </label>
        <div className="block text-sm">
          <span className="mb-1 block font-medium text-slate-700">Folder to watch</span>
          <div className="flex gap-1.5">
            <input
              className="input min-w-0 flex-1"
              aria-label="Folder to watch"
              value={d.folder_path}
              placeholder="Inside one of your approved folders"
              onChange={(e) => setD({ ...d, folder_path: e.target.value })}
            />
            <button type="button" className="btn-secondary" onClick={() => void pickFolder()}>
              Browse…
            </button>
          </div>
        </div>
        <label className="block text-sm">
          <span className="mb-1 block font-medium text-slate-700">File pattern</span>
          <input
            className="input font-mono"
            aria-label="File pattern"
            value={d.glob_pattern}
            placeholder="*.pdf; *.xlsx"
            onChange={(e) => setD({ ...d, glob_pattern: e.target.value })}
          />
          <span className="mt-0.5 block text-[11px] text-slate-400">Separate several with “;”. Add **/ to include subfolders.</span>
        </label>
        <label className="block text-sm">
          <span className="mb-1 block font-medium text-slate-700">Skill to run</span>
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
            <span className="mt-0.5 block text-[11px] text-slate-400">The new file is used for “{skill.inputs[0].prompt}”.</span>
          )}
        </label>
        {extraInputs.map((i) => (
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
          <span className="mb-1 block font-medium text-slate-700">Wait until the file is quiet for (seconds)</span>
          <input
            type="number"
            min={1}
            max={300}
            className="input w-28"
            aria-label="Wait seconds"
            value={d.debounce_seconds}
            onChange={(e) => setD({ ...d, debounce_seconds: Number(e.target.value) })}
          />
        </label>
        <label className="flex items-center gap-2 text-sm text-slate-700">
          <input type="checkbox" className="accent-indigo-600" checked={d.enabled} onChange={(e) => setD({ ...d, enabled: e.target.checked })} />
          Enabled
        </label>
        <p className="text-[11px] text-slate-400">
          Temporary and half-downloaded files are skipped. Routine steps run on their own; anything risky waits for your approval and
          you get a notification. “Pause” in Schedules also pauses hot folders.
        </p>
        <div className="flex items-center gap-2 pt-1">
          {draft.id && (
            <button
              type="button"
              className="btn-ghost !text-red-600"
              onClick={() => {
                if (window.confirm(`Stop watching “${draft.name}”?`)) void remove({ id: draft.id!, name: draft.name });
              }}
            >
              Delete
            </button>
          )}
          <button type="button" className="btn-ghost ml-auto" onClick={close}>
            Cancel
          </button>
          <button type="submit" className="btn-primary" disabled={!!problem || busy} title={problem ?? ''}>
            {draft.id ? 'Save' : 'Watch folder'}
          </button>
        </div>
      </form>
    </Shell>
  );
}

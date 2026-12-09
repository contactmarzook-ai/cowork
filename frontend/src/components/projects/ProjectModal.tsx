import { useState } from 'react';
import { native } from '../../api/client';
import { addFiles, LIMITS, projectProblem, useProjects, type ProjectDraft } from '../../state/projects';
import { Shell } from '../skills/SkillModals';

/** Create / edit a project (SPEC §33.1): name, instructions, reference files, memory. */
export function ProjectModal() {
  const draft = useProjects((s) => s.editing);
  return draft ? <ProjectForm key={draft.id ?? 'new'} draft={draft} /> : null;
}

function Count({ n, max }: { n: number; max: number }) {
  return <span className={`text-[11px] ${n > max ? 'text-red-600' : 'text-slate-400'}`}>{n.toLocaleString()} / {max.toLocaleString()}</span>;
}

function ProjectForm({ draft }: { draft: ProjectDraft }) {
  const close = useProjects((s) => s.closeEditor);
  const save = useProjects((s) => s.save);
  const remove = useProjects((s) => s.remove);
  const [d, setD] = useState<ProjectDraft>(draft);
  const [busy, setBusy] = useState(false);
  const problem = projectProblem(d);

  const submit = async () => {
    if (problem || busy) return;
    setBusy(true);
    await save(d);
    setBusy(false);
  };

  return (
    <Shell title={draft.id ? 'Edit project' : 'New project'} onClose={close} wide>
      <form
        className="space-y-3 overflow-auto px-5 py-4"
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <label className="block text-sm">
          <span className="font-medium text-slate-700">Name</span>
          <input className="input mt-1" aria-label="Project name" value={d.name} autoFocus onChange={(e) => setD({ ...d, name: e.target.value })} placeholder="e.g. Q3 close, Hiring 2026, Supplier renewals" />
        </label>
        <label className="block text-sm">
          <span className="flex items-center justify-between">
            <span className="font-medium text-slate-700">Instructions</span>
            <Count n={d.instructions.length} max={LIMITS.instructions} />
          </span>
          <span className="block text-xs text-slate-500">How the assistant should work in this project's chats — tone, formats, rules.</span>
          <textarea className="input mt-1 h-24 resize-y" aria-label="Project instructions" value={d.instructions} onChange={(e) => setD({ ...d, instructions: e.target.value })} placeholder="e.g. Use INR with Indian number format. Reports go to the finance team, keep them to one page." />
        </label>
        <div className="text-sm">
          <div className="flex items-center justify-between">
            <span className="font-medium text-slate-700">Reference files</span>
            <span className="text-[11px] text-slate-400">{d.files.length} / {LIMITS.files}</span>
          </div>
          <span className="block text-xs text-slate-500">Templates, price lists, policies — the assistant reads them when relevant. They must be in an approved folder.</span>
          <ul className="mt-1 space-y-1" aria-label="Reference files">
            {d.files.map((f) => (
              <li key={f} className="flex items-center gap-2 rounded border border-slate-200 px-2 py-1 text-xs" title={f}>
                <span className="min-w-0 flex-1 truncate">{f.split(/[\\/]/).pop()}</span>
                <span className="hidden min-w-0 max-w-[50%] truncate text-slate-400 sm:block">{f}</span>
                <button type="button" className="rounded px-1 text-slate-400 hover:bg-slate-100" aria-label={`Remove ${f.split(/[\\/]/).pop()}`} onClick={() => setD({ ...d, files: d.files.filter((x) => x !== f) })}>
                  ×
                </button>
              </li>
            ))}
          </ul>
          <button type="button" className="btn-secondary mt-1.5 !py-1 text-xs" onClick={async () => setD({ ...d, files: addFiles(d.files, await native.pickFiles()) })}>
            + Add files
          </button>
        </div>
        <label className="block text-sm">
          <span className="flex items-center justify-between">
            <span className="font-medium text-slate-700">Memory</span>
            <Count n={d.memory.length} max={LIMITS.memory} />
          </span>
          <span className="block text-xs text-slate-500">
            Facts and preferences to keep between chats, one per line. The assistant may suggest lines; nothing is added without your OK.
          </span>
          <textarea className="input mt-1 h-28 resize-y font-mono text-xs" aria-label="Project memory" value={d.memory} onChange={(e) => setD({ ...d, memory: e.target.value })} placeholder={'- CFO is Anita\n- Fiscal year starts in April'} />
        </label>
        {problem && <div className="text-xs text-red-600">{problem}</div>}
        <div className="flex items-center gap-2 border-t border-slate-100 pt-3">
          {draft.id && (
            <button type="button" className="btn-ghost text-red-600" onClick={() => void remove(draft.id!)}>
              Delete project
            </button>
          )}
          <button type="button" className="btn-secondary ml-auto" onClick={close}>
            Cancel
          </button>
          <button type="submit" className="btn-primary" disabled={!!problem || busy}>
            {draft.id ? 'Save' : 'Create project'}
          </button>
        </div>
      </form>
    </Shell>
  );
}

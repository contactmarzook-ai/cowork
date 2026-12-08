import { useEffect, useState } from 'react';
import { NEW_SKILL_TEMPLATE, useSkills } from '../../state/skills';

/** Left-pane "Skills" list: click to run, ✎ to edit, + New. */
export function SkillsSection() {
  const skills = useSkills((s) => s.skills);
  const loaded = useSkills((s) => s.loaded);
  const refresh = useSkills((s) => s.refresh);
  const openRun = useSkills((s) => s.openRun);
  const edit = useSkills((s) => s.edit);
  const openEditor = useSkills((s) => s.openEditor);
  const [open, setOpen] = useState(true);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  return (
    <div className="border-t border-slate-200">
      <div className="flex items-center justify-between pr-2">
        <button className="pane-title flex items-center gap-1" onClick={() => setOpen(!open)}>
          <span className="text-[10px] text-slate-400">{open ? '▾' : '▸'}</span> Skills
        </button>
        <button
          className="btn-ghost !px-1.5 !py-0.5 text-xs"
          onClick={() => openEditor({ id: null, text: NEW_SKILL_TEMPLATE, builtin: false })}
          title="Write a new playbook"
        >
          + New
        </button>
      </div>
      {open && (
        <ul className="max-h-44 overflow-auto px-1 pb-2" aria-label="Skills">
          {loaded && skills.length === 0 && <li className="px-3 py-1 text-xs text-slate-400">No skills yet</li>}
          {skills.map((s) => (
            <li key={s.id} className="group flex items-center rounded hover:bg-slate-200/60">
              <button
                className="flex min-w-0 flex-1 items-center gap-1.5 px-2 py-1 text-left text-[13px] text-slate-700 disabled:opacity-60"
                title={s.error ? `Error: ${s.error}` : `${s.description}\n\n${s.steps.length} steps — click to run`}
                disabled={!!s.error}
                onClick={() => openRun(s)}
              >
                <span className="text-xs text-indigo-500">▶</span>
                <span className="truncate">{s.name}</span>
                {s.error && <span className="text-[10px] text-red-500">error</span>}
                {s.modified && <span className="text-[10px] text-slate-400">edited</span>}
              </button>
              <button
                className="hidden rounded px-1.5 text-xs text-slate-500 hover:bg-slate-300/60 group-hover:block"
                title="Edit skill"
                aria-label={`Edit ${s.name}`}
                onClick={() => void edit(s.id)}
              >
                ✎
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

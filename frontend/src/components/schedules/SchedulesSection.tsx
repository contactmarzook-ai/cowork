import { useEffect, useState } from 'react';
import { useApp } from '../../state/app';
import { useChat } from '../../state/chat';
import { FALLBACK_PRESETS, fmtWhen, statusBadge, useSchedules } from '../../state/schedules';
import { hotFolderLine, useHotFolders } from '../../state/hotFolders';
import { useSkills } from '../../state/skills';
import { startPolling } from '../../state/poll';

/** Left-pane "Schedules & Triggers": timed schedules (next run, last outcome, Run now, Pause all)
 *  and hot folders (SPEC §23.1: 📂 name · folder · pattern → skill, last status). */
export function SchedulesSection() {
  const schedules = useSchedules((s) => s.schedules);
  const paused = useSchedules((s) => s.paused);
  const loaded = useSchedules((s) => s.loaded);
  const refresh = useSchedules((s) => s.refresh);
  const setPaused = useSchedules((s) => s.setPaused);
  const openEditor = useSchedules((s) => s.openEditor);
  const toggle = useSchedules((s) => s.toggle);
  const runNow = useSchedules((s) => s.runNow);
  const skills = useSkills((s) => s.skills);
  const workspaces = useApp((s) => s.workspaces);
  const openThread = useChat((s) => s.openThread);
  const hot = useHotFolders((s) => s.rules);
  const hotLoaded = useHotFolders((s) => s.loaded);
  const refreshHot = useHotFolders((s) => s.refresh);
  const editHot = useHotFolders((s) => s.openEditor);
  const toggleHot = useHotFolders((s) => s.toggle);
  const [open, setOpen] = useState(true);

  useEffect(() => {
    const all = () => {
      void refresh();
      void refreshHot();
    };
    all();
    return startPolling(all, 30_000);
  }, [refresh, refreshHot]);

  const createHot = () => {
    const sk = skills.find((s) => !s.error);
    editHot({
      id: null,
      name: '',
      folder_path: '',
      glob_pattern: '*.pdf',
      skill_id: sk?.id ?? '',
      inputs: sk ? Object.fromEntries(sk.inputs.slice(1).map((i) => [i.name, i.default ?? ''])) : {},
      enabled: true,
      debounce_seconds: 3,
    });
  };
  const skillName = (id: string) => skills.find((s) => s.id === id)?.name ?? id;

  const create = () => {
    const sk = skills.find((s) => !s.error);
    openEditor({
      id: null,
      name: sk ? sk.name : '',
      skill_id: sk?.id ?? '',
      workspace_id: workspaces[0]?.id ?? null,
      inputs: sk ? Object.fromEntries(sk.inputs.map((i) => [i.name, i.default ?? ''])) : {},
      cron_or_preset: FALLBACK_PRESETS[0],
      enabled: true,
    });
  };

  return (
    <div className="border-t border-slate-200">
      <div className="flex items-center justify-between pr-2">
        <button className="pane-title flex items-center gap-1 whitespace-nowrap" onClick={() => setOpen(!open)}>
          <span className="text-[10px] text-slate-400">{open ? '▾' : '▸'}</span> Schedules &amp; Triggers
          {paused && <span className="ml-1 rounded bg-amber-100 px-1 text-[10px] font-medium normal-case text-amber-700">paused</span>}
        </button>
        {schedules.length + hot.length > 0 && (
          <button
            className="btn-ghost !px-1.5 !py-0.5 text-xs"
            onClick={() => void setPaused(!paused)}
            title={paused ? 'Resume all schedules and hot folders' : 'Pause all schedules and hot folders'}
            aria-label={paused ? 'Resume all schedules' : 'Pause all schedules'}
          >
            {paused ? 'Resume' : 'Pause'}
          </button>
        )}
      </div>
      {open && (
        <div className="-mt-1 flex gap-0.5 px-2 pb-0.5">
          <button className="btn-ghost whitespace-nowrap !px-1.5 !py-0.5 text-xs" onClick={create} title="Run a skill on a schedule">
            + Schedule
          </button>
          <button
            className="btn-ghost whitespace-nowrap !px-1.5 !py-0.5 text-xs"
            onClick={createHot}
            title="Run a skill whenever a new file lands in a folder"
          >
            + Hot folder
          </button>
        </div>
      )}
      {open && (
        <ul className="max-h-56 overflow-auto px-1 pb-2" aria-label="Schedules">
          {loaded && hotLoaded && schedules.length === 0 && hot.length === 0 && (
            <li className="px-3 py-1 text-xs text-slate-400">
              Nothing yet — run a skill every weekday, or whenever a file lands in a folder.
            </li>
          )}
          {schedules.map((s) => {
            const badge = statusBadge(s);
            return (
              <li key={s.id} className="group flex items-start gap-1 rounded px-1 py-1 hover:bg-slate-200/60">
                <input
                  type="checkbox"
                  className="mt-1 h-3 w-3 accent-indigo-600"
                  checked={s.enabled}
                  onChange={() => void toggle(s)}
                  title={s.enabled ? 'Enabled — click to disable' : 'Disabled — click to enable'}
                  aria-label={`Enable ${s.name}`}
                />
                <button
                  className="min-w-0 flex-1 text-left"
                  onClick={() => openEditor({ ...s })}
                  title={`${s.description}${s.skill_name ? `\nSkill: ${s.skill_name}` : ''}${s.workspace_label ? `\nFolder: ${s.workspace_label}` : ''}${
                    s.last_status?.startsWith('failed') ? `\n${s.last_status}` : ''
                  }\nClick to edit`}
                >
                  <div className={`truncate text-[13px] ${s.enabled ? 'text-slate-700' : 'text-slate-400 line-through'}`}>⏰ {s.name}</div>
                  <div className="flex gap-1.5 text-[11px] text-slate-500">
                    <span>{s.enabled && !paused ? `Next: ${fmtWhen(s.next_run_at)}` : s.description}</span>
                    {badge && <span className={badge.cls}>· {badge.label}</span>}
                  </div>
                </button>
                <div className="hidden shrink-0 gap-0.5 group-hover:flex">
                  {s.last_thread_id && (
                    <button
                      className="rounded px-1 text-xs text-slate-500 hover:bg-slate-300/60"
                      title="Open the last run"
                      aria-label={`Open last run of ${s.name}`}
                      onClick={() => void openThread(s.last_thread_id!)}
                    >
                      ↗
                    </button>
                  )}
                  <button
                    className="rounded px-1 text-xs text-indigo-600 hover:bg-indigo-100 disabled:opacity-40"
                    title="Run now"
                    aria-label={`Run ${s.name} now`}
                    disabled={s.running}
                    onClick={() => void runNow(s)}
                  >
                    ▶
                  </button>
                </div>
              </li>
            );
          })}
          {hot.map((r) => {
            const badge = statusBadge(r);
            return (
              <li key={r.id} className="group flex items-start gap-1 rounded px-1 py-1 hover:bg-slate-200/60" aria-label={`Hot folder ${r.name}`}>
                <input
                  type="checkbox"
                  className="mt-1 h-3 w-3 accent-indigo-600"
                  checked={r.enabled}
                  onChange={() => void toggleHot(r)}
                  title={r.enabled ? 'Watching — click to stop' : 'Stopped — click to watch'}
                  aria-label={`Enable ${r.name}`}
                />
                <button
                  className="min-w-0 flex-1 text-left"
                  onClick={() => editHot({ ...r })}
                  title={`${r.folder_path}\nPattern: ${r.glob_pattern}\nSkill: ${skillName(r.skill_id)}${
                    r.last_file ? `\nLast file: ${r.last_file}` : ''
                  }${r.last_status?.startsWith('failed') ? `\n${r.last_status}` : ''}\nClick to edit`}
                >
                  <div className={`truncate text-[13px] ${r.enabled ? 'text-slate-700' : 'text-slate-400 line-through'}`}>📂 {r.name}</div>
                  <div className="flex gap-1.5 text-[11px] text-slate-500">
                    <span className="truncate">{r.exists ? hotFolderLine(r, skillName(r.skill_id)) : 'Folder not found'}</span>
                    {badge && <span className={`shrink-0 ${badge.cls}`}>· {badge.label}</span>}
                  </div>
                </button>
                {r.last_thread_id && (
                  <button
                    className="hidden shrink-0 rounded px-1 text-xs text-slate-500 hover:bg-slate-300/60 group-hover:block"
                    title="Open the last run"
                    aria-label={`Open last run of ${r.name}`}
                    onClick={() => void openThread(r.last_thread_id!)}
                  >
                    ↗
                  </button>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

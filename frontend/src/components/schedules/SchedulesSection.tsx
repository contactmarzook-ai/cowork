import { useEffect, useState } from 'react';
import { useApp } from '../../state/app';
import { useChat } from '../../state/chat';
import { FALLBACK_PRESETS, fmtWhen, statusBadge, useSchedules } from '../../state/schedules';
import { useSkills } from '../../state/skills';

/** Left-pane "Schedules": next run, last outcome, enable toggle, Run now, Pause all. */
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
  const [open, setOpen] = useState(true);

  useEffect(() => {
    void refresh();
    const t = setInterval(() => void refresh(), 60_000);
    return () => clearInterval(t);
  }, [refresh]);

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
        <button className="pane-title flex items-center gap-1" onClick={() => setOpen(!open)}>
          <span className="text-[10px] text-slate-400">{open ? '▾' : '▸'}</span> Schedules
          {paused && <span className="ml-1 rounded bg-amber-100 px-1 text-[10px] font-medium normal-case text-amber-700">paused</span>}
        </button>
        <div className="flex items-center gap-0.5">
          {schedules.length > 0 && (
            <button
              className="btn-ghost !px-1.5 !py-0.5 text-xs"
              onClick={() => void setPaused(!paused)}
              title={paused ? 'Resume all schedules' : 'Pause all schedules'}
              aria-label={paused ? 'Resume all schedules' : 'Pause all schedules'}
            >
              {paused ? 'Resume' : 'Pause'}
            </button>
          )}
          <button className="btn-ghost !px-1.5 !py-0.5 text-xs" onClick={create} title="Run a skill on a schedule">
            + New
          </button>
        </div>
      </div>
      {open && (
        <ul className="max-h-44 overflow-auto px-1 pb-2" aria-label="Schedules">
          {loaded && schedules.length === 0 && (
            <li className="px-3 py-1 text-xs text-slate-400">No schedules yet — run a skill every weekday, Friday…</li>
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
        </ul>
      )}
    </div>
  );
}

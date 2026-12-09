import { useEffect, useState } from 'react';
import { useChat } from '../../state/chat';
import { useFlows } from '../../state/flows';
import { draftFrom, EMPTY_PROJECT, useProjects } from '../../state/projects';

/** Left-pane "Projects" (SPEC §33.1): click a project to start a chat in it; ✎ edits it. */
export function ProjectsSection() {
  const list = useProjects((s) => s.list);
  const loaded = useProjects((s) => s.loaded);
  const refresh = useProjects((s) => s.refresh);
  const openEditor = useProjects((s) => s.openEditor);
  const current = useChat((s) => s.projectId);
  const newThread = useChat((s) => s.newThread);
  const threads = useChat((s) => s.threads);
  const [expanded, setExpanded] = useState(true);

  useEffect(() => {
    void refresh();
  }, [refresh, threads.length]);

  return (
    <>
      <div className="flex items-center justify-between border-t border-slate-200 pr-2">
        <button className="pane-title flex items-center gap-1 whitespace-nowrap" onClick={() => setExpanded(!expanded)} aria-expanded={expanded}>
          <span className="text-[10px]">{expanded ? '▾' : '▸'}</span> Projects
        </button>
        <button className="btn-ghost !px-1.5 !py-0.5 text-xs" onClick={() => openEditor({ ...EMPTY_PROJECT })} title="Instructions, reference files and memory shared by a set of chats">
          + Project
        </button>
      </div>
      {expanded && (
        <ul className="max-h-40 overflow-auto px-1 pb-2" aria-label="Projects">
          {loaded && list.length === 0 && (
            <li className="px-3 py-1 text-xs text-slate-400">Group chats with shared instructions, files and memory.</li>
          )}
          {list.map((p) => (
            <li key={p.id} className="group flex items-center">
              <button
                className={`flex min-w-0 flex-1 items-center gap-1.5 rounded px-2 py-1 text-left text-[13px] ${
                  p.id === current ? 'bg-slate-200/70 text-slate-900' : 'text-slate-700 hover:bg-slate-200/60'
                }`}
                onClick={() => {
                  useFlows.getState().close();
                  newThread(p.id);
                }}
                title={`New chat in ${p.name}`}
              >
                <span aria-hidden>🗂️</span>
                <span className="min-w-0 flex-1 truncate">{p.name}</span>
                {p.pending_suggestions > 0 && (
                  <span className="shrink-0 rounded-full bg-amber-100 px-1.5 text-[10px] text-amber-700" title="Memory suggestions waiting">
                    {p.pending_suggestions}
                  </span>
                )}
                <span className="shrink-0 text-[11px] text-slate-400">{p.chats}</span>
              </button>
              <button
                className="hidden shrink-0 rounded px-1 text-[11px] text-slate-400 hover:bg-slate-300/60 group-hover:block"
                aria-label={`Edit ${p.name}`}
                title="Edit project"
                onClick={() => openEditor(draftFrom(p))}
              >
                ✎
              </button>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

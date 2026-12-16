import { useEffect, useState } from 'react';
import { useFlows } from '../../state/flows';

/** Left-pane "Flows" (SPEC §27.2): saved deterministic flows; click one to open it in the centre pane. */
export function FlowsSection() {
  const list = useFlows((s) => s.list);
  const loaded = useFlows((s) => s.loaded);
  const refresh = useFlows((s) => s.refresh);
  const open = useFlows((s) => s.open);
  const openNew = useFlows((s) => s.openNew);
  const current = useFlows((s) => s.draft?.id ?? null);
  const [expanded, setExpanded] = useState(true);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  return (
    <>
      <div className="flex items-center justify-between border-t border-slate-200 pr-2">
        <button className="pane-title flex items-center gap-1 whitespace-nowrap" onClick={() => setExpanded(!expanded)} aria-expanded={expanded}>
          <span className="text-[10px]">{expanded ? '▾' : '▸'}</span> Flows
        </button>
        <button className="btn-ghost !px-1.5 !py-0.5 text-xs" onClick={openNew} title="Build a step-by-step flow that runs without the AI">
          + New flow
        </button>
      </div>
      {expanded && (
        <ul className="max-h-40 overflow-auto px-1 pb-2" aria-label="Flows">
          {loaded && list.length === 0 && (
            <li className="px-3 py-1 text-xs text-slate-400">No flows yet — use “Save as flow” after a chat, or start a new one.</li>
          )}
          {list.map((f) => (
            <li key={f.id}>
              <button
                className={`flex w-full min-w-0 items-center gap-1.5 rounded px-2 py-1 text-left text-[13px] ${
                  f.id === current ? 'bg-slate-200/70 text-slate-900' : 'text-slate-700 hover:bg-slate-200/60'
                }`}
                onClick={() => void open(f.id)}
                title={f.description || f.name}
              >
                <span aria-hidden title={f.mode === 'visual' ? 'Visual flow' : undefined}>{f.mode === 'visual' ? '🖱️' : '⛓️'}</span>
                <span className="min-w-0 flex-1 truncate">{f.name}</span>
                <span className="shrink-0 text-[11px] text-slate-400">{f.steps}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

import { useEffect } from 'react';
import { api } from '../../api/client';
import { useApp } from '../../state/app';
import { ragLabel, useRag } from '../../state/rag';

/** Settings → Semantic search: opt-in index per approved folder (SPEC §21.2). */
export function SearchSettings() {
  const workspaces = useApp((s) => s.workspaces);
  const status = useRag((s) => s.status);
  const refresh = useRag((s) => s.refresh);
  const index = useRag((s) => s.index);
  const remove = useRag((s) => s.remove);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const busy = status && Object.values(status.workspaces).some((w) => w.state === 'indexing' || w.state === 'queued');
  return (
    <div className="space-y-2 text-sm">
      <p className="text-xs text-slate-500">
        Index a folder so the assistant can find passages by meaning (“which contracts mention a termination notice?”) and
        cite the file and page. Everything stays on this PC; only changed files are re-read.
      </p>
      {status?.embedder && (
        <p className="text-[11px] text-slate-400">
          Search model:{' '}
          {status.semantic ? `${status.embedder} (offline, on this PC)` : 'keyword matching (the offline embedding model is not installed)'}
        </p>
      )}
      {workspaces.length === 0 && <p className="text-xs text-slate-500">Approve a folder first.</p>}
      <ul className="space-y-1">
        {workspaces.map((w) => {
          const st = status?.workspaces[w.id];
          const indexing = st?.state === 'indexing' || st?.state === 'queued';
          return (
            <li key={w.id} className="rounded-md border border-slate-200 px-2.5 py-1.5">
              <div className="flex items-center gap-2">
                <span className="min-w-0 flex-1 truncate" title={w.path}>
                  {w.label}
                </span>
                <button
                  className="btn-secondary !px-2 !py-0.5 text-xs"
                  disabled={indexing || !w.exists}
                  onClick={() => void index(w.id)}
                  aria-label={`${st?.enabled ? 'Re-index' : 'Index'} ${w.label}`}
                >
                  {st?.enabled ? 'Re-index' : 'Index workspace'}
                </button>
                {st?.enabled && (
                  <button className="btn-ghost !px-1.5 !py-0.5 text-xs text-red-600" onClick={() => void remove(w.id)}>
                    Remove index
                  </button>
                )}
              </div>
              {st?.enabled && (
                <div className={`mt-0.5 text-[11px] ${st.state === 'error' ? 'text-red-600' : 'text-slate-500'}`}>
                  {ragLabel(st)}
                  {st.state === 'indexing' && st.current ? ` — ${st.current}` : ''}
                  {st.state === 'done' && ` · ${st.files} file${st.files === 1 ? '' : 's'}`}
                  {st.failed.length > 0 && <span className="text-amber-600"> · {st.failed.length} could not be read</span>}
                </div>
              )}
              {indexing && (
                <div className="mt-1 h-1 overflow-hidden rounded bg-slate-100">
                  <div
                    className="h-full bg-indigo-500 transition-all"
                    style={{ width: `${st && st.files_total ? Math.round((st.files_done / st.files_total) * 100) : 5}%` }}
                  />
                </div>
              )}
            </li>
          );
        })}
      </ul>
      {busy && (
        <button className="btn-ghost !py-0.5 text-xs" onClick={() => void api.ragCancel().then(() => refresh())}>
          Stop indexing
        </button>
      )}
    </div>
  );
}

import { useCallback, useEffect, useState } from 'react';
import { api, errMsg, native } from '../../api/client';
import type { Deliverable } from '../../api/types';
import { useChat } from '../../state/chat';
import { DELIVERABLE_LABEL, deliverableActions } from '../../state/plan';
import { useUi } from '../../state/ui';
import { Spinner } from '../common/Spinner';
import { basename, fmtDate } from '../common/util';

/** Deliverables (SPEC §31.2): every file this chat produced or changed — open, show in folder, compare with the
 *  version before, ↻ Refresh and Undo. */
export function DeliverablesTab() {
  const threadId = useChat((s) => s.threadId);
  const running = useChat((s) => s.running);
  const refreshOutput = useChat((s) => s.refreshOutput);
  const version = useUi((s) => s.historyVersion);
  const bump = useUi((s) => s.bumpHistory);
  const toast = useUi((s) => s.toast);
  const setPreview = useUi((s) => s.setPreview);
  const setLoading = useUi((s) => s.setPreviewLoading);
  const [items, setItems] = useState<Deliverable[] | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!threadId) {
      setItems([]);
      return;
    }
    try {
      setItems(await api.deliverables(threadId));
    } catch (e) {
      toast('error', `Deliverables: ${errMsg(e)}`);
      setItems([]);
    }
  }, [threadId, toast]);

  useEffect(() => {
    void load();
  }, [load, version, running]);

  const preview = async (d: Deliverable) => {
    if (!d.path) return;
    setLoading(true);
    try {
      setPreview(await api.preview(d.path), d.name);
    } catch (e) {
      setLoading(false);
      toast('error', errMsg(e));
    }
  };
  const compare = async (d: Deliverable) => {
    setLoading(true);
    try {
      setPreview(await api.compareDeliverable(d.op_id!), `Changes: ${d.name}`);
    } catch (e) {
      setLoading(false);
      toast('error', errMsg(e));
    }
  };
  const undo = async (d: Deliverable) => {
    setBusy(d.key);
    try {
      const r = await api.undo(d.op_id!);
      if (r.conflicts.length) toast('info', `Restored with conflicts — saved as "(restored)" copies: ${r.conflicts.map(basename).join(', ')}`);
      else toast('success', `Undone: ${d.name}`);
      bump();
    } catch (e) {
      toast('error', `Undo failed: ${errMsg(e)}`);
    } finally {
      setBusy(null);
    }
  };

  if (!threadId) return <div className="p-6 text-center text-sm text-slate-400">Open a chat to see the files it produced or changed.</div>;
  if (!items)
    return (
      <div className="flex justify-center p-6">
        <Spinner />
      </div>
    );
  if (!items.length)
    return (
      <div className="p-6 text-center text-sm text-slate-400">
        No files yet. Everything this chat creates or changes is listed here, with Open, Compare, ↻ Refresh and Undo.
      </div>
    );

  return (
    <ul className="space-y-2 p-3" aria-label="Deliverables">
      {items.map((d) => {
        const a = deliverableActions(d);
        const tag = DELIVERABLE_LABEL[d.kind] ?? { icon: '•', label: d.kind };
        return (
          <li key={d.key} className={`card p-2.5 ${d.undone || (!d.exists && d.path) ? 'opacity-60' : ''}`}>
            <button className="flex w-full min-w-0 items-start gap-2 text-left" disabled={!a.open} onClick={() => void preview(d)} title={d.path ?? d.name}>
              <span aria-hidden>{tag.icon}</span>
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-medium text-slate-800">{d.name}</div>
                <div className="truncate text-[11px] text-slate-400">
                  {tag.label}
                  {d.from_path ? ` from ${basename(d.from_path)}` : ''}
                  {d.at ? ` · ${fmtDate(d.at)}` : ''}
                  {d.undone ? ' · undone' : d.path && !d.exists && d.kind !== 'deleted' ? ' · no longer there' : ''}
                </div>
              </div>
            </button>
            <div className="mt-1.5 flex flex-wrap justify-end gap-1">
              {a.open && (
                <button className="btn-ghost !px-2 !py-0.5 text-xs" onClick={() => native.openPath(d.path!)}>
                  Open
                </button>
              )}
              {a.folder && (
                <button className="btn-ghost !px-2 !py-0.5 text-xs" onClick={() => native.reveal(d.path!)}>
                  Show in folder
                </button>
              )}
              {a.compare && (
                <button className="btn-ghost !px-2 !py-0.5 text-xs" onClick={() => void compare(d)}>
                  Compare
                </button>
              )}
              {a.refresh && (
                <button
                  className="btn-ghost !px-2 !py-0.5 text-xs"
                  disabled={running}
                  title="Run the request that made this file again with the current data"
                  onClick={() => void refreshOutput(d.path!, threadId)}
                >
                  ↻ Refresh
                </button>
              )}
              {a.undo && (
                <button className="btn-secondary !px-2 !py-0.5 text-xs" disabled={busy === d.key} onClick={() => void undo(d)}>
                  {busy === d.key ? <Spinner className="h-3 w-3" /> : '↶'} Undo
                </button>
              )}
            </div>
          </li>
        );
      })}
    </ul>
  );
}

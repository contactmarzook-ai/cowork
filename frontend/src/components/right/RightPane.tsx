import { useCallback, useEffect, useState } from 'react';
import { api, errMsg } from '../../api/client';
import type { HistoryEntry } from '../../api/types';
import { useUi } from '../../state/ui';
import { Spinner } from '../common/Spinner';
import { basename, fmtDate, TIER_CLASS } from '../common/util';
import { DeliverablesTab } from './DeliverablesTab';
import { MemoryTab } from './MemoryTab';
import { PreviewView } from './PreviewView';

const ACTION_ICON: Record<string, string> = {
  modified: '✏️',
  created: '➕',
  deleted: '🗑️',
  moved: '↪️',
  overwritten: '♻️',
};

function HistoryList() {
  const [entries, setEntries] = useState<HistoryEntry[] | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const version = useUi((s) => s.historyVersion);
  const bump = useUi((s) => s.bumpHistory);
  const toast = useUi((s) => s.toast);
  const setPreview = useUi((s) => s.setPreview);
  const setLoading = useUi((s) => s.setPreviewLoading);

  const load = useCallback(async () => {
    try {
      setEntries(await api.history());
    } catch (e) {
      toast('error', `History: ${errMsg(e)}`);
      setEntries([]);
    }
  }, [toast]);

  useEffect(() => {
    void load();
  }, [load, version]);

  const undo = async (e: HistoryEntry) => {
    setBusy(e.op_id);
    try {
      const r = await api.undo(e.op_id);
      if (r.conflicts.length)
        toast('info', `Restored with conflicts — saved as "(restored)" copies: ${r.conflicts.map(basename).join(', ')}`);
      else toast('success', `Undone: ${e.summary}`);
      bump();
    } catch (err) {
      toast('error', `Undo failed: ${errMsg(err)}`);
    } finally {
      setBusy(null);
    }
  };

  const diff = async (e: HistoryEntry) => {
    setLoading(true);
    try {
      setPreview(await api.diff(e.op_id), `Changes: ${e.summary}`);
    } catch (err) {
      setLoading(false);
      toast('error', errMsg(err));
    }
  };

  if (!entries)
    return (
      <div className="flex justify-center p-6">
        <Spinner />
      </div>
    );
  if (!entries.length)
    return <div className="p-6 text-center text-sm text-slate-400">No changes yet. Every file change appears here with a 1-click Undo.</div>;

  return (
    <ul className="space-y-2 p-3">
      {entries.map((e) => (
        <li key={e.op_id} className={`card p-2.5 ${e.undone ? 'opacity-60' : ''}`}>
          <div className="flex items-start gap-2">
            <span className={`mt-0.5 rounded px-1.5 py-0.5 text-[10px] font-semibold ${TIER_CLASS[e.tier] ?? TIER_CLASS[2]}`}>T{e.tier}</span>
            <div className="min-w-0 flex-1">
              <div className="text-sm text-slate-800">{e.summary}</div>
              <div className="text-[11px] text-slate-400">
                {fmtDate(e.created_at)} · {e.tool}
              </div>
              <ul className="mt-1 space-y-0.5">
                {e.files.slice(0, 5).map((f, i) => (
                  <li key={i} className="truncate text-[11px] text-slate-600" title={f.moved_to ? `${f.path} → ${f.moved_to}` : f.path}>
                    {ACTION_ICON[f.action] ?? '•'} {basename(f.path)}
                    {f.moved_to ? ` → ${basename(f.moved_to)}` : ''}
                  </li>
                ))}
                {e.files.length > 5 && <li className="text-[11px] text-slate-400">+{e.files.length - 5} more</li>}
              </ul>
            </div>
          </div>
          <div className="mt-2 flex justify-end gap-1.5">
            <button className="btn-ghost !px-2 !py-0.5 text-xs" onClick={() => diff(e)}>
              Diff
            </button>
            {e.undone ? (
              <span className="px-2 py-0.5 text-xs text-slate-400">Undone</span>
            ) : (
              <button className="btn-secondary !px-2 !py-0.5 text-xs" disabled={!e.undoable || busy === e.op_id} onClick={() => undo(e)}>
                {busy === e.op_id ? <Spinner className="h-3 w-3" /> : '↶'} Undo
              </button>
            )}
          </div>
        </li>
      ))}
    </ul>
  );
}

const TAB_LABEL = { preview: 'Preview', deliverables: 'Deliverables', history: 'Undo history', memory: 'Memory' } as const;

export function RightPane() {
  const tab = useUi((s) => s.rightTab);
  const setTab = useUi((s) => s.setRightTab);
  const preview = useUi((s) => s.preview);
  const title = useUi((s) => s.previewTitle);
  const loading = useUi((s) => s.previewLoading);

  return (
    <div className="flex h-full flex-col bg-slate-50">
      <div className="flex gap-1 border-b border-slate-200 px-2 pt-2">
        {(['preview', 'deliverables', 'history', 'memory'] as const).map((t) => (
          <button
            key={t}
            className={`rounded-t-md px-3 py-1.5 text-sm ${
              tab === t ? 'border border-b-0 border-slate-200 bg-surface font-medium text-slate-800' : 'text-slate-500 hover:text-slate-700'
            }`}
            onClick={() => setTab(t)}
          >
            {TAB_LABEL[t]}
          </button>
        ))}
      </div>
      <div className="min-h-0 flex-1 overflow-auto bg-surface">
        {tab === 'memory' ? (
          <MemoryTab />
        ) : tab === 'deliverables' ? (
          <DeliverablesTab />
        ) : tab === 'history' ? (
          <HistoryList />
        ) : loading ? (
          <div className="flex justify-center p-6">
            <Spinner />
          </div>
        ) : preview ? (
          <div className="p-3">
            {title && <div className="mb-2 text-sm font-medium text-slate-700">{title}</div>}
            <PreviewView p={preview} />
          </div>
        ) : (
          <div className="p-6 text-center text-sm text-slate-400">
            Click a file on the left or a result in the chat to preview it here — Excel tables, PDF/OCR text, reports and email drafts.
          </div>
        )}
      </div>
    </div>
  );
}

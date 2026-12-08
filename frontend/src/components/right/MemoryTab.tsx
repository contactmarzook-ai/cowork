import { useEffect, useState } from 'react';
import { api, errMsg } from '../../api/client';
import type { WorkspaceMemory } from '../../api/types';
import { useApp } from '../../state/app';
import { useUi } from '../../state/ui';
import { Spinner } from '../common/Spinner';
import { fmtDate } from '../common/util';

const byteLen = (s: string) => new TextEncoder().encode(s).length;
const SAVE_LIMIT = 4096;

/** Right-pane "Memory" tab: a short note per workspace that the assistant reads at the start of every chat. */
export function MemoryTab() {
  const workspaces = useApp((s) => s.workspaces);
  const toast = useUi((s) => s.toast);
  const [wsId, setWsId] = useState<string>('');
  const [mem, setMem] = useState<WorkspaceMemory | null>(null);
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!wsId && workspaces.length) setWsId(workspaces[0].id);
  }, [workspaces, wsId]);

  useEffect(() => {
    if (!wsId) return;
    let alive = true;
    setMem(null);
    api
      .memory(wsId)
      .then((m) => {
        if (!alive) return;
        setMem(m);
        setText(m.text);
      })
      .catch((e) => alive && toast('error', `Memory: ${errMsg(e)}`));
    return () => {
      alive = false;
    };
  }, [wsId, toast]);

  if (!workspaces.length) return <div className="p-6 text-center text-sm text-slate-400">Approve a folder first — notes are kept per workspace.</div>;

  const bytes = byteLen(text);
  const limit = mem?.injected_bytes_limit ?? 1024;
  const dirty = mem !== null && text !== mem.text;

  const save = async (clear = false) => {
    setBusy(true);
    try {
      if (clear) {
        await api.clearMemory(wsId);
        const m = await api.memory(wsId);
        setMem(m);
        setText('');
        toast('success', 'Notes cleared');
      } else {
        const m = await api.saveMemory(wsId, text);
        setMem(m);
        setText(m.text);
        toast('success', 'Notes saved — used from the next message');
      }
    } catch (e) {
      toast('error', errMsg(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-col gap-2 p-3">
      <label className="text-xs font-medium text-slate-600">
        Workspace
        <select className="input mt-1 !py-1 text-sm" value={wsId} onChange={(e) => setWsId(e.target.value)} aria-label="Workspace">
          {workspaces.map((w) => (
            <option key={w.id} value={w.id}>
              {w.label}
            </option>
          ))}
        </select>
      </label>
      <p className="text-xs text-slate-500">
        Things the assistant should always know when working here — names, preferred formats, where files go. It reads the first{' '}
        {limit.toLocaleString()} bytes at the start of every chat. Notes are preferences, never permission to skip an approval.
      </p>
      {mem === null ? (
        <div className="flex justify-center p-6">
          <Spinner />
        </div>
      ) : (
        <>
          <textarea
            className="input h-56 resize-y text-sm leading-relaxed"
            placeholder={'e.g.\nSign emails as "Priya, Finance Ops".\nAmounts are in INR with 2 decimals.\nPut reports in the Reports subfolder.'}
            value={text}
            onChange={(e) => setText(e.target.value)}
            aria-label="Workspace notes"
          />
          <div className="flex items-center gap-2 text-[11px]">
            <span className={bytes > SAVE_LIMIT ? 'font-medium text-red-600' : bytes > limit ? 'font-medium text-amber-600' : 'text-slate-400'}>
              {bytes.toLocaleString()} / {limit.toLocaleString()} bytes
              {bytes > SAVE_LIMIT ? ' — too long to save (4 KB max)' : bytes > limit ? ' — only the first part is used' : ''}
            </span>
            {mem.updated_at && <span className="ml-auto text-slate-400">Saved {fmtDate(mem.updated_at)}</span>}
          </div>
          <div className="flex justify-end gap-2">
            <button className="btn-ghost" disabled={busy || (!mem.text && !text)} onClick={() => void save(true)}>
              Clear
            </button>
            <button className="btn-primary" disabled={busy || !dirty || bytes > SAVE_LIMIT} onClick={() => void save()}>
              Save notes
            </button>
          </div>
        </>
      )}
    </div>
  );
}

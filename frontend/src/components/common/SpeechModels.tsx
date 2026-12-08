import { useCallback, useEffect, useRef, useState } from 'react';
import { api, errMsg, native } from '../../api/client';
import type { SpeechModels as SpeechData } from '../../api/types';
import { useUi } from '../../state/ui';
import { Spinner } from './Spinner';
import { fmtBytes } from './util';

interface Dl {
  id: string;
  bytes: number;
  total: number;
  phase: 'downloading' | 'verifying' | 'error';
  error?: string;
}

/** Settings → Local models → Speech-to-text: optional Whisper models for audio_transcribe (SPEC §22.2). */
export function SpeechModels() {
  const [data, setData] = useState<SpeechData | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [dl, setDl] = useState<Record<string, Dl>>({});
  const aborts = useRef<Record<string, AbortController>>({});
  const toast = useUi((s) => s.toast);

  const refresh = useCallback(async () => {
    try {
      setData(await api.speechModels());
    } catch {
      setData(null);
    }
  }, []);

  useEffect(() => {
    void refresh();
    const cur = aborts.current;
    return () => Object.values(cur).forEach((a) => a.abort());
  }, [refresh]);

  const drop = (id: string) =>
    setDl((d) => {
      const n = { ...d };
      delete n[id];
      return n;
    });

  const download = async (id: string) => {
    try {
      const { download_id } = await api.downloadSpeechModel(id);
      const ctrl = new AbortController();
      aborts.current[id] = ctrl;
      setDl((d) => ({ ...d, [id]: { id: download_id, bytes: 0, total: 0, phase: 'downloading' } }));
      await api.downloadEvents(
        download_id,
        (ev, ed) => {
          if (ev === 'progress') setDl((d) => (d[id] ? { ...d, [id]: { ...d[id], bytes: ed.bytes ?? 0, total: ed.total ?? 0 } } : d));
          else if (ev === 'verifying') setDl((d) => (d[id] ? { ...d, [id]: { ...d[id], phase: 'verifying' } } : d));
          else if (ev === 'done') {
            drop(id);
            toast('success', 'Speech model ready — you can now transcribe recordings');
            void refresh();
          } else if (ev === 'error') {
            setDl((d) => (d[id] ? { ...d, [id]: { ...d[id], phase: 'error', error: ed.message } } : d));
            toast('error', `Download failed: ${ed.message}`);
          }
        },
        ctrl.signal,
      );
    } catch (e) {
      if (!(e instanceof DOMException && e.name === 'AbortError')) toast('error', `Download failed: ${errMsg(e)}`);
    }
  };

  const cancel = async (id: string) => {
    aborts.current[id]?.abort();
    const d = dl[id];
    if (d) await api.cancelDownload(d.id).catch(() => undefined);
    drop(id);
  };

  const act = async (key: string, fn: () => Promise<unknown>, ok?: string) => {
    setBusy(key);
    try {
      await fn();
      if (ok) toast('success', ok);
      await refresh();
    } catch (e) {
      toast('error', errMsg(e));
    } finally {
      setBusy(null);
    }
  };

  const importFolder = async () => {
    const [p] = await native.pickFolder();
    if (p) await act('import', () => api.importSpeechModel(p), 'Speech model imported');
  };

  if (!data) return null;
  return (
    <div className="space-y-2" aria-label="Speech-to-text models">
      <div className="flex items-center justify-between">
        <span className="label mb-0">Speech-to-text (optional)</span>
        <button className="btn-secondary !py-1 text-xs" onClick={importFolder} disabled={busy === 'import'}>
          {busy === 'import' ? <Spinner className="h-3 w-3" /> : '⬆'} Import model folder…
        </button>
      </div>
      <p className="text-xs text-slate-500">
        Lets the assistant turn meeting recordings (.mp3, .wav, .m4a, .ogg) into text on this PC. Only needed for audio.
        {!data.engine_available && ' (Not available in this build.)'}
      </p>
      {data.installed.length > 0 && (
        <ul className="divide-y divide-slate-100 rounded-md border border-slate-200">
          {data.installed.map((m) => (
            <li key={m.id} className="flex items-center gap-2 px-3 py-1.5 text-sm">
              <span className="min-w-0 flex-1 truncate">{m.id}</span>
              <span className="text-xs text-slate-400">{fmtBytes(m.size_bytes)}</span>
              {m.active ? (
                <span className="rounded bg-emerald-100 px-2 py-0.5 text-xs font-medium text-emerald-700">Active</span>
              ) : (
                <button className="btn-secondary !py-0.5 text-xs" disabled={!!busy} onClick={() => act(m.id, () => api.activateSpeechModel(m.id))}>
                  Use
                </button>
              )}
              <button
                className="btn-ghost !px-1.5 !py-0.5 text-xs text-red-600"
                disabled={!!busy}
                onClick={() => window.confirm(`Move ${m.id} to the Recycle Bin?`) && act(m.id, () => api.deleteSpeechModel(m.id))}
              >
                Delete
              </button>
            </li>
          ))}
        </ul>
      )}
      <ul className="space-y-2">
        {data.catalog
          .filter((c) => !c.installed)
          .map((c) => {
            const d = dl[c.id];
            const pct = d && d.total ? Math.min(100, (d.bytes / d.total) * 100) : 0;
            return (
              <li key={c.id} className="rounded-md border border-slate-200 p-2.5">
                <div className="flex items-start gap-3">
                  <div className="min-w-0 flex-1">
                    <div className="text-sm font-medium text-slate-800">
                      {c.name}
                      {c.recommended && <span className="ml-1.5 text-[11px] font-normal text-indigo-600">Recommended</span>}
                    </div>
                    <div className="text-xs text-slate-500">
                      ~{fmtBytes(c.size_bytes)} · {c.description}
                    </div>
                  </div>
                  {d && d.phase !== 'error' ? (
                    <button className="btn-ghost !py-0.5 text-xs" onClick={() => cancel(c.id)}>
                      Cancel
                    </button>
                  ) : (
                    <button className="btn-primary !py-1 text-xs" disabled={!data.engine_available} onClick={() => download(c.id)}>
                      Download
                    </button>
                  )}
                </div>
                {d && (
                  <div className="mt-2">
                    <div className="h-1.5 overflow-hidden rounded bg-slate-100">
                      <div className={`h-full ${d.phase === 'error' ? 'bg-red-500' : 'bg-indigo-500'}`} style={{ width: `${d.phase === 'verifying' ? 100 : pct}%` }} />
                    </div>
                    <div className="mt-1 text-[11px] text-slate-500">
                      {d.phase === 'error' ? `Error: ${d.error}` : d.phase === 'verifying' ? 'Checking files…' : `${fmtBytes(d.bytes)} · ${pct.toFixed(0)}%`}
                    </div>
                  </div>
                )}
              </li>
            );
          })}
      </ul>
    </div>
  );
}

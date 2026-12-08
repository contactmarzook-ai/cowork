import { useCallback, useEffect, useRef, useState } from 'react';
import { api, errMsg, native } from '../../api/client';
import type { ModelsResponse } from '../../api/types';
import { useApp } from '../../state/app';
import { useUi } from '../../state/ui';
import { Spinner } from './Spinner';
import { fmtBytes } from './util';

interface DlState {
  id: string;
  bytes: number;
  total: number;
  speed: number;
  phase: 'downloading' | 'verifying' | 'done' | 'error';
  error?: string;
}

/** Shared by the onboarding wizard and the settings drawer. */
export function ModelManager({ compact = false }: { compact?: boolean }) {
  const [data, setData] = useState<ModelsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [downloads, setDownloads] = useState<Record<string, DlState>>({});
  const aborts = useRef<Record<string, AbortController>>({});
  const toast = useUi((s) => s.toast);
  const refreshHealth = useApp((s) => s.refreshHealth);

  const refresh = useCallback(async () => {
    try {
      setData(await api.models());
    } catch (e) {
      toast('error', `Could not load models: ${errMsg(e)}`);
    } finally {
      setLoading(false);
    }
  }, [toast]);

  useEffect(() => {
    void refresh();
    const current = aborts.current;
    return () => Object.values(current).forEach((a) => a.abort());
  }, [refresh]);

  const activate = async (file: string) => {
    setBusy(file);
    try {
      await api.activateModel(file);
      toast('success', `Loading ${file}…`);
      await refresh();
      setTimeout(() => void refreshHealth(), 1500);
    } catch (e) {
      toast('error', errMsg(e));
    } finally {
      setBusy(null);
    }
  };

  const remove = async (file: string) => {
    if (!window.confirm(`Move ${file} to the Recycle Bin?`)) return;
    setBusy(file);
    try {
      await api.deleteModel(file);
      await refresh();
    } catch (e) {
      toast('error', errMsg(e));
    } finally {
      setBusy(null);
    }
  };

  const importFile = async (preset?: string) => {
    const files = preset ? [preset] : await native.pickFiles([{ name: 'GGUF model', extensions: ['gguf'] }]);
    if (!files.length) return;
    setBusy('import');
    try {
      const m = await api.importModel(files[0], 'copy');
      toast('success', `Imported ${m.file}`);
      await refresh();
      if (!data?.active) await activate(m.file);
    } catch (e) {
      toast('error', `Import failed: ${errMsg(e)}`);
    } finally {
      setBusy(null);
    }
  };

  const download = async (catalogId: string) => {
    try {
      const { download_id } = await api.downloadModel(catalogId);
      const ctrl = new AbortController();
      aborts.current[catalogId] = ctrl;
      setDownloads((d) => ({ ...d, [catalogId]: { id: download_id, bytes: 0, total: 0, speed: 0, phase: 'downloading' } }));
      await api.downloadEvents(
        download_id,
        (ev, data) => {
          setDownloads((d) => {
            const cur = d[catalogId];
            if (!cur) return d;
            if (ev === 'progress')
              return { ...d, [catalogId]: { ...cur, bytes: data.bytes ?? 0, total: data.total ?? 0, speed: data.speed_bps ?? 0 } };
            if (ev === 'verifying') return { ...d, [catalogId]: { ...cur, phase: 'verifying' } };
            if (ev === 'done') return { ...d, [catalogId]: { ...cur, phase: 'done' } };
            if (ev === 'error') return { ...d, [catalogId]: { ...cur, phase: 'error', error: data.message } };
            return d;
          });
          if (ev === 'done') {
            toast('success', 'Model downloaded');
            void refresh().then(async () => {
              const file = data?.model?.file ?? data?.model;
              if (typeof file === 'string') {
                const m = await api.models().catch(() => null);
                if (m && !m.active) await activate(file);
              }
            });
          }
          if (ev === 'error') toast('error', `Download failed: ${data.message}`);
        },
        ctrl.signal,
      );
    } catch (e) {
      if (!(e instanceof DOMException && e.name === 'AbortError')) toast('error', `Download failed: ${errMsg(e)}`);
    }
  };

  const cancel = async (catalogId: string) => {
    const dl = downloads[catalogId];
    if (!dl) return;
    aborts.current[catalogId]?.abort();
    try {
      await api.cancelDownload(dl.id);
    } catch {
      /* ignore */
    }
    setDownloads((d) => {
      const n = { ...d };
      delete n[catalogId];
      return n;
    });
  };

  if (loading) {
    return (
      <div className="flex items-center gap-2 text-sm text-slate-500">
        <Spinner /> Checking models…
      </div>
    );
  }
  if (!data) return <div className="text-sm text-red-600">Model service unavailable.</div>;

  const installedFiles = new Set(data.installed.map((m) => m.file));

  return (
    <div className="space-y-4">
      <div>
        <div className="mb-1.5 flex items-center justify-between">
          <span className="label mb-0">Installed models</span>
          <button className="btn-secondary !py-1 text-xs" onClick={() => importFile()} disabled={busy === 'import'}>
            {busy === 'import' ? <Spinner className="h-3 w-3" /> : '⬆'} Import .gguf file…
          </button>
        </div>
        {(data.importable ?? []).filter((p) => !installedFiles.has(p.split(/[\\/]/).pop() ?? '')).map((p) => (
          <div key={p} className="mb-2 flex items-center justify-between rounded-md border border-emerald-200 bg-emerald-50 p-2.5 text-sm">
            <div className="min-w-0">
              <div className="font-medium text-emerald-900">Model found on this PC</div>
              <div className="truncate text-xs text-emerald-700" title={p}>{p}</div>
            </div>
            <button className="btn-primary !py-1 text-xs" onClick={() => importFile(p)} disabled={busy === 'import'}>
              Use this model
            </button>
          </div>
        ))}
        {data.installed.length === 0 ? (
          <div className="rounded-md border border-dashed border-slate-300 p-3 text-sm text-slate-500">
            No models yet. Download a recommended model below, or import a <code>.gguf</code> file you already have
            (e.g. from a USB drive).
          </div>
        ) : (
          <ul className="divide-y divide-slate-100 rounded-md border border-slate-200">
            {data.installed.map((m) => (
              <li key={m.file} className="flex items-center gap-2 px-3 py-2 text-sm">
                <span className="min-w-0 flex-1 truncate" title={m.file}>
                  {m.file}
                </span>
                <span className="text-xs text-slate-400">{fmtBytes(m.size_bytes)}</span>
                {m.active ? (
                  <span className="rounded bg-emerald-100 px-2 py-0.5 text-xs font-medium text-emerald-700">Active</span>
                ) : (
                  <>
                    <button className="btn-secondary !py-0.5 text-xs" disabled={!!busy} onClick={() => activate(m.file)}>
                      {busy === m.file ? <Spinner className="h-3 w-3" /> : 'Use'}
                    </button>
                    {!compact && (
                      <button className="btn-ghost !px-1.5 !py-0.5 text-xs text-red-600" disabled={!!busy} onClick={() => remove(m.file)}>
                        Delete
                      </button>
                    )}
                  </>
                )}
              </li>
            ))}
          </ul>
        )}
        <p className="mt-1 truncate text-[11px] text-slate-400" title={data.models_dir}>
          Folder: {data.models_dir}
        </p>
      </div>

      <div>
        <span className="label">Recommended downloads</span>
        <ul className="space-y-2">
          {data.catalog.map((c) => {
            const dl = downloads[c.catalog_id];
            const installed = c.installed ?? installedFiles.has(c.file);
            const pct = dl && dl.total ? Math.min(100, (dl.bytes / dl.total) * 100) : 0;
            const sizeText = c.size_bytes ? fmtBytes(c.size_bytes) : c.size_gb ? `${c.size_gb} GB` : '';
            return (
              <li key={c.catalog_id} className="rounded-md border border-slate-200 p-3">
                <div className="flex items-start gap-3">
                  <div className="min-w-0 flex-1">
                    <div className="text-sm font-medium text-slate-800">{c.title ?? c.catalog_id}</div>
                    <div className="text-xs text-slate-500">
                      {[sizeText, c.min_ram_gb ? `${c.min_ram_gb} GB RAM+` : '', c.notes].filter(Boolean).join(' · ')}
                    </div>
                  </div>
                  {installed ? (
                    <span className="text-xs font-medium text-emerald-600">✓ Installed</span>
                  ) : dl && dl.phase !== 'error' && dl.phase !== 'done' ? (
                    <button className="btn-ghost !py-0.5 text-xs" onClick={() => cancel(c.catalog_id)}>
                      Cancel
                    </button>
                  ) : (
                    <button className="btn-primary !py-1 text-xs" onClick={() => download(c.catalog_id)}>
                      Download
                    </button>
                  )}
                </div>
                {dl && dl.phase !== 'done' && (
                  <div className="mt-2">
                    <div className="h-1.5 overflow-hidden rounded bg-slate-100">
                      <div
                        className={`h-full ${dl.phase === 'error' ? 'bg-red-500' : 'bg-indigo-500'} transition-all`}
                        style={{ width: `${dl.phase === 'verifying' ? 100 : pct}%` }}
                      />
                    </div>
                    <div className="mt-1 text-[11px] text-slate-500">
                      {dl.phase === 'error'
                        ? `Error: ${dl.error}`
                        : dl.phase === 'verifying'
                          ? 'Verifying checksum…'
                          : `${fmtBytes(dl.bytes)} / ${fmtBytes(dl.total)} · ${fmtBytes(dl.speed)}/s · ${pct.toFixed(0)}%`}
                    </div>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      </div>
    </div>
  );
}

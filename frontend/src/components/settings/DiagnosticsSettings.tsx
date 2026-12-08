import { useCallback, useEffect, useRef, useState } from 'react';
import { api, errMsg, fileNameFrom, native, saveBlob } from '../../api/client';
import type { DoctorReport, EngineStats } from '../../api/types';
import { useApp } from '../../state/app';
import { engineLabel, FIX_LABEL, fmtMb, fmtUptime, STATUS_BADGE, worstStatus } from '../../state/diagnostics';
import { useUi } from '../../state/ui';
import { Spinner } from '../common/Spinner';
import { basename, fmtBytes } from '../common/util';

const STATS_EVERY_MS = 5000;

/** Settings → Diagnostics & Repair (SPEC §24.5): live engine stats, Doctor checks + 1-click fixes, support bundle. */
export function DiagnosticsSettings() {
  const toast = useUi((s) => s.toast);
  const mode = useApp((s) => s.settings?.llm.mode);
  const [report, setReport] = useState<DoctorReport | null>(null);
  const [checking, setChecking] = useState(false);
  const [fixing, setFixing] = useState<string | null>(null);
  const [stats, setStats] = useState<EngineStats | null>(null);
  const [bundle, setBundle] = useState<{ path: string; blob: Blob; name: string } | null>(null);
  const [bundling, setBundling] = useState(false);
  const alive = useRef(true);
  const root = useRef<HTMLDivElement>(null);
  // start checks and live stats only once the section is scrolled into view (Settings opens without the cost)
  const [seen, setSeen] = useState(typeof IntersectionObserver === 'undefined');
  useEffect(() => {
    if (seen || !root.current) return;
    const io = new IntersectionObserver((es) => es.some((e) => e.isIntersecting) && setSeen(true));
    io.observe(root.current);
    return () => io.disconnect();
  }, [seen]);

  const check = useCallback(async () => {
    setChecking(true);
    try {
      const r = await api.doctor();
      if (alive.current) setReport(r);
    } catch (e) {
      toast('error', `Diagnostics: ${errMsg(e)}`);
    } finally {
      if (alive.current) setChecking(false);
    }
  }, [toast]);

  useEffect(() => {
    alive.current = true;
    if (!seen) return;
    void check();
    // live stats only while this panel is open and the window is visible
    const tick = () => {
      if (document.visibilityState === 'visible')
        api.engineStats().then(
          (s) => alive.current && setStats(s),
          () => undefined,
        );
    };
    tick();
    const t = setInterval(tick, STATS_EVERY_MS);
    return () => {
      alive.current = false;
      clearInterval(t);
    };
  }, [check, seen]);

  const fix = async (fixId: string) => {
    setFixing(fixId);
    try {
      const r = await api.doctorFix(fixId);
      toast('success', r.message);
      setReport(r.report);
    } catch (e) {
      toast('error', errMsg(e));
    } finally {
      setFixing(null);
    }
  };

  const makeBundle = async () => {
    setBundling(true);
    try {
      const { blob, headers } = await api.supportBundle();
      const path = headers.get('X-Bundle-Path') ?? '';
      setBundle({ path, blob, name: fileNameFrom(headers, basename(path) || 'stardesk-support.zip') });
      toast('success', 'Support bundle ready — secrets and personal details were removed');
    } catch (e) {
      toast('error', errMsg(e));
    } finally {
      setBundling(false);
    }
  };

  const copyPath = async () => {
    if (!bundle) return;
    try {
      await navigator.clipboard.writeText(bundle.path);
      toast('info', 'Path copied');
    } catch {
      toast('error', 'Could not copy to the clipboard');
    }
  };

  const worst = report ? worstStatus(report.checks) : null;
  return (
    <div ref={root} className="space-y-3 text-sm">
      <div className="grid grid-cols-4 gap-1.5 text-center" aria-label="Engine stats">
        {[
          ['Speed', stats?.tokens_per_sec ? `${stats.tokens_per_sec} tok/s` : '—'],
          ['AI engine RAM', stats?.engine_ram_mb ? fmtMb(stats.engine_ram_mb) : stats ? engineLabel(stats.engine_state, mode) : '—'],
          ['App RAM', stats ? fmtMb(stats.backend_ram_mb) : '—'],
          ['Uptime', stats ? fmtUptime(stats.uptime_s) : '—'],
        ].map(([k, v]) => (
          <div key={k} className="rounded-md bg-slate-50 px-1.5 py-1">
            <div className="text-[10px] uppercase tracking-wide text-slate-400">{k}</div>
            <div className="truncate text-xs font-medium tabular-nums text-slate-700">{v}</div>
          </div>
        ))}
      </div>

      <div className="flex items-center gap-2">
        {worst && (
          <span className={`rounded px-1.5 py-0.5 text-[11px] font-medium ${STATUS_BADGE[worst].cls}`}>
            {worst === 'ok' ? 'All good' : worst === 'warn' ? 'Needs a look' : 'Problem found'}
          </span>
        )}
        <span className="text-[11px] text-slate-400">{report ? `Checked in ${report.elapsed_ms} ms` : ''}</span>
        <button className="btn-ghost ml-auto !px-2 !py-0.5 text-xs" onClick={() => void check()} disabled={checking}>
          {checking ? <Spinner className="h-3 w-3" /> : '↻'} Run checks again
        </button>
      </div>

      <ul className="space-y-1" aria-label="Health checks">
        {!report &&
          checking &&
          Array.from({ length: 7 }).map((_, i) => <li key={i} className="h-9 animate-pulse rounded-md bg-slate-100" />)}
        {report?.checks.map((c) => {
          const b = STATUS_BADGE[c.status];
          return (
            <li key={c.id} className="flex items-start gap-2 rounded-md border border-slate-200 px-2.5 py-1.5" aria-label={c.name}>
              <span className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${b.dot}`} aria-hidden />
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5">
                  <span className="text-[13px] font-medium text-slate-700">{c.name}</span>
                  <span className={`rounded px-1 text-[10px] ${b.cls}`}>{b.label}</span>
                </div>
                <div className="text-xs text-slate-500">{c.message}</div>
              </div>
              {c.fix_id && (
                <button
                  className="btn-secondary shrink-0 !px-2 !py-0.5 text-xs"
                  disabled={!!fixing}
                  onClick={() => void fix(c.fix_id!)}
                  title="Safe: only touches Star Desk's own files and settings"
                >
                  {fixing === c.fix_id ? <Spinner className="h-3 w-3" /> : null} {FIX_LABEL[c.fix_id] ?? 'Fix'}
                </button>
              )}
            </li>
          );
        })}
      </ul>

      <div className="rounded-md border border-slate-200 p-2.5">
        <div className="flex items-center gap-2">
          <div className="min-w-0 flex-1">
            <div className="text-[13px] font-medium text-slate-700">Support bundle</div>
            <div className="text-xs text-slate-500">
              Checks, settings and recent logs in one .zip — API keys removed; user names, e-mails and ID numbers masked. No
              documents.
            </div>
          </div>
          <button className="btn-secondary shrink-0 text-xs" onClick={() => void makeBundle()} disabled={bundling}>
            {bundling ? <Spinner className="h-3 w-3" /> : null} Export Support Bundle (.zip)
          </button>
        </div>
        {bundle && (
          <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[11px] text-slate-500">
            <span className="min-w-0 flex-1 truncate" title={bundle.path}>
              Saved {bundle.name} ({fmtBytes(bundle.blob.size)})
            </span>
            {window.cowork && (
              <button className="btn-ghost !px-1.5 !py-0.5 text-[11px]" onClick={() => native.reveal(bundle.path)}>
                Show in folder
              </button>
            )}
            <button className="btn-ghost !px-1.5 !py-0.5 text-[11px]" onClick={() => void copyPath()}>
              Copy path
            </button>
            <button className="btn-ghost !px-1.5 !py-0.5 text-[11px]" onClick={() => saveBlob(bundle.blob, bundle.name)}>
              Save a copy…
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

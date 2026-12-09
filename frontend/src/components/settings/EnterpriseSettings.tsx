import { useCallback, useEffect, useRef, useState } from 'react';
import { api, errMsg, native } from '../../api/client';
import type { ModelRecommendation, PolicyState, QualityStatus, UpdateListing } from '../../api/types';
import { formatSize, lockedNames, qualityProgress, scoreTone, updateHeadline } from '../../state/enterprise';
import { useUi } from '../../state/ui';

/** Small "set by your organisation" marker next to a locked control (SPEC §35.2). */
export function LockNote({ show, className = '' }: { show: boolean; className?: string }) {
  if (!show) return null;
  return (
    <span className={`inline-flex items-center gap-1 text-[11px] font-medium text-amber-700 ${className}`} title="Set by your organisation's Group Policy">
      🔒 Set by your organisation
    </span>
  );
}

/** Banner at the top of Settings when Group Policy manages this PC. */
export function PolicyBanner({ policy }: { policy: PolicyState | undefined }) {
  if (!policy?.active) return null;
  const names = lockedNames(policy);
  return (
    <div className="mx-5 mt-4 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900" role="note" aria-label="Managed by your organisation">
      <div className="font-semibold">🏢 Managed by your organisation</div>
      <div className="mt-0.5">Your IT team set: {names.join(', ') || 'defaults'}. These settings cannot be changed here.</div>
      {policy.problems.length > 0 && <div className="mt-1 text-amber-700">Policy notes: {policy.problems.join(' · ')}</div>}
    </div>
  );
}

/** Settings → Updates: signed offline update packages (SPEC §35.3). */
export function UpdatesSettings() {
  const toast = useUi((s) => s.toast);
  const [list, setList] = useState<UpdateListing | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);

  const load = useCallback(async () => {
    try {
      setList(await api.updates());
    } catch (e) {
      toast('error', `Updates: ${errMsg(e)}`);
    }
  }, [toast]);
  useEffect(() => void load(), [load]);

  const importPkg = async () => {
    const [p] = await native.pickFiles([{ name: 'Star Desk update', extensions: ['sdupdate'] }]);
    if (!p) return;
    setBusy(true);
    try {
      const r = await api.importUpdate(p);
      toast('success', `Update ${r.version} checked and ready`);
      await load();
    } catch (e) {
      toast('error', errMsg(e));
    } finally {
      setBusy(false);
    }
  };

  const install = async (version: string) => {
    setBusy(true);
    try {
      const r = await api.installUpdate(version);
      toast('success', `Installing ${version} — Star Desk will close now`);
      if (r.launched) setTimeout(() => native.quitForUpdate(), 1500);
    } catch (e) {
      toast('error', errMsg(e));
    } finally {
      setBusy(false);
      setConfirm(false);
    }
  };

  const avail = list?.available;
  return (
    <div className="space-y-2 text-sm" aria-label="Updates">
      <div className={avail ? 'font-medium text-indigo-700' : 'text-slate-700'}>{updateHeadline(list)}</div>
      {avail && (
        <div className="rounded-md border border-slate-200 px-3 py-2 text-xs text-slate-600">
          <div>
            {avail.installer} · {formatSize(avail.size)} · {avail.signed ? `✓ signed (${avail.signed_by})` : '⚠ unsigned (allowed by policy)'}
          </div>
          {avail.notes && <div className="mt-1 whitespace-pre-line text-slate-700">{avail.notes}</div>}
          {!confirm ? (
            <button className="btn-primary mt-2 !py-1 text-xs" disabled={busy} onClick={() => setConfirm(true)}>
              Install {avail.version}…
            </button>
          ) : (
            <div className="mt-2 flex items-center gap-2">
              <span>Star Desk closes while the installer runs. Your files and settings are kept.</span>
              <button className="btn-primary !py-1 text-xs" disabled={busy} onClick={() => void install(avail.version)}>
                Install now
              </button>
              <button className="btn-ghost !py-1 text-xs" onClick={() => setConfirm(false)}>
                Cancel
              </button>
            </div>
          )}
        </div>
      )}
      {list?.folder && <div className="text-xs text-slate-500">Update folder (set by IT): {list.folder}</div>}
      {list?.problems.map((p) => (
        <div key={p.path} className="text-xs text-red-600">
          {p.path.split(/[\\/]/).pop()}: {p.error}
        </div>
      ))}
      <div className="flex gap-2">
        <button className="btn-secondary !py-1 text-xs" disabled={busy} onClick={() => void importPkg()}>
          Import update package…
        </button>
        <button className="btn-ghost !py-1 text-xs" onClick={() => void load()}>
          Check again
        </button>
      </div>
      <p className="text-[11px] text-slate-400">No internet needed: IT shares signed .sdupdate files. Each package is checked (signature and checksums) before it can run.</p>
    </div>
  );
}

const TONE = { good: 'text-emerald-700', fair: 'text-amber-700', poor: 'text-red-600' } as const;

/** Diagnostics → Quality test set (SPEC §35.4): run the built-in tasks with the active model and show the score. */
export function QualitySettings() {
  const toast = useUi((s) => s.toast);
  const [st, setSt] = useState<QualityStatus | null>(null);
  const [cats, setCats] = useState<string[]>([]);
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);

  const load = useCallback(async () => {
    try {
      const s = await api.qualityStatus();
      setSt(s);
      if (!s.running && timer.current) {
        clearInterval(timer.current);
        timer.current = null;
      }
    } catch {
      /* backend restarting */
    }
  }, []);
  useEffect(() => {
    void load();
    return () => {
      if (timer.current) clearInterval(timer.current);
    };
  }, [load]);

  const poll = () => {
    if (!timer.current) timer.current = setInterval(() => void load(), 1500);
  };
  useEffect(() => {
    if (st?.running) poll();
  }, [st?.running]); // eslint-disable-line react-hooks/exhaustive-deps

  const run = async () => {
    try {
      setSt(await api.runQuality(cats));
      poll();
    } catch (e) {
      toast('error', errMsg(e));
    }
  };

  const last = st?.last;
  const pct = qualityProgress(st);
  return (
    <div className="space-y-2 text-sm" aria-label="Quality test set">
      <p className="text-xs text-slate-500">
        {st ? `${st.tasks} everyday office tasks` : 'Everyday office tasks'} run in a throw-away folder with the model you use now, and each result is checked. Use it to compare models on this PC.
      </p>
      {st && (
        <div className="flex flex-wrap gap-1">
          {Object.entries(st.categories).map(([id, label]) => {
            const on = cats.includes(id);
            return (
              <button
                key={id}
                className={`rounded-full border px-2 py-0.5 text-[11px] ${on ? 'border-indigo-500 bg-indigo-50 text-indigo-700' : 'border-slate-200 text-slate-600'}`}
                onClick={() => setCats(on ? cats.filter((c) => c !== id) : [...cats, id])}
                disabled={st.running}
              >
                {label}
              </button>
            );
          })}
        </div>
      )}
      {st?.running ? (
        <div>
          <div className="h-2 w-full overflow-hidden rounded bg-slate-200" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
            <div className="h-full bg-indigo-500 transition-all" style={{ width: `${pct}%` }} />
          </div>
          <div className="mt-1 flex items-center justify-between text-xs text-slate-500">
            <span>
              {st.done}/{st.total}
              {st.current ? ` · ${st.current}` : ''}
            </span>
            <button className="btn-ghost !py-0.5 text-xs" onClick={() => void api.cancelQuality().then(setSt)}>
              Stop
            </button>
          </div>
        </div>
      ) : (
        <button className="btn-secondary !py-1 text-xs" onClick={() => void run()}>
          Run {cats.length ? 'selected categories' : 'all tasks'}
        </button>
      )}
      {st?.error && <div className="text-xs text-red-600">{st.error}</div>}
      {last && (
        <div className="rounded-md border border-slate-200 px-3 py-2">
          <div className="flex items-baseline justify-between">
            <span className={`text-lg font-semibold ${TONE[scoreTone(last.score)]}`}>{last.score}%</span>
            <span className="text-xs text-slate-500">
              {last.passed}/{last.ran} passed · {last.model ?? 'model'} · v{last.release}
            </span>
          </div>
          <table className="mt-1 w-full text-xs">
            <tbody>
              {Object.entries(last.categories).map(([id, c]) => (
                <tr key={id} className="border-t border-slate-100">
                  <td className="py-0.5 text-slate-600">{c.label ?? st?.categories[id] ?? id}</td>
                  <td className="py-0.5 text-right text-slate-500">
                    {c.passed}/{c.tasks}
                  </td>
                  <td className={`py-0.5 text-right font-medium ${TONE[scoreTone(c.score)]}`}>{c.score}%</td>
                </tr>
              ))}
            </tbody>
          </table>
          {st?.report_path && (
            <button className="btn-ghost mt-1 !px-0 !py-0.5 text-xs text-indigo-600" onClick={() => native.openPath(st.report_path!)}>
              Open full report
            </button>
          )}
        </div>
      )}
    </div>
  );
}

/** Local models: which model suits this PC's memory (SPEC §35.4). */
export function ModelRecommendationLine() {
  const [r, setR] = useState<ModelRecommendation | null>(null);
  useEffect(() => {
    api.modelRecommendation().then(setR, () => setR(null));
  }, []);
  if (!r?.model) return null;
  return (
    <div className={`mb-3 rounded-md px-3 py-2 text-xs ${r.fits ? 'bg-indigo-50 text-indigo-900' : 'bg-amber-50 text-amber-900'}`} aria-label="Recommended model">
      <span className="font-semibold">Recommended for this PC ({Math.round(r.ram_gb)} GB RAM):</span> {r.model.name ?? r.model.id}. {r.note}
    </div>
  );
}

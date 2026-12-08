import { useCallback, useEffect, useState } from 'react';
import { api, errMsg, fileNameFrom, saveBlob } from '../../api/client';
import type { AuditFilters, AuditPage, AuditRow, RunDetail, Settings } from '../../api/types';
import { activeFilters, APPROVAL_BADGE, fmtMb, fmtMs, fmtShort, pageLabel, SOURCE_LABEL } from '../../state/diagnostics';
import { useUi } from '../../state/ui';
import { Spinner } from '../common/Spinner';
import { basename, fmtDate, TIER_CLASS } from '../common/util';
import { Shell } from '../skills/SkillModals';

const PAGE = 50;

/** Settings → Audit Log (SPEC §24.5): retention + "Open audit log". */
export function AuditLogSettings({ settings, patch }: { settings: Settings; patch: (p: unknown, msg?: string) => Promise<void> }) {
  const toast = useUi((s) => s.toast);
  const [open, setOpen] = useState(false);
  const saved = settings.audit?.retention_days ?? 90;
  const [days, setDays] = useState(String(saved));
  useEffect(() => setDays(String(saved)), [saved]);

  const saveDays = async () => {
    const n = Number(days);
    if (n === saved) return;
    if (!Number.isInteger(n) || n < 1 || n > 3650) {
      toast('error', 'Keep the audit log between 1 and 3650 days');
      setDays(String(saved));
      return;
    }
    await patch({ audit: { retention_days: n } }, `Audit entries are kept for ${n} days`);
  };

  return (
    <div className="space-y-2 text-sm">
      <p className="text-xs text-slate-500">
        Every action the assistant takes — each tool, the files it touched, your approvals and privacy decisions — is recorded
        on this PC. Nothing is sent anywhere.
      </p>
      <div className="flex items-center gap-2">
        <button className="btn-secondary text-xs" onClick={() => setOpen(true)}>
          Open audit log
        </button>
        <label className="ml-auto flex items-center gap-1.5 text-xs text-slate-600">
          Keep for
          <input
            className="input !w-16 !py-1 text-xs"
            aria-label="Audit retention days"
            inputMode="numeric"
            value={days}
            onChange={(e) => setDays(e.target.value.replace(/\D/g, ''))}
            onBlur={() => void saveDays()}
            onKeyDown={(e) => e.key === 'Enter' && (e.target as HTMLInputElement).blur()}
          />
          days
        </label>
      </div>
      {open && <AuditModal onClose={() => setOpen(false)} />}
    </div>
  );
}

function AuditModal({ onClose }: { onClose: () => void }) {
  const toast = useUi((s) => s.toast);
  const [filters, setFilters] = useState<AuditFilters>({});
  const [q, setQ] = useState('');
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<AuditPage | null>(null);
  const [loading, setLoading] = useState(false);
  const [inspect, setInspect] = useState<string | null>(null);
  const [exporting, setExporting] = useState<string | null>(null);

  // search box is debounced; other filters apply at once
  useEffect(() => {
    const t = setTimeout(() => {
      setFilters((f) => (f.q === q ? f : { ...f, q }));
      setOffset(0);
    }, 300);
    return () => clearTimeout(t);
  }, [q]);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setPage(await api.audit(activeFilters(filters), PAGE, offset));
    } catch (e) {
      toast('error', errMsg(e));
    } finally {
      setLoading(false);
    }
  }, [filters, offset, toast]);
  useEffect(() => {
    void load();
  }, [load]);

  const set = (k: keyof AuditFilters, v: string) => {
    setFilters((f) => ({ ...f, [k]: v }));
    setOffset(0);
  };

  const exportAs = async (format: 'csv' | 'json') => {
    setExporting(format);
    try {
      const { blob, headers } = await api.auditExport(activeFilters(filters), format);
      saveBlob(blob, fileNameFrom(headers, `stardesk-audit.${format}`));
    } catch (e) {
      toast('error', errMsg(e));
    } finally {
      setExporting(null);
    }
  };

  const items = page?.items ?? [];
  return (
    <Shell title="Audit log" onClose={onClose} xwide>
      <div className="flex min-h-0 flex-col gap-2 px-5 py-3">
        <div className="flex flex-wrap items-center gap-1.5">
          <input
            className="input !w-56 !py-1 text-xs"
            placeholder="Search tool, file, summary…"
            aria-label="Search audit log"
            value={q}
            onChange={(e) => setQ(e.target.value)}
          />
          <select className="input !w-auto !py-1 text-xs" aria-label="Source" value={filters.source ?? ''} onChange={(e) => set('source', e.target.value)}>
            <option value="">All sources</option>
            {Object.entries(SOURCE_LABEL).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </select>
          <select className="input !w-auto !py-1 text-xs" aria-label="Tool" value={filters.tool ?? ''} onChange={(e) => set('tool', e.target.value)}>
            <option value="">All tools</option>
            {(page?.tools ?? []).map((t) => (
              <option key={t} value={t}>
                {t}
              </option>
            ))}
          </select>
          <select className="input !w-auto !py-1 text-xs" aria-label="Result" value={filters.ok ?? ''} onChange={(e) => set('ok', e.target.value)}>
            <option value="">Any result</option>
            <option value="true">Succeeded</option>
            <option value="false">Failed / rejected</option>
          </select>
          <select className="input !w-auto !py-1 text-xs" aria-label="Tier" value={filters.tier ?? ''} onChange={(e) => set('tier', e.target.value)}>
            <option value="">Any tier</option>
            <option value="1">Tier 1 · read</option>
            <option value="2">Tier 2 · edit</option>
            <option value="3">Tier 3 · approval</option>
          </select>
          <input type="date" className="input !w-auto !py-1 text-xs" aria-label="From date" value={filters.from ?? ''} onChange={(e) => set('from', e.target.value)} />
          <span className="text-xs text-slate-400">to</span>
          <input type="date" className="input !w-auto !py-1 text-xs" aria-label="To date" value={filters.to ?? ''} onChange={(e) => set('to', e.target.value)} />
        </div>

        <div className="min-h-[18rem] overflow-auto rounded-md border border-slate-200">
          <table className="w-full table-fixed text-xs" aria-label="Audit entries">
            <colgroup>
              <col className="w-[7.5rem]" />
              <col className="w-[6.5rem]" />
              <col className="w-[10rem]" />
              <col className="w-[2.75rem]" />
              <col className="w-[5rem]" />
              <col className="w-[9.5rem]" />
              <col className="w-[5rem]" />
              <col />
            </colgroup>
            <thead className="sticky top-0 bg-slate-100 text-left text-slate-600">
              <tr>
                {['Time', 'Source', 'Tool', 'Tier', 'Approval', 'Result', 'Time taken', 'Summary'].map((h) => (
                  <th key={h} className="whitespace-nowrap border-b border-slate-200 px-2 py-1.5 font-semibold">
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {items.map((r) => (
                <AuditTableRow key={r.id} r={r} onInspect={setInspect} />
              ))}
              {!loading && items.length === 0 && (
                <tr>
                  <td colSpan={8} className="px-3 py-8 text-center text-slate-400">
                    {Object.keys(activeFilters(filters)).length ? 'Nothing matches these filters.' : 'No actions recorded yet.'}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>

        <div className="flex items-center gap-2 text-xs text-slate-500">
          {loading ? <Spinner className="h-3 w-3" /> : null}
          <span>{page ? pageLabel(offset, items.length, page.total) : ''}</span>
          <button className="btn-ghost !px-2 !py-0.5 text-xs" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>
            ‹ Newer
          </button>
          <button
            className="btn-ghost !px-2 !py-0.5 text-xs"
            disabled={!page || offset + PAGE >= page.total}
            onClick={() => setOffset(offset + PAGE)}
          >
            Older ›
          </button>
          <span className="ml-auto text-[11px] text-slate-400">Kept for {page?.retention_days ?? 90} days</span>
          <button className="btn-secondary !py-1 text-xs" disabled={!!exporting} onClick={() => void exportAs('csv')}>
            {exporting === 'csv' ? <Spinner className="h-3 w-3" /> : null} Export CSV
          </button>
          <button className="btn-secondary !py-1 text-xs" disabled={!!exporting} onClick={() => void exportAs('json')}>
            {exporting === 'json' ? <Spinner className="h-3 w-3" /> : null} Export JSON
          </button>
        </div>
      </div>
      {inspect && <RunInspector runId={inspect} onClose={() => setInspect(null)} />}
    </Shell>
  );
}

function AuditTableRow({ r, onInspect }: { r: AuditRow; onInspect: (runId: string) => void }) {
  const badge = APPROVAL_BADGE[r.approval_status] ?? APPROVAL_BADGE.auto;
  const clickable = !!r.run_id;
  return (
    <tr
      className={`border-b border-slate-100 align-top odd:bg-surface even:bg-slate-50 ${clickable ? 'cursor-pointer hover:bg-indigo-50/60' : ''}`}
      onClick={() => clickable && onInspect(r.run_id!)}
      title={clickable ? 'Open the Run Inspector for this run' : undefined}
    >
      <td className="whitespace-nowrap px-2 py-1 tabular-nums text-slate-500" title={fmtDate(r.created_at)}>
        {fmtShort(r.created_at)}
      </td>
      <td className="whitespace-nowrap px-2 py-1 text-slate-600">{SOURCE_LABEL[r.source] ?? r.source}</td>
      <td className="truncate px-2 py-1 font-mono text-[11px] text-slate-700" title={r.tool}>
        {r.tool}
      </td>
      <td className="px-2 py-1">
        {r.tier ? <span className={`rounded px-1 text-[10px] font-semibold ${TIER_CLASS[r.tier] ?? ''}`}>T{r.tier}</span> : '—'}
      </td>
      <td className="px-2 py-1">
        <span className={`rounded px-1.5 text-[10px] ${badge.cls}`}>{badge.label}</span>
      </td>
      <td className="truncate px-2 py-1">
        {r.ok === false ? (
          <span className="text-red-600" title={r.error_code ?? ''}>
            ✕ {r.error_code ?? 'failed'}
          </span>
        ) : (
          <span className="text-emerald-600">✓</span>
        )}
      </td>
      <td className="whitespace-nowrap px-2 py-1 tabular-nums text-slate-500">{fmtMs(r.duration_ms)}</td>
      <td className="px-2 py-1 text-slate-700">
        <div className="line-clamp-2 break-words" title={r.summary}>
          {r.summary}
        </div>
        {r.target_paths.length > 0 && (
          <div className="truncate text-[10px] text-slate-400" title={r.target_paths.join('\n')}>
            {r.target_paths.map(basename).join(', ')}
          </div>
        )}
      </td>
    </tr>
  );
}

/** Run Inspector (SPEC §24.2): metrics, step-by-step timeline with latencies, error trace. */
export function RunInspector({ runId, onClose }: { runId: string; onClose: () => void }) {
  const [d, setD] = useState<RunDetail | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    api.runDetail(runId).then(setD, (e) => setErr(errMsg(e)));
  }, [runId]);
  const stat = (label: string, value: string) => (
    <div className="rounded-md bg-slate-50 px-2 py-1.5">
      <div className="text-[10px] uppercase tracking-wide text-slate-400">{label}</div>
      <div className="text-sm font-medium tabular-nums text-slate-700">{value}</div>
    </div>
  );
  return (
    <Shell title="Run Inspector" onClose={onClose} wide>
      <div className="space-y-3 overflow-auto px-5 py-4 text-sm">
        {err && <p className="text-red-600">{err}</p>}
        {!d && !err && (
          <div className="flex justify-center p-6">
            <Spinner />
          </div>
        )}
        {d && (
          <>
            <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
              <span className="font-mono">{d.run_id}</span>
              <span>· {fmtDate(d.started_at)}</span>
              <span>· {SOURCE_LABEL[d.source ?? 'chat'] ?? d.source}</span>
              <span className={`rounded px-1.5 ${d.status === 'error' ? 'bg-red-100 text-red-700' : d.status === 'completed' ? 'bg-emerald-100 text-emerald-800' : 'bg-slate-100 text-slate-600'}`}>
                {d.status}
              </span>
            </div>
            <div className="grid grid-cols-4 gap-2">
              {stat('Model', `${d.model ?? '—'}${d.mode ? ` (${d.mode})` : ''}`)}
              {stat('Total time', fmtMs(d.total_ms))}
              {stat('Tokens in / out', `${d.prompt_tokens ?? '—'} / ${d.completion_tokens ?? '—'}${d.tokens_estimated ? ' ≈' : ''}`)}
              {stat('Speed', d.tokens_per_sec ? `${d.tokens_per_sec} tok/s` : '—')}
              {stat('Tool calls', String(d.tool_calls_count))}
              {stat('Retries', String(d.retries_count))}
              {stat('Peak RAM', fmtMb(d.peak_ram_mb))}
              {stat('Model time', fmtMs(d.llm_ms))}
            </div>
            <div>
              <div className="mb-1 text-xs font-semibold text-slate-600">Timeline</div>
              <ol className="space-y-0.5 rounded-md border border-slate-200 p-2 font-mono text-[11px]" aria-label="Run timeline">
                {d.timeline.map((e, i) => (
                  <li key={i} className={`flex gap-2 ${e.ok === false ? 'text-red-600' : 'text-slate-600'}`}>
                    <span className="w-14 shrink-0 text-right tabular-nums text-slate-400">+{fmtMs(e.t_ms)}</span>
                    <span className="w-28 shrink-0">{e.event}</span>
                    <span className="min-w-0 flex-1 truncate" title={e.summary}>
                      {e.tool ?? e.status ?? e.model ?? ''}
                      {e.latency_ms !== undefined ? ` · ${fmtMs(e.latency_ms)}` : ''}
                      {e.error_code ? ` · ${e.error_code}` : ''}
                      {e.summary ? ` — ${e.summary}` : ''}
                    </span>
                  </li>
                ))}
              </ol>
            </div>
            {d.error_trace && (
              <div>
                <div className="mb-1 text-xs font-semibold text-red-600">Error</div>
                <pre className="max-h-48 overflow-auto whitespace-pre-wrap rounded-md border border-red-200 bg-red-50 p-2 text-[11px] text-red-800">
                  {d.error_trace}
                </pre>
              </div>
            )}
          </>
        )}
      </div>
    </Shell>
  );
}

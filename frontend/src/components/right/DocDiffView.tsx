import type { DiffPart, DocDiffPreview } from '../../api/types';
import { basename } from '../common/util';

const TYPE_LABEL: Record<string, { label: string; cls: string }> = {
  modified: { label: 'Changed', cls: 'bg-amber-100 text-amber-800' },
  added: { label: 'Added', cls: 'bg-emerald-100 text-emerald-800' },
  deleted: { label: 'Deleted', cls: 'bg-red-100 text-red-700' },
};

function Parts({ parts, side }: { parts: DiffPart[]; side: 'old' | 'new' }) {
  if (!parts.length) return <span className="text-slate-300">—</span>;
  return (
    <>
      {parts.map(([text, changed], i) =>
        !changed ? (
          <span key={i}>{text}</span>
        ) : side === 'old' ? (
          <del key={i} className="rounded-sm bg-red-50 text-red-700 decoration-red-500">
            {text}
          </del>
        ) : (
          <ins key={i} className="rounded-sm bg-emerald-50 text-emerald-800 underline decoration-emerald-600 underline-offset-2">
            {text}
          </ins>
        ),
      )}
    </>
  );
}

/** Side-by-side document comparison (SPEC §23.2): old left, new right, unchanged runs collapsed. */
export function DocDiffView({ p }: { p: DocDiffPreview }) {
  const c = p.counts;
  return (
    <div className="space-y-2" aria-label="Document comparison">
      <div className="flex flex-wrap gap-1.5 text-[11px]">
        <span className="rounded bg-amber-100 px-1.5 py-0.5 text-amber-800">{c.modified} changed</span>
        <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-emerald-800">{c.added} added</span>
        <span className="rounded bg-red-100 px-1.5 py-0.5 text-red-700">{c.deleted} deleted</span>
        <span className="rounded bg-slate-100 px-1.5 py-0.5 text-slate-600">{c.unchanged} unchanged</span>
      </div>
      <div className="overflow-hidden rounded-md border border-slate-200 bg-surface text-xs leading-5">
        <div className="grid grid-cols-2 border-b border-slate-200 bg-slate-100 font-semibold text-slate-600">
          <div className="truncate px-2 py-1.5" title={p.old_path}>
            {basename(p.old_path)} <span className="font-normal text-slate-400">(old)</span>
          </div>
          <div className="truncate border-l border-slate-200 px-2 py-1.5" title={p.new_path}>
            {basename(p.new_path)} <span className="font-normal text-slate-400">(new)</span>
          </div>
        </div>
        {p.rows.map((r, i) =>
          r.type === 'skip' ? (
            <div key={i} className="border-b border-slate-100 bg-slate-50 px-2 py-0.5 text-center text-[11px] italic text-slate-400">
              … {r.count} unchanged paragraph{r.count === 1 ? '' : 's'} …
            </div>
          ) : (
            <div key={i} className="border-b border-slate-100 last:border-b-0">
              {(r.section || TYPE_LABEL[r.type]) && (
                <div className="flex items-center gap-1.5 px-2 pt-1 text-[10px] text-slate-400">
                  {TYPE_LABEL[r.type] && <span className={`rounded px-1 font-medium ${TYPE_LABEL[r.type].cls}`}>{TYPE_LABEL[r.type].label}</span>}
                  {r.section && <span className="truncate">{r.section}</span>}
                </div>
              )}
              <div className={`grid grid-cols-2 ${r.type === 'equal' ? 'text-slate-500' : 'text-slate-700'}`}>
                <div className="whitespace-pre-wrap break-words px-2 py-1">
                  <Parts parts={r.old_parts} side="old" />
                </div>
                <div className="whitespace-pre-wrap break-words border-l border-slate-100 px-2 py-1">
                  <Parts parts={r.new_parts} side="new" />
                </div>
              </div>
            </div>
          ),
        )}
      </div>
      {p.truncated && <div className="text-[11px] text-slate-400">Showing the first changes — the saved redline has them all.</div>}
    </div>
  );
}

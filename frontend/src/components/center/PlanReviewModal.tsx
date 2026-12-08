import { useEffect, useState } from 'react';
import { useChat } from '../../state/chat';
import { changeSummary, effectLabel, moveRow, RISKY_EFFECTS, reviewedSteps, type ReviewRow } from '../../state/plan';

const EFFECT_CLASS: Record<string, string> = {
  read: 'bg-slate-100 text-slate-600',
  create: 'bg-emerald-50 text-emerald-700',
  overwrite: 'bg-amber-50 text-amber-800',
  move: 'bg-amber-50 text-amber-800',
  delete: 'bg-red-50 text-red-700',
  email: 'bg-sky-50 text-sky-700',
  office: 'bg-amber-50 text-amber-800',
};

/** Whole-task preview (SPEC §31.3): everything the plan would change, before anything runs. Run it as is,
 *  edit step wording, drop or reorder steps, or cancel. Tier 3 steps still ask again when they run. */
export function PlanReviewModal() {
  const review = useChat((s) => s.planReview);
  const decide = useChat((s) => s.decidePlan);
  const [rows, setRows] = useState<ReviewRow[]>([]);

  useEffect(() => {
    setRows(review ? review.steps.map((s) => ({ id: s.id, title: s.title, keep: true })) : []);
  }, [review]);

  if (!review) return null;
  const byId = new Map(review.steps.map((s) => [s.id, s]));
  const kept = reviewedSteps(rows);
  const keptSteps = rows.filter((r) => r.keep).map((r) => byId.get(r.id)!).filter(Boolean);
  const edited = rows.some((r, i) => !r.keep || r.id !== review.steps[i]?.id || r.title.trim() !== review.steps[i]?.title);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-6"
      role="dialog"
      aria-modal="true"
      aria-labelledby="plan-review-title"
      onKeyDown={(e) => {
        if (e.key === 'Escape') e.preventDefault();
      }}
    >
      <div className="flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-xl bg-surface shadow-2xl">
        <div className="flex items-center gap-3 bg-amber-50 px-5 py-4">
          <span className="text-2xl" aria-hidden>
            🗺️
          </span>
          <div>
            <h2 id="plan-review-title" className="text-base font-semibold text-slate-800">
              Review the plan before it runs
            </h2>
            <p className="text-xs text-slate-600">{changeSummary(keptSteps)}. Nothing has been changed yet.</p>
          </div>
        </div>
        <ol className="min-h-0 flex-1 space-y-2 overflow-auto px-5 py-4" aria-label="Plan steps">
          {rows.map((r, i) => {
            const s = byId.get(r.id);
            const risky = s && RISKY_EFFECTS.includes(s.effect);
            return (
              <li key={r.id} className={`flex items-start gap-2 rounded-lg border px-2.5 py-2 ${r.keep ? 'border-slate-200' : 'border-dashed border-slate-200 opacity-50'}`}>
                <input
                  type="checkbox"
                  className="mt-2 h-4 w-4 accent-indigo-600"
                  checked={r.keep}
                  aria-label={`Keep step ${i + 1}`}
                  onChange={(e) => setRows(rows.map((x) => (x.id === r.id ? { ...x, keep: e.target.checked } : x)))}
                />
                <span className="mt-1.5 w-4 text-right text-xs text-slate-400">{i + 1}.</span>
                <div className="min-w-0 flex-1">
                  <input
                    className="input !py-1 text-sm"
                    aria-label={`Step ${i + 1}`}
                    value={r.title}
                    disabled={!r.keep}
                    onChange={(e) => setRows(rows.map((x) => (x.id === r.id ? { ...x, title: e.target.value } : x)))}
                  />
                  {s && (
                    <div className="mt-1 flex items-center gap-1.5 text-[11px]">
                      <span className={`rounded px-1.5 py-0.5 font-medium ${EFFECT_CLASS[s.effect] ?? EFFECT_CLASS.read}`}>{effectLabel(s.effect)}</span>
                      {s.target && <span className="truncate font-mono text-slate-500">{s.target}</span>}
                      {risky && <span className="text-slate-400">· asks again before it runs</span>}
                    </div>
                  )}
                </div>
                <div className="flex flex-col">
                  <button className="btn-ghost !px-1 !py-0 text-xs" aria-label={`Move step ${i + 1} up`} disabled={i === 0} onClick={() => setRows(moveRow(rows, i, -1))}>
                    ▲
                  </button>
                  <button
                    className="btn-ghost !px-1 !py-0 text-xs"
                    aria-label={`Move step ${i + 1} down`}
                    disabled={i === rows.length - 1}
                    onClick={() => setRows(moveRow(rows, i, 1))}
                  >
                    ▼
                  </button>
                </div>
              </li>
            );
          })}
        </ol>
        <p className="px-5 pb-2 text-[11px] text-slate-400">
          Each step is checked when it finishes (files exist and open). Deleting, overwriting or sending still asks for your approval at that step.
        </p>
        <div className="flex items-center justify-end gap-2 border-t border-slate-200 bg-slate-50 px-5 py-3">
          <button className="btn-secondary" onClick={() => void decide('cancel')}>
            Cancel plan
          </button>
          <button
            className="btn-primary"
            disabled={!kept}
            title={kept ? '' : 'Keep at least one step'}
            onClick={() => kept && void decide('run', edited ? kept : undefined)}
          >
            {edited ? `Run ${kept?.length ?? 0} step${kept?.length === 1 ? '' : 's'}` : 'Run plan'}
          </button>
        </div>
      </div>
    </div>
  );
}

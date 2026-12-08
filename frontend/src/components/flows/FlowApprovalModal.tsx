import { useEffect, useRef, useState } from 'react';
import { useFlows } from '../../state/flows';
import { DetailValue } from '../center/ApprovalModal';
import { PreviewView } from '../right/PreviewView';

/** Flow checkpoint (SPEC §27.2): Approve · Edit args & continue · Stop. The flow waits until you answer. */
export function FlowApprovalModal() {
  const approval = useFlows((s) => s.run.approval);
  const decide = useFlows((s) => s.decide);
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState('');
  const [err, setErr] = useState<string | null>(null);
  const stopRef = useRef<HTMLButtonElement>(null);
  const action = approval?.actions[0];

  useEffect(() => {
    setEditing(false);
    setErr(null);
    setText(action ? JSON.stringify(approval?.args ?? action.details ?? {}, null, 2) : '');
    if (approval) setTimeout(() => stopRef.current?.focus(), 0);
  }, [approval, action]);

  if (!approval || !action) return null;
  const tier3 = approval.tier >= 3;
  const review = approval.review;

  const continueEdited = () => {
    try {
      const args = JSON.parse(text);
      if (!args || typeof args !== 'object' || Array.isArray(args)) throw new Error('not an object');
      void decide('edit', args);
    } catch {
      setErr('The arguments must be valid JSON, e.g. {"path": "report.xlsx"}');
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-6"
      role="dialog"
      aria-modal="true"
      aria-labelledby="flow-approval-title"
      onKeyDown={(e) => e.key === 'Escape' && e.preventDefault()}
    >
      <div className="flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-xl bg-surface shadow-2xl">
        <div className={`flex items-center gap-3 px-5 py-4 ${tier3 ? 'bg-red-50' : review ? 'bg-indigo-50' : 'bg-amber-50'}`}>
          <span className="text-2xl" aria-hidden>
            {review ? '👀' : tier3 ? '⚠️' : '✋'}
          </span>
          <div>
            <h2 id="flow-approval-title" className="text-base font-semibold text-slate-900">
              {review ? 'Paused for your review' : 'Flow paused for approval'}
            </h2>
            <p className="text-xs text-slate-600">
              {review
                ? 'Check the results so far, then continue or stop the flow.'
                : `Tier ${approval.tier} · nothing in this step has run yet. Approve it, change its arguments, or stop the flow.`}
            </p>
          </div>
        </div>
        <div className="flex-1 space-y-3 overflow-auto px-5 py-4">
          {review ? (
            <p className="whitespace-pre-wrap text-sm text-slate-800">{approval.message || 'Continue when you are ready.'}</p>
          ) : (
            <div className="rounded-lg border border-slate-200">
              <div className="flex items-center gap-2 border-b border-slate-100 px-3 py-2">
                <span className="rounded bg-slate-900 px-1.5 py-0.5 text-[10px] font-bold uppercase tracking-wide text-surface">{action.risk}</span>
                <span className="text-sm font-medium text-slate-800">{action.title}</span>
                <span className="ml-auto font-mono text-[11px] text-slate-400">{action.tool}</span>
              </div>
              {editing ? (
                <div className="p-3">
                  <label className="label" htmlFor="flow-args">
                    Arguments (JSON)
                  </label>
                  <textarea id="flow-args" className="input h-48 font-mono text-xs" value={text} onChange={(e) => setText(e.target.value)} />
                  {err && <div className="mt-1 text-xs text-red-600">{err}</div>}
                </div>
              ) : (
                <dl className="grid grid-cols-[max-content_1fr] gap-x-3 gap-y-1.5 px-3 py-2">
                  {Object.entries(action.details ?? {}).map(([k, v]) => (
                    <div key={k} className="contents">
                      <dt className="text-xs font-semibold text-slate-500">{k}</dt>
                      <dd className="min-w-0 text-slate-800">
                        <DetailValue v={v} />
                      </dd>
                    </div>
                  ))}
                </dl>
              )}
              {action.preview && !editing && (
                <div className="border-t border-slate-100 bg-slate-50 p-3">
                  <PreviewView p={action.preview} />
                </div>
              )}
            </div>
          )}
        </div>
        <div className="flex justify-end gap-2 border-t border-slate-200 bg-slate-50 px-5 py-3">
          <button ref={stopRef} className="btn-secondary" onClick={() => void decide('stop')}>
            Stop flow
          </button>
          {!review &&
            (editing ? (
              <button className="btn-secondary" onClick={continueEdited}>
                Continue with these arguments
              </button>
            ) : (
              <button className="btn-secondary" onClick={() => setEditing(true)}>
                Edit arguments…
              </button>
            ))}
          {!editing && (
            <button className={tier3 ? 'btn-primary !bg-red-600 !text-white hover:!bg-red-700' : 'btn-primary'} onClick={() => void decide('approve')}>
              {review ? 'Continue' : 'Approve'}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

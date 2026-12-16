import { useEffect, useRef, useState } from 'react';
import { useChat } from '../../state/chat';
import { PreviewView } from '../right/PreviewView';
import type { ApprovalAction } from '../../api/types';

type FileChoice = 'copy' | 'original';

/** Copy-first safety (SPEC §41.3): work on `<name>_StarDesk_Copy.<ext>` (default) or change the original. */
export function FileChoicePicker({
  a,
  value,
  onChange,
}: {
  a: ApprovalAction;
  value: FileChoice;
  onChange: (v: FileChoice) => void;
}) {
  const fc = a.file_choice!;
  const name = `fc-${a.call_id}`;
  return (
    <fieldset className="border-t border-slate-100 px-3 py-2" data-testid="file-choice">
      <legend className="sr-only">How should {fc.name} be changed?</legend>
      <p className="mb-1.5 text-xs font-semibold text-slate-700">{fc.name} already exists. How should Star Desk change it?</p>
      <label className={`mb-1 flex cursor-pointer items-start gap-2 rounded-md border p-2 text-xs ${value === 'copy' ? 'border-emerald-400 bg-emerald-50' : 'border-slate-200'}`}>
        <input type="radio" name={name} className="mt-0.5" checked={value === 'copy'} onChange={() => onChange('copy')} />
        <span>
          <span className="font-semibold text-slate-800">Work on a copy</span>{' '}
          <span className="rounded bg-emerald-600 px-1 py-px text-[10px] font-bold text-white">Recommended</span>
          <span className="block text-slate-600">
            Makes <span className="font-mono">{fc.copy_name}</span> in the same folder and edits only that. Your original stays exactly as it is.
          </span>
        </span>
      </label>
      <label className={`flex cursor-pointer items-start gap-2 rounded-md border p-2 text-xs ${value === 'original' ? 'border-amber-400 bg-amber-50' : 'border-slate-200'}`}>
        <input type="radio" name={name} className="mt-0.5" checked={value === 'original'} onChange={() => onChange('original')} />
        <span>
          <span className="font-semibold text-slate-800">Modify original</span>
          <span className="block text-slate-600">Edits {fc.name} in place. A backup is kept so you can undo it.</span>
        </span>
      </label>
    </fieldset>
  );
}

const RISK_LABEL: Record<string, string> = {
  delete: 'DELETE',
  overwrite: 'OVERWRITE',
  send: 'SEND',
  move: 'MOVE',
  edit: 'EDIT',
  create: 'CREATE',
};

export function DetailValue({ v }: { v: unknown }) {
  if (Array.isArray(v)) {
    return (
      <ul className="space-y-0.5">
        {v.map((x, i) => (
          <li key={i} className="break-all font-mono text-xs">
            {typeof x === 'object' ? JSON.stringify(x) : String(x)}
          </li>
        ))}
      </ul>
    );
  }
  if (v && typeof v === 'object') {
    return <pre className="whitespace-pre-wrap break-all font-mono text-xs">{JSON.stringify(v, null, 2)}</pre>;
  }
  return <span className="whitespace-pre-wrap break-all font-mono text-xs">{String(v ?? '')}</span>;
}

/** Non-dismissable Tier 2/3 approval modal (SPEC §10.3). */
export function ApprovalModal() {
  const approval = useChat((s) => s.approval);
  const decide = useChat((s) => s.decide);
  const [comment, setComment] = useState('');
  const [choices, setChoices] = useState<Record<string, FileChoice>>({});
  const rejectRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    setComment('');
    setChoices({});
    if (approval) setTimeout(() => rejectRef.current?.focus(), 0);
  }, [approval]);

  if (!approval) return null;
  const tier3 = approval.tier >= 3;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-6"
      role="dialog"
      aria-modal="true"
      aria-labelledby="approval-title"
      onKeyDown={(e) => {
        if (e.key === 'Escape') e.preventDefault();
      }}
    >
      <div className="flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-xl bg-surface shadow-2xl">
        <div className={`flex items-center gap-3 px-5 py-4 ${tier3 ? 'bg-red-50' : 'bg-amber-50'}`}>
          <span className="text-2xl" aria-hidden>
            {tier3 ? '⚠️' : '✋'}
          </span>
          <div>
            <h2 id="approval-title" className="text-base font-semibold text-slate-900">
              Approval needed
            </h2>
            <p className="text-xs text-slate-600">
              Tier {approval.tier} · {tier3 ? 'This action can delete, overwrite or send.' : 'This action will change files.'} Review
              exactly what will happen.
            </p>
          </div>
        </div>
        <div className="flex-1 space-y-4 overflow-auto px-5 py-4">
          {approval.actions.map((a) => (
            <div key={a.call_id} className="rounded-lg border border-slate-200">
              <div className="flex items-center gap-2 border-b border-slate-100 px-3 py-2">
                <span className="rounded bg-red-600 px-1.5 py-0.5 text-[10px] font-bold tracking-wide text-white">
                  {RISK_LABEL[a.risk] ?? a.risk.toUpperCase()}
                </span>
                <span className="text-sm font-medium text-slate-800">{a.title}</span>
                <span className="ml-auto font-mono text-[11px] text-slate-400">{a.tool}</span>
              </div>
              <dl className="grid grid-cols-[max-content_1fr] gap-x-3 gap-y-1.5 px-3 py-2">
                {Object.entries(a.details ?? {}).map(([k, v]) => (
                  <div key={k} className="contents">
                    <dt className="text-xs font-semibold text-slate-500">{k}</dt>
                    <dd className="min-w-0 text-slate-800">
                      <DetailValue v={v} />
                    </dd>
                  </div>
                ))}
              </dl>
              {a.preview && (
                <div className="border-t border-slate-100 bg-slate-50 p-3">
                  <PreviewView p={a.preview} />
                </div>
              )}
              {a.file_choice && (
                <FileChoicePicker
                  a={a}
                  value={choices[a.call_id] ?? a.file_choice.default ?? 'copy'}
                  onChange={(v) => setChoices({ ...choices, [a.call_id]: v })}
                />
              )}
              {a.risk === 'send' && (
                <div className="border-t border-slate-100 px-3 py-2 text-xs text-red-700">Sent email cannot be undone.</div>
              )}
            </div>
          ))}
          <div>
            <label className="label" htmlFor="approval-comment">
              Note to the assistant (optional)
            </label>
            <input
              id="approval-comment"
              className="input"
              placeholder="e.g. Don't delete — move them to an Archive folder instead"
              value={comment}
              onChange={(e) => setComment(e.target.value)}
            />
          </div>
        </div>
        <div className="flex justify-end gap-2 border-t border-slate-200 bg-slate-50 px-5 py-3">
          <button ref={rejectRef} className="btn-primary" onClick={() => void decide('reject', comment)}>
            Reject
          </button>
          <button className={tier3 ? 'btn-secondary !border-red-300 !text-red-700' : 'btn-secondary'} onClick={() => {
              const fc: Record<string, FileChoice> = {};
              for (const a of approval.actions) if (a.file_choice) fc[a.call_id] = choices[a.call_id] ?? a.file_choice.default ?? 'copy';
              void decide('approve', comment, undefined, Object.keys(fc).length ? fc : undefined);
            }}>
            Approve{approval.actions.length > 1 ? ` all (${approval.actions.length})` : ''}
          </button>
        </div>
      </div>
    </div>
  );
}

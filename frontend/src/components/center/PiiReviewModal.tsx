import { useEffect } from 'react';
import { useChat } from '../../state/chat';

/** Cloud mode, "Ask me": sensitive data was found in the message — Mask & Send / Send Anyway / Cancel (SPEC §22.1). */
export function PiiReviewModal() {
  const review = useChat((s) => s.piiReview);
  const resolve = useChat((s) => s.resolvePii);

  useEffect(() => {
    if (!review) return;
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && void resolve('cancel');
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [review, resolve]);

  if (!review) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40" role="dialog" aria-modal="true" aria-labelledby="pii-title">
      <div className="w-[420px] max-w-[92vw] rounded-xl bg-surface p-5 shadow-2xl">
        <h2 id="pii-title" className="text-base font-semibold text-slate-800">
          Sensitive data in your message
        </h2>
        <p className="mt-1 text-sm text-slate-600">
          You are using an online AI model. This message contains {review.total === 1 ? 'an item' : `${review.total} items`} that
          should usually stay on this PC:
        </p>
        <ul className="mt-3 flex flex-wrap gap-1.5" aria-label="Found">
          {review.items.map((i) => (
            <li key={i.category} className="rounded-full bg-amber-100 px-2.5 py-0.5 text-xs font-medium text-amber-800">
              {i.label} × {i.count}
            </li>
          ))}
        </ul>
        <p className="mt-3 text-xs text-slate-500">
          <b>Mask &amp; Send</b> replaces them with placeholders like [PAN_1]; the answer you see and any files written still use the
          real values.
        </p>
        <div className="mt-4 flex justify-end gap-2">
          <button className="btn-ghost" onClick={() => void resolve('cancel')}>
            Cancel
          </button>
          <button className="btn-secondary" onClick={() => void resolve('send')}>
            Send Anyway
          </button>
          <button className="btn-primary" autoFocus onClick={() => void resolve('mask')}>
            Mask &amp; Send
          </button>
        </div>
      </div>
    </div>
  );
}

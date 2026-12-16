/** v2.10 (SPEC §42): the ⓘ expectation banner shown whenever Visual mode is switched on (chat box or a flow). */
import { VISUAL_BANNER } from '../../state/chatOptions';

export function VisualBanner({ className = '' }: { className?: string }) {
  return (
    <div
      role="note"
      aria-label="About Visual mode"
      className={`flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs leading-relaxed text-amber-900 ${className}`}
    >
      <span aria-hidden className="mt-px flex h-4 w-4 shrink-0 items-center justify-center rounded-full border border-amber-400 text-[10px] font-semibold">
        i
      </span>
      <span>{VISUAL_BANNER}</span>
    </div>
  );
}

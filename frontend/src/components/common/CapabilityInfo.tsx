import { useEffect, useRef, useState } from 'react';
import { api } from '../../api/client';
import type { ModelRecommendation } from '../../api/types';

let cached: Promise<ModelRecommendation> | null = null;
const load = () => (cached ??= api.modelRecommendation().catch((e) => ((cached = null), Promise.reject(e))));

/** The body of the "What your PC can do" guide (SPEC §41.5): detected hardware and realistic expectations. */
export function CapabilityGuideView({ rec }: { rec: ModelRecommendation }) {
  const hw = rec.hardware;
  const cap = rec.capability;
  const gpu = hw?.gpu.names.length ? hw.gpu.names.join(', ') : 'none found';
  return (
    <div className="space-y-2 text-xs text-slate-700" data-testid="capability-guide">
      {hw && (
        <div className="flex flex-wrap gap-1.5">
          <span className="rounded bg-slate-100 px-1.5 py-0.5">{hw.ram_gb} GB RAM</span>
          <span className="rounded bg-slate-100 px-1.5 py-0.5">
            {hw.physical_cores} CPU cores{hw.logical_cores > hw.physical_cores ? ` (${hw.logical_cores} threads)` : ''}
          </span>
          <span className="rounded bg-slate-100 px-1.5 py-0.5" title={gpu}>
            GPU: {hw.gpu.vulkan ? `${gpu} (Vulkan)` : gpu}
          </span>
        </div>
      )}
      {cap?.profiles.map((p) => (
        <div
          key={p.id}
          className={`rounded-md border p-2 ${p.current ? 'border-indigo-400 bg-indigo-50' : p.id === 'cloud' ? 'border-emerald-200' : 'border-slate-200'}`}
        >
          <div className="mb-0.5 flex items-center gap-1.5 font-semibold text-slate-800">
            {p.title}
            {p.current && <span className="rounded bg-indigo-600 px-1 py-px text-[10px] font-bold text-white">This PC</span>}
          </div>
          <div>
            <span className="text-emerald-700">{p.id === 'cloud' ? 'Recommended for: ' : 'Best for: '}</span>
            {p.good.join(', ')}.
          </div>
          {p.slow.length > 0 && (
            <div>
              <span className="text-amber-700">Slower on: </span>
              {p.slow.join(', ')}.
            </div>
          )}
        </div>
      ))}
      {cap?.notes.map((n) => (
        <p key={n} className="text-slate-500">
          {n}
        </p>
      ))}
    </div>
  );
}

/** ⓘ button with the "What your PC can do" popover, used in onboarding, Settings → Local models and the header. */
export function CapabilityInfo({ align = 'left' }: { align?: 'left' | 'right' }) {
  const [open, setOpen] = useState(false);
  const [rec, setRec] = useState<ModelRecommendation | null>(null);
  const [error, setError] = useState<string | null>(null);
  const box = useRef<HTMLSpanElement>(null);

  useEffect(() => {
    if (!open) return;
    if (!rec) load().then(setRec, (e) => setError(String(e?.message ?? e)));
    const close = (e: MouseEvent | KeyboardEvent) => {
      if (e instanceof KeyboardEvent ? e.key === 'Escape' : !box.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', close);
    document.addEventListener('keydown', close);
    return () => {
      document.removeEventListener('mousedown', close);
      document.removeEventListener('keydown', close);
    };
  }, [open, rec]);

  return (
    <span ref={box} className="relative inline-flex">
      <button
        type="button"
        className="flex h-5 w-5 items-center justify-center rounded-full text-sm text-slate-500 hover:bg-slate-100 hover:text-indigo-600"
        aria-label="What your PC can do"
        aria-expanded={open}
        title="What your PC can do"
        onClick={() => setOpen(!open)}
      >
        ⓘ
      </button>
      {open && (
        <div
          role="dialog"
          aria-label="What your PC can do"
          className={`absolute top-6 z-50 w-[340px] rounded-lg border border-slate-200 bg-surface p-3 shadow-xl ${align === 'right' ? 'right-0' : 'left-0'}`}
        >
          <div className="mb-2 text-sm font-semibold text-slate-800">What your PC can do</div>
          {rec ? (
            <CapabilityGuideView rec={rec} />
          ) : error ? (
            <p className="text-xs text-red-600">Could not check this PC: {error}</p>
          ) : (
            <p className="text-xs text-slate-500">Checking this PC…</p>
          )}
        </div>
      )}
    </span>
  );
}

// v1.3 floating AI pill (SPEC §18.4): shown near the screen corner while an Office file is open. Click → Quick-Prompt.
// SPEC §26.3: also the live meeting indicator — a red pulsing timer while recording; click = Stop & Summarize.
// Right-click opens a menu with Record meeting / Stop & Summarize / Quick-Prompt.
import { useEffect, useState } from 'react';
import { StarMark } from './components/common/StarMark';
import { fmtTimer, useMeeting } from './state/meeting';

export function Pill() {
  const [label, setLabel] = useState<string | null>(null);
  const meeting = useMeeting();
  useEffect(() => window.cowork?.pill?.onState((s) => setLabel(s.label)), []);
  const menu = (e: React.MouseEvent) => {
    e.preventDefault();
    void window.cowork?.pill?.menu?.();
  };

  if (meeting.state === 'recording') {
    const t = fmtTimer(meeting.elapsedMs);
    return (
      <button
        className="relative flex h-14 w-14 flex-col items-center justify-center rounded-full bg-[#dc2626] text-white shadow-lg ring-2 ring-white/80 transition hover:scale-105"
        title={`Recording ${t} — click to stop and make the minutes (right-click for more)`}
        onClick={() => void window.cowork?.pill?.click()}
        onContextMenu={menu}
        aria-label={`Recording ${t}. Stop and summarize`}
        data-testid="pill-recording"
      >
        <span className="absolute inset-0 animate-ping rounded-full bg-[#dc2626] opacity-30" aria-hidden />
        <span className="relative flex items-center gap-0.5 text-[10px] font-semibold uppercase tracking-wide">
          <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-white" />
          Rec
        </span>
        <span className={`relative font-semibold tabular-nums ${t.length > 5 ? 'text-[10px]' : 'text-xs'}`}>{t}</span>
      </button>
    );
  }

  return (
    <button
      className="flex h-14 w-14 items-center justify-center rounded-full bg-[#1c1b19] shadow-lg ring-2 ring-[#f5c451]/70 transition hover:scale-105 hover:ring-[#f5c451]"
      title={label ? `Star Desk — ${label} (Ctrl+Shift+Space) · right-click to record a meeting` : 'Star Desk (Ctrl+Shift+Space) · right-click to record a meeting'}
      onClick={() => void window.cowork?.pill?.click()}
      onContextMenu={menu}
      aria-label="Open Star Desk quick prompt"
    >
      <StarMark size={34} />
    </button>
  );
}

// v1.3 floating AI pill (SPEC §18.4): shown near the screen corner while an Office file is open. Click → Quick-Prompt.
import { useEffect, useState } from 'react';
import { StarMark } from './components/common/StarMark';

export function Pill() {
  const [label, setLabel] = useState<string | null>(null);
  useEffect(() => window.cowork?.pill?.onState((s) => setLabel(s.label)), []);
  return (
    <button
      className="flex h-14 w-14 items-center justify-center rounded-full bg-[#111827] shadow-lg ring-2 ring-[#f5c451]/70 transition hover:scale-105 hover:ring-[#f5c451]"
      title={label ? `Star Desk — ${label} (Ctrl+Shift+Space)` : 'Star Desk (Ctrl+Shift+Space)'}
      onClick={() => void window.cowork?.pill?.click()}
      aria-label="Open Star Desk quick prompt"
    >
      <StarMark size={34} />
    </button>
  );
}

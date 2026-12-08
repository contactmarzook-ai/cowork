// v1.3 floating AI pill (SPEC §18.4): shown near the screen corner while an Office file is open. Click → Quick-Prompt.
import { useEffect, useState } from 'react';

export function Pill() {
  const [label, setLabel] = useState<string | null>(null);
  useEffect(() => window.cowork?.pill?.onState((s) => setLabel(s.label)), []);
  return (
    <button
      className="flex h-14 w-14 items-center justify-center rounded-full bg-indigo-600 text-2xl text-white shadow-lg ring-2 ring-white transition hover:scale-105 hover:bg-indigo-700"
      title={label ? `Star Desk — ${label} (Ctrl+Shift+Space)` : 'Star Desk (Ctrl+Shift+Space)'}
      onClick={() => void window.cowork?.pill?.click()}
      aria-label="Open Star Desk quick prompt"
    >
      ★
    </button>
  );
}

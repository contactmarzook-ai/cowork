import { useEffect, useState } from 'react';
import { api } from '../api/client';
import type { LiveOfficeContext, OfficeActive } from '../api/types';

export const APP_ICON: Record<string, string> = { excel: '📗', powerpoint: '📙', word: '📘', outlook: '✉️' };

/** The context sent with a chat message: the primary (foreground) Office app and what is active in it. */
export function liveContextFrom(active: OfficeActive | null): LiveOfficeContext | null {
  if (!active?.available || !active.primary) return null;
  const info = active.apps[active.primary];
  if (!info?.title) return null;
  return {
    app: active.primary,
    title: info.title,
    label: active.label,
    sheet: info.sheet,
    selection: info.selection ?? undefined,
    slide: info.slide,
  };
}

export function liveBadge(active: OfficeActive | null): string | null {
  const ctx = liveContextFrom(active);
  return ctx ? `Live: ${ctx.label ?? ctx.title}` : null;
}

/** Poll GET /api/office/active while ``enabled``. */
export function useOfficeActive(enabled: boolean, intervalMs = 4000): OfficeActive | null {
  const [active, setActive] = useState<OfficeActive | null>(null);
  useEffect(() => {
    if (!enabled) {
      setActive(null);
      return;
    }
    let stop = false;
    const tick = async () => {
      try {
        const a = await api.officeActive();
        if (!stop) setActive(a);
      } catch {
        if (!stop) setActive(null);
      }
    };
    void tick();
    const t = setInterval(tick, intervalMs);
    return () => {
      stop = true;
      clearInterval(t);
    };
  }, [enabled, intervalMs]);
  return active;
}

/** Startup splash screen (SPEC §28): what the splash shows for a given startup state. Pure — unit tested. */

export type SplashPhase = 'starting' | 'restarting' | 'ready' | 'error';
export type StartupStep = 'launch' | 'boot' | 'imports' | 'data' | 'services' | 'ready';

export interface SplashState {
  phase: SplashPhase;
  step: StartupStep;
  /** ms since the app was launched */
  elapsedMs: number;
  attempt: number;
  maxAttempts: number;
  version: string;
  error?: string | null;
}

export const STEP_INFO: Record<StartupStep, { pct: number; label: string }> = {
  launch: { pct: 4, label: 'Starting Star Desk…' },
  boot: { pct: 18, label: 'Starting the local engine…' },
  imports: { pct: 50, label: 'Loading tools…' },
  data: { pct: 72, label: 'Opening your folders and settings…' },
  services: { pct: 90, label: 'Starting schedules and background services…' },
  ready: { pct: 100, label: 'Ready' },
};

export const SLOW_MS = 12_000;
export const VERY_SLOW_MS = 45_000;

export interface SplashView {
  pct: number;
  label: string;
  hint: string | null;
  error: string | null;
  showActions: boolean;
  indeterminate: boolean;
}

/** Progress never sits still: inside a step it creeps towards (not past) the next step's value. */
export function creep(step: StartupStep, msInStep: number): number {
  const order: StartupStep[] = ['launch', 'boot', 'imports', 'data', 'services', 'ready'];
  const i = order.indexOf(step);
  const from = STEP_INFO[step].pct;
  if (step === 'ready') return 100;
  const to = STEP_INFO[order[Math.min(i + 1, order.length - 1)]].pct - 2;
  const frac = 1 - Math.exp(-msInStep / 6000);
  return Math.round(from + (to - from) * frac);
}

export function splashView(s: SplashState, msInStep = 0): SplashView {
  if (s.phase === 'error') {
    return {
      pct: 100,
      label: 'Star Desk could not start its engine',
      hint: null,
      error:
        s.error ||
        'The local engine stopped before it was ready. Try again; if it keeps happening, open the log and send it to your IT team.',
      showActions: true,
      indeterminate: false,
    };
  }
  if (s.phase === 'restarting') {
    return {
      pct: STEP_INFO.boot.pct,
      label: `The engine stopped — restarting (attempt ${s.attempt} of ${s.maxAttempts})…`,
      hint: 'This can happen right after an update. Your files are safe.',
      error: null,
      showActions: false,
      indeterminate: true,
    };
  }
  const info = STEP_INFO[s.phase === 'ready' ? 'ready' : s.step];
  let hint: string | null = null;
  if (s.phase !== 'ready' && s.elapsedMs >= VERY_SLOW_MS)
    hint = 'Still working. Antivirus software may be checking Star Desk; you can keep waiting — it will open by itself.';
  else if (s.phase !== 'ready' && s.elapsedMs >= SLOW_MS)
    hint = 'The first start after installing or updating takes longer while Windows checks the files. This happens once.';
  return {
    pct: s.phase === 'ready' ? 100 : creep(s.step, msInStep),
    label: info.label,
    hint,
    error: null,
    showActions: false,
    indeterminate: false,
  };
}

export function fmtElapsed(ms: number): string {
  const s = Math.floor(ms / 1000);
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, '0')}s`;
}

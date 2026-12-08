import { applyTheme } from '../theme';
import { fmtElapsed, splashView, type SplashState } from './model';

/** Splash window (SPEC §28): plain DOM, no React, so it paints immediately. */
applyTheme();

const $ = (id: string) => document.getElementById(id)!;
let state: SplashState = { phase: 'starting', step: 'launch', elapsedMs: 0, attempt: 0, maxAttempts: 3, version: '' };
let receivedAt = Date.now();
let stepSince = Date.now();

function render(): void {
  const now = Date.now();
  const elapsed = state.elapsedMs + (now - receivedAt);
  const v = splashView({ ...state, elapsedMs: elapsed }, now - stepSince);
  $('ver').textContent = state.version ? `Version ${state.version}` : '';
  $('fill').style.width = `${v.pct}%`;
  $('bar').classList.toggle('indet', v.indeterminate);
  $('bar').setAttribute('aria-valuenow', String(v.pct));
  $('label').textContent = v.label;
  $('elapsed').textContent = state.phase === 'ready' || state.phase === 'error' || elapsed < 3000 ? '' : fmtElapsed(elapsed);
  $('hint').textContent = v.hint ?? '';
  $('error').textContent = v.error ?? '';
  document.body.classList.toggle('error', state.phase === 'error');
}

const bridge = window.cowork?.splash;
bridge?.onState((s) => {
  if (s.step !== state.step || s.phase !== state.phase) stepSince = Date.now();
  state = s;
  receivedAt = Date.now();
  render();
});
$('retry').addEventListener('click', () => void bridge?.action('retry'));
$('log').addEventListener('click', () => void bridge?.action('log'));
$('quit').addEventListener('click', () => void bridge?.action('quit'));
setInterval(render, 250);
render();
void bridge?.ready();

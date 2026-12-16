import { useEffect } from 'react';
import { useApp } from '../../state/app';
import { useUi } from '../../state/ui';
import { CapabilityInfo } from '../common/CapabilityInfo';
import { ThemeToggle } from './ThemeToggle';
import { StarMark } from '../common/StarMark';
import { RecordButton } from '../meeting/RecordButton';
import { startPolling } from '../../state/poll';

export function Header() {
  const health = useApp((s) => s.health);
  const connected = useApp((s) => s.connected);
  const refreshHealth = useApp((s) => s.refreshHealth);
  const setSettingsOpen = useUi((s) => s.setSettingsOpen);

  useEffect(() => {
    return startPolling(() => void refreshHealth(), 5000);
  }, [refreshHealth]);

  const llm = health?.llm;
  const state = connected ? llm?.state ?? 'unknown' : 'offline';
  const color =
    state === 'ready'
      ? 'bg-emerald-500'
      : state === 'starting'
        ? 'bg-amber-400 animate-pulse'
        : state === 'mock'
          ? 'bg-sky-400'
          : state === 'sleeping'
            ? 'bg-slate-400'
            : 'bg-red-500';
  const label =
    state === 'ready'
      ? llm?.mode === 'cloud'
        ? 'Online API'
        : 'Offline · local model'
      : state === 'starting'
        ? 'Loading model…'
        : state === 'mock'
          ? 'Demo engine (no model)'
          : state === 'sleeping'
            ? 'Model asleep · wakes when needed'
            : state === 'offline'
            ? 'Engine not connected'
            : state === 'stopped'
              ? 'No model loaded'
              : 'Model error';

  return (
    <header className="flex h-11 shrink-0 items-center gap-3 border-b border-slate-200 bg-surface px-4">
      <div className="flex items-center gap-2">
        <StarMark size={22} />
        <span className="text-sm font-semibold text-slate-800">Star Desk</span>
      </div>
      <div className="ml-auto flex items-center gap-2">
        <RecordButton />
        <button
          className="flex items-center gap-2 rounded-full border border-slate-200 px-3 py-1 text-xs text-slate-600 hover:bg-slate-50"
          onClick={() => setSettingsOpen(true)}
          title={llm?.model ?? ''}
        >
          <span className={`h-2 w-2 rounded-full ${color}`} />
          <span>{label}</span>
          {llm?.model && state !== 'offline' && <span className="max-w-[220px] truncate text-slate-400">{llm.model}</span>}
        </button>
        <CapabilityInfo align="right" />
        <ThemeToggle />
        <button className="btn-ghost !px-2" onClick={() => setSettingsOpen(true)} aria-label="Settings" title="Settings">
          ⚙️
        </button>
      </div>
    </header>
  );
}

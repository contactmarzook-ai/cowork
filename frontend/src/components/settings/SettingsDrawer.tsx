import type { Settings } from '../../api/types';
import { CapabilityInfo } from '../common/CapabilityInfo';
import { useEffect, useState, type ReactNode } from 'react';
import { api, errMsg, native } from '../../api/client';
import { useApp } from '../../state/app';
import { useUi } from '../../state/ui';
import { CloudConfig } from '../common/CloudConfig';
import { ModelManager } from '../common/ModelManager';
import { SpeechModels } from '../common/SpeechModels';
import { LiveOfficeSettings } from './LiveOfficeSettings';
import { TraySettings } from './TraySettings';
import { BrandKitSettings } from './BrandKitSettings';
import { SearchSettings } from './SearchSettings';
import { McpSettings } from './McpSettings';
import { PrivacySettings } from './PrivacySettings';
import { ConnectedSettings } from './ConnectedSettings';
import { DesktopSettings, OnlineCodeHelp, TeamsChatSettings } from './V27Settings';
import { VisualSettings } from './VisualSettings';
import { RolePacks } from './RolePacks';
import { AuditLogSettings } from './AuditLogSettings';
import { DiagnosticsSettings } from './DiagnosticsSettings';
import { MeetingSettings } from './MeetingSettings';
import { LockNote, ModelRecommendationLine, PolicyBanner, QualitySettings, UpdatesSettings } from './EnterpriseSettings';
import { isLocked } from '../../state/enterprise';
import { TeamReportSettings, TeamReportStatusLine } from './TeamReportSettings';
import { CODE_RUNNER_DEFAULTS, codeLimitError } from '../../state/code';
import { ThemePicker } from '../layout/ThemeToggle';

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="border-b border-slate-100 px-5 py-4">
      <h3 className="mb-3 text-sm font-semibold text-slate-800">{title}</h3>
      {children}
    </section>
  );
}

/** Low-RAM mode (SPEC §27.3): unload the local model after a few idle minutes; it wakes on the next request. */
/** Plan → do → check and the whole-task preview (SPEC §31). */
function PlanSettings({ settings, patch }: { settings: Settings; patch: (p: unknown, msg?: string) => Promise<void> | void }) {
  const a = settings.agent ?? { plan_mode: 'auto', preview_plan: 'risky', escalate_to_cloud: false };
  const local = settings.llm.mode === 'local';
  return (
    <div className="space-y-2 text-sm">
      <label className="flex items-center justify-between gap-3">
        <span>
          Plan first, then do and check each step
          <span className="block text-xs text-slate-500">The assistant writes a checklist, runs it one step at a time and checks every result.</span>
        </span>
        <select
          className="input !w-44"
          aria-label="Plan first"
          value={a.plan_mode}
          onChange={(e) => patch({ agent: { plan_mode: e.target.value } }, 'Saved')}
        >
          <option value="auto">For multi-step tasks</option>
          <option value="always">For every request</option>
          <option value="off">Off</option>
        </select>
      </label>
      <label className="flex items-center justify-between gap-3">
        <span>
          Show the whole plan before it runs
          <span className="block text-xs text-slate-500">Risky = it changes, moves or deletes files, emails, or edits an open Office file. Approve, edit or drop steps at once; schedules and triggers never wait here.</span>
        </span>
        <select
          className="input !w-44"
          aria-label="Show the plan before it runs"
          value={a.preview_plan}
          onChange={(e) => patch({ agent: { preview_plan: e.target.value } }, 'Saved')}
        >
          <option value="risky">Risky plans only</option>
          <option value="always">Always</option>
          <option value="off">Never</option>
        </select>
      </label>
      <label className={`flex items-center justify-between gap-3 ${local ? '' : 'text-slate-400'}`}>
        <span>
          Ask the online model when a step keeps failing
          <span className="block text-xs text-slate-500">
            Offline mode only, needs an online API key. Off by default; the privacy guard masks sensitive data first.
          </span>
        </span>
        <input
          type="checkbox"
          className="h-4 w-4 accent-indigo-600"
          aria-label="Ask the online model when a step keeps failing"
          checked={a.escalate_to_cloud}
          disabled={!local}
          onChange={(e) => patch({ agent: { escalate_to_cloud: e.target.checked } })}
        />
      </label>
    </div>
  );
}

function CodeRunnerSettings({ settings, patch }: { settings: Settings; patch: (p: unknown, msg?: string) => Promise<void> | void }) {
  const c = { ...CODE_RUNNER_DEFAULTS, ...(settings.code_runner ?? {}) };
  const [t, setT] = useState(c.timeout_seconds);
  const [m, setM] = useState(c.memory_mb);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    setT(c.timeout_seconds);
    setM(c.memory_mb);
  }, [c.timeout_seconds, c.memory_mb]);
  const save = (field: 'timeout_seconds' | 'memory_mb', v: number) => {
    const e = codeLimitError(field, v);
    setErr(e);
    if (!e && v !== c[field]) void patch({ code_runner: { [field]: v } }, 'Saved');
  };
  return (
    <div className="space-y-2 text-sm">
      <label className="flex items-center justify-between gap-3">
        <span>
          Let the assistant run Python for analysis and charts
          <span className="block text-xs text-slate-500">
            In a locked-down process: no internet, reads only your approved folders, writes only to a new output folder. The code is shown in the step and kept in the audit log.
          </span>
        </span>
        <LockNote show={isLocked(settings.policy, 'code_runner.enabled')} />
        <input
          type="checkbox"
          className="h-4 w-4 accent-indigo-600"
          aria-label="Let the assistant run Python"
          checked={c.enabled}
          disabled={isLocked(settings.policy, 'code_runner.enabled')}
          onChange={(e) => void patch({ code_runner: { enabled: e.target.checked } }, e.target.checked ? 'Code runner on' : 'Code runner off')}
        />
      </label>
      <div className={`flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-slate-600 ${c.enabled ? '' : 'opacity-50'}`}>
        <label className="flex items-center gap-1.5">
          Time limit
          <input className="input !w-20 !px-1.5 !py-0.5 text-center text-xs" type="number" min={5} max={1800} aria-label="Time limit (seconds)"
            value={t} disabled={!c.enabled} onChange={(e) => setT(Number(e.target.value))} onBlur={() => save('timeout_seconds', t)} />
          seconds
        </label>
        <label className="flex items-center gap-1.5">
          Memory limit
          <input className="input !w-20 !px-1.5 !py-0.5 text-center text-xs" type="number" min={256} max={16384} step={256} aria-label="Memory limit (MB)"
            value={m} disabled={!c.enabled} onChange={(e) => setM(Number(e.target.value))} onBlur={() => save('memory_mb', m)} />
          MB
        </label>
      </div>
      {err && <div className="text-xs text-red-600">{err}</div>}
    </div>
  );
}

function IdleUnload({ settings, patch }: { settings: Settings; patch: (p: unknown, msg?: string) => Promise<void> | void }) {
  const mins = settings.llm.local.idle_unload_minutes ?? 5;
  const [value, setValue] = useState(mins || 5);
  useEffect(() => setValue(mins || 5), [mins]);
  const on = mins > 0;
  return (
    <div className="mb-4 rounded-lg border border-slate-200 px-3 py-2.5" aria-label="Free memory when idle">
      <label className="flex cursor-pointer items-center gap-2 text-sm font-medium text-slate-800">
        <input
          type="checkbox"
          className="h-4 w-4 accent-indigo-600"
          checked={on}
          onChange={(e) => void patch({ llm: { local: { idle_unload_minutes: e.target.checked ? value || 5 : 0 } } }, e.target.checked ? 'The model will sleep when idle' : 'The model stays loaded')}
        />
        Free memory when idle
      </label>
      <p className="mt-1 text-xs text-slate-500">
        Unloads the local AI model after
        <input
          className="input mx-1.5 inline-block !w-16 !px-1.5 !py-0.5 text-center text-xs"
          type="number"
          min={1}
          max={1440}
          value={value}
          disabled={!on}
          aria-label="Minutes before unloading"
          onChange={(e) => setValue(Number(e.target.value))}
          onBlur={() => on && value !== mins && value >= 1 && void patch({ llm: { local: { idle_unload_minutes: value } } }, 'Saved')}
        />
        minutes without use and wakes it on your next request (a few seconds). OCR, speech and search models are also released after 5 idle minutes.
        Flows without an AI step never wake it.
      </p>
    </div>
  );
}

export function SettingsDrawer() {
  const open = useUi((s) => s.settingsOpen);
  const setOpen = useUi((s) => s.setSettingsOpen);
  const toast = useUi((s) => s.toast);
  const settings = useApp((s) => s.settings);
  const workspaces = useApp((s) => s.workspaces);
  const refreshSettings = useApp((s) => s.refreshSettings);
  const refreshWorkspaces = useApp((s) => s.refreshWorkspaces);
  const refreshHealth = useApp((s) => s.refreshHealth);
  const [local, setLocal] = useState({ ctx_size: 8192, threads: 0, gpu_layers: 0 });
  const [test, setTest] = useState<string | null>(null);
  const [outlook, setOutlook] = useState<{ available: boolean; reason?: string | null; profile?: string | null } | null>(null);
  const [checkingOutlook, setCheckingOutlook] = useState(false);

  const loadOutlook = async (probe = false) => {
    setCheckingOutlook(true);
    try {
      const r = probe ? (await api.onboardingDetect()).outlook : (await api.systemInfo()).outlook;
      setOutlook(r);
    } catch {
      setOutlook(null);
    } finally {
      setCheckingOutlook(false);
    }
  };

  useEffect(() => {
    if (open) {
      void refreshSettings();
      void refreshWorkspaces();
      void loadOutlook();
      setTest(null);
    }
  }, [open, refreshSettings, refreshWorkspaces]);

  useEffect(() => {
    if (settings) {
      const l = settings.llm.local;
      setLocal({ ctx_size: l.ctx_size, threads: l.threads, gpu_layers: l.gpu_layers });
    }
  }, [settings]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && setOpen(false);
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [setOpen]);

  if (!open) return null;

  const patch = async (p: unknown, msg?: string) => {
    try {
      await api.patchSettings(p);
      await refreshSettings();
      if (msg) toast('success', msg);
      setTimeout(() => void refreshHealth(), 1000);
    } catch (e) {
      toast('error', errMsg(e));
    }
  };

  const addFolder = async () => {
    for (const p of await native.pickFolder()) {
      try {
        await api.addWorkspace(p);
      } catch (e) {
        toast('error', `${p}: ${errMsg(e)}`);
      }
    }
    await refreshWorkspaces();
  };

  const removeFolder = async (id: string) => {
    try {
      await api.removeWorkspace(id);
      await refreshWorkspaces();
    } catch (e) {
      toast('error', errMsg(e));
    }
  };

  const runTest = async () => {
    setTest('Testing…');
    try {
      const r = await api.testLlm();
      setTest(r.ok ? `✓ ${r.model ?? 'Model'} responded in ${r.latency_ms ?? '?'} ms${r.supports_tools === false ? ' (no tool calling)' : ''}` : `✗ ${r.error ?? 'Failed'}`);
    } catch (e) {
      setTest(`✗ ${errMsg(e)}`);
    }
  };

  const mode = settings?.llm.mode ?? 'local';
  const pol = settings?.policy;

  return (
    <div className="fixed inset-0 z-40 flex justify-end bg-black/40" onClick={() => setOpen(false)}>
      <aside className="flex h-full w-[480px] max-w-full flex-col bg-surface shadow-2xl" onClick={(e) => e.stopPropagation()} aria-label="Settings">
        <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3">
          <h2 className="text-base font-semibold">Settings</h2>
          <button className="btn-ghost !px-2" onClick={() => setOpen(false)} aria-label="Close settings">
            ✕
          </button>
        </div>
        <div className="flex-1 overflow-auto">
          {!settings ? (
            <div className="p-5 text-sm text-slate-500">Loading…</div>
          ) : (
            <>
              <PolicyBanner policy={pol} />
              <Section title="Appearance">
                <div className="flex items-center justify-between gap-3 text-sm text-slate-700">
                  <span>Theme</span>
                  <ThemePicker />
                </div>
              </Section>

              <Section title="AI mode">
                <LockNote show={isLocked(pol, 'llm.mode')} className="mb-2" />
                <div className="flex gap-2">
                  {(['local', 'cloud'] as const).map((m) => (
                    <label
                      key={m}
                      className={`flex flex-1 cursor-pointer items-center gap-2 rounded-md border px-3 py-2 text-sm ${
                        mode === m ? 'border-indigo-500 bg-indigo-50' : 'border-slate-200'
                      }`}
                    >
                      <input type="radio" name="mode" className="accent-indigo-600" checked={mode === m} disabled={isLocked(pol, 'llm.mode')} onChange={() => patch({ llm: { mode: m } }, `Switched to ${m === 'local' ? 'Offline' : 'Online'} mode`)} />
                      {m === 'local' ? '🔒 Offline (local model)' : '🌐 Online API'}
                    </label>
                  ))}
                </div>
                <div className="mt-3 flex items-center gap-2">
                  <button className="btn-secondary !py-1 text-xs" onClick={runTest}>
                    Test connection
                  </button>
                  {test && <span className={`text-xs ${test.startsWith('✓') ? 'text-emerald-600' : test.startsWith('✗') ? 'text-red-600' : 'text-slate-400'}`}>{test}</span>}
                </div>
              </Section>

              {mode === 'cloud' && (
                <Section title="Online API">
                  <CloudConfig />
                </Section>
              )}

              <Section title="Privacy (online mode)">
                <PrivacySettings settings={settings} patch={patch} />
              </Section>

              <Section title="Connected (online)">
                <ConnectedSettings settings={settings} patch={patch} />
              </Section>

              <Section title="Teams chat">
                <TeamsChatSettings settings={settings} patch={patch} />
              </Section>

              <Section title="Team reporting">
                <TeamReportSettings settings={settings} patch={patch} />
              </Section>

              <Section title="Local models">
                <div className="mb-2 flex items-center gap-1.5 text-xs text-slate-600">
                  What your PC can do <CapabilityInfo />
                </div>
                <ModelRecommendationLine />
                <IdleUnload settings={settings} patch={patch} />
                <ModelManager />
                <div className="mt-4 border-t border-slate-100 pt-3">
                  <SpeechModels />
                </div>
                <details className="mt-4">
                  <summary className="cursor-pointer text-xs font-medium text-slate-600">Advanced engine settings</summary>
                  <div className="mt-3 grid grid-cols-3 gap-2">
                    <div>
                      <label className="label">Context</label>
                      <input className="input" type="number" min={2048} step={1024} value={local.ctx_size} onChange={(e) => setLocal({ ...local, ctx_size: Number(e.target.value) })} />
                    </div>
                    <div>
                      <label className="label">Threads</label>
                      <input className="input" type="number" min={0} value={local.threads} onChange={(e) => setLocal({ ...local, threads: Number(e.target.value) })} />
                    </div>
                    <div>
                      <label className="label">GPU layers</label>
                      <input className="input" type="number" min={0} value={local.gpu_layers} onChange={(e) => setLocal({ ...local, gpu_layers: Number(e.target.value) })} />
                    </div>
                  </div>
                  <p className="mt-1 text-[11px] text-slate-400">Threads 0 = automatic. GPU layers 0 = CPU only. Saving restarts the engine.</p>
                  <button className="btn-secondary mt-2 !py-1 text-xs" onClick={() => patch({ llm: { local } }, 'Engine settings saved — restarting engine')}>
                    Save engine settings
                  </button>
                </details>
              </Section>

              <Section title="Approved folders">
                <ul className="mb-2 space-y-1">
                  {workspaces.map((w) => (
                    <li key={w.id} className="flex items-center gap-2 rounded-md border border-slate-200 px-2.5 py-1.5 text-sm">
                      <span>{w.kind === 'onedrive' ? '☁️' : w.kind === 'policy' ? '🏢' : '🗂️'}</span>
                      <span className="min-w-0 flex-1 truncate" title={w.path}>
                        {w.path}
                      </span>
                      {w.locked ? (
                        <LockNote show />
                      ) : (
                        <button className="btn-ghost !px-1.5 !py-0.5 text-xs text-red-600" onClick={() => removeFolder(w.id)}>
                          Remove
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
                <button className="btn-secondary !py-1 text-xs" onClick={addFolder}>
                  + Add folder…
                </button>
                {pol?.restrict_folders && <p className="mt-1 text-[11px] text-amber-700">Your organisation allows only folders inside the ones marked 🏢.</p>}
              </Section>

              <Section title="Semantic search">
                <SearchSettings />
              </Section>

              <Section title="Brand Kit">
                <BrandKitSettings />
              </Section>

              <Section title="Skills & Templates">
                <RolePacks />
              </Section>

              <Section title="Live Office">
                <LiveOfficeSettings />
              </Section>

              <Section title="Meeting recorder">
                <MeetingSettings settings={settings} patch={patch} />
              </Section>

              <Section title="Background & tray">
                <TraySettings />
              </Section>

              <Section title="External tools (MCP)">
                <McpSettings />
              </Section>

              <Section title="Email (Classic Outlook)">
                <label className="flex items-center justify-between gap-3 py-1 text-sm">
                  <span>
                    Let the assistant use Outlook
                    <span className="block text-xs text-slate-500">
                      Search mail, save attachments, create drafts. Sending always asks you first.
                    </span>
                  </span>
                  <input
                    type="checkbox"
                    className="h-4 w-4 accent-indigo-600"
                    checked={Boolean((settings as any).outlook?.enabled)}
                    onChange={async (e) => {
                      await patch({ outlook: { enabled: e.target.checked } }, e.target.checked ? 'Outlook turned on' : 'Outlook turned off');
                      await loadOutlook(e.target.checked);
                    }}
                  />
                </label>
                <div className="mt-1 flex items-center justify-between gap-2 text-xs">
                  <span className={outlook?.available ? 'text-emerald-700' : 'text-slate-500'}>
                    {checkingOutlook
                      ? 'Checking…'
                      : outlook?.available
                        ? `Connected${outlook.profile ? ` (profile ${outlook.profile})` : ''}`
                        : outlook?.reason ?? 'Not connected'}
                  </span>
                  <button className="btn-secondary !py-1 text-xs" onClick={() => void loadOutlook(true)} disabled={checkingOutlook}>
                    Check again
                  </button>
                </div>
              </Section>

              <Section title="Safety">
                <label className="flex items-center justify-between gap-3 py-1 text-sm">
                  <span>
                    Ask before creating or editing files <span className="text-xs text-slate-400">(Tier 2)</span>{' '}
                    <LockNote show={isLocked(pol, 'hitl.tier2_requires_approval')} />
                    <span className="block text-xs text-slate-500">Off: edits run automatically but are always backed up for Undo.</span>
                  </span>
                  <input
                    type="checkbox"
                    className="h-4 w-4 accent-indigo-600"
                    checked={settings.hitl.tier2_requires_approval}
                    disabled={isLocked(pol, 'hitl.tier2_requires_approval')}
                    onChange={(e) => patch({ hitl: { tier2_requires_approval: e.target.checked } })}
                  />
                </label>
                <label className="flex items-center justify-between gap-3 py-1 text-sm text-slate-500">
                  <span>
                    Ask before deleting, overwriting or sending <span className="text-xs">(Tier 3)</span>
                    <span className="block text-xs">Always on.</span>
                  </span>
                  <input type="checkbox" className="h-4 w-4" checked disabled />
                </label>
              </Section>

              <Section title="Multi-step tasks">
                <PlanSettings settings={settings} patch={patch} />
              </Section>

              <Section title="Code runner">
                <CodeRunnerSettings settings={settings} patch={patch} />
                <OnlineCodeHelp settings={settings} patch={patch} />
              </Section>

              <Section title="Visual mode">
                <VisualSettings settings={settings} patch={patch} />
              </Section>
              <Section title="Desktop apps">
                <DesktopSettings settings={settings} patch={patch} />
              </Section>

              <Section title="Audit Log">
                <AuditLogSettings settings={settings} patch={patch} />
              </Section>

              <Section title="Updates">
                <UpdatesSettings />
              </Section>

              <Section title="Diagnostics & Repair">
                <DiagnosticsSettings />
                <TeamReportStatusLine />
                <div className="mt-4 border-t border-slate-100 pt-3">
                  <h4 className="mb-2 text-xs font-semibold text-slate-700">Quality test set</h4>
                  <QualitySettings />
                </div>
              </Section>
            </>
          )}
        </div>
      </aside>
    </div>
  );
}

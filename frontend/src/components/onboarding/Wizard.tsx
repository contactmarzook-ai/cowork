import { useEffect, useState } from 'react';
import { CapabilityInfo } from '../common/CapabilityInfo';
import { api, errMsg, native } from '../../api/client';
import type { OnboardingDetect } from '../../api/types';
import { useApp } from '../../state/app';
import { useUi } from '../../state/ui';
import { CloudConfig } from '../common/CloudConfig';
import { ModelManager } from '../common/ModelManager';
import { Spinner } from '../common/Spinner';

const STEPS = ['Folders', 'Outlook', 'AI model'];

export function Wizard() {
  const [step, setStep] = useState(0);
  const [detect, setDetect] = useState<OnboardingDetect | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [extra, setExtra] = useState<string[]>([]);
  const [outlook, setOutlook] = useState<'connected' | 'skipped'>('skipped');
  const [mode, setMode] = useState<'local' | 'cloud'>('local');
  const [busy, setBusy] = useState(false);
  const [sample, setSample] = useState(true); // v2.2 first run: a sample folder to try things on (SPEC §33.3)
  const [test, setTest] = useState<string | null>(null);
  const toast = useUi((s) => s.toast);
  const app = useApp();

  useEffect(() => {
    api
      .onboardingDetect()
      .then((d) => {
        setDetect(d);
        const od = d.onedrive.map((o) => o.path);
        setSelected(od.length ? od : d.suggested_workspaces.slice(0, 1));
        setOutlook(d.outlook.available ? 'connected' : 'skipped');
      })
      .catch((e) => toast('error', `Detection failed: ${errMsg(e)}`));
  }, [toast]);

  const candidates = Array.from(new Set([...(detect?.onedrive.map((o) => o.path) ?? []), ...(detect?.suggested_workspaces ?? []), ...extra]));
  const toggle = (p: string) => setSelected((s) => (s.includes(p) ? s.filter((x) => x !== p) : [...s, p]));

  const addFolder = async () => {
    const ps = await native.pickFolder();
    setExtra((e) => [...e, ...ps]);
    setSelected((s) => [...s, ...ps]);
  };

  const saveWorkspaces = async (): Promise<boolean> => {
    if (!selected.length && !sample) {
      toast('error', 'Choose at least one folder the assistant may use.');
      return false;
    }
    setBusy(true);
    try {
      const existing = new Set((await api.workspaces()).map((w) => w.path.toLowerCase()));
      for (const p of selected) {
        if (existing.has(p.toLowerCase())) continue;
        try {
          await api.addWorkspace(p);
        } catch (e) {
          toast('error', `${p}: ${errMsg(e)}`);
        }
      }
      if (sample) {
        try {
          await api.sampleWorkspace();
        } catch (e) {
          toast('error', `Sample folder: ${errMsg(e)}`);
        }
      }
      await app.refreshWorkspaces();
      return useApp.getState().workspaces.length > 0;
    } finally {
      setBusy(false);
    }
  };

  const chooseMode = async (m: 'local' | 'cloud') => {
    setMode(m);
    try {
      await api.patchSettings({ llm: { mode: m } });
      await app.refreshSettings();
    } catch (e) {
      toast('error', errMsg(e));
    }
  };

  const runTest = async () => {
    setTest('…');
    try {
      const r = await api.testLlm();
      setTest(r.ok ? `✓ Connected to ${r.model ?? 'model'} (${r.latency_ms ?? '?'} ms)${r.supports_tools === false ? ' — tool calling not detected' : ''}` : `✗ ${r.error ?? 'Failed'}`);
    } catch (e) {
      setTest(`✗ ${errMsg(e)}`);
    }
  };

  const finish = async () => {
    setBusy(true);
    try {
      await api.onboardingComplete(useApp.getState().workspaces.map((w) => w.path), outlook);
      await Promise.all([app.refreshOnboarding(), app.refreshSettings(), app.refreshHealth()]);
    } catch (e) {
      toast('error', errMsg(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex h-full items-center justify-center bg-gradient-to-br from-slate-50 to-indigo-50 p-6">
      <div className="flex max-h-full w-full max-w-2xl flex-col overflow-hidden rounded-2xl bg-surface shadow-xl">
        <div className="border-b border-slate-100 px-8 pb-4 pt-6">
          <h1 className="text-xl font-semibold text-slate-900">Welcome to Star Desk</h1>
          <p className="text-sm text-slate-500">Three quick steps and your offline AI coworker is ready.</p>
          <ol className="mt-4 flex gap-2">
            {STEPS.map((s, i) => (
              <li key={s} className="flex flex-1 items-center gap-2">
                <span
                  className={`flex h-6 w-6 items-center justify-center rounded-full text-xs font-semibold ${
                    i < step ? 'bg-emerald-500 text-white' : i === step ? 'bg-slate-900 text-surface' : 'bg-slate-200 text-slate-500'
                  }`}
                >
                  {i < step ? '✓' : i + 1}
                </span>
                <span className={`text-sm ${i === step ? 'font-medium text-slate-800' : 'text-slate-500'}`}>{s}</span>
              </li>
            ))}
          </ol>
        </div>

        <div className="min-h-[320px] flex-1 overflow-auto px-8 py-5">
          {!detect ? (
            <div className="flex items-center gap-2 text-sm text-slate-500">
              <Spinner /> Looking at this PC…
            </div>
          ) : step === 0 ? (
            <div>
              <h2 className="font-medium text-slate-800">Which folders may the assistant work in?</h2>
              <p className="mb-3 text-sm text-slate-500">
                It can only read and change files inside these folders. You can change this later in Settings.
              </p>
              {detect.onedrive.length > 0 && (
                <p className="mb-2 text-xs text-emerald-700">☁️ OneDrive found: {detect.onedrive.map((o) => o.path).join(', ')}</p>
              )}
              <ul className="space-y-1.5">
                {candidates.map((p) => (
                  <li key={p}>
                    <label className="flex cursor-pointer items-center gap-2 rounded-md border border-slate-200 px-3 py-2 text-sm hover:bg-slate-50">
                      <input type="checkbox" className="accent-indigo-600" checked={selected.includes(p)} onChange={() => toggle(p)} />
                      <span>{detect.onedrive.some((o) => o.path === p) ? '☁️' : '🗂️'}</span>
                      <span className="truncate">{p}</span>
                    </label>
                  </li>
                ))}
              </ul>
              <button className="btn-secondary mt-3" onClick={addFolder}>
                + Add another folder…
              </button>
              <label className="mt-3 flex cursor-pointer items-start gap-2 rounded-md border border-indigo-200 bg-indigo-50/50 px-3 py-2 text-sm">
                <input type="checkbox" className="mt-0.5 accent-indigo-600" checked={sample} onChange={(e) => setSample(e.target.checked)} aria-label="Add a sample folder" />
                <span>
                  <span className="font-medium text-slate-800">Also add a sample folder to try things on</span>
                  <span className="block text-xs text-slate-500">
                    “Star Desk sample” in Documents: a messy spreadsheet, meeting notes and a contract, with a guided first task.
                  </span>
                </span>
              </label>
            </div>
          ) : step === 1 ? (
            <div>
              <h2 className="font-medium text-slate-800">Classic Outlook</h2>
              <p className="mb-4 text-sm text-slate-500">
                With Classic Outlook the assistant can search mail, save attachments and prepare drafts. It never sends without your
                approval.
              </p>
              {detect.outlook.available ? (
                <div className="rounded-md border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-800">
                  ✓ Classic Outlook detected{detect.outlook.profile ? ` (profile: ${detect.outlook.profile})` : ''}.
                </div>
              ) : (
                <div className="rounded-md border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800">
                  Classic Outlook isn’t available{detect.outlook.reason ? `: ${detect.outlook.reason}` : ''}. Email features will be
                  turned off; everything else works.
                </div>
              )}
              <div className="mt-4 flex gap-2">
                {detect.outlook.available && (
                  <button className={outlook === 'connected' ? 'btn-primary' : 'btn-secondary'} onClick={() => setOutlook('connected')}>
                    Use Outlook
                  </button>
                )}
                <button className={outlook === 'skipped' ? 'btn-primary' : 'btn-secondary'} onClick={() => setOutlook('skipped')}>
                  Skip email
                </button>
              </div>
            </div>
          ) : (
            <div>
              <h2 className="font-medium text-slate-800">Choose the AI brain</h2>
              <div className="my-3 grid grid-cols-2 gap-2">
                <button
                  className={`rounded-lg border p-3 text-left ${mode === 'local' ? 'border-indigo-500 bg-indigo-50' : 'border-slate-200'}`}
                  onClick={() => chooseMode('local')}
                >
                  <div className="text-sm font-medium">🔒 Offline (recommended)</div>
                  <div className="text-xs text-slate-500">Runs on this PC. Nothing leaves your computer.</div>
                </button>
                <button
                  className={`rounded-lg border p-3 text-left ${mode === 'cloud' ? 'border-indigo-500 bg-indigo-50' : 'border-slate-200'}`}
                  onClick={() => chooseMode('cloud')}
                >
                  <div className="text-sm font-medium">🌐 Online API</div>
                  <div className="text-xs text-slate-500">Use your OpenAI / Anthropic / OpenRouter key.</div>
                </button>
              </div>
              <div className="mb-2 flex items-center gap-1.5 text-xs text-slate-600">
                What can this PC handle? <CapabilityInfo />
              </div>
              {mode === 'local' ? <ModelManager compact /> : <CloudConfig />}
              <div className="mt-4 flex items-center gap-2">
                <button className="btn-secondary" onClick={runTest}>
                  Test connection
                </button>
                {test && <span className={`text-xs ${test.startsWith('✓') ? 'text-emerald-600' : test === '…' ? 'text-slate-400' : 'text-red-600'}`}>{test}</span>}
              </div>
            </div>
          )}
        </div>

        <div className="flex justify-between border-t border-slate-100 bg-slate-50 px-8 py-3">
          <button className="btn-ghost" disabled={step === 0 || busy} onClick={() => setStep(step - 1)}>
            Back
          </button>
          {step < 2 ? (
            <button
              className="btn-primary"
              disabled={!detect || busy}
              onClick={async () => {
                if (step === 0 && !(await saveWorkspaces())) return;
                setStep(step + 1);
              }}
            >
              {busy ? <Spinner className="h-3.5 w-3.5 !text-current" /> : null} Continue
            </button>
          ) : (
            <button className="btn-primary" disabled={busy} onClick={finish}>
              Finish setup
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

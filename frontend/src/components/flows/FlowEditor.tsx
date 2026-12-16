import { useEffect, useMemo, useState } from 'react';
import type { FlowInput, FlowStep, FlowTool } from '../../api/types';
import {
  HUMAN_REVIEW,
  LLM_PROMPT,
  SPECIAL_TOOLS,
  type StepStatus,
  flowProblems,
  missingInputs,
  moveStep,
  newStep,
  stepLabel,
  useFlows,
  usesAi,
} from '../../state/flows';
import { basename } from '../common/util';
import { Spinner } from '../common/Spinner';
import { VisualBanner } from '../common/VisualBanner';
import { useApp } from '../../state/app';
import { visualSettings } from '../../state/visualGuard';
import { FlowApprovalModal } from './FlowApprovalModal';

/** v2.10 (SPEC §42): Background (default) or Visual flow. */
function ModeToggle({ visual, disabled, onChange }: { visual: boolean; disabled: boolean; onChange: (visual: boolean) => void }) {
  const opt = (on: boolean, label: string, hint: string) => (
    <button
      role="radio"
      aria-checked={visual === on}
      disabled={disabled}
      title={hint}
      className={`whitespace-nowrap px-3 py-1 text-xs ${visual === on ? 'bg-slate-900 text-surface' : 'text-slate-600 hover:bg-slate-50'}`}
      onClick={() => onChange(on)}
    >
      {label}
    </button>
  );
  return (
    <span role="radiogroup" aria-label="Flow mode" className="inline-flex overflow-hidden rounded-full border border-slate-200">
      {opt(false, '⚙️ Background', 'Runs through files, Excel, Word and Outlook in the background — fastest, does not touch your mouse')}
      {opt(true, '🖱️ Visual', 'Clicks and types on screen in a visible browser or desktop app, using the saved selectors')}
    </span>
  );
}

const STATUS: Record<StepStatus, { label: string; cls: string }> = {
  pending: { label: 'Waiting', cls: 'bg-slate-100 text-slate-500' },
  awaiting: { label: 'Needs you', cls: 'bg-amber-100 text-amber-800' },
  running: { label: 'Running', cls: 'bg-indigo-100 text-indigo-700' },
  done: { label: 'Done', cls: 'bg-emerald-100 text-emerald-700' },
  failed: { label: 'Failed', cls: 'bg-red-100 text-red-700' },
  skipped: { label: 'Skipped', cls: 'bg-slate-100 text-slate-500' },
};

function tierOf(tool: string, tools: FlowTool[]): number {
  return tools.find((t) => t.name === tool)?.tier ?? 1;
}

function Toggle({ on, onChange, label }: { on: boolean; onChange: (v: boolean) => void; label: string }) {
  return (
    <label className="flex cursor-pointer select-none items-center gap-1.5 text-xs text-slate-600">
      <input type="checkbox" className="h-3.5 w-3.5 accent-indigo-600" checked={on} onChange={(e) => onChange(e.target.checked)} />
      {label}
    </label>
  );
}

function ArgsEditor({ step, onChange }: { step: FlowStep; onChange: (args: Record<string, unknown>) => void }) {
  const [text, setText] = useState(() => JSON.stringify(step.args, null, 2));
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => setText(JSON.stringify(step.args, null, 2)), [step.args]);

  if (step.tool === LLM_PROMPT || step.tool === HUMAN_REVIEW) {
    const key = step.tool === LLM_PROMPT ? 'prompt' : 'message';
    return (
      <div>
        <label className="label" htmlFor={`arg-${step.id}`}>
          {step.tool === LLM_PROMPT ? 'Prompt for the AI' : 'Message shown when the flow pauses'}
        </label>
        <textarea
          id={`arg-${step.id}`}
          className="input h-20 text-sm"
          value={String(step.args[key] ?? '')}
          placeholder={step.tool === LLM_PROMPT ? 'e.g. Summarise this in 3 bullets: {{steps.s1.data}}' : ''}
          onChange={(e) => onChange({ ...step.args, [key]: e.target.value })}
        />
      </div>
    );
  }
  return (
    <div>
      <label className="label" htmlFor={`arg-${step.id}`}>
        Arguments (JSON) — use <code className="text-[11px]">{'{{input.name}}'}</code> or <code className="text-[11px]">{'{{steps.s1.output}}'}</code>
      </label>
      <textarea
        id={`arg-${step.id}`}
        className="input h-28 font-mono text-xs"
        value={text}
        spellCheck={false}
        onChange={(e) => setText(e.target.value)}
        onBlur={() => {
          try {
            const v = JSON.parse(text || '{}');
            if (!v || typeof v !== 'object' || Array.isArray(v)) throw new Error();
            setErr(null);
            onChange(v);
          } catch {
            setErr('Not valid JSON — the change was not applied.');
          }
        }}
      />
      {err && <div className="mt-1 text-xs text-red-600">{err}</div>}
    </div>
  );
}

function StepCard({ step, index, count }: { step: FlowStep; index: number; count: number }) {
  const draft = useFlows((s) => s.draft!);
  const tools = useFlows((s) => s.tools);
  const setSteps = useFlows((s) => s.setSteps);
  const run = useFlows((s) => s.run);
  const [open, setOpen] = useState(false);
  const status = run.status[step.id];
  const result = run.results[step.id];
  const progress = run.progress[step.id];
  const tier = step.tool === LLM_PROMPT || step.tool === HUMAN_REVIEW ? 1 : tierOf(step.tool, tools);
  const plan = run.plan.find((p) => p.id === step.id);
  const update = (patch: Partial<FlowStep>) => setSteps(draft.steps.map((s) => (s.id === step.id ? { ...s, ...patch } : s)));
  const locked = run.running;

  return (
    <li
      className={`rounded-xl border bg-surface shadow-sm ${step.enabled ? 'border-slate-200' : 'border-dashed border-slate-300 opacity-60'} ${
        status === 'running' ? 'ring-2 ring-indigo-300' : status === 'awaiting' ? 'ring-2 ring-amber-300' : ''
      }`}
      aria-label={`Step ${index + 1}: ${stepLabel(step)}`}
    >
      <div className="flex items-center gap-2 px-3 py-2.5">
        <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-slate-100 text-xs font-semibold text-slate-600">{index + 1}</span>
        <span className="shrink-0" aria-hidden>
          {step.tool === HUMAN_REVIEW ? '👀' : step.tool === LLM_PROMPT ? '✨' : '⚙️'}
        </span>
        <button className="min-w-0 flex-1 truncate text-left text-sm font-medium text-slate-800" onClick={() => setOpen(!open)} title="Edit this step">
          {stepLabel(step)}
        </button>
        {step.tool !== HUMAN_REVIEW && (
          <span className={`shrink-0 rounded px-1.5 py-0.5 text-[10px] font-semibold ${tier >= 3 ? 'bg-red-100 text-red-700' : tier === 2 ? 'bg-amber-100 text-amber-800' : 'bg-slate-100 text-slate-500'}`}>
            Tier {plan?.tier ?? tier}
          </span>
        )}
        {step.require_approval && step.tool !== HUMAN_REVIEW && (
          <span className="shrink-0 text-xs" title="Pauses for your approval before running">
            ✋
          </span>
        )}
        {status && <span className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium ${STATUS[status].cls}`}>{STATUS[status].label}</span>}
        <div className="flex shrink-0 items-center">
          <button className="btn-ghost !px-1.5 !py-0.5 text-xs" disabled={locked || index === 0} onClick={() => setSteps(moveStep(draft.steps, index, -1))} aria-label="Move step up">
            ↑
          </button>
          <button className="btn-ghost !px-1.5 !py-0.5 text-xs" disabled={locked || index === count - 1} onClick={() => setSteps(moveStep(draft.steps, index, 1))} aria-label="Move step down">
            ↓
          </button>
        </div>
      </div>
      {(progress || result || plan?.error) && (
        <div className={`border-t border-slate-100 px-3 py-1.5 text-xs ${result && !result.ok ? 'text-red-700' : plan?.error ? 'text-red-700' : 'text-slate-600'}`}>
          {status === 'running' && progress ? (
            <span className="flex items-center gap-1.5">
              <Spinner /> {progress}
            </span>
          ) : (
            result?.summary ?? plan?.error
          )}
        </div>
      )}
      {open && (
        <div className="space-y-3 border-t border-slate-100 px-3 py-3">
          <div className="grid grid-cols-[1fr_auto] items-end gap-3">
            <div>
              <label className="label" htmlFor={`title-${step.id}`}>
                Step name (optional)
              </label>
              <input id={`title-${step.id}`} className="input !py-1 text-sm" value={step.title ?? ''} placeholder={stepLabel({ ...step, title: '' })} onChange={(e) => update({ title: e.target.value })} />
            </div>
            <div className="pb-1.5 font-mono text-[11px] text-slate-400">
              {step.id} · {step.tool}
            </div>
          </div>
          <ArgsEditor step={step} onChange={(args) => update({ args })} />
          <div className="flex flex-wrap items-center gap-4">
            <Toggle on={step.enabled} onChange={(v) => update({ enabled: v })} label="Enabled" />
            {step.tool !== HUMAN_REVIEW && <Toggle on={step.require_approval} onChange={(v) => update({ require_approval: v })} label="Pause for approval" />}
            <Toggle on={step.continue_on_error} onChange={(v) => update({ continue_on_error: v })} label="Continue if it fails" />
            <button className="btn-ghost ml-auto !px-2 !py-0.5 text-xs text-red-600" disabled={locked} onClick={() => setSteps(draft.steps.filter((s) => s.id !== step.id))}>
              Delete step
            </button>
          </div>
        </div>
      )}
    </li>
  );
}

function AddStep() {
  const draft = useFlows((s) => s.draft!);
  const tools = useFlows((s) => s.tools);
  const setSteps = useFlows((s) => s.setSteps);
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState('');
  const shown = useMemo(() => {
    const qq = q.trim().toLowerCase();
    const all = [...SPECIAL_TOOLS.map((t) => ({ ...t, group: 'Flow' })), ...tools];
    return all.filter((t) => !qq || t.name.includes(qq.replace(/ /g, '_')) || t.description.toLowerCase().includes(qq));
  }, [q, tools]);
  const add = (name: string) => {
    setSteps([...draft.steps, newStep(name, draft.steps, tools)]);
    setOpen(false);
    setQ('');
  };
  return (
    <div className="relative">
      <div className="flex gap-2">
        <button className="btn-secondary flex-1 !border-dashed" onClick={() => setOpen(!open)} aria-expanded={open}>
          + Add step
        </button>
        <button className="btn-secondary" onClick={() => add(HUMAN_REVIEW)} title="The flow stops here until you continue">
          👀 Pause for human review
        </button>
      </div>
      {open && (
        <div className="absolute inset-x-0 z-20 mt-1 max-h-80 overflow-auto rounded-xl border border-slate-200 bg-surface p-2 shadow-xl">
          <input autoFocus className="input mb-2 !py-1 text-sm" placeholder="Search actions… (e.g. excel, pdf, email)" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search actions" />
          <ul>
            {shown.map((t) => (
              <li key={t.name}>
                <button className="flex w-full items-start gap-2 rounded px-2 py-1.5 text-left hover:bg-slate-100" onClick={() => add(t.name)}>
                  <span className="mt-0.5 w-40 shrink-0 truncate font-mono text-xs text-slate-700">{t.name}</span>
                  <span className="min-w-0 flex-1 text-xs text-slate-500">{t.description}</span>
                  <span className={`shrink-0 text-[10px] font-semibold ${t.tier >= 3 ? 'text-red-600' : t.tier === 2 ? 'text-amber-700' : 'text-slate-400'}`}>T{t.tier}</span>
                </button>
              </li>
            ))}
            {shown.length === 0 && <li className="px-2 py-1 text-xs text-slate-400">No actions match</li>}
          </ul>
        </div>
      )}
    </div>
  );
}

function InputsEditor() {
  const draft = useFlows((s) => s.draft!);
  const edit = useFlows((s) => s.edit);
  const set = (i: number, patch: Partial<FlowInput>) => edit({ inputs: draft.inputs.map((x, j) => (j === i ? { ...x, ...patch } : x)) });
  return (
    <div className="space-y-1.5">
      {draft.inputs.map((inp, i) => (
        <div key={i} className="flex items-center gap-2">
          <input className="input !w-36 !py-1 font-mono text-xs" value={inp.name} aria-label="Input name" onChange={(e) => set(i, { name: e.target.value.replace(/[^A-Za-z0-9_-]/g, '_') })} />
          <select className="input !w-24 !py-1 text-xs" value={inp.type} aria-label="Input type" onChange={(e) => set(i, { type: e.target.value as FlowInput['type'] })}>
            <option value="text">text</option>
            <option value="path">file/folder</option>
            <option value="number">number</option>
          </select>
          <input className="input !py-1 text-xs" placeholder="Default (optional)" value={String(inp.default ?? '')} aria-label="Default value" onChange={(e) => set(i, { default: e.target.value })} />
          <button className="btn-ghost !px-1.5 text-xs" aria-label={`Remove input ${inp.name}`} onClick={() => edit({ inputs: draft.inputs.filter((_, j) => j !== i) })}>
            ✕
          </button>
        </div>
      ))}
      <button
        className="btn-ghost !px-1.5 !py-0.5 text-xs"
        onClick={() => {
          let n = draft.inputs.length + 1;
          while (draft.inputs.some((x) => x.name === `input${n}`)) n++;
          edit({ inputs: [...draft.inputs, { name: `input${n}`, type: 'text', default: '' }] });
        }}
      >
        + Add input
      </button>
    </div>
  );
}

/** Centre-pane flow editor and runner (SPEC §27.2). */
export function FlowEditor() {
  const draft = useFlows((s) => s.draft);
  const dirty = useFlows((s) => s.dirty);
  const visualAllowed = useApp((s) => visualSettings(s.settings).enabled);
  const run = useFlows((s) => s.run);
  const edit = useFlows((s) => s.edit);
  const save = useFlows((s) => s.save);
  const remove = useFlows((s) => s.remove);
  const close = useFlows((s) => s.close);
  const start = useFlows((s) => s.start);
  const cancel = useFlows((s) => s.cancel);
  const [values, setValues] = useState<Record<string, string>>({});
  const [confirmDelete, setConfirmDelete] = useState(false);

  useEffect(() => {
    setValues({});
    setConfirmDelete(false);
  }, [draft?.id]);

  if (!draft) return null;
  const problems = flowProblems(draft);
  const missing = missingInputs(draft.inputs, values);
  const runnable = draft.steps.some((s) => s.enabled) && problems.length === 0;
  const ai = usesAi(draft);
  const isVisual = draft.mode === 'visual';

  return (
    <div className="flex h-full flex-col" aria-label="Flow editor">
      <div className="flex items-center gap-2 border-b border-slate-200 bg-surface px-4 py-2.5">
        <button className="btn-ghost !px-2 !py-1 text-xs" onClick={close} disabled={run.running} title="Back to the chat">
          ← Chat
        </button>
        <span aria-hidden>⛓️</span>
        <input className="min-w-0 flex-1 bg-transparent text-base font-semibold text-slate-900 outline-none" value={draft.name} aria-label="Flow name" onChange={(e) => edit({ name: e.target.value })} />
        {dirty && <span className="text-[11px] text-slate-400">Unsaved</span>}
        <button className="btn-secondary !py-1 text-xs" disabled={!dirty || run.running || !draft.name.trim()} onClick={() => void save()}>
          Save
        </button>
        <button className="btn-secondary !py-1 text-xs" disabled={!runnable || run.running} onClick={() => void start(values, true)} title="Check every step without changing anything">
          Dry run
        </button>
        {isVisual && (
          <button
            className="btn-secondary !py-1 text-xs"
            disabled={!runnable || run.running || missing.length > 0}
            onClick={() => void start(values, false, true)}
            title="Outline each target on screen and move the mouse there, without clicking or typing, so you can check the flow finds the right buttons"
          >
            🔍 Highlight-only dry run
          </button>
        )}
        {run.running ? (
          <button className="btn-primary !bg-red-600 !text-white !py-1 text-xs hover:!bg-red-700" onClick={() => void cancel()}>
            Stop
          </button>
        ) : (
          <button className="btn-primary !py-1 text-xs" disabled={!runnable || missing.length > 0} onClick={() => void start(values, false)} title={missing.length ? `Fill in: ${missing.join(', ')}` : 'Run every step in order'}>
            ▶ Run flow
          </button>
        )}
      </div>

      <div className="min-h-0 flex-1 overflow-auto">
        <div className="mx-auto max-w-3xl space-y-5 px-5 py-5">
          <div>
            <input className="input text-sm" placeholder="What does this flow do? (optional)" value={draft.description} aria-label="Flow description" onChange={(e) => edit({ description: e.target.value })} />
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <ModeToggle
                visual={isVisual}
                disabled={run.running || (!visualAllowed && !isVisual)}
                onChange={(v) => edit(v ? { mode: 'visual', visual: draft.visual ?? { slow_mo: 250 } } : { mode: 'background' })}
              />
              {isVisual && (
                <label className="flex items-center gap-1.5 text-xs text-slate-600">
                  Slow motion
                  <select
                    className="input !w-auto !py-0.5 text-xs"
                    aria-label="Slow motion between steps"
                    value={draft.visual?.slow_mo ?? 250}
                    disabled={run.running}
                    onChange={(e) => edit({ visual: { slow_mo: Number(e.target.value) } })}
                  >
                    <option value={0}>Off</option>
                    <option value={250}>250 ms (default)</option>
                    <option value={500}>500 ms</option>
                    <option value={1000}>1 s</option>
                  </select>
                </label>
              )}
            </div>
            {isVisual && <VisualBanner className="mt-2" />}
            {isVisual && !visualAllowed && (
              <p className="mt-2 rounded-lg bg-red-50 px-3 py-2 text-xs text-red-700">
                Visual mode is turned off (Settings → Visual mode, or your IT policy), so this flow cannot run.
              </p>
            )}
            <p className="mt-1.5 text-xs text-slate-500">
              {ai
                ? '✨ This flow has an AI step — only that step uses the model; every other step runs exactly as saved.'
                : '⚡ Runs exactly as saved, with no AI — fast, repeatable and the model can stay asleep.'}{' '}
              Approvals, undo and the audit log still apply.
            </p>
          </div>

          <section aria-label="Flow inputs" className="rounded-xl border border-slate-200 bg-surface px-4 py-3">
            <h3 className="mb-2 text-[13px] font-medium text-slate-600">Inputs</h3>
            <InputsEditor />
            {draft.inputs.length > 0 && (
              <div className="mt-3 grid grid-cols-[max-content_1fr] items-center gap-x-3 gap-y-1.5 border-t border-slate-100 pt-3">
                {draft.inputs.map((inp) => (
                  <div key={inp.name} className="contents">
                    <label className="text-xs font-medium text-slate-600" htmlFor={`run-${inp.name}`}>
                      {inp.label || inp.name}
                    </label>
                    <input
                      id={`run-${inp.name}`}
                      className="input !py-1 text-sm"
                      placeholder={inp.default !== null && inp.default !== undefined && inp.default !== '' ? `Default: ${inp.default}` : 'Required for this run'}
                      value={values[inp.name] ?? ''}
                      onChange={(e) => setValues({ ...values, [inp.name]: e.target.value })}
                    />
                  </div>
                ))}
              </div>
            )}
          </section>

          <section aria-label="Flow steps">
            <h3 className="mb-2 text-[13px] font-medium text-slate-600">Steps</h3>
            {draft.steps.length === 0 && <p className="mb-2 text-sm text-slate-500">No steps yet. Add the first one below.</p>}
            <ol className="space-y-2">
              {draft.steps.map((s, i) => (
                <StepCard key={s.id} step={s} index={i} count={draft.steps.length} />
              ))}
            </ol>
            <div className="mt-3">
              <AddStep />
            </div>
          </section>

          {problems.length > 0 && (
            <ul className="rounded-lg bg-amber-50 px-4 py-2 text-xs text-amber-800">
              {problems.map((p) => (
                <li key={p}>• {p}</li>
              ))}
            </ul>
          )}

          {(run.notice || run.final) && (
            <section aria-label="Run result" className={`rounded-xl border px-4 py-3 text-sm ${run.ok === false ? 'border-red-200 bg-red-50' : run.ok ? 'border-emerald-200 bg-emerald-50' : 'border-slate-200 bg-surface'}`}>
              {run.notice && !run.final && (
                <div className="flex items-center gap-2 text-slate-600">
                  <Spinner /> {run.notice}
                </div>
              )}
              {run.final && <div className="font-medium text-slate-800">{run.final}</div>}
              {run.llmCalls !== null && !run.dryRun && (
                <div className="mt-1 text-xs text-slate-500">{run.llmCalls === 0 ? 'No AI was used.' : `${run.llmCalls} AI step(s) used the model.`}</div>
              )}
              {run.outputs.length > 0 && (
                <ul className="mt-2 space-y-0.5 text-xs">
                  {run.outputs.map((o) => (
                    <li key={o} className="truncate font-mono text-slate-700" title={o}>
                      📄 {basename(o)}
                    </li>
                  ))}
                </ul>
              )}
            </section>
          )}

          <div className="flex justify-end border-t border-slate-200 pt-3">
            {confirmDelete ? (
              <div className="flex items-center gap-2 text-xs">
                Delete this flow?
                <button className="btn-secondary !py-0.5 text-xs" onClick={() => setConfirmDelete(false)}>
                  Keep
                </button>
                <button className="btn-primary !bg-red-600 !text-white !py-0.5 text-xs" onClick={() => void remove()}>
                  Delete
                </button>
              </div>
            ) : (
              <button className="btn-ghost !py-0.5 text-xs text-slate-500" disabled={run.running} onClick={() => setConfirmDelete(true)}>
                Delete flow
              </button>
            )}
          </div>
        </div>
      </div>
      <FlowApprovalModal />
    </div>
  );
}

import { create } from 'zustand';
import { api, errMsg } from '../api/client';
import type { Flow, FlowApproval, FlowInput, FlowPlanStep, FlowStep, FlowSummary, FlowTool } from '../api/types';
import { useUi } from './ui';

/** Deterministic Flows (SPEC §27): saved step lists that replay through the tool registry without the AI. */

export const HUMAN_REVIEW = 'human_review';
export const LLM_PROMPT = 'llm_prompt';

export const SPECIAL_TOOLS: Pick<FlowTool, 'name' | 'description' | 'tier'>[] = [
  { name: HUMAN_REVIEW, description: 'Pause for human review — the flow waits until you continue', tier: 1 },
  { name: LLM_PROMPT, description: 'Ask the AI — the only kind of step that uses the model', tier: 1 },
];

export function emptyFlow(): Flow {
  return { id: null, name: 'New flow', description: '', mode: 'background', inputs: [], steps: [] };
}

export function nextStepId(steps: FlowStep[]): string {
  let n = steps.length + 1;
  while (steps.some((s) => s.id === `s${n}`)) n++;
  return `s${n}`;
}

export function defaultArgs(tool: string, tools: FlowTool[]): Record<string, unknown> {
  if (tool === HUMAN_REVIEW) return { message: 'Check the results so far before continuing.' };
  if (tool === LLM_PROMPT) return { prompt: '' };
  const t = tools.find((x) => x.name === tool);
  if (!t) return {};
  const out: Record<string, unknown> = {};
  for (const k of t.required) {
    const p = t.properties[k] ?? {};
    out[k] = p.default ?? (p.type === 'integer' || p.type === 'number' ? 0 : p.type === 'boolean' ? false : p.type === 'array' ? [] : '');
  }
  return out;
}

export function newStep(tool: string, steps: FlowStep[], tools: FlowTool[]): FlowStep {
  return {
    id: nextStepId(steps),
    tool,
    args: defaultArgs(tool, tools),
    title: '',
    require_approval: tool === HUMAN_REVIEW,
    continue_on_error: false,
    enabled: true,
  };
}

export function moveStep<T>(list: T[], index: number, dir: -1 | 1): T[] {
  const j = index + dir;
  if (index < 0 || index >= list.length || j < 0 || j >= list.length) return list;
  const out = list.slice();
  [out[index], out[j]] = [out[j], out[index]];
  return out;
}

/** Plain-language label for a step card. */
export function stepLabel(step: FlowStep): string {
  if (step.title) return step.title;
  if (step.tool === HUMAN_REVIEW) return 'Pause for human review';
  if (step.tool === LLM_PROMPT) {
    const p = String(step.args.prompt ?? '');
    return `Ask the AI${p ? `: ${p.length > 60 ? p.slice(0, 57) + '…' : p}` : ''}`;
  }
  const first = Object.entries(step.args)[0];
  const tool = step.tool.replace(/_/g, ' ');
  if (!first) return tool;
  const v = typeof first[1] === 'string' ? first[1] : JSON.stringify(first[1]);
  const short = v.split(/[\\/]/).pop() || v;
  return `${tool} (${short.length > 40 ? short.slice(0, 37) + '…' : short})`;
}

/** References like {{input.x}} / {{steps.s1.output}} used in a step's arguments. */
export function refsIn(args: Record<string, unknown>): { kind: 'input' | 'steps'; name: string }[] {
  const s = JSON.stringify(args);
  const out: { kind: 'input' | 'steps'; name: string }[] = [];
  for (const m of s.matchAll(/\{\{\s*(input|steps)\.([A-Za-z0-9_-]+)/g)) out.push({ kind: m[1] as 'input' | 'steps', name: m[2] });
  return out;
}

/** Problems the editor can show before saving (the backend validates again). */
export function flowProblems(flow: Flow): string[] {
  const out: string[] = [];
  if (!flow.name.trim()) out.push('Give the flow a name.');
  const inputNames = new Set(flow.inputs.map((i) => i.name));
  const seen = new Set<string>();
  flow.steps.forEach((s, i) => {
    for (const r of refsIn(s.args)) {
      if (r.kind === 'input' && !inputNames.has(r.name)) out.push(`Step ${i + 1} uses input "${r.name}", which the flow does not have.`);
      if (r.kind === 'steps' && !seen.has(r.name)) out.push(`Step ${i + 1} uses step "${r.name}" — only earlier steps can be used.`);
    }
    if (s.tool === LLM_PROMPT && !String(s.args.prompt ?? '').trim()) out.push(`Step ${i + 1}: write the prompt for the AI.`);
    seen.add(s.id);
  });
  return out;
}

export function missingInputs(inputs: FlowInput[], values: Record<string, string>): string[] {
  return inputs.filter((i) => !String(values[i.name] ?? '').trim() && (i.default === null || i.default === undefined || i.default === '')).map((i) => i.label || i.name);
}

export function usesAi(flow: Flow): boolean {
  return flow.steps.some((s) => s.enabled && s.tool === LLM_PROMPT);
}

export type StepStatus = 'pending' | 'awaiting' | 'running' | 'done' | 'failed' | 'skipped';

export interface FlowRunState {
  runId: string | null;
  dryRun: boolean;
  /** v2.10: visual highlight-only dry run (outlines targets, clicks nothing) */
  highlightOnly: boolean;
  running: boolean;
  plan: FlowPlanStep[];
  status: Record<string, StepStatus>;
  results: Record<string, { ok: boolean; summary: string }>;
  progress: Record<string, string>;
  approval: FlowApproval | null;
  final: string | null;
  outputs: string[];
  ok: boolean | null;
  llmCalls: number | null;
  notice: string | null;
}

export const idleRun = (): FlowRunState => ({
  runId: null,
  dryRun: false,
  highlightOnly: false,
  running: false,
  plan: [],
  status: {},
  results: {},
  progress: {},
  approval: null,
  final: null,
  outputs: [],
  ok: null,
  llmCalls: null,
  notice: null,
});

/** Reducer for flow SSE events (pure — unit tested). */
export function applyFlowEvent(run: FlowRunState, event: string, data: any): FlowRunState {
  switch (event) {
    case 'run.started':
      return { ...run, runId: data.run_id ?? run.runId, running: true, dryRun: !!data.dry_run, highlightOnly: !!data.highlight_only };
    case 'status':
      return { ...run, notice: data.message ?? null };
    case 'plan': {
      const plan = (data.steps ?? []) as FlowPlanStep[];
      return { ...run, plan, status: Object.fromEntries(plan.map((p) => [p.id, 'pending' as StepStatus])) };
    }
    case 'step.updated':
      return { ...run, status: { ...run.status, [data.step_id]: data.status as StepStatus } };
    case 'tool.progress': {
      const sid = String(data.call_id ?? '').split(':').pop() ?? '';
      return { ...run, progress: { ...run.progress, [sid]: data.message ?? '' } };
    }
    case 'tool.result': {
      const sid = String(data.call_id ?? '').split(':').pop() ?? '';
      const outputs = [...run.outputs];
      for (const o of data.outputs ?? []) if (!outputs.includes(o)) outputs.push(o);
      return { ...run, results: { ...run.results, [sid]: { ok: !!data.ok, summary: data.summary ?? '' } }, outputs };
    }
    case 'approval.required':
      return { ...run, approval: data as FlowApproval };
    case 'approval.resolved':
      return run.approval?.approval_id === data.approval_id ? { ...run, approval: null } : run;
    case 'message.final':
      return { ...run, final: data.text ?? '', notice: null };
    case 'run.completed':
      return { ...run, running: false, approval: null, ok: data.ok ?? null, llmCalls: data.llm_calls ?? null };
    case 'error':
      return { ...run, running: false, approval: null, ok: false, final: data.message ?? 'The flow failed.' };
    default:
      return run;
  }
}

interface FlowsState {
  list: FlowSummary[];
  tools: FlowTool[];
  loaded: boolean;
  /** the flow open in the centre pane (null = chat) */
  draft: Flow | null;
  dirty: boolean;
  run: FlowRunState;
  abort: AbortController | null;
  refresh(): Promise<void>;
  loadTools(): Promise<void>;
  open(id: string): Promise<void>;
  openNew(): void;
  close(): void;
  edit(patch: Partial<Flow>): void;
  setSteps(steps: FlowStep[]): void;
  save(): Promise<Flow | null>;
  remove(): Promise<void>;
  fromThread(tid: string, name?: string): Promise<void>;
  start(inputs: Record<string, string>, dryRun: boolean, highlightOnly?: boolean): Promise<void>;
  /** "run the <name> flow" from the chat box (typed or dictated): open it and run it with its defaults */
  runSaved(id: string): Promise<void>;
  decide(decision: 'approve' | 'edit' | 'stop', args?: Record<string, unknown>): Promise<void>;
  cancel(): Promise<void>;
}

const toast = (kind: 'error' | 'info' | 'success', text: string) => useUi.getState().toast(kind, text);

export const useFlows = create<FlowsState>((set, get) => ({
  list: [],
  tools: [],
  loaded: false,
  draft: null,
  dirty: false,
  run: idleRun(),
  abort: null,

  async refresh() {
    try {
      const r = await api.flows();
      set({ list: r.items, loaded: true });
    } catch {
      set({ loaded: true });
    }
  },

  async loadTools() {
    if (get().tools.length) return;
    try {
      set({ tools: (await api.flowTools()).items });
    } catch {
      /* engine restarting */
    }
  },

  async open(id) {
    try {
      const f = await api.flow(id);
      set({ draft: f, dirty: false, run: idleRun() });
      void get().loadTools();
    } catch (e) {
      toast('error', errMsg(e));
    }
  },

  openNew() {
    set({ draft: emptyFlow(), dirty: true, run: idleRun() });
    void get().loadTools();
  },

  close() {
    if (get().run.running) return;
    set({ draft: null, dirty: false, run: idleRun() });
  },

  edit(patch) {
    const d = get().draft;
    if (d) set({ draft: { ...d, ...patch }, dirty: true });
  },

  setSteps(steps) {
    get().edit({ steps });
  },

  async save() {
    const d = get().draft;
    if (!d) return null;
    try {
      const saved = d.id ? await api.saveFlow(d.id, d) : await api.createFlow(d);
      set({ draft: saved, dirty: false });
      void get().refresh();
      return saved;
    } catch (e) {
      toast('error', errMsg(e));
      return null;
    }
  },

  async remove() {
    const d = get().draft;
    if (!d) return;
    try {
      if (d.id) await api.deleteFlow(d.id);
      set({ draft: null, dirty: false, run: idleRun() });
      void get().refresh();
    } catch (e) {
      toast('error', errMsg(e));
    }
  },

  async fromThread(tid, name) {
    try {
      const f = await api.flowFromThread(tid, name);
      set({ draft: f, dirty: false, run: idleRun() });
      void get().loadTools();
      void get().refresh();
      toast('success', `Saved as flow "${f.name}" — it replays these steps without the AI.`);
    } catch (e) {
      toast('error', errMsg(e));
    }
  },

  async runSaved(id) {
    if (get().run.running) {
      toast('info', 'A flow is already running.');
      return;
    }
    await get().open(id);
    const d = get().draft;
    if (!d) return;
    const missing = missingInputs(d.inputs, {});
    if (missing.length) {
      toast('info', `Flow "${d.name}" needs: ${missing.join(', ')}. Fill them in and press Run.`);
      return;
    }
    toast('info', `Running flow "${d.name}" — no AI used.`);
    await get().start({}, false);
  },

  async start(inputs, dryRun, highlightOnly = false) {
    let d = get().draft;
    if (!d || get().run.running) return;
    if (get().dirty || !d.id) {
      d = await get().save();
      if (!d?.id) return;
    }
    const ab = new AbortController();
    set({ abort: ab, run: { ...idleRun(), running: true, dryRun, highlightOnly } });
    try {
      await api.runFlow(
        d.id!,
        { inputs, dry_run: dryRun, ...(highlightOnly ? { highlight_only: true } : {}) },
        (ev, data) => set({ run: applyFlowEvent(get().run, ev, data) }),
        ab.signal,
      );
    } catch (e) {
      if (!ab.signal.aborted) set({ run: { ...get().run, running: false, ok: false, final: errMsg(e) } });
    } finally {
      set({ abort: null, run: { ...get().run, running: false, approval: null } });
      if (get().run.outputs.length) useUi.getState().bumpHistory();
    }
  },

  async decide(decision, args) {
    const { run } = get();
    const ap = run.approval;
    if (!ap || !run.runId) return;
    try {
      await api.flowDecision(run.runId, ap.approval_id, decision, args);
      // the next checkpoint may already have arrived on the stream: only clear the one we answered
      const now = get().run;
      if (now.approval?.approval_id === ap.approval_id) set({ run: { ...now, approval: null } });
    } catch (e) {
      toast('error', errMsg(e));
    }
  },

  async cancel() {
    const { run, abort } = get();
    if (run.runId) {
      try {
        await api.flowCancel(run.runId);
      } catch {
        abort?.abort();
      }
    } else abort?.abort();
  },
}));

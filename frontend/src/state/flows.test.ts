import { describe, expect, it } from 'vitest';
import type { Flow, FlowStep, FlowTool } from '../api/types';
import { applyFlowEvent, defaultArgs, flowProblems, idleRun, missingInputs, moveStep, newStep, nextStepId, refsIn, stepLabel, usesAi } from './flows';
import { HIDDEN_MIN_MS, pollDelay } from './poll';

const step = (id: string, tool = 'list_dir', args: Record<string, unknown> = {}): FlowStep => ({
  id,
  tool,
  args,
  require_approval: false,
  continue_on_error: false,
  enabled: true,
});
const TOOLS: FlowTool[] = [
  {
    name: 'excel_read',
    tier: 1,
    risk: 'read',
    group: 'excel',
    description: 'Read',
    properties: { path: { type: 'string' }, max_rows: { type: 'integer' } },
    required: ['path', 'max_rows'],
  },
];

describe('flow editor helpers', () => {
  it('numbers new steps without clashing and moves steps', () => {
    expect(nextStepId([step('s1'), step('s2')])).toBe('s3');
    expect(nextStepId([step('s2')])).toBe('s3');
    expect(moveStep([1, 2, 3], 0, 1)).toEqual([2, 1, 3]);
    expect(moveStep([1, 2, 3], 0, -1)).toEqual([1, 2, 3]);
    expect(moveStep([1, 2, 3], 2, 1)).toEqual([1, 2, 3]);
  });

  it('prefills required arguments and special steps', () => {
    expect(defaultArgs('excel_read', TOOLS)).toEqual({ path: '', max_rows: 0 });
    const review = newStep('human_review', [], TOOLS);
    expect(review.require_approval).toBe(true);
    expect(review.args.message).toBeTruthy();
    expect(newStep('llm_prompt', [step('s1')], TOOLS)).toMatchObject({ id: 's2', args: { prompt: '' } });
  });

  it('labels steps in plain language', () => {
    expect(stepLabel(step('s1', 'excel_read', { path: 'C:\\data\\Sales.xlsx' }))).toBe('excel read (Sales.xlsx)');
    expect(stepLabel(step('s1', 'human_review'))).toBe('Pause for human review');
    expect(stepLabel({ ...step('s1'), title: 'Monthly totals' })).toBe('Monthly totals');
    expect(stepLabel(step('s1', 'llm_prompt', { prompt: 'Summarise' }))).toBe('Ask the AI: Summarise');
  });

  it('finds bad references before saving', () => {
    expect(refsIn({ a: '{{input.x}} and {{ steps.s1.output }}' })).toEqual([
      { kind: 'input', name: 'x' },
      { kind: 'steps', name: 's1' },
    ]);
    const flow: Flow = {
      id: null,
      name: 'x',
      description: '',
      inputs: [{ name: 'src', type: 'path' }],
      steps: [step('s1', 'list_dir', { path: '{{input.src}}' }), step('s2', 'read', { path: '{{steps.s3.output}}' }), step('s3', 'llm_prompt', { prompt: '' })],
    };
    const p = flowProblems(flow);
    expect(p).toHaveLength(2);
    expect(p[0]).toContain('only earlier steps');
    expect(p[1]).toContain('prompt');
    expect(usesAi(flow)).toBe(true);
    expect(missingInputs(flow.inputs, {})).toEqual(['src']);
    expect(missingInputs([{ name: 'src', type: 'path', default: 'a.txt' }], {})).toEqual([]);
  });
});

describe('flow run events', () => {
  it('tracks plan, statuses, approvals and the result', () => {
    let r = idleRun();
    r = applyFlowEvent(r, 'run.started', { run_id: 'flow_1', dry_run: false });
    r = applyFlowEvent(r, 'plan', { steps: [{ id: 's1', title: 'a', tool: 'x', tier: 1, risk: 'read', args: {}, pause: true, status: 'pending' }] });
    expect(r.status.s1).toBe('pending');
    r = applyFlowEvent(r, 'approval.required', { approval_id: 'fap_1', run_id: 'flow_1', tier: 1, actions: [], flow: true, step_id: 's1' });
    expect(r.approval?.approval_id).toBe('fap_1');
    r = applyFlowEvent(r, 'approval.resolved', { approval_id: 'fap_1', decision: 'approve' });
    expect(r.approval).toBeNull();
    r = applyFlowEvent(r, 'step.updated', { step_id: 's1', status: 'running' });
    r = applyFlowEvent(r, 'tool.progress', { call_id: 'flow_1:s1', message: 'Reading…' });
    expect(r.progress.s1).toBe('Reading…');
    r = applyFlowEvent(r, 'tool.result', { call_id: 'flow_1:s1', ok: true, summary: 'Read 3 rows', outputs: ['C:/o.xlsx'] });
    r = applyFlowEvent(r, 'message.final', { text: 'Flow finished' });
    r = applyFlowEvent(r, 'run.completed', { ok: true, llm_calls: 0 });
    expect(r).toMatchObject({ running: false, ok: true, llmCalls: 0, final: 'Flow finished', outputs: ['C:/o.xlsx'] });
    expect(r.results.s1.summary).toBe('Read 3 rows');
  });
});

describe('polling in the tray', () => {
  it('backs off to at least a minute while hidden', () => {
    expect(pollDelay(5000, false)).toBe(5000);
    expect(pollDelay(5000, true)).toBe(HIDDEN_MIN_MS);
    expect(pollDelay(30_000, true)).toBe(180_000);
  });
});

import { create } from 'zustand';
import { looksLikeRunCommand, requestOptions, useChatOptions } from './chatOptions';
import { useFlows } from './flows';
import { visualSettings } from './visualGuard';
import { useApp } from './app';
import { api, errMsg } from '../api/client';
import type {
  ApprovalPayload,
  ChecklistStep,
  LiveOfficeContext,
  PlanReview,
  PiiDecision,
  PiiItem,
  Preview,
  ThreadMessage,
  ThreadSummary, MemorySuggestion } from '../api/types';
import { useUi } from './ui';

export interface PlanStep {
  id: string;
  title: string;
  status: 'pending' | 'running' | 'done' | 'failed' | 'skipped' | string;
}

export interface OnCopy {
  original: string;
  copy: string;
  banner: string;
}

export const COPY_BANNER = 'Completed on copy — your original file is untouched.';

/** Rebuilds the copy banner for a reloaded chat from the tool's stored summary. */
export function onCopyFromSummary(summary: string): OnCopy | null {
  const m = /worked on a copy \((.+?)\); the original (.+?) is untouched\./.exec(summary);
  return m ? { copy: m[1], original: m[2], banner: COPY_BANNER } : null;
}

/** streamed text is applied to the chat at most once per this many ms (SPEC §41.4) */
export const DELTA_BATCH_MS = 50;

export type ChatItem =
  | { kind: 'user'; id: string; text: string; context?: string[] }
  | { kind: 'assistant'; id: string; text: string; outputs?: string[]; streaming?: boolean }
  | {
      kind: 'tool';
      id: string;
      call_id: string;
      tool: string;
      tier: number;
      summary: string;
      args?: unknown;
      status: 'running' | 'ok' | 'failed' | 'rejected' | 'awaiting';
      progress?: string;
      pct?: number;
      resultSummary?: string;
      preview?: Preview | null;
      op_id?: string | null;
      /** copy-first safety (SPEC §41.3): the edit went to a copy, the original is untouched */
      onCopy?: OnCopy | null;
    }
  | { kind: 'error'; id: string; message: string }
  | { kind: 'notice'; id: string; text: string };

/** The request a ``pii.review`` paused, resent with the user's decision (SPEC §22.1). */
type PendingRequest =
  | { kind: 'chat'; text: string; contextFiles: string[]; live?: LiveOfficeContext | null }
  | {
      kind: 'skill';
      skill: { id: string; name: string };
      inputs: Record<string, string>;
      contextFiles: string[];
      live?: LiveOfficeContext | null;
    };

export interface PiiReview {
  items: PiiItem[];
  total: number;
  request: PendingRequest;
}

/** The chat box options for the next request (SPEC §39). */
export function currentOptions() {
  const s = useApp.getState().settings;
  return requestOptions(useChatOptions.getState(), Boolean(s?.web?.enabled), visualSettings(s).enabled);
}

export function piiNotice(items: PiiItem[]): string {
  const total = items.reduce((n, i) => n + i.count, 0);
  const what = items.map((i) => i.label).join(', ');
  return `Privacy: ${total} sensitive item${total === 1 ? '' : 's'} (${what}) masked before sending to the online model.`;
}

interface ChatState {
  threads: ThreadSummary[];
  threadId: string | null;
  items: ChatItem[];
  plan: PlanStep[];
  planOpen: boolean;
  running: boolean;
  approval: ApprovalPayload | null;
  /** plan → do → check: the task's checklist and phase (SPEC §31.1) */
  checklist: ChecklistStep[];
  checklistPhase: string | null;
  /** whole-task preview waiting for the user (SPEC §31.3) */
  planReview: PlanReview | null;
  piiReview: PiiReview | null;
  abort: AbortController | null;
  /** v2.2: the current chat's project (or the one chosen for the next new chat) and its pending memory suggestions */
  projectId: string | null;
  suggestions: MemorySuggestion[];
  setProject(projectId: string | null): Promise<void>;
  loadSuggestions(): Promise<void>;
  decideSuggestion(id: string, decision: 'accept' | 'dismiss', text?: string): Promise<void>;
  refreshThreads(): Promise<void>;
  newThread(projectId?: string | null): void;
  openThread(id: string): Promise<void>;
  send(text: string, contextFiles: string[], live?: LiveOfficeContext | null, piiDecision?: PiiDecision): Promise<void>;
  runSkill(
    skill: { id: string; name: string },
    inputs: Record<string, string>,
    contextFiles: string[],
    live?: LiveOfficeContext | null,
    piiDecision?: PiiDecision,
  ): Promise<void>;
  decide(
    decision: 'approve' | 'reject',
    comment?: string,
    editedArgs?: Record<string, unknown>,
    fileChoices?: Record<string, 'copy' | 'original'>,
  ): Promise<void>;
  resolvePii(decision: PiiDecision | 'cancel'): Promise<void>;
  decidePlan(decision: 'run' | 'cancel', steps?: { id: string; title: string }[]): Promise<void>;
  stop(): Promise<void>;
  /** ↻ Refresh: re-run the prompt that produced ``path`` on its original thread (SPEC §23.4). */
  refreshOutput(path: string, threadId: string): Promise<void>;
  setPlanOpen(v: boolean): void;
  handleEvent(event: string, data: any): void;
}

const NO_PLAN = { checklist: [] as ChecklistStep[], checklistPhase: null, planReview: null };

let seq = 0;
let lastRequest: PendingRequest | null = null;
const nid = () => `i${Date.now().toString(36)}${(seq++).toString(36)}`;

export function messagesToItems(messages: ThreadMessage[]): ChatItem[] {
  const out: ChatItem[] = [];
  const toolIdx = new Map<string, number>();
  for (const m of messages) {
    if (m.role === 'user') out.push({ kind: 'user', id: nid(), text: m.content });
    else if (m.role === 'assistant') {
      if (m.content?.trim()) out.push({ kind: 'assistant', id: nid(), text: m.content });
      for (const tc of m.tool_calls ?? []) {
        toolIdx.set(tc.id ?? '', out.length);
        out.push({
          kind: 'tool',
          id: nid(),
          call_id: tc.id ?? '',
          tool: tc.name,
          tier: 1,
          summary: tc.name,
          args: tc.args,
          status: 'ok',
        });
      }
    } else if (m.role === 'tool') {
      const idx = toolIdx.get(m.tool_call_id ?? '');
      if (idx !== undefined) {
        const it = out[idx];
        if (it.kind === 'tool') {
          const rejected = /rejected/i.test(m.content ?? '');
          let summary = m.content ?? '';
          let ok = true;
          try {
            const r = JSON.parse(summary); // tool results are stored as {"ok", "summary", ...}
            if (r && typeof r.summary === 'string') {
              summary = r.summary;
              ok = r.ok !== false;
            }
          } catch {
            /* plain text */
          }
          out[idx] = {
            ...it,
            status: rejected ? 'rejected' : ok ? 'ok' : 'failed',
            resultSummary: truncate(summary, 200),
            onCopy: ok ? onCopyFromSummary(summary) : null,
          };
        }
      }
    }
  }
  return out;
}

function truncate(s: string | undefined, n: number): string {
  if (!s) return '';
  return s.length > n ? `${s.slice(0, n)}…` : s;
}

export const useChat = create<ChatState>((set, get) => {
  let deltaBuf = '';
  let deltaTimer: ReturnType<typeof setTimeout> | null = null;
  const flushDelta = () => {
    if (deltaTimer !== null) clearTimeout(deltaTimer);
    deltaTimer = null;
    if (!deltaBuf) return;
    const text = deltaBuf;
    deltaBuf = '';
    const items = get().items;
    const last = items[items.length - 1];
    if (last && last.kind === 'assistant' && last.streaming) {
      set({ items: [...items.slice(0, -1), { ...last, text: last.text + text }] });
    } else {
      set({ items: [...items, { kind: 'assistant', id: nid(), text, streaming: true }] });
    }
  };
  const updateTool = (call_id: string, patch: Partial<Extract<ChatItem, { kind: 'tool' }>>) => {
    set({
      items: get().items.map((it) => (it.kind === 'tool' && it.call_id === call_id ? { ...it, ...patch } : it)),
    });
  };

  const runStream = async (fn: (signal: AbortSignal) => Promise<void>) => {
    const abort = new AbortController();
    set({ running: true, abort });
    try {
      await fn(abort.signal);
    } catch (e) {
      if (!abort.signal.aborted) {
        set({ items: [...get().items, { kind: 'error', id: nid(), message: errMsg(e) }] });
      }
    } finally {
      flushDelta();
      // close any still-streaming assistant bubble
      set({
        running: false,
        abort: null,
        items: get().items.map((it) => (it.kind === 'assistant' && it.streaming ? { ...it, streaming: false } : it)),
      });
      void get().refreshThreads();
      if (get().projectId) void get().loadSuggestions();
    }
  };

  return {
    threads: [],
    threadId: null,
    items: [],
    plan: [],
    planOpen: true,
    running: false,
    approval: null,
    checklist: [],
    checklistPhase: null,
    planReview: null,
    piiReview: null,
    abort: null,
    projectId: null,
    suggestions: [],

    async setProject(projectId) {
      const tid = get().threadId;
      set({ projectId });
      if (tid) {
        await api.patchThread(tid, { project_id: projectId ?? '' });
        void get().refreshThreads();
      }
    },

    async loadSuggestions() {
      const tid = get().threadId;
      if (!tid) return set({ suggestions: [] });
      try {
        set({ suggestions: await api.threadSuggestions(tid) });
      } catch {
        /* ignore */
      }
    },

    async decideSuggestion(id, decision, text) {
      await api.decideSuggestion(id, decision, text);
      set({ suggestions: get().suggestions.filter((s) => s.id !== id) });
    },

    async refreshThreads() {
      try {
        set({ threads: await api.threads() });
      } catch {
        /* ignore */
      }
    },

    newThread(projectId) {
      get().abort?.abort();
      set({
        threadId: null,
        items: [],
        plan: [],
        approval: null,
        piiReview: null,
        running: false,
        projectId: projectId === undefined ? get().projectId : projectId,
        suggestions: [],
        ...NO_PLAN,
      });
    },

    async openThread(id) {
      get().abort?.abort();
      set({ threadId: id, items: [], plan: [], approval: null, suggestions: [], ...NO_PLAN });
      try {
        const t = await api.thread(id);
        set({
          items: messagesToItems(t.messages ?? []),
          approval: t.pending_approval ?? null,
          checklist: t.checklist ?? [],
          planReview: t.pending_plan ?? null,
          projectId: t.project_id ?? null,
          suggestions: t.memory_suggestions ?? [],
        });
      } catch (e) {
        set({ items: [{ kind: 'error', id: nid(), message: errMsg(e) }] });
      }
    },

    async send(text, contextFiles, live, piiDecision?: PiiDecision) {
      if (!text.trim() || get().running) return;
      // typed or dictated "run the <name> flow": replay that saved flow directly, no model (SPEC §42.5)
      if (!piiDecision && !contextFiles.length && looksLikeRunCommand(text)) {
        const hit = await api.matchFlow(text).catch(() => null);
        if (hit?.flow) {
          await useFlows.getState().runSaved(hit.flow.id);
          return;
        }
      }
      lastRequest = { kind: 'chat', text, contextFiles, live };
      let threadId = get().threadId;
      if (!threadId) {
        try {
          const t = await api.createThread(text.slice(0, 60), get().projectId);
          threadId = t.thread_id;
          set({ threadId });
        } catch (e) {
          set({ items: [...get().items, { kind: 'error', id: nid(), message: errMsg(e) }] });
          return;
        }
      }
      set({
        items: [...get().items, { kind: 'user', id: nid(), text, context: contextFiles.length ? contextFiles : undefined }],
        plan: [],
        ...NO_PLAN,
      });
      const tid = threadId;
      await runStream((signal) =>
        api.chatStream(
          {
            thread_id: tid,
            message: text,
            context_files: contextFiles,
            live_office_context: live ?? undefined,
            pii_decision: piiDecision,
            ...currentOptions(),
          },
          get().handleEvent,
          signal,
        ),
      );
    },

    async runSkill(skill, inputs, contextFiles, live, piiDecision?: PiiDecision) {
      if (get().running) return;
      get().abort?.abort();
      lastRequest = { kind: 'skill', skill, inputs, contextFiles, live };
      const keepThread = piiDecision ? get().threadId : null; // resend after a review goes to the same chat
      // a skill run always gets its own thread (titled "▶ name" by the backend)
      set({
        threadId: keepThread,
        approval: null,
        plan: [],
        ...NO_PLAN,
        items: [{ kind: 'user', id: nid(), text: `▶ ${skill.name}`, context: contextFiles.length ? contextFiles : undefined }],
      });
      await runStream((signal) =>
        api.runSkill(
          skill.id,
          {
            inputs,
            context_files: contextFiles,
            live_office_context: live ?? undefined,
            pii_decision: piiDecision,
            ...(keepThread ? { thread_id: keepThread } : {}),
          },
          get().handleEvent,
          signal,
          (tid) => set({ threadId: tid }),
        ),
      );
    },

    async refreshOutput(path, threadId) {
      if (get().running) return;
      await get().openThread(threadId);
      const name = path.split(/[\\/]/).pop() ?? path;
      set({ items: [...get().items, { kind: 'user', id: nid(), text: `↻ Refresh ${name}` }], plan: [], ...NO_PLAN });
      await runStream((signal) =>
        api.refreshOutput(path, get().handleEvent, signal, (tid) => set({ threadId: tid })),
      );
    },

    async decide(decision, comment, editedArgs, fileChoices) {
      const ap = get().approval;
      const tid = get().threadId ?? ap?.thread_id;
      if (!ap || !tid) return;
      set({ approval: null });
      for (const a of ap.actions) {
        updateTool(a.call_id, { status: decision === 'approve' ? 'running' : 'rejected' });
      }
      set({
        items: [
          ...get().items,
          {
            kind: 'notice',
            id: nid(),
            text:
              decision === 'approve'
                ? `Approved: ${ap.actions.map((a) => a.title).join(', ')}`
                : `Rejected: ${ap.actions.map((a) => a.title).join(', ')}${comment ? ` — "${comment}"` : ''}`,
          },
        ],
      });
      await runStream((signal) =>
        api.approve(
          {
            thread_id: tid,
            approval_id: ap.approval_id,
            decision,
            comment: comment || undefined,
            edited_args: editedArgs,
            file_choices: fileChoices,
          },
          get().handleEvent,
          signal,
        ),
      );
    },

    async decidePlan(decision, steps) {
      const rv = get().planReview;
      const tid = get().threadId ?? rv?.thread_id;
      if (!rv || !tid) return;
      set({ planReview: null });
      if (decision === 'run' && steps) {
        // show the edited plan right away; the backend confirms it with the next checklist event
        const byId = new Map(get().checklist.map((s) => [s.id, s]));
        set({ checklist: steps.map((s, i) => ({ ...(byId.get(s.id) ?? { effect: 'read', target: '', note: '' }), id: `s${i + 1}`, title: s.title, status: 'pending' } as ChecklistStep)) });
      }
      set({
        items: [
          ...get().items,
          {
            kind: 'notice',
            id: nid(),
            text: decision === 'run' ? `Plan approved: ${(steps ?? rv.steps).length} step(s)` : 'Plan cancelled — nothing was changed.',
          },
        ],
      });
      await runStream((signal) =>
        api.planDecision({ thread_id: tid, review_id: rv.review_id, decision, steps }, get().handleEvent, signal),
      );
    },

    async resolvePii(decision) {
      const review = get().piiReview;
      if (!review) return;
      set({ piiReview: null });
      const r = review.request;
      // the paused message was never sent: take its bubble back out, then resend (or not)
      const items = [...get().items];
      for (let i = items.length - 1; i >= 0; i--) {
        if (items[i].kind === 'user') {
          items.splice(i, 1);
          break;
        }
      }
      set({ items });
      if (decision === 'cancel') {
        set({
          items: [
            ...get().items,
            { kind: 'notice', id: nid(), text: 'Not sent: the message contained sensitive data. Edit it and try again.' },
          ],
        });
        if (r.kind === 'chat') useUi.getState().setComposerDraft(r.text, r.contextFiles);
        return;
      }
      if (r.kind === 'chat') await get().send(r.text, r.contextFiles, r.live, decision);
      else await get().runSkill(r.skill, r.inputs, r.contextFiles, r.live, decision);
    },

    async stop() {
      const tid = get().threadId;
      if (tid) {
        try {
          await api.cancel(tid);
        } catch {
          /* ignore */
        }
      }
      get().abort?.abort();
    },

    setPlanOpen(v) {
      set({ planOpen: v });
    },

    handleEvent(event, data) {
      if (event === 'message.delta') {
        // Batch streamed tokens (SPEC §41.4): one React update per 50 ms instead of one per token, so slow
        // laptops render a smooth stream instead of stuttering under dozens of re-renders a second.
        deltaBuf += data.text ?? '';
        if (deltaTimer === null) deltaTimer = setTimeout(flushDelta, DELTA_BATCH_MS);
        return;
      }
      flushDelta(); // any other event lands after the text that came before it
      const items = get().items;
      switch (event) {
        case 'run.started':
          break;
        case 'status':
          // e.g. "Waking up local AI model…" after an idle unload (SPEC §27.3)
          set({ items: [...items, { kind: 'notice', id: nid(), text: String(data.message ?? '') }] });
          break;
        case 'plan':
          {
            // merge by id: keep earlier steps (e.g. from before an approval), take latest statuses
            const incoming = (data.steps ?? []) as PlanStep[];
            const merged = get().plan.map((s) => incoming.find((n) => n.id === s.id) ?? s);
            for (const n of incoming) if (!merged.some((s) => s.id === n.id)) merged.push(n);
            set({ plan: merged, planOpen: true });
          }
          break;
        case 'checklist':
          set({ checklist: (data.steps ?? []) as ChecklistStep[], checklistPhase: data.phase ?? null });
          break;
        case 'plan.review':
          set({ planReview: data as PlanReview, checklist: (data.steps ?? []) as ChecklistStep[], checklistPhase: 'plan_review' });
          break;
        case 'step.updated':
          set({ plan: get().plan.map((s) => (s.id === data.step_id ? { ...s, status: data.status } : s)) });
          break;
        case 'tool.call': {
          const existing = items.find((it) => it.kind === 'tool' && it.call_id === data.call_id);
          const closed = items.map((it) => (it.kind === 'assistant' && it.streaming ? { ...it, streaming: false } : it));
          if (existing) {
            set({ items: closed });
            updateTool(data.call_id, { status: 'running' });
          } else {
            set({
              items: [
                ...closed,
                {
                  kind: 'tool',
                  id: nid(),
                  call_id: data.call_id,
                  tool: data.tool,
                  tier: data.tier ?? 1,
                  summary: data.summary ?? data.tool,
                  args: data.args,
                  status: 'running',
                },
              ],
            });
          }
          break;
        }
        case 'tool.progress':
          updateTool(data.call_id, { progress: data.message, pct: data.pct });
          break;
        case 'tool.result': {
          updateTool(data.call_id, {
            status: data.ok ? 'ok' : 'failed',
            resultSummary: data.summary,
            preview: data.preview ?? null,
            op_id: data.op_id ?? null,
            onCopy: data.on_copy ?? null,
            progress: undefined,
          });
          const ui = useUi.getState();
          if (data.preview) ui.setPreview(data.preview, data.summary);
          if (data.op_id) ui.bumpHistory();
          break;
        }
        case 'approval.required': {
          const payload = data as ApprovalPayload;
          set({ approval: payload });
          for (const a of payload.actions ?? []) {
            const has = get().items.some((it) => it.kind === 'tool' && it.call_id === a.call_id);
            if (has) updateTool(a.call_id, { status: 'awaiting' });
            else
              set({
                items: [
                  ...get().items,
                  {
                    kind: 'tool',
                    id: nid(),
                    call_id: a.call_id,
                    tool: a.tool,
                    tier: payload.tier,
                    summary: a.title,
                    args: a.details,
                    status: 'awaiting',
                  },
                ],
              });
          }
          break;
        }
        case 'run.paused':
          break;
        case 'message.final': {
          const last = items[items.length - 1];
          const text = data.text ?? '';
          const outputs: string[] = data.outputs ?? [];
          if (last && last.kind === 'assistant' && last.streaming) {
            set({ items: [...items.slice(0, -1), { ...last, text: text || last.text, outputs, streaming: false }] });
          } else if (text || outputs.length) {
            set({ items: [...items, { kind: 'assistant', id: nid(), text, outputs }] });
          }
          if (outputs.length) useUi.getState().bumpHistory();
          break;
        }
        case 'pii.review':
          if (lastRequest) set({ piiReview: { items: data.items ?? [], total: data.total ?? 0, request: lastRequest } });
          break;
        case 'pii.masked':
          set({ items: [...items, { kind: 'notice', id: nid(), text: piiNotice(data.items ?? []) }] });
          break;
        case 'run.completed':
          set({ plan: get().plan.map((s) => (s.status === 'running' ? { ...s, status: 'done' } : s)) });
          break;
        case 'error':
          set({ items: [...items, { kind: 'error', id: nid(), message: data.message ?? 'Unknown error' }] });
          break;
        default:
          break;
      }
    },
  };
});

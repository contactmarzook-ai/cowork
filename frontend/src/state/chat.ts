import { create } from 'zustand';
import { api, errMsg } from '../api/client';
import type { ApprovalPayload, LiveOfficeContext, Preview, ThreadMessage, ThreadSummary } from '../api/types';
import { useUi } from './ui';

export interface PlanStep {
  id: string;
  title: string;
  status: 'pending' | 'running' | 'done' | 'failed' | 'skipped' | string;
}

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
    }
  | { kind: 'error'; id: string; message: string }
  | { kind: 'notice'; id: string; text: string };

interface ChatState {
  threads: ThreadSummary[];
  threadId: string | null;
  items: ChatItem[];
  plan: PlanStep[];
  planOpen: boolean;
  running: boolean;
  approval: ApprovalPayload | null;
  abort: AbortController | null;
  refreshThreads(): Promise<void>;
  newThread(): void;
  openThread(id: string): Promise<void>;
  send(text: string, contextFiles: string[], live?: LiveOfficeContext | null): Promise<void>;
  runSkill(
    skill: { id: string; name: string },
    inputs: Record<string, string>,
    contextFiles: string[],
    live?: LiveOfficeContext | null,
  ): Promise<void>;
  decide(decision: 'approve' | 'reject', comment?: string, editedArgs?: Record<string, unknown>): Promise<void>;
  stop(): Promise<void>;
  setPlanOpen(v: boolean): void;
  handleEvent(event: string, data: any): void;
}

let seq = 0;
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
          out[idx] = { ...it, status: rejected ? 'rejected' : ok ? 'ok' : 'failed', resultSummary: truncate(summary, 200) };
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
      // close any still-streaming assistant bubble
      set({
        running: false,
        abort: null,
        items: get().items.map((it) => (it.kind === 'assistant' && it.streaming ? { ...it, streaming: false } : it)),
      });
      void get().refreshThreads();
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
    abort: null,

    async refreshThreads() {
      try {
        set({ threads: await api.threads() });
      } catch {
        /* ignore */
      }
    },

    newThread() {
      get().abort?.abort();
      set({ threadId: null, items: [], plan: [], approval: null, running: false });
    },

    async openThread(id) {
      get().abort?.abort();
      set({ threadId: id, items: [], plan: [], approval: null });
      try {
        const t = await api.thread(id);
        set({ items: messagesToItems(t.messages ?? []), approval: t.pending_approval ?? null });
      } catch (e) {
        set({ items: [{ kind: 'error', id: nid(), message: errMsg(e) }] });
      }
    },

    async send(text, contextFiles, live) {
      if (!text.trim() || get().running) return;
      let threadId = get().threadId;
      if (!threadId) {
        try {
          const t = await api.createThread(text.slice(0, 60));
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
      });
      const tid = threadId;
      await runStream((signal) =>
        api.chatStream(
          { thread_id: tid, message: text, context_files: contextFiles, live_office_context: live ?? undefined },
          get().handleEvent,
          signal,
        ),
      );
    },

    async runSkill(skill, inputs, contextFiles, live) {
      if (get().running) return;
      get().abort?.abort();
      // a skill run always gets its own thread (titled "▶ name" by the backend)
      set({
        threadId: null,
        approval: null,
        plan: [],
        items: [{ kind: 'user', id: nid(), text: `▶ ${skill.name}`, context: contextFiles.length ? contextFiles : undefined }],
      });
      await runStream((signal) =>
        api.runSkill(
          skill.id,
          { inputs, context_files: contextFiles, live_office_context: live ?? undefined },
          get().handleEvent,
          signal,
          (tid) => set({ threadId: tid }),
        ),
      );
    },

    async decide(decision, comment, editedArgs) {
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
          { thread_id: tid, approval_id: ap.approval_id, decision, comment: comment || undefined, edited_args: editedArgs },
          get().handleEvent,
          signal,
        ),
      );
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
      const items = get().items;
      switch (event) {
        case 'run.started':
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
        case 'step.updated':
          set({ plan: get().plan.map((s) => (s.id === data.step_id ? { ...s, status: data.status } : s)) });
          break;
        case 'message.delta': {
          const last = items[items.length - 1];
          if (last && last.kind === 'assistant' && last.streaming) {
            set({ items: [...items.slice(0, -1), { ...last, text: last.text + (data.text ?? '') }] });
          } else {
            set({ items: [...items, { kind: 'assistant', id: nid(), text: data.text ?? '', streaming: true }] });
          }
          break;
        }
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

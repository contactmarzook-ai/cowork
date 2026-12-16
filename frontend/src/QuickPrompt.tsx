// v1.3 Live Office Quick-Prompt bar (SPEC §18.4): a frameless always-on-top window opened with Ctrl+Shift+Space.
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { api, errMsg, resolveConnection } from './api/client';
import { clipboardImage, uploadPastedImage } from './api/paste';
import type { ApprovalPayload } from './api/types';
import { StarMark } from './components/common/StarMark';
import { fmtTimer, useMeeting } from './state/meeting';
import { APP_ICON, liveContextFrom, useOfficeActive } from './live/office';
import { DictationButton } from './components/common/DictationButton';
import { mergeDictation } from './state/dictation';
import { requestOptions, useChatOptions } from './state/chatOptions';

interface Step {
  call_id: string;
  summary: string;
  tier: number;
  status: 'running' | 'ok' | 'failed' | 'awaiting' | 'rejected';
  result?: string;
}

export function QuickPrompt() {
  const meeting = useMeeting();
  const [connected, setConnected] = useState(false);
  const [text, setText] = useState('');
  const [threadId, setThreadId] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [steps, setSteps] = useState<Step[]>([]);
  const [answer, setAnswer] = useState('');
  const [approval, setApproval] = useState<ApprovalPayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [shownAt, setShownAt] = useState(0);
  const [images, setImages] = useState<{ path: string; name: string }[]>([]);
  const inputRef = useRef<HTMLInputElement>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const abortRef = useRef<AbortController | null>(null);
  const active = useOfficeActive(connected, 3000);
  const live = liveContextFrom(active);

  useEffect(() => {
    let tries = 0;
    const go = async () => {
      try {
        const c = await resolveConnection();
        await api.health();
        setConnected(true);
        void c;
      } catch {
        if (tries++ < 120) setTimeout(go, 1000);
      }
    };
    void go();
  }, []);

  // focus + refresh each time the bar is shown
  useEffect(() => {
    const off = window.cowork?.quick?.onShown(() => {
      setShownAt(Date.now());
      setTimeout(() => inputRef.current?.focus(), 30);
    });
    inputRef.current?.focus();
    return () => off?.();
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        void window.cowork?.quick?.hide();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  // grow/shrink the window with its content
  useLayoutEffect(() => {
    const el = rootRef.current;
    if (!el || !window.cowork?.quick) return;
    const ro = new ResizeObserver(() => void window.cowork?.quick?.resize(Math.ceil(el.getBoundingClientRect().height) + 2));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const onEvent = (event: string, data: any) => {
    switch (event) {
      case 'tool.call':
        setSteps((s) =>
          s.some((x) => x.call_id === data.call_id)
            ? s.map((x) => (x.call_id === data.call_id ? { ...x, status: 'running' } : x))
            : [...s, { call_id: data.call_id, summary: data.summary ?? data.tool, tier: data.tier ?? 1, status: 'running' }],
        );
        break;
      case 'tool.result':
        setSteps((s) =>
          s.map((x) => (x.call_id === data.call_id ? { ...x, status: data.ok ? 'ok' : 'failed', result: data.summary } : x)),
        );
        break;
      case 'approval.required': {
        const p = data as ApprovalPayload;
        setApproval(p);
        setSteps((s) => {
          const out = [...s];
          for (const a of p.actions ?? []) {
            const i = out.findIndex((x) => x.call_id === a.call_id);
            if (i >= 0) out[i] = { ...out[i], status: 'awaiting', tier: p.tier };
            else out.push({ call_id: a.call_id, summary: a.title, tier: p.tier, status: 'awaiting' });
          }
          return out;
        });
        break;
      }
      case 'message.delta':
        setAnswer((a) => a + (data.text ?? ''));
        break;
      case 'message.final':
        if (data.text) setAnswer(data.text);
        break;
      case 'error':
        setError(data.message ?? 'Something went wrong');
        break;
      default:
        break;
    }
  };

  const run = async (fn: (signal: AbortSignal) => Promise<void>) => {
    const ab = new AbortController();
    abortRef.current = ab;
    setRunning(true);
    try {
      await fn(ab.signal);
    } catch (e) {
      if (!ab.signal.aborted) setError(errMsg(e));
    } finally {
      setRunning(false);
      abortRef.current = null;
    }
  };

  const submit = async () => {
    const t = text.trim();
    if (!t || running || !connected) return;
    setText('');
    setSteps([]);
    setAnswer('');
    setError(null);
    setApproval(null);
    let tid = threadId;
    if (!tid) {
      try {
        tid = (await api.createThread(`⚡ ${t.slice(0, 50)}`)).thread_id;
        setThreadId(tid);
      } catch (e) {
        setError(errMsg(e));
        return;
      }
    }
    const id = tid;
    const files = images.map((i) => i.path);
    setImages([]);
    await run((signal) =>
      api.chatStream({ thread_id: id, message: t, context_files: files, live_office_context: live, source: 'quick_prompt',
        // same 🌐 Web / answer length as the main chat box (SPEC §39); the backend still checks Settings → Connected
        ...requestOptions(useChatOptions.getState(), true) }, onEvent, signal),
    );
  };

  const decide = async (decision: 'approve' | 'reject') => {
    const ap = approval;
    if (!ap || !threadId) return;
    setApproval(null);
    setAnswer('');
    setSteps((s) =>
      s.map((x) => (x.status === 'awaiting' ? { ...x, status: decision === 'approve' ? 'running' : 'rejected' } : x)),
    );
    const id = threadId;
    await run((signal) => api.approve({ thread_id: id, approval_id: ap.approval_id, decision }, onEvent, signal));
  };

  // Ctrl+V a screenshot → saved to clipboard_uploads → attached to the next prompt
  const paste = async (e: React.ClipboardEvent) => {
    const img = clipboardImage(e);
    if (!img) return;
    e.preventDefault();
    try {
      const up = await uploadPastedImage(img);
      setImages((cur) => [...cur, up]);
    } catch (err) {
      setError(errMsg(err));
    }
  };

  const reset = () => {
    abortRef.current?.abort();
    setImages([]);
    setThreadId(null);
    setSteps([]);
    setAnswer('');
    setError(null);
    setApproval(null);
    inputRef.current?.focus();
  };

  const icon = (s: Step['status']) =>
    s === 'ok' ? '✅' : s === 'failed' ? '❌' : s === 'awaiting' ? '⏸️' : s === 'rejected' ? '🚫' : '⏳';

  return (
    <div ref={rootRef} className="overflow-hidden rounded-2xl border border-slate-300 bg-surface shadow-2xl" data-shown={shownAt}>
      <div className="flex items-center gap-2 px-3 pt-2 text-[11px]" style={{ WebkitAppRegion: 'drag' } as any}>
        <span className="inline-flex items-center gap-1 font-semibold text-slate-700">
          <StarMark size={14} />
          Star Desk
        </span>
        {live ? (
          <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 font-medium text-emerald-700" data-testid="live-badge">
            <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
            {APP_ICON[live.app]} Live: {live.label ?? live.title}
          </span>
        ) : (
          <span className="rounded-full bg-slate-100 px-2 py-0.5 text-slate-500">
            {!connected ? 'Connecting…' : active && !active.available ? 'Live Office needs Windows + Office' : 'No Office file open'}
          </span>
        )}
        {meeting.state === 'recording' && (
          <button
            className="inline-flex items-center gap-1 rounded-full bg-red-600 px-2 py-0.5 font-medium text-white"
            style={{ WebkitAppRegion: 'no-drag' } as any}
            onClick={() => void window.cowork?.meeting?.stop(true)}
            title="Stop the recording and make the minutes"
            data-testid="quick-recording"
          >
            <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-white" />
            <span className="tabular-nums">{fmtTimer(meeting.elapsedMs)}</span> · Stop &amp; Summarize
          </button>
        )}
        <span className="ml-auto text-slate-400">Esc to hide</span>
      </div>
      <div className="flex items-center gap-2 px-3 py-2">
        <input
          ref={inputRef}
          className="flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm outline-none focus:border-indigo-500 focus:ring-1 focus:ring-indigo-500"
          placeholder={live ? `Ask about ${live.title}… e.g. "highlight overdue rows"` : 'Ask Star Desk…'}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onPaste={(e) => void paste(e)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault();
              void submit();
            }
          }}
          disabled={!connected}
        />
        <DictationButton
          compact
          disabled={!connected || running}
          onText={(t) => {
            setText((cur) => mergeDictation(cur, t));
            inputRef.current?.focus();
          }}
          onError={(m) => setError(m)}
        />
        {running ? (
          <button className="btn-secondary" onClick={() => threadId && void api.cancel(threadId)}>
            ■
          </button>
        ) : (
          <button className="btn-primary" onClick={() => void submit()} disabled={!text.trim() || !connected}>
            Go
          </button>
        )}
      </div>
      {images.length > 0 && (
        <div className="flex flex-wrap gap-1 px-3 pb-2" aria-label="Pasted images">
          {images.map((i) => (
            <span key={i.path} className="inline-flex items-center gap-1 rounded-full bg-indigo-50 px-2 py-0.5 text-[11px] text-indigo-700" title={i.path}>
              🖼️ {i.name}
              <button aria-label={`Remove ${i.name}`} onClick={() => setImages((cur) => cur.filter((x) => x.path !== i.path))}>
                ×
              </button>
            </span>
          ))}
        </div>
      )}
      {(steps.length > 0 || answer || error || approval) && (
        <div className="max-h-64 space-y-1 overflow-auto border-t border-slate-100 px-3 py-2 text-xs">
          {steps.map((s) => (
            <div key={s.call_id} className="flex items-start gap-1.5" title={s.result}>
              <span>{icon(s.status)}</span>
              <span className="text-slate-700">{s.summary}</span>
              {s.tier >= 2 && (
                <span className={`rounded px-1 text-[10px] ${s.tier === 3 ? 'bg-red-100 text-red-700' : 'bg-amber-100 text-amber-700'}`}>T{s.tier}</span>
              )}
            </div>
          ))}
          {approval && (
            <div className={`rounded-lg border p-2 ${approval.tier === 3 ? 'border-red-300 bg-red-50' : 'border-amber-300 bg-amber-50'}`}>
              <div className="font-semibold text-slate-800">
                {approval.tier === 3 ? '⚠️ Needs your approval' : 'Approve this change?'}: {approval.actions.map((a) => a.title).join(', ')}
              </div>
              {approval.actions.map((a) =>
                typeof (a.details as any)?.note === 'string' ? (
                  <div key={a.call_id} className="mt-0.5 text-slate-600">
                    {(a.details as any).note}
                  </div>
                ) : null,
              )}
              {approval.actions.some((a) => a.file_choice) && (
                <div className="mt-0.5 text-emerald-700">
                  🛡️ Works on a copy ({approval.actions.filter((a) => a.file_choice).map((a) => a.file_choice!.copy_name).join(', ')}) — your
                  original stays untouched. Open the main window to change the original instead.
                </div>
              )}
              <div className="mt-1.5 flex gap-2">
                <button className={approval.tier === 3 ? 'btn-danger !py-1' : 'btn-primary !py-1'} onClick={() => void decide('approve')}>
                  Approve
                </button>
                <button className="btn-secondary !py-1" onClick={() => void decide('reject')}>
                  Reject
                </button>
              </div>
            </div>
          )}
          {answer && <div className="whitespace-pre-wrap pt-1 text-sm text-slate-800">{answer}</div>}
          {error && <div className="text-red-600">{error}</div>}
          <div className="flex items-center gap-3 pt-1 text-[11px]">
            <button className="text-indigo-600 hover:underline" onClick={() => void window.cowork?.quick?.expand(threadId)}>
              Expand in Full App ↗
            </button>
            <button className="text-slate-500 hover:underline" onClick={reset}>
              New request
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

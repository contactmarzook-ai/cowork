import { useEffect, useRef, useState } from 'react';
import { api, errMsg, native } from '../../api/client';
import { useApp } from '../../state/app';
import { useChat, type ChatItem, type PlanStep } from '../../state/chat';
import { useUi } from '../../state/ui';
import { Spinner } from '../common/Spinner';
import { basename, fileIcon, TIER_CLASS, TIER_LABEL } from '../common/util';
import { ChatOptionsBar } from './ChatOptionsBar';
import { VisualBanner } from '../common/VisualBanner';
import { useChatOptions } from '../../state/chatOptions';
import { visualSettings } from '../../state/visualGuard';
import { ApprovalModal } from './ApprovalModal';
import { PiiReviewModal } from './PiiReviewModal';
import { PlanReviewModal } from './PlanReviewModal';
import { checklistProgress, effectLabel } from '../../state/plan';
import type { ChecklistStep } from '../../api/types';
import { Markdown } from '../common/Markdown';
import { APP_ICON, liveContextFrom, useOfficeActive } from '../../live/office';
import { useFlows } from '../../state/flows';
import { matchSkills, useSkills } from '../../state/skills';
import { clipboardImage, uploadPastedImage } from '../../api/paste';
import { splitStepArgs } from '../../state/code';
import { firstPlaceholder, GALLERY } from '../../state/gallery';
import { DictationButton } from '../common/DictationButton';
import { mergeDictation } from '../../state/dictation';
import { FirstRunCard, MemorySuggestions, ProjectBar } from './ProjectBits';


/** Plan → do → check (SPEC §31.1): the task's checklist, each step checked when it finishes. */
function ChecklistPanel({ steps, phase }: { steps: ChecklistStep[]; phase: string | null }) {
  const open = useChat((s) => s.planOpen);
  const setOpen = useChat((s) => s.setPlanOpen);
  const { done, total, failed } = checklistProgress(steps);
  const icon = (s: string) =>
    s === 'done' ? '✅' : s === 'running' || s === 'retrying' ? <Spinner className="h-3.5 w-3.5" /> : s === 'failed' ? '❌' : s === 'skipped' ? '⏭️' : '⚪';
  const label =
    phase === 'plan_review' ? 'waiting for your review' : failed ? 'stopped — needs you' : done === total ? 'all checked' : `${done}/${total} checked`;
  return (
    <div className="card mx-auto mb-3 w-full max-w-3xl" aria-label="Task plan">
      <button className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm" onClick={() => setOpen(!open)}>
        <span className="font-semibold text-slate-700">Plan</span>
        <span className={`text-xs ${failed ? 'text-red-600' : 'text-slate-400'}`}>{label}</span>
        <span className="ml-auto text-slate-400">{open ? '▾' : '▸'}</span>
      </button>
      {open && (
        <ol className="space-y-1.5 border-t border-slate-100 px-3 py-2">
          {steps.map((s, i) => (
            <li key={s.id} className="flex items-start gap-2 text-sm">
              <span className="mt-0.5 flex w-4 justify-center text-xs">{icon(s.status)}</span>
              <span className="mt-px text-xs text-slate-400">{i + 1}.</span>
              <div className="min-w-0 flex-1">
                <div className={s.status === 'done' || s.status === 'skipped' ? 'text-slate-500' : 'text-slate-800'}>
                  {s.title}
                  {s.effect !== 'read' && <span className="ml-1.5 rounded bg-slate-100 px-1 py-px text-[10px] text-slate-500">{effectLabel(s.effect)}</span>}
                </div>
                {s.note && (
                  <div className={`text-[11px] ${s.status === 'failed' ? 'text-red-600' : s.status === 'retrying' ? 'text-amber-700' : 'text-slate-400'}`}>
                    {s.status === 'retrying' ? `Retrying — ${s.note}` : s.note}
                  </div>
                )}
              </div>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

function PlanPanel({ plan }: { plan: PlanStep[] }) {
  const open = useChat((s) => s.planOpen);
  const setOpen = useChat((s) => s.setPlanOpen);
  const checklist = useChat((s) => s.checklist);
  const phase = useChat((s) => s.checklistPhase);
  if (checklist.length) return <ChecklistPanel steps={checklist} phase={phase} />;
  if (!plan.length) return null;
  const done = plan.filter((p) => p.status === 'done').length;
  const icon = (s: string) =>
    s === 'done' ? '✅' : s === 'running' ? <Spinner className="h-3.5 w-3.5" /> : s === 'failed' ? '❌' : s === 'skipped' ? '⏭️' : '⚪';
  return (
    <div className="card mx-auto mb-3 w-full max-w-3xl">
      <button className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm" onClick={() => setOpen(!open)}>
        <span className="font-semibold text-slate-700">Plan</span>
        <span className="text-xs text-slate-400">
          {done}/{plan.length} steps
        </span>
        <span className="ml-auto text-slate-400">{open ? '▾' : '▸'}</span>
      </button>
      {open && (
        <ol className="space-y-1 border-t border-slate-100 px-3 py-2">
          {plan.map((s, i) => (
            <li key={s.id} className="flex items-center gap-2 text-sm">
              <span className="flex w-4 justify-center text-xs">{icon(s.status)}</span>
              <span className="text-xs text-slate-400">{i + 1}.</span>
              <span className={s.status === 'done' ? 'text-slate-500' : 'text-slate-800'}>{s.title}</span>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

function OutputChip({ path }: { path: string }) {
  const setPreview = useUi((s) => s.setPreview);
  const setLoading = useUi((s) => s.setPreviewLoading);
  const toast = useUi((s) => s.toast);
  const open = async () => {
    setLoading(true);
    try {
      setPreview(await api.preview(path), basename(path));
    } catch (e) {
      setLoading(false);
      toast('error', errMsg(e));
    }
  };
  return (
    <button
      className="inline-flex max-w-xs items-center gap-1 rounded-full border border-indigo-200 bg-indigo-50 px-2.5 py-0.5 text-xs text-indigo-700 hover:bg-indigo-100"
      title={`${path}\nClick to preview · double-click to open`}
      onClick={open}
      onDoubleClick={() => native.openPath(path)}
    >
      <span>{fileIcon(path)}</span>
      <span className="truncate">{basename(path)}</span>
    </button>
  );
}

function ToolBadge({ it }: { it: Extract<ChatItem, { kind: 'tool' }> }) {
  const [open, setOpen] = useState(false);
  const setPreview = useUi((s) => s.setPreview);
  const statusIcon =
    it.status === 'running' ? (
      <Spinner className="h-3.5 w-3.5" />
    ) : it.status === 'ok' ? (
      <span className="text-emerald-600">✓</span>
    ) : it.status === 'failed' ? (
      <span className="text-red-600">✗</span>
    ) : it.status === 'rejected' ? (
      <span className="text-slate-400">⊘</span>
    ) : (
      <span className="text-amber-600">⏸</span>
    );
  return (
    <div className="mx-auto w-full max-w-3xl">
      <div className="rounded-md border border-slate-200 bg-surface text-xs">
        <button className="flex w-full items-center gap-2 px-2.5 py-1.5 text-left" onClick={() => setOpen(!open)}>
          <span className="flex w-4 justify-center">{statusIcon}</span>
          <span className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${TIER_CLASS[it.tier] ?? TIER_CLASS[1]}`}>
            {TIER_LABEL[it.tier] ?? `T${it.tier}`}
          </span>
          <span className="min-w-0 flex-1 truncate text-slate-700">
            {it.status === 'awaiting' ? 'Waiting for your approval — ' : ''}
            {it.resultSummary && it.status !== 'running' ? it.resultSummary : it.summary}
          </span>
          {it.progress && it.status === 'running' && <span className="shrink-0 text-slate-400">{it.progress}</span>}
          {it.preview && (
            <span
              role="button"
              className="shrink-0 text-indigo-600 hover:underline"
              onClick={(e) => {
                e.stopPropagation();
                setPreview(it.preview!, it.resultSummary ?? it.summary);
              }}
            >
              Preview
            </span>
          )}
          <span className="shrink-0 text-slate-300">{open ? '▾' : '▸'}</span>
        </button>
        {it.onCopy && it.status === 'ok' && (
          <div role="status" data-testid="copy-banner" className="mx-2.5 mb-1.5 flex items-center gap-2 rounded-md border border-emerald-300 bg-emerald-50 px-2 py-1.5 text-emerald-800">
            <span aria-hidden>🛡️</span>
            <span className="font-semibold">{it.onCopy.banner}</span>
            <span className="min-w-0 truncate text-emerald-700">Saved as {basename(it.onCopy.copy)}</span>
          </div>
        )}
        {it.status === 'running' && typeof it.pct === 'number' && (
          <div className="mx-2.5 mb-1.5 h-1 overflow-hidden rounded bg-slate-100">
            <div className="h-full bg-indigo-500 transition-all" style={{ width: `${Math.min(100, Math.max(0, it.pct <= 1 ? it.pct * 100 : it.pct))}%` }} />
          </div>
        )}
        {open && (
          <div className="border-t border-slate-100 px-2.5 py-2 font-mono text-[11px] text-slate-600">
            <div className="mb-1 text-slate-400">{it.tool}</div>
            {(() => {
              const { code, rest } = splitStepArgs(it.tool, it.args as Record<string, unknown> | undefined);
              return (
                <>
                  {code !== null && (
                    <pre aria-label="Python code" className="mb-1.5 max-h-72 overflow-auto rounded bg-slate-50 p-2 text-slate-800">
                      {code}
                    </pre>
                  )}
                  {(code === null || Object.keys(rest).length > 0) && (
                    <pre className="whitespace-pre-wrap break-all">{JSON.stringify(rest, null, 2)}</pre>
                  )}
                </>
              );
            })()}
          </div>
        )}
      </div>
    </div>
  );
}

function Message({ it }: { it: ChatItem }) {
  switch (it.kind) {
    case 'user':
      return (
        <div className="mx-auto flex w-full max-w-3xl justify-end">
          <div className="max-w-[80%] rounded-3xl bg-slate-100 px-4 py-2.5 text-[15px] leading-relaxed text-slate-800">
            <div className="whitespace-pre-wrap">{it.text}</div>
            {it.context && (
              <div className="mt-1.5 flex flex-wrap gap-1">
                {it.context.map((c) => (
                  <span key={c} className="rounded-md bg-surface/80 px-1.5 py-0.5 text-[11px] text-slate-600" title={c}>
                    {fileIcon(c)} {basename(c)}
                  </span>
                ))}
              </div>
            )}
          </div>
        </div>
      );
    case 'assistant':
      return (
        <div className="mx-auto w-full max-w-3xl">
          <div className="max-w-[92%] text-[15px] leading-7 text-slate-800">
            {it.streaming ? <span className="whitespace-pre-wrap">{it.text}</span> : <Markdown text={it.text} />}
            {it.streaming && <span className="ml-0.5 inline-block h-4 w-1.5 animate-pulse bg-indigo-400 align-middle" />}
          </div>
          {it.outputs && it.outputs.length > 0 && (
            <div className="mt-2 flex flex-wrap gap-1.5">
              {it.outputs.map((p) => (
                <OutputChip key={p} path={p} />
              ))}
            </div>
          )}
        </div>
      );
    case 'tool':
      return <ToolBadge it={it} />;
    case 'error':
      return (
        <div className="mx-auto w-full max-w-3xl rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
          {it.message}
        </div>
      );
    case 'notice':
      return <div className="mx-auto w-full max-w-3xl text-center text-xs text-slate-400">{it.text}</div>;
  }
}

/** "Save as skill" — offered once a run finished with at least one successful step. */
function SaveAsSkill() {
  const items = useChat((s) => s.items);
  const running = useChat((s) => s.running);
  const threadId = useChat((s) => s.threadId);
  const openEditor = useSkills((s) => s.openEditor);
  const toast = useUi((s) => s.toast);
  const [busy, setBusy] = useState(false);
  const last = items[items.length - 1];
  if (running || !threadId || !last || last.kind !== 'assistant') return null;
  if (!items.some((it) => it.kind === 'tool' && it.status === 'ok')) return null;
  const save = async () => {
    setBusy(true);
    try {
      const d = await api.skillFromThread(threadId);
      openEditor({ id: null, suggestedId: d.id, text: d.text, builtin: false });
    } catch (e) {
      toast('error', errMsg(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="mx-auto flex w-full max-w-3xl">
      <button className="btn-ghost !px-2 !py-0.5 text-xs text-slate-500" onClick={save} disabled={busy} title="Turn the steps of this chat into a reusable playbook">
        💾 Save as skill
      </button>
      <button
        className="btn-ghost !px-2 !py-0.5 text-xs text-slate-500"
        onClick={() => void useFlows.getState().fromThread(threadId)}
        disabled={busy}
        title="Save the exact actions of this chat as a flow that replays without the AI"
      >
        ⛓️ Save as flow
      </button>
    </div>
  );
}

export function ChatView() {
  const items = useChat((s) => s.items);
  const plan = useChat((s) => s.plan);
  const checklist = useChat((s) => s.checklist);
  const running = useChat((s) => s.running);
  const send = useChat((s) => s.send);
  const stop = useChat((s) => s.stop);
  const contextFiles = useUi((s) => s.contextFiles);
  const removeContext = useUi((s) => s.removeContext);
  const clearContext = useUi((s) => s.clearContext);
  const addContext = useUi((s) => s.addContext);
  const health = useApp((s) => s.health);
  const liveOn = useUi((s) => s.liveOffice);
  const setLiveOn = useUi((s) => s.setLiveOffice);
  const officeActive = useOfficeActive(liveOn);
  const live = liveOn ? liveContextFrom(officeActive) : null;
  const [text, setText] = useState('');
  const skills = useSkills((s) => s.skills);
  const openRun = useSkills((s) => s.openRun);
  const visualAllowed = useApp((s) => visualSettings(s.settings).enabled);
  const visualOn = useChatOptions((s) => s.visual) && visualAllowed;
  const suggested = running ? [] : matchSkills(text, skills);
  const scrollRef = useRef<HTMLDivElement>(null);
  const taRef = useRef<HTMLTextAreaElement>(null);

  const draft = useUi((s) => s.composerDraft);
  const setDraft = useUi((s) => s.setComposerDraft);
  useEffect(() => {
    if (!draft) return;
    setText(draft.text);
    if (draft.files.length) addContext(draft.files);
    setDraft(null);
    taRef.current?.focus();
  }, [draft, setDraft, addContext]);

  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [items, plan, checklist]);

  const submit = () => {
    const t = text.trim();
    if (!t || running) return;
    setText('');
    void send(t, contextFiles, live);
    clearContext();
  };

  // Prompt Gallery: put the text in the box and select the first [placeholder] so typing replaces it
  const pickPrompt = (prompt: string) => {
    setText(prompt);
    requestAnimationFrame(() => {
      const ta = taRef.current;
      if (!ta) return;
      ta.focus();
      const ph = firstPlaceholder(prompt);
      if (ph) ta.setSelectionRange(ph[0], ph[1]);
      else ta.setSelectionRange(prompt.length, prompt.length);
    });
  };

  const attach = async () => addContext(await native.pickFiles());

  // Ctrl+V a screenshot → saved under the app's clipboard_uploads folder → context chip (OCR-able)
  const toast = useUi((s) => s.toast);
  const paste = async (e: React.ClipboardEvent) => {
    const img = clipboardImage(e);
    if (!img) return;
    e.preventDefault();
    try {
      const up = await uploadPastedImage(img);
      addContext([up.path]);
      toast('info', `Pasted image added as context (${up.name})`);
    } catch (err) {
      toast('error', errMsg(err));
    }
  };

  const llmReady = health && ['ready', 'mock'].includes(health.llm.state);

  return (
    <div className="flex h-full min-w-0 flex-col">
      <div ref={scrollRef} className="flex-1 space-y-3 overflow-auto px-6 py-5">
        {items.length === 0 ? (
          <div className="mx-auto mt-8 max-w-3xl text-center">
            <div className="text-3xl">🤝</div>
            <h1 className="mt-2 text-xl font-semibold text-slate-800">What should we get done?</h1>
            <p className="mt-1 text-sm text-slate-500">
              I work on your approved folders, Excel files, PDFs and Outlook — all on this PC. Anything risky waits for your
              approval, and every edit can be undone.
            </p>
            <FirstRunCard onPick={(p) => void send(p, contextFiles, live)} />
            <div className="mt-6 space-y-4 text-left" aria-label="Prompt gallery">
              {GALLERY.map((cat) => (
                <div key={cat.name}>
                  <div className="mb-1.5 text-xs font-medium text-slate-500">{cat.name}</div>
                  <div className="grid gap-2 sm:grid-cols-3">
                    {cat.cards.map((card) => (
                      <button
                        key={card.title}
                        className="card px-3 py-2 text-left shadow-sm transition hover:border-indigo-300 hover:bg-indigo-50/40"
                        title={card.prompt}
                        onClick={() => pickPrompt(card.prompt)}
                      >
                        <div className="text-sm font-medium text-slate-700">
                          <span className="mr-1">{card.icon}</span>
                          {card.title}
                        </div>
                        <div className="mt-0.5 line-clamp-2 text-[11px] leading-4 text-slate-500">{card.prompt}</div>
                      </button>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          </div>
        ) : (
          <>
            {items.map((it) => (
              <Message key={it.id} it={it} />
            ))}
            <SaveAsSkill />
            <MemorySuggestions />
          </>
        )}
        <PlanPanel plan={plan} />
      </div>

      <div className="px-6 pb-4 pt-2">
        <div className="mx-auto max-w-3xl">
          <ProjectBar />
          {contextFiles.length > 0 && (
            <div className="mb-2 flex flex-wrap gap-1.5">
              {contextFiles.map((p) => (
                <span
                  key={p}
                  className="inline-flex max-w-xs items-center gap-1 rounded-full bg-slate-100 py-0.5 pl-2 pr-1 text-xs text-slate-700"
                  title={p}
                >
                  {fileIcon(p)} <span className="truncate">{basename(p)}</span>
                  <button className="rounded-full px-1 text-slate-400 hover:bg-slate-200 hover:text-slate-700" onClick={() => removeContext(p)} aria-label={`Remove ${basename(p)}`}>
                    ×
                  </button>
                </span>
              ))}
            </div>
          )}
          {visualOn && <VisualBanner className="mb-2" />}
          {suggested.length > 0 && (
            <div className="mb-2 flex flex-wrap items-center gap-1.5 text-xs text-slate-500">
              <span>Suggested skill:</span>
              {suggested.map((sk) => (
                <button
                  key={sk.id}
                  className="inline-flex items-center gap-1 rounded-full border border-indigo-200 bg-indigo-50 px-2.5 py-0.5 text-indigo-700 hover:bg-indigo-100"
                  onClick={() => {
                    openRun(sk);
                    setText('');
                  }}
                  title={sk.description}
                >
                  ▶ {sk.name}
                </button>
              ))}
            </div>
          )}
          <div className="flex items-end gap-2 rounded-3xl border border-slate-200 bg-surface px-3 py-2 shadow-[0_1px_6px_rgba(0,0,0,0.05)] transition-colors focus-within:border-slate-300 focus-within:shadow-[0_2px_12px_rgba(0,0,0,0.07)]">
            <button className="btn-ghost !px-2" title="Attach files as context" onClick={attach}>
              📎
            </button>
            <textarea
              ref={taRef}
              rows={Math.min(8, Math.max(1, text.split('\n').length))}
              className="max-h-48 flex-1 resize-none border-0 bg-transparent py-1.5 text-[15px] outline-none placeholder:text-slate-400"
              placeholder={llmReady === false ? 'Set up a model in Settings to start…' : 'Ask me to work on your files, Excel, Word, PowerPoint, PDFs or Outlook…'}
              value={text}
              onChange={(e) => setText(e.target.value)}
              onPaste={(e) => void paste(e)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault();
                  submit();
                }
              }}
            />
            <DictationButton
              disabled={running}
              onText={(t) => {
                setText((cur) => mergeDictation(cur, t));
                taRef.current?.focus();
              }}
              onError={(m) => toast('error', m)}
            />
            {running ? (
              <button className="btn-secondary !rounded-full" onClick={() => void stop()}>
                ■ Stop
              </button>
            ) : (
              <button className="btn-primary !rounded-full !px-4" onClick={submit} disabled={!text.trim()}>
                Send
              </button>
            )}
          </div>
          <div className="mt-1.5 flex items-center gap-2 px-2 text-[11px] text-slate-400">
            <span className="hidden truncate 2xl:inline">Enter to send · Shift+Enter for a new line · hold 🎙 to talk</span>
            <ChatOptionsBar />
            <button
              className={`ml-auto inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 ${
                liveOn ? 'border-emerald-300 bg-emerald-50 text-emerald-700' : 'border-slate-200 text-slate-500 hover:bg-slate-50'
              }`}
              title="Live Office: work on the Excel / PowerPoint / Word / Outlook window that is open right now"
              onClick={() => setLiveOn(!liveOn)}
              aria-pressed={liveOn}
            >
              <span className={`h-1.5 w-1.5 rounded-full ${liveOn && live ? 'bg-emerald-500' : 'bg-slate-300'}`} />
              {liveOn
                ? live
                  ? `${APP_ICON[live.app] ?? ''} Live: ${live.label ?? live.title}`
                  : officeActive && !officeActive.available
                    ? 'Live Office: needs Windows + Office'
                    : 'Live Office: nothing open'
                : 'Live Office off'}
            </button>
          </div>
        </div>
      </div>
      <ApprovalModal />
      <PiiReviewModal />
      <PlanReviewModal />
    </div>
  );
}

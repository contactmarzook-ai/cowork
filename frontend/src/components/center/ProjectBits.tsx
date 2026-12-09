import { useEffect, useState } from 'react';
import { api, errMsg } from '../../api/client';
import type { FirstRunState, MemorySuggestion } from '../../api/types';
import { useApp } from '../../state/app';
import { useChat } from '../../state/chat';
import { draftFrom, useProjects } from '../../state/projects';
import { useUi } from '../../state/ui';

/** Which project this chat belongs to (SPEC §33.1); changing it moves the chat. */
export function ProjectBar() {
  const projects = useProjects((s) => s.list);
  const projectId = useChat((s) => s.projectId);
  const setProject = useChat((s) => s.setProject);
  const openEditor = useProjects((s) => s.openEditor);
  const toast = useUi((s) => s.toast);
  if (projects.length === 0) return null;
  const current = projects.find((p) => p.id === projectId) ?? null;
  return (
    <div className="mx-auto mb-1 flex max-w-3xl items-center gap-2 text-xs text-slate-500">
      <span aria-hidden>🗂️</span>
      <select
        className="rounded-full border border-slate-200 bg-surface px-2 py-0.5 text-xs text-slate-700"
        aria-label="Project"
        value={projectId ?? ''}
        onChange={(e) => void setProject(e.target.value || null).catch((err) => toast('error', errMsg(err)))}
      >
        <option value="">No project</option>
        {projects.map((p) => (
          <option key={p.id} value={p.id}>
            {p.name}
          </option>
        ))}
      </select>
      {current && (
        <>
          <span className="truncate">
            {[current.instructions && 'instructions', current.files.length && `${current.files.length} reference file${current.files.length === 1 ? '' : 's'}`, current.memory && 'memory']
              .filter(Boolean)
              .join(' · ') || 'empty project'}
          </span>
          <button className="text-indigo-600 hover:underline" onClick={() => openEditor(draftFrom(current))}>
            Edit
          </button>
        </>
      )}
    </div>
  );
}

/** "Remember this?" cards: the assistant's memory suggestions wait for the user (SPEC §33.1). */
export function MemorySuggestions() {
  const suggestions = useChat((s) => s.suggestions);
  const decide = useChat((s) => s.decideSuggestion);
  const projectId = useChat((s) => s.projectId);
  const projects = useProjects((s) => s.list);
  const refresh = useProjects((s) => s.refresh);
  const toast = useUi((s) => s.toast);
  const [editing, setEditing] = useState<Record<string, string>>({});
  if (suggestions.length === 0) return null;
  const name = projects.find((p) => p.id === projectId)?.name ?? 'this project';
  const act = async (s: MemorySuggestion, decision: 'accept' | 'dismiss') => {
    try {
      await decide(s.id, decision, editing[s.id]);
      toast(decision === 'accept' ? 'success' : 'info', decision === 'accept' ? `Saved to ${name}'s memory` : 'Dismissed');
      void refresh();
    } catch (e) {
      toast('error', errMsg(e));
    }
  };
  return (
    <div className="mx-auto max-w-3xl space-y-2" aria-label="Memory suggestions">
      {suggestions.map((s) => (
        <div key={s.id} className="flex flex-wrap items-center gap-2 rounded-2xl border border-amber-200 bg-amber-50/60 px-3 py-2 text-sm">
          <span aria-hidden>💡</span>
          <span className="text-xs text-amber-800">Remember in {name}?</span>
          {s.id in editing ? (
            <input
              className="input min-w-0 flex-1 !py-0.5 text-sm"
              aria-label="Memory text"
              value={editing[s.id]}
              autoFocus
              onChange={(e) => setEditing({ ...editing, [s.id]: e.target.value })}
            />
          ) : (
            <span className="min-w-0 flex-1 text-slate-800">{s.text}</span>
          )}
          <button className="btn-primary !rounded-full !py-0.5 text-xs" onClick={() => void act(s, 'accept')}>
            Save
          </button>
          {!(s.id in editing) && (
            <button className="btn-ghost !py-0.5 text-xs" onClick={() => setEditing({ ...editing, [s.id]: s.text })}>
              Edit
            </button>
          )}
          <button className="btn-ghost !py-0.5 text-xs text-slate-500" onClick={() => void act(s, 'dismiss')}>
            Dismiss
          </button>
        </div>
      ))}
    </div>
  );
}

/** First-run (SPEC §33.3): a sample workspace and a guided first task with a visible result in ~1 minute. */
export function FirstRunCard({ onPick }: { onPick: (prompt: string) => void }) {
  const [st, setSt] = useState<FirstRunState | null>(null);
  const [busy, setBusy] = useState(false);
  const refreshWorkspaces = useApp((s) => s.refreshWorkspaces);
  const toast = useUi((s) => s.toast);
  const load = () =>
    api
      .firstRun()
      .then(setSt)
      .catch(() => setSt(null));
  useEffect(() => {
    void load();
  }, []);
  if (!st || st.dismissed || st.has_chats) return null;
  const dismiss = () => {
    void api.dismissFirstRun();
    setSt({ ...st, dismissed: true });
  };
  if (!st.sample_path) {
    return (
      <div className="mx-auto mt-6 max-w-3xl rounded-2xl border border-indigo-200 bg-indigo-50/50 px-4 py-3 text-left" aria-label="Try a sample">
        <div className="flex items-center gap-2">
          <span className="text-lg" aria-hidden>
            ✨
          </span>
          <div className="flex-1">
            <div className="text-sm font-medium text-slate-800">New here? Try it on sample files first</div>
            <div className="text-xs text-slate-500">A small folder with a messy spreadsheet, meeting notes and a contract — see a real result in about a minute.</div>
          </div>
          <button
            className="btn-primary !rounded-full text-xs"
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              try {
                await api.sampleWorkspace();
                await refreshWorkspaces();
                await load();
              } catch (e) {
                toast('error', errMsg(e));
              } finally {
                setBusy(false);
              }
            }}
          >
            {busy ? 'Creating…' : 'Add sample folder'}
          </button>
          <button className="btn-ghost text-xs text-slate-400" onClick={dismiss} aria-label="Hide">
            ×
          </button>
        </div>
      </div>
    );
  }
  return (
    <div className="mx-auto mt-6 max-w-3xl rounded-2xl border border-indigo-200 bg-indigo-50/50 px-4 py-3 text-left" aria-label="Your first task">
      <div className="flex items-center gap-2">
        <div className="text-sm font-medium text-slate-800">Your first task — about a minute</div>
        <button className="btn-ghost ml-auto text-xs text-slate-400" onClick={dismiss} aria-label="Hide">
          ×
        </button>
      </div>
      <ol className="mt-1 flex flex-wrap gap-x-4 text-xs text-slate-500">
        <li>1. Pick a task below</li>
        <li>2. Approve if asked</li>
        <li>3. Open the result in Deliverables →</li>
      </ol>
      <div className="mt-2 grid gap-2 sm:grid-cols-3">
        {st.first_tasks.map((t, i) => (
          <button
            key={t.id}
            className={`card px-3 py-2 text-left shadow-sm transition hover:border-indigo-300 ${i === 0 ? 'ring-1 ring-indigo-300' : ''}`}
            onClick={() => onPick(t.prompt)}
            title={t.prompt}
          >
            <div className="text-sm font-medium text-slate-700">{t.title}</div>
            <div className="mt-0.5 text-[11px] leading-4 text-slate-500">You get: {t.expect}</div>
          </button>
        ))}
      </div>
      <div className="mt-1.5 truncate text-[11px] text-slate-400" title={st.sample_path}>
        Sample folder: {st.sample_path}
      </div>
    </div>
  );
}

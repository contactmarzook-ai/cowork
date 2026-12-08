import { useEffect, useState } from 'react';
import type { Skill } from '../../api/types';
import { api, errMsg } from '../../api/client';
import { liveContextFrom, useOfficeActive } from '../../live/office';
import { useChat } from '../../state/chat';
import { initialInputs, useSkills } from '../../state/skills';
import { useUi } from '../../state/ui';

export function Shell({
  title,
  onClose,
  children,
  wide,
  xwide,
}: {
  title: string;
  onClose: () => void;
  children: React.ReactNode;
  wide?: boolean;
  xwide?: boolean;
}) {
  return (
    <div
      className="fixed inset-0 z-40 flex items-center justify-center bg-black/50 p-6"
      role="dialog"
      aria-modal="true"
      aria-label={title}
      onKeyDown={(e) => e.key === 'Escape' && onClose()}
      onMouseDown={(e) => e.target === e.currentTarget && onClose()}
    >
      <div className={`flex max-h-[90vh] w-full flex-col overflow-hidden rounded-xl bg-surface shadow-2xl ${xwide ? 'max-w-6xl' : wide ? 'max-w-3xl' : 'max-w-lg'}`}>
        <div className="flex items-center gap-2 border-b border-slate-100 px-5 py-3">
          <div className="text-base font-semibold text-slate-800">{title}</div>
          <button className="ml-auto rounded px-2 text-lg text-slate-400 hover:bg-slate-100" onClick={onClose} aria-label="Close">
            ×
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}

/** Fill in a skill's inputs and run it on a new chat thread. */
export function SkillRunModal() {
  const skill = useSkills((s) => s.running);
  // keyed by skill: the form starts with the defaults on its very first render
  return skill ? <SkillRunForm key={skill.id} skill={skill} /> : null;
}

function SkillRunForm({ skill }: { skill: Skill }) {
  const close = useSkills((s) => s.closeRun);
  const runSkill = useChat((s) => s.runSkill);
  const busy = useChat((s) => s.running);
  const contextFiles = useUi((s) => s.contextFiles);
  const clearContext = useUi((s) => s.clearContext);
  const liveOn = useUi((s) => s.liveOffice);
  const officeActive = useOfficeActive(liveOn);
  const [values, setValues] = useState<Record<string, string>>(() => initialInputs(skill));

  const missing = skill.inputs.filter((i) => !(values[i.name] ?? '').trim()).map((i) => i.prompt);
  const run = () => {
    if (missing.length || busy) return;
    close();
    void runSkill(skill, values, contextFiles, liveOn ? liveContextFrom(officeActive) : null);
    clearContext();
  };

  return (
    <Shell title={`▶ ${skill.name}`} onClose={close}>
      <form
        className="space-y-3 overflow-auto px-5 py-4"
        onSubmit={(e) => {
          e.preventDefault();
          run();
        }}
      >
        {skill.description && <p className="text-sm text-slate-600">{skill.description}</p>}
        {skill.inputs.map((i, n) => (
          <label key={i.name} className="block text-sm">
            <span className="mb-1 block font-medium text-slate-700">{i.prompt}</span>
            <input
              className="input"
              autoFocus={n === 0}
              value={values[i.name] ?? ''}
              placeholder={i.default ?? ''}
              onChange={(e) => {
                const v = e.target.value;
                setValues((cur) => ({ ...cur, [i.name]: v }));
              }}
            />
          </label>
        ))}
        <div>
          <div className="mb-1 text-xs font-semibold uppercase tracking-wide text-slate-400">Steps</div>
          <ol className="list-decimal space-y-0.5 pl-5 text-[13px] text-slate-600">
            {skill.steps.map((s, i) => (
              <li key={i}>{s.replace(/\{\{\s*(\w+)\s*\}\}/g, (_, k: string) => values[k] || `{{${k}}}`)}</li>
            ))}
          </ol>
        </div>
        {contextFiles.length > 0 && <div className="text-xs text-indigo-600">{contextFiles.length} context file(s) will be attached.</div>}
        <div className="flex justify-end gap-2 pt-1">
          <button type="button" className="btn-ghost" onClick={close}>
            Cancel
          </button>
          <button type="submit" className="btn-primary" disabled={missing.length > 0 || busy} title={missing.length ? `Fill in: ${missing.join(', ')}` : ''}>
            Run skill
          </button>
        </div>
        <p className="text-[11px] text-slate-400">Runs as a new chat. Risky steps still wait for your approval, and every change can be undone.</p>
      </form>
    </Shell>
  );
}

/** Edit a skill's Markdown (front matter + guidance). Also used for "+ New" and "Save as skill". */
export function SkillEditorModal() {
  const draft = useSkills((s) => s.editing);
  const close = useSkills((s) => s.closeEditor);
  const refresh = useSkills((s) => s.refresh);
  const toast = useUi((s) => s.toast);
  const [text, setText] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setText(draft?.text ?? '');
    setError(null);
  }, [draft]);

  if (!draft) return null;
  const isNew = draft.id === null;

  const act = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      toast('success', ok);
      await refresh();
      close();
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Shell title={isNew ? 'New skill' : `Edit skill · ${draft.id}`} onClose={close} wide>
      <div className="flex min-h-0 flex-1 flex-col gap-2 px-5 py-4">
        <p className="text-xs text-slate-500">
          A skill is Markdown with a YAML header: <code>name</code>, <code>description</code>, <code>triggers</code>, <code>inputs</code>{' '}
          (used as <code>{'{{name}}'}</code> in steps) and <code>steps</code>. Text below the header is extra guidance.
        </p>
        <textarea
          className="input min-h-[22rem] flex-1 resize-none font-mono text-xs leading-relaxed"
          spellCheck={false}
          value={text}
          onChange={(e) => setText(e.target.value)}
          aria-label="Skill markdown"
        />
        {error && <div className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">{error}</div>}
        <div className="flex items-center gap-2 pt-1">
          {!isNew && (
            <button
              className="btn-ghost text-red-600"
              disabled={busy}
              onClick={() => {
                if (window.confirm(`Delete the skill "${draft.id}"?`)) void act(() => api.deleteSkill(draft.id!), 'Skill deleted');
              }}
            >
              Delete
            </button>
          )}
          {!isNew && draft.builtin && (
            <button className="btn-ghost" disabled={busy} onClick={() => void act(() => api.resetSkill(draft.id!), 'Built-in skill restored')}>
              Restore default
            </button>
          )}
          <button className="btn-ghost ml-auto" onClick={close}>
            Cancel
          </button>
          <button
            className="btn-primary"
            disabled={busy || !text.trim()}
            onClick={() =>
              void act(
                () => (isNew ? api.createSkill(text, draft.suggestedId) : api.updateSkill(draft.id!, text)),
                isNew ? 'Skill saved' : 'Skill updated',
              )
            }
          >
            Save
          </button>
        </div>
      </div>
    </Shell>
  );
}

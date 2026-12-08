import { useState } from 'react';
import { api, errMsg, native } from '../../api/client';
import type { PackExportInput, PackPreview } from '../../api/types';
import { useApp } from '../../state/app';
import { useSkills } from '../../state/skills';
import { useUi } from '../../state/ui';
import { Shell } from '../skills/SkillModals';
import { Spinner } from '../common/Spinner';
import { fmtBytes } from '../common/util';

/** Settings → Skills & Templates: export / import Role Packs (SPEC §23.3). */
export function RolePacks() {
  const [exporting, setExporting] = useState(false);
  const [preview, setPreview] = useState<PackPreview | null>(null);
  const [busy, setBusy] = useState(false);
  const toast = useUi((s) => s.toast);

  const pickPack = async () => {
    const [p] = await native.pickFiles([{ name: 'Star Desk Role Pack', extensions: ['stardesk-pack'] }]);
    if (!p) return;
    setBusy(true);
    try {
      setPreview(await api.previewPack(p));
    } catch (e) {
      toast('error', `Can't open this pack: ${errMsg(e)}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-2">
      <p className="text-xs text-slate-500">
        A Role Pack bundles skills, Brand Kit templates and a memory starter into one <code>.stardesk-pack</code> file — share your
        team&apos;s way of working with a new colleague.
      </p>
      <div className="flex gap-2">
        <button className="btn-secondary text-xs" onClick={() => setExporting(true)}>
          Export Role Pack…
        </button>
        <button className="btn-secondary text-xs" onClick={() => void pickPack()} disabled={busy}>
          {busy ? <Spinner className="h-3 w-3" /> : null} Import Role Pack…
        </button>
      </div>
      {exporting && <ExportModal onClose={() => setExporting(false)} />}
      {preview && <ImportModal preview={preview} onClose={() => setPreview(null)} />}
    </div>
  );
}

function ExportModal({ onClose }: { onClose: () => void }) {
  const skills = useSkills((s) => s.skills).filter((s) => !s.error);
  const workspaces = useApp((s) => s.workspaces);
  const toast = useUi((s) => s.toast);
  const [d, setD] = useState<PackExportInput>({
    name: '',
    description: '',
    role: '',
    version: '1.0.0',
    skill_ids: skills.filter((s) => !s.builtin || s.modified).map((s) => s.id),
    include_brand_templates: false,
    memory_workspace_id: null,
    output_dir: null,
  });
  const [busy, setBusy] = useState(false);
  const problem = !d.name.trim() ? 'Give the pack a name' : d.skill_ids.length === 0 ? 'Pick at least one skill' : null;

  const toggleSkill = (id: string) =>
    setD({ ...d, skill_ids: d.skill_ids.includes(id) ? d.skill_ids.filter((x) => x !== id) : [...d.skill_ids, id] });

  const submit = async () => {
    if (problem || busy) return;
    setBusy(true);
    try {
      const r = await api.exportPack({ ...d, name: d.name.trim() });
      toast('success', `Role Pack saved (${fmtBytes(r.size_bytes)})`);
      native.reveal(r.path);
      onClose();
    } catch (e) {
      toast('error', errMsg(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Shell title="Export Role Pack" onClose={onClose}>
      <form
        className="space-y-3 overflow-auto px-5 py-4"
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <div className="grid grid-cols-3 gap-2">
          <label className="col-span-2 block text-sm">
            <span className="mb-1 block font-medium text-slate-700">Name</span>
            <input className="input" autoFocus value={d.name} placeholder="Finance Ops" onChange={(e) => setD({ ...d, name: e.target.value })} />
          </label>
          <label className="block text-sm">
            <span className="mb-1 block font-medium text-slate-700">Version</span>
            <input className="input" value={d.version} onChange={(e) => setD({ ...d, version: e.target.value })} />
          </label>
        </div>
        <label className="block text-sm">
          <span className="mb-1 block font-medium text-slate-700">Role</span>
          <input className="input" value={d.role} placeholder="Accounts payable analyst" onChange={(e) => setD({ ...d, role: e.target.value })} />
        </label>
        <label className="block text-sm">
          <span className="mb-1 block font-medium text-slate-700">Description</span>
          <textarea className="input" rows={2} value={d.description} onChange={(e) => setD({ ...d, description: e.target.value })} />
        </label>
        <fieldset className="text-sm">
          <legend className="mb-1 font-medium text-slate-700">Skills</legend>
          <div className="max-h-40 space-y-0.5 overflow-auto rounded-md border border-slate-200 p-2">
            {skills.map((s) => (
              <label key={s.id} className="flex items-center gap-2 text-[13px] text-slate-700">
                <input type="checkbox" className="accent-indigo-600" checked={d.skill_ids.includes(s.id)} onChange={() => toggleSkill(s.id)} />
                <span className="truncate">{s.name}</span>
                {s.builtin && !s.modified && <span className="text-[10px] text-slate-400">built-in</span>}
              </label>
            ))}
          </div>
        </fieldset>
        <label className="flex items-center gap-2 text-sm text-slate-700">
          <input
            type="checkbox"
            className="accent-indigo-600"
            checked={d.include_brand_templates}
            onChange={(e) => setD({ ...d, include_brand_templates: e.target.checked })}
          />
          Include Brand Kit Word / PowerPoint templates
        </label>
        <label className="block text-sm">
          <span className="mb-1 block font-medium text-slate-700">Memory starter</span>
          <select
            className="input"
            aria-label="Memory starter"
            value={d.memory_workspace_id ?? ''}
            onChange={(e) => setD({ ...d, memory_workspace_id: e.target.value || null })}
          >
            <option value="">None</option>
            {workspaces.map((w) => (
              <option key={w.id} value={w.id}>
                Memory of {w.label}
              </option>
            ))}
          </select>
        </label>
        <div className="block text-sm">
          <span className="mb-1 block font-medium text-slate-700">Save to</span>
          <div className="flex gap-1.5">
            <input className="input min-w-0 flex-1" readOnly value={d.output_dir ?? ''} placeholder="Star Desk packs folder (default)" aria-label="Save to" />
            <button
              type="button"
              className="btn-secondary"
              onClick={async () => {
                const [p] = await native.pickFolder();
                if (p) setD({ ...d, output_dir: p });
              }}
            >
              Browse…
            </button>
          </div>
        </div>
        <div className="flex items-center gap-2 pt-1">
          <button type="button" className="btn-ghost ml-auto" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn-primary" disabled={!!problem || busy} title={problem ?? ''}>
            {busy ? <Spinner className="h-3 w-3" /> : null} Export
          </button>
        </div>
      </form>
    </Shell>
  );
}

function ImportModal({ preview, onClose }: { preview: PackPreview; onClose: () => void }) {
  const workspaces = useApp((s) => s.workspaces);
  const refreshSkills = useSkills((s) => s.refresh);
  const toast = useUi((s) => s.toast);
  const [overwrite, setOverwrite] = useState(false);
  const [applyTemplates, setApplyTemplates] = useState(false);
  const [memWs, setMemWs] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const m = preview.manifest;
  const broken = preview.skills.filter((s) => s.error);
  const conflicts = preview.skills.filter((s) => s.exists).length;

  const install = async () => {
    setBusy(true);
    try {
      const r = await api.installPack(preview.path, {
        overwrite,
        apply_templates: applyTemplates,
        memory_workspace_id: preview.memory_template ? memWs : null,
      });
      await refreshSkills();
      const bits = [`${r.skills.length} skill${r.skills.length === 1 ? '' : 's'}`];
      if (r.templates.length) bits.push(`${r.templates.length} template${r.templates.length === 1 ? '' : 's'}`);
      if (r.memory) bits.push('memory');
      toast('success', `Installed “${m.name}”: ${bits.join(', ')}`);
      onClose();
    } catch (e) {
      toast('error', errMsg(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Shell title={`Import Role Pack: ${m.name}`} onClose={onClose}>
      <div className="space-y-3 overflow-auto px-5 py-4 text-sm">
        <div className="text-xs text-slate-500">
          {[m.role, m.version && `v${m.version}`].filter(Boolean).join(' · ')}
          {m.description && <p className="mt-1 text-slate-600">{m.description}</p>}
        </div>
        <div>
          <div className="mb-1 font-medium text-slate-700">Skills</div>
          <ul className="space-y-0.5" aria-label="Pack skills">
            {preview.skills.map((s) => (
              <li key={s.id} className="flex items-center gap-2 text-[13px]">
                <span className="min-w-0 flex-1 truncate text-slate-700">{s.name ?? s.id}</span>
                {s.error ? (
                  <span className="rounded bg-red-100 px-1.5 text-[10px] text-red-700" title={s.error}>
                    invalid
                  </span>
                ) : s.exists ? (
                  <span className="rounded bg-amber-100 px-1.5 text-[10px] text-amber-800">{overwrite ? 'overwrite' : 'keep both'}</span>
                ) : (
                  <span className="rounded bg-emerald-100 px-1.5 text-[10px] text-emerald-800">new</span>
                )}
              </li>
            ))}
          </ul>
          {conflicts > 0 && (
            <label className="mt-1.5 flex items-center gap-2 text-xs text-slate-600">
              <input type="checkbox" className="accent-indigo-600" checked={overwrite} onChange={(e) => setOverwrite(e.target.checked)} />
              Replace my skills with the same name (otherwise the pack&apos;s copy is added as “…-2”)
            </label>
          )}
        </div>
        {preview.templates.length > 0 && (
          <div>
            <div className="mb-1 font-medium text-slate-700">Templates</div>
            <ul className="text-[13px] text-slate-600">
              {preview.templates.map((t) => (
                <li key={t}>📄 {t}</li>
              ))}
            </ul>
            <label className="mt-1.5 flex items-center gap-2 text-xs text-slate-600">
              <input type="checkbox" className="accent-indigo-600" checked={applyTemplates} onChange={(e) => setApplyTemplates(e.target.checked)} />
              Use them as my Brand Kit templates
            </label>
          </div>
        )}
        {preview.memory_template && (
          <div>
            <div className="mb-1 font-medium text-slate-700">Memory starter</div>
            <pre className="max-h-28 overflow-auto whitespace-pre-wrap rounded-md border border-slate-200 bg-slate-50 p-2 text-[11px] text-slate-600">
              {preview.memory_template}
            </pre>
            <select className="input mt-1.5" aria-label="Add memory to" value={memWs ?? ''} onChange={(e) => setMemWs(e.target.value || null)}>
              <option value="">Don&apos;t add to memory</option>
              {workspaces.map((w) => (
                <option key={w.id} value={w.id}>
                  Add to memory of {w.label}
                </option>
              ))}
            </select>
          </div>
        )}
        {preview.ignored.length > 0 && (
          <p className="text-[11px] text-slate-400">Skipped (not allowed in a pack): {preview.ignored.join(', ')}</p>
        )}
        {broken.length > 0 && (
          <p className="text-xs text-red-600">This pack has {broken.length} invalid skill file(s) and can&apos;t be installed.</p>
        )}
        <div className="flex items-center gap-2 pt-1">
          <button type="button" className="btn-ghost ml-auto" onClick={onClose}>
            Cancel
          </button>
          <button className="btn-primary" disabled={busy || broken.length > 0} onClick={() => void install()}>
            {busy ? <Spinner className="h-3 w-3" /> : null} Install
          </button>
        </div>
      </div>
    </Shell>
  );
}

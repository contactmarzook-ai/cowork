import { useEffect, useState } from 'react';
import { api, errMsg, native } from '../../api/client';
import type { BrandKit } from '../../api/types';
import { useUi } from '../../state/ui';

type FileKey = 'word_template_path' | 'ppt_template_path' | 'logo_path';

const FILES: { key: FileKey; label: string; hint: string; filter: { name: string; extensions: string[] } }[] = [
  { key: 'word_template_path', label: 'Word letterhead', hint: 'Used for new Word documents', filter: { name: 'Word', extensions: ['docx', 'dotx'] } },
  { key: 'ppt_template_path', label: 'PowerPoint master deck', hint: 'Theme and layouts for new decks', filter: { name: 'PowerPoint', extensions: ['pptx', 'potx'] } },
  { key: 'logo_path', label: 'Logo', hint: 'Top-right of PDF reports', filter: { name: 'Images', extensions: ['png', 'jpg', 'jpeg'] } },
];

const base = (p: string) => p.split(/[\\/]/).pop() ?? p;

/** Settings → Brand Kit: company defaults for new documents, decks, reports and email drafts (SPEC §21.3). */
export function BrandKitSettings() {
  const toast = useUi((s) => s.toast);
  const [kit, setKit] = useState<BrandKit | null>(null);
  const [sig, setSig] = useState('');

  useEffect(() => {
    void api.brand().then((k) => {
      setKit(k);
      setSig(k.email_signature ?? '');
    });
  }, []);

  const save = async (patch: Partial<Omit<BrandKit, 'exists'>>, msg = 'Brand Kit saved') => {
    try {
      const k = await api.setBrand(patch);
      setKit(k);
      setSig(k.email_signature ?? '');
      toast('success', msg);
    } catch (e) {
      toast('error', errMsg(e));
    }
  };

  const browse = async (f: (typeof FILES)[number]) => {
    const [p] = await native.pickFiles([f.filter]);
    if (p) await save({ [f.key]: p });
  };

  if (!kit) return <p className="text-xs text-slate-500">Loading…</p>;
  return (
    <div className="space-y-3 text-sm">
      <p className="text-xs text-slate-500">
        Applied automatically whenever the assistant creates a document, deck, PDF report or email draft without a one-off
        template.
      </p>
      {FILES.map((f) => {
        const v = kit[f.key];
        const missing = !!v && !kit.exists[f.key];
        return (
          <div key={f.key} className="flex items-center gap-2">
            <div className="min-w-0 flex-1">
              <div className="text-slate-700">{f.label}</div>
              <div className={`truncate text-xs ${missing ? 'text-amber-600' : 'text-slate-500'}`} title={v ?? undefined}>
                {v ? (missing ? `⚠ ${base(v)} is missing — it will be skipped` : base(v)) : f.hint}
              </div>
            </div>
            <button className="btn-secondary !px-2 !py-0.5 text-xs" onClick={() => void browse(f)} aria-label={`Choose ${f.label}`}>
              Browse…
            </button>
            {v && (
              <button className="btn-ghost !px-1.5 !py-0.5 text-xs" onClick={() => void save({ [f.key]: '' }, `${f.label} cleared`)} aria-label={`Clear ${f.label}`}>
                Clear
              </button>
            )}
          </div>
        );
      })}
      <label className="block">
        <span className="text-slate-700">Email signature</span>
        <span className="block text-xs text-slate-500">Added to new Outlook drafts (plain text or simple HTML).</span>
        <textarea
          className="input mt-1 h-24 resize-none font-mono text-xs"
          value={sig}
          placeholder={'Regards,\nPriya Sharma\nFinance team'}
          onChange={(e) => setSig(e.target.value)}
          aria-label="Email signature"
        />
      </label>
      <div className="flex justify-end">
        <button
          className="btn-primary !py-1 text-xs"
          disabled={sig === (kit.email_signature ?? '')}
          onClick={() => void save({ email_signature: sig })}
        >
          Save signature
        </button>
      </div>
    </div>
  );
}

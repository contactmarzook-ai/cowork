import { useEffect, useState } from 'react';
import type { PiiMode, Settings } from '../../api/types';
import { isLocked } from '../../state/enterprise';

const MODES: { id: PiiMode; title: string; note: string }[] = [
  { id: 'warn', title: 'Ask me', note: 'Pause and show what was found before sending. Tool results are masked.' },
  { id: 'auto_mask', title: 'Mask automatically', note: 'Replace values with [PAN_1]-style placeholders; your answer shows the real values.' },
  { id: 'off', title: 'Off', note: 'Send everything as it is.' },
];

/** Settings → Privacy: cloud-mode sensitive data guard (SPEC §22.1). Never used in Offline mode. */
export function PrivacySettings({ settings, patch }: { settings: Settings; patch: (p: unknown, msg?: string) => Promise<void> }) {
  const pii = settings.pii ?? { mode: 'warn', contacts: true, allowed_email_domains: [] };
  const [domains, setDomains] = useState((pii.allowed_email_domains ?? []).join(', '));
  useEffect(() => setDomains((pii.allowed_email_domains ?? []).join(', ')), [pii.allowed_email_domains]);
  const cloud = settings.llm.mode === 'cloud';

  return (
    <div className="space-y-2 text-sm">
      <p className="text-xs text-slate-500">
        In Online mode, Star Desk checks every message, attached-file summary and tool result on this PC for PAN, Aadhaar,
        passport, card and bank account numbers{pii.contacts ? ', e-mail addresses and phone numbers' : ''} before anything is
        sent to the online API.
        {!cloud && ' You are in Offline mode, so nothing leaves this PC and these checks are not needed.'}
      </p>
      <div className="space-y-1" role="radiogroup" aria-label="Sensitive data">
        {MODES.map((m) => (
          <label
            key={m.id}
            className={`flex cursor-pointer items-start gap-2 rounded-md border px-3 py-1.5 ${
              pii.mode === m.id ? 'border-indigo-500 bg-indigo-50' : 'border-slate-200'
            }`}
          >
            <input
              type="radio"
              name="pii-mode"
              className="mt-1 accent-indigo-600"
              checked={pii.mode === m.id}
              disabled={isLocked(settings.policy, 'pii.mode')}
              onChange={() => void patch({ pii: { mode: m.id } }, 'Privacy setting saved')}
            />
            <span>
              {m.title}
              <span className="block text-xs text-slate-500">{m.note}</span>
            </span>
          </label>
        ))}
      </div>
      <label className="flex items-center justify-between gap-3 py-1">
        <span>
          Also protect e-mail addresses and phone numbers
          <span className="block text-xs text-slate-500">Turn off if you often share work contacts with the assistant.</span>
        </span>
        <input
          type="checkbox"
          className="h-4 w-4 accent-indigo-600"
          checked={pii.contacts}
          onChange={(e) => void patch({ pii: { contacts: e.target.checked } })}
          aria-label="Protect e-mail addresses and phone numbers"
        />
      </label>
      {pii.contacts && (
        <div>
          <label className="label" htmlFor="pii-domains">
            Work e-mail domains that are fine to send
          </label>
          <input
            id="pii-domains"
            className="input"
            placeholder="e.g. acme.com, acme.co.in"
            value={domains}
            onChange={(e) => setDomains(e.target.value)}
            onBlur={() => {
              const list = domains
                .split(/[,;\s]+/)
                .map((d) => d.trim().replace(/^@/, ''))
                .filter(Boolean);
              if (list.join(',') !== (pii.allowed_email_domains ?? []).join(',')) {
                void patch({ pii: { allowed_email_domains: list } }, 'Saved');
              }
            }}
          />
        </div>
      )}
    </div>
  );
}

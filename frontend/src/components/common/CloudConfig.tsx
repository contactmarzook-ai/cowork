import { useState } from 'react';
import { api, errMsg } from '../../api/client';
import type { Provider } from '../../api/types';
import { useApp } from '../../state/app';
import { useUi } from '../../state/ui';

const PROVIDERS: { id: Provider; name: string; hint: string }[] = [
  { id: 'openai', name: 'OpenAI', hint: 'sk-…' },
  { id: 'anthropic', name: 'Anthropic', hint: 'sk-ant-…' },
  { id: 'openrouter', name: 'OpenRouter', hint: 'sk-or-…' },
];

export function CloudConfig() {
  const settings = useApp((s) => s.settings);
  const refreshSettings = useApp((s) => s.refreshSettings);
  const toast = useUi((s) => s.toast);
  const provider: Provider = settings?.llm.cloud.provider ?? 'openai';
  const [key, setKey] = useState('');
  const [model, setModel] = useState<string>('');
  const [saving, setSaving] = useState(false);

  const keyInfo = settings?.llm.cloud.keys?.[provider];
  const currentModel = settings?.llm.cloud.models?.[provider] ?? '';

  const setProvider = async (p: Provider) => {
    try {
      await api.patchSettings({ llm: { cloud: { provider: p } } });
      setModel('');
      await refreshSettings();
    } catch (e) {
      toast('error', errMsg(e));
    }
  };

  const save = async () => {
    setSaving(true);
    try {
      if (key.trim()) await api.setApiKey(provider, key.trim());
      if (model.trim() && model.trim() !== currentModel)
        await api.patchSettings({ llm: { cloud: { models: { [provider]: model.trim() } } } });
      setKey('');
      await refreshSettings();
      toast('success', 'Cloud settings saved');
    } catch (e) {
      toast('error', errMsg(e));
    } finally {
      setSaving(false);
    }
  };

  const clearKey = async () => {
    try {
      await api.clearApiKey(provider);
      await refreshSettings();
    } catch (e) {
      toast('error', errMsg(e));
    }
  };

  return (
    <div className="space-y-3">
      <div>
        <span className="label">Provider</span>
        <div className="flex gap-2">
          {PROVIDERS.map((p) => (
            <button
              key={p.id}
              className={provider === p.id ? 'btn-primary !py-1 text-xs' : 'btn-secondary !py-1 text-xs'}
              onClick={() => setProvider(p.id)}
            >
              {p.name}
            </button>
          ))}
        </div>
      </div>
      <div>
        <span className="label">API key</span>
        {keyInfo?.has_key ? (
          <div className="mb-1.5 flex items-center gap-2 text-sm">
            <span className="rounded bg-emerald-50 px-2 py-0.5 font-mono text-xs text-emerald-700">
              {keyInfo.masked ?? 'saved'}
            </span>
            <button className="btn-ghost !px-1.5 !py-0.5 text-xs text-red-600" onClick={clearKey}>
              Remove
            </button>
          </div>
        ) : null}
        <input
          className="input font-mono"
          type="password"
          autoComplete="off"
          placeholder={keyInfo?.has_key ? 'Enter a new key to replace' : PROVIDERS.find((p) => p.id === provider)?.hint}
          value={key}
          onChange={(e) => setKey(e.target.value)}
        />
        <p className="mt-1 text-[11px] text-slate-400">Stored encrypted on this PC (Windows DPAPI). Never shown again.</p>
      </div>
      <div>
        <span className="label">Model</span>
        <input className="input" placeholder={currentModel} value={model} onChange={(e) => setModel(e.target.value)} />
      </div>
      <button className="btn-primary" onClick={save} disabled={saving || (!key.trim() && !model.trim())}>
        Save
      </button>
    </div>
  );
}

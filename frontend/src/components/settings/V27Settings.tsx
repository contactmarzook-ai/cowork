/** v2.7 settings (SPEC §38): web extras, online code help, desktop apps and Teams chat. */
import { useCallback, useEffect, useState } from 'react';
import type { ConnectedState, OnlineHelpMode, SearchProvider, Settings, TeamsChatOption, TeamsChatState } from '../../api/types';
import { api, errMsg } from '../../api/client';
import { useUi } from '../../state/ui';
import { isLocked } from '../../state/enterprise';
import { appsProblem, cxProblem, ONLINE_HELP_LABEL, parseApps, teamsChatStatus, togglePreset, WEB_PRESETS } from '../../state/v27';
import { LockNote } from './EnterpriseSettings';
import { SignIn, Toggle } from './ConnectedSettings';

type Patch = (p: unknown, msg?: string) => Promise<void> | void;

const TONE = { ok: 'text-emerald-700', bad: 'text-red-600', idle: 'text-slate-500' } as const;

/** Connected → Web access, extra options: regulator presets, local mode, robots.txt and the search provider. */
export function WebExtras({ state, patch, reload }: { state: ConnectedState['web']; patch: Patch; reload: () => void }) {
  const toast = useUi((s) => s.toast);
  const presets = state.presets ?? [];
  const provider: SearchProvider = state.search_provider ?? 'template';
  const [cx, setCx] = useState(state.google_cx ?? '');
  const [key, setKey] = useState('');
  useEffect(() => setCx(state.google_cx ?? ''), [state.google_cx]);
  const save = async (p: unknown, msg = 'Saved') => {
    await patch({ web: p }, msg);
    reload();
  };
  const keyProvider = provider === 'google' || provider === 'brave' ? provider : null;
  const hasKey = keyProvider ? Boolean(state.search_keys?.[keyProvider]) : false;
  const saveKey = async () => {
    if (!keyProvider || !key.trim()) return;
    try {
      await api.setSearchKey(keyProvider, key.trim());
      setKey('');
      toast('success', 'Search key saved (encrypted on this PC)');
      reload();
    } catch (e) {
      toast('error', errMsg(e));
    }
  };
  const removeKey = async () => {
    if (!keyProvider) return;
    await api.deleteSearchKey(keyProvider).catch((e) => toast('error', errMsg(e)));
    reload();
  };
  return (
    <div className="mt-2 space-y-2 border-t border-slate-100 pt-2 text-xs text-slate-600" aria-label="Web scraping options">
      <div>
        <div className="font-medium text-slate-700">Regulator and market sites</div>
        <div className="text-slate-500">Adds the site to the allowed list and gives the assistant its circulars and notices pages.</div>
        <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1">
          {WEB_PRESETS.map((p) => (
            <label key={p.id} className="flex items-center gap-1" title={p.domain}>
              <input type="checkbox" className="h-3.5 w-3.5 accent-indigo-600" aria-label={`Preset ${p.label}`}
                checked={presets.includes(p.id)} onChange={(e) => void save({ presets: togglePreset(presets, p.id, e.target.checked) })} />
              {p.label}
            </label>
          ))}
        </div>
      </div>
      <label className="flex items-center justify-between gap-3">
        <span>
          Also in offline mode
          <span className="block text-slate-500">Read the allowed sites while the AI model stays on this PC — page text never goes to an online model.</span>
        </span>
        <Toggle label="Web access in offline mode" lockKey="web.local_mode" checked={Boolean(state.local_mode)}
          onChange={(v) => void save({ local_mode: v }, v ? 'Web access works offline too' : 'Web access only in online mode')} />
      </label>
      <label className="flex items-center justify-between gap-3">
        <span>
          Follow each site's robots.txt and wait between requests
          <span className="block text-slate-500">Polite scraping: at most one request per site every {((state.min_interval_ms ?? 1000) / 1000).toFixed(1)} s.</span>
        </span>
        <Toggle label="Respect robots.txt" lockKey="web.respect_robots" checked={state.respect_robots !== false}
          onChange={(v) => void save({ respect_robots: v })} />
      </label>
      <label className="flex items-center gap-2">
        Search with
        <select className="input !w-auto !py-0.5 text-xs" aria-label="Search provider" value={provider}
          onChange={(e) => void save({ search_provider: e.target.value as SearchProvider }, 'Search provider saved')}>
          <option value="template">My search page (above)</option>
          <option value="google">Google (Programmable Search API)</option>
          <option value="brave">Brave Search API</option>
        </select>
      </label>
      {provider === 'google' && (
        <label className="block">
          Search engine ID (cx)
          <input className="input mt-1 !py-1 font-mono text-xs" aria-label="Google search engine ID" value={cx} placeholder="0123456789abcdef0:abc"
            onChange={(e) => setCx(e.target.value)} onBlur={() => !cxProblem(cx) && cx !== state.google_cx && void save({ google_cx: cx.trim() })} />
          {cx && cxProblem(cx) && <span className="text-red-600">{cxProblem(cx)}</span>}
        </label>
      )}
      {keyProvider && (
        <div className="flex items-center gap-2">
          <span>API key</span>
          {hasKey ? (
            <>
              <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700">Saved</span>
              <button className="text-slate-500 underline" onClick={() => void removeKey()}>Remove</button>
            </>
          ) : (
            <>
              <input type="password" className="input !py-1 text-xs" aria-label="Search API key" value={key} onChange={(e) => setKey(e.target.value)} />
              <button className="btn-secondary !py-1 text-xs" disabled={!key.trim()} onClick={() => void saveKey()}>Save</button>
            </>
          )}
        </div>
      )}
      {keyProvider && (
        <div className="text-slate-500">Only the search words go to the provider; results outside your allowed sites are marked, never opened.</div>
      )}
    </div>
  );
}

/** Code runner → Online code help (SPEC §38.2): the official API, never a chat website. */
export function OnlineCodeHelp({ settings, patch }: { settings: Settings; patch: Patch }) {
  const c = settings.code_runner;
  const mode: OnlineHelpMode = c?.online_help ?? 'off';
  const locked = isLocked(settings.policy, 'code_runner.online_help');
  const [model, setModel] = useState(c?.online_model ?? '');
  useEffect(() => setModel(c?.online_model ?? ''), [c?.online_model]);
  const keys = settings.llm.cloud?.keys ?? {};
  const anyKey = Object.values(keys).some((k) => k?.has_key);
  return (
    <div className="mt-3 space-y-2 border-t border-slate-100 pt-3 text-sm" aria-label="Online code help">
      <div className="flex items-center justify-between gap-3">
        <span>
          Online code help
          <span className="block text-xs text-slate-500">
            When the local model's Python does not do what you wanted, ask your online API model (OpenAI, Anthropic or OpenRouter) for better code.
            Only your request and the column names and types are sent — never the file contents. The code still runs here, in the sandbox.
          </span>
        </span>
        <LockNote show={locked} />
      </div>
      <select className="input !py-1 text-xs" aria-label="Online code help" value={mode} disabled={locked || !c?.enabled}
        onChange={(e) => void patch({ code_runner: { online_help: e.target.value } }, 'Saved')}>
        {(Object.keys(ONLINE_HELP_LABEL) as OnlineHelpMode[]).map((m) => <option key={m} value={m}>{ONLINE_HELP_LABEL[m]}</option>)}
      </select>
      {mode !== 'off' && (
        <div className="space-y-1.5 text-xs text-slate-600">
          {!anyKey && <div className="text-amber-700">Add an API key in Settings → Online API first.</div>}
          <label className="flex items-center gap-2">
            Model
            <input className="input !py-1 font-mono text-xs" aria-label="Online code model" placeholder="Same as the online model" value={model}
              onChange={(e) => setModel(e.target.value)} onBlur={() => model !== (c?.online_model ?? '') && void patch({ code_runner: { online_model: model.trim() } }, 'Saved')} />
          </label>
          <label className="flex items-center gap-2">
            <input type="checkbox" className="h-3.5 w-3.5 accent-indigo-600" aria-label="Share masked sample values" checked={Boolean(c?.share_samples)}
              onChange={(e) => void patch({ code_runner: { share_samples: e.target.checked } }, 'Saved')} />
            Also send 3 sample values per column (masked by the privacy guard)
          </label>
        </div>
      )}
    </div>
  );
}

function AppList({ label, value, onSave, placeholder }: { label: string; value: string[]; onSave: (v: string[]) => void; placeholder: string }) {
  const [text, setText] = useState(value.join('\n'));
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => setText(value.join('\n')), [value]);
  return (
    <label className="block">
      {label}
      <textarea className="input mt-1 h-14 font-mono text-xs" aria-label={label} placeholder={placeholder} value={text}
        onChange={(e) => setText(e.target.value)}
        onBlur={() => {
          const list = parseApps(text);
          const p = appsProblem(list);
          setErr(p);
          if (!p && list.join() !== value.join()) onSave(list);
        }} />
      {err && <span className="text-red-600">{err}</span>}
    </label>
  );
}

/** Settings → Desktop apps (SPEC §38.3). */
export function DesktopSettings({ settings, patch }: { settings: Settings; patch: Patch }) {
  const d = settings.desktop ?? { enabled: false, trusted_apps: [], blocked_apps: [] };
  const locked = isLocked(settings.policy, 'desktop.enabled');
  return (
    <div className="space-y-2 text-sm">
      <label className="flex items-center justify-between gap-3">
        <span>
          Let the assistant drive desktop apps
          <span className="block text-xs text-slate-500">
            Reads a window's buttons and fields through Windows UI Automation, then clicks and types — each action asks first and is kept in the audit log.
            Password fields, sign-in prompts, terminals and password managers are never touched.
          </span>
        </span>
        <LockNote show={locked} />
        <input type="checkbox" className="h-4 w-4 accent-indigo-600" aria-label="Let the assistant drive desktop apps" checked={d.enabled} disabled={locked}
          onChange={(e) => void patch({ desktop: { enabled: e.target.checked } }, e.target.checked ? 'Desktop control on' : 'Desktop control off')} />
      </label>
      {d.enabled && (
        <div className="space-y-2 text-xs text-slate-600">
          <AppList label="Trusted apps (clicks and typing ask once per plan)" value={d.trusted_apps} placeholder={'excel.exe\ntally.exe'}
            onSave={(v) => void patch({ desktop: { trusted_apps: v } }, 'Trusted apps saved')} />
          <AppList label="Blocked apps (never read or touched)" value={d.blocked_apps} placeholder="banking.exe"
            onSave={(v) => void patch({ desktop: { blocked_apps: v } }, 'Blocked apps saved')} />
          <div className="text-slate-500">Try: “Open Notepad and type today's meeting notes”, or “Read the Tally window and fill in the voucher”.</div>
        </div>
      )}
    </div>
  );
}

/** Settings → Teams chat (SPEC §38.4): talk to Star Desk from a Teams chat. */
export function TeamsChatSettings({ settings, patch }: { settings: Settings; patch: Patch }) {
  const toast = useUi((s) => s.toast);
  const tc = settings.teams_chat;
  const [st, setSt] = useState<TeamsChatState | null>(null);
  const [chats, setChats] = useState<TeamsChatOption[] | null>(null);
  const [prefix, setPrefix] = useState(tc?.prefix ?? '');
  const [busy, setBusy] = useState(false);
  const locked = isLocked(settings.policy, 'teams_chat.enabled');
  const load = useCallback(() => {
    api.teamsChat().then(setSt).catch(() => undefined);
  }, []);
  useEffect(load, [load, tc?.enabled, tc?.chat_id]);
  useEffect(() => setPrefix(tc?.prefix ?? ''), [tc?.prefix]);
  const hasClient = Boolean(settings.connectors?.m365?.client_id);
  const findChats = async () => {
    setBusy(true);
    try {
      setChats((await api.teamsChats()).chats);
    } catch (e) {
      toast('error', errMsg(e));
    } finally {
      setBusy(false);
    }
  };
  const test = async () => {
    setBusy(true);
    try {
      setSt(await api.testTeamsChat());
      toast('success', 'Test message posted in Teams');
    } catch (e) {
      toast('error', errMsg(e));
    } finally {
      setBusy(false);
    }
  };
  const status = teamsChatStatus(st);
  return (
    <div className="space-y-2 text-sm">
      <label className="flex items-center justify-between gap-3">
        <span>
          Chat with Star Desk from Microsoft Teams
          <span className="block text-xs text-slate-500">
            Send requests from a Teams chat (your phone too). Star Desk reads only your own messages in the one chat you choose and answers there.
            The PC must be on and Star Desk running.
          </span>
        </span>
        <LockNote show={locked} />
        <input type="checkbox" className="h-4 w-4 accent-indigo-600" aria-label="Chat from Teams" checked={Boolean(tc?.enabled)} disabled={locked}
          onChange={(e) => void patch({ teams_chat: { enabled: e.target.checked } }, e.target.checked ? 'Teams chat on' : 'Teams chat off')} />
      </label>
      {tc?.enabled && (
        <div className="space-y-2 text-xs text-slate-600">
          <div className={TONE[status.tone]} aria-label="Teams chat status">{status.text}</div>
          {!hasClient && <div className="text-amber-700">Your IT team must first register the Microsoft 365 app (client ID in Settings → Connected).</div>}
          {hasClient && (!st?.signed_in || !st.scope_ok) && (
            <div className="flex items-center gap-2">
              <span>{st?.signed_in ? 'Sign in again to allow Teams chats:' : 'Sign in to Microsoft 365:'}</span>
              <SignIn provider="m365" label="Microsoft 365" disabled={false} onDone={load} />
            </div>
          )}
          {st?.signed_in && st.scope_ok && (
            <div className="flex flex-wrap items-center gap-2">
              <span>Chat: <b className="text-slate-800">{tc.chat_label || 'none chosen'}</b></span>
              <button className="btn-secondary !py-0.5 text-xs" disabled={busy} onClick={() => void findChats()}>Choose…</button>
              <button className="btn-secondary !py-0.5 text-xs" disabled={busy || !tc.chat_id} onClick={() => void test()}>Send a test message</button>
            </div>
          )}
          {chats && (
            <select className="input !py-1 text-xs" aria-label="Teams chat" value={tc.chat_id}
              onChange={(e) => {
                const ch = chats.find((c) => c.id === e.target.value);
                if (ch) void patch({ teams_chat: { chat_id: ch.id, chat_label: ch.label.slice(0, 120) } }, `Listening in “${ch.label}”`);
                setChats(null);
              }}>
              <option value="">Pick a chat…</option>
              {chats.map((c) => <option key={c.id} value={c.id}>{c.label}</option>)}
            </select>
          )}
          <label className="flex items-center gap-2">
            Only messages starting with
            <input className="input !w-28 !py-0.5 text-xs" aria-label="Teams chat prefix" placeholder="(any message)" value={prefix}
              onChange={(e) => setPrefix(e.target.value)} onBlur={() => prefix !== (tc.prefix ?? '') && void patch({ teams_chat: { prefix } }, 'Saved')} />
          </label>
          <label className="flex items-center gap-2">
            <input type="checkbox" className="h-3.5 w-3.5 accent-indigo-600" aria-label="Approve from Teams" checked={tc.allow_approvals}
              disabled={isLocked(settings.policy, 'teams_chat.allow_approvals')}
              onChange={(e) => void patch({ teams_chat: { allow_approvals: e.target.checked } }, 'Saved')} />
            Let me approve actions by replying “approve” (otherwise approve on the PC)
          </label>
          <label className="flex items-center gap-2">
            <input type="checkbox" className="h-3.5 w-3.5 accent-indigo-600" aria-label="Mask identifiers in Teams replies" checked={tc.mask_identifiers}
              onChange={(e) => void patch({ teams_chat: { mask_identifiers: e.target.checked } }, 'Saved')} />
            Hide PAN, Aadhaar, card and account numbers in replies
          </label>
          <div className="text-slate-500">In Teams, send <b>help</b>, <b>status</b>, <b>new</b>, <b>stop</b>, <b>approve</b> or <b>reject</b> — anything else is a request.</div>
        </div>
      )}
    </div>
  );
}

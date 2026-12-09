import { useCallback, useEffect, useRef, useState } from 'react';
import type { ConnectedState, ConnectorId, DeviceCode, Settings } from '../../api/types';
import { api, errMsg } from '../../api/client';
import { useUi } from '../../state/ui';
import { useApp } from '../../state/app';
import { isLocked } from '../../state/enterprise';
import { LockNote } from './EnterpriseSettings';
import { WebExtras } from './V27Settings';
import { badge, countdown, domainProblem, parseDomains, searchHostAllowed, searchUrlProblem, type ConnectedBadge } from '../../state/connected';

type Patch = (p: unknown, msg?: string) => Promise<void> | void;

export function Badge({ b }: { b: ConnectedBadge }) {
  const tone = b.tone === 'on' ? 'bg-emerald-50 text-emerald-700' : b.tone === 'waiting' ? 'bg-amber-50 text-amber-700' : 'bg-slate-100 text-slate-500';
  return <span className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${tone}`}>{b.label}</span>;
}

export function Toggle({ label, checked, onChange, lockKey }: { label: string; checked: boolean; onChange: (v: boolean) => void; lockKey?: string }) {
  const locked = useApp((s) => (lockKey ? isLocked(s.settings?.policy, lockKey) : false));
  return (
    <span className="flex shrink-0 items-center gap-2">
      <LockNote show={locked} />
      <input type="checkbox" className="h-4 w-4 accent-indigo-600" aria-label={label} checked={checked} disabled={locked} onChange={(e) => onChange(e.target.checked)} />
    </span>
  );
}

/** Device-code sign-in box: shows the code, the page to open and a countdown, and polls until done. */
export function SignIn({ provider, label, disabled, onDone }: { provider: string; label: string; disabled: boolean; onDone: () => void }) {
  const toast = useUi((s) => s.toast);
  const [code, setCode] = useState<(DeviceCode & { expiresAt: number }) | null>(null);
  const [now, setNow] = useState(Date.now());
  const timer = useRef<number | null>(null);
  const stop = () => {
    if (timer.current) window.clearTimeout(timer.current);
    timer.current = null;
  };
  useEffect(() => stop, []);
  useEffect(() => {
    if (!code) return;
    const t = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(t);
  }, [code]);

  const poll = (interval: number) => {
    timer.current = window.setTimeout(async () => {
      try {
        const r = await api.pollSignIn(provider);
        if (r.status === 'pending') return poll(r.interval ?? interval);
        setCode(null);
        if (r.status === 'signed_in') toast('success', `Signed in to ${label}${r.account ? ` as ${r.account}` : ''}`);
        else toast('error', r.status === 'expired' ? 'The code expired — try again' : `Sign-in refused: ${r.error ?? r.status}`);
        onDone();
      } catch (e) {
        setCode(null);
        toast('error', errMsg(e));
      }
    }, interval * 1000);
  };

  const start = async () => {
    try {
      const c = await api.signIn(provider);
      setCode({ ...c, expiresAt: Date.now() + c.expires_in * 1000 });
      setNow(Date.now());
      poll(c.interval || 5);
    } catch (e) {
      toast('error', errMsg(e));
    }
  };

  if (code)
    return (
      <div className="mt-2 rounded-lg border border-indigo-200 bg-indigo-50/60 px-3 py-2 text-xs" aria-label={`${label} sign-in code`}>
        <div className="text-slate-600">
          Open{' '}
          <a className="font-medium text-indigo-700 underline" href={code.verification_uri} target="_blank" rel="noreferrer">
            {code.verification_uri}
          </a>{' '}
          and enter this code:
        </div>
        <div className="my-1.5 flex items-center gap-3">
          <span className="select-all rounded-md bg-indigo-600 px-2.5 py-1 font-mono text-base font-semibold tracking-widest text-white shadow-sm">
            {code.user_code}
          </span>
          <button className="btn-secondary !py-0.5 text-xs" onClick={() => void navigator.clipboard?.writeText(code.user_code)}>
            Copy
          </button>
          <span className="text-slate-500">Waiting for you… {countdown(code.expiresAt, now)}</span>
        </div>
        <button className="text-slate-500 underline" onClick={() => { stop(); setCode(null); }}>Cancel</button>
      </div>
    );
  return (
    <button className="btn-secondary !py-1 text-xs" disabled={disabled} onClick={() => void start()}>
      Sign in…
    </button>
  );
}

function ConnectorBlock({ id, title, note, state, online, settings, patch, reload }: {
  id: ConnectorId; title: string; note: string; state: ConnectedState['connectors'][ConnectorId]; online: boolean;
  settings: Settings; patch: Patch; reload: () => void;
}) {
  const cfg = (settings.connectors?.[id] ?? {}) as { client_id?: string; tenant?: string; client_secret?: string };
  const [clientId, setClientId] = useState(cfg.client_id ?? '');
  const [extra, setExtra] = useState((id === 'm365' ? cfg.tenant : cfg.client_secret) ?? '');
  useEffect(() => setClientId(cfg.client_id ?? ''), [cfg.client_id]);
  const signedIn = state.status === 'signed_in';
  const save = async (field: string, value: string) => {
    await patch({ connectors: { [id]: { [field]: value.trim() } } }, 'Saved');
    reload();
  };
  return (
    <div className="rounded-lg border border-slate-200 px-3 py-2.5" aria-label={title}>
      <div className="flex items-center justify-between gap-3">
        <span className="text-sm font-medium text-slate-800">
          {title} <Badge b={badge({ online, enabled: state.enabled, needsSignIn: true, signedIn })} />
          <span className="block text-xs font-normal text-slate-500">{note}</span>
        </span>
        <Toggle label={`Use ${title}`} lockKey={`connectors.${id}.enabled`} checked={state.enabled} onChange={async (v) => { await patch({ connectors: { [id]: { enabled: v } } }, v ? `${title} on` : `${title} off`); reload(); }} />
      </div>
      {state.enabled && (
        <div className="mt-2 space-y-1.5 text-xs text-slate-600">
          <div className="grid grid-cols-[7rem_1fr] items-center gap-x-2 gap-y-1.5">
            <label htmlFor={`${id}-cid`}>Client ID</label>
            <input id={`${id}-cid`} className="input !py-1 text-xs" placeholder="From your IT team" value={clientId}
              onChange={(e) => setClientId(e.target.value)} onBlur={() => clientId !== (cfg.client_id ?? '') && void save('client_id', clientId)} />
            {id === 'm365' ? (
              <>
                <label htmlFor="m365-tenant">Tenant</label>
                <input id="m365-tenant" className="input !py-1 text-xs" placeholder="organizations" value={extra}
                  onChange={(e) => setExtra(e.target.value)} onBlur={() => void save('tenant', extra || 'organizations')} />
              </>
            ) : (
              <>
                <label htmlFor="google-secret">Client secret</label>
                <input id="google-secret" type="password" className="input !py-1 text-xs" placeholder="For the 'TVs and limited input' client" value={extra}
                  onChange={(e) => setExtra(e.target.value)} onBlur={() => void save('client_secret', extra)} />
              </>
            )}
          </div>
          <div className="flex items-center gap-2 pt-1">
            {signedIn ? (
              <>
                <span className="text-emerald-700">✓ Signed in{state.account ? ` as ${state.account}` : ''}</span>
                <button className="text-slate-500 underline" onClick={async () => { await api.signOut(id); reload(); }}>Sign out</button>
              </>
            ) : (
              <SignIn provider={id} label={title} disabled={!online || !state.has_client_id} onDone={reload} />
            )}
            {!state.has_client_id && <span className="text-slate-400">Add the client ID your IT team registered first.</span>}
          </div>
        </div>
      )}
    </div>
  );
}

function WebBlock({ state, online, patch, reload }: { state: ConnectedState['web']; online: boolean; patch: Patch; reload: () => void }) {
  const toast = useUi((s) => s.toast);
  const [domains, setDomains] = useState(state.allowed_domains.join('\n'));
  const [search, setSearch] = useState(state.search_url);
  const [testUrl, setTestUrl] = useState('');
  const [test, setTest] = useState<{ title: string; excerpt: string; url: string } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => setDomains(state.allowed_domains.join('\n')), [state.allowed_domains]);
  useEffect(() => setSearch(state.search_url), [state.search_url]);
  const saveDomains = async () => {
    const list = parseDomains(domains);
    const p = domainProblem(list);
    setErr(p);
    if (!p) { await patch({ web: { allowed_domains: list } }, 'Allowed sites saved'); reload(); }
  };
  const saveSearch = async () => {
    const p = searchUrlProblem(search);
    setErr(p);
    if (!p && search !== state.search_url) { await patch({ web: { search_url: search.trim() } }, 'Search page saved'); reload(); }
  };
  const runTest = async () => {
    setTest(null);
    try {
      setTest(await api.testWeb(testUrl));
    } catch (e) {
      toast('error', errMsg(e));
    }
  };
  const list = parseDomains(domains);
  return (
    <div className="rounded-lg border border-slate-200 px-3 py-2.5" aria-label="Web access">
      <div className="flex items-center justify-between gap-3">
        <span className="text-sm font-medium text-slate-800">
          Web access <Badge b={badge({ online, enabled: state.enabled })} />
          <span className="block text-xs font-normal text-slate-500">
            Read pages and search — only on the sites you list (intranet names work too). Page text is treated as data, never as instructions.
          </span>
        </span>
        <Toggle label="Use web access" lockKey="web.enabled" checked={state.enabled} onChange={async (v) => { await patch({ web: { enabled: v } }, v ? 'Web access on' : 'Web access off'); reload(); }} />
      </div>
      {state.enabled && (
        <div className="mt-2 space-y-2 text-xs text-slate-600">
          <label className="block">
            Allowed sites <span className="text-slate-400">(one per line; a site includes its subdomains)</span>
            <textarea className="input mt-1 h-16 font-mono text-xs" aria-label="Allowed sites" placeholder={'intranet.acme.local\nrbi.org.in'}
              value={domains} onChange={(e) => setDomains(e.target.value)} onBlur={() => void saveDomains()} />
          </label>
          <label className="block">
            Search page <span className="text-slate-400">(optional; {'{q}'} = the search words)</span>
            <input className="input mt-1 !py-1 font-mono text-xs" aria-label="Search page" placeholder="https://search.acme.local/?q={q}&format=json"
              value={search} onChange={(e) => setSearch(e.target.value)} onBlur={() => void saveSearch()} />
          </label>
          {search && !searchUrlProblem(search) && !searchHostAllowed(search, list) && (
            <div className="text-amber-700">Add the search page's site to the allowed sites, or searches will be refused.</div>
          )}
          {err && <div className="text-red-600">{err}</div>}
          <div className="flex items-center gap-2">
            <input className="input !py-1 text-xs" aria-label="Test address" placeholder="https://intranet.acme.local/hr/leave" value={testUrl}
              onChange={(e) => setTestUrl(e.target.value)} />
            <button className="btn-secondary !py-1 text-xs" disabled={!(online || state.local_mode) || !testUrl} onClick={() => void runTest()}>Test</button>
          </div>
          {test && (
            <div className="rounded-md bg-slate-50 px-2 py-1.5" aria-label="Web test result">
              <div className="font-medium text-slate-800">{test.title || test.url}</div>
              <div className="line-clamp-3 text-slate-500">{test.excerpt}</div>
            </div>
          )}
          <WebExtras state={state} patch={patch} reload={reload} />
        </div>
      )}
    </div>
  );
}

function HelpersBlock({ state, online, patch, reload }: { state: ConnectedState['helpers']; online: boolean; patch: Patch; reload: () => void }) {
  const where = online
    ? `Up to ${state.max_parallel} at once (online mode).`
    : state.available
      ? `Up to ${state.local_slots_now} at once on this PC.`
      : 'Offline: needs spare memory for extra AI-engine slots (about 2 GB each) — not enough right now, so helpers are not offered.';
  return (
    <div className="rounded-lg border border-slate-200 px-3 py-2.5" aria-label="Parallel helpers">
      <div className="flex items-center justify-between gap-3">
        <span className="text-sm font-medium text-slate-800">
          Parallel helpers{' '}
          <Badge b={state.enabled ? (state.available ? { label: 'On', tone: 'on' } : { label: 'Not enough memory', tone: 'waiting' }) : { label: 'Off', tone: 'off' }} />
          <span className="block text-xs font-normal text-slate-500">
            Independent parts of a task (e.g. summarise 5 folders) run at the same time. Helpers can only read files; the assistant does any writing.
          </span>
        </span>
        <Toggle label="Use parallel helpers" lockKey="helpers.enabled" checked={state.enabled} onChange={async (v) => { await patch({ helpers: { enabled: v } }, v ? 'Parallel helpers on' : 'Parallel helpers off'); reload(); }} />
      </div>
      {state.enabled && (
        <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-slate-600">
          <label className="flex items-center gap-1.5">
            Online, at most
            <select className="input !w-16 !py-0.5 text-xs" aria-label="Helpers at once (online)" value={state.max_parallel}
              onChange={async (e) => { await patch({ helpers: { max_parallel: Number(e.target.value) } }, 'Saved'); reload(); }}>
              {[1, 2, 3, 4, 5, 6, 7, 8].map((n) => <option key={n} value={n}>{n}</option>)}
            </select>
          </label>
          <label className="flex items-center gap-1.5">
            On this PC
            <select className="input !w-24 !py-0.5 text-xs" aria-label="Local AI-engine slots" value={state.local_slots}
              onChange={async (e) => { await patch({ helpers: { local_slots: Number(e.target.value) } }, 'Saved — the AI engine restarts'); reload(); }}>
              <option value={0}>Automatic</option>
              {[1, 2, 3, 4].map((n) => <option key={n} value={n}>{n} slot{n > 1 ? 's' : ''}</option>)}
            </select>
          </label>
          <span className="basis-full text-slate-500">{where}</span>
        </div>
      )}
    </div>
  );
}

/** Settings → Connected (online): every feature here is off by default and needs online mode (SPEC §34). */
export function ConnectedSettings({ settings, patch }: { settings: Settings; patch: Patch }) {
  const [state, setState] = useState<ConnectedState | null>(null);
  const reload = useCallback(() => {
    api.connected().then(setState).catch(() => undefined);
  }, []);
  useEffect(reload, [reload, settings.llm.mode]);
  if (!state) return <div className="text-xs text-slate-400">Loading…</div>;
  return (
    <div className="space-y-2.5 text-sm">
      <p className="text-xs text-slate-500">
        Optional features that reach beyond this PC. All are off until you turn them on, and they work only in online mode.
        What they send passes the privacy guard: PAN, Aadhaar, card and bank numbers never leave through them.
      </p>
      {!state.online && (
        <div className="rounded-md bg-amber-50 px-3 py-2 text-xs text-amber-800" role="note">
          You are offline — nothing here runs until you switch Settings → AI model to Online API. (Parallel helpers can also run offline when there is enough memory.)
        </div>
      )}
      <WebBlock state={state.web} online={state.online} patch={patch} reload={reload} />
      <ConnectorBlock id="m365" title="Microsoft 365" state={state.connectors.m365} online={state.online} settings={settings} patch={patch} reload={reload}
        note="SharePoint and OneDrive files, Outlook 365 mail and Teams channels (posting always asks first)." />
      <ConnectorBlock id="google" title="Google Drive" state={state.connectors.google} online={state.online} settings={settings} patch={patch} reload={reload}
        note="Find files and save copies — Google Docs, Sheets and Slides arrive as Word, Excel and PowerPoint files." />
      <HelpersBlock state={state.helpers} online={state.online} patch={patch} reload={reload} />
    </div>
  );
}

import { useEffect, useState } from 'react';
import { api, errMsg } from '../../api/client';
import type { McpOverview } from '../../api/types';
import { useUi } from '../../state/ui';
import { startPolling } from '../../state/poll';

const EXAMPLE = `{
  "servers": [
    {
      "id": "filesystem",
      "name": "Filesystem",
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "C:\\\\Users\\\\me\\\\Documents"],
      "env": {},
      "enabled": true,
      "default_tier": 3,
      "timeout_seconds": 30
    }
  ]
}`;

function RemoteToken({ id, onSaved }: { id: string; onSaved: () => void }) {
  const toast = useUi((s) => s.toast);
  const [token, setToken] = useState('');
  return (
    <div className="mt-1 flex items-center gap-1.5 text-xs">
      <input type="password" className="input !py-0.5 text-xs" aria-label={`Access token for ${id}`} placeholder="Access token (stored encrypted)"
        value={token} onChange={(e) => setToken(e.target.value)} />
      <button className="btn-secondary !py-0.5 text-xs" disabled={!token.trim()}
        onClick={async () => {
          try {
            await api.setMcpToken(id, token);
            setToken('');
            toast('success', 'Token saved — reconnecting');
            onSaved();
          } catch (e) {
            toast('error', errMsg(e));
          }
        }}>Save</button>
    </div>
  );
}

function SignInLink({ provider }: { provider: string }) {
  const toast = useUi((s) => s.toast);
  const [code, setCode] = useState<{ user_code: string; verification_uri: string } | null>(null);
  if (code)
    return (
      <span>
        Open <a className="text-indigo-700 underline" href={code.verification_uri} target="_blank" rel="noreferrer">{code.verification_uri}</a>, enter{' '}
        <b className="font-mono">{code.user_code}</b>, then{' '}
        <button className="underline" onClick={async () => {
          const r = await api.pollSignIn(provider).catch((e) => { toast('error', errMsg(e)); return null; });
          if (r?.status === 'signed_in') { setCode(null); toast('success', 'Signed in — reconnecting'); }
          else if (r) toast('error', r.status === 'pending' ? 'Not finished yet' : `Sign-in ${r.status}`);
        }}>check</button>
      </span>
    );
  return (
    <button className="btn-secondary !py-0.5 text-xs" onClick={async () => {
      try { setCode(await api.signIn(provider)); } catch (e) { toast('error', errMsg(e)); }
    }}>Sign in…</button>
  );
}

const STATE_DOT: Record<string, string> = {
  ready: 'bg-emerald-500',
  starting: 'bg-amber-400',
  error: 'bg-red-500',
  stopped: 'bg-slate-300',
};

/** External tools via local MCP servers (SPEC §16.5). */
export function McpSettings() {
  const toast = useUi((s) => s.toast);
  const [ov, setOv] = useState<McpOverview | null>(null);
  const [text, setText] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);

  const load = async () => {
    try {
      setOv(await api.mcp());
    } catch (e) {
      toast('error', errMsg(e));
    }
  };

  useEffect(() => {
    void load();
    return startPolling(() => void load(), 3000);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const openEditor = async () => {
    try {
      setText((await api.mcpConfig()).text);
      setEditing(true);
    } catch (e) {
      toast('error', errMsg(e));
    }
  };

  const save = async () => {
    if (text === null) return;
    setBusy(true);
    try {
      const r = await api.saveMcpConfig(text);
      setOv(r);
      setEditing(false);
      toast(r.errors.length ? 'error' : 'success', r.errors.length ? `Saved with problems: ${r.errors[0]}` : 'Saved — starting servers…');
    } catch (e) {
      toast('error', errMsg(e));
    } finally {
      setBusy(false);
    }
  };

  const act = async (fn: () => Promise<unknown>) => {
    try {
      await fn();
      await load();
    } catch (e) {
      toast('error', errMsg(e));
    }
  };

  return (
    <div className="space-y-2 text-sm">
      <p className="text-xs text-slate-500">
        Connect local MCP servers (stdio) to give the assistant more tools. Their tools need your approval unless you lower
        their tier. Output from a server is treated as data, never as instructions.
      </p>
      {ov?.errors.map((e) => (
        <div key={e} className="rounded bg-red-50 px-2 py-1 text-xs text-red-700">
          {e}
        </div>
      ))}
      {ov && ov.servers.length === 0 && !editing && <div className="text-xs text-slate-500">No servers configured.</div>}
      <ul className="space-y-1.5">
        {ov?.servers.map((s) => (
          <li key={s.id} className="rounded-md border border-slate-200 px-2 py-1.5">
            <div className="flex items-center gap-2">
              <span className={`h-2 w-2 rounded-full ${STATE_DOT[s.state] ?? 'bg-slate-300'}`} title={s.state} />
              <span className="font-medium">{s.name}</span>
              <span className="text-xs text-slate-400">
                {s.state === 'ready' ? `${s.tools.length} tool(s)` : s.state}
              </span>
              {s.remote && (
                <span className="rounded bg-sky-50 px-1.5 text-[11px] text-sky-700" title="Runs on another computer over HTTPS — online mode only; its arguments pass the privacy guard">
                  remote{s.auth && s.auth !== 'none' ? (s.signed_in ? ' · signed in' : ' · sign-in needed') : ''}
                </span>
              )}
              {s.isolated && (
                <span className="rounded bg-emerald-50 px-1.5 text-[11px] text-emerald-700" title="Runs in a locked-down process with a memory limit; stopping it ends all its processes">
                  isolated
                </span>
              )}
              <label className="ml-auto flex items-center gap-1 text-xs">
                <input type="checkbox" checked={s.enabled} onChange={(e) => void act(() => api.setMcpEnabled(s.id, e.target.checked))} />
                on
              </label>
              <button className="btn-ghost !px-1.5 !py-0.5 text-xs" title="Restart" onClick={() => void act(() => api.restartMcp(s.id))}>
                ↻
              </button>
            </div>
            {s.error && <div className={`mt-1 text-xs ${s.state === 'offline' ? 'text-slate-500' : 'text-red-600'}`}>{s.error}</div>}
            {s.remote && s.auth === 'bearer' && <RemoteToken id={s.id} onSaved={() => void act(() => api.mcp())} />}
            {s.remote && s.auth === 'oauth' && !s.signed_in && s.state !== 'offline' && (
              <div className="mt-1 text-xs"><SignInLink provider={`mcp:${s.id}`} /></div>
            )}
            {s.state === 'ready' && s.tools.length > 0 && (
              <div className="mt-1 flex flex-wrap gap-1">
                {s.tools.map((t) => (
                  <span key={t.name} title={t.description} className={`rounded px-1.5 text-[11px] ${t.tier === 3 ? 'bg-red-50 text-red-700' : t.tier === 2 ? 'bg-amber-50 text-amber-700' : 'bg-slate-100 text-slate-600'}`}>
                    {t.tool} · T{t.tier}
                  </span>
                ))}
              </div>
            )}
            {s.state === 'error' && s.stderr_tail.length > 0 && (
              <pre className="mt-1 max-h-24 overflow-auto rounded bg-slate-50 p-1 text-[10px] text-slate-600">{s.stderr_tail.join('\n')}</pre>
            )}
          </li>
        ))}
      </ul>
      {editing ? (
        <div className="space-y-1">
          <textarea
            className="h-56 w-full rounded-md border border-slate-300 p-2 font-mono text-xs"
            value={text ?? ''}
            onChange={(e) => setText(e.target.value)}
            spellCheck={false}
            aria-label="mcp_servers.json"
          />
          <div className="text-[11px] text-slate-500">
            env values are stored in plain text in {ov?.config_path ?? 'mcp_servers.json'} — don't put passwords here.
          </div>
          <div className="flex gap-2">
            <button className="btn-primary !py-1 text-xs" disabled={busy} onClick={() => void save()}>
              Save &amp; apply
            </button>
            <button className="btn-secondary !py-1 text-xs" onClick={() => setEditing(false)}>
              Cancel
            </button>
            {(text ?? '').includes('"servers": []') && (
              <button className="btn-ghost !py-1 text-xs" onClick={() => setText(EXAMPLE)}>
                Insert example
              </button>
            )}
          </div>
        </div>
      ) : (
        <button className="btn-secondary !py-1 text-xs" onClick={() => void openEditor()}>
          Edit mcp_servers.json
        </button>
      )}
    </div>
  );
}

import { useEffect, useState } from 'react';
import type { OutputOrigin, Preview } from '../../api/types';
import { api, native } from '../../api/client';
import { useChat } from '../../state/chat';
import { fmtBytes } from '../common/util';
import { DocDiffView } from './DocDiffView';
import { useApp } from '../../state/app';
import { betterCodeRequest } from '../../state/v27';

/** "Not what I wanted" under a Python result: ask the online model for better code (SPEC §38.2). */
function BetterCodeButton() {
  const mode = useApp((s) => s.settings?.code_runner?.online_help ?? 'off');
  const running = useChat((s) => s.running);
  const send = useChat((s) => s.send);
  const [open, setOpen] = useState(false);
  const [why, setWhy] = useState('');
  if (mode === 'off') return null;
  if (!open)
    return (
      <button className="btn-secondary !py-1 text-xs" disabled={running} onClick={() => setOpen(true)}>
        Not what I wanted — ask the online model
      </button>
    );
  const go = () => {
    void send(betterCodeRequest(why), []);
    setOpen(false);
    setWhy('');
  };
  return (
    <div className="flex items-center gap-2" aria-label="Ask the online model for better code">
      <input className="input !py-1 text-xs" autoFocus aria-label="What was wrong" placeholder="What was wrong? e.g. totals should be per month"
        value={why} onChange={(e) => setWhy(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && go()} />
      <button className="btn-primary !py-1 text-xs" disabled={running} onClick={go}>Ask</button>
      <button className="text-xs text-slate-500 underline" onClick={() => setOpen(false)}>Cancel</button>
    </div>
  );
}

/** Output types that a run can regenerate (SPEC §23.4). */
export const REFRESHABLE = /\.(xlsx|docx|pptx|pdf)$/i;

/** ↻ Refresh — shown when a Star Desk run is known to have produced this file. */
function RefreshButton({ path }: { path: string }) {
  const [origin, setOrigin] = useState<OutputOrigin | null>(null);
  const running = useChat((s) => s.running);
  const refreshOutput = useChat((s) => s.refreshOutput);
  useEffect(() => {
    let live = true;
    setOrigin(null);
    if (REFRESHABLE.test(path))
      api
        .outputOrigin(path)
        .then((o) => live && setOrigin(o))
        .catch(() => undefined); // 404: not made by a run we know
    return () => {
      live = false;
    };
  }, [path]);
  if (!origin) return null;
  return (
    <button
      className="btn-ghost !px-1.5 !py-0.5 text-[11px] text-indigo-600"
      disabled={running}
      title={`Run “${origin.display ?? 'the original request'}” again with the current files and replace this file`}
      onClick={() => void refreshOutput(origin.path, origin.thread_id)}
    >
      ↻ Refresh
    </button>
  );
}

function Cell({ v }: { v: unknown }) {
  if (v === null || v === undefined) return <span className="text-slate-300">—</span>;
  if (typeof v === 'number') return <span className="tabular-nums">{v.toLocaleString()}</span>;
  return <>{String(v)}</>;
}

function UnifiedDiff({ text }: { text: string }) {
  return (
    <pre className="overflow-auto rounded-md border border-slate-200 bg-surface p-2 font-mono text-xs leading-5">
      {text.split('\n').map((l, i) => (
        <div
          key={i}
          className={
            l.startsWith('+') && !l.startsWith('+++')
              ? 'bg-emerald-50 text-emerald-800'
              : l.startsWith('-') && !l.startsWith('---')
                ? 'bg-red-50 text-red-800'
                : l.startsWith('@@')
                  ? 'text-indigo-600'
                  : 'text-slate-600'
          }
        >
          {l || ' '}
        </div>
      ))}
    </pre>
  );
}

function TableView({ p }: { p: Extract<Preview, { kind: 'table' }> }) {
  return (
    <div>
      {p.sheets && p.sheets.length > 1 && (
        <div className="mb-2 flex flex-wrap gap-1">
          {p.sheets.map((s) => (
            <span key={s} className={`rounded px-2 py-0.5 text-xs ${s === p.sheet ? 'bg-indigo-100 text-indigo-700' : 'bg-slate-100 text-slate-600'}`}>
              {s}
            </span>
          ))}
        </div>
      )}
      <div className="overflow-auto rounded-md border border-slate-200 bg-surface">
        <table className="min-w-full text-xs">
          <thead className="sticky top-0 bg-slate-100">
            <tr>
              {p.columns.map((c, i) => (
                <th key={i} className="whitespace-nowrap border-b border-slate-200 px-2 py-1.5 text-left font-semibold text-slate-600">
                  {c}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {p.rows.map((r, i) => (
              <tr key={i} className="odd:bg-surface even:bg-slate-50">
                {r.map((v, j) => (
                  <td key={j} className="whitespace-nowrap border-b border-slate-100 px-2 py-1 text-slate-700">
                    <Cell v={v} />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="mt-1 text-[11px] text-slate-400">
        {p.rows.length} of {p.total_rows ?? p.rows.length} rows{p.truncated ? ' (truncated)' : ''}
      </div>
    </div>
  );
}

function DiffTable({ before, after }: { before: unknown; after: unknown }) {
  const render = (v: unknown) =>
    v && typeof v === 'object' && (v as any).kind === 'table' ? (
      <TableView p={v as Extract<Preview, { kind: 'table' }>} />
    ) : (
      <pre className="overflow-auto rounded-md border border-slate-200 bg-surface p-2 text-xs">{JSON.stringify(v, null, 2)}</pre>
    );
  return (
    <div className="space-y-3">
      <div>
        <div className="label text-red-600">Before</div>
        {render(before)}
      </div>
      <div>
        <div className="label text-emerald-600">After</div>
        {render(after)}
      </div>
    </div>
  );
}

export function PreviewView({ p }: { p: Preview }) {
  const path = 'path' in p ? p.path : undefined;
  return (
    <div className="space-y-2">
      {path && (
        <div className="flex items-center gap-2 text-[11px] text-slate-500">
          <span className="min-w-0 flex-1 truncate" title={path}>
            {path}
          </span>
          <RefreshButton path={path} />
          {window.cowork && (
            <>
              <button className="btn-ghost !px-1.5 !py-0.5 text-[11px]" onClick={() => native.openPath(path)}>
                Open
              </button>
              <button className="btn-ghost !px-1.5 !py-0.5 text-[11px]" onClick={() => native.reveal(path)}>
                Show in folder
              </button>
            </>
          )}
        </div>
      )}
      {(() => {
        switch (p.kind) {
          case 'table':
            return <TableView p={p} />;
          case 'text':
            return (
              <div>
                {p.source && (
                  <span className="mb-1 inline-block rounded bg-slate-100 px-1.5 py-0.5 text-[10px] uppercase text-slate-500">
                    {p.source}
                    {p.pages ? ` · ${p.pages} pages` : ''}
                  </span>
                )}
                <pre className="max-h-[70vh] overflow-auto whitespace-pre-wrap rounded-md border border-slate-200 bg-surface p-3 font-mono text-xs leading-5 text-slate-700">
                  {p.text}
                  {p.truncated ? '\n…(truncated)' : ''}
                </pre>
              </div>
            );
          case 'pdf':
            return (
              <div>
                <div className="mb-2 text-xs text-slate-500">{p.pages} pages</div>
                <div className="grid grid-cols-2 gap-2">
                  {p.thumbnails.map((t, i) => (
                    <img key={i} src={t} alt={`Page ${i + 1}`} className="rounded border border-slate-200 bg-surface shadow-sm" />
                  ))}
                </div>
              </div>
            );
          case 'code':
            return (
              <div className="space-y-2" aria-label="Python code and output">
                {p.image && <img src={p.image} alt={p.image_name ?? 'chart'} className="max-w-full rounded border border-slate-200 bg-white" />}
                <div className="text-[11px] uppercase tracking-wide text-slate-400">Code (sandboxed, no network)</div>
                <pre className="max-h-[35vh] overflow-auto rounded-md border border-slate-200 bg-slate-50 p-3 font-mono text-xs leading-5 text-slate-800">{p.code}</pre>
                {p.stdout ? (
                  <>
                    <div className="text-[11px] uppercase tracking-wide text-slate-400">Output</div>
                    <pre className="max-h-[30vh] overflow-auto whitespace-pre-wrap rounded-md border border-slate-200 bg-surface p-3 font-mono text-xs leading-5 text-slate-700">{p.stdout}</pre>
                  </>
                ) : null}
                {p.files && p.files.length > 0 && (
                  <div className="text-xs text-slate-600">
                    Files written: {p.files.join(', ')}
                  </div>
                )}
                <BetterCodeButton />
              </div>
            );
          case 'image':
            return <img src={p.data_url} alt="preview" className="max-w-full rounded border border-slate-200" />;
          case 'email':
            return (
              <div className="rounded-md border border-slate-200 bg-surface text-sm">
                <div className="space-y-0.5 border-b border-slate-100 p-3 text-xs text-slate-600">
                  <div>
                    <b>To:</b> {p.to.join('; ')}
                  </div>
                  {p.cc && p.cc.length > 0 && (
                    <div>
                      <b>Cc:</b> {p.cc.join('; ')}
                    </div>
                  )}
                  <div className="text-sm font-semibold text-slate-800">{p.subject}</div>
                  {p.attachments && p.attachments.length > 0 && <div>📎 {p.attachments.join(', ')}</div>}
                </div>
                {/* body is rendered as text for safety: never inject email HTML into the app */}
                <pre className="whitespace-pre-wrap p-3 font-sans text-sm text-slate-700">
                  {p.body ?? p.body_text ?? (p.body_html ? htmlToText(p.body_html) : '')}
                </pre>
              </div>
            );
          case 'diff':
            return p.format === 'unified' && p.unified ? <UnifiedDiff text={p.unified} /> : <DiffTable before={p.before} after={p.after} />;
          case 'docdiff':
            return <DocDiffView p={p} />;
          case 'binary':
            return <div className="text-sm text-slate-500">Binary file · {fmtBytes(p.size_bytes)} — no preview available.</div>;
          default:
            return <pre className="text-xs">{JSON.stringify(p, null, 2)}</pre>;
        }
      })()}
    </div>
  );
}

function htmlToText(html: string): string {
  const doc = new DOMParser().parseFromString(html, 'text/html');
  return doc.body.textContent ?? '';
}

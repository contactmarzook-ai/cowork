import { useEffect, useState } from 'react';
import { api, errMsg, native } from '../../api/client';
import type { ThreadSummary, TreeNode, Workspace } from '../../api/types';
import { useApp } from '../../state/app';
import { useChat } from '../../state/chat';
import { ragLabel, useRag } from '../../state/rag';
import { useUi } from '../../state/ui';
import { Spinner } from '../common/Spinner';
import { SchedulesSection } from '../schedules/SchedulesSection';
import { FlowsSection } from '../flows/FlowsSection';
import { useFlows } from '../../state/flows';
import { SkillsSection } from '../skills/SkillsSection';
import { fileIcon, fmtBytes } from '../common/util';
import { ProjectsSection } from '../projects/ProjectsSection';

function joinPath(root: string, rel: string): string {
  if (!rel) return root;
  const sep = root.includes('\\') ? '\\' : '/';
  return root.replace(/[\\/]+$/, '') + sep + rel.replace(/[\\/]/g, sep);
}

function TreeLevel({ ws, rel, depth, filter }: { ws: Workspace; rel: string; depth: number; filter: string }) {
  const [nodes, setNodes] = useState<TreeNode[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const version = useUi((s) => s.historyVersion);

  useEffect(() => {
    let alive = true;
    api
      .tree(ws.id, rel, 1)
      .then((n) => alive && setNodes(n))
      .catch((e) => alive && setError(errMsg(e)));
    return () => {
      alive = false;
    };
  }, [ws.id, rel, version]);

  if (error) return <div className="py-1 text-xs text-red-500" style={{ paddingLeft: depth * 12 + 8 }}>{error}</div>;
  if (!nodes)
    return (
      <div className="py-1" style={{ paddingLeft: depth * 12 + 8 }}>
        <Spinner className="h-3 w-3" />
      </div>
    );
  const f = filter.trim().toLowerCase();
  const shown = f ? nodes.filter((n) => n.type === 'dir' || n.name.toLowerCase().includes(f)) : nodes;
  if (!shown.length) return <div className="py-0.5 text-[11px] text-slate-400" style={{ paddingLeft: depth * 12 + 24 }}>Empty</div>;
  return (
    <ul>
      {shown.map((n) => (
        <TreeItem key={n.rel_path} ws={ws} node={n} depth={depth} filter={filter} />
      ))}
    </ul>
  );
}

function TreeItem({ ws, node, depth, filter }: { ws: Workspace; node: TreeNode; depth: number; filter: string }) {
  const [open, setOpen] = useState(false);
  const addContext = useUi((s) => s.addContext);
  const setPreview = useUi((s) => s.setPreview);
  const setLoading = useUi((s) => s.setPreviewLoading);
  const toast = useUi((s) => s.toast);
  const abs = joinPath(ws.path, node.rel_path);
  const isDir = node.type === 'dir';

  const click = async () => {
    if (isDir) {
      setOpen(!open);
      return;
    }
    setLoading(true);
    try {
      setPreview(await api.preview(abs), node.name);
    } catch (e) {
      setLoading(false);
      toast('error', errMsg(e));
    }
  };

  return (
    <li>
      <div
        className="group flex cursor-pointer items-center gap-1 rounded py-0.5 pr-1 text-[13px] text-slate-700 hover:bg-slate-200/60"
        style={{ paddingLeft: depth * 12 + 4 }}
        onClick={click}
        onDoubleClick={() => !isDir && native.openPath(abs)}
        draggable
        onDragStart={(e) => e.dataTransfer.setData('application/x-cowork-path', abs)}
        title={`${abs}${node.size ? `\n${fmtBytes(node.size)}` : ''}`}
      >
        <span className="w-3 text-[10px] text-slate-400">{isDir ? (open ? '▾' : '▸') : ''}</span>
        <span className="text-xs">{fileIcon(node.name, isDir)}</span>
        <span className="min-w-0 flex-1 truncate">{node.name}</span>
        <button
          className="hidden rounded px-1 text-xs text-indigo-600 hover:bg-indigo-100 group-hover:block"
          title="Add as context"
          onClick={(e) => {
            e.stopPropagation();
            addContext([abs]);
          }}
        >
          +
        </button>
      </div>
      {isDir && open && <TreeLevel ws={ws} rel={node.rel_path} depth={depth + 1} filter={filter} />}
    </li>
  );
}

function WorkspaceNode({ ws, filter }: { ws: Workspace; filter: string }) {
  const [open, setOpen] = useState(true);
  const addContext = useUi((s) => s.addContext);
  const rag = useRag((s) => s.status?.workspaces[ws.id]);
  const index = useRag((s) => s.index);
  const label = ragLabel(rag);
  const indexing = rag?.state === 'indexing' || rag?.state === 'queued';
  return (
    <div className="mb-1">
      <div className="group flex items-center gap-1 rounded px-1 py-1 text-sm font-medium text-slate-800 hover:bg-slate-200/60">
        <button className="flex min-w-0 flex-1 items-center gap-1.5 text-left" onClick={() => setOpen(!open)} title={ws.path}>
          <span className="w-3 text-[10px] text-slate-400">{open ? '▾' : '▸'}</span>
          <span>{ws.kind === 'onedrive' ? '☁️' : '🗂️'}</span>
          <span className="truncate">{ws.label}</span>
          {!ws.exists && <span className="text-[10px] text-red-500">missing</span>}
        </button>
        {ws.exists && !indexing && (
          <button
            className="hidden rounded px-1 text-xs text-slate-500 hover:bg-indigo-100 group-hover:block"
            title={rag?.enabled ? 'Update the search index (only changed files are read)' : 'Index workspace — lets the assistant search these documents by meaning, offline'}
            aria-label={`${rag?.enabled ? 'Re-index' : 'Index'} ${ws.label}`}
            onClick={() => void index(ws.id)}
          >
            🔍
          </button>
        )}
        <button className="hidden rounded px-1 text-xs text-indigo-600 hover:bg-indigo-100 group-hover:block" title="Add folder as context" onClick={() => addContext([ws.path])}>
          +
        </button>
      </div>
      {label && (
        <div
          className={`-mt-0.5 pb-0.5 pl-9 text-[10px] ${rag?.state === 'error' ? 'text-red-500' : 'text-slate-400'}`}
          title={rag?.failed?.length ? `Could not read:\n${rag.failed.join('\n')}` : rag?.current ?? undefined}
        >
          🔍 {label}
        </div>
      )}
      {open && ws.exists && <TreeLevel ws={ws} rel="" depth={1} filter={filter} />}
    </div>
  );
}

/** Chats list with search (title + message text) and 📌 pinning. */
function ChatsSection() {
  const threads = useChat((s) => s.threads);
  const threadId = useChat((s) => s.threadId);
  const openThread = useChat((s) => s.openThread);
  const newThread = useChat((s) => s.newThread);
  const refreshThreads = useChat((s) => s.refreshThreads);
  const toast = useUi((s) => s.toast);
  const [query, setQuery] = useState('');
  const [found, setFound] = useState<ThreadSummary[] | null>(null);

  useEffect(() => {
    void refreshThreads();
  }, [refreshThreads]);

  useEffect(() => {
    const qq = query.trim();
    if (!qq) {
      setFound(null);
      return;
    }
    let alive = true;
    const t = setTimeout(() => {
      api
        .threads(qq)
        .then((r) => alive && setFound(r))
        .catch(() => alive && setFound([]));
    }, 200);
    return () => {
      alive = false;
      clearTimeout(t);
    };
  }, [query, threads]);

  const pin = async (t: ThreadSummary) => {
    try {
      await api.patchThread(t.thread_id, { pinned: !t.pinned });
      await refreshThreads();
    } catch (e) {
      toast('error', errMsg(e));
    }
  };

  const shown = found ?? threads;
  return (
    <>
      <div className="flex items-center justify-between border-t border-slate-200 pr-2">
        <div className="pane-title">Chats</div>
        <button
          className="btn-ghost !px-1.5 !py-0.5 text-xs"
          onClick={() => {
            useFlows.getState().close();
            newThread();
          }}
        >
          + New chat
        </button>
      </div>
      {(threads.length > 0 || query) && (
        <div className="px-2 pb-1">
          <input
            className="input !py-1 text-xs"
            placeholder="Search chats…"
            aria-label="Search chats"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => e.key === 'Escape' && setQuery('')}
          />
        </div>
      )}
      <ul className="max-h-48 overflow-auto px-1 pb-2" aria-label="Chats">
        {shown.length === 0 && <li className="px-3 py-1 text-xs text-slate-400">{found ? 'No chats match' : 'No chats yet'}</li>}
        {shown.map((t) => (
          <li key={t.thread_id} className="group flex items-center">
            <button
              className={`min-w-0 flex-1 truncate rounded px-2 py-1 text-left text-[13px] ${
                t.thread_id === threadId ? 'bg-slate-200/70 text-slate-900' : 'text-slate-700 hover:bg-slate-200/60'
              }`}
              onClick={() => {
                useFlows.getState().close();
                void openThread(t.thread_id);
              }}
              title={t.title}
            >
              {t.pinned && <span className="mr-1 text-[11px]">📌</span>}
              {t.title || 'Untitled'}
            </button>
            <button
              className={`shrink-0 rounded px-1 text-[11px] hover:bg-slate-300/60 ${t.pinned ? 'text-indigo-600' : 'hidden text-slate-400 group-hover:block'}`}
              title={t.pinned ? 'Unpin' : 'Pin to top'}
              aria-label={`${t.pinned ? 'Unpin' : 'Pin'} ${t.title || 'chat'}`}
              onClick={() => void pin(t)}
            >
              {t.pinned ? '✕' : '📌'}
            </button>
          </li>
        ))}
      </ul>
    </>
  );
}

export function LeftPane() {
  const refreshRag = useRag((s) => s.refresh);
  useEffect(() => {
    void refreshRag();
  }, [refreshRag]);
  const workspaces = useApp((s) => s.workspaces);
  const refreshWorkspaces = useApp((s) => s.refreshWorkspaces);
  const contextFiles = useUi((s) => s.contextFiles);
  const addContext = useUi((s) => s.addContext);
  const toast = useUi((s) => s.toast);
  const [filter, setFilter] = useState('');
  const [dragOver, setDragOver] = useState(false);

  const addFolder = async () => {
    const paths = await native.pickFolder();
    for (const p of paths) {
      try {
        await api.addWorkspace(p);
      } catch (e) {
        toast('error', `${p}: ${errMsg(e)}`);
      }
    }
    await refreshWorkspaces();
  };

  return (
    <div className="flex h-full flex-col bg-slate-50">
      <div className="flex items-center justify-between pr-2">
        <div className="pane-title">Workspaces</div>
        <button className="btn-ghost !px-1.5 !py-0.5 text-xs" onClick={addFolder} title="Approve another folder">
          + Folder
        </button>
      </div>
      <div className="px-2 pb-2">
        <input className="input !py-1 text-xs" placeholder="Filter files…" value={filter} onChange={(e) => setFilter(e.target.value)} />
      </div>
      <div className="min-h-0 flex-1 overflow-auto px-1">
        {workspaces.length === 0 ? (
          <div className="px-3 py-4 text-xs text-slate-500">No approved folders yet. Add one to let the assistant work there.</div>
        ) : (
          workspaces.map((ws) => <WorkspaceNode key={ws.id} ws={ws} filter={filter} />)
        )}
      </div>

      <div
        className={`mx-2 my-2 rounded-lg border-2 border-dashed px-3 py-3 text-center text-xs transition ${
          dragOver ? 'border-indigo-400 bg-indigo-50 text-indigo-700' : 'border-slate-300 text-slate-500'
        }`}
        onDragOver={(e) => {
          e.preventDefault();
          setDragOver(true);
        }}
        onDragLeave={() => setDragOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          e.stopPropagation();
          setDragOver(false);
          const internal = e.dataTransfer.getData('application/x-cowork-path');
          const paths = internal ? [internal] : Array.from(e.dataTransfer.files).map((f) => native.pathForFile(f));
          addContext(paths.filter(Boolean));
        }}
      >
        Drop files or folders here to add context
        {contextFiles.length > 0 && <div className="mt-1 font-medium text-indigo-600">{contextFiles.length} in context</div>}
      </div>

      <ProjectsSection />
      <SkillsSection />
      <FlowsSection />
      <SchedulesSection />

      <ChatsSection />
    </div>
  );
}

import { useEffect } from 'react';
import { api, native } from './api/client';
import type { AppNotification } from './api/types';
import { ChatView } from './components/center/ChatView';
import { FlowEditor } from './components/flows/FlowEditor';
import { Spinner } from './components/common/Spinner';
import { Toasts } from './components/common/Toasts';
import { Header } from './components/layout/Header';
import { LeftPane } from './components/left/LeftPane';
import { Wizard } from './components/onboarding/Wizard';
import { RightPane } from './components/right/RightPane';
import { SettingsDrawer } from './components/settings/SettingsDrawer';
import { ScheduleModal } from './components/schedules/ScheduleModal';
import { HotFolderModal } from './components/schedules/HotFolderModal';
import { EmailTriggerModal } from './components/schedules/EmailTriggerModal';
import { SkillEditorModal, SkillRunModal } from './components/skills/SkillModals';
import { StarMark } from './components/common/StarMark';
import { useApp } from './state/app';
import { useChat } from './state/chat';
import { useFlows } from './state/flows';
import { summarizeRecording } from './state/meeting';
import { useSchedules } from './state/schedules';
import { useUi } from './state/ui';
import { ProjectModal } from './components/projects/ProjectModal';

function Starting() {
  const status = useApp((s) => s.backendStatus);
  const error = useApp((s) => s.connectError);
  return (
    <div className="flex h-full flex-col items-center justify-center gap-3 bg-slate-50">
      <StarMark size={56} title="Star Desk" />
      <div className="flex items-center gap-2 text-sm text-slate-600">
        {!error && <Spinner />}
        {error ? 'Could not start the local engine' : status === 'crashed' ? 'Restarting engine…' : 'Starting engine…'}
      </div>
      {error && (
        <div className="max-w-md text-center text-xs text-slate-500">
          {error}
          {window.cowork && (
            <div className="mt-3">
              <button className="btn-secondary" onClick={() => void window.cowork?.restartBackend()}>
                Try again
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export default function App() {
  const init = useApp((s) => s.init);
  const connected = useApp((s) => s.connected);
  const onboarding = useApp((s) => s.onboardingCompleted);
  const setBackendStatus = useApp((s) => s.setBackendStatus);
  const backendStatus = useApp((s) => s.backendStatus);
  const addContext = useUi((s) => s.addContext);
  const flowOpen = useFlows((s) => s.draft !== null);

  // "Expand in Full App" from the Quick-Prompt bar
  useEffect(() => window.cowork?.onOpenThread?.((id) => void useChat.getState().openThread(id)), []);
  // Auto-MoM: Stop & Summarize (pill, header, tray, hotkey) hands the recording to the minutes skill (SPEC §26.3)
  useEffect(() => window.cowork?.meeting?.onSummarize((sid) => void summarizeRecording(sid)), []);

  useEffect(() => {
    const off = window.cowork?.onBackendStatus(setBackendStatus);
    void init();
    return () => off?.();
  }, [init, setBackendStatus]);

  // v1.5: live notifications (scheduled runs paused for approval, failures) → toast + refresh lists
  useEffect(() => {
    if (!connected) return;
    const ab = new AbortController();
    let stopped = false;
    const onEvent = (event: string, data: AppNotification) => {
      if (event !== 'notification') return;
      useUi.getState().toast(data.kind === 'failed' ? 'error' : 'info', `${data.title}: ${data.body}`);
      void useSchedules.getState().refresh();
      void useChat.getState().refreshThreads();
      void window.cowork?.schedulesChanged?.();
    };
    const loop = async () => {
      while (!stopped) {
        try {
          await api.events(onEvent, ab.signal);
        } catch {
          /* engine restarting */
        }
        if (!stopped) await new Promise((r) => setTimeout(r, 3000));
      }
    };
    void loop();
    const offTray = window.cowork?.onSchedulesChanged?.(() => void useSchedules.getState().refresh());
    return () => {
      stopped = true;
      ab.abort();
      offTray?.();
    };
  }, [connected]);

  // Global file drop → context pills.
  useEffect(() => {
    const over = (e: DragEvent) => e.preventDefault();
    const drop = (e: DragEvent) => {
      e.preventDefault();
      if (!e.dataTransfer) return;
      const internal = e.dataTransfer.getData('application/x-cowork-path');
      const paths = internal ? [internal] : Array.from(e.dataTransfer.files).map((f) => native.pathForFile(f));
      addContext(paths.filter(Boolean));
    };
    window.addEventListener('dragover', over);
    window.addEventListener('drop', drop);
    return () => {
      window.removeEventListener('dragover', over);
      window.removeEventListener('drop', drop);
    };
  }, [addContext]);

  if (!connected || onboarding === null) return <Starting />;
  if (!onboarding)
    return (
      <>
        <Wizard />
        <Toasts />
      </>
    );

  return (
    <div className="flex h-full flex-col">
      <Header />
      {backendStatus === 'crashed' && (
        <div className="bg-amber-100 px-4 py-1.5 text-center text-xs text-amber-800">The local engine stopped — restarting automatically…</div>
      )}
      <div className="grid min-h-0 flex-1 grid-cols-[260px_minmax(0,1fr)_minmax(320px,32%)]">
        <aside className="min-h-0 border-r border-slate-200">
          <LeftPane />
        </aside>
        <main className="min-h-0 bg-surface">
          {flowOpen ? <FlowEditor /> : <ChatView />}
        </main>
        <aside className="min-h-0 border-l border-slate-200">
          <RightPane />
        </aside>
      </div>
      <SettingsDrawer />
      <SkillRunModal />
      <SkillEditorModal />
      <ScheduleModal />
      <HotFolderModal />
      <ProjectModal />
      <EmailTriggerModal />
      <Toasts />
    </div>
  );
}

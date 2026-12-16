import { readSse } from './sse';
import type {
  TeamReportState,
  TeamsChatOption,
  TeamsChatState,
  ModelRecommendation,
  PolicyState,
  QualityStatus,
  UpdateListing,
  UpdatePackage,
  FirstRunState,
  FirstTask,
  MemorySuggestion,
  Project,
  ApprovalPayload,
  BackendStatus,
  HistoryEntry,
  Health,
  LiveOfficeContext,
  McpOverview,
  ConnectedState,
  DeviceCode,
  SignInPoll,
  MeetingDevices,
  MeetingSession,
  Flow,
  FlowMode,
  FlowSummary,
  FlowTool,
  VisualState,
  McpServer,
  OfficeActive,
  ModelInfo,
  ModelsResponse,
  PiiDecision,
  SpeechModels,
  OnboardingDetect,
  OnboardingStatus,
  Preview,
  Provider,
  Settings,
  Skill,
  WorkspaceMemory,
  TestLlmResult,
  ThreadDetail,
  ThreadSummary,
  Schedule,
  ScheduleInput,
  SchedulerState,
  AppNotification,
  RagStatus,
  BrandKit,
  TreeNode,
  Workspace,
  HotFolder,
  HotFolderInput,
  EmailTrigger,
  Deliverable,
  EmailTriggerInput,
  EmailTriggerStatus,
  OutputOrigin,
  PackExportInput,
  PackInstallResult,
  PackManifest,
  PackPreview,
  AuditFilters,
  AuditPage,
  DoctorReport,
  EngineStats,
  RunDetail,
} from './types';

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details?: unknown,
  ) {
    super(message);
  }
}

interface Conn {
  baseUrl: string;
  token: string;
}

let conn: Conn | null = null;

export const isElectron = (): boolean => typeof window !== 'undefined' && !!window.cowork;

export async function resolveConnection(): Promise<Conn & { status: BackendStatus }> {
  if (window.cowork) {
    const b = await window.cowork.getBackend();
    conn = { baseUrl: b.baseUrl, token: b.token };
    return b;
  }
  conn = {
    baseUrl: (import.meta.env.VITE_BACKEND_URL as string | undefined) ?? 'http://127.0.0.1:8765',
    token: (import.meta.env.VITE_COWORK_TOKEN as string | undefined) ?? 'dev-token',
  };
  return { ...conn, status: 'starting' };
}

function c(): Conn {
  if (!conn) throw new ApiError(0, 'NOT_CONNECTED', 'Backend connection not initialised');
  return conn;
}

async function toError(res: Response): Promise<ApiError> {
  let code = `HTTP_${res.status}`;
  let message = res.statusText || 'Request failed';
  let details: unknown;
  try {
    const body = await res.json();
    if (body?.error) {
      code = body.error.code ?? code;
      message = body.error.message ?? message;
      details = body.error.details;
    } else if (body?.detail) {
      message = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail);
    }
  } catch {
    /* non-JSON */
  }
  return new ApiError(res.status, code, message, details);
}

async function request<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const { baseUrl, token } = c();
  let res: Response;
  try {
    res = await fetch(baseUrl + path, {
      method,
      headers: {
        'X-Cowork-Token': token,
        ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
      },
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal,
    });
  } catch (err) {
    throw new ApiError(0, 'NETWORK', `Cannot reach the local engine (${String((err as Error).message ?? err)})`);
  }
  if (!res.ok) throw await toError(res);
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  return (text ? JSON.parse(text) : undefined) as T;
}

/** Raw bytes up (voice dictation, SPEC §33.2). */
async function postBlob<T>(path: string, blob: Blob): Promise<T> {
  const { baseUrl, token } = c();
  let res: Response;
  try {
    res = await fetch(baseUrl + path, {
      method: 'POST',
      headers: { 'X-Cowork-Token': token, 'Content-Type': blob.type || 'audio/webm' },
      body: blob,
    });
  } catch (err) {
    throw new ApiError(0, 'NETWORK', `Cannot reach the local engine (${String((err as Error).message ?? err)})`);
  }
  if (!res.ok) throw await toError(res);
  return (await res.json()) as T;
}

/** A download (blob) plus the response headers — audit exports and the support bundle. */
async function fetchBlob(method: string, path: string): Promise<{ blob: Blob; headers: Headers }> {
  const { baseUrl, token } = c();
  let res: Response;
  try {
    res = await fetch(baseUrl + path, { method, headers: { 'X-Cowork-Token': token } });
  } catch (err) {
    throw new ApiError(0, 'NETWORK', `Cannot reach the local engine (${String((err as Error).message ?? err)})`);
  }
  if (!res.ok) throw await toError(res);
  return { blob: await res.blob(), headers: res.headers };
}

async function stream(
  method: string,
  path: string,
  body: unknown,
  onEvent: (event: string, data: any) => void,
  signal?: AbortSignal,
  onResponse?: (res: Response) => void,
): Promise<void> {
  const { baseUrl, token } = c();
  const res = await fetch(baseUrl + path, {
    method,
    headers: {
      'X-Cowork-Token': token,
      Accept: 'text/event-stream',
      ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
    signal,
  });
  if (!res.ok) throw await toError(res);
  onResponse?.(res);
  await readSse(res, onEvent, signal);
}

const q = (params: Record<string, string | number | undefined | null>): string => {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== '') sp.set(k, String(v));
  const s = sp.toString();
  return s ? `?${s}` : '';
};

export const api = {
  // system
  health: () => request<Health>('GET', '/health'),
  systemInfo: () => request<any>('GET', '/api/system/info'),

  // onboarding
  onboardingStatus: () => request<OnboardingStatus>('GET', '/api/onboarding/status'),
  onboardingDetect: () => request<OnboardingDetect>('GET', '/api/onboarding/detect'),
  onboardingComplete: (workspaces: string[], outlook: 'connected' | 'skipped') =>
    request<{ completed: boolean }>('POST', '/api/onboarding/complete', { workspaces, outlook }),

  // workspaces
  workspaces: () => request<Workspace[]>('GET', '/api/workspaces'),
  addWorkspace: (path: string, label?: string) => request<Workspace>('POST', '/api/workspaces', { path, label }),
  removeWorkspace: (id: string) => request<void>('DELETE', `/api/workspaces/${encodeURIComponent(id)}`),
  tree: (id: string, path = '', depth = 1) =>
    request<TreeNode[]>('GET', `/api/workspaces/${encodeURIComponent(id)}/tree${q({ path, depth })}`),
  preview: (path: string) => request<Preview>('GET', `/api/files/preview${q({ path })}`),

  // settings
  settings: () => request<Settings>('GET', '/api/settings'),
  patchSettings: (patch: unknown) => request<Settings>('PATCH', '/api/settings', patch),
  setApiKey: (provider: Provider, api_key: string) =>
    request<{ provider: string; has_key: boolean }>('PUT', `/api/settings/api-keys/${provider}`, { api_key }),
  clearApiKey: (provider: Provider) => request<void>('DELETE', `/api/settings/api-keys/${provider}`),
  testLlm: () => request<TestLlmResult>('POST', '/api/settings/test-llm'),

  // models
  models: () => request<ModelsResponse>('GET', '/api/models'),
  importModel: (path: string, mode: 'copy' | 'move' = 'copy') =>
    request<ModelInfo>('POST', '/api/models/import', { path, mode }),
  downloadModel: (catalog_id: string) => request<{ download_id: string }>('POST', '/api/models/download', { catalog_id }),
  downloadEvents: (id: string, onEvent: (event: string, data: any) => void, signal?: AbortSignal) =>
    stream('GET', `/api/models/download/${encodeURIComponent(id)}/events`, undefined, onEvent, signal),
  speechModels: () => request<SpeechModels>('GET', '/api/models/speech'),
  downloadSpeechModel: (catalog_id: string) =>
    request<{ download_id: string }>('POST', '/api/models/speech/download', { catalog_id }),
  importSpeechModel: (path: string) => request<{ id: string }>('POST', '/api/models/speech/import', { path }),
  activateSpeechModel: (id: string) => request<{ id: string }>('POST', `/api/models/speech/${encodeURIComponent(id)}/activate`),
  deleteSpeechModel: (id: string) => request<void>('DELETE', `/api/models/speech/${encodeURIComponent(id)}`),
  cancelDownload: (id: string) => request<void>('DELETE', `/api/models/download/${encodeURIComponent(id)}`),
  activateModel: (file: string) => request<{ state: string }>('POST', '/api/models/activate', { file }),
  deleteModel: (file: string) => request<void>('DELETE', `/api/models/${encodeURIComponent(file)}`),

  // chat
  createThread: (title?: string, projectId?: string | null) =>
    request<{ thread_id: string; project_id?: string | null }>('POST', '/api/chat/threads', { title, project_id: projectId ?? undefined }),
  threads: (search?: string) =>
    request<ThreadSummary[]>('GET', `/api/chat/threads${search?.trim() ? q({ q: search.trim() }) : ''}`),
  // v2.2 projects, dictation, first run (SPEC §33)
  projects: () => request<Project[]>('GET', '/api/projects'),
  createProject: (p: { name: string; instructions?: string; memory?: string; files?: string[] }) =>
    request<Project>('POST', '/api/projects', p),
  updateProject: (id: string, p: { name?: string; instructions?: string; memory?: string; files?: string[] }) =>
    request<Project>('PATCH', `/api/projects/${encodeURIComponent(id)}`, p),
  deleteProject: (id: string) => request<void>('DELETE', `/api/projects/${encodeURIComponent(id)}`),
  threadSuggestions: (tid: string) =>
    request<MemorySuggestion[]>('GET', `/api/chat/threads/${encodeURIComponent(tid)}/memory-suggestions`),
  decideSuggestion: (id: string, decision: 'accept' | 'dismiss', text?: string) =>
    request<MemorySuggestion>('POST', `/api/memory-suggestions/${encodeURIComponent(id)}`, { decision, text }),
  dictate: (audio: Blob) => postBlob<{ text: string; duration?: number; seconds?: number }>('/api/dictation', audio),
  firstRun: () => request<FirstRunState>('GET', '/api/first-run'),
  dismissFirstRun: () => request<{ dismissed: boolean }>('POST', '/api/first-run/dismiss'),
  sampleWorkspace: () =>
    request<{ path: string; files: string[]; first_tasks: FirstTask[] }>('POST', '/api/onboarding/sample-workspace', {}),
  patchThread: (id: string, patch: { pinned?: boolean; title?: string; project_id?: string }) =>
    request<ThreadSummary>('PATCH', `/api/chat/threads/${encodeURIComponent(id)}`, patch),
  thread: (id: string) => request<ThreadDetail>('GET', `/api/chat/threads/${encodeURIComponent(id)}`),
  chatStream: (
    body: {
      thread_id: string;
      message: string;
      context_files: string[];
      live_office_context?: LiveOfficeContext | null;
      pii_decision?: PiiDecision;
      source?: 'chat' | 'quick_prompt';
      /** v2.8 (SPEC §39) */
      web?: boolean;
      answer_style?: 'short' | 'normal' | 'deep';
      /** v2.10 (SPEC §42): the Visual toggle */
      visual?: boolean;
    },
    onEvent: (event: string, data: any) => void,
    signal?: AbortSignal,
  ) => stream('POST', '/api/chat/stream', body, onEvent, signal),
  approve: (
    body: {
      thread_id: string;
      approval_id: string;
      decision: 'approve' | 'reject';
      edited_args?: Record<string, unknown>;
      comment?: string;
      /** copy-first safety (SPEC §41.3): call_id -> copy (default) | original */
      file_choices?: Record<string, 'copy' | 'original'>;
    },
    onEvent: (event: string, data: any) => void,
    signal?: AbortSignal,
  ) => stream('POST', '/api/chat/approve', body, onEvent, signal),
  cancel: (thread_id: string) => request<void>('POST', '/api/chat/cancel', { thread_id }),
  // v2.0 whole-task preview + deliverables (SPEC §31)
  planDecision: (
    body: { thread_id: string; review_id: string; decision: 'run' | 'cancel'; steps?: { id: string; title: string }[] },
    onEvent: (event: string, data: any) => void,
    signal?: AbortSignal,
  ) => stream('POST', '/api/chat/plan-decision', body, onEvent, signal),
  deliverables: (tid: string) => request<Deliverable[]>('GET', `/api/chat/threads/${encodeURIComponent(tid)}/deliverables`),
  compareDeliverable: (op_id: string) => request<Preview>('GET', `/api/deliverables/compare?op_id=${encodeURIComponent(op_id)}`),

  // live office (v1.3)
  officeActive: () => request<OfficeActive>('GET', '/api/office/active'),

  // MCP servers (v1.2)
  mcp: () => request<McpOverview>('GET', '/api/mcp'),
  mcpConfig: () => request<{ path: string; text: string }>('GET', '/api/mcp/config'),
  saveMcpConfig: (text: string) => request<McpOverview>('PUT', '/api/mcp/config', { text }),
  setMcpEnabled: (id: string, enabled: boolean) =>
    request<McpOverview>('PATCH', `/api/mcp/servers/${encodeURIComponent(id)}`, { enabled }),
  restartMcp: (id: string) => request<McpServer>('POST', `/api/mcp/servers/${encodeURIComponent(id)}/restart`),
  setMcpToken: (id: string, token: string) =>
    request<McpServer>('PUT', `/api/mcp/servers/${encodeURIComponent(id)}/token`, { token }),
  // v2.3 connected features (SPEC §34)
  connected: () => request<ConnectedState>('GET', '/api/connected'),
  signIn: (provider: string) => request<DeviceCode>('POST', `/api/connectors/${encodeURIComponent(provider)}/sign-in`),
  pollSignIn: (provider: string) =>
    request<SignInPoll>('POST', `/api/connectors/${encodeURIComponent(provider)}/sign-in/poll`),
  signOut: (provider: string) => request<SignInPoll>('DELETE', `/api/connectors/${encodeURIComponent(provider)}/sign-in`),
  testWeb: (url: string) =>
    request<{ url: string; status: number; title: string; chars: number; excerpt: string }>('POST', '/api/connected/web/test', { url }),

  // v2.7 (SPEC §38)
  teamsChat: () => request<TeamsChatState>('GET', '/api/teams-chat'),
  teamsChats: () => request<{ chats: TeamsChatOption[] }>('GET', '/api/teams-chat/chats'),
  testTeamsChat: () => request<TeamsChatState & { ok: boolean }>('POST', '/api/teams-chat/test'),
  setSearchKey: (provider: 'google' | 'brave', key: string) =>
    request<{ provider: string; has_key: boolean }>('PUT', '/api/web/search-key', { provider, key }),
  deleteSearchKey: (provider: 'google' | 'brave') =>
    request<{ provider: string; has_key: boolean }>('DELETE', `/api/web/search-key/${provider}`),

  // v2.5 team reporting (SPEC §36)
  teamReport: () => request<TeamReportState>('GET', '/api/team-report'),
  setTeamWebhook: (url: string) => request<TeamReportState>('PUT', '/api/team-report/webhook', { url }),
  deleteTeamWebhook: () => request<TeamReportState>('DELETE', '/api/team-report/webhook'),
  testTeamReport: () => request<TeamReportState>('POST', '/api/team-report/test'),
  // v2.4 enterprise (SPEC §35)
  policy: () => request<PolicyState>('GET', '/api/policy'),
  updates: () => request<UpdateListing>('GET', '/api/updates'),
  importUpdate: (path: string) => request<UpdatePackage>('POST', '/api/updates/import', { path }),
  installUpdate: (version: string) =>
    request<{ version: string; command: string[]; launched: boolean }>('POST', `/api/updates/${encodeURIComponent(version)}/install`),
  qualityStatus: () => request<QualityStatus>('GET', '/api/quality/status'),
  runQuality: (categories?: string[]) => request<QualityStatus>('POST', '/api/quality/run', { categories: categories?.length ? categories : null }),
  cancelQuality: () => request<QualityStatus>('POST', '/api/quality/cancel'),
  modelRecommendation: () => request<ModelRecommendation>('GET', '/api/models/recommendation'),

  // skills / playbooks (v1.1)
  skills: () => request<Skill[]>('GET', '/api/skills'),
  skill: (id: string) => request<Skill>('GET', `/api/skills/${encodeURIComponent(id)}`),
  createSkill: (text: string, id?: string) => request<Skill>('POST', '/api/skills', { text, id }),
  updateSkill: (id: string, text: string) => request<Skill>('PUT', `/api/skills/${encodeURIComponent(id)}`, { text }),
  deleteSkill: (id: string) => request<void>('DELETE', `/api/skills/${encodeURIComponent(id)}`),
  resetSkill: (id: string) => request<Skill>('POST', `/api/skills/${encodeURIComponent(id)}/reset`),
  skillFromThread: (threadId: string) =>
    request<{ id: string; text: string }>('POST', `/api/skills/from-thread/${encodeURIComponent(threadId)}`),
  runSkill: (
    id: string,
    body: {
      inputs: Record<string, string>;
      thread_id?: string;
      context_files: string[];
      live_office_context?: LiveOfficeContext | null;
      pii_decision?: PiiDecision;
    },
    onEvent: (event: string, data: any) => void,
    signal?: AbortSignal,
    onThread?: (threadId: string) => void,
  ) =>
    stream('POST', `/api/skills/${encodeURIComponent(id)}/run`, body, onEvent, signal, (res) => {
      const tid = res.headers.get('X-Thread-Id');
      if (tid) onThread?.(tid);
    }),

  // workspace memory (v1.1)
  memory: (wsId: string) => request<WorkspaceMemory>('GET', `/api/memory/${encodeURIComponent(wsId)}`),
  saveMemory: (wsId: string, text: string) =>
    request<WorkspaceMemory>('PUT', `/api/memory/${encodeURIComponent(wsId)}`, { text }),
  clearMemory: (wsId: string) => request<void>('DELETE', `/api/memory/${encodeURIComponent(wsId)}`),

  // history
  history: (workspace_id?: string, limit = 50, offset = 0) =>
    request<HistoryEntry[]>('GET', `/api/history${q({ workspace_id, limit, offset })}`),
  undo: (op_id: string) =>
    request<{ restored: string[]; conflicts: string[] }>('POST', `/api/history/${encodeURIComponent(op_id)}/undo`),
  // schedules (v1.5)
  schedules: () => request<Schedule[]>('GET', '/api/schedules'),
  schedulerState: () => request<SchedulerState>('GET', '/api/schedules/state'),
  setSchedulerPaused: (paused: boolean) => request<SchedulerState>('PUT', '/api/schedules/state', { paused }),
  createSchedule: (body: ScheduleInput) => request<Schedule>('POST', '/api/schedules', body),
  updateSchedule: (id: string, patch: Partial<ScheduleInput>) =>
    request<Schedule>('PATCH', `/api/schedules/${encodeURIComponent(id)}`, patch),
  deleteSchedule: (id: string) => request<void>('DELETE', `/api/schedules/${encodeURIComponent(id)}`),
  runScheduleNow: (id: string) => request<{ started: boolean }>('POST', `/api/schedules/${encodeURIComponent(id)}/run-now`),
  notifications: (after = 0) =>
    request<{ items: AppNotification[]; last_id: number }>('GET', `/api/notifications${q({ after })}`),
  events: (onEvent: (event: string, data: any) => void, signal?: AbortSignal) =>
    stream('GET', '/api/events', undefined, onEvent, signal),
  uploadClipboard: (data_base64: string, mime: string) =>
    request<{ path: string; name: string; bytes: number }>('POST', '/api/uploads/clipboard', { data_base64, mime }),

  // semantic search index + Brand Kit (v1.6)
  ragStatus: () => request<RagStatus>('GET', '/api/rag/status'),
  ragIndex: (wsId: string) => request<RagStatus>('POST', `/api/rag/workspaces/${encodeURIComponent(wsId)}/index`),
  ragRemove: (wsId: string) => request<RagStatus>('DELETE', `/api/rag/workspaces/${encodeURIComponent(wsId)}`),
  ragCancel: () => request<RagStatus>('POST', '/api/rag/cancel'),
  brand: () => request<BrandKit>('GET', '/api/brand'),
  setBrand: (patch: Partial<Omit<BrandKit, 'exists'>>) => request<BrandKit>('PUT', '/api/brand', patch),

  // v1.8: hot folders, role packs, refreshable outputs (SPEC §23)
  hotFolders: () => request<HotFolder[]>('GET', '/api/hot-folders'),
  createHotFolder: (body: HotFolderInput) => request<HotFolder>('POST', '/api/hot-folders', body),
  updateHotFolder: (id: string, patch: Partial<HotFolderInput>) =>
    request<HotFolder>('PATCH', `/api/hot-folders/${encodeURIComponent(id)}`, patch),
  deleteHotFolder: (id: string) => request<void>('DELETE', `/api/hot-folders/${encodeURIComponent(id)}`),
  testHotFolder: (id: string, path: string) =>
    request<{ started: boolean }>('POST', `/api/hot-folders/${encodeURIComponent(id)}/test`, { path }),
  // v1.12: email triggers (SPEC §30)
  emailTriggers: () => request<EmailTrigger[]>('GET', '/api/email-triggers'),
  emailTriggerStatus: () => request<EmailTriggerStatus>('GET', '/api/email-triggers/status'),
  createEmailTrigger: (body: EmailTriggerInput) => request<EmailTrigger>('POST', '/api/email-triggers', body),
  updateEmailTrigger: (id: string, patch: Partial<EmailTriggerInput>) =>
    request<EmailTrigger>('PATCH', `/api/email-triggers/${encodeURIComponent(id)}`, patch),
  deleteEmailTrigger: (id: string) => request<void>('DELETE', `/api/email-triggers/${encodeURIComponent(id)}`),
  checkEmailTrigger: (id: string) =>
    request<{ run: number; missed: number; paused: number; rate_limited: number }>(
      'POST',
      `/api/email-triggers/${encodeURIComponent(id)}/check`,
    ),
  exportPack: (body: PackExportInput) =>
    request<{ path: string; size_bytes: number; manifest: PackManifest }>('POST', '/api/packs/export', body),
  previewPack: (path: string) => request<PackPreview>('POST', '/api/packs/import', { path }),
  installPack: (path: string, opts: { overwrite: boolean; apply_templates: boolean; memory_workspace_id: string | null }) =>
    request<PackInstallResult>('POST', '/api/packs/import', { path, confirm: true, ...opts }),
  outputOrigin: (path: string) => request<OutputOrigin>('GET', `/api/outputs/origin${q({ path })}`),
  refreshOutput: (
    path: string,
    onEvent: (event: string, data: any) => void,
    signal?: AbortSignal,
    onThread?: (threadId: string) => void,
  ) =>
    stream('POST', '/api/outputs/refresh', { path }, onEvent, signal, (res) => {
      const tid = res.headers.get('X-Thread-Id');
      if (tid) onThread?.(tid);
    }),

  // v1.9 audit log & diagnostics (SPEC §24)
  audit: (f: AuditFilters, limit = 50, offset = 0) => request<AuditPage>('GET', `/api/audit${q({ ...f, limit, offset })}`),
  auditExport: (f: AuditFilters, format: 'csv' | 'json') => fetchBlob('GET', `/api/audit/export${q({ ...f, format })}`),
  doctor: () => request<DoctorReport>('GET', '/api/diagnostics/doctor'),
  doctorFix: (fixId: string) =>
    request<{ fix_id: string; ok: boolean; message: string; report: DoctorReport }>(
      'POST',
      `/api/diagnostics/fix/${encodeURIComponent(fixId)}`,
    ),
  engineStats: () => request<EngineStats>('GET', '/api/diagnostics/stats'),
  runDetail: (runId: string) => request<RunDetail>('GET', `/api/diagnostics/runs/${encodeURIComponent(runId)}`),
  supportBundle: () => fetchBlob('POST', '/api/diagnostics/support-bundle'),

  diff: (op_id: string) => request<Preview>('GET', `/api/history/${encodeURIComponent(op_id)}/diff`),

  // deterministic flows (SPEC §27)
  flows: () => request<{ items: FlowSummary[] }>('GET', '/api/flows'),
  flowTools: () => request<{ items: FlowTool[] }>('GET', '/api/flows/tools'),
  flow: (id: string) => request<Flow>('GET', `/api/flows/${encodeURIComponent(id)}`),
  createFlow: (body: Flow) => request<Flow>('POST', '/api/flows', body),
  saveFlow: (id: string, body: Flow) => request<Flow>('PUT', `/api/flows/${encodeURIComponent(id)}`, body),
  deleteFlow: (id: string) => request<void>('DELETE', `/api/flows/${encodeURIComponent(id)}`),
  flowFromThread: (tid: string, name?: string, mode?: FlowMode) =>
    request<Flow>('POST', `/api/flows/from-thread/${encodeURIComponent(tid)}`, { name, mode }),
  /** v2.10: typed or dictated "run the <name> flow" → that saved flow (no model) */
  matchFlow: (text: string) => request<{ flow: FlowSummary | null }>('POST', '/api/flows/match', { text }),
  visualState: () => request<VisualState>('GET', '/api/visual/state'),
  visualForgetSignins: () => request<{ ok: boolean }>('POST', '/api/visual/forget-signins', {}),
  visualAbort: () => request<{ stopped: number }>('POST', '/api/visual/abort', { reason: 'Stop pressed' }),
  runFlow: (
    id: string,
    body: { inputs: Record<string, unknown>; dry_run: boolean; highlight_only?: boolean },
    onEvent: (event: string, data: any) => void,
    signal?: AbortSignal,
  ) => stream('POST', `/api/flows/${encodeURIComponent(id)}/run`, body, onEvent, signal),
  flowDecision: (runId: string, approval_id: string, decision: 'approve' | 'edit' | 'stop', args?: Record<string, unknown>) =>
    request<{ ok: boolean }>('POST', `/api/flows/runs/${encodeURIComponent(runId)}/decision`, { approval_id, decision, args }),
  flowCancel: (runId: string) => request<{ cancelled: boolean }>('POST', `/api/flows/runs/${encodeURIComponent(runId)}/cancel`),

  // live meeting recorder (SPEC §26)
  meetingDevices: () => request<MeetingDevices>('GET', '/api/meetings/devices'),
  meetings: (limit = 20) => request<{ items: MeetingSession[] }>('GET', `/api/meetings?limit=${limit}`),
  meetingDelete: (sid: string) => request<void>('DELETE', `/api/meetings/${encodeURIComponent(sid)}`),
  meetingPrepare: (sid: string) =>
    request<{ skill: { id: string; name: string }; save_to: string; inputs: Record<string, string> }>(
      'POST',
      `/api/meetings/${encodeURIComponent(sid)}/prepare`,
    ),
};

export type { ApprovalPayload };

// ---- native helpers with browser fallbacks ----
export const native = {
  async pickFolder(): Promise<string[]> {
    if (window.cowork) return window.cowork.pickFolder();
    const p = window.prompt('Folder path:');
    return p ? [p] : [];
  },
  async pickFiles(filters?: { name: string; extensions: string[] }[]): Promise<string[]> {
    if (window.cowork) return window.cowork.pickFiles(filters);
    const p = window.prompt('File path:');
    return p ? [p] : [];
  },
  quitForUpdate() {
    void window.cowork?.quitForUpdate?.();
  },
  openPath(p: string) {
    void window.cowork?.openPath(p);
  },
  reveal(p: string) {
    void window.cowork?.revealInExplorer(p);
  },
  pathForFile(f: File): string {
    if (window.cowork) return window.cowork.getPathForFile(f);
    return (f as File & { path?: string }).path ?? '';
  },
};

/** Hand a blob to the browser's / Electron's save dialog. */
export function saveBlob(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

/** File name from a Content-Disposition header. */
export function fileNameFrom(headers: Headers, fallback: string): string {
  const m = /filename="?([^";]+)"?/i.exec(headers.get('content-disposition') ?? '');
  return m ? m[1] : fallback;
}

export function errMsg(e: unknown): string {
  if (e instanceof ApiError) return e.message;
  if (e instanceof Error) return e.message;
  return String(e);
}

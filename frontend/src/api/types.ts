// Types mirror SPEC.md §4–§5.

export type BackendStatus = 'starting' | 'ready' | 'crashed' | 'stopped';

export interface CoworkBridge {
  splash?: {
    onState(cb: (s: import('../splash/model').SplashState) => void): () => void;
    ready(): Promise<void>;
    action(a: 'retry' | 'log' | 'quit'): Promise<void>;
  };
  getBackend(): Promise<{ baseUrl: string; token: string; status: BackendStatus }>;
  pickFolder(): Promise<string[]>;
  pickFiles(filters?: { name: string; extensions: string[] }[]): Promise<string[]>;
  revealInExplorer(p: string): Promise<void>;
  openPath(p: string): Promise<void>;
  quitForUpdate?(): Promise<void>;
  getAppInfo(): Promise<{ version: string; isPackaged: boolean; userDataDir: string }>;
  restartBackend(): Promise<void>;
  onBackendStatus(cb: (s: BackendStatus) => void): () => void;
  getPathForFile(file: File): string;
  // v1.3 Live Office companion (optional: absent in the browser dev build)
  getDesktopPrefs?(): Promise<DesktopPrefs>;
  setDesktopPrefs?(p: Partial<DesktopPrefs>): Promise<DesktopPrefs & { hotkeyError?: string | null }>;
  onOpenThread?(cb: (threadId: string) => void): () => void;
  // v1.5 tray / schedules
  schedulesChanged?(): Promise<void>;
  onSchedulesChanged?(cb: () => void): () => void;
  setTheme?(pref: 'system' | 'light' | 'dark'): Promise<void>;
  quick?: {
    hide(): Promise<void>;
    expand(threadId: string | null): Promise<void>;
    resize(height: number): Promise<void>;
    onShown(cb: () => void): () => void;
  };
  pill?: { click(): Promise<void>; menu?(): Promise<void>; onState(cb: (s: { label: string | null }) => void): () => void };
  // live meeting recorder (SPEC §26.3)
  meeting?: {
    get(): Promise<MeetingState>;
    start(): Promise<MeetingState>;
    stop(summarize?: boolean): Promise<MeetingState>;
    onState(cb: (s: MeetingState) => void): () => void;
    onSummarize(cb: (sessionId: string) => void): () => void;
  };
}

export interface MeetingState {
  state: 'idle' | 'recording' | 'transcribing';
  session_id: string | null;
  started_at: string | null;
  /** wall-clock start (ms) for the ticking timer */
  started_ms: number | null;
  error?: string | null;
}

export interface AudioDevice {
  name: string;
  rate: number;
  channels: number;
}

export interface MeetingDevices {
  mode: 'wasapi' | 'demo' | 'none';
  available: boolean;
  microphone: AudioDevice | null;
  loopback: AudioDevice | null;
  reason: string | null;
}

export interface MeetingSession {
  session_id: string;
  title?: string;
  started_at?: string;
  stopped_at?: string;
  duration_sec?: number;
  status?: 'recording' | 'recorded' | 'recovered';
  folder: string;
  has_transcript: boolean;
  has_audio: boolean;
  auto_stopped?: boolean;
}

export interface DesktopPrefs {
  hotkey: string;
  pill: boolean;
  /** v1.5: keep running in the system tray when the window is closed; null = automatic (on while schedules exist) */
  closeToTray?: boolean | null;
  trayAvailable?: boolean;
  hasSchedules?: boolean;
  /** SPEC §26.3: start / stop a meeting recording from anywhere */
  recordHotkey?: string;
  meetingConsent?: boolean;
  recordHotkeyError?: string | null;
}

export interface OfficeAppInfo {
  open: boolean;
  title?: string | null;
  path?: string;
  sheet?: string;
  selection?: string | null;
  slide?: number;
  slides?: number;
  compose?: boolean;
  detail?: string;
  error?: string;
}

export interface OfficeActive {
  available: boolean;
  reason?: string;
  apps: Partial<Record<'excel' | 'powerpoint' | 'word' | 'outlook', OfficeAppInfo>>;
  primary: 'excel' | 'powerpoint' | 'word' | 'outlook' | null;
  label: string | null;
}

export interface LiveOfficeContext {
  app: string;
  title?: string | null;
  label?: string | null;
  sheet?: string;
  selection?: string | null;
  slide?: number;
}

export interface McpTool {
  name: string;
  tool: string;
  description: string;
  tier: number;
}

export interface McpServer {
  id: string;
  name: string;
  enabled: boolean;
  state: 'stopped' | 'starting' | 'ready' | 'error' | 'offline';
  error: string | null;
  stderr_tail: string[];
  tools: McpTool[];
  /** v2.1: its processes run in a locked-down Windows Job Object (SPEC §32.2) */
  isolated?: boolean;
  /** v2.3: remote server over HTTP (online mode only) and its sign-in (SPEC §34.4) */
  remote?: boolean;
  auth?: 'none' | 'bearer' | 'oauth';
  signed_in?: boolean | null;
}

/** v2.3 connected features (SPEC §34) */
export type ConnectorId = 'm365' | 'google';
export interface ConnectorState {
  enabled: boolean;
  has_client_id: boolean;
  active: boolean;
  status: 'signed_in' | 'signed_out' | 'pending';
  account?: string | null;
}
export interface ConnectedState {
  online: boolean;
  reason: string | null;
  web: {
    enabled: boolean; allowed_domains: string[]; search_url: string; max_kb: number; active: boolean;
    /** v2.7 (SPEC §38.1) */
    local_mode?: boolean; presets?: string[]; respect_robots?: boolean; min_interval_ms?: number;
    search_provider?: SearchProvider; google_cx?: string; search_keys?: { google: boolean; brave: boolean };
  };
  connectors: Record<ConnectorId, ConnectorState>;
  helpers: { enabled: boolean; max_parallel: number; local_slots: number; available: boolean; parallel: number; local_slots_now: number };
}
export interface DeviceCode {
  provider: string;
  user_code: string;
  verification_uri: string;
  message?: string | null;
  expires_in: number;
  interval: number;
}
export interface SignInPoll {
  provider: string;
  status: 'pending' | 'signed_in' | 'signed_out' | 'expired' | 'denied';
  account?: string | null;
  error?: string;
  interval?: number;
}

export interface McpOverview {
  config_path: string;
  errors: string[];
  servers: McpServer[];
}

declare global {
  interface Window {
    cowork?: CoworkBridge;
  }
}

export interface Health {
  status: string;
  version: string;
  llm: { mode: string; state: 'ready' | 'starting' | 'stopped' | 'error' | 'mock' | string; model: string | null };
}

export interface OutlookStatus {
  available: boolean;
  reason?: string | null;
  profile?: string | null;
}

export interface OneDriveLocation {
  kind: string;
  path: string;
}

export interface ModelInfo {
  file: string;
  size_bytes: number;
  quant?: string | null;
  params?: string | null;
  active: boolean;
}

export interface CatalogEntry {
  catalog_id: string;
  repo?: string;
  file: string;
  size_bytes?: number;
  size_gb?: number;
  min_ram_gb?: number;
  notes?: string;
  title?: string;
  installed?: boolean;
}

export interface ModelsResponse {
  active: string | null;
  models_dir: string;
  installed: ModelInfo[];
  catalog: CatalogEntry[];
  /** .gguf files found next to the app/installer (air-gapped installs) that are not imported yet */
  importable?: string[];
}

export interface OnboardingStatus {
  completed: boolean;
  steps: { workspaces: boolean; outlook: string; model: boolean };
}

export interface OnboardingDetect {
  onedrive: OneDriveLocation[];
  outlook: OutlookStatus;
  models: ModelInfo[];
  suggested_workspaces: string[];
}

export interface Workspace {
  id: string;
  path: string;
  label: string;
  kind: 'local' | 'onedrive' | 'policy' | string;
  exists: boolean;
  locked?: boolean;
}

export interface TreeNode {
  name: string;
  rel_path: string;
  type: 'file' | 'dir';
  size?: number | null;
  modified?: string | number | null;
}

export type Provider = 'openai' | 'anthropic' | 'openrouter';

export interface Settings {
  policy?: PolicyState;
  schema_version?: number;
  onboarding_completed?: boolean;
  workspaces?: Workspace[];
  llm: {
    mode: 'local' | 'cloud';
    local: { model_file: string | null; ctx_size: number; threads: number; gpu_layers: number; extra_args?: string[]; idle_unload_minutes?: number };
    cloud: {
      provider: Provider;
      models: Partial<Record<Provider, string>>;
      base_urls?: Partial<Record<Provider, string>>;
      keys?: Partial<Record<Provider, { has_key: boolean; masked?: string | null }>>;
    };
    temperature?: number;
    max_tool_iterations?: number;
  };
  hitl: { tier2_requires_approval: boolean; tier3_requires_approval: boolean };
  code_runner?: {
    enabled: boolean; timeout_seconds: number; memory_mb: number;
    /** v2.7 online code help (SPEC §38.2) */
    online_help?: OnlineHelpMode; online_model?: string; share_samples?: boolean;
  };
  /** v2.7 desktop app control (SPEC §38.3) */
  desktop?: { enabled: boolean; trusted_apps: string[]; blocked_apps: string[] };
  /** v2.10 visual mode (SPEC §42) */
  visual?: { enabled: boolean; slow_mo: number; browser_path: string };
  /** v2.7 chat from Teams (SPEC §38.4) */
  teams_chat?: TeamsChatSettings;
  dictation?: { language: string };
  /** v2.3 connected features (SPEC §34): all off by default, online mode only */
  web?: {
    enabled: boolean; allowed_domains: string[]; search_url: string; max_kb: number;
    local_mode?: boolean; presets?: string[]; respect_robots?: boolean; min_interval_ms?: number;
    search_provider?: SearchProvider; google_cx?: string;
  };
  connectors?: { m365?: { enabled: boolean; client_id: string; tenant: string }; google?: { enabled: boolean; client_id: string; client_secret: string } };
  helpers?: { enabled: boolean; max_parallel: number; local_slots: number };
  agent?: { plan_mode: 'auto' | 'always' | 'off'; preview_plan: 'risky' | 'always' | 'off'; escalate_to_cloud: boolean };
  /** cloud-mode sensitive data guard (v1.7, SPEC §22.1) */
  pii?: { mode: PiiMode; contacts: boolean; allowed_email_domains: string[] };
  audit?: { retention_days: number };
  meetings?: { max_minutes: number; delete_audio_after: boolean; minutes_workspace_id: string | null };
  audio?: { whisper_model: string | null };
  [k: string]: unknown;
}

export type PiiMode = 'warn' | 'auto_mask' | 'off';
export type PiiDecision = 'mask' | 'send';
export interface PiiItem {
  category: string;
  label: string;
  count: number;
}

// ---- speech-to-text models (v1.7, SPEC §22.2) ----
export interface SpeechModel {
  id: string;
  size_bytes: number;
  path: string;
  active: boolean;
}
export interface SpeechCatalogEntry {
  id: string;
  name: string;
  repo: string;
  size_bytes: number;
  recommended: boolean;
  description: string;
  installed: boolean;
}
export interface SpeechModels {
  installed: SpeechModel[];
  catalog: SpeechCatalogEntry[];
  engine_available: boolean;
  dir: string;
}

export interface TestLlmResult {
  ok: boolean;
  latency_ms?: number;
  model?: string;
  supports_tools?: boolean;
  error?: string;
}

// ---- previews (§4.8) ----
export type Preview =
  | { kind: 'table'; path?: string; sheets?: string[]; sheet?: string; columns: string[]; rows: unknown[][]; total_rows?: number; truncated?: boolean }
  | { kind: 'text'; path?: string; text: string; source?: string; pages?: number; truncated?: boolean }
  | { kind: 'pdf'; path?: string; pages: number; thumbnails: string[] }
  | { kind: 'image'; path?: string; data_url: string }
  | { kind: 'email'; subject: string; to: string[]; cc?: string[]; body_html?: string; body?: string; body_text?: string; attachments?: string[] }
  | { kind: 'diff'; format: 'unified' | 'table'; before?: unknown; after?: unknown; unified?: string; path?: string }
  | { kind: 'binary'; path?: string; size_bytes: number }
  | { kind: 'code'; language: string; code: string; stdout?: string; files?: string[]; path?: string; image?: string; image_name?: string }
  | DocDiffPreview;

/** compare_documents side-by-side preview (SPEC §23.2). parts: [text, changed]. */
export type DiffPart = [string, boolean];
export type DocDiffRow =
  | { type: 'skip'; count: number }
  | { type: 'equal' | 'added' | 'deleted' | 'modified'; section: string; old_parts: DiffPart[]; new_parts: DiffPart[] };
export interface DocDiffPreview {
  kind: 'docdiff';
  old_path: string;
  new_path: string;
  counts: { added: number; deleted: number; modified: number; unchanged: number };
  rows: DocDiffRow[];
  truncated?: boolean;
}

// ---- v1.8 hot folders, role packs, refreshable outputs (SPEC §23) ----
export interface HotFolderInput {
  name: string;
  folder_path: string;
  glob_pattern: string;
  skill_id: string;
  inputs: Record<string, string>;
  enabled: boolean;
  debounce_seconds: number;
}
export interface HotFolder extends HotFolderInput {
  id: string;
  workspace_id: string | null;
  running: boolean;
  exists: boolean;
  last_status: string | null;
  last_file: string | null;
  last_thread_id: string | null;
  last_triggered_at: string | null;
}
// ---- v1.12 email triggers (SPEC §30) ----
export interface EmailTriggerInput {
  name: string;
  mail_folder: string;
  sender: string;
  subject_contains: string;
  body_contains: string;
  attachment_pattern: string;
  save_folder: string;
  skill_id: string;
  inputs: Record<string, string>;
  max_runs_per_hour: number;
  process_backlog: boolean;
  enabled: boolean;
}
export interface EmailTrigger extends EmailTriggerInput {
  id: string;
  workspace_id: string | null;
  running: boolean;
  exists: boolean;
  last_status: string | null;
  last_subject: string | null;
  last_thread_id: string | null;
  last_triggered_at: string | null;
  last_checked_at: string | null;
  missed_count: number;
}
export interface EmailTriggerStatus {
  available: boolean;
  reason: string | null;
}
export interface PackManifest {
  name: string;
  description?: string;
  role?: string;
  version?: string;
  star_desk_min_version?: string;
}
export interface PackPreview {
  path: string;
  manifest: PackManifest;
  skills: { id: string; name?: string; exists: boolean; error?: string }[];
  templates: string[];
  memory_template: string | null;
  ignored: string[];
}
export interface PackInstallResult {
  manifest: PackManifest;
  skills: string[];
  templates: string[];
  brand: string[];
  memory: boolean;
  ignored: string[];
}
export interface PackExportInput {
  name: string;
  description: string;
  role: string;
  version: string;
  skill_ids: string[];
  include_brand_templates: boolean;
  memory_workspace_id: string | null;
  output_dir: string | null;
}
export interface OutputOrigin {
  path: string;
  thread_id: string;
  display: string | null;
  created_at: string;
}

// ---- history (§4.7) ----
export interface HistoryFile {
  path: string;
  action: 'modified' | 'created' | 'deleted' | 'moved' | 'overwritten' | string;
  backup_path?: string | null;
  moved_to?: string | null;
}
export interface HistoryEntry {
  op_id: string;
  run_id?: string;
  thread_id?: string;
  tool: string;
  tier: number;
  created_at: string;
  summary: string;
  files: HistoryFile[];
  undone: boolean;
  undoable: boolean;
}

// ---- chat (§4.6, §5) ----
export interface ThreadSummary {
  thread_id: string;
  title: string;
  updated_at: string;
  created_at?: string;
  pinned?: boolean;
  /** 'schedule' for threads started by the local scheduler */
  source?: string | null;
  /** v2.2: the project the chat belongs to (SPEC §33.1) */
  project_id?: string | null;
}

// ---- v2.2 projects, dictation, first run (SPEC §33) ----
export interface ProjectFile {
  path: string;
  name: string;
  exists: boolean;
}
export interface Project {
  id: string;
  name: string;
  instructions: string;
  memory: string;
  files: ProjectFile[];
  chats: number;
  pending_suggestions: number;
  updated_at?: string;
  limits: { instructions: number; memory: number; files: number };
}
export interface MemorySuggestion {
  id: string;
  project_id: string;
  thread_id: string | null;
  text: string;
  status: 'pending' | 'accepted' | 'dismissed';
}
export interface FirstTask {
  id: string;
  title: string;
  prompt: string;
  expect: string;
  minutes: number;
}
export interface FirstRunState {
  sample_path: string | null;
  has_chats: boolean;
  dismissed: boolean;
  first_tasks: FirstTask[];
}

export interface Schedule {
  id: string;
  name: string;
  skill_id: string;
  skill_name?: string | null;
  workspace_id: string | null;
  workspace_label?: string | null;
  inputs: Record<string, string>;
  cron_or_preset: string;
  description: string;
  enabled: boolean;
  running: boolean;
  last_run_at: string | null;
  next_run_at: string | null;
  /** ok | needs_approval | missed | running | failed: … */
  last_status: string | null;
  last_thread_id: string | null;
  created_at: string;
}

export interface ScheduleInput {
  name: string;
  skill_id: string;
  workspace_id: string | null;
  inputs: Record<string, string>;
  cron_or_preset: string;
  enabled: boolean;
}

export interface SchedulerState {
  paused: boolean;
  presets: string[];
  has_enabled: boolean;
}

export interface AppNotification {
  id: number;
  kind: string;
  title: string;
  body: string;
  thread_id: string | null;
  created_at: string;
  schedule_id?: string;
}

export interface ApprovalAction {
  call_id: string;
  tool: string;
  title: string;
  risk: string;
  details: Record<string, unknown>;
  preview?: Preview | null;
  editable_fields?: string[];
  /** set when the action would change an existing Excel/Word/PDF file (SPEC §41.3) */
  file_choice?: { path: string; name: string; copy_path: string; copy_name: string; default: 'copy' | 'original' };
}

export interface ApprovalPayload {
  approval_id: string;
  tier: number;
  actions: ApprovalAction[];
  run_id?: string;
  thread_id?: string;
}

export interface ThreadMessage {
  role: 'user' | 'assistant' | 'tool' | 'system' | string;
  content: string;
  tool_calls?: { id?: string; name: string; args?: unknown }[];
  name?: string;
  tool_call_id?: string;
}

export interface ThreadDetail {
  thread_id: string;
  title?: string;
  messages: ThreadMessage[];
  pending_approval: ApprovalPayload | null;
  checklist?: ChecklistStep[];
  pending_plan?: PlanReview | null;
  project_id?: string | null;
  memory_suggestions?: MemorySuggestion[];
}

// ---- v2.0 plan → do → check, whole-task preview, deliverables (SPEC §31) ----
export type StepEffect = 'read' | 'create' | 'overwrite' | 'move' | 'delete' | 'email' | 'office';
export interface ChecklistStep {
  id: string;
  title: string;
  effect: StepEffect | string;
  target: string;
  status: 'pending' | 'running' | 'retrying' | 'done' | 'failed' | 'skipped' | string;
  note: string;
}
export interface PlanReview {
  review_id: string;
  thread_id: string;
  steps: ChecklistStep[];
  risky: string[];
}
export interface Deliverable {
  key: string;
  path: string | null;
  name: string;
  kind: 'created' | 'changed' | 'moved' | 'deleted' | 'email_draft' | 'email_moved' | 'office_edit' | string;
  from_path: string | null;
  op_id: string | null;
  tool: string | null;
  at: string | null;
  undone: boolean;
  undoable: boolean;
  comparable: boolean;
  exists: boolean;
  refreshable: boolean;
}

export interface ApiErrorBody {
  error: { code: string; message: string; details?: unknown };
}

// ---- v1.1 skills / playbooks (SPEC §15.7) ----
export interface SkillInput {
  name: string;
  prompt: string;
  default: string | null;
}

export interface Skill {
  id: string;
  name: string;
  description: string;
  triggers: string[];
  default_workspace: string | null;
  inputs: SkillInput[];
  steps: string[];
  builtin: boolean;
  modified: boolean;
  error?: string;
  text?: string;
}

// ---- v1.1 workspace memory (SPEC §15.8) ----
export interface WorkspaceMemory {
  workspace_id: string;
  path: string;
  text: string;
  bytes: number;
  injected_bytes_limit: number;
  updated_at: string | null;
}

// ---- v1.6 semantic search index + Brand Kit (SPEC §21) ----
export interface RagWorkspaceStatus {
  enabled: boolean;
  state: 'idle' | 'queued' | 'indexing' | 'done' | 'error' | 'cancelled';
  files_total: number;
  files_done: number;
  current: string | null;
  error: string | null;
  failed: string[];
  files: number;
  chunks: number;
  last_indexed: string | null;
}

export interface RagStatus {
  embedder: string | null;
  semantic: boolean;
  workspaces: Record<string, RagWorkspaceStatus>;
}

export interface BrandKit {
  word_template_path: string | null;
  ppt_template_path: string | null;
  logo_path: string | null;
  email_signature: string | null;
  exists: { word_template_path: boolean; ppt_template_path: boolean; logo_path: boolean };
}

// ---- v1.9 audit log & diagnostics (SPEC §24) ----
export type AuditSource = 'chat' | 'quick_prompt' | 'skill' | 'schedule' | 'hot_folder' | 'mcp' | 'flow' | 'email_trigger';
export interface AuditRow {
  id: number;
  created_at: string;
  run_id: string | null;
  thread_id: string | null;
  source: AuditSource;
  llm_mode: 'local' | 'cloud' | null;
  model: string | null;
  tool: string;
  tier: number | null;
  target_paths: string[];
  approval_status: 'auto' | 'approved' | 'rejected' | 'edited';
  ok: boolean | null;
  error_code: string | null;
  duration_ms: number | null;
  summary: string;
}
export interface AuditPage {
  items: AuditRow[];
  total: number;
  limit: number;
  offset: number;
  tools: string[];
  retention_days: number;
}
export interface AuditFilters {
  q?: string;
  source?: string;
  tool?: string;
  tier?: string;
  ok?: string;
  from?: string;
  to?: string;
}
export interface DoctorCheck {
  id: string;
  name: string;
  status: 'ok' | 'warn' | 'fail';
  message: string;
  fix_id?: string;
  details?: Record<string, unknown>;
}
export interface DoctorReport {
  status: 'ok' | 'warn' | 'fail';
  checks: DoctorCheck[];
  elapsed_ms: number;
  checked_at: string;
}
export interface EngineStats {
  tokens_per_sec: number | null;
  backend_ram_mb: number;
  engine_ram_mb: number | null;
  system_ram_used_pct: number;
  system_ram_gb: number;
  uptime_s: number;
  engine_state: string | null;
  runs_total: number;
}
export interface RunTimelineEntry {
  t_ms: number;
  event: string;
  call_id?: string;
  tool?: string;
  tier?: number;
  ok?: boolean;
  latency_ms?: number;
  error_code?: string;
  summary?: string;
  status?: string;
  model?: string;
  mode?: string;
}
export interface RunDetail {
  run_id: string;
  thread_id: string;
  source: string | null;
  model: string | null;
  mode: string | null;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  tokens_estimated: number;
  tokens_per_sec: number | null;
  tool_calls_count: number;
  retries_count: number;
  peak_ram_mb: number | null;
  total_ms: number;
  llm_ms: number | null;
  status: string;
  error_trace: string | null;
  started_at: string;
  timeline: RunTimelineEntry[];
  tools: { call_id: string; tool: string; ok: boolean; latency_ms: number | null; error_code: string | null }[];
  audit: AuditRow[];
}

// ---- deterministic flows (SPEC §27) ----
export type FlowInputType = 'text' | 'path' | 'number';
export interface FlowInput {
  name: string;
  type: FlowInputType;
  default?: string | number | null;
  label?: string;
}
export interface FlowStep {
  id: string;
  tool: string;
  args: Record<string, unknown>;
  title?: string;
  require_approval: boolean;
  continue_on_error: boolean;
  enabled: boolean;
}
/** v2.10 (SPEC §42): Background flows use Python / COM / Office tools; Visual flows click on screen. */
export type FlowMode = 'background' | 'visual';
export interface Flow {
  id: string | null;
  name: string;
  description: string;
  mode?: FlowMode;
  visual?: { slow_mo: number };
  inputs: FlowInput[];
  steps: FlowStep[];
  created_at?: string | null;
  updated_at?: string | null;
  source_thread?: string | null;
}
export interface FlowSummary {
  id: string;
  name: string;
  description: string;
  steps: number;
  mode?: FlowMode;
  inputs: FlowInput[];
  updated_at?: string | null;
}
/** v2.10: polled by the Electron shell for the badge and double-Esc (SPEC §42.6) */
export interface VisualState {
  active: boolean;
  sessions: { key: string; kinds: string[] }[];
  badge: string;
  banner: string;
  last_abort: { at: number; reason: string; sessions: string[] } | null;
}
export interface FlowTool {
  name: string;
  tier: number;
  risk: string;
  group: string;
  description: string;
  properties: Record<string, { type?: string; description?: string; default?: unknown; enum?: unknown[] }>;
  required: string[];
}
export interface FlowPlanStep {
  id: string;
  title: string;
  tool: string;
  tier: number;
  risk: string;
  args: Record<string, unknown>;
  pause: boolean;
  error?: string | null;
  status: string;
}
export interface FlowApproval extends ApprovalPayload {
  run_id: string;
  flow: true;
  step_id: string;
  review: boolean;
  message: string;
  /** the step's real arguments (``details`` is the human-readable description) */
  args: Record<string, unknown>;
}

// v2.4 enterprise (SPEC §35)
export interface PolicyState {
  active: boolean;
  source: string | null;
  values: Record<string, unknown>;
  locked: string[];
  folders: string[];
  restrict_folders: boolean;
  allowed_providers: string[] | null;
  problems: string[];
}

export interface UpdatePackage {
  version: string;
  notes: string;
  created: string | null;
  installer: string;
  signed: boolean;
  signed_by: string | null;
  path: string;
  size: number;
}

export interface UpdateListing {
  current: string;
  folder: string | null;
  imported: UpdatePackage[];
  offered: UpdatePackage[];
  problems: { path: string; error: string }[];
  available: UpdatePackage | null;
}

export interface QualityCategoryScore {
  label: string;
  tasks: number;
  passed: number;
  score: number;
}

export interface QualityStatus {
  running: boolean;
  done: number;
  total: number;
  current: string | null;
  error: string | null;
  tasks: number;
  categories: Record<string, string>;
  report_path?: string | null;
  last: {
    score: number;
    passed: number;
    ran: number;
    model: string | null;
    release: string;
    created?: string;
    categories: Record<string, QualityCategoryScore>;
  } | null;
}

export interface ModelRecommendation {
  ram_gb: number;
  model: { id: string; name: string; size_bytes: number; min_ram_gb?: number } | null;
  fits: boolean;
  note: string;
  alternatives?: string[];
  /** v2.9 hardware guide (SPEC §41.5) */
  hardware?: HardwareInfo;
  capability?: CapabilityGuide;
}

export interface HardwareInfo {
  ram_gb: number;
  physical_cores: number;
  logical_cores: number;
  gpu: { names: string[]; vulkan: boolean; llama_gpu_build: boolean };
}

export interface CapabilityProfile {
  id: '8gb_cpu' | '16gb' | 'cloud' | string;
  title: string;
  good: string[];
  slow: string[];
  current: boolean;
}

export interface CapabilityGuide {
  current: string;
  mode: string;
  gpu: boolean;
  notes: string[];
  profiles: CapabilityProfile[];
  cloud_recommended_for: string[];
}

// v2.5 team reporting (SPEC §36)
export interface TeamReportState {
  enabled: boolean;
  label: string;
  hide_file_names: boolean;
  approval_wait_minutes: number;
  sources: Record<string, boolean>;
  url_set: boolean;
  host: string | null;
  kind: 'workflow' | 'legacy' | null;
  url_locked: boolean;
  locked: string[];
  queued: number;
  last: { at: string; ok: boolean; status: number | null; error: string | null; count: number } | null;
  pc: string;
}

// ---------------- v2.7 (SPEC §38) ----------------
export type SearchProvider = 'template' | 'google' | 'brave';
export type OnlineHelpMode = 'off' | 'ask' | 'auto';
export interface TeamsChatSettings {
  enabled: boolean;
  chat_id: string;
  chat_label: string;
  poll_seconds: number;
  prefix: string;
  allow_approvals: boolean;
  mask_identifiers: boolean;
  max_reply_chars: number;
}
export interface TeamsChatState {
  enabled: boolean;
  ready: boolean;
  problem: string | null;
  signed_in: boolean;
  scope_ok: boolean;
  chat_id: string;
  chat_label: string;
  last_poll: string | null;
  last_error: string | null;
  thread_id: string | null;
  running: boolean;
  waiting: string | null;
}
export interface TeamsChatOption {
  id: string;
  label: string;
  type: string;
}

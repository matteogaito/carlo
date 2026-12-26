import { t, errorMessage } from './i18n'
export type TaskStatus = 'NOT_READY' | 'READY' | 'IN_PROGRESS' | 'TEST' | 'DONE' | 'FAILED'

export interface User {
  username: string
  role: 'admin' | 'member'
}

export class AuthenticationRequired extends Error {}

export interface ImplementationTaskFile {
  path: string
  mode: 'edit' | 'read_only' | 'create'
  ranges: { start: number; end: number }[]
  symbols: string[]
  reason: string
}

export interface ImplementationTask {
  id: string
  title: string
  position: number
  objective: string
  files: ImplementationTaskFile[]
  interfaces: string[]
  changes: Record<string, string>
  constraints: string[]
  verification: { commands: string[]; success: string }
  done_when: string[]
  budget: { max_tool_calls: number }
}

export interface FeatureTask {
  id: string
  title: string
  position: number
  objective: string
  interfaces: string[]
  constraints: string[]
  done_when: string[]
  delivery?: TaskDelivery | null
}

interface TaskDelivery {
  summary: string
  commands: string[]
  integration_commands?: string[]
  artifacts: { path: string; label: string }[]
}

export interface PlannerProfile {
  name: string
  provider: string
  model: string | null
  effort: string | null
  tools: string[]
  skills?: string[]
}

export interface Project {
  id: number
  name: string
  key: string
  repository_path: string
  default_branch: string
  integration_branch: string
  validation_commands: string[]
}

export interface Plan {
  revision: number
  brief_markdown: string
  plan_markdown: string
  metadata: {
    title?: string
    description?: string
    key_points?: string[]
    pipeline?: Pipeline
    child_delivery?: TaskDelivery | null
    implementation_tasks?: (ImplementationTask | FeatureTask)[]
    technical_packages?: ImplementationTask[]
    technical_package_index?: number
    planner_profile?: PlannerProfile
    amendment?: { summary: string; reason: string }
    validation_commands?: string[]
    skills?: string[]
    packages?: string[]
    implementation_phases?: string[]
    [key: string]: unknown
  }
  approved_at: string | null
}

export interface AgentExecution {
  task_id: string
  profile_id: number | null
  profile: string
  provider: string
  model: string
  recorded_at?: string
  session_id?: string
  configuration_id?: string | null
  configuration?: Record<string, unknown>
}

export interface Task {
  intervention?: string
  id: string
  project_id: number
  title: string
  goal: string
  prompt_path: string | null
  status: TaskStatus
  stage: string
  updated_at: string
  completed_at?: string
  priority: number
  version: number
  approved_plan_revision: number | null
  branch_name: string | null
  worktree_path: string | null
  checkpoint_sha: string | null
  planning_question: { text: string } | null
  parent_task_id?: string | null
  parent_title?: string | null
  subtask_position?: number | null
  subtask_count?: number
  superseded_at?: string | null
  replan_allowed?: boolean
  technical_replan_allowed?: boolean
  validation_amendment?: {
    parent_id: string
    child_id: string
    base_revision: number
    revision: number
    status: 'pending' | 'approved' | 'rejected'
    reason: string
    changes: { before: string; after: string }[]
  }
  delete_allowed?: boolean
  agent_execution?: AgentExecution | null
  agent_history?: AgentExecution[]
  agent_metrics?: {
    jobs: number
    completed: number
    failed: number
    verified: number
    validation_failed: number
    duration_seconds: number
    by_profile: {
      profile: string
      model_provider: string
      model: string
      jobs: number
      completed: number
      failed: number
      verified: number
      validation_failed: number
      retries: number
      duration_seconds: number
    }[]
  }
  used_skills?: string[]
  skill_revisions?: Record<string, string[]>
  loaded_packages?: Record<string, string[]>
  plan: Plan | null
  attempts?: {
    number: number
    outcome: string | null
    error_fingerprint: string | null
    progress: Record<string, unknown>
    artifact_path: string | null
    created_at: string
    updated_at?: string
    checkpoint_sha?: string | null
    model_calls?: number
    tool_calls?: number | null
    output_tokens?: number
    output_limits?: {
      recorded_at: string | null
      model: string | null
      output_tokens: number | null
      max_output_tokens: number | null
      reasoning_only: boolean | null
    }[]
  }[]
  validations?: {
    id?: number
    attempt?: number | null
    command: string
    exit_code: number | null
    classification: string
    summary: string
    failure_count: number | null
    artifact_path: string | null
    created_at: string
  }[]
  escalations?: {
    reason: string
    status: string
    diagnosis: string | null
    strategy: string | null
    created_at: string
  }[]
  events?: Event[]
  idle_timeouts?: Event[]
  scope_warnings?: Event[]
  start_checkpoint_sha?: string | null
  model_cost?: {
    calls: number
    priced_calls: number
    unpriced_calls: number
    recovered_calls?: number
    subscription_calls?: number
    cost_sources?: string[]
    cost_usd: string | null
    currency: string
    started_at: string | null
    input_tokens: number
    output_tokens: number
    cache_read_tokens: number
    cache_write_tokens: number
    cache_write_1h_tokens?: number
    by_task?: {
      task_id: string
      title: string
      is_parent: boolean
      superseded: boolean
      calls: number
      cost_usd: string | null
      priced_calls: number
      unpriced_calls: number
      subscription_calls: number
    }[]
    by_model: {
      model_provider: string | null
      model: string | null
      profile: string
      calls: number
      priced_calls: number
      subscription_calls?: number
      cost_usd: string | null
      cost_sources?: string[]
      input_tokens?: number
      output_tokens?: number
      cache_read_tokens?: number
      cache_write_tokens?: number
      cache_write_1h_tokens?: number
    }[]
  }
}

export interface DiscoveryProposal {
  id: string
  title: string
  megaprompt: string
  depends_on: string[]
  plan_draft?: Pick<Plan, 'brief_markdown' | 'plan_markdown' | 'metadata'> | null
  draft_source?: string | null
  planning_error?: string | null
  brief_markdown?: string
  plan_markdown?: string
  metadata?: Plan['metadata']
  created_task_id?: string
  validation_error?: string
}

export interface FixProposal {
  action: 'revise_task' | 'revise_parent' | ''
  summary: string
  brief_markdown: string
  plan_markdown: string
  package: ImplementationTask | null
  packages: FeatureTask[]
  validation_error?: string
}

export interface DiscoveryState {
  summary?: string
  findings?: string[]
  decisions?: string[]
  unresolved_questions?: string[]
  inspected_resources?: string[]
  commands?: string[]
  task_proposals?: DiscoveryProposal[]
  fix_proposal?: FixProposal | null
}

export interface DiscoveryMessage {
  id: number
  sequence: number
  role: 'user' | 'assistant' | 'tool' | 'system'
  content: string
  metadata: Record<string, unknown>
  created_at: string
}

export interface Discovery {
  id: number
  project_id: number
  task_id: string | null
  title: string
  status: 'OPEN' | 'CLOSED'
  state: DiscoveryState
  final_summary: string | null
  last_active_at: string
  closed_at: string | null
  current_turn: { id: number; status: string; kind: string; cancel_requested_at: string | null; error: string | null } | null
  messages?: DiscoveryMessage[]
}

export interface Event {
  sequence: number
  task_id: string | null
  discovery_id: number | null
  type: string
  payload: Record<string, unknown>
  created_at: string
}

export type PipelineResource = {
  id: number
  name: string
  kind: 'kubernetes' | 'registry' | 'variable' | 'secret' | 'file'
  endpoint?: string
  username?: string
  value?: string
  tags?: string[]
  is_default: boolean
}

export type Standards = { development?: string | null; deployment?: string | null }

export type PipelineConfig = {
  standards?: Standards
  registry: number | null
  build: number | null
  test: number | null
  prod: number | null
  build_namespace: string
  test_namespace: string | null
  prod_namespace: string | null
  inputs: number[]
}

export type Pipeline = {
  environment: 'prod' | 'test' | 'workflow'
  resources: Record<string, { name: string }>
  namespace?: string
  build_namespace?: string
  workflow?: string
  task_id?: string
  source?: number
  image?: string
  verified?: boolean
  review_id?: number
  artifacts?: string[]
  jobs?: {name: string; result: string; steps: {name: string; result: string; ms: number}[]}[]
}
export type PipelineRequest = {environment?: 'test' | 'prod'; workflow?: string; source?: number}
export type PipelinePreview = {pipeline: Pipeline; project_id: number; commit: string; token: string}

export interface ActionDefinition {
  pipeline?: Pipeline
  key: string
  name: string
  runner: string
  env_file: string | null
  commands: string[]
}

export interface ActionCatalog {
  project_id: number
  commit_sha: string | null
  branch: string | null
  dirty_paths: string[]
  actions: ActionDefinition[]
  workflows?: string[]
  error: string | null
}

export interface ActionStep {
  position: number
  command: string
  status: string
  started_at: string | null
  finished_at: string | null
  exit_code: number | null
  log_start: number | null
  log_end: number | null
}

export interface ActionRun {
  id: number
  project_id: number
  action_key: string
  action_name: string
  definition: ActionDefinition
  runner_name: string
  runner_snapshot: Record<string, unknown>
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled' | 'interrupted'
  internal_stage: string
  commit_sha: string
  branch_name: string | null
  origin: string | null
  env_file: string | null
  env_names: string[]
  requested_at: string
  started_at: string | null
  finished_at: string | null
  cancel_requested_at: string | null
  current_step: number | null
  workspace_path: string | null
  artifact_path: string
  secret_path: string | null
  log_offset: number
  recent_output: string
  exit_code: number | null
  error: string | null
  cleanup_pending: boolean
  steps: ActionStep[]
}

export interface ConsoleChunk {
  offset: number
  next_offset: number
  text: string
  eof: boolean
}

export interface Runner {
  id: number | null
  name: string
  type: 'local' | 'ssh'
  host?: string
  port?: number
  username?: string
  identity_file?: string
  workspace_root?: string
  enabled: boolean
  fingerprint?: string | null
  pending_fingerprint?: string | null
  last_check_ok: boolean | null
  last_check_error?: string | null
  last_checked_at?: string | null
}

export interface ModelProvider {
  id: number
  name: string
  slug: string
  kind: 'openai-compatible' | 'pi-subscription'
  base_url: string
  credential_configured: boolean
  credential_hint: string | null
  compatibility: Record<string, unknown>
  refresh_interval_minutes: number
  last_refresh_status: string
  last_refresh_error: string | null
  active: boolean
}

export interface ProviderBalance {
  status: 'available' | 'subscription' | 'unsupported' | 'error'
  currency: string | null
  total_credits: string | null
  total_usage: string | null
  remaining: string | null
  checked_at: string
  error_code: string | null
}

export interface SubscriptionLogin {
  id: string
  status: 'starting' | 'waiting' | 'connected' | 'failed' | 'cancelled'
  user_code: string | null
  verification_uri: string | null
  expires_in: number
  message: string | null
}

export interface AvailableModel {
  id: number
  model_provider_id: number
  model_provider_name: string | null
  external_id: string
  display_name: string | null
  status: 'AVAILABLE' | 'UNAVAILABLE'
  discovered_context_window: number | null
  discovered_max_tokens: number | null
  context_window_override: number | null
  max_tokens_override: number | null
  effective_context_window: number | null
  effective_max_tokens: number | null
  reserve_tokens: number | null
  keep_recent_tokens: number | null
  selectable: boolean
}

export interface PiSettings {
  standards?: Standards
  compaction_enabled: boolean
  reserve_percent: number
  keep_recent_percent: number
  default_packages: string[]
  default_skills: string[]
}

export interface AgentProfileSettings {
  name: string
  provider: string
  effort: string | null
  permissions: Record<string, unknown>
  default_skills: string[]
  default_packages: string[]
  required_skills: string[]
  context_policy: Record<string, unknown>
  execution_policy?: {
    max_attempts?: number
    max_escalations?: number
    max_tool_calls?: number
    max_cost_usd?: string
  }
  context_limits?: {
    model_context_window: number
    context_window: number
    output_tokens: number
    reserve_tokens: number
    keep_recent_tokens: number
    usable_input_tokens: number
    context_pack_budget_tokens: number | null
  } | null
  active: boolean
  available_model_id: number | null
}

export interface AgentSkill {
  name: string
  source: 'carlo' | 'managed'
  revision: string | null
  required_profiles: string[]
}

export interface AgentPackage {
  name: string
  revision: string | null
  id?: number
  source?: string
  enabled?: boolean
  pinned?: boolean
  is_default?: boolean
  active_version?: string | null
  resources?: Record<string, string[]>
  last_update_status?: string
  last_update_error?: string | null
}

export interface DownloadArtifact {
  id: string
  delivery_id: number
  project_id: number
  project_name: string
  project_key: string
  task_id: string
  task_title: string
  commit_sha: string
  name: string
  label: string
  size_bytes: number
  sha256: string
  instructions: string
  verified: boolean
  created_at: string
  url: string
}

export interface DiscoveryBinary {
  platform: 'darwin-arm64' | 'linux-amd64' | 'windows-amd64'
  name: string
  url: string
}

export type TestReport = {
  cases: { name: string; status: string; duration?: string | number | null; detail: string }[]
  screenshots: { file: string; name: string; test: string | null }[]
  errors: string[]
}

export interface Api {
  workerStartup(): Promise<Event | null>
  importDownload(projectId: number, input: { task_id: string; path: string; label: string; instructions: string }): Promise<DownloadArtifact[]>
  listDownloads(projectId?: number, taskId?: string, before?: number): Promise<{ items: DownloadArtifact[]; next_before: number | null }>
  listDiscoveryBinaries(): Promise<DiscoveryBinary[]>
  me(): Promise<User>
  login(username: string, password: string): Promise<User>
  logout(): Promise<void>
  listProjects(): Promise<Project[]>
  listProjectFiles(projectId: number): Promise<string[]>
  getProjectFile(projectId: number, path: string): Promise<{ path: string; content: string }>
  listTasks(): Promise<Task[]>
  listDiscoveries(projectId?: number): Promise<Discovery[]>
  getDiscovery(id: number): Promise<Discovery>
  createDiscovery(input: { project_id: number; title?: string; message: string }): Promise<Discovery>
  sendDiscoveryMessage(id: number, content: string, files?: File[]): Promise<Discovery>
  uploadDiscoveryScreenshot(id: number, file: File): Promise<Discovery>
  stopDiscovery(id: number): Promise<Discovery>
  closeDiscovery(id: number): Promise<Discovery>
  deleteDiscovery(id: number): Promise<void>
  createDiscoveryTasks(id: number, proposalIds?: string[], deployTest?: boolean): Promise<Task[]>
  reworkChat(taskId: string): Promise<Discovery>
  applyDiscoveryFix(id: number): Promise<Task>
  getTask(id: string): Promise<Task>
  getValidationLog(taskId: string, validationId: number): Promise<{ content: string; tail_bytes: number }>
  getValidationReport(taskId: string, validationId: number): Promise<TestReport>
  deleteTask(id: string): Promise<void>
  createProject(input: Pick<Project, 'name' | 'key' | 'repository_path'>): Promise<Project>
  createTask(input: Pick<Task, 'project_id' | 'title' | 'goal'> & { prompt_filename?: string }): Promise<Task>
  startPlanning(id: string): Promise<Task>
  replanTask(id: string, note?: string): Promise<Task>
  replanTechnicalTask(id: string, note?: string): Promise<Task>
  reworkTask(id: string): Promise<Task>
  retrySubtask(id: string): Promise<Task>
  stopTask(id: string): Promise<Task>
  holdTask(id: string): Promise<Task>
  resumeTask(id: string): Promise<Task>
  reorderTasks(taskIds: string[]): Promise<Task[]>
  answerPlanning(id: string, answer: string): Promise<Task>
  approvePlan(id: string, revision: number, version: number, accept?: boolean, deployTest?: boolean): Promise<Task>
  resources(): Promise<PipelineResource[]>
  saveResource(input: Omit<PipelineResource, 'id'> & {encoded?: boolean}, id?: number): Promise<PipelineResource>
  deleteResource(id: number): Promise<void>
  testResource(id: number, namespace: string): Promise<{ok: boolean; build?: boolean; deploy?: boolean}>
  pipeline(projectId: number): Promise<{config: PipelineConfig; release: string; defaults: Standards}>
  savePipeline(projectId: number, input: PipelineConfig): Promise<PipelineConfig>
  previewPipeline(projectId: number, input: PipelineRequest): Promise<PipelinePreview>
  runPipeline(projectId: number, input: PipelineRequest & { token: string; confirm_production?: true }): Promise<ActionRun>
  listProjectActions(projectId: number): Promise<ActionCatalog>
  listActionRuns(projectId?: number): Promise<ActionRun[]>
  getActionRun(id: number): Promise<ActionRun>
  createActionRun(projectId: number, actionKey: string): Promise<ActionRun>
  getActionConsole(id: number, offset?: number): Promise<ConsoleChunk>
  cancelActionRun(id: number): Promise<ActionRun>
  listRunners(): Promise<Runner[]>
  createRunner(input: Omit<Runner, 'id' | 'enabled' | 'last_check_ok'>): Promise<Runner>
  updateRunner(id: number, input: Partial<Runner>): Promise<Runner>
  trustRunner(id: number, fingerprint: string): Promise<Runner>
  testRunner(id: number): Promise<Runner>
  listModelProviders(): Promise<ModelProvider[]>
  startChatGPTLogin(): Promise<SubscriptionLogin>
  getChatGPTLogin(id: string): Promise<SubscriptionLogin>
  cancelChatGPTLogin(id: string): Promise<void>
  disconnectChatGPT(): Promise<void>
  createModelProvider(input: { name: string; slug: string; base_url: string; api_key?: string }): Promise<ModelProvider>
  updateModelProvider(id: number, input: Partial<ModelProvider> & { api_key?: string }): Promise<ModelProvider>
  deleteModelProvider(id: number): Promise<void>
  refreshModelProvider(id: number): Promise<void>
  getModelProviderBalance(id: number): Promise<ProviderBalance>
  listModels(): Promise<AvailableModel[]>
  updateModel(id: number, input: { context_window_override?: number | null; max_tokens_override?: number | null }): Promise<AvailableModel>
  getPiSettings(): Promise<PiSettings>
  updatePiSettings(input: Partial<PiSettings>): Promise<PiSettings>
  listAgentProfiles(): Promise<AgentProfileSettings[]>
  listSkills(): Promise<AgentSkill[]>
  listPackages(): Promise<AgentPackage[]>
  createPackage(input: { source: string; is_default: boolean }): Promise<AgentPackage>
  updatePackage(id: number, input: { enabled?: boolean; is_default?: boolean }): Promise<AgentPackage>
  refreshPackage(id: number): Promise<AgentPackage>
  deletePackage(id: number): Promise<void>
  updateAgentProfile(name: string, input: Partial<AgentProfileSettings>): Promise<AgentProfileSettings>
  events(
    onEvent: (event: Event) => void,
    onStatus?: (connected: boolean) => void,
    onAuthenticationRequired?: () => void,
  ): () => void
}

async function request<T>(path: string, init?: RequestInit, requireAuthentication = true): Promise<T> {
  const response = await fetch(path, {
    credentials: 'same-origin',
    ...init,
    headers: { ...(init?.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }), ...init?.headers },
  }).catch((cause: unknown) => {
    if (cause instanceof Error && cause.name === 'AbortError') throw cause
    throw new Error(t("api.connessione_a_carlo_non_riuscita_controlla_la_rete"), { cause })
  })
  if (!response.ok) {
    if (response.status === 401 && requireAuthentication) throw new AuthenticationRequired()
    const detail = await response.json().catch(() => ({ detail: response.statusText }))
    const failure = detail.detail
    throw new Error(failure && typeof failure === 'object' && typeof failure.code === 'string'
      ? t(failure.code, failure.params || {})
      : typeof failure === 'string' ? errorMessage(failure) : t("api.request_failed", { status: response.status }))
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

export const httpApi: Api = {
  listDiscoveryBinaries: () => request('/api/downloads/carlo/discovery'),
  importDownload: (projectId, input) => request(`/api/projects/${projectId}/downloads`, { method: 'POST', body: JSON.stringify(input) }),
  listDownloads: (projectId, taskId, before) => {
    const query = new URLSearchParams()
    if (projectId) query.set('project_id', String(projectId))
    if (taskId) query.set('task_id', taskId)
    if (before) query.set('before', String(before))
    return request(`/api/downloads?${query}`)
  },
  me: () => request('/api/auth/me'),
  login: (username, password) => request('/api/auth/login', {
    method: 'POST',
    body: JSON.stringify({ username, password }),
  }, false),
  logout: () => request('/api/auth/logout', { method: 'POST' }),
  listProjects: () => request('/api/projects'),
  workerStartup: () => request('/api/settings/worker-startup'),
  listProjectFiles: (id) => request(`/api/projects/${id}/files`),
  getProjectFile: (id, path) => request(`/api/projects/${id}/file?path=${encodeURIComponent(path)}`),
  listTasks: () => request('/api/tasks'),
  listDiscoveries: (projectId) => request(`/api/discoveries${projectId ? `?project_id=${projectId}` : ''}`),
  getDiscovery: (id) => request(`/api/discoveries/${id}`),
  createDiscovery: (input) => request('/api/discoveries', { method: 'POST', body: JSON.stringify(input) }),
  sendDiscoveryMessage: async (id, content, files = []) => {
    if (!files.length) return request(`/api/discoveries/${id}/messages`, { method: 'POST', body: JSON.stringify({ content }) })
    const body = new FormData()
    body.append('content', content)
    files.forEach((file) => body.append('files', file))
    return request<Discovery>(`/api/discoveries/${id}/messages/attachments`, { method: 'POST', body })
  },
  uploadDiscoveryScreenshot: async (id, file) => {
    const body = new FormData()
    body.append('file', file)
    return request<Discovery>(`/api/discoveries/${id}/screenshots`, { method: 'POST', body })
  },
  stopDiscovery: (id) => request(`/api/discoveries/${id}/stop`, { method: 'POST' }),
  closeDiscovery: (id) => request(`/api/discoveries/${id}/close`, { method: 'POST' }),
  deleteDiscovery: (id) => request(`/api/discoveries/${id}`, { method: 'DELETE' }),
  createDiscoveryTasks: (id, proposalIds = [], deployTest) => request(`/api/discoveries/${id}/tasks`, { method: 'POST', body: JSON.stringify({ proposal_ids: proposalIds, deploy_test: deployTest }) }),
  reworkChat: (taskId) => request(`/api/tasks/${taskId}/rework-chat`, { method: 'POST' }),
  applyDiscoveryFix: (id) => request(`/api/discoveries/${id}/apply-fix`, { method: 'POST' }),
  getTask: (id) => request(`/api/tasks/${id}`),
  getValidationLog: (taskId, validationId) => request(`/api/tasks/${taskId}/validations/${validationId}/log`),
  getValidationReport: (taskId, validationId) => request(`/api/tasks/${encodeURIComponent(taskId)}/validations/${validationId}/report`),
  deleteTask: (id) => request(`/api/tasks/${id}`, { method: 'DELETE' }),
  createProject: (input) => request('/api/projects', { method: 'POST', body: JSON.stringify(input) }),
  createTask: (input) => request('/api/tasks', { method: 'POST', body: JSON.stringify(input) }),
  startPlanning: (id) => request(`/api/tasks/${id}/plan`, { method: 'POST' }),
  replanTask: (id, note) => request(`/api/tasks/${id}/replan`, {
    method: 'POST', body: note ? JSON.stringify({ note }) : undefined,
  }),
  replanTechnicalTask: (id, note) => request(`/api/tasks/${id}/replan-technical`, {
    method: 'POST', body: note ? JSON.stringify({ note }) : undefined,
  }),
  reworkTask: (id) => request(`/api/tasks/${id}/rework`, { method: 'POST' }),
  retrySubtask: (id) => request(`/api/tasks/${id}/retry`, { method: 'POST' }),
  stopTask: (id) => request(`/api/tasks/${id}/stop`, { method: 'POST' }),
  holdTask: (id) => request(`/api/tasks/${id}/hold`, { method: 'POST' }),
  resumeTask: (id) => request(`/api/tasks/${id}/resume`, { method: 'POST' }),
  reorderTasks: (taskIds) => request('/api/tasks/reorder', { method: 'POST', body: JSON.stringify({ task_ids: taskIds }) }),
  answerPlanning: (id, answer) => request(`/api/tasks/${id}/plan/answer`, { method: 'POST', body: JSON.stringify({ answer }) }),
  approvePlan: (id, revision, version, accept, deployTest) => request(`/api/tasks/${id}/approve`, {
    method: 'POST',
    body: JSON.stringify({ revision, version, accept, deploy_test: deployTest }),
  }),
  resources: () => request('/api/pipeline-resources'),
  saveResource: (input, id) => request(id ? `/api/pipeline-resources/${id}` : '/api/pipeline-resources', {method: id ? 'PUT' : 'POST', body: JSON.stringify(input)}),
  deleteResource: id => request(`/api/pipeline-resources/${id}`, {method: 'DELETE'}),
  testResource: (id, ns) => request(`/api/pipeline-resources/${id}/test?namespace=${encodeURIComponent(ns)}`, {method: 'POST'}),
  pipeline: id => request(`/api/projects/${id}/pipeline`),
  savePipeline: (id, input) => request(`/api/projects/${id}/pipeline`, {method: 'PUT', body: JSON.stringify(input)}),
  previewPipeline: (id, input) => request(`/api/projects/${id}/pipeline/preview`, {method: 'POST', body: JSON.stringify(input)}),
  runPipeline: (id, input) => request(`/api/projects/${id}/pipeline/runs`, {method: 'POST', body: JSON.stringify(input)}),
  listProjectActions: (projectId) => request(`/api/projects/${projectId}/actions`),
  listActionRuns: (projectId) => request(`/api/action-runs${projectId ? `?project_id=${projectId}` : ''}`),
  getActionRun: (id) => request(`/api/action-runs/${id}`),
  createActionRun: (projectId, actionKey) => request(
    `/api/projects/${projectId}/actions/${encodeURIComponent(actionKey)}/runs`,
    { method: 'POST' },
  ),
  getActionConsole: (id, offset = 0) => request(`/api/action-runs/${id}/console?offset=${offset}`),
  cancelActionRun: (id) => request(`/api/action-runs/${id}/cancel`, { method: 'POST' }),
  listRunners: () => request('/api/runners'),
  createRunner: (input) => request('/api/runners', { method: 'POST', body: JSON.stringify(input) }),
  updateRunner: (id, input) => request(`/api/runners/${id}`, { method: 'PATCH', body: JSON.stringify(input) }),
  trustRunner: (id, fingerprint) => request(`/api/runners/${id}/trust`, {
    method: 'POST', body: JSON.stringify({ fingerprint }),
  }),
  testRunner: (id) => request(`/api/runners/${id}/test`, { method: 'POST' }),
  listModelProviders: () => request('/api/settings/model-providers'),
  startChatGPTLogin: () => request('/api/settings/chatgpt/login', { method: 'POST' }),
  getChatGPTLogin: id => request(`/api/settings/chatgpt/login/${encodeURIComponent(id)}`),
  cancelChatGPTLogin: id => request(`/api/settings/chatgpt/login/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  disconnectChatGPT: () => request('/api/settings/chatgpt', { method: 'DELETE' }),
  createModelProvider: (input) => request('/api/settings/model-providers', {
    method: 'POST', body: JSON.stringify(input),
  }),
  updateModelProvider: (id, input) => request(`/api/settings/model-providers/${id}`, {
    method: 'PATCH', body: JSON.stringify(input),
  }),
  deleteModelProvider: (id) => request(`/api/settings/model-providers/${id}`, { method: 'DELETE' }),
  refreshModelProvider: (id) => request(`/api/settings/model-providers/${id}/refresh`, { method: 'POST' }),
  getModelProviderBalance: (id) => request(`/api/settings/model-providers/${id}/balance`),
  listModels: () => request('/api/settings/models'),
  updateModel: (id, input) => request(`/api/settings/models/${id}`, {
    method: 'PATCH', body: JSON.stringify(input),
  }),
  getPiSettings: () => request('/api/settings/pi'),
  updatePiSettings: (input) => request('/api/settings/pi', {
    method: 'PATCH', body: JSON.stringify(input),
  }),
  listAgentProfiles: () => request('/api/agent-profiles'),
  listSkills: () => request('/api/settings/skills'),
  listPackages: async () => (await request<Array<Record<string, unknown>>>('/api/settings/pi-packages')).map((item) => ({
    ...item,
    name: String(item.identity),
    revision: item.active_version == null ? null : String(item.active_version),
  })) as AgentPackage[],
  createPackage: async (input) => {
    const item = await request<Record<string, unknown>>('/api/settings/pi-packages', { method: 'POST', body: JSON.stringify(input) })
    return { ...item, name: String(item.identity), revision: item.active_version == null ? null : String(item.active_version) } as AgentPackage
  },
  updatePackage: async (id, input) => {
    const item = await request<Record<string, unknown>>(`/api/settings/pi-packages/${id}`, { method: 'PATCH', body: JSON.stringify(input) })
    return { ...item, name: String(item.identity), revision: item.active_version == null ? null : String(item.active_version) } as AgentPackage
  },
  refreshPackage: async (id) => {
    const item = await request<Record<string, unknown>>(`/api/settings/pi-packages/${id}/update`, { method: 'POST' })
    return { ...item, name: String(item.identity), revision: item.active_version == null ? null : String(item.active_version) } as AgentPackage
  },
  deletePackage: (id) => request(`/api/settings/pi-packages/${id}`, { method: 'DELETE' }),
  updateAgentProfile: (name, input) => request(`/api/agent-profiles/${encodeURIComponent(name)}`, {
    method: 'PATCH', body: JSON.stringify(input),
  }),
  events(onEvent, onStatus, onAuthenticationRequired) {
    let closed = false
    let socket: WebSocket | undefined
    let sequence: number | undefined
    let retry: number | undefined
    const connect = () => {
      const protocol = location.protocol === 'https:' ? 'wss' : 'ws'
      socket = new WebSocket(`${protocol}://${location.host}/api/ws${sequence === undefined ? '' : `?after=${sequence}`}`)
      socket.onopen = () => onStatus?.(true)
      socket.onmessage = (message) => {
        const event = JSON.parse(message.data) as Event
        sequence = event.sequence
        if (event.type !== 'connection.ready') onEvent(event)
      }
      socket.onclose = (event) => {
        onStatus?.(false)
        if (event.code === 4401) {
          onAuthenticationRequired?.()
          return
        }
        if (!closed) retry = window.setTimeout(connect, 1500)
      }
    }
    connect()
    return () => {
      closed = true
      if (retry) window.clearTimeout(retry)
      socket?.close()
    }
  },
}

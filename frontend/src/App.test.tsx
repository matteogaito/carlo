import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { App } from './App'
import { ActionsView } from './ActionsView'
import { DiscoveriesView } from './DiscoveriesView'
import {
  AuthenticationRequired,
  httpApi,
  type ActionCatalog,
  type ActionRun,
  type AgentProfileSettings,
  type AgentPackage,
  type AvailableModel,
  type Api,
  type Discovery,
  type ImplementationTask,
  type Project,
  type ModelProvider,
  type Runner,
  type Task,
  type User,
} from './api'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.unstubAllEnvs()
  vi.useRealTimers()
  window.history.replaceState({}, '', '/')
})

it('shows version metadata and opens the changelog timeline from the footer', async () => {
  vi.stubEnv('VITE_CARLO_BUILD_NUMBER', '4')
  vi.stubEnv('VITE_CARLO_BUILD_REVISION', '1c9e92e11a00')
  vi.stubEnv('VITE_CARLO_BUILD_TIME', '2026-12-07T08:00:00Z')
  vi.stubEnv('VITE_CARLO_BUILD_DIRTY', '1')
  render(<App api={api} />)

  const footer = await screen.findByRole('contentinfo', { name: 'Version information' })
  const versionButton = within(footer).getByRole('button', { name: /^CARLO \d+\.\d+\.\d+/ })
  expect(within(footer).getByText('Build #4')).toBeTruthy()
  expect(within(footer).getByText('1c9e92e11a00')).toBeTruthy()
  expect(within(footer).getByText('Uncommitted changes')).toBeTruthy()
  expect(footer.querySelector('time')?.dateTime).toBe('2026-12-07T08:00:00Z')

  await userEvent.click(versionButton)
  const dialog = screen.getByRole('dialog', { name: 'Version history' })
  const builds = within(dialog).getAllByRole('heading', { level: 4 }).map(heading => heading.textContent)
  expect(builds.indexOf('Build #4')).toBeLessThan(builds.indexOf('Build #3'))
  expect(within(dialog).getByText(/isolated Compose stacks/)).toBeTruthy()
  await userEvent.click(within(dialog).getByRole('button', { name: 'Close' }))
  expect(screen.queryByRole('dialog', { name: 'Version history' })).toBeNull()
  expect(document.activeElement).toBe(versionButton)
})

it('distinguishes per-response output limits from the total for an attempt', async () => {
  const stopped: Task = { ...task, attempts: [{
    number: 12, outcome: 'output_limit_reached', error_fingerprint: null, progress: {},
    artifact_path: null, created_at: '2026-12-07T08:21:32Z',
    model_calls: 126, tool_calls: 127, output_tokens: 235989,
    output_limits: [{
      recorded_at: '2026-12-07T10:09:08Z', model: 'Inkling',
      output_tokens: 65536, max_output_tokens: 65536, reasoning_only: true,
    }],
  }] }
  render(<App api={{ ...api, listTasks: async () => [stopped], getTask: async () => stopped }} />)
  await userEvent.click(await screen.findByRole('button', { name: /CAR-1.*Login flow/i }))
  const label = screen.getByText('Truncated responses: 1', { exact: false })
  await userEvent.click(label.closest('summary')!)
  expect(screen.getByText(/126 model calls.*127 tool calls.*235,989 output tokens/)).toBeTruthy()
  expect(screen.getByText(/65,536 \/ 65,536 output tokens in one response/)).toBeTruthy()
  expect(screen.getByText(/Reasoning only/)).toBeTruthy()
})

it('shows new model cost coverage and refreshes parent totals after child responses', async () => {
  window.history.replaceState({}, '', '/?task=CAR-1')
  const parent = { ...task, subtask_count: 1, model_cost: {
    calls: 0, priced_calls: 0, unpriced_calls: 0, cost_usd: null as string | null,
    currency: 'USD', started_at: null as string | null, input_tokens: 0, output_tokens: 0,
    cache_read_tokens: 0, cache_write_tokens: 0,
    by_model: [] as { model_provider: string | null; model: string | null; profile: string; calls: number; priced_calls: number; cost_usd: string | null }[],
  } }
  let receive: ((event: import('./api').Event) => void) | undefined
  render(<App api={{ ...api, getTask: async () => ({ ...parent, model_cost: { ...parent.model_cost } }), events: (callback) => { receive = callback; return () => {} } }} />)
  const costs = await screen.findByRole('region', { name: 'Model costs' })
  expect(within(costs).getByText('No model calls recorded yet.')).toBeTruthy()
  expect(within(costs).queryByText('$0.0000')).toBeNull()
  Object.assign(parent.model_cost, {
    calls: 3, priced_calls: 2, unpriced_calls: 1, cost_usd: '0.30', started_at: '2026-11-14T22:00:00Z',
    input_tokens: 100, output_tokens: 50,
    by_model: [{ model_provider: 'gpt', model: 'gpt-6.1-sol', profile: 'implementation', calls: 3, priced_calls: 2, cost_usd: '0.30' }],
  })
  receive?.({ sequence: 500, task_id: 'CAR-2', discovery_id: null, type: 'model.usage', created_at: '', payload: { parent_task_id: 'CAR-1' } })
  receive?.({ sequence: 501, task_id: 'CAR-2', discovery_id: null, type: 'pi.step', created_at: '', payload: {} })
  await waitFor(() => expect(within(costs).getByRole('status', { name: 'Model cost total' }).textContent).toContain('$0.3000'))
  expect(within(costs).getByText(/1 call.*unknown cost/)).toBeTruthy()
  expect(within(costs).getByText('Includes this task and its subtasks.')).toBeTruthy()
})

it('shows reconciled parent-only and per-subtask costs including subscription and missing history', async () => {
  window.history.replaceState({}, '', '/?task=CAR-1')
  const rows = [
    { task_id: 'CAR-1', title: 'Parent planning', is_parent: true, superseded: false, calls: 1, cost_usd: '0.01', priced_calls: 1, unpriced_calls: 0, subscription_calls: 0 },
    { task_id: 'CAR-2', title: 'Implementation', is_parent: false, superseded: false, calls: 2, cost_usd: '0.02', priced_calls: 1, unpriced_calls: 1, subscription_calls: 0 },
    { task_id: 'CAR-3', title: 'Old work', is_parent: false, superseded: true, calls: 1, cost_usd: '0.03', priced_calls: 1, unpriced_calls: 0, subscription_calls: 0 },
    { task_id: 'CAR-4', title: 'Pro work', is_parent: false, superseded: false, calls: 1, cost_usd: null, priced_calls: 0, unpriced_calls: 0, subscription_calls: 1 },
    { task_id: 'CAR-5', title: 'Not started', is_parent: false, superseded: false, calls: 0, cost_usd: null, priced_calls: 0, unpriced_calls: 0, subscription_calls: 0 },
  ]
  const parent: Task = { ...task, subtask_count: 4, model_cost: {
    calls: 5, cost_usd: '0.06', priced_calls: 3, unpriced_calls: 1, subscription_calls: 1,
    currency: 'USD', started_at: null, input_tokens: 100, output_tokens: 10, cache_read_tokens: 0, cache_write_tokens: 0,
    by_model: [], by_task: rows,
  } }
  render(<App api={{ ...api, getTask: async () => parent }} />)
  const table = await screen.findByRole('region', { name: 'Cost by task' })
  expect(within(table).getByText('Parent’s own work')).toBeTruthy()
  expect(within(table).getByText('Replaced by a replan · cost retained')).toBeTruthy()
  const partial = within(table).getByRole('row', { name: /CAR-2/ })
  expect(partial.textContent).toContain('$0.0200 + unknown')
  const subscription = within(table).getByRole('row', { name: /CAR-4/ })
  expect(subscription.textContent).toContain('Included in subscription')
  const empty = within(table).getByRole('row', { name: /CAR-5/ })
  expect(empty.textContent).toContain('Not recorded')
  expect(within(table).queryByText('$0.0000')).toBeNull()
})

const task: Task = {
  id: 'CAR-1',
  project_id: 1,
  title: 'Login flow',
  goal: 'Add login',
  prompt_path: null,
  status: 'IN_PROGRESS',
  stage: 'validating',
  priority: 0,
  version: 3,
  approved_plan_revision: 1,
  branch_name: 'CAR-1-login-flow',
  worktree_path: '/tmp/CAR-1-login-flow',
  checkpoint_sha: 'abc1234',
  planning_question: null,
  updated_at: '2026-09-05T08:00:00Z',
  plan: {
    revision: 1,
    brief_markdown: '# Brief',
    plan_markdown: '# Plan',
    metadata: { validation_commands: ['pytest -q'], skills: ['testing'], implementation_phases: ['Add the login endpoint', 'Validate the browser flow'] },
    approved_at: '2026-08-16T08:00:00Z',
  },
  validations: [{
    command: 'pytest -q',
    exit_code: 1,
    classification: 'PARTIALLY_VERIFIED',
    summary: '2 failed',
    failure_count: 2,
    artifact_path: '/tmp/validation.log',
    created_at: '2026-08-16T08:01:00Z',
  }],
}

const api: Api = {
  ...httpApi,
  workerStartup: async () => null,
  importDownload: async () => [],
  listDownloads: async () => ({ items: [], next_before: null }),
  listDiscoveryBinaries: async () => [],
  me: async () => ({ username: 'admin', role: 'admin' }),
  login: async () => ({ username: 'admin', role: 'admin' }),
  logout: async () => undefined,
  listProjects: async () => [],
  listTasks: async () => [task],
  listDiscoveries: async () => [],
  getDiscovery: async () => { throw new Error('unused') },
  createDiscovery: async () => { throw new Error('unused') },
  sendDiscoveryMessage: async () => { throw new Error('unused') },
  uploadDiscoveryScreenshot: async () => { throw new Error('unused') },
  stopDiscovery: async () => { throw new Error('unused') },
  closeDiscovery: async () => { throw new Error('unused') },
  deleteDiscovery: async () => undefined,
  createDiscoveryTasks: async () => [],
  reworkChat: async () => { throw new Error('unused') },
  applyDiscoveryFix: async () => { throw new Error('unused') },
  getTask: async () => task,
  getValidationLog: async () => ({ content: 'Full validation output', tail_bytes: 64000 }),
  getValidationReport: async () => ({ cases: [], screenshots: [], errors: [] }),
  deleteTask: async () => undefined,
  createProject: async () => { throw new Error('unused') },
  createTask: async () => { throw new Error('unused') },
  startPlanning: async () => task,
  replanTask: async () => task,
  replanTechnicalTask: async () => task,
  reworkTask: async () => task,
  retrySubtask: async () => task,
  stopTask: async () => task,
  holdTask: async () => task,
  resumeTask: async () => task,
  reorderTasks: async () => [task],
  answerPlanning: async () => task,
  approvePlan: async () => task,
  listProjectFiles: async () => [],
  getProjectFile: async () => { throw new Error('unused') },
  listProjectActions: async () => ({ project_id: 1, commit_sha: 'abc', branch: 'main', dirty_paths: [], actions: [], error: null }),
  listActionRuns: async () => [],
  getActionRun: async () => { throw new Error('unused') },
  createActionRun: async () => { throw new Error('unused') },
  getActionConsole: async () => ({ offset: 0, next_offset: 0, text: '', eof: true }),
  cancelActionRun: async () => { throw new Error('unused') },
  listRunners: async () => [],
  createRunner: async () => { throw new Error('unused') },
  updateRunner: async () => { throw new Error('unused') },
  trustRunner: async () => { throw new Error('unused') },
  testRunner: async () => { throw new Error('unused') },
  listModelProviders: async () => [],
  startChatGPTLogin: async () => { throw new Error('not mocked') },
  getChatGPTLogin: async () => { throw new Error('not mocked') },
  cancelChatGPTLogin: async () => {},
  disconnectChatGPT: async () => {},
  createModelProvider: async () => { throw new Error('unused') },
  updateModelProvider: async () => { throw new Error('unused') },
  deleteModelProvider: async () => undefined,
  refreshModelProvider: async () => undefined,
  listModels: async () => [],
  updateModel: async () => { throw new Error('unused') },
  getPiSettings: async () => ({ compaction_enabled: true, reserve_percent: 10, keep_recent_percent: 20, default_packages: ['superpowers', 'ponytail'], default_skills: [] }),
  updatePiSettings: async () => ({ compaction_enabled: true, reserve_percent: 10, keep_recent_percent: 20, default_packages: ['superpowers', 'ponytail'], default_skills: [] }),
  listAgentProfiles: async () => [],
  listSkills: async () => [],
  listPackages: async () => [],
  createPackage: async (input) => ({ name: input.source, revision: null }),
  updatePackage: async () => ({ name: 'package', revision: null }),
  refreshPackage: async () => ({ name: 'package', revision: null }),
  deletePackage: async () => undefined,
  updateAgentProfile: async () => { throw new Error('unused') },
  events: () => () => undefined,
}

const discoverySample: Discovery = {
  id: 8, project_id: 1, title: 'Discovery layout', status: 'OPEN', task_id: null,
  state: { summary: '', findings: [], decisions: [], unresolved_questions: [], inspected_resources: [], commands: [], task_proposals: [] },
  final_summary: null, last_active_at: '', closed_at: null, current_turn: null,
  messages: [{ id: 1, sequence: 1, role: 'assistant', content: 'Existing answer', metadata: {}, created_at: '' }],
}

it('streams without refetching on every token and serializes persisted refreshes', async () => {
  let release: (value: Discovery) => void = () => undefined
  const pending = new Promise<Discovery>((resolve) => { release = resolve })
  const getDiscovery = vi.fn().mockResolvedValueOnce(discoverySample).mockReturnValueOnce(pending).mockResolvedValue(discoverySample)
  const listDiscoveries = vi.fn(async () => [discoverySample])
  const discoveryApi = { ...api, getDiscovery, listDiscoveries }
  const setError = vi.fn()
  const { rerender } = render(<DiscoveriesView api={discoveryApi} projects={[]} event={null} setError={setError} />)
  await userEvent.click(await screen.findByRole('button', { name: /Discovery layout/ }))
  expect(await screen.findByText('Existing answer')).toBeTruthy()
  vi.useFakeTimers()
  for (let sequence = 1; sequence <= 100; sequence++) {
    rerender(<DiscoveriesView api={discoveryApi} projects={[]} setError={setError} event={{ sequence, task_id: null, discovery_id: 8, type: 'discovery.message.delta', payload: { delta: 'x' }, created_at: '' }} />)
  }
  expect(getDiscovery).toHaveBeenCalledTimes(1)
  expect(listDiscoveries).toHaveBeenCalledTimes(1)
  const event = { sequence: 101, task_id: null, discovery_id: 8, type: 'discovery.turn.completed', payload: {}, created_at: '' }
  rerender(<DiscoveriesView api={discoveryApi} projects={[]} event={event} setError={setError} />)
  await act(async () => { vi.advanceTimersByTime(250) })
  expect(getDiscovery).toHaveBeenCalledTimes(2)
  rerender(<DiscoveriesView api={discoveryApi} projects={[]} event={{ ...event, sequence: 102, type: 'discovery.proposal.planned' }} setError={setError} />)
  await act(async () => { vi.advanceTimersByTime(250) })
  expect(getDiscovery).toHaveBeenCalledTimes(2)
  await act(async () => { release(discoverySample) })
  expect(getDiscovery).toHaveBeenCalledTimes(3)
  expect(setError).not.toHaveBeenCalled()
})

it('keeps the conversation and draft after a refresh failure and recovers on retry', async () => {
  const getDiscovery = vi.fn().mockResolvedValueOnce(discoverySample).mockRejectedValueOnce(new Error('Network unavailable')).mockResolvedValue(discoverySample)
  const discoveryApi = { ...api, listDiscoveries: async () => [discoverySample], getDiscovery }
  const setError = vi.fn()
  const { rerender } = render(<DiscoveriesView api={discoveryApi} projects={[]} event={null} setError={setError} />)
  await userEvent.click(await screen.findByRole('button', { name: /Discovery layout/ }))
  await userEvent.type(screen.getByLabelText('Message'), 'Keep my draft')
  rerender(<DiscoveriesView api={discoveryApi} projects={[]} setError={setError} event={{ sequence: 1, task_id: null, discovery_id: 8, type: 'discovery.turn.completed', payload: {}, created_at: '' }} />)
  expect(await screen.findByText(/Network unavailable/)).toBeTruthy()
  expect((screen.getByLabelText('Message') as HTMLTextAreaElement).value).toBe('Keep my draft')
  expect(screen.getByText('Existing answer')).toBeTruthy()
  await userEvent.click(screen.getByRole('button', { name: 'Retry' }))
  await waitFor(() => expect(screen.queryByText(/Network unavailable/)).toBeNull())
  expect((screen.getByLabelText('Message') as HTMLTextAreaElement).value).toBe('Keep my draft')
  expect(setError).not.toHaveBeenCalled()
})

it('ignores a late response from a previously opened Discovery', async () => {
  const other = { ...discoverySample, id: 9, title: 'Other discussion' }
  let release: (value: Discovery) => void = () => undefined
  const delayed = new Promise<Discovery>((resolve) => { release = resolve })
  const discoveryApi = { ...api, listDiscoveries: async () => [discoverySample, other], getDiscovery: async (id: number) => id === 8 ? delayed : other }
  render(<DiscoveriesView api={discoveryApi} projects={[]} event={null} setError={vi.fn()} />)
  await userEvent.click(await screen.findByRole('button', { name: /Discovery layout/ }))
  await userEvent.click(screen.getByRole('button', { name: /Other discussion/ }))
  await userEvent.type(await screen.findByLabelText('Message'), 'Draft in the other discussion')
  await act(async () => { release(discoverySample) })
  expect(screen.getByRole('heading', { name: 'Other discussion' })).toBeTruthy()
  expect((screen.getByLabelText('Message') as HTMLTextAreaElement).value).toBe('Draft in the other discussion')
})

it('replaces Send with Stop while planning and preserves the draft after stopping', async () => {
  const busy = { ...discoverySample, state: { ...discoverySample.state, task_proposals: [{ id: 'feature', title: 'Feature', megaprompt: 'Implement', depends_on: [] }] }, current_turn: { id: 1, kind: 'message', status: 'RUNNING', cancel_requested_at: null, error: null } }
  const stopDiscovery = vi.fn(async () => ({ ...busy, current_turn: { ...busy.current_turn, status: 'INTERRUPTED' } }))
  const sendDiscoveryMessage = vi.fn(async () => discoverySample)
  render(<DiscoveriesView api={{ ...api, listDiscoveries: async () => [busy], getDiscovery: async () => busy, stopDiscovery, sendDiscoveryMessage }} projects={[]} event={null} setError={vi.fn()} />)
  await userEvent.click(await screen.findByRole('button', { name: /Discovery layout/ }))
  await userEvent.type(screen.getByLabelText('Message'), 'Draft while waiting')
  expect(screen.queryByRole('button', { name: 'Send' })).toBeNull()
  expect(screen.getByText('Planning in progress…')).toBeTruthy()
  fireEvent.submit(document.querySelector('.chat-composer')!)
  expect(sendDiscoveryMessage).not.toHaveBeenCalled()
  await userEvent.click(screen.getByRole('button', { name: 'Stop reasoning' }))
  await waitFor(() => expect(stopDiscovery).toHaveBeenCalledWith(8))
  expect(await screen.findByRole('button', { name: 'Send' })).toBeTruthy()
  expect(screen.getByText('No plan available. Continue the Discovery to complete it.')).toBeTruthy()
  expect((screen.getByLabelText('Message') as HTMLTextAreaElement).value).toBe('Draft while waiting')
})

it('keeps one event subscription when opening and closing task detail', async () => {
  const closeEvents = vi.fn()
  const events = vi.fn(() => closeEvents)
  render(<App api={{ ...api, events }} />)
  await userEvent.click(await screen.findByText('Login flow'))
  await userEvent.click(await screen.findByRole('button', { name: 'Close task detail' }))
  expect(events).toHaveBeenCalledTimes(1)
  expect(closeEvents).not.toHaveBeenCalled()
})

describe('CARLO board', () => {
  it('groups mobile work by urgency and remembers single-stage Kanban without changing desktop', async () => {
    const media = { matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() }
    vi.stubGlobal('matchMedia', () => media)
    const stored = new Map<string, string>()
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => stored.get(key) ?? null,
      setItem: (key: string, value: string) => stored.set(key, value),
    })
    const failed = { ...task, id: 'CAR-2', status: 'FAILED' as const }
    const mobileApi = { ...api, listTasks: async () => [task, failed] }
    const board = render(<App api={mobileApi} />)
    await screen.findByRole('button', { name: /CAR-2 Login/ })
    expect(Array.from(document.querySelectorAll('.phase-group summary'), el => el.textContent)).toEqual(['Failed1', 'In Progress1'])
    expect(within(screen.getByRole('navigation', { name: 'Main views' })).getAllByRole('button')).toHaveLength(4)
    await userEvent.click(screen.getByRole('button', { name: 'Kanban' }))
    expect(screen.queryByRole('button', { name: /CAR-1 Login/ })).toBeNull()
    const picker = screen.getByRole('group', { name: 'Task stages' })
    expect(within(picker).getAllByRole('button')).toHaveLength(6)
    await userEvent.click(within(picker).getByRole('button', { name: /In Progress/ }))
    const page = screen.getByRole('region', { name: 'In Progress' })
    fireEvent.touchStart(page, { touches: [{ clientX: 200, clientY: 100 }] })
    fireEvent.touchEnd(page, { changedTouches: [{ clientX: 60, clientY: 110 }] })
    expect(screen.getByRole('heading', { name: 'Test' })).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: 'Previous stage' }))
    expect(screen.getByRole('button', { name: /CAR-1 Login/ })).toBeTruthy()
    board.unmount()
    render(<App api={mobileApi} />)
    expect(await screen.findByRole('heading', { name: 'Failed' })).toBeTruthy()
    media.matches = false
    act(() => media.addEventListener.mock.lastCall![1]())
    expect(document.querySelectorAll('.board .column')).toHaveLength(6)
    expect(screen.queryByRole('button', { name: 'Kanban' })).toBeNull()
  })

  it('filters mobile projects, opens creation in the selected project and handles an empty board', async () => {
    vi.stubGlobal('matchMedia', () => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() }))
    const project = { id: 1, name: 'Carlo', key: 'CAR', repository_path: '/tmp/carlo', default_branch: 'main', integration_branch: 'main', validation_commands: [] }
    render(<App api={{ ...api, listProjects: async () => [project, { ...project, id: 2, key: 'OPS', name: 'Ops' }] }} />)
    const option = await screen.findByRole('option', { name: 'Ops' })
    const select = screen.getByRole('combobox', { name: 'Projects' })
    await userEvent.selectOptions(select, option)
    expect(screen.getByText('No tasks match the current filters.')).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: '+ Task' }))
    const modal = screen.getByRole('dialog')
    expect((within(modal).getByRole('combobox') as HTMLSelectElement).value).toBe('2')
    expect(document.activeElement).not.toBe(modal.querySelector('input[name="title"]'))
    await userEvent.click(within(modal).getByRole('button', { name: 'Cancel' }))
    await userEvent.selectOptions(select, 'new')
    expect(screen.getByRole('button', { name: 'Create project' })).toBeTruthy()
  })

  it('shows every failed check before the stop policy and loads bounded logs on demand', async () => {
    window.history.replaceState({}, '', '/?task=CAR-1')
    const stamp = '2026-11-25T18:50:00Z'
    const failed: Task = { ...task, status: 'FAILED', stage: 'blocked',
      attempts: [{ number: 48, outcome: 'validation_failed', error_fingerprint: null, progress: {}, artifact_path: null, created_at: stamp }],
      validations: [
        { ...task.validations![0], id: 2, attempt: 48, command: 'xcodebuild full test', summary: 'Existing file at resultBundlePath', exit_code: 64, created_at: stamp },
        { ...task.validations![0], id: 1, attempt: 48, command: 'xcodebuild ui test', summary: 'Xcode tests: 0 passed, 0 failed, 7 skipped.', classification: 'TESTS_SKIPPED', created_at: stamp },
      ],
      events: [{ sequence: 42, task_id: task.id, discovery_id: null, type: 'execution.retry_limit_reached', payload: { reason: 'Advisor consultation limit reached (2/2)' }, created_at: stamp }],
    }
    const getValidationLog = vi.fn(async () => ({ content: 'Complete command output from artifact', tail_bytes: 64000 }))
    render(<App api={{ ...api, getTask: async () => failed, getValidationLog }} />)
    const failure = await screen.findByRole('region', { name: 'Last failure' })
    expect(within(failure).getByText('Existing file at resultBundlePath')).toBeTruthy()
    expect(within(failure).getByText(/0 passed, 0 failed, 7 skipped/)).toBeTruthy()
    const rows = within(failure).getAllByRole('article')
    expect(rows[2].textContent).toContain('Why execution stopped')
    expect(getValidationLog).not.toHaveBeenCalled()
    const details = within(rows[0]).getByText('View log · last 64 KB').parentElement!
    details.setAttribute('open', '')
    fireEvent(details, new Event('toggle'))
    expect(await within(rows[0]).findByText('Complete command output from artifact')).toBeTruthy()
    expect(getValidationLog).toHaveBeenCalledWith('CAR-1', 2)
  })

  it.each([
    ['escalation.failed', { error: 'Advisor plan invalid: changes includes read-only file Sources/Database.swift' }],
    ['execution.budget_exceeded', { reason: 'Tool call budget exceeded: 80 calls allowed' }],
    ['execution.retry_limit_reached', { reason: 'Advisor consultation limit reached (2/2); no further Advisor review was requested.' }],
    ['context_pack.replan_required', { reason: 'Work instructions exceed the context budget' }],
  ])('shows the specific %s reason when the final execution failure has only an outcome', async (type, payload) => {
    window.history.replaceState({}, '', '/?task=CAR-1')
    const reason = 'error' in payload ? payload.error : payload.reason
    const failed: Task = { ...task, status: 'FAILED', stage: 'blocked', events: [
      { sequence: 4, task_id: task.id, discovery_id: null, type: 'execution.failed', payload: { outcome: 'failed' }, created_at: task.updated_at },
      { sequence: 3, task_id: task.id, discovery_id: null, type, payload, created_at: task.updated_at },
      { sequence: 2, task_id: task.id, discovery_id: null, type: 'execution.started', payload: {}, created_at: task.updated_at },
      { sequence: 1, task_id: task.id, discovery_id: null, type: 'planning.failed', payload: { error: 'Old unrelated planning failure' }, created_at: task.updated_at },
    ] }
    render(<App api={{ ...api, listTasks: async () => [failed], getTask: async () => failed }} />)

    const failure = await screen.findByRole('region', { name: 'Last failure' })
    expect(within(failure).getByText(reason!)).toBeTruthy()
    expect(within(failure).queryByText('Old unrelated planning failure')).toBeNull()
    const activity = screen.getByRole('heading', { name: 'Activity' }).parentElement!
    expect(within(activity).getByText(reason!)).toBeTruthy()
  })

  it('explains a child watchdog interruption from the parent and shows the interrupted command', async () => {
    window.history.replaceState({}, '', '/?task=CAR-1')
    const stamp = '2026-12-06T15:11:22Z'
    const at = (sequence: number, type: string, payload: Record<string, unknown>, created_at = stamp) => ({
      sequence, type, payload, created_at, task_id: 'CAR-2', discovery_id: null,
    })
    const parent: Task = { ...task, status: 'FAILED', stage: 'blocked', validations: [], events: [
      { ...at(10, 'subtasks.blocked', { child: 'CAR-2' }), task_id: 'CAR-1' },
    ] }
    const command = 'python -m pytest -q tests/test_ios_client_end_to_end.py 2>&1 | tail -30'
    const child: Task = { ...task, id: 'CAR-2', parent_task_id: 'CAR-1', status: 'FAILED', stage: 'blocked', validations: [], events: [
      at(9, 'execution.failed', { outcome: 'failed' }),
      at(8, 'execution.interrupted', { error: 'Pi produced no events for 600s', interruption: 3, limit: 3 }),
      at(7, 'execution.command_interrupted', { command }),
      at(6, 'execution.interrupted', { error: 'Earlier interruption' }, '2026-12-06T14:58:12Z'),
      at(5, 'execution.command_interrupted', { command: 'Previous test command' }, '2026-12-06T14:58:12Z'),
    ] }
    render(<App api={{ ...api, getTask: async id => id === 'CAR-1' ? parent : child }} />)

    const failure = await screen.findByRole('region', { name: 'Last failure' })
    await userEvent.click(within(failure).getByRole('button', { name: 'Open blocked subtask CAR-2' }))
    expect(await within(failure).findByText('Pi produced no events for 600s')).toBeTruthy()
    expect(within(failure).getByText('Interruption 3 of 3')).toBeTruthy()
    expect(within(failure).getByText(command)).toBeTruthy()
    expect(within(failure).queryByText('Previous test command')).toBeNull()
  })

  it.each([true, false])('shows the failed check prominently even with events available: %s', async (withEvents) => {
    window.history.replaceState({}, '', '/?task=CAR-1')
    const started = '2026-11-15T19:10:00Z'
    const finished = '2026-11-15T19:15:00Z'
    const reason = 'Failed to load the test bundle: mapping process and mapped file have different Team IDs'
    const command = 'xcodebuild test -only-testing:PhotoDiggerUITests/WindowNavigationTests'
    const failed: Task = { ...task, status: 'FAILED', stage: 'blocked',
      attempts: [{ number: 9, outcome: 'validation_failed', error_fingerprint: null, progress: {}, artifact_path: null, created_at: started }],
      validations: [{ command, summary: reason, exit_code: 65, classification: 'PARTIALLY_VERIFIED', failure_count: 1, artifact_path: '/logs/check.log', created_at: finished }],
      events: withEvents ? [
        { sequence: 4, task_id: task.id, discovery_id: null, type: 'execution.failed', payload: { outcome: 'failed' }, created_at: finished },
        { sequence: 3, task_id: task.id, discovery_id: null, type: 'validation.completed', payload: { exit_code: 65, command }, created_at: finished },
        { sequence: 2, task_id: task.id, discovery_id: null, type: 'execution.budget_exceeded', payload: { reason: 'Previous attempt tool budget exceeded' }, created_at: '2026-11-15T18:00:00Z' },
        { sequence: 1, task_id: task.id, discovery_id: null, type: 'execution.started', payload: {}, created_at: '2026-11-15T17:00:00Z' },
      ] : [],
    }
    render(<App api={{ ...api, listTasks: async () => [failed], getTask: async () => failed }} />)

    const failure = await screen.findByRole('region', { name: 'Last failure' })
    expect(within(failure).getByText(command)).toBeTruthy()
    expect(within(failure).getByText(reason)).toBeTruthy()
    expect(within(failure).getByText(/Exit code: 65/)).toBeTruthy()
    expect(within(failure).queryByText('Previous attempt tool budget exceeded')).toBeNull()
    if (withEvents) {
      const activity = screen.getByRole('heading', { name: 'Activity' }).parentElement!
      expect(within(activity).getByText(`Exit code: 65 · ${command}`)).toBeTruthy()
    }
  })

  it('keeps a failed check from an older attempt out of a newer failure', async () => {
    window.history.replaceState({}, '', '/?task=CAR-1')
    const failed: Task = { ...task, status: 'FAILED', stage: 'blocked',
      attempts: [{ number: 9, outcome: 'budget_exceeded', error_fingerprint: null, progress: {}, artifact_path: null, created_at: '2026-11-15T19:00:00Z' }],
      events: [{ sequence: 4, task_id: task.id, discovery_id: null, type: 'execution.budget_exceeded', payload: { reason: 'Current attempt budget exceeded' }, created_at: '2026-11-15T19:15:00Z' }],
      validations: [{ ...task.validations![0], summary: 'Old check failure', created_at: '2026-11-15T18:00:00Z' }],
    }
    render(<App api={{ ...api, listTasks: async () => [failed], getTask: async () => failed }} />)
    const failure = await screen.findByRole('region', { name: 'Last failure' })
    expect(within(failure).getByText('Current attempt budget exceeded')).toBeTruthy()
    expect(within(failure).queryByText('Old check failure')).toBeNull()
  })

  it('does not attribute a previous execution error to a new failed execution', async () => {
    window.history.replaceState({}, '', '/?task=CAR-1')
    const failed: Task = { ...task, status: 'FAILED', stage: 'blocked', events: [
      { sequence: 3, task_id: task.id, discovery_id: null, type: 'execution.failed', payload: { outcome: 'failed' }, created_at: task.updated_at },
      { sequence: 2, task_id: task.id, discovery_id: null, type: 'execution.started', payload: {}, created_at: task.updated_at },
      { sequence: 1, task_id: task.id, discovery_id: null, type: 'escalation.failed', payload: { error: 'Previous execution error' }, created_at: task.updated_at },
    ] }
    render(<App api={{ ...api, listTasks: async () => [failed], getTask: async () => failed }} />)

    const failure = await screen.findByRole('region', { name: 'Last failure' })
    expect(within(failure).queryByText('Previous execution error')).toBeNull()
    expect(within(failure).getByText('CARLO did not record a specific reason for this failure.')).toBeTruthy()
  })

  it('shows durable scope warnings on the parent with their originating child', async () => {
    window.history.replaceState({}, '', '/?task=CAR-1')
    const parent = { ...task, scope_warnings: [{
      sequence: 42, task_id: 'CAR-1', discovery_id: null, type: 'subtask.scope_warning',
      created_at: '2026-11-08T08:00:00Z',
      payload: { child_id: 'CAR-2', attempt: 1, summary: 'Changed files outside the suggested task scope', paths: ['Core/Engine.swift'] },
    }] }
    render(<App api={{ ...api, getTask: async () => parent }} />)
    expect(await screen.findByRole('heading', { name: 'Scope warnings' })).toBeTruthy()
    expect(screen.getByText('Core/Engine.swift')).toBeTruthy()
    expect(screen.getByText(/CAR-2.*attempt 1/)).toBeTruthy()
  })

  it('shows the Advisor diagnosis on the child and requires a decision on the parent', async () => {
    window.history.replaceState({}, '', '/?task=CAR-2')
    const amendment = {
      parent_id: 'CAR-1', child_id: 'CAR-2', base_revision: 1, revision: 2, status: 'pending' as const,
      reason: 'The simulator ID is missing from the environment.',
      changes: [{ before: 'test -n "$SIMULATOR"', after: 'make test-ios' }],
    }
    const parent: Task = { ...task, stage: 'blocked', validation_amendment: amendment,
      plan: { ...task.plan!, revision: 2, approved_at: null } }
    const child: Task = { ...task, id: 'CAR-2', stage: 'blocked', parent_task_id: parent.id,
      validation_amendment: amendment }
    const approvePlan = vi.fn(async () => parent)
    render(<App api={{ ...api, getTask: async id => id === child.id ? child : parent, approvePlan }} />)
    expect(await screen.findByText(amendment.reason)).toBeTruthy()
    expect(screen.getByText(amendment.changes[0].before)).toBeTruthy()
    expect(screen.getByText(amendment.changes[0].after)).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Approve and resume validation' })).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Review on the parent task' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Approve and resume validation' }))
    expect(approvePlan).toHaveBeenCalledWith(parent.id, 2, parent.version)
  })

  it('places Project immediately after Board and opens the file browser', async () => {
    render(<App api={api} />)
    const navigation = await screen.findByRole('navigation', { name: 'Main views' })
    expect(within(navigation).getAllByRole('button').slice(0, 2).map(button => button.textContent)).toEqual(['Board', 'Project'])
    await userEvent.click(within(navigation).getByRole('button', { name: 'Project' }))
    expect(await screen.findByRole('combobox', { name: 'Project' })).toBeTruthy()
  })
  it('opens a task linked from a notification', async () => {
    window.history.replaceState({}, '', '/?task=CAR-1')
    const getTask = vi.fn(async () => task)

    render(<App api={{ ...api, getTask }} />)

    expect(await screen.findByRole('heading', { name: 'Login flow' })).toBeTruthy()
    expect(getTask).toHaveBeenCalledWith('CAR-1')
  })

  it('filters by project and saves the Done age limit and visibility', async () => {
    const stored = new Map<string, string>()
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => stored.get(key) ?? null,
      setItem: (key: string, value: string) => stored.set(key, value),
    })
    const projects: Project[] = [
      { id: 1, name: 'CARLO', key: 'CAR', repository_path: '/tmp/carlo', default_branch: 'main', integration_branch: 'main', validation_commands: [] },
      { id: 2, name: 'Operations', key: 'OPS', repository_path: '/tmp/ops', default_branch: 'main', integration_branch: 'main', validation_commands: [] },
    ]
    const carTask = { ...task, id: 'CAR-1', title: 'Current CARLO work', project_id: 1 }
    const opsTask = { ...task, id: 'OPS-1', title: 'Operations work', project_id: 2, status: 'READY' as const }
    const recentDone = { ...task, id: 'CAR-2', title: 'Recent result', project_id: 1, status: 'DONE' as const, updated_at: new Date(Date.now() - 6 * 86400000).toISOString() }
    const oldDone = { ...recentDone, id: 'CAR-3', title: 'Old result', completed_at: new Date(Date.now() - 8 * 86400000).toISOString() }
    const boardApi = { ...api, listProjects: async () => projects, listTasks: async () => [carTask, opsTask, recentDone, oldDone] }
    const board = render(<App api={boardApi} />)

    const projectBar = await screen.findByRole('navigation', { name: 'Projects' })
    const carFilter = await within(projectBar).findByRole('button', { name: 'CAR · CARLO' })
    expect(carFilter.style.backgroundColor).not.toBe('')
    expect(screen.getByRole('button', { name: /CAR-2.*Recent result/ })).toBeTruthy()
    expect(screen.queryByRole('button', { name: /CAR-3.*Old result/ })).toBeNull()

    await userEvent.click(screen.getByText('Board settings'))
    const days = screen.getByRole('spinbutton', { name: 'Days since completion' })
    expect((days as HTMLInputElement).value).toBe('7')
    fireEvent.change(days, { target: { value: '10' } })
    await userEvent.click(screen.getByRole('button', { name: 'Save board settings' }))
    expect(screen.getByRole('button', { name: /CAR-3.*Old result/ })).toBeTruthy()
    board.unmount()
    render(<App api={boardApi} />)
    expect(await screen.findByRole('button', { name: /CAR-3.*Old result/ })).toBeTruthy()

    await userEvent.click(screen.getByText('Board settings'))
    fireEvent.change(screen.getByRole('spinbutton', { name: 'Days since completion' }), { target: { value: '1' } })
    await userEvent.click(screen.getByRole('checkbox', { name: 'Hide older Done tasks' }))
    await userEvent.click(screen.getByRole('button', { name: 'Save board settings' }))
    expect(screen.getByRole('button', { name: /CAR-3.*Old result/ })).toBeTruthy()

    await userEvent.click(screen.getByRole('button', { name: 'OPS · Operations' }))
    expect(screen.getByRole('button', { name: /OPS-1.*Operations work/ })).toBeTruthy()
    expect(screen.queryByRole('button', { name: /CAR-1.*Current CARLO work/ })).toBeNull()
  })

  it('switches between execution tasks and goals without hiding standalone tasks', async () => {
    const project: Project = { id: 1, name: 'CARLO', key: 'CAR', repository_path: '/tmp/carlo', default_branch: 'main', integration_branch: 'main', validation_commands: [] }
    const parent = { ...task, id: 'CAR-1', title: 'Parent task', subtask_count: 2 }
    const apiChild = { ...task, id: 'CAR-2', title: 'Add API', parent_task_id: 'CAR-1', parent_title: 'Parent task', subtask_position: 0, subtask_count: 0 }
    const uiChild = { ...task, id: 'CAR-3', title: 'Add UI', status: 'READY' as const, parent_task_id: 'CAR-1', parent_title: 'Parent task', subtask_position: 1, subtask_count: 0 }
    const standalone = { ...task, id: 'CAR-4', title: 'Standalone task', status: 'TEST' as const, parent_task_id: null, subtask_count: 0 }
    const superseded = { ...task, id: 'CAR-5', title: 'Old split', parent_task_id: 'CAR-1', parent_title: 'Parent task', subtask_position: 0, subtask_count: 0, superseded_at: '2026-09-06T08:00:00Z' }
    render(<App api={{ ...api, listProjects: async () => [project], listTasks: async () => [parent, apiChild, uiChild, standalone, superseded] }} />)

    await screen.findByRole('button', { name: /CAR-2 Add API Parent task/ })
    expect(screen.getByRole('button', { name: /CAR-3 Add UI Parent task/ })).toBeTruthy()
    expect(screen.queryByRole('button', { name: /CAR-1 Parent task/ })).toBeNull()
    expect(screen.getByRole('button', { name: /CAR-4 Standalone task/ })).toBeTruthy()
    expect(screen.queryByRole('button', { name: /CAR-5 Old split/ })).toBeNull()
    expect(screen.getAllByText('Parent task')).toHaveLength(2)

    const toggle = screen.getByRole('button', { name: 'Execution tasks → Goals' })
    expect(toggle.nextElementSibling).toBe(screen.getByRole('button', { name: 'CAR · CARLO' }))
    await userEvent.click(toggle)
    expect(screen.getByRole('button', { name: /CAR-1 Parent task/ })).toBeTruthy()
    expect(screen.queryByRole('button', { name: /CAR-2 Add API/ })).toBeNull()
    expect(screen.queryByRole('button', { name: /CAR-3 Add UI/ })).toBeNull()
    expect(screen.getByRole('button', { name: /CAR-4 Standalone task/ })).toBeTruthy()
    expect(screen.queryByRole('button', { name: /CAR-5 Old split/ })).toBeNull()
    expect(screen.getByRole('button', { name: 'Goals → Execution tasks' })).toBeTruthy()
  })

  it('confirms a parent replan and allows a blank note', async () => {
    const parent = { ...task, status: 'READY' as const, stage: 'queued', subtask_count: 2, replan_allowed: true, validations: [] }
    const replanTask = vi.fn(async () => ({ ...parent, status: 'NOT_READY' as const, stage: 'planning', replan_allowed: false }))
    render(<App api={{ ...api, listTasks: async () => [parent], getTask: async () => parent, replanTask }} />)

    await userEvent.click(await screen.findByRole('button', { name: 'Execution tasks → Goals' }))
    await userEvent.click(await screen.findByRole('button', { name: /CAR-1.*Login flow/i }))
    const actions = screen.getByRole('navigation', { name: 'Task actions' })
    expect(within(actions).getByRole('link', { name: 'Open test reports in a new tab' })).toBeTruthy()
    await userEvent.click(within(actions).getByRole('button', { name: 'Replan subtasks' }))
    let dialog = screen.getByRole('dialog', { name: 'Replan subtasks' })
    expect(replanTask).not.toHaveBeenCalled()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('dialog', { name: 'Replan subtasks' })).toBeNull()
    expect(replanTask).not.toHaveBeenCalled()

    await userEvent.click(screen.getByRole('button', { name: 'Replan subtasks' }))
    dialog = screen.getByRole('dialog', { name: 'Replan subtasks' })
    await userEvent.click(within(dialog).getByRole('button', { name: 'Start replan' }))
    expect(replanTask).toHaveBeenCalledWith('CAR-1', undefined)
  })

  it('opens test reports by day and only loads evidence for the selected run', async () => {
    window.history.replaceState({}, '', '/?view=test-report&task=CAR-1')
    const checked: Task = { ...task, validations: [
      { ...task.validations![0], id: 8, attempt: 2, command: 'pytest -q', created_at: '2026-12-07T10:00:00Z' },
      { ...task.validations![0], id: 4, attempt: 1, command: 'xcodebuild test', created_at: '2026-12-06T10:00:00Z' },
    ] }
    const getValidationReport = vi.fn(async () => ({
      cases: [{ name: 'test_retry', status: 'failure', duration: '0.5', detail: 'Retry duplicated' }],
      screenshots: [{ file: '01 Before retry.png', name: 'Before retry', test: null }],
      errors: [],
    }))
    const listTasks = vi.fn(async () => [checked])
    render(<App api={{ ...api, listTasks, getTask: async () => checked, getValidationReport }} />)
    const report = await screen.findByRole('region', { name: 'Test reports' })
    expect(screen.getByRole('heading', { name: 'Test reports', level: 1 })).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Back to CAR-1' }).getAttribute('href')).toBe('/?task=CAR-1')
    expect(screen.queryByRole('navigation', { name: 'Main views' })).toBeNull()
    expect(listTasks).not.toHaveBeenCalled()
    const day = within(report).getByText('December 7, 2026').closest('details')!
    const olderDay = within(report).getByText('December 6, 2026').closest('details')!
    expect(day.open).toBe(true)
    expect(olderDay.open).toBe(false)
    const run = within(day).getByText('pytest -q').closest('details')!
    expect(run.open).toBe(true)
    expect(await within(run).findByText('test_retry')).toBeTruthy()
    expect(within(run).getByText('Retry duplicated')).toBeTruthy()
    expect(within(run).getByRole('img', { name: 'Before retry' }).getAttribute('src'))
      .toBe('/api/tasks/CAR-1/validations/8/report/screenshots/01%20Before%20retry.png')
    expect(getValidationReport).toHaveBeenCalledExactlyOnceWith('CAR-1', 8)
    await userEvent.click(olderDay.querySelector('summary')!)
    await userEvent.click(within(olderDay).getByText('xcodebuild test').closest('summary')!)
    await waitFor(() => expect(getValidationReport).toHaveBeenLastCalledWith('CAR-1', 4))
  })

  it('sends a note only after confirming the technical replan', async () => {
    const child: Task = {
      ...task, id: 'CAR-2', parent_task_id: 'CAR-1', status: 'IN_PROGRESS', stage: 'blocked',
      approved_plan_revision: 2, technical_replan_allowed: true,
      plan: { ...task.plan!, revision: 3, approved_at: null, metadata: { ...task.plan!.metadata, technical_packages: [{
        id: 'slice-1', title: 'Implement', position: 0, objective: 'Implement',
        files: [], interfaces: [], changes: {}, constraints: [],
        verification: { commands: [], success: '' }, done_when: [], budget: { max_tool_calls: 20 },
      }] } },
    }
    const replanTechnicalTask = vi.fn(async () => ({ ...child, status: 'READY' as const, stage: 'queued' }))
    render(<App api={{ ...api, listTasks: async () => [child], getTask: async () => child, replanTechnicalTask }} />)

    await userEvent.click(await screen.findByRole('button', { name: /CAR-2.*Login flow/i }))
    await userEvent.click(screen.getByRole('button', { name: 'Replan technical plan' }))
    const dialog = screen.getByRole('dialog', { name: 'Replan technical plan' })
    expect(replanTechnicalTask).not.toHaveBeenCalled()
    const note = 'Split the remaining cases.\nRun the retry test first.'
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Instructions for the planner (optional)' }), { target: { value: note } })
    await userEvent.click(within(dialog).getByRole('button', { name: 'Start replan' }))
    expect(replanTechnicalTask).toHaveBeenCalledWith('CAR-2', note)
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('labels replan approval as replacing subtasks', async () => {
    const replanned: Task = {
      ...task,
      status: 'NOT_READY',
      stage: 'awaiting_approval',
      subtask_count: 2,
      replan_allowed: false,
      plan: { ...task.plan!, approved_at: null, metadata: { ...task.plan!.metadata, replan: true } },
    }
    render(<App api={{ ...api, listTasks: async () => [replanned], getTask: async () => replanned }} />)

    await userEvent.click(await screen.findByRole('button', { name: 'Execution tasks → Goals' }))
    await userEvent.click(await screen.findByRole('button', { name: /CAR-1.*Login flow/i }))
    expect(screen.getByRole('button', { name: 'Approve replan → Replace subtasks' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Replan subtasks' })).toBeNull()
  })

  it('opens the aggregate parent from a child card detail', async () => {
    const parent: Task = { ...task, id: 'CAR-1', title: 'Parent task', subtask_count: 2, status: 'READY', stage: 'queued', parent_task_id: null as string | null, parent_title: null as string | null }
    const child: Task = { ...task, id: 'CAR-2', title: 'Add API', parent_task_id: 'CAR-1', parent_title: 'Parent task', subtask_position: 0, subtask_count: 0 }
    const getTask = async (id: string) => (id === 'CAR-2' ? child : parent)
    const resumeTask = vi.fn(async () => ({ ...parent, status: 'IN_PROGRESS' as const, stage: 'implementing' }))
    render(<App api={{ ...api, listTasks: async () => [parent, child], getTask, resumeTask }} />)

    await userEvent.click(await screen.findByRole('button', { name: /CAR-2.*Add API Parent task/ }))
    const link = screen.getByRole('button', { name: /Part of Parent task/ })
    expect(screen.getByRole('heading', { name: 'Add API' }).nextElementSibling).toBe(link)
    await userEvent.click(link)

    expect(await screen.findByRole('heading', { name: 'Parent task' })).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: 'Resume execution' }))
    expect(resumeTask).toHaveBeenCalledWith('CAR-1')
  })

  it('resumes a stopped execution child from its own actions', async () => {
    const child: Task = { ...task, id: 'CAR-2', status: 'READY', stage: 'queued',
      parent_task_id: 'CAR-1', parent_title: 'Parent', approved_plan_revision: 2 }
    const resumeTask = vi.fn(async () => child)
    render(<App api={{ ...api, listTasks: async () => [child], getTask: async () => child, resumeTask }} />)
    await userEvent.click(await screen.findByRole('button', { name: /CAR-2.*Login flow/ }))
    await userEvent.click(screen.getByRole('button', { name: 'Resume execution' }))
    expect(resumeTask).toHaveBeenCalledWith('CAR-2')
  })

  it('maps tasks to six fixed columns and opens task detail', async () => {
    render(<App api={api} />)

    for (const name of ['Not Ready', 'Ready', 'In Progress', 'Test', 'Done', 'Failed']) {
      expect(await screen.findByRole('heading', { name })).toBeTruthy()
    }
    await userEvent.click(screen.getByRole('button', { name: /CAR-1.*Login flow/i }))
    const actions = await screen.findByRole('navigation', { name: 'Task actions' })
    const report = within(actions).getByRole('link', { name: 'Open test reports in a new tab' })
    expect(report.getAttribute('href')).toBe('/?view=test-report&task=CAR-1')
    expect(report.getAttribute('target')).toBe('_blank')
    expect(screen.queryByRole('region', { name: 'Test reports' })).toBeNull()
  })

  it('offers parent deletion in the task action bar with confirmation', async () => {
    const deletable = { ...task, status: 'READY' as const, stage: 'queued', delete_allowed: true }
    const deleteTask = vi.fn(async () => undefined)
    render(<App api={{ ...api, listTasks: async () => [deletable], getTask: async () => deletable, deleteTask }} />)
    await userEvent.click(await screen.findByRole('button', { name: /CAR-1.*Login flow/i }))
    const actions = screen.getByRole('navigation', { name: 'Task actions' })
    await userEvent.click(within(actions).getByRole('button', { name: 'Delete parent Task' }))
    expect(deleteTask).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: 'Confirm delete' }))
    await waitFor(() => expect(deleteTask).toHaveBeenCalledWith('CAR-1'))
  })

  it('renders Task Markdown and resizes the half-screen detail panel', async () => {
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1024 })
    render(<App api={api} />)

    await userEvent.click(await screen.findByRole('button', { name: /CAR-1.*Login flow/i }))
    expect(screen.getByRole('heading', { name: 'Brief', level: 1 })).toBeTruthy()
    expect(screen.getByText('Add the login endpoint')).toBeTruthy()
    expect(screen.getByRole('heading', { name: 'Plan', level: 1 })).toBeTruthy()

    const detail = screen.getByRole('complementary', { name: 'CAR-1 details' })
    const separator = screen.getByRole('separator', { name: 'Resize task details' })
    expect(detail.style.width).toBe('512px')
    await userEvent.type(separator, '{ArrowLeft}')
    expect(detail.style.width).toBe('544px')
    fireEvent.pointerDown(separator, { pointerId: 1 })
    fireEvent.pointerMove(separator, { pointerId: 1, clientX: 400 })
    fireEvent.pointerUp(separator, { pointerId: 1 })
    expect(detail.style.width).toBe('624px')
  })

  it('collapses a long Markdown megaprompt without hiding its contents', async () => {
    const megaprompt = `# Marketplace requirements\n\n${'Preserve every original requirement. '.repeat(30)}`
    const prompted: Task = {
      ...task,
      goal: megaprompt,
      prompt_path: 'prompts/2026-08-24-CAR-1-marketplace.md',
    }
    render(<App api={{ ...api, listTasks: async () => [prompted], getTask: async () => prompted }} />)

    await userEvent.click(await screen.findByRole('button', { name: /CAR-1.*Login flow/i }))
    const summary = screen.getByText(/Markdown megaprompt · .* characters/)
    const disclosure = summary.closest('details') as HTMLDetailsElement
    expect(disclosure.open).toBe(false)

    await userEvent.click(summary)
    expect(disclosure.open).toBe(true)
    expect(screen.getByRole('heading', { name: 'Marketplace requirements' })).toBeTruthy()
    expect(screen.getByText(/Preserve every original requirement/)).toBeTruthy()
  })

  it('summarizes a structured Plan and expands its implementation tasks', async () => {
    const planned: Task = {
      ...task,
      status: 'NOT_READY',
      stage: 'awaiting_approval',
      plan: {
        ...task.plan!,
        approved_at: null,
        metadata: {
          title: 'Deliver secure login',
          description: 'Reuse the existing session boundary without changing public errors.',
          key_points: ['Keep current clients compatible', 'Validate the complete login flow'],
          implementation_tasks: [{
            id: 'task-1',
            title: 'Add the session endpoint',
            position: 0,
            objective: 'Implement login through the existing authentication service.',
            files: [{ path: 'backend/carlo/api.py', mode: 'edit', ranges: [], symbols: ['create_app'], reason: 'Wire the session endpoint.' }],
            interfaces: ['POST /api/session'],
            changes: { 'backend/carlo/api.py': 'Add session endpoint handler.' },
            constraints: ['Keep the public error envelope unchanged.'],
            verification: { commands: ['pytest backend/tests/test_auth.py -q'], success: 'Login flow returns a valid session.' },
            done_when: ['Session endpoint returns 200 with a valid token.'],
            budget: { max_tool_calls: 20 },
          }],
          planner_profile: {
            name: 'plan', provider: 'pi', model: 'openai/gpt-5.6-sol', effort: 'high',
            tools: ['read', 'grep'], skills: ['carlo-planning', 'python-backend'],
          },
          amendment: {
            summary: 'The public response must change',
            reason: 'The existing envelope cannot represent the required state.',
          },
          skills: ['never-used'],
          validation_commands: ['pytest -q'],
        },
      },
      events: [{
        sequence: 21,
        task_id: 'CAR-1',
        discovery_id: null,
        type: 'agent.completed',
        payload: { skills: ['testing'] },
        created_at: new Date().toISOString(),
      }],
      used_skills: ['carlo-planning', 'frontend-design', 'testing'],
      skill_revisions: {
        superpowers: ['aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'],
        'frontend-design': ['bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'],
      },
    }
    render(<App api={{ ...api, listTasks: async () => [planned], getTask: async () => planned }} />)

    await userEvent.click(await screen.findByRole('button', { name: /CAR-1.*Login flow/i }))
    expect(screen.getByRole('heading', { name: 'Deliver secure login' })).toBeTruthy()
    expect(screen.getByText('Reuse the existing session boundary without changing public errors.')).toBeTruthy()
    expect(screen.getByText('Keep current clients compatible')).toBeTruthy()
    expect(screen.getByText('carlo-planning')).toBeTruthy()
    expect(screen.getByText('Skills used')).toBeTruthy()
    expect(screen.getByText('frontend-design')).toBeTruthy()
    expect(screen.getByText('@bbbbbbb')).toBeTruthy()
    expect(screen.getByText('superpowers')).toBeTruthy()
    expect(screen.getByText('@aaaaaaa')).toBeTruthy()
    expect(screen.getByText('testing')).toBeTruthy()
    expect(screen.queryByText('python-backend')).toBeNull()
    expect(screen.queryByText('never-used')).toBeNull()
    expect(screen.queryByText('For implementation')).toBeNull()
    expect(screen.getByText('Plan amendment needs approval')).toBeTruthy()
    expect(screen.getByText('The public response must change')).toBeTruthy()
    expect(screen.getByText('The existing envelope cannot represent the required state.')).toBeTruthy()

    const taskTitle = screen.getByText('Add the session endpoint')
    const disclosure = taskTitle.closest('details') as HTMLDetailsElement
    expect(disclosure.open).toBe(false)
    await userEvent.click(taskTitle)
    expect(disclosure.open).toBe(true)
    expect(screen.getByText('Implement login through the existing authentication service.')).toBeTruthy()
    expect(screen.getByText('backend/carlo/api.py')).toBeTruthy()
    expect(screen.getByText('Keep the public error envelope unchanged.')).toBeTruthy()
    expect(screen.getByText('Session endpoint returns 200 with a valid token.')).toBeTruthy()

    cleanup()
    const approved = { ...planned, plan: { ...planned.plan!, approved_at: '2026-08-23T20:00:00Z' } }
    render(<App api={{ ...api, listTasks: async () => [approved], getTask: async () => approved }} />)
    await userEvent.click(await screen.findByRole('button', { name: /CAR-1.*Login flow/i }))
    expect(screen.getByText('Approved plan amendment')).toBeTruthy()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('shows every technical slice while marking the current one', async () => {
    const slice = (position: number): ImplementationTask => ({
      id: `slice-${position}`, title: `Technical slice ${position + 1}`, position,
      objective: `Implement slice ${position + 1}`,
      files: [{ path: `file-${position}.swift`, mode: 'edit', ranges: [], symbols: [], reason: 'Approved scope' }],
      interfaces: [], changes: { [`file-${position}.swift`]: 'Update behavior' },
      constraints: [], verification: { commands: ['make test'], success: 'Tests pass' },
      done_when: ['Verified'], budget: { max_tool_calls: 20 },
    })
    const slices = [0, 1, 2, 3].map(slice)
    const planned: Task = {
      ...task,
      plan: { ...task.plan!, metadata: {
        title: 'Technical plan', description: 'Four ordered execution slices',
        implementation_tasks: [slices[0]],
        technical_packages: slices,
        technical_package_index: 0,
      } },
    }
    render(<App api={{ ...api, listTasks: async () => [planned], getTask: async () => planned }} />)

    await userEvent.click(await screen.findByRole('button', { name: /CAR-1.*Login flow/i }))
    expect(screen.getByRole('heading', { name: 'Technical slices' })).toBeTruthy()
    for (const item of slices) expect(screen.getByText(item.title)).toBeTruthy()
    expect(within(screen.getByText(slices[0].title).closest('summary')!).getByText('Current')).toBeTruthy()
  })

  it('creates a task from an uploaded Markdown megaprompt', async () => {
    const project: Project = {
      id: 1,
      name: 'ECADMO',
      key: 'ECA',
      repository_path: '/Users/Shared/Projects/ecadmo',
      default_branch: 'main',
      integration_branch: 'carlo-Dev',
      validation_commands: [],
    }
    const createdTask: Task = {
      ...task,
      id: 'ECA-1',
      project_id: 1,
      title: 'Vinted integration',
      goal: '# Megaprompt\nImplement Vinted.',
      prompt_path: 'prompts/2026-08-21-ECA-1-vinted-integration.md',
      status: 'NOT_READY',
      stage: 'created',
      plan: null,
    }
    const createTask = vi.fn(async () => createdTask)
    const startPlanning = vi.fn(async () => ({
      ...createdTask,
      stage: 'planning',
      events: [{
        sequence: 1,
        task_id: 'ECA-1',
        discovery_id: null,
        type: 'planning.exploring',
        payload: {},
        created_at: '2026-08-23T08:00:00Z',
      }],
    }))
    render(<App api={{
      ...api,
      listProjects: async () => [project],
      listTasks: async () => [],
      createTask,
      startPlanning,
    }} />)

    await userEvent.click(await screen.findByRole('button', { name: '+ Task' }))
    expect(screen.getByRole('dialog', { name: 'Create task' })).toBeTruthy()
    await userEvent.type(screen.getByLabelText('Title'), 'Vinted integration')
    await userEvent.click(screen.getByRole('radio', { name: 'Upload Markdown' }))
    const fileInput = screen.getByLabelText('Markdown file') as HTMLInputElement
    await userEvent.upload(
      fileInput,
      new File(['# Megaprompt\nImplement Vinted.'], 'vinted.md', { type: 'text/markdown' }),
    )
    expect(fileInput.files).toHaveLength(1)
    expect((screen.getByLabelText('Title') as HTMLInputElement).value).toBe('Vinted integration')
    const form = screen.getByRole('dialog', { name: 'Create task' }).querySelector('form')!
    expect(Array.from(form.elements)
      .filter((element) => 'checkValidity' in element && !(element as HTMLInputElement).checkValidity())
      .map((element) => (element as HTMLInputElement).name)).toEqual([])
    await userEvent.click(screen.getByRole('button', { name: 'Create task' }))

    await waitFor(() => {
      expect(createTask).toHaveBeenCalledWith({
        project_id: 1,
        title: 'Vinted integration',
        goal: '# Megaprompt\nImplement Vinted.',
        prompt_filename: 'vinted.md',
      })
      expect(startPlanning).toHaveBeenCalledWith('ECA-1')
      expect(screen.queryByRole('dialog', { name: 'Create task' })).toBeNull()
    })
    expect(await screen.findByRole('complementary', { name: 'ECA-1 details' })).toBeTruthy()
    expect(screen.getByRole('heading', { name: 'Pi is planning' })).toBeTruthy()
    expect(screen.getByText('Exploring repository')).toBeTruthy()
  })

  it('shows technical planning activity and time since the last Pi event', async () => {
    const technical = {
      ...task,
      id: 'CAR-2', title: 'Import photos', parent_task_id: 'CAR-1', parent_title: 'PhotoDigger',
      status: 'IN_PROGRESS' as const, stage: 'implementing',
      events: [
        { sequence: 3, task_id: 'CAR-2', discovery_id: null, type: 'planning.technical.tool.started', payload: { tool: 'read', detail: 'PhotoDigger/ContentView.swift' }, created_at: new Date(Date.now() - 10_000).toISOString() },
        { sequence: 2, task_id: 'CAR-2', discovery_id: null, type: 'planning.technical.exploring', payload: {}, created_at: new Date(Date.now() - 20_000).toISOString() },
        { sequence: 1, task_id: 'CAR-2', discovery_id: null, type: 'planning.technical.started', payload: {}, created_at: new Date(Date.now() - 30_000).toISOString() },
      ],
    }
    render(<App api={{ ...api, listTasks: async () => [technical], getTask: async () => technical }} />)
    await userEvent.click(await screen.findByRole('button', { name: /CAR-2.*Import photos/i }))
    expect(screen.getByRole('heading', { name: 'Pi is preparing technical plan' })).toBeTruthy()
    expect(screen.getByText(/30s elapsed/)).toBeTruthy()
    expect(screen.getByText(/Last Pi activity 10s ago/)).toBeTruthy()
    expect(screen.getByText(/read · PhotoDigger\/ContentView.swift/)).toBeTruthy()
  })

  it('answers a focused planner question from task detail', async () => {
    const preview = 'https://www.raycast.com/press#screenshots'
    const questioning = { ...task, status: 'NOT_READY' as const, stage: 'planning', planning_question: { text: `Use a compact style like [Raycast screenshots](${preview})?` } }
    const answerPlanning = vi.fn(async () => ({ ...questioning, planning_question: null }))
    render(<App api={{ ...api, listTasks: async () => [questioning], getTask: async () => questioning, answerPlanning }} />)
    await userEvent.click(await screen.findByRole('button', { name: /CAR-1.*Login flow/i }))
    expect(screen.getByRole('link', { name: 'Raycast screenshots' }).getAttribute('href')).toBe(preview)
    await userEvent.type(await screen.findByLabelText('Planner answer'), 'Use the compact style')
    await userEvent.click(screen.getByRole('button', { name: 'Answer planner' }))
    expect(answerPlanning).toHaveBeenCalledWith('CAR-1', 'Use the compact style')
  })

  it('starts rework from the failed task action bar at the top', async () => {
    const failed = { ...task, status: 'FAILED' as const, stage: 'blocked' }
    const reworkTask = vi.fn(async () => ({
      ...failed,
      status: 'NOT_READY' as const,
      stage: 'planning',
      approved_plan_revision: null,
      branch_name: null,
      worktree_path: null,
      checkpoint_sha: null,
    }))
    render(<App api={{
      ...api,
      listTasks: async () => [failed],
      getTask: async () => failed,
      reworkTask,
    } as Api} />)

    await userEvent.click(await screen.findByRole('button', { name: /CAR-1.*Login flow/i }))
    const rework = await screen.findByRole('button', { name: 'Rework from original request' })
    const goal = screen.getByRole('heading', { name: 'Goal' })
    expect(rework.compareDocumentPosition(goal) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    await userEvent.click(rework)
    expect(reworkTask).toHaveBeenCalledWith('CAR-1')
  })

  it('opens a rework chat for a failed task and switches to the Discoveries view', async () => {
    const failed = { ...task, status: 'FAILED' as const, stage: 'blocked' }
    const discovery: Discovery = {
      // A freshly created rework-chat discovery starts with an empty state object
      // (no task_proposals, no summary/findings/...) — only fix_proposal ever appears there.
      id: 42, project_id: 1, task_id: 'CAR-1', title: 'Fix: Login flow', status: 'OPEN',
      state: {},
      final_summary: null, last_active_at: '2026-09-19T08:00:00Z', closed_at: null,
      current_turn: { id: 1, status: 'QUEUED', kind: 'CHAT', cancel_requested_at: null, error: null },
      messages: [{ id: 1, sequence: 1, role: 'user', content: 'Il task è fallito. Mostrami la diagnosi e proponi una soluzione.', metadata: {}, created_at: '2026-09-19T08:00:00Z' }],
    }
    const reworkChat = vi.fn(async () => discovery)
    render(<App api={{
      ...api,
      listTasks: async () => [failed],
      getTask: async () => failed,
      listDiscoveries: async () => [discovery],
      getDiscovery: async () => discovery,
      reworkChat,
    } as Api} />)

    await userEvent.click(await screen.findByRole('button', { name: /CAR-1.*Login flow/i }))
    await userEvent.click(await screen.findByRole('button', { name: 'Discuss and revise' }))
    expect(reworkChat).toHaveBeenCalledWith('CAR-1')
    expect(await screen.findByRole('heading', { name: 'Fix: Login flow' })).toBeTruthy()
    expect(screen.getByText('Il task è fallito. Mostrami la diagnosi e proponi una soluzione.')).toBeTruthy()

    // Opening the Context panel must not crash even though state has none of the
    // repository-Discovery fields (this reproduces a real "Cannot read properties
    // of undefined (reading 'filter')" crash from an unguarded state.task_proposals access).
    await userEvent.click(screen.getByRole('button', { name: 'Context' }))
    expect(screen.getByRole('heading', { name: 'Context' })).toBeTruthy()
  })

  it('retries a failed subtask without planning', async () => {
    const failed = {
      ...task,
      id: 'CAR-2',
      status: 'FAILED' as const,
      stage: 'blocked',
      parent_task_id: 'CAR-1',
      approved_plan_revision: 1,
      branch_name: 'CAR-2-login',
      worktree_path: '/tmp/CAR-2-login',
    }
    const retrySubtask = vi.fn(async () => ({
      ...failed,
      status: 'READY' as const,
      stage: 'queued',
    }))
    render(<App api={{
      ...api,
      listTasks: async () => [failed],
      getTask: async () => failed,
      retrySubtask,
    } as Api} />)

    await userEvent.click(await screen.findByRole('button', { name: /CAR-2.*Login flow/i }))
    await userEvent.click(screen.getByRole('button', { name: 'Retry subtask' }))
    expect(retrySubtask).toHaveBeenCalledWith('CAR-2')
    expect(screen.queryByRole('button', { name: 'Rework from original request' })).toBeNull()
  })

  it('offers Retry subtask even when the subtask never reached a checkout', async () => {
    // A subtask can fail before ever getting a branch/worktree (e.g. a shared
    // checkout collision) — the backend already resets to a fresh checkout on
    // retry in that case, so the button must not require branch_name/worktree_path.
    const neverStarted = {
      ...task,
      id: 'CAR-2',
      status: 'FAILED' as const,
      stage: 'blocked',
      parent_task_id: 'CAR-1',
      approved_plan_revision: 1,
      branch_name: null,
      worktree_path: null,
    }
    const retrySubtask = vi.fn(async () => ({
      ...neverStarted,
      status: 'READY' as const,
      stage: 'queued',
    }))
    render(<App api={{
      ...api,
      listTasks: async () => [neverStarted],
      getTask: async () => neverStarted,
      retrySubtask,
    } as Api} />)

    await userEvent.click(await screen.findByRole('button', { name: /CAR-2.*Login flow/i }))
    await userEvent.click(screen.getByRole('button', { name: 'Retry subtask' }))
    expect(retrySubtask).toHaveBeenCalledWith('CAR-2')
  })

  it('offers Retry subtask for an in-progress blocked child', async () => {
    const blocked = {
      ...task,
      id: 'CAR-2',
      status: 'IN_PROGRESS' as const,
      stage: 'blocked',
      parent_task_id: 'CAR-1',
      approved_plan_revision: 2,
    }
    const retrySubtask = vi.fn(async () => ({ ...blocked, status: 'READY' as const, stage: 'queued' }))
    render(<App api={{
      ...api,
      listTasks: async () => [blocked],
      getTask: async () => blocked,
      retrySubtask,
    } as Api} />)

    await userEvent.click(await screen.findByRole('button', { name: /CAR-2.*Login flow/i }))
    await userEvent.click(screen.getByRole('button', { name: 'Retry subtask' }))
    expect(retrySubtask).toHaveBeenCalledWith('CAR-2')
  })

  it('groups repository actions, confirms a run and opens its console history', async () => {
    const project: Project = {
      id: 1,
      name: 'ECADMO',
      key: 'ECA',
      repository_path: '/Users/Shared/Projects/ecadmo',
      default_branch: 'main',
      integration_branch: 'carlo-Dev',
      validation_commands: [],
    }
    const catalog: ActionCatalog = {
      project_id: 1,
      commit_sha: 'abcdef1234567890',
      branch: 'main',
      dirty_paths: [],
      error: null,
      actions: [{ key: 'deploy-dev', name: 'Deploy to Dev', runner: 'linux-build', env_file: '.env.dev', commands: ['make test', 'make deploy'] }],
    }
    const run: ActionRun = {
      id: 42,
      project_id: 1,
      action_key: 'deploy-dev',
      action_name: 'Deploy to Dev',
      definition: catalog.actions[0],
      runner_name: 'linux-build',
      runner_snapshot: { type: 'ssh' },
      status: 'queued',
      internal_stage: 'queued',
      commit_sha: catalog.commit_sha!,
      branch_name: 'main',
      origin: 'ssh://git/example',
      env_file: '.env.dev',
      env_names: ['TOKEN'],
      requested_at: '2026-08-20T08:00:00Z',
      started_at: null,
      finished_at: null,
      cancel_requested_at: null,
      current_step: null,
      workspace_path: null,
      artifact_path: '/artifacts/42/console.log',
      secret_path: null,
      log_offset: 5,
      recent_output: 'ready',
      exit_code: null,
      error: null,
      cleanup_pending: false,
      steps: [{ position: 1, command: 'make test', status: 'pending', started_at: null, finished_at: null, exit_code: null, log_start: null, log_end: null }],
    }
    const createActionRun = vi.fn(async () => run)
    const actionApi: Api = {
      ...api,
      listProjects: async () => [project],
      listProjectActions: async () => catalog,
      listActionRuns: async () => [run],
      getActionRun: async () => run,
      createActionRun,
      getActionConsole: async () => ({ offset: 0, next_offset: 5, text: 'ready', eof: true }),
      listRunners: async () => [{ id: null, name: 'local', type: 'local', enabled: true, last_check_ok: true }],
    }

    render(<App api={actionApi} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Actions' }))
    expect(await screen.findByRole('heading', { name: 'ECADMO' })).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: 'Run Deploy to Dev' }))
    expect(screen.getByText('abcdef1234567890')).toBeTruthy()
    expect(screen.getByText('make deploy')).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: 'Queue run' }))
    expect(createActionRun).toHaveBeenCalledWith(1, 'deploy-dev')
    expect(await screen.findByRole('heading', { name: 'Console' })).toBeTruthy()
    expect(screen.getByText('ready')).toBeTruthy()
  })

  it('keeps global credentials write-only and requires confirmation for a test deployment', async () => {
    const project = { id: 1, name: 'Demo', key: 'DM', repository_path: '/demo', default_branch: 'main', integration_branch: 'carlo-Dev', validation_commands: [] }
    const runPipeline = vi.fn<Api['runPipeline']>()
    const actionApi: Api = {
      ...api, runPipeline,
      resources: async () => [{ id: 1, name: 'Zot', kind: 'registry', endpoint: 'zot.example.org', username: 'ci', is_default: true }],
      previewPipeline: async () => ({ project_id: 1, commit: 'abc123', token: 'preview', pipeline: { environment: 'test', resources: {}, namespace: 'demo-test' } }),
    }
    render(<ActionsView api={actionApi} projects={[project]} event={null} setError={() => undefined} />)
    await userEvent.click(screen.getByRole('button', {name: 'Resources'}))
    await userEvent.click(await screen.findByRole('button', {name: 'Edit'}))
    expect((screen.getByLabelText('Password or token') as HTMLInputElement).value).toBe('')
    await userEvent.click(screen.getByRole('button', {name: 'Close'}))
    await userEvent.click(screen.getByRole('button', {name: 'Deploy to test'}))
    expect(await screen.findByText('demo-test')).toBeTruthy()
    await userEvent.click(screen.getByRole('button', {name: 'Cancel'}))
    expect(runPipeline).not.toHaveBeenCalled()
  })

  it('shows runner management inside Actions', async () => {
    const runner: Runner = { id: null, name: 'local', type: 'local', enabled: true, last_check_ok: true }
    render(<App api={{ ...api, listRunners: async () => [runner] }} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Actions' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Manage runners' }))
    expect(screen.getByRole('heading', { name: 'Runners' })).toBeTruthy()
    expect(screen.getByText('local')).toBeTruthy()
    expect(screen.queryByLabelText(/private key contents/i)).toBeNull()
  })

  it('reads one console chunk without reloading Actions for an output event', async () => {
    const project: Project = { id: 1, name: 'Repo', key: 'REP', repository_path: '/repo', default_branch: 'main', integration_branch: 'carlo-Dev', validation_commands: [] }
    const run: ActionRun = {
      id: 7, project_id: 1, action_key: 'test', action_name: 'Test',
      definition: { key: 'test', name: 'Test', runner: 'local', env_file: null, commands: ['make test'] },
      runner_name: 'local', runner_snapshot: {}, status: 'running', internal_stage: 'running',
      commit_sha: 'abc', branch_name: 'main', origin: null, env_file: null, env_names: [],
      requested_at: '', started_at: '', finished_at: null, cancel_requested_at: null,
      current_step: 1, workspace_path: null, artifact_path: '', secret_path: null,
      log_offset: 0, recent_output: '', exit_code: null, error: null, cleanup_pending: false,
      steps: [],
    }
    const listActionRuns = vi.fn(async () => [run])
    const getActionConsole = vi.fn(async () => ({ offset: 0, next_offset: 4, text: 'line', eof: false }))
    const actionApi = {
      ...api,
      listActionRuns,
      listProjectActions: async () => ({ project_id: 1, commit_sha: 'abc', branch: 'main', dirty_paths: [], actions: [run.definition], error: null }),
      getActionRun: async () => ({ ...run }),
      getActionConsole,
    }
    const projects = [project]
    const setError = () => undefined
    const view = render(<ActionsView api={actionApi} projects={projects} event={null} setError={setError} />)
    await userEvent.click(await screen.findByRole('button', { name: /#7 running/ }))
    listActionRuns.mockClear()
    getActionConsole.mockClear()

    view.rerender(<ActionsView api={actionApi} projects={projects} event={{ sequence: 1, task_id: null, discovery_id: null, type: 'action.output_available', payload: { run_id: 7 }, created_at: '' }} setError={setError} />)

    await waitFor(() => expect(getActionConsole).toHaveBeenCalledTimes(1))
    expect(listActionRuns).not.toHaveBeenCalled()
  })

  it('does not reload Projects and Tasks for Action output events', async () => {
    let receive: ((event: import('./api').Event) => void) | undefined
    const listProjects = vi.fn(async () => [])
    const listTasks = vi.fn(async () => [])
    render(<App api={{
      ...api,
      listProjects,
      listTasks,
      events: (onEvent) => { receive = onEvent; return () => undefined },
    }} />)
    await screen.findByRole('heading', { name: 'Not Ready' })
    await waitFor(() => expect(listProjects).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(listTasks).toHaveBeenCalledTimes(1))
    listProjects.mockClear()
    listTasks.mockClear()

    for (let sequence = 1; sequence <= 20; sequence += 1) {
      receive?.({ sequence, task_id: null, discovery_id: null, type: 'action.output_available', payload: { run_id: 7 }, created_at: '' })
    }

    await new Promise((resolve) => window.setTimeout(resolve, 200))
    expect(listProjects).not.toHaveBeenCalled()
    expect(listTasks).not.toHaveBeenCalled()
  })

  it('manages model providers, proportional Pi compaction and agent profiles', async () => {
    const provider: ModelProvider = {
      id: 1, name: 'Local OMLX', slug: 'omlx', kind: 'openai-compatible',
      base_url: 'http://127.0.0.1:11435/v1', credential_configured: true,
      credential_hint: '…ocal', compatibility: {}, refresh_interval_minutes: 15,
      last_refresh_status: 'SUCCESS', last_refresh_error: null,
      active: true,
    }
    const model: AvailableModel = {
      id: 2, model_provider_id: 1, model_provider_name: 'Local OMLX',
      external_id: 'Qwen3.8-27B', display_name: 'Qwen3.8-27B', status: 'AVAILABLE',
      discovered_context_window: 65536, discovered_max_tokens: 16384,
      context_window_override: null, max_tokens_override: null,
      effective_context_window: 65536, effective_max_tokens: 16384,
      reserve_tokens: 16384, keep_recent_tokens: 13107, selectable: true,
    }
    const largerModel: AvailableModel = {
      ...model, id: 3, external_id: 'Qwen3.8-27B-large', display_name: 'Qwen3.8-27B-large',
      discovered_context_window: 131072, discovered_max_tokens: 8192,
      effective_context_window: 131072, effective_max_tokens: 8192,
      reserve_tokens: 13107, keep_recent_tokens: 26214,
    }
    const profile: AgentProfileSettings = {
      name: 'plan', provider: 'pi', effort: null,
      permissions: {}, default_packages: ['ponytail'], default_skills: ['carlo-planning'], required_skills: ['carlo-planning'], context_policy: {}, active: true,
      available_model_id: 2,
      context_limits: { model_context_window: 65536, context_window: 65536, output_tokens: 16384, reserve_tokens: 16384, keep_recent_tokens: 13107, usable_input_tokens: 49152, context_pack_budget_tokens: null },
    }
    const refreshModelProvider = vi.fn(async () => undefined)
    const updateModelProvider = vi.fn(async () => provider)
    const updateAgentProfile = vi.fn(async (_name: string, input: Partial<AgentProfileSettings>) => {
      if (input.context_policy) profile.context_policy = input.context_policy
      if (input.execution_policy) profile.execution_policy = input.execution_policy
      return profile
    })
    const packageSettings: AgentPackage[] = [
      { id: 1, name: 'superpowers', source: 'git:superpowers', revision: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', active_version: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', enabled: true, pinned: false, is_default: true, resources: {}, last_update_status: 'SUCCESS' },
      { id: 2, name: 'ponytail', source: 'git:ponytail', revision: 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb', active_version: 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb', enabled: true, pinned: false, is_default: true, resources: { skills: ['ponytail'] }, last_update_status: 'SUCCESS' },
    ]
    const updatePackage = vi.fn(async (id: number, input: { enabled?: boolean; is_default?: boolean }) => {
      const item = packageSettings.find((candidate) => candidate.id === id)!
      Object.assign(item, input)
      return item
    })
    const createPackage = vi.fn(async (input: { source: string; is_default: boolean }) => {
      const item: AgentPackage = { id: 3, name: input.source, source: input.source, revision: '1.0.0', active_version: '1.0.0', enabled: true, pinned: false, is_default: input.is_default, resources: {}, last_update_status: 'SUCCESS' }
      packageSettings.push(item)
      return item
    })
    const deletePackage = vi.fn(async (id: number) => {
      packageSettings.splice(packageSettings.findIndex((item) => item.id === id), 1)
    })
    let piSettings = { compaction_enabled: true, reserve_percent: 10, keep_recent_percent: 20, default_packages: ['superpowers', 'ponytail'], default_skills: [] }
    const updatePiSettings = vi.fn(async (input) => {
      piSettings = { ...piSettings, ...input }
      return piSettings
    })
    render(<App api={{
      ...api,
      getPiSettings: async () => piSettings,
      listModelProviders: async () => [provider],
      listModels: async () => [model, largerModel],
      listAgentProfiles: async () => [profile],
      listPackages: async () => packageSettings,
      listSkills: async () => [
        { name: 'carlo-planning', source: 'carlo', revision: null, required_profiles: ['plan'] },
        { name: 'carlo-ui-design', source: 'carlo', revision: null, required_profiles: [] },
        { name: 'frontend-design', source: 'managed', revision: 'cccccccccccccccccccccccccccccccccccccccc', required_profiles: [] },
      ],
      refreshModelProvider,
      updateModelProvider,
      updateAgentProfile,
      updatePiSettings,
      updatePackage,
      createPackage,
      deletePackage,
    }} />)

    await userEvent.click(await screen.findByRole('button', { name: 'Settings' }))
    expect(await screen.findByRole('heading', { name: 'Model providers' })).toBeTruthy()
    expect(screen.getAllByText('Qwen3.8-27B').length).toBeGreaterThan(0)
    expect(screen.getByText('16,384 reserved')).toBeTruthy()
    expect(screen.queryByLabelText('Default model')).toBeNull()
    expect(screen.queryByRole('button', { name: /as default/i })).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Refresh Local OMLX' }))
    expect(refreshModelProvider).toHaveBeenCalledWith(1)
    await userEvent.click(screen.getByRole('button', { name: 'Coding agents' }))
    expect(screen.getByText('Context window · Model default (64k)')).toBeTruthy()
    expect(screen.getByRole('heading', { name: 'Global Pi packages' })).toBeTruthy()
    const [defaultSuperpowers, defaultPonytail] = screen.getAllByRole('checkbox', { name: 'Default' }) as HTMLInputElement[]
    expect(defaultSuperpowers.checked).toBe(true)
    expect(defaultPonytail.checked).toBe(true)
    expect(screen.getByText('Skills: ponytail')).toBeTruthy()
    await userEvent.click(defaultPonytail)
    await waitFor(() => expect(updatePackage).toHaveBeenCalledWith(2, { is_default: false }))
    await userEvent.click(screen.getByRole('button', { name: '+ Package' }))
    await userEvent.type(screen.getByLabelText('Package source'), 'npm:pippo')
    await userEvent.click(screen.getByRole('button', { name: 'Install package' }))
    await waitFor(() => expect(createPackage).toHaveBeenCalledWith({ source: 'npm:pippo', is_default: true }))
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    await userEvent.click(screen.getByRole('button', { name: 'Delete npm:pippo' }))
    expect((await screen.findByRole('status', { name: 'Package deleted' })).textContent).toBe('Deleted ✓')
    expect(screen.queryByText('npm:pippo')).toBeNull()
    expect(screen.queryByText(/Legacy Pi/i)).toBeNull()
    expect(screen.getByRole('option', { name: 'Not configured — choose a managed model' })).toBeTruthy()
    expect(screen.getByRole('option', { name: 'omlx — Qwen3.8-27B' })).toBeTruthy()
    await userEvent.selectOptions(screen.getByLabelText('Model for plan'), '2')
    await userEvent.selectOptions(screen.getByLabelText('Reasoning for plan'), 'high')
    const coreSkill = screen.getByRole('checkbox', { name: 'plan skill carlo-planning' }) as HTMLInputElement
    expect(coreSkill.checked).toBe(true)
    expect(coreSkill.disabled).toBe(true)
    const inheritedPonytail = screen.getByRole('checkbox', { name: 'plan package ponytail' }) as HTMLInputElement
    expect(inheritedPonytail.checked).toBe(true)
    expect(inheritedPonytail.disabled).toBe(false)
    await userEvent.click(screen.getByRole('checkbox', { name: 'plan skill carlo-ui-design' }))
    await userEvent.click(screen.getByRole('button', { name: 'Save plan' }))
    expect(updateAgentProfile).toHaveBeenCalledWith('plan', {
      available_model_id: 2,
      effort: 'high',
      default_packages: ['ponytail'],
      default_skills: ['carlo-planning', 'carlo-ui-design'],
    })
    expect((await screen.findByRole('status', { name: 'plan saved' })).textContent).toBe('Saved ✓')
    await userEvent.click(screen.getByText('Context window · Model default (64k)'))
    const contextWindow = screen.getByLabelText('Context window for plan')
    expect(screen.queryByRole('option', { name: '16k' })).toBeNull()
    await userEvent.selectOptions(contextWindow, '32768')
    await userEvent.click(screen.getByRole('button', { name: 'Save plan' }))
    expect(updateAgentProfile).toHaveBeenLastCalledWith('plan', expect.objectContaining({ context_policy: { context_window_tokens: 32768 } }))
    await userEvent.selectOptions(screen.getByLabelText('Model for plan'), '3')
    expect(screen.getByText('Context window · Model default (128k)')).toBeTruthy()
    expect(screen.getByRole('option', { name: '16k' })).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: 'Save plan' }))
    expect(updateAgentProfile).toHaveBeenLastCalledWith('plan', expect.objectContaining({ context_policy: {} }))
    await userEvent.type(screen.getByLabelText('Maximum attempts for plan'), '4')
    await userEvent.type(screen.getByLabelText('Maximum escalations for plan'), '0')
    await userEvent.type(screen.getByLabelText('Maximum tool calls for plan'), '30')
    await userEvent.type(screen.getByLabelText('Cost cap USD for plan'), '0.25')
    await userEvent.click(screen.getByRole('button', { name: 'Save plan' }))
    expect(updateAgentProfile).toHaveBeenLastCalledWith('plan', expect.objectContaining({ execution_policy: {
      max_attempts: 4, max_escalations: 0, max_tool_calls: 30, max_cost_usd: '0.25',
    } }))
    await userEvent.clear(screen.getByLabelText('Maximum attempts for plan'))
    await userEvent.clear(screen.getByLabelText('Maximum escalations for plan'))
    await userEvent.clear(screen.getByLabelText('Maximum tool calls for plan'))
    await userEvent.clear(screen.getByLabelText('Cost cap USD for plan'))
    await userEvent.click(screen.getByRole('button', { name: 'Save plan' }))
    expect(updateAgentProfile).toHaveBeenLastCalledWith('plan', expect.objectContaining({ execution_policy: {} }))
    updateAgentProfile.mockRejectedValueOnce(new Error('save failed'))
    await userEvent.click(screen.getByRole('button', { name: 'Save plan' }))
    await waitFor(() => expect(screen.queryByRole('status', { name: 'plan saved' })).toBeNull())
  })

  it('shows the actual coding agent and its changes without a task model selector', async () => {
    const initial = { task_id: 'CAR-1', profile_id: 3, profile: 'implementation', provider: 'omlx', model: 'Qwen3.6', recorded_at: '2026-11-15T09:00:00Z' }
    const expert = { task_id: 'CAR-1', profile_id: 8, profile: 'coder-expert', provider: 'OpenRouter', model: 'deepseek-v4.1', recorded_at: '2026-11-15T09:10:00Z' }
    const pending = { ...task, status: 'READY' as const, stage: 'queued', agent_execution: expert, agent_history: [initial, initial, expert] }
    const listModels = vi.fn(async () => [])
    render(<App api={{ ...api, listTasks: async () => [pending], getTask: async () => pending, listModels }} />)

    await userEvent.click(await screen.findByRole('button', { name: /CAR-1.*Login flow/i }))
    const agent = await screen.findByRole('region', { name: 'Coding agent' })
    expect(within(agent).getByText('Most recent model execution')).toBeTruthy()
    expect(within(agent).getByText('OpenRouter · deepseek-v4.1')).toBeTruthy()
    expect(screen.queryByLabelText('Task model')).toBeNull()
    expect(listModels).not.toHaveBeenCalled()
    await userEvent.click(within(agent).getByText('Agent changes'))
    expect(within(agent).getAllByRole('listitem')).toHaveLength(2)
    expect(within(agent).getByText(/implementation.*omlx.*Qwen3.6/)).toBeTruthy()
    expect(within(agent).getAllByText(/coder-expert/)).toHaveLength(2)
  })

  it('shows configuration changes within one profile and runtime outcomes', async () => {
    window.history.replaceState({}, '', '/?task=CAR-1')
    const initial = { task_id: 'CAR-1', profile_id: 3, profile: 'implementation', provider: 'same', model: 'same', configuration_id: 'first-config', configuration: {} }
    const changed = { ...initial, configuration_id: 'second-config' }
    const configured = { ...task, agent_execution: changed, agent_history: [initial, changed], agent_metrics: {
      jobs: 3, completed: 2, failed: 1, verified: 1, validation_failed: 1, duration_seconds: 12.5, by_profile: [{
        profile: 'implementation', model_provider: 'same', model: 'same', jobs: 3, retries: 1,
        completed: 2, failed: 1, verified: 1, validation_failed: 1, duration_seconds: 12.5,
      }],
    } }
    render(<App api={{ ...api, getTask: async () => configured }} />)
    const agent = await screen.findByRole('region', { name: 'Coding agent' })
    expect(within(agent).getByText('Configuration second-config')).toBeTruthy()
    await userEvent.click(within(agent).getByText('Agent changes'))
    expect(within(agent).getAllByRole('listitem')).toHaveLength(2)
    expect(within(agent).getByText(/Configuration changed/)).toBeTruthy()
    const results = screen.getByRole('region', { name: 'Model costs' })
    expect(within(results).getByText(/3 executions.*1 retries.*2 completed.*1 failed/)).toBeTruthy()
    expect(within(results).getByText(/Validation passed: 1.*Validation failed: 1/)).toBeTruthy()
    expect(within(results).getByText(/A completed execution means the agent finished/)).toBeTruthy()
  })

  it('combines outcomes and tokens by exact profile, provider and model without hiding unmatched history', async () => {
    window.history.replaceState({}, '', '/?task=CAR-1')
    const outcome = { profile: 'implementation', model_provider: 'first', model: 'same-model', jobs: 3, retries: 1,
      completed: 2, failed: 1, verified: 1, validation_failed: 1, duration_seconds: 125 }
    const usage = { profile: 'implementation', model_provider: 'first', model: 'same-model', calls: 5,
      priced_calls: 5, cost_usd: '0.20', input_tokens: 100, output_tokens: 25, cache_read_tokens: 50,
      cache_write_tokens: 10, cache_write_1h_tokens: 5, cost_sources: ['catalog'] }
    const combined: Task = { ...task, agent_metrics: { ...outcome, by_profile: [outcome, { ...outcome, model_provider: 'second', jobs: 7 }] },
      model_cost: { ...usage, calls: 8, currency: 'USD', unpriced_calls: 3, started_at: null,
        by_model: [usage, { ...usage, profile: 'advisor', calls: 3, priced_calls: 0, cost_usd: null }] } }
    render(<App api={{ ...api, getTask: async () => combined }} />)
    const results = await screen.findByRole('region', { name: 'Model costs' })
    const worker = within(results).getByRole('article', { name: 'implementation · first · same-model' })
    expect(within(worker).getByText(/3 executions.*1 retries.*2 completed.*1 failed/)).toBeTruthy()
    expect(within(worker).getByText('$0.2000')).toBeTruthy()
    expect(within(worker).getByText('160')).toBeTruthy()
    expect(within(worker).getByText('25')).toBeTruthy()
    expect(within(worker).getByText('50')).toBeTruthy()
    const advisor = within(results).getByRole('article', { name: 'Advisor · first · same-model' })
    expect(within(advisor).getByText('Unknown')).toBeTruthy()
    expect(within(advisor).queryByText(/3 executions/)).toBeNull()
    const other = within(results).getByRole('article', { name: 'implementation · second · same-model' })
    expect(within(other).getByText(/7 executions/)).toBeTruthy()
    expect(within(other).getByText('Token usage not recorded.')).toBeTruthy()
  })

  it('refreshes the parent agent when a child starts and retains changes between children', async () => {
    window.history.replaceState({}, '', '/?task=CAR-1')
    const first = { task_id: 'CAR-2', profile_id: 3, profile: 'implementation', provider: 'omlx', model: 'Qwen3.6' }
    const second = { ...first, task_id: 'CAR-3' }
    let parent = { ...task, subtask_count: 2, agent_execution: first, agent_history: [first] }
    let receive: ((event: import('./api').Event) => void) | undefined
    render(<App api={{ ...api, getTask: async () => parent, events: (callback) => { receive = callback; return () => {} } }} />)
    const agent = await screen.findByRole('region', { name: 'Coding agent' })
    expect(within(agent).getByText('Subtask CAR-2')).toBeTruthy()
    parent = { ...parent, agent_execution: second, agent_history: [first, second] }
    receive?.({ sequence: 500, task_id: 'CAR-3', discovery_id: null, type: 'agent.selected', created_at: '', payload: { parent_task_id: 'CAR-1' } })
    receive?.({ sequence: 501, task_id: 'CAR-3', discovery_id: null, type: 'pi.step', created_at: '', payload: {} })
    await waitFor(() => expect(within(agent).getByText('Subtask CAR-3')).toBeTruthy())
    await userEvent.click(within(agent).getByText('Agent changes'))
    expect(within(agent).getAllByRole('listitem')).toHaveLength(2)
    expect(within(agent).getByText(/Subtask CAR-2.*implementation.*omlx/)).toBeTruthy()
    expect(within(agent).getByText(/Subtask CAR-3.*implementation.*omlx/)).toBeTruthy()
  })

  it('labels unknown costs once and distinguishes recovered cost estimates', async () => {
    window.history.replaceState({}, '', '/?task=CAR-1')
    const unpriced = { ...task, model_cost: {
      calls: 1, priced_calls: 0, unpriced_calls: 1, recovered_calls: 0,
      cost_usd: null, currency: 'USD', started_at: null,
      input_tokens: 50, output_tokens: 10, cache_read_tokens: 0, cache_write_tokens: 0,
      by_model: [{ model_provider: 'gpt', model: 'gpt-6.1-sol', profile: 'implementation', calls: 1, priced_calls: 0, cost_usd: null }],
    } }
    const { unmount } = render(<App api={{ ...api, getTask: async () => unpriced }} />)
    const costs = await screen.findByRole('region', { name: 'Model costs' })
    expect(within(costs).queryByText('Unknown + unknown')).toBeNull()
    expect(within(costs).getAllByText('Unknown')).toHaveLength(2)
    unmount()
    const recovered = { ...unpriced, model_cost: { ...unpriced.model_cost, priced_calls: 1, unpriced_calls: 0, recovered_calls: 1, cost_usd: '0.002', by_model: [{ ...unpriced.model_cost.by_model[0], priced_calls: 1, cost_usd: '0.002', cost_sources: ['provider', 'catalog'] }] } }
    render(<App api={{ ...api, getTask: async () => recovered }} />)
    const recoveredCosts = await screen.findByRole('region', { name: 'Model costs' })
    expect(within(recoveredCosts).getByText('1 call estimated from recorded tokens and currently available rates.')).toBeTruthy()
    expect(within(recoveredCosts).getByText('Provider charge · Catalog estimate')).toBeTruthy()
  })

  it('only asks for a provider API key when authentication is enabled', async () => {
    const createModelProvider = vi.fn(async () => ({
      id: 1, name: 'Local', slug: 'local', kind: 'openai-compatible' as const,
      base_url: 'http://127.0.0.1:11435/v1', credential_configured: false,
      credential_hint: null, compatibility: {}, refresh_interval_minutes: 15,
      last_refresh_status: 'NEVER', last_refresh_error: null,
      default_model_id: null, active: true,
    }))
    render(<App api={{ ...api, createModelProvider }} />)

    await userEvent.click(await screen.findByRole('button', { name: 'Settings' }))
    await userEvent.click(await screen.findByRole('button', { name: '+ Provider' }))
    expect(screen.queryByLabelText('API key')).toBeNull()
    await userEvent.click(screen.getByLabelText('Requires API key'))
    expect(screen.getByLabelText('API key')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Show API key' })).toBeTruthy()
    await userEvent.click(screen.getByLabelText('Requires API key'))
    await userEvent.type(screen.getByLabelText('Name'), 'Local')
    await userEvent.type(screen.getByLabelText('Pi provider ID'), 'local')
    await userEvent.type(screen.getByLabelText('Base URL'), 'http://127.0.0.1:11435/v1')
    await userEvent.click(screen.getByRole('button', { name: 'Add provider' }))
    expect(createModelProvider).toHaveBeenCalledWith({
      name: 'Local', slug: 'local', base_url: 'http://127.0.0.1:11435/v1',
    })
  })

  it('continues a persistent Discovery conversation', async () => {
    const discovery: Discovery = {
      id: 7, project_id: 1, title: 'CSV direction', status: 'OPEN', task_id: null,
      state: { summary: 'Reuse ingestion.', findings: ['src/ingest.py'], decisions: [], unresolved_questions: [], inspected_resources: ['src/ingest.py'], commands: [], task_proposals: [] },
      final_summary: null, last_active_at: '2026-08-23T08:00:00Z', closed_at: null,
      current_turn: null,
      messages: [{ id: 1, sequence: 1, role: 'assistant', content: '**Use ingestion.**', metadata: {}, created_at: '2026-08-23T08:00:00Z' }],
    }
    const sendDiscoveryMessage = vi.fn(async () => discovery)
    render(<App api={{
      ...api,
      listProjects: async () => [{ id: 1, name: 'Repo', key: 'REP', repository_path: '/repo', default_branch: 'main', integration_branch: 'carlo-Dev', validation_commands: [] }],
      listDiscoveries: async () => [discovery],
      getDiscovery: async () => discovery,
      sendDiscoveryMessage,
    }} />)

    await userEvent.click(await screen.findByRole('button', { name: 'Discoveries' }))
    await userEvent.click(await screen.findByRole('button', { name: /CSV direction/ }))
    expect(screen.getByText('Use ingestion.')).toBeTruthy()
    await userEvent.type(screen.getByLabelText('Message'), 'What about errors?')
    await userEvent.click(screen.getByRole('button', { name: 'Send' }))
    expect(sendDiscoveryMessage).toHaveBeenCalledWith(7, 'What about errors?')
  })

  it('keeps Discovery attachments local until the message is sent', async () => {
    const discovery: Discovery = {
      id: 7, project_id: 1, title: 'CSV direction', status: 'OPEN', task_id: null,
      state: { summary: '', findings: [], decisions: [], unresolved_questions: [], inspected_resources: [], commands: [], task_proposals: [] },
      final_summary: null, last_active_at: '', closed_at: null, current_turn: null, messages: [],
    }
    const sendDiscoveryMessage = vi.fn(async () => discovery)
    render(<DiscoveriesView api={{
      ...api,
      listDiscoveries: async () => [discovery],
      getDiscovery: async () => discovery,
      sendDiscoveryMessage,
    }} projects={[]} event={null} setError={() => undefined} />)

    await userEvent.click(await screen.findByRole('button', { name: /CSV direction/ }))
    const input = screen.getByLabelText('Attach files')
    const file = new File(['{"ok":true}'], 'sample.json', { type: 'application/json' })
    await userEvent.upload(input, file)

    expect(screen.getByText('sample.json')).toBeTruthy()
    expect(sendDiscoveryMessage).not.toHaveBeenCalled()
    await userEvent.type(screen.getByLabelText('Message'), 'Analizza questo')
    await userEvent.click(screen.getByRole('button', { name: 'Send' }))
    expect(sendDiscoveryMessage).toHaveBeenCalledWith(7, 'Analizza questo', [file])
  })

  it('shows an image attachment inside the message draft', async () => {
    vi.stubGlobal('URL', {
      createObjectURL: vi.fn(() => 'blob:local-preview'),
      revokeObjectURL: vi.fn(),
    })
    const discovery: Discovery = {
      id: 7, project_id: 1, title: 'Image review', status: 'OPEN', task_id: null,
      state: { summary: '', findings: [], decisions: [], unresolved_questions: [], inspected_resources: [], commands: [], task_proposals: [] },
      final_summary: null, last_active_at: '', closed_at: null, current_turn: null, messages: [],
    }
    render(<DiscoveriesView api={{
      ...api,
      listDiscoveries: async () => [discovery],
      getDiscovery: async () => discovery,
    }} projects={[]} event={null} setError={() => undefined} />)

    await userEvent.click(await screen.findByRole('button', { name: /Image review/ }))
    const file = new File(['image'], 'preview.png', { type: 'image/png' })
    await userEvent.upload(screen.getByLabelText('Attach files'), file)

    const composer = screen.getByLabelText('Message').closest('form')!
    const preview = within(composer).getByRole('img', { name: 'preview.png' })
    expect(preview.getAttribute('src')).toBe('blob:local-preview')
  })

  it('shows completed Discovery proposals as task actions in the chat', async () => {
    const proposal = {
      id: 'csv', title: 'Add CSV import', megaprompt: 'Implement CSV import.', depends_on: [],
      draft_source: 'current',
      plan_draft: { brief_markdown: 'Reuse the **existing ingestion service**.', plan_markdown: 'Implement parsing and preserve the error envelope.', metadata: { implementation_tasks: [
        { id: 'parser', title: 'Parse CSV', position: 0, objective: 'Parse CSV rows.', interfaces: ['Produce parsed records'], constraints: [], done_when: ['Valid CSV rows are imported'] },
        { id: 'validation', title: 'Validate imports', position: 1, objective: 'Reject invalid CSV rows.', interfaces: ['Consume parsed records'], constraints: [], done_when: ['Invalid rows produce useful errors'] },
      ] } },
    }
    const discovery: Discovery = {
      id: 9, project_id: 1, title: 'Plan CSV', status: 'OPEN', task_id: null,
      state: { summary: 'CSV is understood.', findings: [], decisions: [], unresolved_questions: [], inspected_resources: [], commands: [], task_proposals: [proposal] },
      final_summary: null, last_active_at: '', closed_at: null, current_turn: null, messages: [],
    }
    const createDiscoveryTasks = vi.fn(async () => [])
    render(<DiscoveriesView api={{ ...api, listDiscoveries: async () => [discovery], getDiscovery: async () => discovery, createDiscoveryTasks }} projects={[]} event={null} setError={() => undefined} />)

    await userEvent.click(await screen.findByRole('button', { name: /Plan CSV/ }))
    const chat = document.querySelector<HTMLElement>('.message-stream')!
    expect(within(chat).getByText('Add CSV import')).toBeTruthy()
    expect(within(chat).getByText('2 subtasks')).toBeTruthy()
    expect(within(chat).getByText('Parse CSV')).toBeTruthy()
    const parser = within(chat).getByText('Parse CSV').closest('details')!
    await userEvent.click(within(parser).getByText('Parse CSV'))
    expect(within(parser).getByText('Done when: Valid CSV rows are imported')).toBeTruthy()
    await userEvent.click(within(chat).getByRole('button', { name: 'Create all Ready tasks' }))
    expect(createDiscoveryTasks).toHaveBeenCalledWith(9, undefined)
  })

  it('shows a parent tree and disables single creation until its parent dependency exists', async () => {
    const child = (position: number) => ({
      id: `wp-${position}`, title: `Child ${position}`, position, objective: `Outcome ${position}`,
      files: [{ path: `src/${position}.py`, mode: 'edit' as const, ranges: [], symbols: [], reason: 'Scope' }],
      interfaces: ['Preserve API'], changes: { [`src/${position}.py`]: 'Implement' }, constraints: [],
      verification: { commands: [`pytest -q tests/test_${position}.py`], success: 'Pass' },
      done_when: ['Tests pass'], budget: { max_tool_calls: 20 },
    })
    const proposals = [
      { id: 'archive', title: 'Archive', megaprompt: 'Build archive', depends_on: [], draft_source: 'a', plan_draft: { brief_markdown: 'Brief', plan_markdown: 'Plan', metadata: { implementation_tasks: [child(0)] } } },
      { id: 'ui', title: 'UI', megaprompt: 'Build UI', depends_on: ['archive'], draft_source: 'b', plan_draft: { brief_markdown: 'Brief', plan_markdown: 'Plan', metadata: { implementation_tasks: [child(0), child(1), child(2)] } } },
    ]
    const discovery: Discovery = {
      id: 12, project_id: 1, title: 'Build app', status: 'OPEN', task_id: null,
      state: { task_proposals: proposals }, final_summary: null, last_active_at: '', closed_at: null, current_turn: null, messages: [],
    }
    const createDiscoveryTasks = vi.fn(async () => [])
    render(<DiscoveriesView api={{ ...api, listDiscoveries: async () => [discovery], getDiscovery: async () => discovery, createDiscoveryTasks }} projects={[]} event={null} setError={() => undefined} />)
    await userEvent.click(await screen.findByRole('button', { name: /Build app/ }))
    const chat = document.querySelector<HTMLElement>('.message-stream')!
    expect(within(chat).getByText('1 subtask')).toBeTruthy()
    expect(within(chat).getByText('3 subtasks')).toBeTruthy()
    expect(within(chat).getByText('Depends on: Archive')).toBeTruthy()
    const childTwo = within(chat).getByText('Child 2').closest('details')!
    await userEvent.click(within(childTwo).getByText('Child 2'))
    expect(within(childTwo).getByText('Outcome 2')).toBeTruthy()
    expect(within(childTwo).getByText('Interfaces: Preserve API')).toBeTruthy()
    expect(within(childTwo).getByText(/pytest -q tests\/test_2.py/)).toBeTruthy()
    const single = within(chat).getAllByRole('button', { name: 'Create task' }) as HTMLButtonElement[]
    expect(single[0].disabled).toBe(false)
    expect(single[1].disabled).toBe(true)
    const context = document.querySelector<HTMLElement>('.discovery-context')!
    const contextSingle = within(context).getAllByRole('button', { name: 'Create Ready task' }) as HTMLButtonElement[]
    expect(contextSingle[0].disabled).toBe(false)
    expect(contextSingle[1].disabled).toBe(true)
    await userEvent.click(single[0])
    expect(createDiscoveryTasks).toHaveBeenCalledWith(12, ['archive'])
  })

  it('shows planner failure and disables creation', async () => {
    const proposal = {
      id: 'archive', title: 'Archivio destinazioni', megaprompt: 'Build it.', depends_on: [],
      planning_error: 'Planner returned invalid work packages', validation_error: 'Planner returned invalid work packages',
      brief_markdown: 'Brief', plan_markdown: 'Plan',
      metadata: { skills: [], implementation_tasks: [{
        id: 'wp-1', title: 'Archivio', position: 0, objective: 'Persist destinations.',
        files: [{ path: 'src/archive.py', mode: 'create' as const, ranges: [], symbols: [], reason: 'New archive' }],
        interfaces: [], changes: { docs: 'stray key' }, constraints: [],
        verification: { commands: [], success: 'Pass' }, done_when: [], budget: { max_tool_calls: 20 },
      }], implementation_phases: ['Archivio'], validation_commands: ['pytest -q'], browser_validation: false, build_required: false, run_required: false, deployment_expected: false, risk_flags: [], affected_areas: [] },
    }
    const before: Discovery = {
      id: 11, project_id: 1, title: 'Archivio', status: 'OPEN', task_id: null,
      state: { summary: '', findings: [], decisions: [], unresolved_questions: [], inspected_resources: [], commands: [], task_proposals: [proposal] },
      final_summary: null, last_active_at: '', closed_at: null, current_turn: null,
      messages: [{ id: 1, sequence: 1, role: 'user', content: 'Plan it', metadata: {}, created_at: '2026-09-19T09:00:00Z' }],
    }
    const createDiscoveryTasks = vi.fn(async () => [])
    render(<DiscoveriesView api={{
      ...api, listDiscoveries: async () => [before], getDiscovery: async () => before, createDiscoveryTasks,
    }} projects={[]} event={null} setError={() => undefined} />)

    await userEvent.click(await screen.findByRole('button', { name: /Archivio/ }))
    const chat = document.querySelector<HTMLElement>('.message-stream')!
    expect((within(chat).getByRole('button', { name: 'Create all Ready tasks' }) as HTMLButtonElement).disabled).toBe(true)
    expect(within(chat).getByText('Planner returned invalid work packages')).toBeTruthy()
    expect(createDiscoveryTasks).not.toHaveBeenCalled()
  })

  it('keeps Discovery task actions disabled until subtasks are planned', async () => {
    const discovery: Discovery = {
      id: 10, project_id: 1, title: 'Incomplete plan', status: 'OPEN', task_id: null,
      state: { summary: '', findings: [], decisions: [], unresolved_questions: [], inspected_resources: [], commands: [], task_proposals: [{
        id: 'csv', title: 'Add CSV import', megaprompt: 'Implement CSV import.', depends_on: [],
        brief_markdown: 'Reuse ingestion.', plan_markdown: 'Implement parsing.',
        metadata: { skills: [], implementation_phases: [], validation_commands: ['pytest -q'], browser_validation: false, build_required: false, run_required: false, deployment_expected: false, risk_flags: [], affected_areas: ['src/ingest.py'] },
      }] },
      final_summary: null, last_active_at: '', closed_at: null, current_turn: null, messages: [],
    }
    render(<DiscoveriesView api={{ ...api, listDiscoveries: async () => [discovery], getDiscovery: async () => discovery }} projects={[]} event={null} setError={() => undefined} />)

    await userEvent.click(await screen.findByRole('button', { name: /Incomplete plan/ }))
    const chat = document.querySelector<HTMLElement>('.message-stream')!
    expect((within(chat).getByRole('button', { name: 'Create all Ready tasks' }) as HTMLButtonElement).disabled).toBe(true)
  })

  it('deletes a Discovery from its confirmation control', async () => {
    const discovery: Discovery = {
      id: 14, project_id: 1, title: 'Old discovery', status: 'CLOSED', task_id: null,
      state: {}, final_summary: null, last_active_at: '', closed_at: null, current_turn: null, messages: [],
    }
    const deleteDiscovery = vi.fn(async () => undefined)
    render(<DiscoveriesView api={{ ...api, listDiscoveries: async () => [discovery], getDiscovery: async () => discovery, deleteDiscovery }} projects={[]} event={null} setError={() => undefined} />)
    await userEvent.click(await screen.findByRole('button', { name: /Old discovery/ }))
    await userEvent.click(screen.getByRole('button', { name: 'Delete Discovery' }))
    await userEvent.click(screen.getByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(deleteDiscovery).toHaveBeenCalledWith(14))
  })

  it('renders aggregated realtime Discovery deltas', async () => {
    const discovery: Discovery = {
      id: 8, project_id: 1, title: 'Streaming', status: 'OPEN', task_id: null,
      state: { summary: '', findings: [], decisions: [], unresolved_questions: [], inspected_resources: [], commands: [], task_proposals: [] },
      final_summary: null, last_active_at: '2026-08-23T08:00:00Z', closed_at: null,
      current_turn: { id: 4, status: 'RUNNING', kind: 'CHAT', cancel_requested_at: null, error: null }, messages: [],
    }
    const discoveryApi = { ...api, listDiscoveries: async () => [discovery], getDiscovery: async () => discovery }
    const { rerender } = render(<DiscoveriesView api={discoveryApi} projects={[]} event={null} setError={() => undefined} />)
    await userEvent.click(await screen.findByRole('button', { name: /Streaming/ }))
    rerender(<DiscoveriesView api={discoveryApi} projects={[]} event={{ sequence: 98, task_id: null, discovery_id: 8, type: 'discovery.tool.started', payload: { tool: 'read', detail: 'src/ingest.py' }, created_at: '2026-08-23T08:00:30Z' }} setError={() => undefined} />)
    expect(await screen.findByText('read · src/ingest.py')).toBeTruthy()
    rerender(<DiscoveriesView api={discoveryApi} projects={[]} event={{ sequence: 99, task_id: null, discovery_id: 8, type: 'discovery.message.delta', payload: { turn_id: 4, delta: 'Repository evidence' }, created_at: '2026-08-23T08:01:00Z' }} setError={() => undefined} />)
    expect(await screen.findByText('Repository evidence')).toBeTruthy()
  })

  it('shows login before loading the board', async () => {
    const user: User = { username: 'admin', role: 'admin' }
    const login = vi.fn(async () => user)
    const unauthenticatedApi = {
      ...api,
      me: async () => { throw new AuthenticationRequired() },
      login,
      listTasks: vi.fn(api.listTasks),
    }

    render(<App api={unauthenticatedApi} />)

    expect(await screen.findByRole('heading', { name: 'Sign in to CARLO' })).toBeTruthy()
    expect(unauthenticatedApi.listTasks).not.toHaveBeenCalled()
    await userEvent.type(screen.getByLabelText('Username'), 'admin')
    await userEvent.type(screen.getByLabelText('Password'), 'admin-password')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(login).toHaveBeenCalledWith('admin', 'admin-password')
    expect(await screen.findByRole('heading', { name: 'Not Ready' })).toBeTruthy()
  })

  it('logs out to the login form', async () => {
    const logout = vi.fn(async () => undefined)
    render(<App api={{ ...api, logout }} />)

    await userEvent.click(await screen.findByRole('button', { name: 'Sign out' }))

    expect(logout).toHaveBeenCalledOnce()
    expect(await screen.findByRole('heading', { name: 'Sign in to CARLO' })).toBeTruthy()
  })

  it('drags a Ready card onto another to reorder the column', async () => {
    const first: Task = { ...task, id: 'CAR-1', title: 'First', status: 'READY', stage: 'queued', parent_task_id: null as string | null }
    const second: Task = { ...task, id: 'CAR-2', title: 'Second', status: 'READY', stage: 'queued', parent_task_id: null as string | null }
    const reorderTasks = vi.fn(async () => [second, first])
    render(<App api={{ ...api, listTasks: async () => [first, second], reorderTasks }} />)

    const firstCard = await screen.findByRole('button', { name: /CAR-1 First/ })
    const secondCard = await screen.findByRole('button', { name: /CAR-2 Second/ })
    fireEvent.dragStart(firstCard)
    fireEvent.dragOver(secondCard)
    fireEvent.drop(secondCard)

    expect(reorderTasks).toHaveBeenCalledWith(['CAR-2', 'CAR-1'])
  })

  it('does not let a Failed card be dragged', async () => {
    const failed: Task = { ...task, id: 'CAR-1', title: 'Failed goal', status: 'FAILED', stage: 'blocked', parent_task_id: null as string | null }
    render(<App api={{ ...api, listTasks: async () => [failed] }} />)

    const card = await screen.findByRole('button', { name: /CAR-1 Failed goal/ })
    expect(card.draggable).toBe(false)
  })
})

it('shows worker startup issues and keeps a paused task actionable after reload', async () => {
  const paused: Task = { ...task, status: 'IN_PROGRESS', stage: 'blocked', approved_plan_revision: 1,
    intervention: 'Check Accessibility for XCTest.', idle_timeouts: [
      { type: 'agent.idle_timeout', sequence: 42, created_at: task.updated_at, task_id: 'CAR-2', discovery_id: null,
        payload: { profile: 'advisor', timeout_seconds: 600, screenshot: 'test.png' } },
    ] }
  const retrySubtask = vi.fn(async () => paused)
  render(<App api={{ ...api, retrySubtask,
    workerStartup: async () => ({ type: 'worker.blocked', sequence: 1, created_at: task.updated_at,
      task_id: null, discovery_id: null, payload: { mac_warning: 'Check Developer Mode', mac_checks: { developer_mode: false } } }),
    listTasks: async () => [paused], getTask: async () => paused }} />)
  expect(await screen.findByText(/Worker blocked/)).toBeTruthy()
  expect(screen.getByText('Action required')).toBeTruthy()
  expect(screen.getByRole('alert').textContent).toContain('Check Accessibility')
  await userEvent.click(screen.getByRole('button', {name: 'Open CAR-1'}))
  const image = await screen.findByRole('link', {name: 'Open desktop screenshot'})
  expect(image.getAttribute('href')).toBe('/api/tasks/CAR-2/timeouts/42/screenshot')
  await userEvent.click(await screen.findByRole('button', {name: 'Check again and resume'}))
  expect(retrySubtask).toHaveBeenCalledWith('CAR-1')
})

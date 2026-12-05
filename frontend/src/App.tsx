import { t, tr, p, number as formatNumber, stateLabel, useLocale, getLocale, LanguageSelector } from './i18n'
import { Component, FormEvent, ReactNode, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import Markdown from 'react-markdown'

import {
  AuthenticationRequired,
  httpApi,
  type Api,
  type Discovery,
  type Event,
  type Plan,
  type Project,
  type Task,
  type TaskStatus,
  type User,
} from './api'
import { ActionsView } from './ActionsView'
import { DiscoveriesView } from './DiscoveriesView'
import { SettingsView } from './SettingsView'
import { profileLabel } from './agentProfiles'
import { ProjectView } from './ProjectView'
import './styles.css'

const getColumns = (): { status: TaskStatus; label: string; code: string }[] => [
  { status: 'NOT_READY', label: t("app.not_ready"), code: 'PLAN' },
  { status: 'READY', label: t("app.ready"), code: 'QUEUE' },
  { status: 'IN_PROGRESS', label: t("app.in_progress"), code: 'RUN' },
  { status: 'TEST', label: t("app.test"), code: 'VERIFY' },
  { status: 'DONE', label: t("app.done"), code: 'CLEAR' },
  { status: 'FAILED', label: t("app.failed"), code: 'HALT' },
]
const COLLAPSED_GOAL_LENGTH = 800
const DONE_RETENTION_MS = 14 * 24 * 60 * 60 * 1000
const PROJECT_COLORS = ['#dbe9e1', '#f2dfb7', '#d9e4f2', '#eadbea', '#f2d7d1', '#dce5bd']

class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state: { error: Error | null } = { error: null }

  static getDerivedStateFromError(error: Error) {
    return { error }
  }

  render() {
    if (this.state.error) {
      return <div className="error-banner" role="alert">{tr("app.questa_schermata_si_e_bloccata_per_un_errore", { message: this.state.error.message })}</div>
    }
    return this.props.children
  }
}

function readText(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result))
    reader.onerror = () => reject(new Error(t("app.could_not_read_markdown_file")))
    reader.readAsText(file)
  })
}

export function App({ api = httpApi }: { api?: Api }) {
  useLocale()
  const [user, setUser] = useState<User | null>()
  const [projects, setProjects] = useState<Project[]>([])
  const [tasks, setTasks] = useState<Task[]>([])
  const [discoveries, setDiscoveries] = useState<Discovery[]>([])
  const [selected, setSelected] = useState<Task | null>(null)
  const selectedRef = useRef(selected)
  selectedRef.current = selected
  const [connected, setConnected] = useState(false)
  const [error, setError] = useState('')
  const [view, setView] = useState<'board' | 'project' | 'discoveries' | 'actions' | 'settings'>('board')
  const [openDiscoveryId, setOpenDiscoveryId] = useState<number | null>(null)
  const [boardLevel, setBoardLevel] = useState<'execution' | 'goals'>('execution')
  const [lastEvent, setLastEvent] = useState<Event | null>(null)
  const [selectedProjectId, setSelectedProjectId] = useState<number | null>(null)
  const [installUpdate, setInstallUpdate] = useState<(() => void) | null>(null)
  const [detailWidth, setDetailWidth] = useState(() => Math.round(window.innerWidth / 2))

  useEffect(() => {
    const ready = (event: globalThis.Event) => setInstallUpdate(() => (event as CustomEvent<() => void>).detail)
    window.addEventListener('carlo-update-ready', ready)
    return () => window.removeEventListener('carlo-update-ready', ready)
  }, [])

  const refresh = useCallback(async () => {
    try {
      const [nextProjects, nextTasks, nextDiscoveries] = await Promise.all([
        api.listProjects(), api.listTasks(), api.listDiscoveries(),
      ])
      setProjects(nextProjects)
      setTasks(nextTasks)
      setDiscoveries(nextDiscoveries)
      setError('')
    } catch (cause) {
      if (cause instanceof AuthenticationRequired) {
        setUser(null)
        return
      }
      setError(cause instanceof Error ? cause.message : t("app.could_not_load_carlo_state"))
    }
  }, [api])

  useEffect(() => {
    let active = true
    void api.me().then((nextUser) => {
      if (active) setUser(nextUser)
    }).catch((cause) => {
      if (!active) return
      if (cause instanceof AuthenticationRequired) setUser(null)
      else setError(cause instanceof Error ? cause.message : t("app.could_not_verify_session"))
    })
    return () => { active = false }
  }, [api])

  useEffect(() => {
    if (!user) return
    let taskRefreshTimer: number | undefined
    let discoveryRefreshTimer: number | undefined
    let refreshSelected = false
    let active = true
    const report = (cause: unknown) => {
      if (!active) return
      if (cause instanceof AuthenticationRequired) setUser(null)
      else setError(cause instanceof Error ? cause.message : String(cause))
    }
    void refresh()
    const closeEvents = api.events(
      (event) => {
        setLastEvent(event)
        if (event.task_id) {
          refreshSelected ||= event.task_id === selectedRef.current?.id || event.payload?.parent_task_id === selectedRef.current?.id
          if (taskRefreshTimer) window.clearTimeout(taskRefreshTimer)
          taskRefreshTimer = window.setTimeout(() => {
            void api.listTasks().then((items) => { if (active) setTasks(items) }).catch(report)
            const current = selectedRef.current
            if (refreshSelected && current) {
              refreshSelected = false
              void api.getTask(current.id).then((item) => {
                if (active && selectedRef.current?.id === current.id) setSelected(item)
              }).catch(report)
            }
          }, 150)
        }
        if (event.discovery_id && event.type.startsWith('discovery.turn.')) {
          if (discoveryRefreshTimer) window.clearTimeout(discoveryRefreshTimer)
          discoveryRefreshTimer = window.setTimeout(() => {
            void api.listDiscoveries().then((items) => { if (active) setDiscoveries(items) }).catch(report)
          }, 150)
        }
      },
      (online) => { if (active) { setConnected(online); if (online) void refresh() } },
      () => setUser(null),
    )
    return () => {
      active = false
      if (taskRefreshTimer) window.clearTimeout(taskRefreshTimer)
      if (discoveryRefreshTimer) window.clearTimeout(discoveryRefreshTimer)
      closeEvents()
    }
  }, [api, refresh, user])

  const active = useMemo(() => tasks.find((task) => task.status === 'IN_PROGRESS' && !task.superseded_at), [tasks])
  const workingDiscovery = useMemo(
    () => discoveries.find((discovery) =>
      discovery.current_turn?.status === 'RUNNING' || discovery.current_turn?.status === 'QUEUED'
    ),
    [discoveries],
  )
  const visibleTasks = useMemo(() => tasks.filter((task) =>
    (selectedProjectId === null || task.project_id === selectedProjectId)
    && !task.superseded_at
    && (task.status !== 'DONE' || Date.parse(task.updated_at) >= Date.now() - DONE_RETENTION_MS)
  ), [selectedProjectId, tasks])
  const boardTasks = useMemo(() => visibleTasks.filter((task) =>
    boardLevel === 'goals' ? !task.parent_task_id : !task.subtask_count
  ), [boardLevel, visibleTasks])
  const hasAggregates = visibleTasks.some((task) => task.subtask_count)
  const [draggedTaskId, setDraggedTaskId] = useState<string | null>(null)
  const reorderableColumns: TaskStatus[] = ['NOT_READY', 'READY']

  async function reorderColumn(status: TaskStatus, draggedId: string, targetId: string) {
    const ids = boardTasks.filter((task) => task.status === status).map((task) => task.id)
    const from = ids.indexOf(draggedId)
    const to = ids.indexOf(targetId)
    if (from === -1 || to === -1 || from === to) return
    ids.splice(from, 1)
    ids.splice(to, 0, draggedId)
    try {
      await api.reorderTasks(ids)
      await refresh()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("app.could_not_reorder_tasks"))
    }
  }

  async function act(action: () => Promise<Task>) {
    try {
      const task = await action()
      setSelected(task)
      await refresh()
    } catch (cause) {
      if (cause instanceof AuthenticationRequired) {
        setUser(null)
        return
      }
      setError(cause instanceof Error ? cause.message : t("app.action_failed"))
      await refresh()
    }
  }

  async function beginPlanning(task: Task) {
    setSelected(task)
    await act(() => api.startPlanning(task.id))
  }

  async function openTask(taskId: string) {
    try {
      setSelected(await api.getTask(taskId))
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("app.could_not_open_task"))
    }
  }

  useEffect(() => {
    if (!user) return
    const taskId = new URLSearchParams(window.location.search).get('task')
    if (taskId) void openTask(taskId)
  }, [user])

  async function openReworkChat(taskId: string) {
    try {
      const discovery = await api.reworkChat(taskId)
      setOpenDiscoveryId(discovery.id)
      setSelected(null)
      setView('discoveries')
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("app.could_not_open_the_rework_chat"))
    }
  }

  if (user === undefined) {
    return <main className="auth-shell"><p>{t("app.starting_carlo")}</p></main>
  }

  if (user === null) {
    return <LoginForm api={api} authenticated={setUser} />
  }

  async function signOut() {
    try {
      await api.logout()
    } finally {
      setProjects([])
      setTasks([])
      setSelected(null)
      setUser(null)
    }
  }

  return (
    <div className={view === 'discoveries' ? 'shell discovery-mode' : 'shell'}>
      <header className="masthead">
        <div className="wordmark"><span>{t("app.carlo")}</span><sup>{t("app.v3")}</sup></div>
        <p>{t("app.slow_but_relentless")}</p>
        <nav className="view-tabs" aria-label={t("app.main_views")}>
          <button className={view === 'board' ? 'active' : ''} onClick={() => { setView('board'); setSelected(null) }}>{t("app.board")}</button>
          <button className={view === 'project' ? 'active' : ''} onClick={() => { setView('project'); setSelected(null) }}>{t("app.project")}</button>
          <button className={view === 'discoveries' ? 'active' : ''} onClick={() => { setView('discoveries'); setSelected(null) }}>{t("app.discoveries")}</button>
          <button className={view === 'actions' ? 'active' : ''} onClick={() => { setView('actions'); setSelected(null) }}>{t("app.actions")}</button>
          <button className={view === 'settings' ? 'active' : ''} onClick={() => { setView('settings'); setSelected(null) }}>{t("app.settings")}</button>
        </nav>
        <div className="runtime-state">
          <span className={active ? 'pulse active' : 'pulse'} aria-hidden="true" />
          <span className="executor-state" title={active ? t("app.running", { id: active.id }) : t("app.executor_idle")}>{active ? t("app.running", { id: active.id }) : t("app.executor_idle")}</span>
          <button
            className={workingDiscovery ? 'discovery-indicator active' : 'discovery-indicator'}
            onClick={() => setView('discoveries')}
            title={workingDiscovery ? t("app.pi_sta_lavorando", { title: workingDiscovery.title }) : t("app.nessuna_discovery_attiva")}
          >
            <span className={workingDiscovery ? 'pulse active' : 'pulse'} aria-hidden="true" />
            <span>{workingDiscovery ? t("app.pi_sta_lavorando_2", { title: workingDiscovery.title }) : t("app.discovery_idle")}</span>
          </button>
          <span className={connected ? 'connection online' : 'connection'}>
            {connected ? t("app.live") : t("app.reconnecting")}
          </span>
          <span className="signed-user">{user.username}</span>
          <button className="sign-out" onClick={() => void signOut()}>{t("app.sign_out")}</button>
        </div>
      </header>

      {view === 'board' && <CreateStrip api={api} projects={projects} refresh={refresh} setError={setError} onTaskCreated={beginPlanning}>
        <nav className="project-filter" aria-label={t("app.projects")}>
          <button className={selectedProjectId === null ? 'active' : ''} aria-pressed={selectedProjectId === null} onClick={() => setSelectedProjectId(null)}>{t("app.all")}</button>
          {hasAggregates && <button className="board-level-toggle" onClick={() => setBoardLevel(boardLevel === 'execution' ? 'goals' : 'execution')}>
            {boardLevel === 'execution' ? t("app.execution_tasks_goals") : t("app.goals_execution_tasks")}
          </button>}
          {projects.map((project) => <button
            key={project.id}
            className={selectedProjectId === project.id ? 'active' : ''}
            aria-pressed={selectedProjectId === project.id}
            style={{ backgroundColor: PROJECT_COLORS[(project.id - 1) % PROJECT_COLORS.length] }}
            onClick={() => setSelectedProjectId(project.id)}
          >{project.key} · {project.name}</button>)}
        </nav>
      </CreateStrip>}
      {error && <div className="error-banner" role="alert"><span>{error}</span><button className="error-banner-close" aria-label={t("app.chiudi")} onClick={() => setError('')}>{t("app.message")}</button></div>}
      {installUpdate && <div className="update-banner">{tr("app.a_carlo_update_is_ready", { value: <button onClick={installUpdate}>{t("app.update_now")}</button> })}</div>}

      <ErrorBoundary key={view}>
      {view === 'board' ? <main className={selected ? 'workspace detail-open' : 'workspace'}>
        <section className="board" aria-label={t("app.task_board")}>
          {getColumns().map((column) => {
            const cards = boardTasks.filter((task) => task.status === column.status)
            return (
              <section className="column" key={column.status} aria-labelledby={`column-${column.status}`}>
                <header className="column-header">
                  <span>{column.code}</span>
                  <h2 id={`column-${column.status}`}>{column.label}</h2>
                  <b>{cards.length}</b>
                </header>
                <div className="card-stack">
                  {cards.map((task) => {
                    const reorderable = reorderableColumns.includes(column.status)
                    return (
                    <button
                      className={`${task.status === 'IN_PROGRESS' ? 'task-card running' : 'task-card'}${reorderable && draggedTaskId === task.id ? ' dragging' : ''}`}
                      key={task.id}
                      onClick={() => void openTask(task.id)}
                      aria-label={t("app.message_2", { id: task.id, title: task.title, value: task.parent_title ? ` ${task.parent_title}` : '' })}
                      draggable={reorderable}
                      onDragStart={reorderable ? () => setDraggedTaskId(task.id) : undefined}
                      onDragEnd={reorderable ? () => setDraggedTaskId(null) : undefined}
                      onDragOver={reorderable ? (event) => event.preventDefault() : undefined}
                      onDrop={reorderable ? (event) => {
                        event.preventDefault()
                        if (draggedTaskId && draggedTaskId !== task.id) void reorderColumn(column.status, draggedTaskId, task.id)
                        setDraggedTaskId(null)
                      } : undefined}
                    >
                      <span className="task-id">{task.id}</span>
                      <strong>{task.title}</strong>
                      <span className="stage">{stateLabel(task.stage)}</span>
                      {task.checkpoint_sha && <code>{task.checkpoint_sha.slice(0, 7)}</code>}
                      {task.parent_title && <span className="task-parent">{task.parent_title}</span>}
                    </button>
                    )
                  })}
                  {!cards.length && <p className="empty">{t("app.no_tasks_at_this_stage")}</p>}
                </div>
              </section>
            )
          })}
        </section>

        {selected && (
          <TaskDetail
            task={selected}
            loadValidationLog={id => api.getValidationLog(selected.id, id)}
            close={() => setSelected(null)}
            startPlanning={() => void act(() => api.startPlanning(selected.id))}
            replan={() => void act(() => api.replanTask(selected.id))}
            replanTechnical={() => void act(() => api.replanTechnicalTask(selected.id))}
            rework={() => void act(() => api.reworkTask(selected.id))}
            reworkChat={() => void openReworkChat(selected.id)}
            retry={() => void act(() => api.retrySubtask(selected.id))}
            stop={() => void act(() => api.stopTask(selected.id))}
            hold={() => void act(() => api.holdTask(selected.id))}
            resume={() => void act(() => api.resumeTask(selected.id))}
            deleteTask={() => void api.deleteTask(selected.id).then(() => { setSelected(null); return refresh() }).catch((cause) => setError(String(cause)))}
            onOpenParent={() => selected.parent_task_id && void openTask(selected.parent_task_id)}
            approve={() => selected.plan && void act(() =>
              api.approvePlan(selected.id, selected.plan!.revision, selected.version)
            )}
            answerPlanning={(answer) => void act(() => api.answerPlanning(selected.id, answer))}
            width={detailWidth}
            resize={setDetailWidth}
          />
        )}
      </main> : view === 'project' ? <ProjectView api={api} projects={projects} /> : view === 'discoveries' ? <DiscoveriesView api={api} projects={projects} event={lastEvent} connected={connected} setError={setError} openDiscoveryId={openDiscoveryId} onOpenedDiscovery={() => setOpenDiscoveryId(null)} /> : view === 'actions' ? <ActionsView api={api} projects={projects} event={lastEvent} setError={setError} /> : <SettingsView api={api} event={lastEvent} setError={setError} />}
      </ErrorBoundary>
    </div>
  )
}

function LoginForm({ api, authenticated }: {
  api: Api
  authenticated: (user: User) => void
}) {
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    setBusy(true)
    setError('')
    try {
      authenticated(await api.login(String(data.get('username')), String(data.get('password'))))
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("app.sign_in_failed"))
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="auth-shell">
      <section className="login-panel" aria-labelledby="login-title">
        <div className="wordmark"><span>{t("app.carlo")}</span><sup>{t("app.v3")}</sup></div>
        <p>{t("app.slow_but_relentless")}</p>
        <h1 id="login-title">{t("app.sign_in_to_carlo")}</h1>
        <LanguageSelector />
        <form onSubmit={submit}>
          <label>{tr("app.username", { value: <input name="username" autoComplete="username" required autoFocus /> })}</label>
          <label>{tr("app.password", { value: <input name="password" type="password" autoComplete="current-password" required /> })}</label>
          {error && <div className="login-error" role="alert">{error}</div>}
          <button type="submit" disabled={busy}>{busy ? t("app.signing_in") : t("app.sign_in")}</button>
        </form>
      </section>
    </main>
  )
}

function CreateStrip({ api, projects, refresh, setError, onTaskCreated, children }: {
  api: Api
  projects: Project[]
  refresh: () => Promise<void>
  setError: (message: string) => void
  onTaskCreated: (task: Task) => Promise<void>
  children: ReactNode
}) {
  const [projectOpen, setProjectOpen] = useState(false)
  const [taskOpen, setTaskOpen] = useState(false)
  const [promptMode, setPromptMode] = useState<'text' | 'file'>('text')

  async function submitProject(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const data = new FormData(form)
    try {
      await api.createProject({
        name: String(data.get('name')),
        key: String(data.get('key')).toUpperCase(),
        repository_path: String(data.get('repository_path')),
      })
      form.reset()
      setProjectOpen(false)
      await refresh()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("app.could_not_create_project"))
    }
  }

  async function submitTask(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const data = new FormData(form)
    try {
      let goal = String(data.get('goal') || '')
      let promptFilename: string | undefined
      if (promptMode === 'file') {
        const file = (form.elements.namedItem('prompt_file') as HTMLInputElement | null)?.files?.[0]
        if (!file || !file.name.toLowerCase().endsWith('.md')) {
          throw new Error(t("app.choose_a_markdown_md_file"))
        }
        if (file.size > 1024 * 1024) throw new Error(t("app.megaprompt_must_be_at_most_1_mib"))
        goal = await readText(file)
        promptFilename = file.name
      }
      if (!goal.trim()) throw new Error(t("app.megaprompt_cannot_be_empty"))
      const task = await api.createTask({
        project_id: Number(data.get('project_id')),
        title: String(data.get('title')),
        goal,
        ...(promptFilename ? { prompt_filename: promptFilename } : {}),
      })
      form.reset()
      setPromptMode('text')
      setTaskOpen(false)
      await onTaskCreated(task)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("app.could_not_create_task"))
    }
  }

  return (
    <section className="create-strip" aria-label={t("app.create")}>
      <div className="create-actions">
        <button onClick={() => setProjectOpen(!projectOpen)} aria-expanded={projectOpen}>{t("app.project_2")}</button>
        <button onClick={() => setTaskOpen(!taskOpen)} disabled={!projects.length}>{t("app.task")}</button>
      </div>
      {children}
      {projectOpen && (
        <form onSubmit={submitProject}>
          <label>{tr("app.name", { value: <input name="name" required /> })}</label>
          <label>{tr("app.key", { value: <input name="key" required maxLength={12} /> })}</label>
          <label>{tr("app.repository_path", { value: <input name="repository_path" required /> })}</label>
          <button type="submit">{t("app.create_project")}</button>
        </form>
      )}
      {taskOpen && (
        <div className="modal-backdrop">
          <section className="modal-panel task-create-panel" role="dialog" aria-modal="true" aria-labelledby="create-task-title">
            <header>
              <div><span>{t("app.new_goal")}</span><h2 id="create-task-title">{t("app.create_task")}</h2></div>
              <button className="close" onClick={() => setTaskOpen(false)} aria-label={t("app.close_create_task")}>{t("app.message")}</button>
            </header>
            <form className="task-create-form" onSubmit={submitTask}>
              <div className="task-create-fields">
                <label>{tr("app.project_3", { value: <select name="project_id">{projects.map((project) => (
                  <option value={project.id} key={project.id}>{project.key} · {project.name}</option>
                ))}</select> })}</label>
                <label>{tr("app.title", { value: <input name="title" required autoFocus /> })}</label>
              </div>
              <fieldset className="prompt-source">
                <legend>{t("app.megaprompt_source")}</legend>
                <label className={promptMode === 'text' ? 'selected' : ''}>
                  <input aria-label={t("app.write_text")} type="radio" name="prompt_mode" value="text" checked={promptMode === 'text'} onChange={() => setPromptMode('text')} />
                  <span><b>{t("app.write_text")}</b><small>{t("app.compose_the_goal_here")}</small></span>
                </label>
                <label className={promptMode === 'file' ? 'selected' : ''}>
                  <input aria-label={t("app.upload_markdown")} type="radio" name="prompt_mode" value="file" checked={promptMode === 'file'} onChange={() => setPromptMode('file')} />
                  <span><b>{t("app.upload_markdown")}</b><small>{t("app.use_an_existing_md_file")}</small></span>
                </label>
              </fieldset>
              <div className="prompt-input">
                {promptMode === 'text' ? (
                  <label>{tr("app.megaprompt", { value: <textarea name="goal" rows={12} required placeholder={t("app.describe_the_outcome_constraints_and_evidence_carlo_should")} /> })}</label>
                ) : (
                  <label>{tr("app.markdown_file", { value: <input name="prompt_file" type="file" accept=".md,text/markdown" /> })}</label>
                )}
              </div>
              <footer>
                <button type="button" onClick={() => setTaskOpen(false)}>{t("app.cancel")}</button>
                <button className="primary" type="submit">{t("app.create_task")}</button>
              </footer>
            </form>
          </section>
        </div>
      )}
    </section>
  )
}

function TaskDetail({ task, loadValidationLog, close, startPlanning, replan, replanTechnical, rework, reworkChat, retry, stop, hold, resume, deleteTask, onOpenParent, approve, answerPlanning, width, resize }: {
  task: Task
  loadValidationLog: (id: number) => Promise<{ content: string; tail_bytes: number }>
  close: () => void
  startPlanning: () => void
  replan: () => void
  replanTechnical: () => void
  rework: () => void
  reworkChat: () => void
  retry: () => void
  stop: () => void
  hold: () => void
  resume: () => void
  deleteTask: () => void
  onOpenParent: () => void
  approve: () => void
  answerPlanning: (answer: string) => void
  width: number
  resize: (width: number) => void
}) {
  const validations = task.plan?.metadata.validation_commands || []
  const phases = task.plan?.metadata.implementation_phases || []
  const structuredPlan = Boolean(
    task.plan?.metadata.title
    && task.plan.metadata.description
    && task.plan.metadata.implementation_tasks?.length,
  )
  const [resizing, setResizing] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  useEffect(() => setConfirmDelete(false), [task.id])
  const [clock, setClock] = useState(Date.now())
  const technicalStart = (task.events || []).find((event) => event.type === 'planning.technical.started')
  const technicalFinished = (task.events || []).some((event) =>
    technicalStart && event.sequence > technicalStart.sequence
    && ['planning.technical.completed', 'planning.technical.failed', 'planning.technical.question'].includes(event.type))
  const technicalActive = Boolean(task.parent_task_id && task.status === 'IN_PROGRESS' && technicalStart && !technicalFinished)
  useEffect(() => {
    if (!technicalActive) return
    const interval = window.setInterval(() => setClock(Date.now()), 1000)
    return () => window.clearInterval(interval)
  }, [technicalActive, task.id, technicalStart?.sequence])
  const technicalActivity = (task.events || []).filter((event) =>
    technicalStart && event.sequence > technicalStart.sequence && event.type.startsWith('planning.technical.'))
  const lastPiActivity = technicalActivity[0]
  const planningActivity = (task.events || [])
    .filter((event) => event.type.startsWith('planning.'))
    .slice(0, 8)
    .reverse()
  const legacyResources = Object.keys(task.skill_revisions || {})
    .filter((name) => !(task.used_skills || []).includes(name))
  const loadedPackages = Object.keys(task.loaded_packages || {}).length
    ? Object.keys(task.loaded_packages || {})
    : legacyResources
  const executionStart = task.events?.find(event => event.type === 'execution.started')
  const latestAttempt = task.attempts?.[0]
  const failureSince = Math.max(Date.parse(executionStart?.created_at || '') || 0, Date.parse(latestAttempt?.created_at || '') || 0)
  const failures = (task.events || []).filter(event => event.sequence > (executionStart?.sequence || 0)
    && Date.parse(event.created_at) >= failureSince
    && (event.type.endsWith('failed') || event.type.endsWith('budget_exceeded')
      || event.type === 'execution.blocked' || event.type === 'execution.retry_limit_reached'))
  const lastFailure = failures.find(event => eventFailureReason(event)) || failures[0]
  const failedValidations = (task.validations || []).filter(validation => validation.exit_code !== null
    && validation.exit_code !== 0 && Date.parse(validation.created_at) >= failureSince)
  return (
    <aside className="task-detail" aria-label={t("app.details", { id: task.id })} style={{ width }}>
      <div
        className="task-detail-resizer"
        role="separator"
        aria-label={t("app.resize_task_details")}
        aria-orientation="vertical"
        aria-valuemin={360}
        aria-valuemax={Math.max(360, window.innerWidth - 320)}
        aria-valuenow={width}
        tabIndex={0}
        style={{ left: window.innerWidth - width - 5 }}
        onPointerDown={(event) => {
          setResizing(true)
          event.currentTarget.setPointerCapture?.(event.pointerId)
        }}
        onPointerMove={(event) => resizing && resize(clampDetailWidth(window.innerWidth - event.clientX))}
        onPointerUp={() => setResizing(false)}
        onPointerCancel={() => setResizing(false)}
        onKeyDown={(event) => {
          if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') event.preventDefault()
          if (event.key === 'ArrowLeft') resize(clampDetailWidth(width + 32))
          else if (event.key === 'ArrowRight') resize(clampDetailWidth(width - 32))
        }}
      />
      <div className="task-detail-top">
        <header>
          <div>
            <span className="task-id">{task.id}</span>
            <h2>{task.title}</h2>
            {task.parent_task_id && task.parent_title && <button className="task-parent-link" onClick={onOpenParent}>{tr("app.part_of", { parent_title: task.parent_title, parent_task_id: task.parent_task_id })}</button>}
          </div>
          <button className="close" onClick={close} aria-label={t("app.close_task_detail")}>{t("app.message")}</button>
        </header>
        <p className="detail-stage">{stateLabel(task.status)} · {stateLabel(task.stage)}</p>
        <details className="task-action-menu"><summary>{t("app.actions")}</summary><nav className="task-actions" aria-label={t("app.task_actions")}>
          {task.stage === 'created' && <button onClick={startPlanning}>{t("app.build_brief_plan")}</button>}
          {task.stage === 'awaiting_approval' && task.plan && <button onClick={approve}>{task.plan.metadata.replan ? t("app.approve_replan_replace_subtasks") : t("app.approve_plan_ready")}</button>}
          {task.replan_allowed && <button onClick={replan}>{t("app.replan_subtasks")}</button>}
          {task.technical_replan_allowed &&
            <button onClick={replanTechnical} title={t("app.stop_this_attempt_archive_unverified_changes_and_replan")}>{t("app.replan_technical_plan")}</button>}
          {task.status === 'IN_PROGRESS' && task.stage === 'blocked' && Boolean(task.plan?.metadata.amendment) && <button onClick={approve}>{t("app.approve_amendment")}</button>}
          {task.status === 'IN_PROGRESS' && task.stage !== 'blocked' && <button className="danger" onClick={stop}>{t("app.stop_ready")}</button>}
          {task.status === 'IN_PROGRESS' && task.stage !== 'blocked' && !task.parent_task_id && <button onClick={hold}>{t("app.put_in_not_ready")}</button>}
          {task.status === 'FAILED' && !task.parent_task_id && <button onClick={hold}>{t("app.put_in_not_ready")}</button>}
          {task.status === 'READY' && (Boolean(task.subtask_count) || Boolean(task.parent_task_id && task.approved_plan_revision)) && <button onClick={resume}>{t("app.resume_execution")}</button>}
          {(task.status === 'FAILED' || (task.status === 'IN_PROGRESS' && task.stage === 'blocked')) && task.parent_task_id && task.approved_plan_revision
            ? <button onClick={retry}>{t("app.retry_subtask")}</button>
            : task.status === 'FAILED' && <button onClick={rework}>{t("app.rework_from_original_request")}</button>}
          {(task.status === 'FAILED' || (task.status === 'IN_PROGRESS' && task.stage === 'blocked')) && <button onClick={reworkChat}>{t("app.discuti_e_correggi")}</button>}
          {task.delete_allowed && (confirmDelete
            ? <div className="task-delete-confirm"><p>{t("app.eliminare_questo_task_padre_e_tutti_i_suoi")}</p><button onClick={() => setConfirmDelete(false)}>{t("app.cancel")}</button><button className="danger" onClick={deleteTask}>{t("app.confirm_delete")}</button></div>
            : <button className="danger" onClick={() => setConfirmDelete(true)}>{t("app.delete_parent_task")}</button>)}
        </nav></details>
      </div>
      <TaskAgent task={task} />
      {task.plan && structuredPlan ? <StructuredPlan plan={task.plan} /> : <>
        <section><h3>{t("app.plan")}</h3>{task.plan ? <TaskMarkdown>{task.plan.plan_markdown}</TaskMarkdown> : <p>{t("app.no_plan_yet")}</p>}</section>
      </>}
      {!structuredPlan && !!phases.length && <section><h3>{t("app.implementation_phases")}</h3><ol className="implementation-phases">
        {phases.map((phase, index) => <li key={`${index}-${phase}`}><span>{index + 1}</span><p>{phase}</p></li>)}
      </ol></section>}
      {!structuredPlan && <section><h3>{t("app.brief")}</h3>{task.plan ? <TaskMarkdown>{task.plan.brief_markdown}</TaskMarkdown> : <p>{t("app.planning_has_not_produced_a_brief_yet")}</p>}</section>}
      {(task.status === 'FAILED' || task.stage === 'blocked') && (lastFailure || failedValidations.length > 0) && <section className="task-failure" aria-label={t("app.last_failure")}>
        <h3>{t("app.last_failure")}</h3>
        {failedValidations.map(validation => <ValidationEvidence key={validation.id || validation.created_at}
          validation={validation} attempt={validation.attempt ?? latestAttempt?.number} failed loadLog={loadValidationLog} />)}
        {lastFailure && <article className="evidence-row">
          <b>{failedValidations.length ? t("app.why_execution_stopped") : t("app.execution_stopped")}</b>
          <pre>{eventFailureReason(lastFailure) || String(lastFailure.payload.outcome || lastFailure.type.replaceAll('.', ' '))}</pre>
        </article>}
      </section>}
      {task.stage === 'planning' && !task.planning_question && <section className="planning-live" aria-live="polite">
        <h3>{t("app.pi_is_planning")}</h3>
        <div className="thinking">{tr("app.repository_aware_planning_is_active", { value: <i aria-hidden="true" /> })}</div>
        {planningActivity.map((event) => <p className="timeline-row" key={event.sequence}>
          <time>{new Date(event.created_at).toLocaleTimeString(getLocale())}</time>
          {planningEventLabel(event)}
        </p>)}
      </section>}
      {technicalActive && technicalStart && <section className="planning-live" aria-live="polite">
        <h3>{t("app.pi_is_preparing_technical_plan")}</h3>
        <div className="thinking">{tr("app.elapsed", { value: <i aria-hidden="true" />, value2: formatElapsed(clock - Date.parse(technicalStart.created_at)), value3: lastPiActivity
          ? t("app.last_pi_activity_ago", { value: formatElapsed(clock - Date.parse(lastPiActivity.created_at)) })
          : t("app.no_pi_activity_reported_yet") })}</div>
        {technicalActivity.slice(0, 8).reverse().map((event) => <p className="timeline-row" key={event.sequence}>
          <time>{new Date(event.created_at).toLocaleTimeString(getLocale())}</time>
          {planningEventLabel(event)}
        </p>)}
      </section>}
      <TaskGoal task={task} />
      <ModelCosts task={task} />
      {!!task.events?.length && <section className="task-activity"><h3>{t("app.activity")}</h3>{task.events.slice(0, 12).map((event) => {
        const summary = eventFailureReason(event) || (event.type === 'validation.completed'
          ? t("app.exit_code", { value: event.payload.exit_code ?? 'unknown', value1: event.payload.command || '' })
          : event.type === 'pi.step' && typeof event.payload.summary === 'string' ? event.payload.summary : '')
        return <p className="timeline-row" key={event.sequence}><time dateTime={event.created_at}>{new Date(event.created_at).toLocaleString(getLocale())}</time><span className="event-type">{event.type.replaceAll('.', ' ')}</span>{summary && <em className="event-summary">{summary}</em>}</p>
      })}</section>}
      {task.planning_question && <section className="planner-question">
        <h3>{t("app.planner_question")}</h3>
        <p>{task.planning_question.text}</p>
        <form onSubmit={(event) => {
          event.preventDefault()
          answerPlanning(String(new FormData(event.currentTarget).get('answer')))
        }}>
          <label>{tr("app.planner_answer", { value: <textarea name="answer" rows={4} required /> })}</label>
          <button type="submit">{t("app.answer_planner")}</button>
        </form>
      </section>}
      {task.prompt_path && <section><h3>{t("app.megaprompt_file")}</h3><code>{task.prompt_path}</code></section>}
      <div className="skill-ledger">
        <SkillChips label={t("app.skills_used")} skills={task.used_skills || []} empty={t("app.none_recorded")} revisions={task.skill_revisions} />
        {!!loadedPackages.length && <SkillChips label={t("app.pi_packages_loaded")} skills={loadedPackages} empty="" revisions={task.loaded_packages || task.skill_revisions} />}
      </div>
      <section>
        <h3>{t("app.validation")}</h3>
        {task.validations?.length ? task.validations.map((validation) => (
          <ValidationEvidence key={validation.id || `${validation.command}-${validation.created_at}`}
            validation={validation} attempt={validation.attempt ?? undefined} loadLog={loadValidationLog} />
        )) : validations.length ? validations.map((command) => (
          <code key={command}>{command}</code>
        )) : <p>{t("app.no_checks_declared_yet")}</p>}
      </section>
      {!!task.attempts?.length && <section><h3>{t("app.attempts")}</h3>{task.attempts.map((attempt) => (
        <p className="timeline-row attempt-row" key={attempt.number}><time dateTime={attempt.created_at}>{new Date(attempt.created_at).toLocaleString(getLocale())}</time> · <b>#{attempt.number}</b> {attempt.outcome || t("app.running_2")}</p>
      ))}</section>}
      {!!task.escalations?.length && <section><h3>{t("app.escalations")}</h3>{task.escalations.map((item) => (
        <article className="evidence-row" key={item.created_at}><time className="evidence-date" dateTime={item.created_at}>{new Date(item.created_at).toLocaleString(getLocale())}</time><b>{item.reason}</b><p>{item.diagnosis || item.status}</p></article>
      ))}</section>}
      <section className="git-evidence">
        <h3>{t("app.git_evidence")}</h3>
        <dl>
          <dt>{t("app.branch")}</dt><dd>{task.branch_name || t("app.not_prepared")}</dd>
          <dt>{t("app.worktree")}</dt><dd>{task.worktree_path || t("app.not_prepared")}</dd>
          <dt>{t("app.checkpoint")}</dt><dd>{task.checkpoint_sha || t("app.none")}</dd>
          {task.start_checkpoint_sha && <><dt>{t("app.start_commit")}</dt><dd>{task.start_checkpoint_sha}</dd></>}
        </dl>
      </section>
      {!!task.scope_warnings?.length && <section aria-label={t("app.scope_warnings")}>
        <h3>{t("app.scope_warnings")}</h3>
        {task.scope_warnings.map(event => <article className="evidence-row" key={event.sequence}>
          <b>{String(event.payload.child_id || task.id)}
            {event.payload.attempt != null ? t("app.attempt", { attempt: event.payload.attempt }) : ''}
            {event.payload.revision != null ? t("app.revision", { revision: event.payload.revision }) : ''}
          </b>
          <p>{String(event.payload.summary || t("app.technical_scope_changed"))}</p>
          {typeof event.payload.reason === 'string' && <p>{event.payload.reason}</p>}
          {Array.isArray(event.payload.paths) && <p>{event.payload.paths.join(', ')}</p>}
          {Array.isArray(event.payload.changed_fields) && <p>{tr("app.changed", { value: event.payload.changed_fields.join(', ') })}</p>}
        </article>)}
      </section>}
    </aside>
  )
}

function ValidationEvidence({ validation, attempt, failed, loadLog }: {
  validation: NonNullable<Task['validations']>[number]
  attempt?: number
  failed?: boolean
  loadLog: (id: number) => Promise<{ content: string; tail_bytes: number }>
}) {
  const [log, setLog] = useState<string>()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const load = async () => {
    if (validation.id == null || loading) return
    setLoading(true)
    setError('')
    try {
      const result = await loadLog(validation.id)
      setLog(result.content || t("app.no_output_recorded_yet"))
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("app.unable_to_load_validation_log"))
    } finally {
      setLoading(false)
    }
  }
  return <article className="evidence-row validation-evidence">
    <time className="evidence-date" dateTime={validation.created_at}>{new Date(validation.created_at).toLocaleString(getLocale())}</time>
    <b>{tr("app.exit_code_2", { value: failed ? t("app.failed_check") : validation.classification.replaceAll('_', ' '), value2: attempt != null ? t("app.attempt_2", { attempt: attempt }) : '', value3: validation.exit_code ?? t("app.running_2") })}</b>
    <code>{validation.command}</code>
    <pre>{validation.summary || t("app.no_output_was_recorded_for_this_command")}</pre>
    {validation.id != null && <details className="validation-log" onToggle={event => {
      if (event.currentTarget.open && log === undefined && !error) void load()
    }}>
      <summary>{t("app.view_log_last_64_kb")}</summary>
      {loading && <p role="status">{t("app.loading_log")}</p>}
      {error && <p role="alert">{error} <button onClick={() => void load()}>{t("app.retry_loading_log")}</button></p>}
      {log !== undefined && <pre>{log}</pre>}
    </details>}
  </article>
}

function eventFailureReason(event: Event): string {
  const reason = [event.payload.error, event.payload.reason].find(value => typeof value === 'string' && value.trim())
  if (typeof reason !== 'string') return ''
  return reason.length > 2000 ? `${reason.slice(0, 2000)}…` : reason
}

function TaskAgent({ task }: { task: Task }) {
  const agent = task.agent_execution
  const changes = (task.agent_history || []).filter((item, index, history) => {
    const previous = history[index - 1]
    return !previous || previous.task_id !== item.task_id || previous.profile_id !== item.profile_id || previous.profile !== item.profile || previous.provider !== item.provider || previous.model !== item.model || previous.configuration_id !== item.configuration_id
  })
  return <section aria-label={t("app.coding_agent")}>
    <h3>{t("app.coding_agent")}</h3>
    {agent ? <>
      {agent.task_id !== task.id && <p>{tr("app.subtask", { task_id: agent.task_id })}</p>}
      <strong>{profileLabel(agent.profile)}</strong>
      <p>{agent.provider} · {agent.model}</p>
      <small>{agent.configuration_id ? t("app.configuration", { configuration_id: agent.configuration_id }) : t("app.legacy_execution_configuration_not_recorded")}</small>
      <small>{task.status === 'IN_PROGRESS' && ['planning', 'implementing', 'escalating'].includes(task.stage) ? t("app.current_model_execution") : t("app.most_recent_model_execution")}</small>
    </> : <p>{t("app.no_model_execution_recorded_yet")}</p>}
    {changes.length > 1 && <details>
      <summary>{t("app.agent_changes")}</summary>
      <ol>{changes.map((item, index) => <li key={index}>
        {item.recorded_at && <time dateTime={item.recorded_at}>{new Date(item.recorded_at).toLocaleString(getLocale())} · </time>}
        {item.task_id !== task.id && t("app.subtask_2", { task_id: item.task_id })}{profileLabel(item.profile)} · {item.provider} · {item.model}
        {item.configuration_id && <small>{tr("app.configuration_2", { configuration_id: item.configuration_id, value: index > 0 && changes[index - 1].configuration_id !== item.configuration_id ? t("app.configuration_changed") : '' })}</small>}
      </li>)}</ol>
    </details>}
  </section>
}

function ModelCosts({ task }: { task: Task }) {
  const cost = task.model_cost
  const outcomes = task.agent_metrics?.by_profile || []
  if (!cost && !outcomes.length) return null
  const usageGroups = cost?.by_model || []
  const sameModel = (left: { profile: string; model_provider: string | null; model: string | null }, right: { profile: string; model_provider: string | null; model: string | null }) =>
    left.profile === right.profile && left.model_provider === right.model_provider && left.model === right.model
  const groups = [
    ...usageGroups.map(usage => ({ ...usage, usage, outcome: outcomes.find(outcome => sameModel(usage, outcome)) })),
    ...outcomes.filter(outcome => !usageGroups.some(usage => sameModel(usage, outcome)))
      .map(outcome => ({ ...outcome, usage: undefined, outcome })),
  ]
  const dollars = (value: string | null) => {
    if (value == null) return t("app.unknown")
    const amount = Number(value)
    if (amount > 0 && amount < 0.000001) return '< $0.000001'
    return formatNumber(amount, { style: 'currency', currency: 'USD', minimumFractionDigits: 4, maximumFractionDigits: 6 })
  }
  return <section className="model-results" aria-label={t("app.model_costs")}>
    <h3>{t("app.agent_results_costs_usd")}</h3>
    {!cost?.calls ? <p>{t("app.no_model_calls_recorded_yet")}</p> : <>
      <p role="status" aria-label={t("app.model_cost_total")}>{tr("app.calls", { value: <b>{cost.subscription_calls === cost.calls ? t("app.included_in_subscription") : dollars(cost.cost_usd)}</b>, value2: cost.unpriced_calls > 0 && cost.priced_calls > 0 ? t("app.known_subtotal") : '', calls: cost.calls })}</p>
      {!!cost.subscription_calls && <p>{p('cost.subscription_calls', cost.subscription_calls)}</p>}
      {cost.unpriced_calls > 0 && <p>{p('cost.unknown_calls', cost.unpriced_calls)}</p>}
      {!!cost.recovered_calls && <p>{p('cost.recovered_calls', cost.recovered_calls)}</p>}
      <p>{tr("app.input_tokens_output_tokens_cached_reads", { value: (cost.input_tokens + cost.cache_read_tokens + cost.cache_write_tokens).toLocaleString(getLocale()), value2: cost.output_tokens.toLocaleString(getLocale()), value3: cost.cache_read_tokens.toLocaleString(getLocale()) })}</p>
    </>}
    {!!cost?.by_task?.length && <section className="task-cost-breakdown" aria-label={t('cost.by_task')}>
      <h4>{t('cost.by_task')}</h4>
      <p>{t('cost.parent_total_explained')}</p>
      <div className="task-cost-scroll"><table>
        <thead><tr><th scope="col">{t('cost.task')}</th><th scope="col">{t('cost.calls')}</th><th scope="col">{t('cost.api_cost')}</th></tr></thead>
        <tbody>{cost.by_task.map(item => <tr key={item.task_id}>
          <th scope="row"><code>{item.task_id}</code> · {item.title}
            {item.is_parent && <small>{t('cost.parent_own_work')}</small>}
            {item.superseded && <small>{t('cost.superseded_task')}</small>}
          </th>
          <td>{formatNumber(item.calls)}</td>
          <td>{item.calls === 0 ? t('cost.not_recorded')
            : item.subscription_calls === item.calls ? t('app.included_in_subscription')
            : <>{dollars(item.cost_usd)}{item.priced_calls > 0 && item.unpriced_calls > 0 ? t('app.unknown_2') : ''}</>}
            {item.subscription_calls > 0 && item.subscription_calls < item.calls && <small>{p('cost.subscription_count', item.subscription_calls)}</small>}
          </td>
        </tr>)}</tbody>
      </table></div>
    </section>}
    {groups.map(({ profile, model_provider, model, usage, outcome }) => {
      const label = `${profileLabel(profile)} · ${model_provider || t("app.unknown_provider")} · ${model || t("app.unknown_model")}`
      return <article className="model-result" aria-label={label} key={JSON.stringify([profile, model_provider, model])}>
        <header><h4>{label}</h4><div className="model-result-cost">
          <b>{usage && usage.subscription_calls === usage.calls ? t("app.included_in_subscription") : dollars(usage?.cost_usd ?? null)}</b>{usage && usage.priced_calls > 0 && usage.priced_calls + (usage.subscription_calls || 0) < usage.calls ? t("app.unknown_2") : ''}
          {!!usage?.cost_sources?.length && <small>{usage.cost_sources.map(source => ({ provider: t("app.provider_charge"), catalog: t("app.catalog_estimate"), legacy: t("app.legacy_estimate"), unknown: t("app.unknown_cost"), subscription: t("app.subscription_allowance") })[source] || source).join(' · ')}</small>}
        </div></header>
        {outcome ? <>
          <p>{tr("app.executions_retries_completed_failed", { value: formatElapsed(outcome.duration_seconds * 1000), jobs: outcome.jobs, retries: outcome.retries, completed: outcome.completed, failed: outcome.failed })}</p>
          <p className="model-result-checks">{outcome.verified || outcome.validation_failed
            ? t("app.validation_passed_validation_failed", { verified: outcome.verified, validation_failed: outcome.validation_failed })
            : t("app.no_validation_outcome_linked_to_these_executions")}</p>
        </> : <p>{t("app.no_execution_outcomes_recorded")}</p>}
        {usage && <dl>
          <div><dt>{t("app.model_calls")}</dt><dd>{usage.calls.toLocaleString(getLocale())}</dd></div>
          <div><dt>{t("app.input_tokens")}</dt><dd>{usage.input_tokens == null ? '—' : (usage.input_tokens + (usage.cache_read_tokens || 0) + (usage.cache_write_tokens || 0)).toLocaleString(getLocale())}</dd></div>
          <div><dt>{t("app.output_tokens")}</dt><dd>{usage.output_tokens?.toLocaleString(getLocale()) ?? '—'}</dd></div>
          <div><dt>{t("app.reused_input_tokens")}</dt><dd>{usage.cache_read_tokens?.toLocaleString(getLocale()) ?? '—'}</dd></div>
        </dl>}
        {usage?.input_tokens == null && <small>{t("app.token_usage_not_recorded")}</small>}
      </article>
    })}
    <p className="model-results-help">{t("app.a_completed_execution_means_the_agent_finished_validation")}</p>
    {!!task.subtask_count && <p>{t("app.includes_this_task_and_its_subtasks")}</p>}
    {cost && <details className="cost-recording"><summary>{t("app.cost_coverage_pricing")}</summary>
      <p>{tr("app.new_recorded_calls_only_costs_use_provider_reported", { value: cost.started_at ? t("app.since", { value: new Date(cost.started_at).toLocaleString(getLocale()) }) : '' })}</p>
    </details>}
  </section>
}

function TaskGoal({ task }: { task: Task }) {
  if (task.goal.length <= COLLAPSED_GOAL_LENGTH) {
    return <section><h3>{t("app.goal")}</h3><TaskMarkdown>{task.goal}</TaskMarkdown></section>
  }
  const label = task.prompt_path ? t("app.markdown_megaprompt") : t("app.long_request")
  return <section>
    <h3>{t("app.goal")}</h3>
    <details className="original-request">
      <summary>{tr("app.characters", { label: label, count: task.goal.length.toLocaleString(getLocale()) })}</summary>
      <TaskMarkdown>{task.goal}</TaskMarkdown>
    </details>
  </section>
}

function StructuredPlan({ plan }: { plan: Plan }) {
  const metadata = plan.metadata
  const slices = metadata.technical_packages || []
  const tasks = slices.length ? slices : metadata.implementation_tasks || []
  const planner = metadata.planner_profile
  return <>
    <section className="plan-summary">
      <h3>{t("app.plan")}</h3>
      <h4>{metadata.title}</h4>
      <p>{metadata.description}</p>
      {!!metadata.key_points?.length && <ul className="plan-key-points">
        {metadata.key_points.map((point) => <li key={point}>{point}</li>)}
      </ul>}
      {metadata.amendment && <aside
        className={`plan-amendment${plan.approved_at ? ' approved' : ''}`}
        role={plan.approved_at ? undefined : 'alert'}
      >
        <b>{plan.approved_at ? t("app.approved_plan_amendment") : t("app.plan_amendment_needs_approval")}</b>
        <strong>{metadata.amendment.summary}</strong>
        <p>{metadata.amendment.reason}</p>
      </aside>}
      {planner && <details className="planning-runtime">
        <summary>{t("app.planning_runtime")}</summary>
        <dl>
          <dt>{t("app.profile")}</dt><dd>{planner.name}</dd>
          <dt>{t("app.provider")}</dt><dd>{planner.provider}</dd>
          <dt>{t("app.model")}</dt><dd>{planner.model || t("app.default")}</dd>
          <dt>{t("app.effort")}</dt><dd>{planner.effort || t("app.default")}</dd>
          <dt>{t("app.tools")}</dt><dd>{planner.tools.join(', ') || t("app.none")}</dd>
        </dl>
      </details>}
    </section>
    <section className="plan-task-list">
      <h3>{slices.length ? t("app.technical_slices") : tasks.some((item) => 'files' in item) ? t("app.implementation_tasks") : t("app.feature_tasks")}</h3>
      {tasks.map((item, index) => <details className="plan-task" key={item.id || `${index}-${item.title}`}>
        <summary><span>{index + 1}</span><strong>{item.title}</strong>{slices.length > 0 && index === metadata.technical_package_index && <small>{t("app.current")}</small>}</summary>
        <div className="plan-task-body">
          <h4>{t("app.objective")}</h4>
          <TaskMarkdown>{item.objective}</TaskMarkdown>
          {'files' in item && !!item.files.length && <>
            <h4>{t("app.files")}</h4>
            <ul>{item.files.map((file) => <li key={file.path}><code>{file.path}</code> · {file.mode}{file.reason ? t("app.message_4", { reason: file.reason }) : ''}</li>)}</ul>
          </>}
          {!!item.constraints?.length && <>
            <h4>{t("app.constraints")}</h4>
            <ul>{item.constraints.map((point) => <li key={point}>{point}</li>)}</ul>
          </>}
          {!!item.done_when?.length && <>
            <h4>{t("app.done_when")}</h4>
            <ul>{item.done_when.map((point) => <li key={point}>{point}</li>)}</ul>
          </>}
          {'verification' in item && !!item.verification.commands.length && <>
            <h4>{t("app.verification")}</h4>
            <ul>{item.verification.commands.map((command) => <li key={command}><code>{command}</code></li>)}</ul>
            <p>{item.verification.success}</p>
          </>}
        </div>
      </details>)}
    </section>
    <section className="plan-source-material">
      <details><summary>{t("app.repository_brief")}</summary><TaskMarkdown>{plan.brief_markdown}</TaskMarkdown></details>
      <details><summary>{tasks.some((item) => 'files' in item) ? t("app.full_technical_plan") : t("app.full_feature_plan")}</summary><TaskMarkdown>{plan.plan_markdown}</TaskMarkdown></details>
    </section>
  </>
}

function SkillChips({ label, skills, empty, revisions }: { label: string; skills: string[]; empty: string; revisions?: Record<string, string[]> }) {
  return <div><b>{label}</b><span>{skills.length ? skills.map((skill) => <code key={skill}>{skill}{revisions?.[skill]?.map((revision) => <small key={revision}>@{revision.slice(0, 7)}</small>)}</code>) : <i>{empty}</i>}</span></div>
}

function clampDetailWidth(width: number): number {
  return Math.min(Math.max(width, 360), Math.max(360, window.innerWidth - 320))
}

function TaskMarkdown({ children }: { children: string }) {
  return <div className="task-markdown"><Markdown>{children}</Markdown></div>
}

function planningEventLabel(event: Event): string {
  const type = event.type.replace('planning.technical.', 'planning.')
  const tool = String(event.payload.tool || 'Tool')
  const detail = String(event.payload.detail || '')
  if (type === 'planning.exploring') return t("app.exploring_repository")
  if (type === 'planning.tool.started') return t("app.message_5", { tool: tool, value: detail ? ` · ${detail}` : '' })
  if (type === 'planning.tool.completed') return t("app.message_6", { tool: tool, value: event.payload.failed ? 'failed' : 'completed' })
  if (type === 'planning.drafting') return t("app.drafting_brief_and_plan")
  if (type === 'planning.responding') return t("app.model_responding")
  if (type === 'planning.package_retry') return t("app.revising_technical_plan")
  return event.type.replaceAll('.', ' ')
}

function formatElapsed(milliseconds: number): string {
  const seconds = Math.max(0, Math.floor(milliseconds / 1000))
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${seconds % 60}s`
}

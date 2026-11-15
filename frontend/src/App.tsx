import { Component, FormEvent, ReactNode, useCallback, useEffect, useMemo, useState } from 'react'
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
import { ProjectView } from './ProjectView'
import './styles.css'

const columns: { status: TaskStatus; label: string; code: string }[] = [
  { status: 'NOT_READY', label: 'Not Ready', code: 'PLAN' },
  { status: 'READY', label: 'Ready', code: 'QUEUE' },
  { status: 'IN_PROGRESS', label: 'In Progress', code: 'RUN' },
  { status: 'TEST', label: 'Test', code: 'VERIFY' },
  { status: 'DONE', label: 'Done', code: 'CLEAR' },
  { status: 'FAILED', label: 'Failed', code: 'HALT' },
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
      return <div className="error-banner" role="alert">
        Questa schermata si è bloccata per un errore imprevisto: {this.state.error.message}
      </div>
    }
    return this.props.children
  }
}

function readText(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result))
    reader.onerror = () => reject(new Error('Could not read Markdown file'))
    reader.readAsText(file)
  })
}

export function App({ api = httpApi }: { api?: Api }) {
  const [user, setUser] = useState<User | null>()
  const [projects, setProjects] = useState<Project[]>([])
  const [tasks, setTasks] = useState<Task[]>([])
  const [discoveries, setDiscoveries] = useState<Discovery[]>([])
  const [selected, setSelected] = useState<Task | null>(null)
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
      setError(cause instanceof Error ? cause.message : 'Could not load CARLO state')
    }
  }, [api])

  useEffect(() => {
    let active = true
    void api.me().then((nextUser) => {
      if (active) setUser(nextUser)
    }).catch((cause) => {
      if (!active) return
      if (cause instanceof AuthenticationRequired) setUser(null)
      else setError(cause instanceof Error ? cause.message : 'Could not verify session')
    })
    return () => { active = false }
  }, [api])

  useEffect(() => {
    if (!user) return
    let taskRefreshTimer: number | undefined
    let discoveryRefreshTimer: number | undefined
    let refreshSelected = false
    void refresh()
    const closeEvents = api.events(
      (event) => {
        setLastEvent(event)
        if (event.task_id) {
          refreshSelected ||= event.task_id === selected?.id || event.payload?.parent_task_id === selected?.id
          if (taskRefreshTimer) window.clearTimeout(taskRefreshTimer)
          taskRefreshTimer = window.setTimeout(() => {
            void api.listTasks().then(setTasks)
            if (refreshSelected && selected) {
              refreshSelected = false
              void api.getTask(selected.id).then(setSelected)
            }
          }, 150)
        }
        if (event.discovery_id && event.type.startsWith('discovery.turn.')) {
          if (discoveryRefreshTimer) window.clearTimeout(discoveryRefreshTimer)
          discoveryRefreshTimer = window.setTimeout(() => {
            void api.listDiscoveries().then(setDiscoveries)
          }, 150)
        }
      },
      setConnected,
      () => setUser(null),
    )
    return () => {
      if (taskRefreshTimer) window.clearTimeout(taskRefreshTimer)
      if (discoveryRefreshTimer) window.clearTimeout(discoveryRefreshTimer)
      closeEvents()
    }
  }, [api, refresh, selected?.id, user])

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
      setError(cause instanceof Error ? cause.message : 'Could not reorder tasks')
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
      setError(cause instanceof Error ? cause.message : 'Action failed')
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
      setError(cause instanceof Error ? cause.message : 'Could not open task')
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
      setError(cause instanceof Error ? cause.message : 'Could not open the rework chat')
    }
  }

  if (user === undefined) {
    return <main className="auth-shell"><p>Starting CARLO…</p></main>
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
    <div className="shell">
      <header className="masthead">
        <div className="wordmark"><span>CARLO</span><sup>v3</sup></div>
        <p>Slow but relentless.</p>
        <div className="runtime-state">
          <span className={active ? 'pulse active' : 'pulse'} aria-hidden="true" />
          <span>{active ? `${active.id} running` : 'Executor idle'}</span>
          <button
            className={workingDiscovery ? 'discovery-indicator active' : 'discovery-indicator'}
            onClick={() => setView('discoveries')}
            title={workingDiscovery ? `Pi sta lavorando: ${workingDiscovery.title}` : 'Nessuna Discovery attiva'}
          >
            <span className={workingDiscovery ? 'pulse active' : 'pulse'} aria-hidden="true" />
            <span>{workingDiscovery ? `Pi sta lavorando · ${workingDiscovery.title}` : 'Discovery idle'}</span>
          </button>
          <span className={connected ? 'connection online' : 'connection'}>
            {connected ? 'Live' : 'Reconnecting'}
          </span>
          <span className="signed-user">{user.username}</span>
          <button className="sign-out" onClick={() => void signOut()}>Sign out</button>
        </div>
      </header>

      <nav className="view-tabs" aria-label="Main views">
        <button className={view === 'board' ? 'active' : ''} onClick={() => { setView('board'); setSelected(null) }}>Board</button>
        <button className={view === 'project' ? 'active' : ''} onClick={() => { setView('project'); setSelected(null) }}>Project</button>
        <button className={view === 'discoveries' ? 'active' : ''} onClick={() => { setView('discoveries'); setSelected(null) }}>Discoveries</button>
        <button className={view === 'actions' ? 'active' : ''} onClick={() => { setView('actions'); setSelected(null) }}>Actions</button>
        <button className={view === 'settings' ? 'active' : ''} onClick={() => { setView('settings'); setSelected(null) }}>Settings</button>
      </nav>
      {view === 'board' && <CreateStrip api={api} projects={projects} refresh={refresh} setError={setError} onTaskCreated={beginPlanning} />}
      {view === 'board' && <nav className="project-filter" aria-label="Projects">
        <button className={selectedProjectId === null ? 'active' : ''} aria-pressed={selectedProjectId === null} onClick={() => setSelectedProjectId(null)}>All</button>
        {hasAggregates && <button className="board-level-toggle" onClick={() => setBoardLevel(boardLevel === 'execution' ? 'goals' : 'execution')}>
          {boardLevel === 'execution' ? 'Execution tasks → Goals' : 'Goals → Execution tasks'}
        </button>}
        {projects.map((project) => <button
          key={project.id}
          className={selectedProjectId === project.id ? 'active' : ''}
          aria-pressed={selectedProjectId === project.id}
          style={{ backgroundColor: PROJECT_COLORS[(project.id - 1) % PROJECT_COLORS.length] }}
          onClick={() => setSelectedProjectId(project.id)}
        >{project.key} · {project.name}</button>)}
      </nav>}
      {error && <div className="error-banner" role="alert"><span>{error}</span><button className="error-banner-close" aria-label="Chiudi" onClick={() => setError('')}>×</button></div>}
      {installUpdate && <div className="update-banner">A CARLO update is ready.<button onClick={installUpdate}>Update now</button></div>}

      <ErrorBoundary key={view}>
      {view === 'board' ? <main className={selected ? 'workspace detail-open' : 'workspace'}>
        <section className="board" aria-label="Task board">
          {columns.map((column) => {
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
                      aria-label={`${task.id} ${task.title}${task.parent_title ? ` ${task.parent_title}` : ''}`}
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
                      <span className="stage">{task.stage.replaceAll('_', ' ')}</span>
                      {task.checkpoint_sha && <code>{task.checkpoint_sha.slice(0, 7)}</code>}
                      {task.parent_title && <span className="task-parent">{task.parent_title}</span>}
                    </button>
                    )
                  })}
                  {!cards.length && <p className="empty">No tasks at this stage.</p>}
                </div>
              </section>
            )
          })}
        </section>

        {selected && (
          <TaskDetail
            task={selected}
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
      </main> : view === 'project' ? <ProjectView api={api} projects={projects} /> : view === 'discoveries' ? <DiscoveriesView api={api} projects={projects} event={lastEvent} setError={setError} openDiscoveryId={openDiscoveryId} onOpenedDiscovery={() => setOpenDiscoveryId(null)} /> : view === 'actions' ? <ActionsView api={api} projects={projects} event={lastEvent} setError={setError} /> : <SettingsView api={api} event={lastEvent} setError={setError} />}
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
      setError(cause instanceof Error ? cause.message : 'Sign in failed')
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="auth-shell">
      <section className="login-panel" aria-labelledby="login-title">
        <div className="wordmark"><span>CARLO</span><sup>v3</sup></div>
        <p>Slow but relentless.</p>
        <h1 id="login-title">Sign in to CARLO</h1>
        <form onSubmit={submit}>
          <label>Username<input name="username" autoComplete="username" required autoFocus /></label>
          <label>Password<input name="password" type="password" autoComplete="current-password" required /></label>
          {error && <div className="login-error" role="alert">{error}</div>}
          <button type="submit" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
        </form>
      </section>
    </main>
  )
}

function CreateStrip({ api, projects, refresh, setError, onTaskCreated }: {
  api: Api
  projects: Project[]
  refresh: () => Promise<void>
  setError: (message: string) => void
  onTaskCreated: (task: Task) => Promise<void>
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
      setError(cause instanceof Error ? cause.message : 'Could not create project')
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
          throw new Error('Choose a Markdown (.md) file')
        }
        if (file.size > 1024 * 1024) throw new Error('Megaprompt must be at most 1 MiB')
        goal = await readText(file)
        promptFilename = file.name
      }
      if (!goal.trim()) throw new Error('Megaprompt cannot be empty')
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
      setError(cause instanceof Error ? cause.message : 'Could not create task')
    }
  }

  return (
    <section className="create-strip" aria-label="Create">
      <button onClick={() => setProjectOpen(!projectOpen)}>+ Project</button>
      <button onClick={() => setTaskOpen(!taskOpen)} disabled={!projects.length}>+ Task</button>
      {projectOpen && (
        <form onSubmit={submitProject}>
          <label>Name<input name="name" required /></label>
          <label>Key<input name="key" required maxLength={12} /></label>
          <label>Repository path<input name="repository_path" required /></label>
          <button type="submit">Create project</button>
        </form>
      )}
      {taskOpen && (
        <div className="modal-backdrop">
          <section className="modal-panel task-create-panel" role="dialog" aria-modal="true" aria-labelledby="create-task-title">
            <header>
              <div><span>NEW GOAL</span><h2 id="create-task-title">Create task</h2></div>
              <button className="close" onClick={() => setTaskOpen(false)} aria-label="Close create task">×</button>
            </header>
            <form className="task-create-form" onSubmit={submitTask}>
              <div className="task-create-fields">
                <label>Project<select name="project_id">{projects.map((project) => (
                  <option value={project.id} key={project.id}>{project.key} · {project.name}</option>
                ))}</select></label>
                <label>Title<input name="title" required autoFocus /></label>
              </div>
              <fieldset className="prompt-source">
                <legend>Megaprompt source</legend>
                <label className={promptMode === 'text' ? 'selected' : ''}>
                  <input aria-label="Write text" type="radio" name="prompt_mode" value="text" checked={promptMode === 'text'} onChange={() => setPromptMode('text')} />
                  <span><b>Write text</b><small>Compose the goal here</small></span>
                </label>
                <label className={promptMode === 'file' ? 'selected' : ''}>
                  <input aria-label="Upload Markdown" type="radio" name="prompt_mode" value="file" checked={promptMode === 'file'} onChange={() => setPromptMode('file')} />
                  <span><b>Upload Markdown</b><small>Use an existing .md file</small></span>
                </label>
              </fieldset>
              <div className="prompt-input">
                {promptMode === 'text' ? (
                  <label>Megaprompt<textarea name="goal" rows={12} required placeholder="Describe the outcome, constraints, and evidence CARLO should use." /></label>
                ) : (
                  <label>Markdown file<input name="prompt_file" type="file" accept=".md,text/markdown" /></label>
                )}
              </div>
              <footer>
                <button type="button" onClick={() => setTaskOpen(false)}>Cancel</button>
                <button className="primary" type="submit">Create task</button>
              </footer>
            </form>
          </section>
        </div>
      )}
    </section>
  )
}

function TaskDetail({ task, close, startPlanning, replan, replanTechnical, rework, reworkChat, retry, stop, hold, resume, deleteTask, onOpenParent, approve, answerPlanning, width, resize }: {
  task: Task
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
  return (
    <aside className="task-detail" aria-label={`${task.id} details`} style={{ width }}>
      <div
        className="task-detail-resizer"
        role="separator"
        aria-label="Resize task details"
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
            {task.parent_task_id && task.parent_title && <button className="task-parent-link" onClick={onOpenParent}>Part of {task.parent_title} · {task.parent_task_id} →</button>}
          </div>
          <button className="close" onClick={close} aria-label="Close task detail">×</button>
        </header>
        <p className="detail-stage">{task.status.replaceAll('_', ' ')} · {task.stage.replaceAll('_', ' ')}</p>
        <details className="task-action-menu"><summary>Actions</summary><nav className="task-actions" aria-label="Task actions">
          {task.stage === 'created' && <button onClick={startPlanning}>Build Brief & Plan</button>}
          {task.stage === 'awaiting_approval' && task.plan && <button onClick={approve}>{task.plan.metadata.replan ? 'Approve replan → Replace subtasks' : 'Approve Plan → Ready'}</button>}
          {task.replan_allowed && <button onClick={replan}>Replan subtasks</button>}
          {task.technical_replan_allowed &&
            <button onClick={replanTechnical} title="Stop this attempt, archive unverified changes, and replan from the last checkpoint">Replan technical plan</button>}
          {task.status === 'IN_PROGRESS' && task.stage === 'blocked' && Boolean(task.plan?.metadata.amendment) && <button onClick={approve}>Approve amendment</button>}
          {task.status === 'IN_PROGRESS' && task.stage !== 'blocked' && <button className="danger" onClick={stop}>Stop → Ready</button>}
          {task.status === 'IN_PROGRESS' && task.stage !== 'blocked' && !task.parent_task_id && <button onClick={hold}>Put in Not Ready</button>}
          {task.status === 'FAILED' && !task.parent_task_id && <button onClick={hold}>Put in Not Ready</button>}
          {task.status === 'READY' && (Boolean(task.subtask_count) || Boolean(task.parent_task_id && task.approved_plan_revision)) && <button onClick={resume}>Resume execution</button>}
          {(task.status === 'FAILED' || (task.status === 'IN_PROGRESS' && task.stage === 'blocked')) && task.parent_task_id && task.approved_plan_revision
            ? <button onClick={retry}>Retry subtask</button>
            : task.status === 'FAILED' && <button onClick={rework}>Rework from original request</button>}
          {(task.status === 'FAILED' || (task.status === 'IN_PROGRESS' && task.stage === 'blocked')) && <button onClick={reworkChat}>Discuti e correggi</button>}
          {task.delete_allowed && (confirmDelete
            ? <div className="task-delete-confirm"><p>Eliminare questo Task padre e tutti i suoi subtasks? Branch e worktree nel repository restano.</p><button onClick={() => setConfirmDelete(false)}>Cancel</button><button className="danger" onClick={deleteTask}>Confirm delete</button></div>
            : <button className="danger" onClick={() => setConfirmDelete(true)}>Delete parent Task</button>)}
        </nav></details>
      </div>
      {task.stage === 'planning' && !task.planning_question && <section className="planning-live" aria-live="polite">
        <h3>Pi is planning</h3>
        <div className="thinking"><i aria-hidden="true" />Repository-aware planning is active</div>
        {planningActivity.map((event) => <p className="timeline-row" key={event.sequence}>
          <time>{new Date(event.created_at).toLocaleTimeString()}</time>
          {planningEventLabel(event)}
        </p>)}
      </section>}
      {technicalActive && technicalStart && <section className="planning-live" aria-live="polite">
        <h3>Pi is preparing technical plan</h3>
        <div className="thinking"><i aria-hidden="true" />{formatElapsed(clock - Date.parse(technicalStart.created_at))} elapsed · {lastPiActivity
          ? `Last Pi activity ${formatElapsed(clock - Date.parse(lastPiActivity.created_at))} ago`
          : 'No Pi activity reported yet'}</div>
        {technicalActivity.slice(0, 8).reverse().map((event) => <p className="timeline-row" key={event.sequence}>
          <time>{new Date(event.created_at).toLocaleTimeString()}</time>
          {planningEventLabel(event)}
        </p>)}
      </section>}
      <TaskAgent task={task} />
      <TaskGoal task={task} />
      <ModelCosts task={task} />
      {task.planning_question && <section className="planner-question">
        <h3>Planner question</h3>
        <p>{task.planning_question.text}</p>
        <form onSubmit={(event) => {
          event.preventDefault()
          answerPlanning(String(new FormData(event.currentTarget).get('answer')))
        }}>
          <label>Planner answer<textarea name="answer" rows={4} required /></label>
          <button type="submit">Answer planner</button>
        </form>
      </section>}
      {task.prompt_path && <section><h3>Megaprompt file</h3><code>{task.prompt_path}</code></section>}
      {task.plan && structuredPlan ? <StructuredPlan plan={task.plan} /> : <>
        <section><h3>Brief</h3>{task.plan ? <TaskMarkdown>{task.plan.brief_markdown}</TaskMarkdown> : <p>Planning has not produced a Brief yet.</p>}</section>
        <section><h3>Plan</h3>{task.plan ? <TaskMarkdown>{task.plan.plan_markdown}</TaskMarkdown> : <p>No Plan yet.</p>}</section>
      </>}
      <div className="skill-ledger">
        <SkillChips label="Skills used" skills={task.used_skills || []} empty="None recorded" revisions={task.skill_revisions} />
        {!!loadedPackages.length && <SkillChips label="Pi packages loaded" skills={loadedPackages} empty="" revisions={task.loaded_packages || task.skill_revisions} />}
      </div>
      {!structuredPlan && !!phases.length && <section><h3>Implementation phases</h3><ol className="implementation-phases">
        {phases.map((phase, index) => <li key={`${index}-${phase}`}><span>{index + 1}</span><p>{phase}</p></li>)}
      </ol></section>}
      <section>
        <h3>Validation</h3>
        {task.validations?.length ? task.validations.map((validation) => (
          <article className="evidence-row" key={`${validation.command}-${validation.created_at}`}>
            <div><code>{validation.command}</code><b>{validation.classification.replaceAll('_', ' ')}</b></div>
            <pre>{validation.summary || `Exited ${validation.exit_code}`}</pre>
          </article>
        )) : validations.length ? validations.map((command) => (
          <code key={command}>{command}</code>
        )) : <p>No checks declared yet.</p>}
      </section>
      {!!task.attempts?.length && <section><h3>Attempts</h3>{task.attempts.map((attempt) => (
        <p className="timeline-row attempt-row" key={attempt.number}><time dateTime={attempt.created_at}>{new Date(attempt.created_at).toLocaleString()}</time> · <b>#{attempt.number}</b> {attempt.outcome || 'running'}</p>
      ))}</section>}
      {!!task.escalations?.length && <section><h3>Escalations</h3>{task.escalations.map((item) => (
        <article className="evidence-row" key={item.created_at}><b>{item.reason}</b><p>{item.diagnosis || item.status}</p></article>
      ))}</section>}
      <section className="git-evidence">
        <h3>Git evidence</h3>
        <dl>
          <dt>Branch</dt><dd>{task.branch_name || 'Not prepared'}</dd>
          <dt>Worktree</dt><dd>{task.worktree_path || 'Not prepared'}</dd>
          <dt>Checkpoint</dt><dd>{task.checkpoint_sha || 'None'}</dd>
          {task.start_checkpoint_sha && <><dt>Start commit</dt><dd>{task.start_checkpoint_sha}</dd></>}
        </dl>
      </section>
      {!!task.scope_warnings?.length && <section aria-label="Scope warnings">
        <h3>Scope warnings</h3>
        {task.scope_warnings.map(event => <article className="evidence-row" key={event.sequence}>
          <b>{String(event.payload.child_id || task.id)}
            {event.payload.attempt != null ? ` · attempt ${event.payload.attempt}` : ''}
            {event.payload.revision != null ? ` · revision ${event.payload.revision}` : ''}
          </b>
          <p>{String(event.payload.summary || 'Technical scope changed')}</p>
          {typeof event.payload.reason === 'string' && <p>{event.payload.reason}</p>}
          {Array.isArray(event.payload.paths) && <p>{event.payload.paths.join(', ')}</p>}
          {Array.isArray(event.payload.changed_fields) && <p>Changed: {event.payload.changed_fields.join(', ')}</p>}
        </article>)}
      </section>}
      {!!task.events?.length && <section><h3>Activity</h3>{task.events.slice(0, 12).map((event) => (
        <p className="timeline-row" key={event.sequence}><time>{new Date(event.created_at).toLocaleTimeString()}</time><span className="event-type">{event.type.replaceAll('.', ' ')}</span>{event.type === 'pi.step' && typeof event.payload?.summary === 'string' && event.payload.summary ? <em className="event-summary">{event.payload.summary}</em> : null}</p>
      ))}</section>}
    </aside>
  )
}

function TaskAgent({ task }: { task: Task }) {
  const agent = task.agent_execution
  const changes = (task.agent_history || []).filter((item, index, history) => {
    const previous = history[index - 1]
    return !previous || previous.task_id !== item.task_id || previous.profile_id !== item.profile_id || previous.profile !== item.profile || previous.provider !== item.provider || previous.model !== item.model
  })
  return <section aria-label="Coding agent">
    <h3>Coding agent</h3>
    {agent ? <>
      {agent.task_id !== task.id && <p>Subtask {agent.task_id}</p>}
      <strong>{agent.profile}</strong>
      <p>{agent.provider} · {agent.model}</p>
      <small>{task.status === 'IN_PROGRESS' && ['planning', 'implementing', 'escalating'].includes(task.stage) ? 'Current model execution' : 'Most recent model execution'}</small>
    </> : <p>No model execution recorded yet.</p>}
    {changes.length > 1 && <details>
      <summary>Agent changes</summary>
      <ol>{changes.map((item, index) => <li key={index}>
        {item.recorded_at && <time dateTime={item.recorded_at}>{new Date(item.recorded_at).toLocaleTimeString()} · </time>}
        {item.task_id !== task.id && `Subtask ${item.task_id} · `}{item.profile} · {item.provider} · {item.model}
      </li>)}</ol>
    </details>}
  </section>
}

function ModelCosts({ task }: { task: Task }) {
  const cost = task.model_cost
  if (!cost) return null
  const dollars = (value: string | null) => {
    if (value == null) return 'Unknown'
    const amount = Number(value)
    if (amount > 0 && amount < 0.000001) return '< $0.000001'
    return `$${amount.toLocaleString('en-US', { minimumFractionDigits: 4, maximumFractionDigits: 6 })}`
  }
  return <section aria-label="Model costs">
    <h3>Estimated API cost · USD</h3>
    {!cost.calls ? <p>No model calls recorded yet.</p> : <>
      <p role="status" aria-label="Model cost total"><b>{dollars(cost.cost_usd)}</b>{cost.unpriced_calls > 0 && cost.priced_calls > 0 ? ' known subtotal' : ''} · {cost.calls} calls</p>
      {cost.unpriced_calls > 0 && <p>{cost.unpriced_calls} {cost.unpriced_calls === 1 ? 'call has' : 'calls have'} unknown cost; missing prices are excluded from the subtotal.</p>}
      {!!cost.recovered_calls && <p>{cost.recovered_calls} {cost.recovered_calls === 1 ? 'call estimated' : 'calls estimated'} from recorded tokens and currently available rates.</p>}
      <p>{(cost.input_tokens + cost.cache_read_tokens + cost.cache_write_tokens).toLocaleString()} input tokens · {cost.output_tokens.toLocaleString()} output tokens · {cost.cache_read_tokens.toLocaleString()} cached reads</p>
      <table><caption>By model and role</caption><thead><tr><th>Role</th><th>Model</th><th>Calls</th><th>Estimate</th></tr></thead><tbody>
        {cost.by_model.map((group) => <tr key={`${group.model_provider}/${group.model}/${group.profile}`}><td>{group.profile}</td><td>{group.model_provider} · {group.model || 'Unknown'}</td><td>{group.calls}</td><td>{dollars(group.cost_usd)}{group.priced_calls > 0 && group.priced_calls < group.calls ? ' + unknown' : ''}</td></tr>)}
      </tbody></table>
    </>}
    {!!task.subtask_count && <p>Includes this task and its subtasks.</p>}
    <small>New recorded calls only{cost.started_at ? `, since ${new Date(cost.started_at).toLocaleString()}` : ''}. Estimates use the captured Pi catalog rates, including cache and context tiers. Local API charges exclude hardware and electricity.</small>
  </section>
}

function TaskGoal({ task }: { task: Task }) {
  if (task.goal.length <= COLLAPSED_GOAL_LENGTH) {
    return <section><h3>Goal</h3><TaskMarkdown>{task.goal}</TaskMarkdown></section>
  }
  const label = task.prompt_path ? 'Markdown megaprompt' : 'Long request'
  return <section>
    <h3>Goal</h3>
    <details className="original-request">
      <summary>{label} · {task.goal.length.toLocaleString()} characters</summary>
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
      <h3>Plan</h3>
      <h4>{metadata.title}</h4>
      <p>{metadata.description}</p>
      {!!metadata.key_points?.length && <ul className="plan-key-points">
        {metadata.key_points.map((point) => <li key={point}>{point}</li>)}
      </ul>}
      {metadata.amendment && <aside
        className={`plan-amendment${plan.approved_at ? ' approved' : ''}`}
        role={plan.approved_at ? undefined : 'alert'}
      >
        <b>{plan.approved_at ? 'Approved plan amendment' : 'Plan amendment needs approval'}</b>
        <strong>{metadata.amendment.summary}</strong>
        <p>{metadata.amendment.reason}</p>
      </aside>}
      {planner && <details className="planning-runtime">
        <summary>Planning runtime</summary>
        <dl>
          <dt>Profile</dt><dd>{planner.name}</dd>
          <dt>Provider</dt><dd>{planner.provider}</dd>
          <dt>Model</dt><dd>{planner.model || 'Default'}</dd>
          <dt>Effort</dt><dd>{planner.effort || 'Default'}</dd>
          <dt>Tools</dt><dd>{planner.tools.join(', ') || 'None'}</dd>
        </dl>
      </details>}
    </section>
    <section className="plan-task-list">
      <h3>{slices.length ? 'Technical slices' : tasks.some((item) => 'files' in item) ? 'Implementation tasks' : 'Feature tasks'}</h3>
      {tasks.map((item, index) => <details className="plan-task" key={item.id || `${index}-${item.title}`}>
        <summary><span>{index + 1}</span><strong>{item.title}</strong>{slices.length > 0 && index === metadata.technical_package_index && <small>Current</small>}</summary>
        <div className="plan-task-body">
          <h4>Objective</h4>
          <TaskMarkdown>{item.objective}</TaskMarkdown>
          {'files' in item && !!item.files.length && <>
            <h4>Files</h4>
            <ul>{item.files.map((file) => <li key={file.path}><code>{file.path}</code> · {file.mode}{file.reason ? ` — ${file.reason}` : ''}</li>)}</ul>
          </>}
          {!!item.constraints?.length && <>
            <h4>Constraints</h4>
            <ul>{item.constraints.map((point) => <li key={point}>{point}</li>)}</ul>
          </>}
          {!!item.done_when?.length && <>
            <h4>Done when</h4>
            <ul>{item.done_when.map((point) => <li key={point}>{point}</li>)}</ul>
          </>}
          {'verification' in item && !!item.verification.commands.length && <>
            <h4>Verification</h4>
            <ul>{item.verification.commands.map((command) => <li key={command}><code>{command}</code></li>)}</ul>
            <p>{item.verification.success}</p>
          </>}
        </div>
      </details>)}
    </section>
    <section className="plan-source-material">
      <details><summary>Repository Brief</summary><TaskMarkdown>{plan.brief_markdown}</TaskMarkdown></details>
      <details><summary>{tasks.some((item) => 'files' in item) ? 'Full technical plan' : 'Full feature plan'}</summary><TaskMarkdown>{plan.plan_markdown}</TaskMarkdown></details>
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
  if (type === 'planning.exploring') return 'Exploring repository'
  if (type === 'planning.tool.started') return `${tool}${detail ? ` · ${detail}` : ''}`
  if (type === 'planning.tool.completed') return `${tool} ${event.payload.failed ? 'failed' : 'completed'}`
  if (type === 'planning.drafting') return 'Drafting Brief and Plan'
  if (type === 'planning.responding') return 'Model responding'
  if (type === 'planning.package_retry') return 'Revising technical plan'
  return event.type.replaceAll('.', ' ')
}

function formatElapsed(milliseconds: number): string {
  const seconds = Math.max(0, Math.floor(milliseconds / 1000))
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${seconds % 60}s`
}

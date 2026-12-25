import { t, tr, p, number as formatNumber, stateLabel, useLocale, getLocale, LanguageSelector } from './i18n'
import { Component, FormEvent, ReactNode, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import Markdown from 'react-markdown'
import { BuildFooter } from './BuildFooter'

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
  type TestReport,
  type User,
} from './api'
import { ActionsView } from './ActionsView'
import { DiscoveriesView } from './DiscoveriesView'
import { SettingsView } from './SettingsView'
import { profileLabel } from './agentProfiles'
import { ProjectView } from './ProjectView'
import { DownloadsView } from './DownloadsView'
import { Board } from './Board'
import './styles.css'

const mainViews = ['board', 'project', 'discoveries'] as const
const otherViews = ['actions', 'downloads', 'settings'] as const
type View = typeof mainViews[number] | typeof otherViews[number]
const icons = {
  board: 'M3 4h18v16H3zM9 4v16m6-16v16',
  project: 'M3 6q0-2 2-2h5l2 3h7q2 0 2 2v9q0 2-2 2H5q-2 0-2-2z',
  discoveries: 'M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0M16 8l-2.5 5.5L8 16l2.5-5.5z',
  more: 'M5 12h.1m6.9 0h.1m6.9 0h.1',
  sliders: 'M3 7h3m5 0h10M3 17h10m5 0h3M6 7a2.5 2.5 0 1 0 5 0 2.5 2.5 0 1 0-5 0M13 17a2.5 2.5 0 1 0 5 0 2.5 2.5 0 1 0-5 0',
}

function Icon({ name }: { name: keyof typeof icons }) {
  return <svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth={name === 'more' ? 4 : 1.9} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d={icons[name]} />
  </svg>
}

const COLLAPSED_GOAL_LENGTH = 800
const DAY_MS = 24 * 60 * 60 * 1000
const BOARD_SETTINGS_KEY = 'carlo.boardSettings'
const DEFAULT_BOARD_SETTINGS = { hideOldDone: true, doneDays: 7 }
const PROJECT_COLORS = ['#dbe9e1', '#f2dfb7', '#d9e4f2', '#eadbea', '#f2d7d1', '#dce5bd']

function readBoardSettings(): typeof DEFAULT_BOARD_SETTINGS {
  try {
    const saved = JSON.parse(window.localStorage.getItem(BOARD_SETTINGS_KEY) ?? 'null')
    if (typeof saved?.hideOldDone === 'boolean' && Number.isSafeInteger(saved.doneDays) && saved.doneDays >= 1) {
      return { hideOldDone: saved.hideOldDone, doneDays: saved.doneDays }
    }
  } catch { /* Board settings are still usable in memory. */ }
  return DEFAULT_BOARD_SETTINGS
}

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
  const [route] = useState(() => new URLSearchParams(window.location.search))
  const linkedTaskId = route.get('task')
  const reportView = route.get('view') === 'test-report'
  const [user, setUser] = useState<User | null>()
  const [projects, setProjects] = useState<Project[]>([])
  const [tasks, setTasks] = useState<Task[]>([])
  const [discoveries, setDiscoveries] = useState<Discovery[]>([])
  const [selected, setSelected] = useState<Task | null>(null)
  const selectedRef = useRef(selected)
  selectedRef.current = selected
  const [connected, setConnected] = useState(false)
  const [error, setError] = useState('')
  const [view, setView] = useState<View>(() => route.get('view') === 'downloads' ? 'downloads' : 'board')
  const [media] = useState(() => window.matchMedia?.('(max-width: 900px)'))
  const [mobile, setMobile] = useState(media?.matches ?? false)
  const more = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const changed = () => setMobile(media.matches)
    media?.addEventListener('change', changed)
    return () => media?.removeEventListener('change', changed)
  }, [media])
  const [openDiscoveryId, setOpenDiscoveryId] = useState<number | null>(null)
  const [boardLevel, setBoardLevel] = useState<'execution' | 'goals'>('execution')
  const [boardSettings, setBoardSettings] = useState(readBoardSettings)
  const [boardTime, setBoardTime] = useState(Date.now)
  const [lastEvent, setLastEvent] = useState<Event | null>(null)
  const [startup, setStartup] = useState<Event | null>(null)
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
    if (reportView) {
      const closeEvents = api.events(
        event => {
          if (linkedTaskId && event.task_id === linkedTaskId && event.type.startsWith('validation.')) {
            void api.getTask(linkedTaskId).then(item => {
              if (active) setSelected(item)
            }).catch(report)
          }
        },
        () => {},
        () => setUser(null),
      )
      return () => {
        active = false
        closeEvents()
      }
    }
    void refresh()
    const loadStartup = () => void api.workerStartup().then(item => {
      if (active && item) setStartup(previous => previous && previous.sequence > item.sequence ? previous : item)
    }).catch(report)
    loadStartup()
    const closeEvents = api.events(
      (event) => {
        setLastEvent(event)
        if (event.type === 'worker.started' || event.type === 'worker.blocked') setStartup(event)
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
      (online) => { if (active) { setConnected(online); if (online) { void refresh(); loadStartup() } } },
      () => setUser(null),
    )
    return () => {
      active = false
      if (taskRefreshTimer) window.clearTimeout(taskRefreshTimer)
      if (discoveryRefreshTimer) window.clearTimeout(discoveryRefreshTimer)
      closeEvents()
    }
  }, [api, refresh, user, reportView, linkedTaskId])

  const active = useMemo(() => tasks.find((task) => task.status === 'IN_PROGRESS' && task.stage !== 'blocked' && !task.superseded_at), [tasks])
  const workerBlocked = startup?.type === 'worker.blocked'
  const checks = startup?.payload.mac_checks as Record<string, boolean | null> | undefined
  const workingDiscovery = useMemo(
    () => discoveries.find((discovery) =>
      discovery.current_turn?.status === 'RUNNING' || discovery.current_turn?.status === 'QUEUED'
    ),
    [discoveries],
  )
  const visibleTasks = useMemo(() => tasks.filter((task) =>
    (selectedProjectId === null || task.project_id === selectedProjectId)
    && !task.superseded_at
  ), [selectedProjectId, tasks])
  const doneCutoff = boardTime - boardSettings.doneDays * DAY_MS
  const boardTasks = useMemo(() => visibleTasks.filter((task) =>
    (boardLevel === 'goals' ? !task.parent_task_id : !task.subtask_count)
    && !(boardSettings.hideOldDone && task.status === 'DONE'
      && Date.parse(task.completed_at ?? task.updated_at) < doneCutoff)
  ), [boardLevel, boardSettings.hideOldDone, doneCutoff, visibleTasks])
  const hasAggregates = visibleTasks.some((task) => task.subtask_count)

  useEffect(() => {
    if (view !== 'board' || !boardSettings.hideOldDone) return
    setBoardTime(Date.now())
    const timer = window.setInterval(() => setBoardTime(Date.now()), 60_000)
    return () => window.clearInterval(timer)
  }, [view, boardSettings.hideOldDone])

  function saveBoardSettings(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const doneDays = Number(data.get('doneDays'))
    if (!Number.isSafeInteger(doneDays) || doneDays < 1) return
    const settings = { hideOldDone: data.has('hideOldDone'), doneDays }
    setBoardSettings(settings)
    setBoardTime(Date.now())
    try { window.localStorage.setItem(BOARD_SETTINGS_KEY, JSON.stringify(settings)) } catch { /* In-memory settings remain active. */ }
    const panel = event.currentTarget.closest('details')
    if (panel) {
      panel.open = false
      panel.querySelector('summary')?.focus()
    }
  }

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
      await refresh()
      setError(cause instanceof Error ? cause.message : t("app.action_failed"))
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
      if (cause instanceof AuthenticationRequired) setUser(null)
      else setError(cause instanceof Error ? cause.message : t("app.could_not_open_task"))
    }
  }

  useEffect(() => {
    if (!user) return
    if (linkedTaskId && route.get('view') !== 'downloads') void openTask(linkedTaskId)
  }, [user, linkedTaskId, route])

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

  if (reportView) {
    return <div className="shell">
      <ErrorBoundary><TestReportPage taskId={linkedTaskId} task={selected} api={api} error={error} /></ErrorBoundary>
      <BuildFooter />
    </div>
  }

  async function signOut() {
    try {
      await api.logout()
    } finally {
      setProjects([])
      setStartup(null)
      setTasks([])
      setSelected(null)
      setUser(null)
    }
  }

  function viewButton(page: View, icon?: keyof typeof icons) {
    return <button key={page} className={view === page ? 'active' : ''} aria-current={view === page ? 'page' : undefined}
      onClick={() => { more.current?.close(); setView(page); setSelected(null) }}>
      {icon && <Icon name={icon} />}
      {t(page === 'downloads' ? 'downloads.title' : 'app.' + page)}
    </button>
  }

  const levelToggle = hasAggregates && <button className="board-level-toggle" onClick={() => setBoardLevel(boardLevel === 'execution' ? 'goals' : 'execution')}>
    {boardLevel === 'execution' ? t("app.execution_tasks_goals") : t("app.goals_execution_tasks")}
  </button>

  return (
    <div className={view === 'discoveries' ? 'shell discovery-mode' : 'shell'}>
      <header className="masthead">
        <div className="wordmark"><span>{t("app.carlo")}</span><sup>{t("app.v3")}</sup></div>
        <p>{t("app.slow_but_relentless")}</p>
        <nav className="view-tabs" aria-label={t("app.main_views")}>
          {mainViews.map(page => viewButton(page, mobile ? page : undefined))}
          {mobile ? <button className={otherViews.some(page => page === view) ? 'active' : ''}
            aria-haspopup="dialog" onClick={() => more.current?.showModal()}>
            <Icon name="more" />{t('app.more')}
          </button> : otherViews.map(page => viewButton(page))}
        </nav>
        {mobile && <dialog ref={more} className="more-views" aria-label={t('app.more')}
          onClick={event => { if (event.target === event.currentTarget) more.current?.close() }}>
          <div>
            <header><strong>{t('app.more')}</strong>
              <button className="close" aria-label={t('app.chiudi')} onClick={() => more.current?.close()}>{t('app.message')}</button>
            </header>
            {otherViews.map(page => viewButton(page))}
            <button onClick={() => { more.current?.close(); void signOut() }}>{t('app.sign_out')} · {user.username}</button>
          </div>
        </dialog>}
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

      {view === 'board' && <CreateStrip api={api} projects={projects} refresh={refresh} setError={setError} onTaskCreated={beginPlanning}
        mobile={mobile} selectedProjectId={selectedProjectId} selectProject={setSelectedProjectId}>
        {!mobile && <nav className="project-filter" aria-label={t("app.projects")}>
          <button className={selectedProjectId === null ? 'active' : ''} aria-pressed={selectedProjectId === null} onClick={() => setSelectedProjectId(null)}>{t("app.all")}</button>
          {levelToggle}
          {projects.map((project) => <button
            key={project.id}
            className={selectedProjectId === project.id ? 'active' : ''}
            aria-pressed={selectedProjectId === project.id}
            style={{ backgroundColor: PROJECT_COLORS[(project.id - 1) % PROJECT_COLORS.length] }}
            onClick={() => setSelectedProjectId(project.id)}
          >{project.key} · {project.name}</button>)}
        </nav>}
        <details className="board-settings">
          <summary aria-label={t('app.board_settings')}>{mobile ? <Icon name="sliders" /> : t('app.board_settings')}</summary>
          <form onSubmit={saveBoardSettings}>
            <label><input name="hideOldDone" type="checkbox" defaultChecked={boardSettings.hideOldDone} />{t('app.hide_old_done')}</label>
            <label>{t('app.done_age_days')}<input name="doneDays" type="number" min="1" max={Number.MAX_SAFE_INTEGER} step="1" required defaultValue={boardSettings.doneDays} /></label>
            <button type="submit">{t('app.save_board_settings')}</button>
          </form>
        </details>
      </CreateStrip>}
      {error && <div className="error-banner" role="alert"><span>{error}</span><button className="error-banner-close" aria-label={t("app.chiudi")} onClick={() => setError('')}>{t("app.message")}</button></div>}
      {installUpdate && <div className="update-banner">{tr("app.a_carlo_update_is_ready", { value: <button onClick={installUpdate}>{t("app.update_now")}</button> })}</div>}
      {startup && (workerBlocked || (view === 'settings' && checks)) &&
        <details className="mac-checks" open={workerBlocked}>
          <summary>{t(workerBlocked ? 'mac.warning' : 'mac.ready')} · {new Date(startup.created_at).toLocaleString(getLocale())}</summary>
          {startup.payload.pi_version === 'unknown' && <p>{t('mac.piMissing')}</p>}
          {!!startup.payload.offline_providers && <p>{t('mac.offline', { providers: startup.payload.offline_providers })}</p>}
          {checks && <><ul>{Object.entries(checks).map(([name, ok]) => <li key={name}>
            {t('mac.' + name)} · <strong>{t(ok === null ? 'mac.unknown' : ok ? 'mac.ok' : 'mac.missing')}</strong>
          </li>)}</ul>
          {t('mac.manual')}
          {startup.payload.screen_capture_ready === false && <p>{t('timeout.permission')}</p>}</>}
        </details>}
      {tasks.filter(item => item.intervention && !item.superseded_at).map(item =>
        <div className="update-banner intervention" role="alert" key={item.id}>
          <strong>{t('mac.action')}</strong><span>{item.intervention}</span>
          <button onClick={() => { setView('board'); void openTask(item.id) }}>{t('mac.open', { id: item.id })}</button>
        </div>)}

      <ErrorBoundary key={view}>
      {view === 'board' ? <main className={selected ? 'workspace detail-open' : 'workspace'}>
        <Board key={`${selectedProjectId}-${boardLevel}`} tasks={boardTasks} projects={projects} mobile={mobile}
          openTask={openTask} reorderColumn={reorderColumn} levelToggle={levelToggle}>
          <Icon name="board" />
          <p role="status">{t(projects.length ? 'app.empty_board' : 'app.first_project')}</p>
          {selectedProjectId !== null && <button onClick={() => setSelectedProjectId(null)}>{t('downloads.all_projects')}</button>}
        </Board>

        {selected && (
          <TaskDetail
            task={selected}
            loadValidationLog={id => api.getValidationLog(selected.id, id)}
            close={() => setSelected(null)}
            startPlanning={() => void act(() => api.startPlanning(selected.id))}
            replan={(kind, note) => act(() => kind === 'technical'
              ? api.replanTechnicalTask(selected.id, note)
              : api.replanTask(selected.id, note))}
            rework={() => void act(() => api.reworkTask(selected.id))}
            reworkChat={() => void openReworkChat(selected.id)}
            retry={() => void act(() => api.retrySubtask(selected.id))}
            stop={() => void act(() => api.stopTask(selected.id))}
            hold={() => void act(() => api.holdTask(selected.id))}
            resume={() => void act(() => api.resumeTask(selected.id))}
            deleteTask={() => void api.deleteTask(selected.id).then(() => { setSelected(null); return refresh() }).catch((cause) => setError(String(cause)))}
            onOpenParent={() => selected.parent_task_id && void openTask(selected.parent_task_id)}
            onOpenTask={id => void openTask(id)}
            approve={(deployTest = false) => {
              const revision = selected.validation_amendment?.status === 'pending'
                ? selected.validation_amendment.revision : selected.plan?.revision
              if (revision !== undefined) void act(() => deployTest ? api.approvePlan(selected.id, revision, selected.version, true, true) : api.approvePlan(selected.id, revision, selected.version))
            }}
            rejectValidationAmendment={() => selected.validation_amendment && void act(() =>
              api.approvePlan(selected.id, selected.validation_amendment!.revision, selected.version, false)
            )}
            answerPlanning={(answer) => void act(() => api.answerPlanning(selected.id, answer))}
            width={detailWidth}
            resize={setDetailWidth}
          />
        )}
      </main> : view === 'project' ? <ProjectView api={api} projects={projects} /> : view === 'discoveries' ? <DiscoveriesView api={api} projects={projects} event={lastEvent} connected={connected} setError={setError} openDiscoveryId={openDiscoveryId} onOpenedDiscovery={() => setOpenDiscoveryId(null)} /> : view === 'actions' ? <ActionsView openReview={id => { setOpenDiscoveryId(id); setView('discoveries') }} api={api} projects={projects} event={lastEvent} setError={setError} /> : view === 'downloads' ? <DownloadsView api={api} projects={projects} tasks={tasks} event={lastEvent} /> : <SettingsView api={api} event={lastEvent} setError={setError} />}
      </ErrorBoundary>
      <BuildFooter />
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

function CreateStrip({ api, projects, refresh, setError, onTaskCreated, mobile, selectedProjectId, selectProject, children }: {
  mobile: boolean
  selectedProjectId: number | null
  selectProject: (id: number | null) => void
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
      {mobile && projects.length > 0 && <select className="project-picker" aria-label={t('app.projects')} value={selectedProjectId ?? ''}
        onChange={event => {
          const value = event.target.value
          if (value === 'new') setProjectOpen(true)
          else selectProject(value ? Number(value) : null)
        }}>
        <option value="">{t('downloads.all_projects')}</option>
        {projects.map(project => <option key={project.id} value={project.id}>{project.name}</option>)}
        <option value="new">{t('app.project_2')}</option>
      </select>}
      <div className="create-actions">
        {(!mobile || !projects.length) && <button onClick={() => setProjectOpen(!projectOpen)} aria-expanded={projectOpen}>{t("app.project_2")}</button>}
        {(!mobile || projects.length > 0) && <button onClick={() => setTaskOpen(!taskOpen)} disabled={!projects.length}>{t("app.task")}</button>}
      </div>
      {children}
      {projectOpen && (
        <form onSubmit={submitProject}>
          <label>{tr("app.name", { value: <input name="name" required /> })}</label>
          <label>{tr("app.key", { value: <input name="key" required maxLength={12} /> })}</label>
          <label>{tr("app.repository_path", { value: <input name="repository_path" required /> })}</label>
          {mobile && <button type="button" onClick={() => setProjectOpen(false)}>{t('app.cancel')}</button>}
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
                <label>{tr("app.project_3", { value: <select name="project_id" defaultValue={mobile ? selectedProjectId ?? undefined : undefined}>{projects.map((project) => (
                  <option value={project.id} key={project.id}>{project.key} · {project.name}</option>
                ))}</select> })}</label>
                <label>{tr("app.title", { value: <input name="title" required autoFocus={!mobile} /> })}</label>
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

type ReplanKind = 'subtasks' | 'technical'

function TaskDetail({ task, loadValidationLog, close, startPlanning, replan, rework, reworkChat, retry, stop, hold, resume, deleteTask, onOpenParent, onOpenTask, approve, rejectValidationAmendment, answerPlanning, width, resize }: {
  task: Task
  loadValidationLog: (id: number) => Promise<{ content: string; tail_bytes: number }>
  close: () => void
  startPlanning: () => void
  replan: (kind: ReplanKind, note?: string) => Promise<void>
  rework: () => void
  reworkChat: () => void
  retry: () => void
  stop: () => void
  hold: () => void
  resume: () => void
  deleteTask: () => void
  onOpenParent: () => void
  onOpenTask: (id: string) => void
  approve: (deployTest?: boolean) => void
  rejectValidationAmendment: () => void
  answerPlanning: (answer: string) => void
  width: number
  resize: (width: number) => void
}) {
  const [deployment, setDeployment] = useState('')
  const planId = task.id + '/' + task.plan?.revision
  const validations = task.plan?.metadata.validation_commands || []
  const phases = task.plan?.metadata.implementation_phases || []
  const structuredPlan = Boolean(
    task.plan?.metadata.title
    && task.plan.metadata.description
    && task.plan.metadata.implementation_tasks?.length,
  )
  const [resizing, setResizing] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [replanKind, setReplanKind] = useState<ReplanKind | null>(null)
  const [replanPending, setReplanPending] = useState(false)
  const validationApprovalPending = task.validation_amendment?.status === 'pending'
  useEffect(() => {
    setConfirmDelete(false)
    setReplanKind(null)
  }, [task.id])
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
  const executionStart = task.events?.find(event => ['execution.started', 'task.retry.started', 'task.rework.started'].includes(event.type))
  const latestAttempt = task.attempts?.[0]
  const failureSince = Math.max(Date.parse(executionStart?.created_at || '') || 0, Date.parse(latestAttempt?.created_at || '') || 0)
  const currentEvents = (task.events || []).filter(event => event.sequence > (executionStart?.sequence || 0)
    && Date.parse(event.created_at) >= failureSince)
  const lastFailure = currentEvents.find(event => isFailureEvent(event) && eventFailureReason(event))
  const blockedChild = currentEvents.find(event => event.type === 'subtasks.blocked')?.payload.child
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
        {task.stage === 'awaiting_approval' && task.plan && !task.parent_task_id &&
          <label className="ci-choice"><input type="checkbox" checked={deployment === planId} onChange={event => setDeployment(event.target.checked ? planId : '')} />{t('ci.optIn')}</label>}
        {task.plan?.metadata.pipeline && <p>{t('ci.test')} · {task.plan.metadata.pipeline.namespace}</p>}
        <nav className="task-actions" aria-label={t("app.task_actions")}>
          <a className="task-suite-link" href={`/?view=test-report&task=${encodeURIComponent(task.id)}`}
            target="_blank" rel="noopener" aria-label={t('app.open_test_report')}>
            {t('app.test_suite')} <span aria-hidden="true">↗</span>
          </a>
          {(!task.parent_task_id || task.plan?.metadata.child_delivery || task.events?.some(event => event.type === 'delivery.published'))
            && <a href={`/?view=downloads&task=${encodeURIComponent(task.id)}`}>{t('downloads.title')}</a>}
          {task.stage === 'created' && <button onClick={startPlanning}>{t("app.build_brief_plan")}</button>}
          {task.stage === 'awaiting_approval' && task.plan && <button onClick={() => approve(deployment === planId)}>{task.plan.metadata.replan ? t("app.approve_replan_replace_subtasks") : t("app.approve_plan_ready")}</button>}
          {task.replan_allowed && <button disabled={replanPending} onClick={() => setReplanKind('subtasks')}>{t("app.replan_subtasks")}</button>}
          {task.technical_replan_allowed && !validationApprovalPending &&
            <button disabled={replanPending} onClick={() => setReplanKind('technical')}>{t("app.replan_technical_plan")}</button>}
          {!validationApprovalPending && task.status === 'IN_PROGRESS' && task.stage === 'blocked' && Boolean(task.plan?.metadata.amendment) && <button onClick={() => approve()}>{t("app.approve_amendment")}</button>}
          {task.status === 'IN_PROGRESS' && task.stage !== 'blocked' && <button className="danger" onClick={stop}>{t("app.stop_ready")}</button>}
          {task.status === 'IN_PROGRESS' && task.stage !== 'blocked' && !task.parent_task_id && <button onClick={hold}>{t("app.put_in_not_ready")}</button>}
          {task.status === 'FAILED' && !task.parent_task_id && <button onClick={hold}>{t("app.put_in_not_ready")}</button>}
          {task.status === 'READY' && (Boolean(task.subtask_count) || Boolean(task.parent_task_id && task.approved_plan_revision)) && <button onClick={resume}>{t("app.resume_execution")}</button>}
          {!validationApprovalPending && (task.status === 'FAILED' || (task.status === 'IN_PROGRESS' && task.stage === 'blocked')) && (task.parent_task_id || task.intervention) && task.approved_plan_revision
            ? <button onClick={retry}>{task.intervention ? t('mac.retry') : t("app.retry_subtask")}</button>
            : task.status === 'FAILED' && <button onClick={rework}>{t("app.rework_from_original_request")}</button>}
          {(task.status === 'FAILED' || (task.status === 'IN_PROGRESS' && task.stage === 'blocked')) && <button onClick={reworkChat}>{t("app.discuti_e_correggi")}</button>}
          {task.delete_allowed && (confirmDelete
            ? <div className="task-delete-confirm"><p>{t("app.eliminare_questo_task_padre_e_tutti_i_suoi")}</p><button onClick={() => setConfirmDelete(false)}>{t("app.cancel")}</button><button className="danger" onClick={deleteTask}>{t("app.confirm_delete")}</button></div>
            : <button className="danger" onClick={() => setConfirmDelete(true)}>{t("app.delete_parent_task")}</button>)}
        </nav>
      </div>
      {task.validation_amendment && <section className="git-evidence validation-amendment">
        <details open={validationApprovalPending || undefined}>
          <summary>{t(validationApprovalPending ? 'app.advisor_validation_review'
            : task.validation_amendment.status === 'approved' ? 'app.advisor_validation_approved' : 'app.advisor_validation_rejected')}</summary>
          <p>{t(validationApprovalPending ? 'app.advisor_validation_origin' : 'app.advisor_validation_history', {
            child: task.validation_amendment.child_id, parent: task.validation_amendment.parent_id,
            before: task.validation_amendment.base_revision, after: task.validation_amendment.revision,
          })}</p>
          <p>{task.validation_amendment.reason}</p>
          {task.validation_amendment.changes.map(({ before, after }) => <dl key={before}>
            <dt>{t('app.advisor_command_before')}</dt><dd><code>{before}</code></dd>
            <dt>{t('app.advisor_command_after')}</dt><dd><code>{after}</code></dd>
          </dl>)}
          {validationApprovalPending && <div className="task-actions">
            {task.id === task.validation_amendment.parent_id ? <>
              <button className="primary" onClick={() => approve()}>{t('app.advisor_approve_validation')}</button>
              <button onClick={rejectValidationAmendment}>{t('app.advisor_reject_validation')}</button>
            </> : <button onClick={onOpenParent}>{t('app.advisor_open_parent_validation')}</button>}
          </div>}
        </details>
      </section>}
      {replanKind && <ReplanDialog kind={replanKind} taskId={task.id} close={() => setReplanKind(null)} confirm={note => {
        setReplanPending(true)
        void replan(replanKind, note).finally(() => setReplanPending(false))
      }} />}
      {(task.status === 'FAILED' || task.stage === 'blocked') && (lastFailure || failedValidations.length > 0 || !task.planning_question) && <section className="task-failure" aria-label={t("app.last_failure")}>
        <h3>{t("app.last_failure")}</h3>
        {failedValidations.map(validation => <ValidationEvidence key={validation.id || validation.created_at}
          validation={validation} attempt={validation.attempt ?? latestAttempt?.number} failed loadLog={loadValidationLog} />)}
        {lastFailure && <FailureEvidence event={lastFailure} events={currentEvents} hasFailedChecks={failedValidations.length > 0} />}
        {typeof blockedChild === 'string' ? <button onClick={() => onOpenTask(blockedChild)}>{t('app.open_blocked_subtask', { id: blockedChild })}</button>
          : !lastFailure && !failedValidations.length && <p>{t('app.no_failure_reason_recorded')}</p>}
      </section>}
      <TaskAgent task={task} />
      {task.plan && structuredPlan ? <StructuredPlan plan={task.plan} /> : <>
        <section><h3>{t("app.plan")}</h3>{task.plan ? <TaskMarkdown>{task.plan.plan_markdown}</TaskMarkdown> : <p>{t("app.no_plan_yet")}</p>}</section>
      </>}
      {!structuredPlan && !!phases.length && <section><h3>{t("app.implementation_phases")}</h3><ol className="implementation-phases">
        {phases.map((phase, index) => <li key={`${index}-${phase}`}><span>{index + 1}</span><p>{phase}</p></li>)}
      </ol></section>}
      {!structuredPlan && <section><h3>{t("app.brief")}</h3>{task.plan ? <TaskMarkdown>{task.plan.brief_markdown}</TaskMarkdown> : <p>{t("app.planning_has_not_produced_a_brief_yet")}</p>}</section>}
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
      {!!task.idle_timeouts?.length && <section className="task-activity">
        <h3>{t('timeout.heading')}</h3>
        {task.idle_timeouts.map(event => <p className="timeline-row" key={event.sequence}>
          <time dateTime={event.created_at}>{new Date(event.created_at).toLocaleString(getLocale())}</time>
          <span>{t('timeout.detail', { id: event.task_id, profile: event.payload.profile, seconds: event.payload.timeout_seconds })}<br />
            {event.payload.screenshot && event.task_id
              ? <a href={`/api/tasks/${encodeURIComponent(event.task_id)}/timeouts/${event.sequence}/screenshot`}
                  target="_blank" rel="noreferrer">{t('timeout.open')}</a>
              : t('timeout.' + (event.payload.capture_error || 'failed'))}
          </span>
        </p>)}
      </section>}
      {!!task.events?.length && <section className="task-activity"><h3>{t("app.activity")}</h3>{task.events.slice(0, 12).map((event) => {
        const summary = eventFailureReason(event) || (event.type === 'validation.completed'
          ? t("app.exit_code", { value: event.payload.exit_code ?? 'unknown', value1: event.payload.command || '' })
          : event.type === 'pi.step' && typeof event.payload.summary === 'string' ? event.payload.summary
          : event.type.includes('validation_amendment') || event.type.startsWith('advisor.parent_validation_')
            ? String(event.payload.reason || '') : '')
        return <p className="timeline-row" key={event.sequence}><time dateTime={event.created_at}>{new Date(event.created_at).toLocaleString(getLocale())}</time><span className="event-type">{event.type.replaceAll('.', ' ')}</span>{summary && <em className="event-summary">{summary}</em>}</p>
      })}</section>}
      {task.planning_question && <section className="planner-question">
        <h3>{t("app.planner_question")}</h3>
        <TaskMarkdown>{task.planning_question.text}</TaskMarkdown>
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
      {!task.validations?.length && <section>
        <h3>{t("app.validation")}</h3>
        {validations.length ? validations.map((command) => (
          <code key={command}>{command}</code>
        )) : <p>{t("app.no_checks_declared_yet")}</p>}
      </section>}
      {!!task.attempts?.length && <section><h3>{t("app.attempts")}</h3>{task.attempts.map((attempt) => (
        <AttemptEvidence key={attempt.number} attempt={attempt}
          checks={task.validations?.filter(validation => validation.attempt === attempt.number).length ?? 0} />
      ))}</section>}
      {!!task.escalations?.length && <section><h3>{t("app.escalations")}</h3>{task.escalations.map((item) => (
        <article className="evidence-row" key={item.created_at}><time className="evidence-date" dateTime={item.created_at}>{new Date(item.created_at).toLocaleString(getLocale())}</time><b>{item.reason === 'work_package' ? t('app.advisor_diagnosis') : item.reason}</b><p>{item.diagnosis || item.status}</p></article>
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

function AttemptEvidence({ attempt, checks }: { attempt: NonNullable<Task['attempts']>[number]; checks: number }) {
  const limits = attempt.output_limits ?? []
  const slice = typeof attempt.progress.slice_title === 'string' ? attempt.progress.slice_title : ''
  return <details className="attempt-evidence">
    <summary className="attempt-summary">
      <time dateTime={attempt.created_at}>{new Date(attempt.created_at).toLocaleString(getLocale())}</time>
      {' · '}<b>#{attempt.number}</b>{' '}
      {attempt.outcome === 'output_limit_reached' ? t('app.attempt_output_limit') : attempt.outcome || t('app.running_2')}
      {attempt.progress.parent_validation_amendment != null && <> {' · '}{t('app.validation_only_attempt')}</>}
      {!!limits.length && <> {' · '}{t('app.attempt_truncated_count', { count: formatNumber(limits.length) })}</>}
    </summary>
    <div className="attempt-details">
      {slice && <strong>{slice}</strong>}
      {attempt.outcome && attempt.updated_at && <p>{t('app.attempt_ended', { date: new Date(attempt.updated_at).toLocaleString(getLocale()) })}</p>}
      {(attempt.model_calls != null || attempt.tool_calls != null) && <p>{t('app.attempt_usage', {
        calls: formatNumber(attempt.model_calls ?? 0),
        tools: attempt.tool_calls == null ? '—' : formatNumber(attempt.tool_calls),
        tokens: formatNumber(attempt.output_tokens ?? 0),
      })}</p>}
      <p>{t('app.attempt_checks', { count: formatNumber(checks) })}</p>
      {attempt.checkpoint_sha && <p>{t(attempt.outcome === 'verified' ? 'app.attempt_verified_commit' : 'app.attempt_saved_commit')}{' '}
        <code>{attempt.checkpoint_sha.slice(0, 12)}</code>
      </p>}
      {!!limits.length && <ul>
        {limits.map((call, index) => <li key={index}>
          {call.recorded_at && <time dateTime={call.recorded_at}>{new Date(call.recorded_at).toLocaleTimeString(getLocale())}</time>}
          {' '}{call.model}{' '}{t('app.attempt_call_truncated', {
            tokens: call.output_tokens == null ? '—' : formatNumber(call.output_tokens),
            limit: call.max_output_tokens == null ? '' : ` / ${formatNumber(call.max_output_tokens)}`,
          })}
          {call.reasoning_only && <> {' · '}{t('app.attempt_reasoning_only')}</>}
        </li>)}
      </ul>}
    </div>
  </details>
}

function TestReportPage({ taskId, task, api, error }: {
  taskId: string | null
  task: Task | null
  api: Pick<Api, 'getValidationReport' | 'getValidationLog'>
  error: string
}) {
  const title = t('app.test_reports')
  useEffect(() => {
    const previous = document.title
    document.title = [taskId, title, t('app.carlo')].filter(Boolean).join(' · ')
    return () => { document.title = previous }
  }, [taskId, title])
  return <main className="test-report-page">
    <header className="test-report-header">
      <a href={taskId ? `/?task=${encodeURIComponent(taskId)}` : '/'}>{taskId ? t('app.back_to_task', { task: taskId }) : t('app.board')}</a>
      <h1>{title}</h1>
      {task && <p>{task.title} <span>· {p('app.test_report_runs', task.validations?.length ?? 0)}</span></p>}
    </header>
    {error && <p role="alert">{error}</p>}
    {!taskId ? <p>{t('app.test_report_missing_task')}</p>
      : task ? <TaskTestReports task={task} api={api} />
      : !error && <p role="status">{t('app.test_report_loading')}</p>}
  </main>
}

function TaskTestReports({ task, api }: {
  task: Task
  api: Pick<Api, 'getValidationReport' | 'getValidationLog'>
}) {
  const days = new Map<string, NonNullable<Task['validations']>>()
  const formatter = new Intl.DateTimeFormat(getLocale(), { dateStyle: 'long' })
  for (const run of [...(task.validations ?? [])].sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))) {
    const day = formatter.format(new Date(run.created_at))
    const runs = days.get(day) ?? []
    runs.push(run)
    days.set(day, runs)
  }
  if (!days.size) return <p>{t('app.test_report_no_runs')}</p>
  return <section className="task-test-reports" aria-label={t('app.test_reports')}>
    {[...days].map(([day, runs], index) => <details className="report-day" key={day} open={index === 0}>
      <summary>{day} <span>{p('app.test_report_runs', runs.length)}</span></summary>
      {runs.map((run, runIndex) => <TestRun key={run.id ?? `${run.command}-${run.created_at}`} taskId={task.id}
        run={run} api={api} initiallyOpen={index === 0 && runIndex === 0} />)}
    </details>)}
  </section>
}

function TestRun({ taskId, run, api, initiallyOpen }: {
  taskId: string
  run: NonNullable<Task['validations']>[number]
  api: Pick<Api, 'getValidationReport' | 'getValidationLog'>
  initiallyOpen: boolean
}) {
  const [open, setOpen] = useState(initiallyOpen)
  const [report, setReport] = useState<TestReport>()
  const [error, setError] = useState(false)
  const { id, exit_code: exitCode } = run
  useEffect(() => {
    if (!open || id == null || exitCode == null) return
    let active = true
    setError(false)
    void api.getValidationReport(taskId, id).then(
      data => { if (active) setReport(data) },
      () => { if (active) setError(true) },
    )
    return () => { active = false }
  }, [open, taskId, id, exitCode, api])

  const status = exitCode == null ? 'running' : exitCode === 0 ? 'passed' : 'failure'
  const result = run.classification === 'TIMED_OUT' ? t('app.test_report_timed_out')
    : run.classification === 'CANCELLED' ? t('app.test_report_cancelled')
    : run.classification === 'TESTS_SKIPPED' ? t('app.test_result_skipped')
    : t(`app.test_result_${status}`)
  return <details className="report-run" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>
      <time dateTime={run.created_at}>{new Date(run.created_at).toLocaleTimeString(getLocale(), { hour: '2-digit', minute: '2-digit' })}</time>
      <span className={`report-result report-${status}`}>{result}</span>
      {run.attempt != null && <span>{t('app.attempt_2', { attempt: run.attempt })}</span>}
      <code>{run.command}</code>
    </summary>
    {open && <div className="report-run-body">
      {error && <p role="alert">{t('app.test_report_unavailable')}</p>}
      {id != null && exitCode != null && !report && !error && <p role="status">{t('app.test_report_loading')}</p>}
      {report && <>
        {!!report.errors.length && <p role="status">{t('app.test_report_partial', { files: report.errors.join(', ') })}</p>}
        {!report.cases.length && !report.screenshots.length && <p>{t('app.test_report_empty')}</p>}
        {!!report.cases.length && <ul className="report-cases" aria-label={t('app.test_report_cases')}>
          {report.cases.map((test, index) => <li key={`${test.name}-${index}`}>
            <span className={`report-result report-${test.status}`}>{t(`app.test_result_${test.status}`)}</span>
            <strong>{test.name}</strong>
            {test.duration && Number.isFinite(Number(test.duration)) && <time>{t('app.test_report_seconds', { duration: formatNumber(Number(test.duration), { maximumFractionDigits: 2 }) })}</time>}
            {test.detail && <p>{test.detail}</p>}
          </li>)}
        </ul>}
        {!!report.screenshots.length && <section className="report-gallery">
          <h2>{t('app.test_report_screenshots')}</h2>
          <div className="report-screenshots">{report.screenshots.map(image => {
            const url = `/api/tasks/${encodeURIComponent(taskId)}/validations/${id}/report/screenshots/${image.file.split('/').map(encodeURIComponent).join('/')}`
            return <figure key={image.file}>
              <a href={url} target="_blank" rel="noreferrer"><img src={url} alt={image.name} loading="lazy" /></a>
              <figcaption>{image.name}{image.test && <small>{image.test}</small>}</figcaption>
            </figure>
          })}</div>
        </section>}
      </>}
      <ValidationEvidence validation={run} loadLog={validationId => api.getValidationLog(taskId, validationId)} hideHeader />
    </div>}
  </details>
}

function ValidationEvidence({ validation, attempt, failed, loadLog, hideHeader = false }: {
  validation: NonNullable<Task['validations']>[number]
  attempt?: number
  failed?: boolean
  hideHeader?: boolean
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
    {!hideHeader && <><time className="evidence-date" dateTime={validation.created_at}>{new Date(validation.created_at).toLocaleString(getLocale())}</time>
    <b>{tr("app.exit_code_2", { value: failed ? t("app.failed_check") : validation.classification.replaceAll('_', ' '), value2: attempt != null ? t("app.attempt_2", { attempt: attempt }) : '', value3: validation.exit_code ?? t("app.running_2") })}</b>
    <code>{validation.command}</code></>}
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

function ReplanDialog({ kind, taskId, close, confirm }: {
  kind: ReplanKind
  taskId: string
  close: () => void
  confirm: (note?: string) => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const node = dialog.current
    if (!node || node.open) return
    if (node.showModal) node.showModal()
    else node.open = true
  }, [])

  function dismiss() {
    dialog.current?.close?.()
    close()
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const note = String(new FormData(event.currentTarget).get('note') ?? '').trim()
    dismiss()
    confirm(note || undefined)
  }

  return <dialog ref={dialog} className="modal-panel replan-panel" aria-labelledby="replan-title" aria-describedby="replan-impact"
    onCancel={event => { event.preventDefault(); dismiss() }}>
    <header><div><span className="task-id">{taskId}</span><h2 id="replan-title">{t(kind === 'technical' ? 'app.replan_technical_plan' : 'app.replan_subtasks')}</h2></div></header>
    <form className="replan-form" onSubmit={submit}>
      <p id="replan-impact">{t(kind === 'technical' ? 'app.replan_technical_impact' : 'app.replan_subtasks_impact')}</p>
      <label>{t('app.replan_note')}<textarea name="note" rows={5} maxLength={4000} autoFocus /></label>
      <footer>
        <button type="button" onClick={dismiss}>{t('app.cancel')}</button>
        <button type="submit" className="primary">{t('app.confirm_replan')}</button>
      </footer>
    </form>
  </dialog>
}

function isFailureEvent(event: Event): boolean {
  return event.type.endsWith('failed') || event.type.endsWith('budget_exceeded') || [
    'execution.interrupted', 'execution.blocked', 'execution.retry_limit_reached', 'execution.output_limit_reached',
    'execution.context_limit', 'context_pack.replan_required',
  ].includes(event.type)
}

function FailureEvidence({ event, events, hasFailedChecks }: { event: Event; events: Event[]; hasFailedChecks: boolean }) {
  const interrupted = event.type === 'execution.interrupted'
  const previous = interrupted ? events.find(item => item.sequence < event.sequence && item.type === 'execution.interrupted') : undefined
  const command = interrupted ? events.find(item => item.sequence < event.sequence && item.sequence > (previous?.sequence || 0)
    && item.type === 'execution.command_interrupted')?.payload.command : undefined
  const { interruption, limit } = event.payload
  return <article className="evidence-row">
    <time className="evidence-date" dateTime={event.created_at}>{new Date(event.created_at).toLocaleString(getLocale())}</time>
    <b>{t(interrupted ? 'app.execution_interrupted' : hasFailedChecks ? 'app.why_execution_stopped' : 'app.execution_stopped')}</b>
    <pre>{eventFailureReason(event)}</pre>
    {interrupted && typeof interruption === 'number' && typeof limit === 'number' && <p>{t('app.interruption_count', { interruption, limit })}</p>}
    {typeof command === 'string' && <><b>{t('app.interrupted_command')}</b><code>{command}</code></>}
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
          {'delivery' in item && item.delivery && <>
            <h4>{t('downloads.title')}</h4>
            <p>{item.delivery.summary}</p>
            <ul>{item.delivery.artifacts.map((artifact) => <li key={artifact.path}><code>{artifact.path}</code></li>)}</ul>
            <ul>{[...item.delivery.commands, ...(item.delivery.integration_commands ?? [])].map((command) => <li key={command}><code>{command}</code></li>)}</ul>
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

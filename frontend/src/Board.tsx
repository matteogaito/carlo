import { type ReactNode, type Touch, useRef, useState } from 'react'
import { type Project, type Task, type TaskStatus } from './api'
import { stateLabel, t } from './i18n'

const layoutKey = 'carlo.mobileBoard'
const priority: TaskStatus[] = ['FAILED', 'IN_PROGRESS', 'TEST', 'READY', 'NOT_READY', 'DONE']

function savedLayout() {
  try { return localStorage.getItem(layoutKey) === 'kanban' } catch { return false }
}

const getColumns = (): { status: TaskStatus; label: string; code: string }[] => [
  { status: 'NOT_READY', label: t("app.not_ready"), code: 'PLAN' },
  { status: 'READY', label: t("app.ready"), code: 'QUEUE' },
  { status: 'IN_PROGRESS', label: t("app.in_progress"), code: 'RUN' },
  { status: 'TEST', label: t("app.test"), code: 'VERIFY' },
  { status: 'DONE', label: t("app.done"), code: 'CLEAR' },
  { status: 'FAILED', label: t("app.failed"), code: 'HALT' },
]

export function Board({ tasks, projects, mobile, openTask, reorderColumn, levelToggle, children }: {
  tasks: Task[]
  projects: Project[]
  mobile: boolean
  openTask: (id: string) => Promise<void>
  reorderColumn: (status: TaskStatus, draggedId: string, targetId: string) => Promise<void>
  levelToggle: ReactNode
  children: ReactNode
}) {
  const [kanban, setKanban] = useState(savedLayout)
  const [phase, setPhase] = useState<TaskStatus>()
  const [draggedTaskId, setDraggedTaskId] = useState<string | null>(null)
  const start = useRef<Touch | null>(null)
  const projectNames = mobile && new Map(projects.map(project => [project.id, project.name]))
  const columns = getColumns().map(column => ({
    ...column, cards: tasks.filter(task => task.status === column.status),
  }))
  const populated = columns.filter(column => column.cards.length)
    .sort((a, b) => priority.indexOf(a.status) - priority.indexOf(b.status))
  const current = tasks.length ? phase ?? populated[0]?.status : undefined
  const shown = !mobile ? columns : kanban ? columns.filter(column => column.status === current) : populated

  function changeLayout(next: boolean) {
    setKanban(next)
    try { localStorage.setItem(layoutKey, next ? 'kanban' : 'list') } catch { /* Keep the choice in memory. */ }
  }

  function step(direction: number) {
    const index = columns.findIndex(column => column.status === current)
    setPhase(columns[(index + direction + columns.length) % columns.length].status)
  }

  return <section className="board" aria-label={t('app.task_board')}>
    {mobile && <>
      <div className="board-controls">
        <div className="layout-switch" role="group" aria-label={t('app.board_layout')}>
          <button aria-pressed={!kanban} onClick={() => changeLayout(false)}>{t('app.list')}</button>
          <button aria-pressed={kanban} onClick={() => changeLayout(true)}>{t('app.kanban')}</button>
        </div>
        {levelToggle}
      </div>
      {!tasks.length ? <div className="empty">{children}</div> : kanban &&
        <div className="phase-picker" role="group" aria-label={t('app.phases')}>
          {columns.map(column => <button key={column.status} aria-pressed={current === column.status}
            onClick={() => setPhase(column.status)}>
            <b>{column.cards.length}</b>{column.label}
          </button>)}
        </div>}
    </>}
    {shown.map(column => {
      const { cards, status } = column
      const reorderable = status === 'READY' || status === 'NOT_READY'
      const stack = <div className="card-stack">
        {cards.map(task => (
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
              if (draggedTaskId && draggedTaskId !== task.id) void reorderColumn(status, draggedTaskId, task.id)
              setDraggedTaskId(null)
            } : undefined}
          >
            <span className="task-id">{task.id}{projectNames && <span>{projectNames.get(task.project_id)}</span>}</span>
            <strong>{task.title}</strong>
            <span className="stage">{stateLabel(task.stage)}</span>
            {task.checkpoint_sha && <code>{task.checkpoint_sha.slice(0, 7)}</code>}
            {task.parent_title && <span className="task-parent">{task.parent_title}</span>}
          </button>
        ))}
        {!cards.length && <p className="empty">{t('app.no_tasks_at_this_stage')}</p>}
      </div>
      if (mobile && !kanban) return <details key={status} className="phase-group" data-phase={status} open={status !== 'DONE'}>
        <summary>{column.label}<b>{cards.length}</b></summary>
        {stack}
      </details>
      if (mobile) return <section className="phase-page" key="kanban" aria-label={column.label}
        onTouchStart={event => { start.current = event.touches.length === 1 ? event.touches[0] : null }}
        onTouchEnd={event => {
          const from = start.current
          start.current = null
          if (!from) return
          const dx = event.changedTouches[0].clientX - from.clientX
          const dy = event.changedTouches[0].clientY - from.clientY
          if (Math.abs(dx) > 55 && Math.abs(dx) > 2 * Math.abs(dy)) step(dx < 0 ? 1 : -1)
        }}>
        <header>
          <button aria-label={t('app.previous_phase')} onClick={() => step(-1)}>‹</button>
          <h2 aria-live="polite">{column.label}</h2>
          <button aria-label={t('app.next_phase')} onClick={() => step(1)}>›</button>
        </header>
        {stack}
      </section>
      return <section className="column" key={status} aria-labelledby={`column-${status}`}>
        <header className="column-header">
          <span>{column.code}</span>
          <h2 id={`column-${status}`}>{column.label}</h2>
          <b>{cards.length}</b>
        </header>
        {stack}
      </section>
    })}
  </section>
}

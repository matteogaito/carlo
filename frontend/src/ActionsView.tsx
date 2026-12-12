import { t, tr, p, stateLabel, useLocale } from './i18n'
import { FormEvent, useCallback, useEffect, useRef, useState } from 'react'

import type { ActionCatalog, ActionDefinition, ActionRun, Api, Event, Project, Runner } from './api'

export function ActionsView({ api, projects, event, setError }: {
  api: Api
  projects: Project[]
  event: Event | null
  setError: (message: string) => void
}) {
  useLocale()
  const [catalogs, setCatalogs] = useState<Record<number, ActionCatalog>>({})
  const [runs, setRuns] = useState<ActionRun[]>([])
  const [runners, setRunners] = useState<Runner[]>([])
  const [confirm, setConfirm] = useState<{ project: Project; catalog: ActionCatalog; action: ActionDefinition } | null>(null)
  const [selected, setSelected] = useState<ActionRun | null>(null)
  const [consoleText, setConsoleText] = useState('')
  const consoleOffset = useRef(0)
  const [runnersOpen, setRunnersOpen] = useState(false)

  const load = useCallback(async () => {
    try {
      const [nextRuns, nextRunners, ...nextCatalogs] = await Promise.all([
        api.listActionRuns(), api.listRunners(), ...projects.map((project) => api.listProjectActions(project.id)),
      ])
      setRuns(nextRuns)
      setRunners(nextRunners)
      setCatalogs(Object.fromEntries(nextCatalogs.map((catalog) => [catalog.project_id, catalog])))
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("actions.could_not_load_actions"))
    }
  }, [api, projects, setError])

  const openRun = useCallback(async (run: ActionRun) => {
    const [fresh, chunk] = await Promise.all([api.getActionRun(run.id), api.getActionConsole(run.id, 0)])
    setSelected(fresh)
    setConsoleText(chunk.text)
    consoleOffset.current = chunk.next_offset
  }, [api])

  useEffect(() => { void load() }, [load])

  useEffect(() => {
    if (!event?.type.startsWith('action.')) return
    if (event.type === 'action.output_available') {
      if (!selected || Number(event.payload.run_id) !== selected.id) return
      void api.getActionConsole(selected.id, consoleOffset.current).then((chunk) => {
        setConsoleText((current) => current + chunk.text)
        consoleOffset.current = chunk.next_offset
      })
      return
    }
    void load()
    if (selected && Number(event.payload.run_id) === selected.id) {
      void api.getActionRun(selected.id).then(setSelected)
    }
  }, [api, event, load, selected?.id])

  async function queueRun() {
    if (!confirm) return
    try {
      const run = await api.createActionRun(confirm.project.id, confirm.action.key)
      setConfirm(null)
      await openRun(run)
      await load()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("actions.could_not_queue_action"))
    }
  }

  async function cancelRun() {
    if (!selected || !window.confirm(t("actions.kill_run", { id: selected.id }))) return
    try {
      setSelected(await api.cancelActionRun(selected.id))
      await load()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("actions.could_not_cancel_run"))
    }
  }

  return (
    <main className={selected ? 'actions-workspace detail-open' : 'actions-workspace'}>
      <section className="actions-page" aria-label={t("actions.project_actions")}>
        <header className="actions-heading">
          <div><span>{t("actions.automation")}</span><h1>{t("actions.project_actions")}</h1></div>
          <button onClick={() => setRunnersOpen(true)}>{t("actions.manage_runners")}</button>
        </header>
        <p className="actions-integration-help">{t('actions.integration_help')}</p>
        <div className="project-action-grid">
          {projects.map((project) => {
            const catalog = catalogs[project.id]
            return (
              <article className="project-action-card" key={project.id}>
                <header><div><span>{project.key}</span><h2>{project.name}</h2></div><code>{catalog?.commit_sha?.slice(0, 8) || '—'}</code></header>
                {catalog?.error && <p className="action-warning">{catalog.error}</p>}
                {!!catalog?.dirty_paths.length && <p className="action-warning">{t("actions.working_tree_has_pending_changes")}</p>}
                <div className="action-list">
                  {catalog?.actions.map((action) => {
                    const last = runs.find((run) => run.project_id === project.id && run.action_key === action.key)
                    return (
                      <div className="action-row" key={action.key}>
                        <span className={`status-rail ${last?.status || 'idle'}`} aria-hidden="true" />
                        <div><strong>{action.name}</strong><small>{p('actions.steps_count', action.commands.length, { runner: action.runner })}</small></div>
                        {last && <button className="run-history" onClick={() => void openRun(last)}>#{last.id} {stateLabel(last.status)}</button>}
                        <button
                          aria-label={t("actions.run_2", { name: action.name })}
                          disabled={Boolean(catalog.error || catalog.dirty_paths.length)}
                          onClick={() => setConfirm({ project, catalog, action })}
                        >{t("actions.run")}</button>
                      </div>
                    )
                  })}
                  {catalog && !catalog.actions.length && !catalog.error && <p className="empty">{t("actions.no_actions_declared")}</p>}
                  {!catalog && <p className="empty">{t("actions.reading_carlo_actions_yaml")}</p>}
                </div>
              </article>
            )
          })}
          {!projects.length && <p className="empty">{t("actions.create_a_project_to_expose_its_actions")}</p>}
        </div>
        {!!runs.length && <section className="run-history-list"><h2>{t("actions.recent_runs")}</h2>{runs.map((run) => (
          <button key={run.id} onClick={() => void openRun(run)}><b>#{run.id}</b><span>{run.action_name}</span><em>{stateLabel(run.status)}</em></button>
        ))}</section>}
      </section>

      {selected && <aside className="task-detail action-detail" aria-label={t("actions.run_details", { id: selected.id })}>
        <header><div><span className="task-id">{tr("actions.run_3", { id: selected.id })}</span><h2>{selected.action_name}</h2></div><button className="close" onClick={() => setSelected(null)} aria-label={t("actions.close_run_detail")}>{t("app.message")}</button></header>
        <p className="detail-stage">{stateLabel(selected.status)} · {stateLabel(selected.internal_stage)}</p>
        <section className="git-evidence"><h3>{t("actions.execution_evidence")}</h3><dl>
          <dt>{t("actions.commit")}</dt><dd>{selected.commit_sha}</dd><dt>{t("app.branch")}</dt><dd>{selected.branch_name || t("actions.detached")}</dd><dt>{t("actions.runner")}</dt><dd>{selected.runner_name}</dd><dt>{t("actions.environment")}</dt><dd>{selected.env_file || t("actions.none")}</dd>
        </dl></section>
        <section><h3>{t("actions.steps")}</h3>{selected.steps.map((step) => <p className="action-step" key={step.position}><b>{step.position}</b><code>{step.command}</code><span>{stateLabel(step.status)}</span></p>)}</section>
        <section><h3>{t("actions.console")}</h3><pre className="action-console" aria-live="polite">{consoleText || t("actions.waiting_for_output")}</pre></section>
        {(selected.status === 'queued' || selected.status === 'running') && <footer><button className="danger" onClick={() => void cancelRun()}>{t("actions.kill_run_2")}</button></footer>}
      </aside>}

      {confirm && <div className="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="confirm-run-title">
        <section className="modal-panel"><header><div><span>{t("actions.confirm")}</span><h2 id="confirm-run-title">{tr("actions.run_2", { name: confirm.action.name })}</h2></div><button className="close" onClick={() => setConfirm(null)} aria-label={t("actions.close_confirmation")}>{t("app.message")}</button></header>
          <dl><dt>{t("app.project")}</dt><dd>{confirm.project.name}</dd><dt>{t("actions.commit")}</dt><dd>{confirm.catalog.commit_sha}</dd><dt>{t("actions.runner")}</dt><dd>{confirm.action.runner}</dd><dt>{t("actions.environment")}</dt><dd>{confirm.action.env_file || t("actions.none")}</dd></dl>
          <ol>{confirm.action.commands.map((command) => <li key={command}><code>{command}</code></li>)}</ol>
          <footer><button onClick={() => setConfirm(null)}>{t("app.cancel")}</button><button className="primary" onClick={() => void queueRun()}>{t("actions.queue_run")}</button></footer>
        </section>
      </div>}

      {runnersOpen && <RunnerDialog api={api} runners={runners} close={() => setRunnersOpen(false)} reload={load} setError={setError} />}
    </main>
  )
}

function RunnerDialog({ api, runners, close, reload, setError }: {
  api: Api; runners: Runner[]; close: () => void; reload: () => Promise<void>; setError: (message: string) => void
}) {
  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    try {
      await api.createRunner({
        name: String(data.get('name')), type: 'ssh', host: String(data.get('host')),
        port: Number(data.get('port')), username: String(data.get('username')),
        identity_file: String(data.get('identity_file')), workspace_root: String(data.get('workspace_root')),
      })
      event.currentTarget.reset()
      await reload()
    } catch (cause) { setError(cause instanceof Error ? cause.message : t("actions.could_not_create_runner")) }
  }

  async function apply(action: () => Promise<Runner>) {
    try { await action(); await reload() } catch (cause) { setError(cause instanceof Error ? cause.message : t("actions.runner_action_failed")) }
  }

  return <div className="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="runners-title"><section className="modal-panel runner-panel">
    <header><div><span>{t("actions.execution_hosts")}</span><h2 id="runners-title">{t("actions.runners")}</h2></div><button className="close" onClick={close} aria-label={t("actions.close_runners")}>{t("app.message")}</button></header>
    <div className="runner-list">{runners.map((runner) => <article key={runner.name}><div><strong>{runner.name}</strong><small>{runner.type === 'local' ? t("actions.this_host") : t("actions.message", { username: runner.username, host: runner.host, port: runner.port })}</small></div>
      {runner.fingerprint && <code>{runner.fingerprint}</code>}
      {runner.id && <div className="runner-actions">
        {!runner.last_checked_at && runner.fingerprint && <button onClick={() => void apply(() => api.trustRunner(runner.id!, runner.fingerprint!))}>{t("actions.trust")}</button>}
        <button onClick={() => void apply(() => api.testRunner(runner.id!))}>{t("app.test")}</button>
        <button onClick={() => void apply(() => api.updateRunner(runner.id!, { enabled: !runner.enabled }))}>{runner.enabled ? t("settings.disable") : t("settings.enable")}</button>
      </div>}
    </article>)}</div>
    <form className="runner-form" onSubmit={create}><h3>{t("actions.add_ssh_runner")}</h3>
      <label>{tr("app.name", { value: <input name="name" required /> })}</label><label>{tr("actions.host", { value: <input name="host" required /> })}</label><label>{tr("actions.port", { value: <input name="port" type="number" defaultValue="22" required /> })}</label>
      <label>{tr("actions.user", { value: <input name="username" required /> })}</label><label>{tr("actions.private_key_path", { value: <input name="identity_file" required /> })}</label><label>{tr("actions.workspace_root", { value: <input name="workspace_root" defaultValue="carlo-projects" required /> })}</label>
      <button className="primary" type="submit">{t("actions.scan_host")}</button>
    </form>
  </section></div>
}

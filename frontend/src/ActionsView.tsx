import { t, tr, p, stateLabel, useLocale } from './i18n'
import { FormEvent, useCallback, useEffect, useRef, useState } from 'react'

import { PipelineDialog } from './PipelineDialog'
import type { PipelinePreview, PipelineRequest, ActionCatalog, ActionDefinition, ActionRun, Api, Event, Project, Runner } from './api'

export function ActionsView({ api, projects, event, setError, openReview }: {
  openReview?: (id: number) => void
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
  const activeRun = useRef<number | null>(null)
  const [configure, setConfigure] = useState<Project | null>()
  const [preview, setPreview] = useState<PipelinePreview>()
  const [starting, setStarting] = useState(false)
  const pipeline = selected?.definition.pipeline
  function review(id: number, input: PipelineRequest = {environment: 'test'}) {
    api.previewPipeline(id, input).then(setPreview).catch(e => setError(e.message))
  }

  async function start() {
    if (!preview || starting) return
    setStarting(true)
    const {project_id, token, pipeline: {source, workflow}} = preview
    try {
      const run = await api.runPipeline(project_id, {source, workflow, token, environment: workflow ? undefined : source ? 'prod' : 'test', confirm_production: source ? true : undefined})
      setPreview(undefined)
      await openRun(run)
      await load()
    } catch (e) {
      setPreview(undefined)
      setError(e instanceof Error ? e.message : String(e))
    } finally { setStarting(false) }
  }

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
    activeRun.current = run.id
    const [fresh, chunk] = await Promise.all([api.getActionRun(run.id), api.getActionConsole(run.id, 0)])
    if (activeRun.current !== run.id) return
    setSelected(fresh)
    setConsoleText(chunk.text)
    consoleOffset.current = chunk.next_offset
  }, [api])

  const readOutput = useCallback(async (id: number) => {
    while (activeRun.current === id) {
      const offset = consoleOffset.current
      const chunk = await api.getActionConsole(id, offset)
      if (activeRun.current !== id || consoleOffset.current !== offset || chunk.next_offset <= offset) return
      setConsoleText(current => current + chunk.text)
      consoleOffset.current = chunk.next_offset
      if (chunk.eof) return
    }
  }, [api])

  useEffect(() => {
    if (selected && consoleOffset.current < selected.log_offset) {
      void readOutput(selected.id).catch(e => setError(e.message))
    }
  }, [selected, readOutput, setError])

  useEffect(() => { void load() }, [load])

  useEffect(() => {
    if (!event?.type.startsWith('action.')) return
    if (event.type === 'action.output_available') {
      if (!selected || Number(event.payload.run_id) !== selected.id) return
      void readOutput(selected.id).catch(e => setError(e.message))
      return
    }
    const id = Number(event.payload.run_id)
    if (event.type !== 'action.step_started') void load()
    if (event.type === 'action.step_started' || selected?.id === id) {
      void api.getActionRun(id).then(fresh => {
        if (activeRun.current === id) setSelected(fresh)
        setRuns(current => current.map(item => item.id === id ? fresh : item))
      }).catch(e => setError(e.message))
    }
  }, [api, event, load, selected?.id, readOutput, setError])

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
          <div className="runner-actions"><button onClick={() => setConfigure(null)}>{t('ci.resources')}</button>
          <button onClick={() => setRunnersOpen(true)}>{t("actions.manage_runners")}</button></div>
        </header>
        <p className="actions-integration-help">{t('actions.integration_help')}</p>
        <div className="project-action-grid">
          {projects.map((project) => {
            const catalog = catalogs[project.id]
            const latest = runs.find(r => r.project_id === project.id && r.definition.pipeline?.environment === 'test')
            return (
              <article className="project-action-card" key={project.id}>
                <header><div><span>{project.key}</span><h2>{project.name}</h2></div><code>{catalog?.commit_sha?.slice(0, 8) || '—'}</code></header>
                <ol className="ci-stages">
                  {['checks', 'buildPush', 'deploy', 'rollout'].map((key, index) => {
                    const status = latest?.steps[index]?.status || 'pending'
                    return <li key={key} className={status}>
                      <b aria-hidden="true">{status === 'succeeded' ? '✓' : status === 'failed' ? '!' : index + 1}</b>
                      {t('ci.' + key)}<small>{latest ? stateLabel(status) : ''}</small>
                    </li>
                  })}
                </ol>
                <div className="ci-controls">
                  {latest && <button className="ci-last" onClick={() => void openRun(latest)}>#{latest.id} · {latest.commit_sha.slice(0, 8)} · {latest.definition.pipeline?.namespace}</button>}
                  <button onClick={() => setConfigure(project)}>{t('ci.settings')}</button>
                  <button onClick={() => review(project.id)}>{t('ci.test')}</button>
                </div>
                {catalog?.workflows?.map(workflow => <div className="action-row" key={workflow}>
                  <span className="status-rail idle" /><strong>{workflow.replace('.github/workflows/', '')}</strong>
                  <button aria-label={t('actions.run_2', {name: workflow})} onClick={() => review(project.id, {workflow})}>{t('actions.run')}</button>
                </div>)}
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
                  {catalog && !catalog.actions.length && !catalog.workflows?.length && !catalog.error && <p className="empty">{t("actions.no_actions_declared")}</p>}
                  {!catalog && <p className="empty">{t("actions.reading_carlo_actions_yaml")}</p>}
                </div>
              </article>
            )
          })}
          {!projects.length && <p className="empty">{t("actions.create_a_project_to_expose_its_actions")}</p>}
        </div>
        {!!runs.length && <section className="run-history-list"><h2>{t("actions.recent_runs")}</h2>{runs.map((run) => (
          <button key={run.id} onClick={() => void openRun(run)}><b>#{run.id}</b><span>{run.action_name}</span><em className={run.status}>{stateLabel(run.status)}</em></button>
        ))}</section>}
      </section>

      {selected && <aside className="task-detail action-detail" aria-label={t("actions.run_details", { id: selected.id })}>
        <header><div><span className="task-id">{tr("actions.run_3", { id: selected.id })}</span><h2>{selected.action_name}</h2></div><button className="close" onClick={() => { activeRun.current = null; setSelected(null) }} aria-label={t("actions.close_run_detail")}>{t("app.message")}</button></header>
        <p className="detail-stage">{stateLabel(selected.status)} · {stateLabel(selected.internal_stage)}</p>
        <section className="git-evidence"><h3>{t("actions.execution_evidence")}</h3><dl>
          <dt>{t("actions.commit")}</dt><dd>{selected.commit_sha}</dd><dt>{t("app.branch")}</dt><dd>{selected.branch_name || t("actions.detached")}</dd><dt>{t("actions.runner")}</dt><dd>{selected.runner_name}</dd><dt>{t("actions.environment")}</dt><dd>{pipeline?.namespace || selected.env_file || t('actions.none')}</dd>
        </dl></section>
        {pipeline && <section className="ci-evidence">
          <h3>{pipeline.workflow || t('ci.image')}</h3>
          {pipeline.task_id && <p>{pipeline.task_id}</p>}
          {selected.started_at && selected.finished_at && <p>{t('ci.duration', {seconds: ((Date.parse(selected.finished_at) - Date.parse(selected.started_at)) / 1000).toFixed(1)})}</p>}
          {pipeline.image && <code>{pipeline.image}</code>}
          {pipeline.verified && <p>{t('ci.verified')}</p>}
          {pipeline.source && <p>{t('ci.source', {id: pipeline.source})}</p>}
          {pipeline.jobs?.map(job => <details key={job.name}><summary>{job.name} · {stateLabel(job.result)}</summary>
            {job.steps.map((step, index) => <p key={index}>{step.name} · {stateLabel(step.result)} · {t('ci.ms', {value: step.ms})}</p>)}
          </details>)}
          {pipeline.artifacts?.map(file => <p key={file}><code>{file}</code></p>)}
          {pipeline.review_id && openReview && <button onClick={() => openReview(pipeline.review_id!)}>{t('ci.review')}</button>}
          {pipeline.environment === 'test' && pipeline.verified && selected.status === 'succeeded' &&
            <button onClick={() => review(selected.project_id, {source: selected.id})}>{t('ci.promote')}</button>}
        </section>}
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

      {configure !== undefined && <PipelineDialog api={api} project={configure} close={() => setConfigure(undefined)} />}
      {preview && <div className="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="ci-preview" onKeyDown={e => { if (!starting && e.key === 'Escape') setPreview(undefined) }}>
        <section className="modal-panel">
          <header><h2 id="ci-preview">{preview.pipeline.workflow || t('ci.' + preview.pipeline.environment)}</h2></header>
          <dl>
            <dt>{t('app.project')}</dt><dd>{projects.find(p => p.id === preview.project_id)?.name}</dd>
            {preview.pipeline.source && <><dt>{t('ci.origin')}</dt><dd>{t('ci.source', {id: preview.pipeline.source})}</dd></>}
            <dt>{t('actions.commit')}</dt><dd>{preview.commit}</dd>
            {preview.pipeline.namespace && <><dt>{t('ci.namespace')}</dt><dd>{preview.pipeline.namespace}</dd></>}
            {preview.pipeline.image && <><dt>{t('ci.image')}</dt><dd>{preview.pipeline.image}</dd></>}
            <dt>{t('ci.resources')}</dt><dd>{Object.entries(preview.pipeline.resources).map(([key, item]) =>
              <div key={key}>{preview.pipeline.workflow ? item.name : t('ci.' + key) + ' · ' + item.name}</div>)}</dd>
          </dl>
          {preview.pipeline.source && <p className="ci-promote-note">{t('ci.noBuild')}</p>}
          {preview.pipeline.workflow && <p className="action-warning">{t('ci.trust')}</p>}
          <footer><button autoFocus onClick={() => setPreview(undefined)} disabled={starting}>{t('app.cancel')}</button>
            <button className={preview.pipeline.source ? 'danger' : 'primary'} onClick={() => void start()} disabled={starting}>
              {preview.pipeline.source ? t('ci.confirm') : t('actions.queue_run')}
            </button></footer>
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

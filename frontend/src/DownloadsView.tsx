import { type FormEvent, useEffect, useRef, useState } from 'react'
import type { Api, DownloadArtifact, Event, Project, Task } from './api'
import { date, getLocale, t, useLocale } from './i18n'
import { CarloDownloads } from './CarloDownloads'

export function DownloadsView({ api, projects, tasks = [], event }: { api: Api; projects: Project[]; tasks?: Task[]; event: Event | null }) {
  useLocale()
  const [projectId, setProjectId] = useState<number>()
  const [taskId, setTaskId] = useState(() => new URLSearchParams(window.location.search).get('task') || '')
  const [items, setItems] = useState<DownloadArtifact[]>([])
  const [next, setNext] = useState<number | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const generation = useRef(0)
  const [refresh, setRefresh] = useState(0)
  const [importProject, setImportProject] = useState('')
  const [importing, setImporting] = useState(false)
  const published = event?.type === 'delivery.published' ? event.sequence : null
  const lastPublished = useRef<number | null>(null)
  useEffect(() => {
    if (published && published !== lastPublished.current) {
      lastPublished.current = published
      setRefresh(current => current + 1)
    }
  }, [published])

  useEffect(() => {
    void load()
    return () => { generation.current++ }
  }, [api, projectId, taskId, refresh])

  async function load(before?: number) {
    const current = ++generation.current
    setLoading(true)
    setError('')
    if (!before) { setItems([]); setNext(null) }
    try {
      const page = await api.listDownloads(projectId, taskId || undefined, before)
      if (current !== generation.current) return
      setItems(previous => before ? [...previous, ...page.items] : page.items)
      setNext(page.next_before)
    } catch (cause) {
      if (current === generation.current) setError(cause instanceof Error ? cause.message : t('downloads.load_failed'))
    } finally {
      if (current === generation.current) setLoading(false)
    }
  }

  async function importFile(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const data = new FormData(form)
    setImporting(true)
    setError('')
    try {
      await api.importDownload(Number(importProject), {
        task_id: String(data.get('task_id')), path: String(data.get('path')),
        label: String(data.get('label')), instructions: String(data.get('instructions')),
      })
      setProjectId(Number(importProject))
      setTaskId('')
      setRefresh(current => current + 1)
      form.reset()
      setImportProject('')
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t('downloads.import_failed'))
    } finally { setImporting(false) }
  }

  return <main className="downloads-page">
    <header className="downloads-header">
      <div><h1>{t('downloads.title')}</h1><p>{t('downloads.description')}</p></div>
      <button disabled={loading} onClick={() => setRefresh(current => current + 1)}>{t('downloads.refresh')}</button>
    </header>
    <CarloDownloads api={api} refresh={refresh} />
    <div className="downloads-filters">
      <label>{t('downloads.filter_project')}<select value={projectId || ''} onChange={event => setProjectId(Number(event.target.value) || undefined)}>
        <option value="">{t('downloads.all_projects')}</option>
        {projects.map(project => <option key={project.id} value={project.id}>{project.name}</option>)}
      </select></label>
      {taskId && <button onClick={() => setTaskId('')}>{t('downloads.clear_task', { task: taskId })}</button>}
    </div>
    <details className="download-import"><summary>{t('downloads.import_title')}</summary>
      <p>{t('downloads.import_help')}</p>
      <form aria-label={t('downloads.import_title')} onSubmit={importFile}>
        <label>{t('downloads.project')}<select required value={importProject} onChange={event => setImportProject(event.target.value)}>
          <option value="">{t('downloads.select_project')}</option>
          {projects.map(project => <option key={project.id} value={project.id}>{project.name}</option>)}
        </select></label>
        <label>{t('downloads.task')}<select required name="task_id" key={importProject}>
          <option value="">{t('downloads.select_task')}</option>
          {tasks.filter(task => task.project_id === Number(importProject)).map(task => <option key={task.id} value={task.id}>{task.id} · {task.title}</option>)}
        </select></label>
        <label>{t('downloads.path')}<input required name="path" /></label>
        <label>{t('downloads.label')}<input name="label" /></label>
        <label className="download-import-instructions">{t('downloads.usage')}<textarea name="instructions" rows={2} /></label>
        <button disabled={importing} type="submit">{t(importing ? 'downloads.importing' : 'downloads.archive')}</button>
      </form>
    </details>
    {error && <p role="alert" className="error-banner">{error}</p>}
    {loading && <p role="status">{t('downloads.loading')}</p>}
    {!loading && !error && !items.length && <div className="downloads-empty"><h2>{t('downloads.empty')}</h2><p>{t('downloads.empty_help')}</p></div>}
    <div className="downloads-list" aria-label={t('downloads.title')} aria-busy={loading}>
      {items.map(item => <article className="download-row" key={`${item.delivery_id}/${item.id}`}>
        <div className="download-project"><strong>{item.project_key}</strong><span>{item.project_name}</span></div>
        <div className="download-file"><h2>{item.label}</h2><code>{item.name}</code>
          <small className="download-provenance">{t(item.verified ? 'downloads.verified' : 'downloads.imported')}</small>
          <details><summary>{t('downloads.instructions')}</summary><p>{item.instructions}</p><small>{t('downloads.checksum', { hash: item.sha256 })}</small></details>
        </div>
        <div className="download-version"><a href={`/?task=${encodeURIComponent(item.task_id)}`}>{item.task_id}</a>{item.commit_sha && <code title={item.commit_sha}>{item.commit_sha.slice(0, 8)}</code>}<time dateTime={item.created_at}>{date(item.created_at)}</time></div>
        <span className="download-size">{new Intl.NumberFormat(getLocale(), { style: 'unit', unit: item.size_bytes >= 1e6 ? 'megabyte' : item.size_bytes >= 1e3 ? 'kilobyte' : 'byte', maximumFractionDigits: 1 }).format(item.size_bytes / (item.size_bytes >= 1e6 ? 1e6 : item.size_bytes >= 1e3 ? 1e3 : 1))}</span>
        <a className="download-link" href={item.url} download={item.name}>{t('downloads.download')}</a>
      </article>)}
    </div>
    {next !== null && <button disabled={loading} onClick={() => void load(next)}>{t('downloads.more')}</button>}
  </main>
}

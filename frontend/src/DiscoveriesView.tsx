import { t, tr, p, stateLabel, useLocale } from './i18n'
import { FormEvent, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import Markdown from 'react-markdown'

import type { Api, Discovery, DiscoveryProposal, Event, Project } from './api'

export function DiscoveriesView({ api, projects, event, connected, setError, openDiscoveryId, onOpenedDiscovery }: {
  api: Api
  projects: Project[]
  event: Event | null
  connected?: boolean
  setError: (message: string) => void
  openDiscoveryId?: number | null
  onOpenedDiscovery?: () => void
}) {
  useLocale()
  const [items, setItems] = useState<Discovery[]>([])
  const [selected, setSelected] = useState<Discovery | null>(null)
  const [creating, setCreating] = useState(false)
  const [contextOpen, setContextOpen] = useState(false)
  const [stream, setStream] = useState('')
  const [activity, setActivity] = useState('')
  const fileRef = useRef<HTMLInputElement>(null)
  const [attachments, setAttachments] = useState<File[]>([])
  const [sending, setSending] = useState(false)
  const [stopping, setStopping] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [refreshError, setRefreshError] = useState('')
  const selectedRef = useRef(selected)
  selectedRef.current = selected
  const selectionVersion = useRef(0)
  const mounted = useRef(false)
  const refreshInFlight = useRef<Promise<void> | null>(null)
  const refreshPending = useRef(false)
  const refreshTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const messagesRef = useRef<HTMLDivElement>(null)
  const followLatest = useRef(true)
  const reportError = useCallback((cause: unknown) => setError(cause instanceof Error ? cause.message : String(cause)), [setError])
  useEffect(() => setConfirmDelete(false), [selected?.id])
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false; clearTimeout(refreshTimer.current) }
  }, [])

  const refresh = useCallback((): Promise<void> => {
    if (refreshInFlight.current) {
      refreshPending.current = true
      return refreshInFlight.current
    }
    const load = async () => {
      do {
        refreshPending.current = false
        const current = selectedRef.current
        const version = selectionVersion.current
        const [discoveries, detail] = await Promise.all([
          api.listDiscoveries(), current ? api.getDiscovery(current.id) : Promise.resolve(null),
        ])
        if (!mounted.current) return
        setItems(discoveries)
        if (detail && version === selectionVersion.current && selectedRef.current?.id === detail.id) setSelected(detail)
        setRefreshError('')
      } while (refreshPending.current)
    }
    const pending = load().finally(() => { refreshInFlight.current = null })
    refreshInFlight.current = pending
    return pending
  }, [api])
  const sync = useCallback(() => {
    void refresh().catch((cause) => {
      if (mounted.current) setRefreshError(cause instanceof Error ? cause.message : String(cause))
    })
  }, [refresh])

  useEffect(() => { sync() }, [sync, connected])
  useEffect(() => {
    if (!event?.discovery_id || !event.type.startsWith('discovery.') ||
        event.type === 'discovery.message.delta' || event.type.startsWith('discovery.tool.')) return
    clearTimeout(refreshTimer.current)
    refreshTimer.current = setTimeout(sync, 200)
  }, [event, sync])
  useEffect(() => {
    if (openDiscoveryId == null) return
    void open(openDiscoveryId).finally(() => onOpenedDiscovery?.())
  }, [openDiscoveryId])
  useLayoutEffect(() => { followLatest.current = true }, [selected?.id])
  useLayoutEffect(() => {
    if (followLatest.current && messagesRef.current) messagesRef.current.scrollTop = messagesRef.current.scrollHeight
  }, [selected?.id, selected?.messages?.length, stream])
  useEffect(() => {
    if (!selected || event?.discovery_id !== selected.id) return
    if (event.type === 'discovery.message.delta' && typeof event.payload.delta === 'string') {
      setStream((value) => value + event.payload.delta)
      setActivity(t("discovery.pi_is_drafting_a_response"))
    } else if (event.type === 'discovery.tool.started') {
      const tool = String(event.payload.tool || 'Tool')
      const detail = String(event.payload.detail || '')
      setActivity(`${tool}${detail ? ` · ${detail}` : ''}`)
    } else if (event.type === 'discovery.tool.completed') {
      setActivity(`${String(event.payload.tool || 'Tool')} ${event.payload.failed ? 'failed' : 'completed'}`)
    } else if (event.type === 'discovery.turn.started') {
      setActivity(t("discovery.pi_is_starting_the_repository_session"))
    } else if (event.type === 'discovery.response.completed') {
      setStream('')
      setActivity(t("discovery.pi_is_preparing_the_plan"))
    } else if (event.type === 'discovery.turn.completed' || event.type === 'discovery.turn.interrupted' || event.type === 'discovery.turn.failed') {
      setStream('')
      setActivity('')
    }
  }, [event?.sequence, selected?.id])

  const [deployTest, setDeployTest] = useState(false)
  useEffect(() => setDeployTest(false), [selected?.id])
  const deployChoice = <label className="ci-choice"><input type="checkbox" checked={deployTest} onChange={event => setDeployTest(event.target.checked)} />{t('ci.optInEach')}</label>

  async function createTasks(discoveryId: number, proposalIds?: string[]) {
    try {
      if (deployTest) await api.createDiscoveryTasks(discoveryId, proposalIds, true)
      else await api.createDiscoveryTasks(discoveryId, proposalIds)
      setDeployTest(false)
    } catch (error) {
      reportError(error)
    } finally {
      sync()
    }
  }

  async function open(id: number) {
    const version = ++selectionVersion.current
    try {
      const discovery = await api.getDiscovery(id)
      if (!mounted.current || version !== selectionVersion.current) return
      setStream('')
      setActivity('')
      setAttachments([])
      setSelected(discovery)
      setRefreshError('')
    } catch (error) { if (version === selectionVersion.current) reportError(error) }
  }

  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    try {
      const title = String(data.get('title')).trim()
      const discovery = await api.createDiscovery({ project_id: Number(data.get('project_id')), title: title || undefined, message: String(data.get('message')) })
      setCreating(false)
      selectionVersion.current += 1
      setSelected(discovery)
      sync()
    } catch (error) { reportError(error) }
  }

  async function deleteSelected() {
    if (!selected) return
    try {
      await api.deleteDiscovery(selected.id)
      selectionVersion.current += 1
      setSelected(null)
      setConfirmDelete(false)
      setItems(await api.listDiscoveries())
    } catch (error) { reportError(error) }
  }

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!selected || busy || sending) return
    const form = event.currentTarget
    const id = selected.id
    const version = selectionVersion.current
    const content = String(new FormData(form).get('message')).trim()
    if (!content && !attachments.length) return
    try {
      setSending(true)
      const updated = await (attachments.length
        ? api.sendDiscoveryMessage(id, content, attachments)
        : api.sendDiscoveryMessage(id, content))
      if (mounted.current && version === selectionVersion.current && selectedRef.current?.id === id) {
        selectionVersion.current += 1
        setSelected(updated)
        form.reset()
        setAttachments([])
      }
      sync()
    } catch (error) { reportError(error) } finally { setSending(false) }
  }

  async function stop() {
    if (!selected || stopping) return
    const id = selected.id
    try {
      setStopping(true)
      const updated = await api.stopDiscovery(id)
      if (selectedRef.current?.id === id) { selectionVersion.current += 1; setSelected(updated) }
    } catch (error) { reportError(error) } finally { setStopping(false) }
  }

  function attach(files: FileList | null) {
    const incoming = Array.from(files || [])
    if (attachments.length + incoming.length > 10) {
      setError(t("discovery.puoi_allegare_al_massimo_10_file"))
      return
    }
    const allowed = /\.(json|ya?ml|png|jpe?g|gif|webp|heic|heif)$/i
    const invalid = incoming.find((file) => !allowed.test(file.name) || file.size > 20 * 1024 * 1024)
    if (invalid) {
      setError(t("discovery.formato_non_supportato_o_file_oltre_20_mb", { name: invalid.name }))
      return
    }
    setAttachments((current) => [...current, ...incoming])
  }

  const state = selected?.state
  const busy = selected?.current_turn?.status === 'QUEUED' || selected?.current_turn?.status === 'RUNNING'
  const pendingProposals = state?.task_proposals?.filter((proposal) => !proposal.created_task_id) || []
  const allProposalsReady = pendingProposals.length > 0 && pendingProposals.every(proposalReady)
  const fixProposal = state?.fix_proposal
  const fixReady = Boolean(fixProposal?.action && (fixProposal.package || fixProposal.packages?.length) && !fixProposal.validation_error)
  const connectionError = refreshError && <p className="discovery-refresh-error" role="status">{tr("discovery.aggiornamento_non_riuscito", { refreshError: refreshError, value: <button onClick={sync}>{t("discovery.riprova")}</button> })}</p>
  return <main className={`discoveries-page${selected ? ' conversation-open' : ''}`}>
    <aside className="discovery-list">
      <header><div><span>{t("discovery.understand")}</span><h1>{t("app.discoveries")}</h1></div><button onClick={() => setCreating(true)}>{t("discovery.new")}</button></header>
      {!selected && connectionError}
      {items.map((item) => <button className={selected?.id === item.id ? 'active' : ''} key={item.id} onClick={() => void open(item.id)}>
        <span>{projects.find((project) => project.id === item.project_id)?.key || t("discovery.project")} · {stateLabel(item.status)}{item.task_id ? t("discovery.fix", { task_id: item.task_id }) : ''}</span>
        <strong>{item.title}</strong>
        <small>{item.state.summary || t("discovery.conversation_ready")}</small>
      </button>)}
      {!items.length && <p className="empty">{t("discovery.start_a_discovery_to_understand_a_project_before")}</p>}
    </aside>

    {selected ? <section className="discovery-chat">
      <header>
        <button className="mobile-back" onClick={() => { selectionVersion.current += 1; setSelected(null) }} aria-label={t("discovery.back_to_discoveries")}>←</button>
        <div><span>{stateLabel(selected.status)}{selected.task_id ? t("discovery.fix", { task_id: selected.task_id }) : ''}</span><h2>{selected.title}</h2></div>
        <button onClick={() => setContextOpen(true)}>{t("discovery.context")}</button>
      </header>
      <div className="message-stream" ref={messagesRef} onScroll={(event) => {
        const node = event.currentTarget
        followLatest.current = node.scrollHeight - node.clientHeight - node.scrollTop < 80
      }}>
        {connectionError}
        {selected.messages?.map((message) => message.role === 'tool' ?
          <details className="tool-message" key={message.id}><summary>{String(message.metadata?.tool || t("discovery.command_output"))}</summary><pre>{message.content}</pre></details> :
          message.role === 'system' ?
          <article className="chat-message system" key={message.id}><span>{t("discovery.errore")}</span><Markdown>{message.content}</Markdown></article> :
          <article className={`chat-message ${message.role}`} key={message.id}>
            <span>{message.role === 'user' ? t("discovery.you") : t("app.carlo")}</span>
            <Markdown>{message.content}</Markdown>
            {typeof message.metadata?.image_name === 'string' && <img className="chat-screenshot" src={`/api/discoveries/${selected.id}/screenshots/${encodeURIComponent(message.metadata.image_name)}`} alt={t("discovery.screenshot_allegato")} />}
            {messageAttachments(message.metadata).map((attachment) => attachment.kind === 'image'
              ? <img key={attachment.stored_name} className="chat-screenshot" src={`/api/discoveries/${selected.id}/attachments/${encodeURIComponent(attachment.stored_name)}`} alt={attachment.name} />
              : <a key={attachment.stored_name} className="chat-attachment" href={`/api/discoveries/${selected.id}/attachments/${encodeURIComponent(attachment.stored_name)}`} download={attachment.name}>📄 {attachment.name}</a>)}
          </article>)}
        {stream && <article className="chat-message assistant streaming"><span>{t("app.carlo")}</span><Markdown>{stream}</Markdown></article>}
        {busy && <div className="thinking" role="status" aria-live="polite"><i />{stopping || selected.current_turn?.cancel_requested_at ? t("discovery.stopping_pi") : activity || t("discovery.pi_is_exploring_the_repository")}</div>}
        {!!pendingProposals.length && <section className="discovery-actions" aria-label={t("discovery.ready_task_actions")}>
          <span>{t("discovery.proposed_tasks")}</span>
          <h3>{p('discovery.parents_count', pendingProposals.length)}</h3>
          {deployChoice}
          {pendingProposals.map((proposal) => <article className="proposal-tree" key={proposal.id}>
            <ProposalTree proposal={proposal} proposals={state?.task_proposals || []} planning={busy} />
            <button disabled={!proposalReady(proposal) || !(proposal.depends_on || []).every((id) => state?.task_proposals?.find((item) => item.id === id)?.created_task_id)} onClick={() => void createTasks(selected.id, [proposal.id])}>{t("app.create_task")}</button>
          </article>)}
          <button className="create-all" disabled={!allProposalsReady} onClick={() => void createTasks(selected.id)}>{t("discovery.create_all_ready_tasks")}</button>
        </section>}
        {fixProposal && <section className="discovery-actions" aria-label={t("discovery.fix_proposal")}>
          <span>{t("discovery.proposta_di_correzione")}</span>
          <h3>{fixProposal.action === 'revise_parent' ? t("discovery.ristruttura_il_task_padre") : t("discovery.rivedi_questo_task")}</h3>
          <p>{fixProposal.summary}</p>
          {fixProposal.validation_error && <p className="proposal-error">⚠️ {fixProposal.validation_error}</p>}
          <button className="create-all" disabled={!fixReady} onClick={() => void api.applyDiscoveryFix(selected.id).then(sync).catch(reportError)}>{t("discovery.applica_e_riprendi")}</button>
        </section>}
      </div>
      {selected.status === 'OPEN' ? <form className="chat-composer" key={selected.id} onSubmit={send}>
        <input ref={fileRef} type="file" multiple accept=".json,.yaml,.yml,image/png,image/jpeg,image/gif,image/webp,image/heic,image/heif" className="composer-file" aria-label={t("discovery.allega_file")} onChange={(event) => { attach(event.currentTarget.files); event.currentTarget.value = '' }} />
        <button type="button" className="attach" onClick={() => fileRef.current?.click()} disabled={sending} aria-label={t("discovery.scegli_allegati")}>📎</button>
        <div className="composer-input">
          {!!attachments.length && <div className="composer-attachments">{attachments.map((file, index) => <DraftAttachment file={file} key={`${file.name}-${file.lastModified}-${index}`} onRemove={() => setAttachments((current) => current.filter((_, item) => item !== index))} />)}</div>}
          <label><span>{t("discovery.message")}</span><textarea aria-label={t("discovery.message")} name="message" rows={2} placeholder={t("discovery.continue_the_discovery")} /></label>
        </div>
        {busy ? <button type="button" className="stop-reasoning" aria-label={t("discovery.stop_reasoning")} title={t("discovery.interrompi_pi")} disabled={stopping || !!selected.current_turn?.cancel_requested_at} onClick={() => void stop()}><span aria-hidden="true">■</span></button> : <button type="submit" disabled={sending}>{sending ? '…' : t("discovery.send")}</button>}
      </form> : <p className="closed-note">{t("discovery.this_discovery_is_closed_and_read_only")}</p>}
    </section> : <section className="discovery-welcome"><span>{t("discovery.discovery")}</span><h2>{t("discovery.understand_the_project_together")}</h2><p>{t("discovery.explore_code_run_diagnostics_capture_decisions_then_create")}</p><button onClick={() => setCreating(true)} disabled={!projects.length}>{t("discovery.start_a_discovery")}</button></section>}

    {selected && <aside className={contextOpen ? 'discovery-context open' : 'discovery-context'}>
      <header><div><span>{t("discovery.evidence")}</span><h2>{t("discovery.context")}</h2></div><button onClick={() => setContextOpen(false)} aria-label={t("discovery.close_context")}>{t("app.message")}</button></header>
      <Context title={t("discovery.summary")} values={state?.summary ? [state.summary] : []} />
      <Context title={t("discovery.findings")} values={state?.findings || []} />
      <Context title={t("discovery.decisions")} values={state?.decisions || []} />
      <Context title={t("discovery.open_questions")} values={state?.unresolved_questions || []} />
      <Context title={t("discovery.files_explored")} values={state?.inspected_resources || []} code />
      <Context title={t("discovery.commands")} values={state?.commands || []} code />
      {!!state?.task_proposals?.length && <section><h3>{t("discovery.proposed_tasks_2")}</h3>{!!pendingProposals.length && deployChoice}{state.task_proposals.map((proposal) => <article className="proposal" key={proposal.id}>
        {proposal.created_task_id ? <><strong>{proposal.title}</strong><span className="proposal-state">{tr("discovery.created", { created_task_id: proposal.created_task_id })}</span></> : <>
          <details>
            <summary><strong>{proposal.title}</strong><span className="proposal-state">{proposal.planning_error ? t("discovery.plan_failed") : proposal.validation_error ? t("discovery.needs_a_fix") : proposalReady(proposal) ? t("discovery.plan_ready") : busy ? t("discovery.planning_in_carlo") : t("discovery.plan_pending")}</span></summary>
            {proposal.validation_error && <p className="proposal-error">⚠️ {proposal.validation_error}</p>}
            {proposalReady(proposal) && <div className="proposal-plan"><h4>{t("app.brief")}</h4><Markdown>{proposal.plan_draft?.brief_markdown}</Markdown><h4>{t("app.plan")}</h4><Markdown>{proposal.plan_draft?.plan_markdown}</Markdown>
              <ProposalTree proposal={proposal} proposals={state?.task_proposals || []} planning={busy} />
            </div>}
          </details>
          <button disabled={!proposalReady(proposal) || !(proposal.depends_on || []).every((id) => state?.task_proposals?.find((item) => item.id === id)?.created_task_id)} onClick={() => void createTasks(selected.id, [proposal.id])}>{t("discovery.create_ready_task")}</button>
        </>}
      </article>)}<button className="create-all" disabled={!allProposalsReady} onClick={() => void createTasks(selected.id)}>{t("discovery.create_all_ready_tasks")}</button></section>}
      <footer>{selected.status === 'OPEN' && <button className="danger" onClick={() => void api.closeDiscovery(selected.id).then(setSelected).catch(reportError)}>{t("discovery.close_discovery")}</button>}
        {confirmDelete ? <div className="delete-confirm"><p>{t("discovery.eliminare_questa_discovery_e_i_suoi_allegati_i")}</p><button onClick={() => setConfirmDelete(false)}>{t("discovery.annulla")}</button><button className="danger" onClick={() => void deleteSelected()}>{t("discovery.elimina")}</button></div> : <button className="danger" onClick={() => setConfirmDelete(true)}>{t("discovery.delete_discovery")}</button>}
      </footer>
    </aside>}

    {creating && <div className="modal-backdrop"><section className="modal-panel discovery-create" role="dialog" aria-modal="true" aria-labelledby="new-discovery"><header><div><span>{t("discovery.new_conversation")}</span><h2 id="new-discovery">{t("discovery.start_discovery")}</h2></div><button className="close" onClick={() => setCreating(false)}>{t("app.message")}</button></header><form onSubmit={create}><label>{tr("app.project_3", { value: <select name="project_id">{projects.map((project) => <option key={project.id} value={project.id}>{project.key} · {project.name}</option>)}</select> })}</label><label>{tr("discovery.optional_title", { value: <input name="title" maxLength={240} /> })}</label><label>{tr("discovery.first_message", { value: <textarea name="message" rows={7} required autoFocus /> })}</label><footer><button type="button" onClick={() => setCreating(false)}>{t("app.cancel")}</button><button className="primary" type="submit">{t("discovery.start_discovery")}</button></footer></form></section></div>}
  </main>
}

function proposalReady(proposal: DiscoveryProposal): boolean {
  const draft = proposal.plan_draft
  return Boolean(
    !proposal.validation_error
    && proposal.draft_source
    && draft?.brief_markdown?.trim()
    && draft?.plan_markdown?.trim()
    && draft?.metadata?.implementation_tasks?.length,
  )
}

function ProposalTree({ proposal, proposals, planning }: { proposal: DiscoveryProposal; proposals: DiscoveryProposal[]; planning: boolean }) {
  const children = proposal.plan_draft?.metadata?.implementation_tasks || []
  const dependencies = (proposal.depends_on || []).map((id) => proposals.find((item) => item.id === id)?.title || id)
  return <details className="proposal-parent" open>
    <summary><strong>{proposal.title}</strong><span>{p('discovery.children_count', children.length)}</span></summary>
    <p className="proposal-goal">{proposal.megaprompt}</p>
    {!!dependencies.length && <p>{tr("discovery.depends_on", { value: dependencies.join(', ') })}</p>}
    {proposal.planning_error && <p className="proposal-error">{proposal.planning_error}</p>}
    {proposal.validation_error && !proposal.planning_error && <p className="proposal-error">{proposal.validation_error}</p>}
    {!children.length && !proposal.planning_error && <p>{planning ? t("discovery.planning_in_corso") : t("discovery.piano_non_disponibile_continua_la_discovery_per_completarlo")}</p>}
    <ol>{children.map((child) => <li key={child.id}><details>
      <summary>{child.title}</summary>
      <p>{child.objective}</p>
      {'files' in child && <p>{tr("discovery.files", { value: child.files.map((file) => file.path).join(', ') })}</p>}
      <p>{tr("discovery.interfaces", { value: child.interfaces.join(', ') })}</p>
      {!!child.constraints.length && <p>{tr("discovery.constraints", { value: child.constraints.join(', ') })}</p>}
      <p>{tr("discovery.done_when", { value: child.done_when.join('; ') })}</p>
      {'verification' in child && <p>{tr("discovery.checks", { value: child.verification.commands.join(', ') })}</p>}
      {'delivery' in child && child.delivery && <>
        <p>{child.delivery.summary}</p>
        <ul aria-label={t('downloads.title')}>{child.delivery.artifacts.map((artifact) => <li key={artifact.path}><code>{artifact.path}</code></li>)}</ul>
        <p>{tr("discovery.checks", { value: [...child.delivery.commands, ...(child.delivery.integration_commands ?? [])].join(', ') })}</p>
      </>}
    </details></li>)}</ol>
  </details>
}

type MessageAttachment = { name: string; stored_name: string; kind: 'image' | 'file' }

function DraftAttachment({ file, onRemove }: { file: File; onRemove: () => void }) {
  const image = file.type.startsWith('image/')
  const [preview, setPreview] = useState('')
  useEffect(() => {
    if (!image) return
    const url = URL.createObjectURL(file)
    setPreview(url)
    return () => URL.revokeObjectURL(url)
  }, [file, image])
  return <figure className={image ? 'composer-attachment image' : 'composer-attachment document'}>
    {preview ? <img src={preview} alt={file.name} /> : <span className="file-mark">{'{ }'}</span>}
    <figcaption>{file.name}</figcaption>
    <button type="button" aria-label={t("discovery.rimuovi", { name: file.name })} onClick={onRemove}>{t("app.message")}</button>
  </figure>
}

function messageAttachments(metadata: Record<string, unknown>): MessageAttachment[] {
  if (!Array.isArray(metadata.attachments)) return []
  return metadata.attachments.filter((item): item is MessageAttachment => {
    if (!item || typeof item !== 'object') return false
    const value = item as Record<string, unknown>
    return typeof value.name === 'string' && typeof value.stored_name === 'string' && (value.kind === 'image' || value.kind === 'file')
  })
}

function Context({ title, values, code = false }: { title: string; values: string[]; code?: boolean }) {
  if (!values.length) return null
  return <section><h3>{title}</h3><ul>{values.map((value, index) => <li key={`${value}-${index}`}>{code ? <code>{value}</code> : value}</li>)}</ul></section>
}

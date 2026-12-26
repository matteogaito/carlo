import { t, tr, number, useLocale, getLocale, LanguageSelector } from './i18n'
import { FormEvent, useCallback, useEffect, useRef, useState } from 'react'
import { profileLabel } from './agentProfiles'
import { StandardFields, readStandards } from './StandardFields'

import type {
  AgentProfileSettings,
  AgentPackage,
  AgentSkill,
  Api,
  AvailableModel,
  Event,
  ModelProvider,
  PiSettings,
  ProviderBalance,
  SubscriptionLogin,
} from './api'

export function SettingsView({ api, event, setError }: {
  api: Api
  event: Event | null
  setError: (message: string) => void
}) {
  useLocale()
  const [section, setSection] = useState<'models' | 'agents' | 'standards'>('models')
  const [standardsSaved, setStandardsSaved] = useState(false)
  const [providers, setProviders] = useState<ModelProvider[]>([])
  const [models, setModels] = useState<AvailableModel[]>([])
  const [profiles, setProfiles] = useState<AgentProfileSettings[]>([])
  const [skills, setSkills] = useState<AgentSkill[]>([])
  const [packages, setPackages] = useState<AgentPackage[]>([])
  const [pi, setPi] = useState<PiSettings | null>(null)
  const [adding, setAdding] = useState(false)
  const [addingPackage, setAddingPackage] = useState(false)

  const load = useCallback(async () => {
    try {
      const [nextProviders, nextModels, nextPi, nextProfiles, nextSkills, nextPackages] = await Promise.all([
        api.listModelProviders(), api.listModels(), api.getPiSettings(), api.listAgentProfiles(), api.listSkills(), api.listPackages(),
      ])
      setProviders(nextProviders)
      setModels(nextModels)
      setPi(nextPi)
      setProfiles(nextProfiles)
      setSkills(nextSkills)
      setPackages(nextPackages)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("settings.could_not_load_settings"))
    }
  }, [api, setError])

  useEffect(() => { void load() }, [load])
  useEffect(() => {
    if (event?.type.startsWith('model_provider.') || event?.type === 'model.updated' || event?.type === 'agent_profile.updated' || event?.type.startsWith('pi.package')) {
      void load()
    }
  }, [event, load])

  async function action(operation: () => Promise<unknown>) {
    try {
      await operation()
      await load()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("settings.settings_update_failed"))
    }
  }

  async function saveProfile(name: string, input: Partial<AgentProfileSettings>) {
    try {
      await api.updateAgentProfile(name, input)
      await load()
      return true
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("settings.settings_update_failed"))
      return false
    }
  }

  async function saveDefaults(input: Partial<PiSettings>) {
    try {
      await api.updatePiSettings(input)
      await load()
      return true
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("settings.settings_update_failed"))
      return false
    }
  }

  async function deletePackage(id: number) {
    try {
      await api.deletePackage(id)
      await load()
      return true
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t("settings.package_deletion_failed"))
      return false
    }
  }

  return <main className="settings-page">
    <header className="settings-heading">
      <div><span>{t("settings.control_plane")}</span><h1>{t("app.settings")}</h1></div>
      <nav aria-label={t("settings.settings_sections")}>
        <button className={section === 'models' ? 'active' : ''} onClick={() => setSection('models')}>{t("settings.models")}</button>
        <button className={section === 'agents' ? 'active' : ''} onClick={() => setSection('agents')}>{t("settings.coding_agents")}</button>
        <button className={section === 'standards' ? 'active' : ''} onClick={() => setSection('standards')}>{t('standards.title')}</button>
      </nav>
      <LanguageSelector />
    </header>

    {section === 'standards' ? pi && <section className="settings-section default-resources">
      <header><h2>{t('standards.defaults')}</h2></header>
      <p>{t('standards.description')}</p>
      <form key={JSON.stringify(pi.standards)} onChange={() => setStandardsSaved(false)} onSubmit={event => {
        event.preventDefault()
        setStandardsSaved(false)
        const standards = readStandards(new FormData(event.currentTarget))
        void saveDefaults({ standards }).then(setStandardsSaved)
      }}>
        <StandardFields packages={packages} value={pi.standards} />
        <div className="profile-save"><button type="submit">{t('ci.save')}</button>
          {standardsSaved && <span role="status">{t('settings.saved')}</span>}
        </div>
      </form>
    </section> : section === 'models' ? <>
      <ChatGPTConnection api={api} connected={providers.some(provider => provider.kind === 'pi-subscription' && provider.active)} reload={load} />
      <section className="settings-section">
        <header><div><span>{t("settings.connections")}</span><h2>{t("settings.model_providers")}</h2></div><button onClick={() => setAdding(true)}>{t("settings.provider")}</button></header>
        <div className="provider-grid">
          {providers.map((provider) => {
            const catalog = models.filter((model) => model.model_provider_id === provider.id)
            return <ProviderCard key={provider.id} provider={provider} catalog={catalog} api={api} action={action} />
          })}
          {!providers.length && <div className="settings-empty"><b>{t("settings.no_model_providers")}</b><p>{t("settings.add_an_openai_compatible_endpoint_to_let_carlo")}</p></div>}
        </div>
      </section>
      {pi && <CompactionSettings value={pi} save={(input) => action(() => api.updatePiSettings(input))} />}
    </> : <>{pi && <DefaultResources value={pi} packages={packages} skills={skills} save={saveDefaults} add={() => setAddingPackage(true)} remove={deletePackage} action={action} api={api} />}<AgentProfiles profiles={profiles} providers={providers} models={models} packages={packages.filter((item) => item.enabled !== false)} skills={skills} defaults={pi} save={saveProfile} /></>}

    {adding && <ProviderDialog close={() => setAdding(false)} create={async (input) => {
      await action(() => api.createModelProvider(input))
      setAdding(false)
    }} />}
    {addingPackage && <PackageDialog close={() => setAddingPackage(false)} create={async (input) => {
      try {
        await api.createPackage(input)
        await load()
        setAddingPackage(false)
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : t("settings.package_installation_failed"))
      }
    }} />}
  </main>
}

function ChatGPTConnection({ api, connected, reload }: { api: Api; connected: boolean; reload: () => Promise<void> }) {
  const [login, setLogin] = useState<SubscriptionLogin | null>(null)
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')
  const pending = login?.status === 'starting' || login?.status === 'waiting'

  useEffect(() => {
    if (!login || !pending) return
    let active = true
    const timer = window.setTimeout(async () => {
      try {
        const next = await api.getChatGPTLogin(login.id)
        if (!active) return
        setLogin(next)
        if (next.status === 'connected') await reload()
      } catch (cause) {
        if (active) {
          setError(cause instanceof Error ? cause.message : t("settings.impossibile_verificare_il_collegamento_riprova"))
          setLogin(null)
        }
      }
    }, 1000)
    return () => { active = false; window.clearTimeout(timer) }
  }, [api, login, pending, reload])

  async function connect() {
    setWorking(true)
    setError('')
    try { setLogin(await api.startChatGPTLogin()) }
    catch (cause) { setError(cause instanceof Error ? cause.message : t("settings.accesso_non_avviato")) }
    finally { setWorking(false) }
  }

  async function stop(disconnect: boolean) {
    setWorking(true)
    setError('')
    try {
      if (disconnect) await api.disconnectChatGPT()
      else if (login) await api.cancelChatGPTLogin(login.id)
      setLogin(null)
      await reload()
    } catch (cause) { setError(cause instanceof Error ? cause.message : t("settings.operazione_non_completata")) }
    finally { setWorking(false) }
  }

  return <section className="settings-section chatgpt-connection" aria-label={t("settings.chatgpt_subscription")}>
    <header><div><span>{t("settings.account_connection")}</span><h2>{t("settings.chatgpt_subscription")}</h2></div>
      {connected
        ? <button disabled={working} onClick={() => void stop(true)}>{t("settings.scollega_chatgpt")}</button>
        : <button disabled={working || pending} onClick={() => void connect()}>{t("settings.collega_chatgpt")}</button>}
    </header>
    <p>{t("settings.usa_la_quota_del_tuo_abbonamento_tramite_pi")}</p>
    <p role="status">{pending ? t("settings.autorizzazione_in_attesa") : connected ? t("settings.collegato_abbonamento_chatgpt") : login?.status === 'failed' ? t(login.message || 'subscription.connection_failed') : t("settings.non_collegato")}</p>
    {pending && <div className="subscription-login">
      {login?.verification_uri && login.user_code ? <>
        <p>{t("settings.apri_openai_nel_tuo_browser_accedi_anche_con")}</p>
        <code aria-label={t("settings.codice_dispositivo")}>{login.user_code}</code>
        <a className="button" href={login.verification_uri} target="_blank" rel="noopener noreferrer">{t("settings.autorizza_su_openai")}</a>
        <p>{t("settings.puoi_usare_questo_browser_non_serve_aprire_il")}</p>
      </> : <p>{t("settings.pi_sta_preparando_il_codice_di_accesso")}</p>}
      <button disabled={working} onClick={() => void stop(false)}>{t("settings.annulla_collegamento")}</button>
    </div>}
    {error && <p className="provider-error" role="alert">{error}</p>}
    <p>{t("settings.esaurita_la_quota_o_scaduta_l_autorizzazione_carlo")}</p>
  </section>
}

function DefaultResources({ value, packages, skills, save, add, remove, action, api }: {
  value: PiSettings
  packages: AgentPackage[]
  skills: AgentSkill[]
  save: (input: Partial<PiSettings>) => Promise<boolean>
  add: () => void
  remove: (id: number) => Promise<boolean>
  action: (operation: () => Promise<unknown>) => Promise<void>
  api: Api
}) {
  const [saved, setSaved] = useState(false)
  const [deleted, setDeleted] = useState(false)
  return <section className="settings-section default-resources">
    <header><h2>{t("settings.global_pi_packages")}</h2><button onClick={add}>{t("settings.package")}</button></header>
    <p>{t("settings.carlo_installs_these_explicit_pi_package_sources_and")}</p>
    {deleted && <div className="profile-save"><span role="status" aria-label={t("settings.package_deleted")}>{t("settings.deleted")}</span></div>}
    <ul className="package-list" role="list">{packages.map((item) => <li className="package-row" key={item.name}>
      <div className="package-info">
        <b>{item.name}</b>
        {item.source !== item.name && <small>{item.source}</small>}
        <div className="package-meta">
          <small>{item.active_version ? item.active_version.slice(0, 16) : t("settings.not_installed")} · {item.pinned ? t("settings.pinned") : t("settings.unpinned")}</small>
          <em className={(item.last_update_status || '').toLowerCase()}>{item.last_update_status || t("settings.never")}</em>
        </div>
        {item.last_update_error && <p className="provider-error">{item.last_update_error}</p>}
        {!!item.resources?.skills?.length && <small>{tr("settings.skills", { value: item.resources.skills.join(' · ') })}</small>}
      </div>
      <footer>
        <label className="switch">{tr("settings.default", { value: <input type="checkbox" checked={!!item.is_default} disabled={!item.id || item.enabled === false} onChange={(event) => void action(() => api.updatePackage(item.id!, { is_default: event.target.checked }))} /> })}</label>
        <button disabled={!item.id} onClick={() => void action(() => api.refreshPackage(item.id!))}>{t("app.update_now")}</button>
        <button disabled={!item.id} onClick={() => item.id && void action(() => api.updatePackage(item.id!, { enabled: item.enabled === false }))}>{item.enabled === false ? t("settings.enable") : t("settings.disable")}</button>
        <button aria-label={t("settings.delete_2", { name: item.name })} className="danger" disabled={!item.id} onClick={() => item.id && window.confirm(t("settings.delete_from_carlo_historical_session_artifacts_will_be", { name: item.name })) && void remove(item.id).then(setDeleted)}>{t("settings.delete")}</button>
      </footer>
    </li>)}</ul>
    {!packages.length && <div className="settings-empty"><b>{t("settings.no_pi_packages")}</b><p>{t("settings.add_an_npm_or_git_package_source")}</p></div>}
    <form key={value.default_skills.join(',')} onChange={() => setSaved(false)} onSubmit={(event) => {
      event.preventDefault()
      setSaved(false)
      const data = new FormData(event.currentTarget)
      void save({
        default_skills: data.getAll('skills').map(String),
      }).then(setSaved)
    }}>
      <ResourceChoices legend={t("settings.standalone_default_skills")} name="skills" values={skills} selected={value.default_skills} labelPrefix="Default" />
      <div className="profile-save"><button type="submit">{t("settings.save_default_skills")}</button>{saved && <span role="status" aria-label={t("settings.default_resources_saved")}>{t("settings.saved")}</span>}</div>
    </form>
  </section>
}

function ResourceChoices({ legend, name, values, selected, disabled = [], labelPrefix }: {
  legend: string
  name: string
  values: Array<{ name: string; revision: string | null }>
  selected: string[]
  disabled?: string[]
  labelPrefix: string
}) {
  return <fieldset><legend>{legend}</legend><div className="profile-skills">{values.map((resource) => {
    const inherited = disabled.includes(resource.name)
    return <label key={resource.name}><input aria-label={t("settings.message", { labelPrefix: labelPrefix, name: resource.name })} name={name} value={resource.name} type="checkbox" defaultChecked={inherited || selected.includes(resource.name)} disabled={inherited} />{resource.name}{resource.revision && <small>{resource.revision.slice(0, 7)}</small>}{inherited && <small>{t("settings.default_2")}</small>}</label>
  })}</div></fieldset>
}

const MODELS_PER_PAGE = 5

type BalanceState = { state: 'loading' } | { state: 'error' } | { state: 'ready'; result: ProviderBalance }

function ProviderCard({ provider, catalog, api, action }: {
  provider: ModelProvider
  catalog: AvailableModel[]
  api: Api
  action: (operation: () => Promise<unknown>) => Promise<void>
}) {
  const [query, setQuery] = useState('')
  const [page, setPage] = useState(0)
  const [balance, setBalance] = useState<BalanceState>({ state: 'loading' })
  const balanceRequest = useRef(0)
  const displayName = provider.kind === 'pi-subscription' ? t('settings.chatgpt_subscription') : provider.name

  // Ignore stale responses so a slow older request never replaces a newer one.
  // The Promise chain also turns a missing/throwing API method into a local error.
  const loadBalance = useCallback(() => {
    const requestId = ++balanceRequest.current
    setBalance({ state: 'loading' })
    void Promise.resolve().then(() => api.getModelProviderBalance(provider.id)).then(
      (result) => { if (balanceRequest.current === requestId) setBalance({ state: 'ready', result }) },
      () => { if (balanceRequest.current === requestId) setBalance({ state: 'error' }) },
    )
  }, [api, provider.id])

  useEffect(() => { loadBalance() }, [loadBalance])
  const filtered = catalog.filter((model) => `${model.display_name || ''} ${model.external_id}`.toLowerCase().includes(query.trim().toLowerCase()))
  const pages = Math.max(1, Math.ceil(filtered.length / MODELS_PER_PAGE))
  const current = Math.min(page, pages - 1)
  const visible = filtered.slice(current * MODELS_PER_PAGE, current * MODELS_PER_PAGE + MODELS_PER_PAGE)
  return <article className="provider-card">
    <header>
      <div><i className={provider.last_refresh_status.toLowerCase()} /><span>{provider.slug}</span><h3>{displayName}</h3></div>
      <button aria-label={t("settings.refresh_2", { name: displayName })} onClick={() => { loadBalance(); void action(() => api.refreshModelProvider(provider.id)) }}>{t("settings.refresh")}</button>
    </header>
    <dl><dt>{t("settings.endpoint")}</dt><dd>{provider.base_url}</dd><dt>{t("settings.credential")}</dt><dd>{provider.credential_hint || t("settings.not_required")}</dd><dt>{t("settings.catalog")}</dt><dd>{tr("settings.models_2", { count: catalog.length, last_refresh_status: provider.last_refresh_status })}</dd><dt>{t("settings.balance")}</dt><dd><span role="status" aria-label={t("settings.balance_for", { name: displayName })}><BalanceValue balance={balance} name={displayName} retry={loadBalance} /></span></dd></dl>
    {provider.last_refresh_error && <p className="provider-error">{t(provider.last_refresh_error)}</p>}
    <label className="model-filter"><span aria-hidden="true">⌕</span><input aria-label={t("settings.filter_models", { name: provider.name })} placeholder={t("settings.filter_models_2")} value={query} onChange={(event) => { setQuery(event.target.value); setPage(0) }} /></label>
    <div className="model-ledger">
      {visible.map((model) => <ModelRow key={model.id} model={model} api={api} action={action} />)}
      {!catalog.length && <p>{t("settings.no_models_loaded_refresh_this_provider")}</p>}
      {!!catalog.length && !filtered.length && <p>{tr("settings.no_models_match", { query: query })}</p>}
    </div>
    {pages > 1 && <nav className="model-pager" aria-label={t("settings.model_pages", { name: provider.name })}>
      <button disabled={current === 0} onClick={() => setPage(current - 1)}>{t("settings.prev")}</button>
      <span>{current + 1} / {pages}</span>
      <button disabled={current >= pages - 1} onClick={() => setPage(current + 1)}>{t("settings.next")}</button>
    </nav>}
    <footer>
      {provider.kind === 'pi-subscription' ? <span>{t("settings.gestisci_l_accesso_dalla_sezione_chatgpt_subscription")}</span> : <>
      <button onClick={() => void action(() => api.updateModelProvider(provider.id, { active: !provider.active }))}>{provider.active ? t("settings.disable") : t("settings.enable")}</button>
      <button className="danger" onClick={() => window.confirm(t("settings.delete_3", { name: provider.name })) && void action(() => api.deleteModelProvider(provider.id))}>{t("settings.delete")}</button>
      </>}
    </footer>
  </article>
}

function BalanceValue({ balance, name, retry }: { balance: BalanceState; name: string; retry: () => void }) {
  if (balance.state === 'loading') return <>{t("settings.balance_loading")}</>
  if (balance.state === 'error') return <BalanceError name={name} retry={retry} />
  const result = balance.result
  if (result.status === 'subscription') return <>{t("app.included_in_subscription")}</>
  if (result.status === 'unsupported') return <>{t("settings.balance_unavailable")}</>
  // Defensive: an available payload without a usable USD amount is shown as a generic error.
  if (result.status !== 'available' || result.currency !== 'USD' || result.remaining == null || result.remaining.trim() === '' || !Number.isFinite(Number(result.remaining))) {
    return <BalanceError name={name} retry={retry} />
  }
  return <>{number(Number(result.remaining), { style: 'currency', currency: 'USD' })}</>
}

function BalanceError({ name, retry }: { name: string; retry: () => void }) {
  return <>{t("settings.balance_error")} <button aria-label={t("settings.balance_retry", { name: name })} onClick={retry}>{t("settings.retry")}</button></>
}

function ModelRow({ model, api, action }: {
  model: AvailableModel
  api: Api
  action: (operation: () => Promise<unknown>) => Promise<void>
}) {
  return <details className="model-row">
    <summary><span><b>{model.display_name || model.external_id}</b><small>{model.external_id}</small></span><span className="model-row-state"><em className={model.selectable ? 'available' : ''}>{model.status}</em></span></summary>
    <div>
      <p>{tr("settings.context_output", { value: formatTokens(model.effective_context_window), value2: formatTokens(model.effective_max_tokens) })}</p>
      {model.reserve_tokens != null && <p>{tr("settings.recent", { value: <b>{tr("settings.reserved", { value: model.reserve_tokens.toLocaleString(getLocale()) })}</b>, value2: model.keep_recent_tokens?.toLocaleString(getLocale()) })}</p>}
      <form onSubmit={(event) => {
        event.preventDefault()
        const data = new FormData(event.currentTarget)
        void action(() => api.updateModel(model.id, {
          context_window_override: optionalNumber(data.get('context')),
          max_tokens_override: optionalNumber(data.get('output')),
        }))
      }}>
        <label>{tr("settings.context_override", { value: <input name="context" type="number" min="1" defaultValue={model.context_window_override || ''} placeholder={String(model.discovered_context_window || '')} /> })}</label>
        <label>{tr("settings.output_override", { value: <input name="output" type="number" min="1" defaultValue={model.max_tokens_override || ''} placeholder={String(model.discovered_max_tokens || '')} /> })}</label>
        <button type="submit">{t("settings.save_limits")}</button>
      </form>
    </div>
  </details>
}

function CompactionSettings({ value, save }: { value: PiSettings; save: (input: Partial<PiSettings>) => Promise<void> }) {
  return <section className="settings-section compaction-card">
    <header><div><span>{t("settings.pi_runtime")}</span><h2>{t("settings.context_compaction")}</h2></div></header>
    <p>{t("settings.carlo_calculates_token_limits_from_the_selected_model")}</p>
    <form onSubmit={(event) => {
      event.preventDefault()
      const data = new FormData(event.currentTarget)
      void save({
        compaction_enabled: data.get('enabled') === 'on',
        reserve_percent: Number(data.get('reserve')),
        keep_recent_percent: Number(data.get('recent')),
      })
    }}>
      <label className="switch">{tr("settings.automatic_compaction", { value: <input name="enabled" type="checkbox" defaultChecked={value.compaction_enabled} /> })}</label>
      <label>{tr("settings.reserve_context", { value: <input name="reserve" type="number" min="1" max="90" defaultValue={value.reserve_percent} />, value2: <span>%</span> })}</label>
      <label>{tr("settings.keep_recent", { value: <input name="recent" type="number" min="1" max="90" defaultValue={value.keep_recent_percent} />, value2: <span>%</span> })}</label>
      <button type="submit">{t("settings.save_compaction")}</button>
    </form>
  </section>
}

function AgentProfiles({ profiles, providers, models, packages, skills, defaults, save }: {
  profiles: AgentProfileSettings[]
  providers: ModelProvider[]
  models: AvailableModel[]
  packages: AgentPackage[]
  skills: AgentSkill[]
  defaults: PiSettings | null
  save: (name: string, input: Partial<AgentProfileSettings>) => Promise<boolean>
}) {
  const [saved, setSaved] = useState<string | null>(null)
  const [selectedModels, setSelectedModels] = useState<Record<string, string>>({})
  const [selectedCaps, setSelectedCaps] = useState<Record<string, string>>({})
  return <section className="settings-section agent-settings">
    <header><div><span>{t("settings.carlo_profiles")}</span><h2>{t("settings.coding_agents")}</h2></div></header>
    <div className="profile-list">{profiles.map((profile) => {
      const label = profileLabel(profile.name)
      const initial = profile.available_model_id ? String(profile.available_model_id) : ''
      const savedCap = typeof profile.context_policy.context_window_tokens === 'number' ? profile.context_policy.context_window_tokens : null
      const modelId = selectedModels[profile.name] ?? initial
      const selectedModel = models.find((model) => String(model.id) === modelId)
      const modelWindow = selectedModel?.effective_context_window ?? null
      const outputTokens = selectedModel?.effective_max_tokens ?? null
      const capSelection = selectedCaps[profile.name] ?? (savedCap == null ? '' : String(savedCap))
      const shownWindow = capSelection && modelWindow != null ? Math.min(Number(capSelection), modelWindow) : modelWindow
      const inheritedPackages = packages.filter((item) => item.is_default).map((item) => item.name)
      const inheritedSkills = defaults?.default_skills || []
      const profileSkills = [...new Set([...profile.required_skills, ...profile.default_skills])]
      return <form key={`${profile.name}|${inheritedPackages.join(',')}|${inheritedSkills.join(',')}`} onChange={() => setSaved(null)} onSubmit={(event) => {
        event.preventDefault()
        setSaved(null)
        const data = new FormData(event.currentTarget)
        const selection = String(data.get('model'))
        const selectedPackages = Array.from(new Set([
          ...profile.default_packages.filter((name) => inheritedPackages.includes(name)),
          ...data.getAll('packages').map(String),
        ]))
        const selectedSkills = Array.from(new Set([
          ...profile.required_skills,
          ...profile.default_skills.filter((name) => inheritedSkills.includes(name)),
          ...data.getAll('skills').map(String),
        ]))
        const cap = optionalNumber(data.get('context_limit'))
        const contextPolicy = { ...profile.context_policy }
        if (cap == null) delete contextPolicy.context_window_tokens
        else contextPolicy.context_window_tokens = cap
        const executionPolicy: NonNullable<AgentProfileSettings['execution_policy']> = {}
        for (const key of ['max_attempts', 'max_escalations', 'max_tool_calls'] as const) {
          const value = optionalNumber(data.get(key))
          if (value != null) executionPolicy[key] = value
        }
        const costCap = String(data.get('max_cost_usd') || '').trim()
        if (costCap) executionPolicy.max_cost_usd = costCap
        void save(profile.name, {
          available_model_id: Number(selection),
          effort: String(data.get('effort')) || null,
          default_packages: selectedPackages,
          default_skills: selectedSkills,
          ...(cap !== savedCap ? { context_policy: contextPolicy } : {}),
          ...(JSON.stringify(executionPolicy) !== JSON.stringify(profile.execution_policy || {}) ? { execution_policy: executionPolicy } : {}),
        }).then((ok) => ok && setSaved(profile.name))
      }}>
        <div><span>{profile.provider}</span><h3>{label}</h3>{label === 'Advisor' && <p>{t("settings.diagnoses_failures_and_revises_the_strategy_before_retrying")}</p>}
          {profile.name === 'complete' && <p>{t('settings.complete_profile_description')}</p>}
          <small>{profileSkills.join(' · ') || t("settings.no_skills")}</small></div>
        <div className="profile-controls"><label>{tr("settings.model_for", { label: label, value: <select name="model" value={modelId} required onChange={(event) => {
          setSelectedModels((current) => ({ ...current, [profile.name]: event.target.value }))
          setSelectedCaps((current) => ({ ...current, [profile.name]: '' }))
        }}>
          <option value="">{t("settings.not_configured_choose_a_managed_model")}</option>
          {providers.filter((provider) => provider.active).map((provider) => {
            const available = models.filter((model) => model.model_provider_id === provider.id && model.selectable)
            return available.length ? <optgroup label={provider.kind === 'pi-subscription' ? t('settings.chatgpt_subscription') : provider.name} key={provider.id}>
              {available.map((model) => <option value={model.id} key={model.id}>{provider.slug} — {model.external_id}</option>)}
            </optgroup> : null
          })}
        </select> })}</label>
        <label>{tr("settings.reasoning_for", { label: label, value: <select name="effort" defaultValue={profile.effort || ''}>
          <option value="">{t("settings.model_default")}</option>
          {['off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'].map((level) => <option value={level} key={level}>{level}</option>)}
        </select> })}</label>
        <fieldset className="profile-context">
          <legend>{tr("settings.context_window", { value: capSelection ? t("settings.override") : t("settings.model_default"), value2: contextWindowLabel(shownWindow) })}</legend>
          <label>{tr("settings.context_window_for", { label: label, value: <select name="context_limit" value={capSelection} onChange={(event) => setSelectedCaps((current) => ({ ...current, [profile.name]: event.target.value }))}>
            <option value="">{tr("settings.model_default_2", { value: contextWindowLabel(modelWindow) })}</option>
            {contextWindowOptions(modelWindow, outputTokens).map((cap) => <option value={cap} key={cap}>{contextWindowLabel(cap)}</option>)}
          </select> })}</label>
          <small>{t("settings.applies_to_new_sessions")}</small>
        </fieldset>
        <fieldset className="profile-context profile-limits">
          <legend>{t("settings.execution_limits")}</legend>
          <p>{t("settings.limits_apply_to_this_profile_with_every_provider")}</p>
          <label>{tr("settings.maximum_attempts_for", { label: label, value: <input name="max_attempts" type="number" min="1" step="1" placeholder={t("settings.inherit")} defaultValue={profile.execution_policy?.max_attempts ?? ''} /> })}</label>
          <label>{tr("settings.maximum_escalations_for", { label: label, value: <input name="max_escalations" type="number" min="0" step="1" placeholder={t("settings.inherit")} defaultValue={profile.execution_policy?.max_escalations ?? ''} /> })}</label>
          <label>{tr("settings.maximum_tool_calls_for", { label: label, value: <input name="max_tool_calls" type="number" min="1" step="1" placeholder={t("settings.inherit")} defaultValue={profile.execution_policy?.max_tool_calls ?? ''} /> })}</label>
          <label>{tr("settings.cost_cap_usd_for", { label: label, value: <input name="max_cost_usd" type="number" min="0" step="any" placeholder={t("settings.no_cap")} defaultValue={profile.execution_policy?.max_cost_usd ?? ''} /> })}</label>
          <small>{profile.execution_policy?.max_cost_usd ? t("settings.per_job", { max_cost_usd: profile.execution_policy.max_cost_usd }) : t("settings.no_monetary_cap")}</small>
          <small>{t("settings.the_cost_cap_applies_per_job_requires_known")}</small>
        </fieldset>
        <ResourceChoices legend={t("settings.packages_for", { name: profile.name })} name="packages" values={packages} selected={profile.default_packages} disabled={inheritedPackages} labelPrefix={`${profile.name} package`} />
        <fieldset><legend>{tr("settings.skills_for", { name: profile.name })}</legend><div className="profile-skills">{skills.map((skill) => {
          const required = profile.required_skills.includes(skill.name)
          const inherited = inheritedSkills.includes(skill.name)
          return <label key={skill.name}><input aria-label={t("settings.skill", { name: profile.name, name1: skill.name })} name="skills" value={skill.name} type="checkbox" defaultChecked={required || inherited || profile.default_skills.includes(skill.name)} disabled={required || inherited} />{skill.name}{required && <small>{t("settings.core")}</small>}{inherited && <small>{t("settings.default_2")}</small>}</label>
        })}</div></fieldset>
        </div>
        <div className="profile-save"><button type="submit">{tr("settings.save", { label: label })}</button>{saved === profile.name && <span role="status" aria-label={t("settings.saved_2", { label: label })}>{t("settings.saved")}</span>}</div>
      </form>
    })}</div>
  </section>
}

function ProviderDialog({ close, create }: {
  close: () => void
  create: (input: { name: string; slug: string; base_url: string; api_key?: string }) => Promise<void>
}) {
  const [requiresKey, setRequiresKey] = useState(false)
  const [showKey, setShowKey] = useState(false)
  return <div className="modal-backdrop"><section className="modal-panel provider-dialog" role="dialog" aria-modal="true" aria-labelledby="provider-title">
    <header><div><span>{t("settings.openai_compatible")}</span><h2 id="provider-title">{t("settings.add_model_provider")}</h2></div><button className="close" onClick={close} aria-label={t("settings.close_provider_form")}>{t("app.message")}</button></header>
    <form onSubmit={(event: FormEvent<HTMLFormElement>) => {
      event.preventDefault()
      const data = new FormData(event.currentTarget)
      void create({
        name: String(data.get('name')),
        slug: String(data.get('slug')),
        base_url: String(data.get('base_url')),
        ...(requiresKey ? { api_key: String(data.get('api_key')) } : {}),
      })
    }}>
      <label>{tr("app.name", { value: <input name="name" required autoFocus placeholder={t("settings.local_omlx")} /> })}</label>
      <label>{tr("settings.pi_provider_id", { value: <input name="slug" required pattern="[a-z][a-z0-9-]*" placeholder={t("settings.omlx")} /> })}</label>
      <label>{tr("settings.base_url", { value: <input name="base_url" type="url" required placeholder={t("settings.http_127_0_0_1_11435_v1")} /> })}</label>
      <label className="provider-auth">{tr("settings.requires_api_key", { value: <input type="checkbox" checked={requiresKey} onChange={(event) => setRequiresKey(event.target.checked)} /> })}</label>
      {requiresKey && <label>{tr("settings.api_key_2", { value: <span className="secret-field"><input name="api_key" type={showKey ? 'text' : 'password'} required autoComplete="new-password" /><button type="button" onClick={() => setShowKey((value) => !value)}>{tr("settings.api_key", { value: showKey ? t("settings.hide") : t("settings.show") })}</button></span> })}</label>}
      <footer><button type="button" onClick={close}>{t("app.cancel")}</button><button className="primary" type="submit">{t("settings.add_provider")}</button></footer>
    </form>
  </section></div>
}

function PackageDialog({ close, create }: {
  close: () => void
  create: (input: { source: string; is_default: boolean }) => Promise<void>
}) {
  return <div className="modal-backdrop"><section className="modal-panel provider-dialog" role="dialog" aria-modal="true" aria-labelledby="package-title">
    <header><div><span>{t("settings.pi_package")}</span><h2 id="package-title">{t("settings.add_package")}</h2></div><button className="close" onClick={close} aria-label={t("settings.close_package_form")}>{t("app.message")}</button></header>
    <form onSubmit={(event: FormEvent<HTMLFormElement>) => {
      event.preventDefault()
      const data = new FormData(event.currentTarget)
      void create({ source: String(data.get('source')), is_default: data.get('default') === 'on' })
    }}>
      <label>{tr("settings.package_source", { value: <input name="source" required autoFocus placeholder={t("settings.npm_package_or_git_github_com_owner_repo")} /> })}</label>
      <label className="provider-auth">{tr("settings.load_in_every_pi_profile", { value: <input name="default" type="checkbox" defaultChecked /> })}</label>
      <footer><button type="button" onClick={close}>{t("app.cancel")}</button><button className="primary" type="submit">{t("settings.install_package")}</button></footer>
    </form>
  </section></div>
}

function optionalNumber(value: FormDataEntryValue | null): number | null {
  return value ? Number(value) : null
}

function formatTokens(value: number | null): string {
  return value == null ? 'Unknown' : value.toLocaleString(getLocale())
}

function contextWindowLabel(value: number | null): string {
  return value == null ? 'select a model' : value % 1024 === 0 ? `${value / 1024}k` : formatTokens(value)
}

function contextWindowOptions(modelWindow: number | null, outputTokens: number | null): number[] {
  const options: number[] = []
  if (modelWindow == null || outputTokens == null) return options
  for (let cap = 16_384; cap <= modelWindow; cap *= 2) {
    if (cap > outputTokens) options.push(cap)
  }
  return options
}

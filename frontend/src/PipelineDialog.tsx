import { useEffect, useState, type FormEvent } from 'react'
import { t } from './i18n'
import type { AgentPackage, Api, PipelineResource, Project, PipelineConfig } from './api'
import { StandardFields, readStandards } from './StandardFields'

type Kind = PipelineResource['kind']
const kinds: Kind[] = ['kubernetes', 'registry', 'variable', 'secret', 'file']

export function PipelineDialog({ api, project, close }: {api: Api; project: Project | null; close: () => void}) {
  const [items, setItems] = useState<PipelineResource[]>([])
  const [packages, setPackages] = useState<AgentPackage[]>([])
  const [settings, setSettings] = useState<Awaited<ReturnType<Api['pipeline']>>>()
  const [editing, edit] = useState<PipelineResource>()
  const [kind, setKind] = useState<Kind>('kubernetes')
  const [namespace, setNamespace] = useState('default')
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  const [revision, reset] = useState(0)

  useEffect(() => {
    api.resources().then(setItems).catch(e => setError(e.message))
    if (project) Promise.all([api.pipeline(project.id), api.listPackages()]).then(([config, catalog]) => {
      setSettings(config)
      setPackages(catalog)
    }).catch(e => setError(e.message))
  }, [api, project])

  async function apply(action: () => Promise<void>) {
    setPending(true)
    setNotice('')
    setError('')
    try { await action() }
    catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setPending(false) }
  }

  function change(item?: PipelineResource) {
    edit(item)
    setKind(item?.kind || 'kubernetes')
    reset(value => value + 1)
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const field = (name: string) => String(data.get(name) || '')
    void apply(async () => {
      if (project) {
        const config: PipelineConfig = {
          standards: readStandards(data),
          build: Number(field('build')) || null, test: Number(field('test')) || null,
          prod: Number(field('prod')) || null, registry: Number(field('registry')) || null,
          inputs: data.getAll('inputs').map(Number), build_namespace: field('build_namespace'),
          test_namespace: field('test_namespace') || null, prod_namespace: field('prod_namespace') || null,
        }
        await api.savePipeline(project.id, config)
        close()
      } else {
        const attachment = data.get('file')
        let value = field('value')
        if (attachment instanceof File && attachment.size) {
          if (attachment.size > (kind === 'file' ? 786432 : 1048576)) throw new Error(t('ci.tooLarge'))
          if (kind === 'file') {
            const reader = new FileReader()
            value = await new Promise<string>((resolve, reject) => {
              reader.onload = () => resolve(String(reader.result).split(',')[1])
              reader.onerror = () => reject(reader.error)
              reader.readAsDataURL(attachment)
            })
          } else value = await attachment.text()
        }
        await api.saveResource({kind, encoded: kind === 'file', name: field('name'), endpoint: field('endpoint'), username: field('username'),
          is_default: data.has('default'), value, tags: field('tags').split(',').map(tag => tag.trim()).filter(Boolean)}, editing?.id)
        change()
        setItems(await api.resources())
        setNotice(t('settings.saved'))
      }
    })
  }

  function test(item: PipelineResource) {
    void apply(async () => {
      const result = await api.testResource(item.id, namespace)
      if (!result.ok) throw new Error(t('ci.failed'))
      const permissions = result.build === undefined ? '' : t('ci.permissions', {build: result.build ? '✓' : '✗', deploy: result.deploy ? '✓' : '✗'})
      setNotice(item.name + ' · ' + t('ci.connected') + permissions)
    })
  }

  const cluster = kind === 'kubernetes'
  const registry = kind === 'registry'
  return <div className="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="ci-title" onKeyDown={e => { if (e.key === 'Escape') close() }}>
    <section className="modal-panel runner-panel ci-panel">
      <header><h2 id="ci-title">{project ? project.name + ' · ' + t('ci.settings') : t('ci.resources')}</h2>
        <button autoFocus className="close" onClick={close} aria-label={t('app.close_release_history')}>{t('app.message')}</button></header>
      {error && <p role="alert">{error}</p>}
      {notice && <p role="status">{notice}</p>}
      {project ? settings && <form className="runner-form" onSubmit={save}>
        <fieldset><legend>{t('standards.title')}</legend>
          <StandardFields packages={packages} value={settings.config.standards} defaults={settings.defaults} />
        </fieldset>
        {(['registry', 'build', 'test', 'prod'] as const).map(slot => {
          const options = items.filter(i => i.kind === (slot === 'registry' ? 'registry' : 'kubernetes'))
          const inherited = options.find(i => i.is_default)
          return <div className="ci-binding" key={slot}>
            <label>{t('ci.' + slot)}<select name={slot} defaultValue={settings.config[slot] ?? ''}>
              <option value="">{t('ci.inherit')} · {inherited?.name || '—'}</option>
              {options.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select></label>
            {slot !== 'registry' && <label>{t('ci.namespace')}<input name={slot + '_namespace'} required={slot === 'build'}
              defaultValue={settings.config[`${slot}_namespace`] ?? ''} placeholder={settings.release + (slot === 'test' ? '-test' : '')} /></label>}
          </div>
        })}
        <fieldset><legend>{t('ci.inputs')}</legend>
          {items.filter(i => !['registry', 'kubernetes'].includes(i.kind)).map(item =>
            <label className="ci-choice" key={item.id}><input type="checkbox" name="inputs" value={item.id} defaultChecked={settings.config.inputs.includes(item.id)} />{item.name} · {t('ci.' + item.kind)}</label>)}
          <small>{t('ci.trust')}</small>
        </fieldset>
        <button disabled={pending} className="primary">{t('ci.save')}</button>
      </form> : <>
        <div className="runner-list">
          {items.some(i => i.kind === 'kubernetes') && <label>{t('ci.probeNs')} <input value={namespace} onChange={e => setNamespace(e.target.value)} /></label>}
          {items.map(item => <article key={item.id}>
            <div><strong>{item.name}</strong><small>{t('ci.' + item.kind)}{item.is_default && ' · ' + t('ci.default')}</small></div>
            <code>{item.endpoint || item.tags?.join(', ')}</code>
            <div className="runner-actions">
              {['registry','kubernetes'].includes(item.kind) && <button disabled={pending} onClick={() => test(item)}>{t('ci.probe')}</button>}
              <button onClick={() => change(item)}>{t('ci.edit')}</button>
              <button disabled={pending} onClick={() => {
                if (window.confirm(t('settings.delete_3', {name: item.name}))) void apply(async () => {
                  await api.deleteResource(item.id)
                  if (editing?.id === item.id) change()
                  setItems(await api.resources())
                })
              }}>{t('settings.delete')}</button>
            </div>
          </article>)}
        </div>
        <form className="runner-form" key={revision} onSubmit={save} autoComplete="off">
          <h3>{editing ? t('ci.edit') + ' · ' + editing.name : t('ci.new')}</h3>
          <label>{t('ci.kind')}<select value={kind} disabled={!!editing} onChange={event => setKind(event.target.value as Kind)}>
            {kinds.map(key => <option key={key} value={key}>{t('ci.' + key)}</option>)}
          </select></label>
          <label>{t('ci.name')}<input name="name" required defaultValue={editing?.name} pattern={cluster || registry ? undefined : '[A-Z_][A-Z0-9_]*'} /></label>
          {cluster && <label>{t('ci.tags')}<input name="tags" defaultValue={editing?.tags?.join(', ')} /></label>}
          {registry && <><label>{t('ci.host')}<input name="endpoint" required defaultValue={editing?.endpoint} /></label>
            <label>{t('ci.username')}<input name="username" required defaultValue={editing?.username} /></label></>}
          {cluster || kind === 'file' ? <label>{cluster ? t('ci.config') : t('ci.file')}<input name="file" type="file" required={!editing} key={kind} /></label> :
            <label>{registry ? t('ci.password') : t('ci.value')}<input key={kind} name="value" type={kind === 'variable' ? 'text' : 'password'} autoComplete="new-password" defaultValue={editing?.value} required={!editing} /></label>}
          {(cluster || registry) && <label className="ci-choice"><input type="checkbox" name="default" defaultChecked={editing?.is_default}/>{t('ci.default')}</label>}
          {editing && kind !== 'variable' && <small>{t('ci.keep')}</small>}
          {editing && <button type="button" onClick={() => change()}>{t('app.cancel')}</button>}
          <button disabled={pending} className="primary">{t('ci.save')}</button>
        </form>
      </>}
    </section>
  </div>
}

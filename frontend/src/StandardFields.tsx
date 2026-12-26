import type { AgentPackage, Standards } from './api'
import { t } from './i18n'

const builtins = { development: 'carlo-development', deployment: 'carlo-deploy' }

export function readStandards(data: FormData): Standards {
  return {
    development: String(data.get('development') || '') || null,
    deployment: String(data.get('deployment') || '') || null,
  }
}

export function StandardFields({ packages, value, defaults }: {
  packages: AgentPackage[]
  value?: Standards
  defaults?: Standards
}) {
  const skills = packages.filter(item => item.enabled && item.id).flatMap(item =>
    (item.resources?.skills || []).map(name => ({ id: item.id + ':' + name, name, source: item.name })))
  return <div className="standard-fields">
    {(['development', 'deployment'] as const).map(kind => {
      const builtin = builtins[kind]
      const selected = value?.[kind] || (defaults ? '' : builtin)
      const options = new Map([[builtin, builtin]])
      if (kind === 'deployment') options.set('disabled', t('standards.disabled'))
      for (const skill of skills) {
        const duplicate = skills.some(other => other.name === skill.name && other.id !== skill.id)
        options.set(skill.id, duplicate ? skill.name + ' · ' + skill.source : skill.name)
      }
      const inherited = defaults?.[kind] || builtin
      return <label key={kind}>{t('standards.' + kind)}
        <select name={kind} defaultValue={selected}>
          {defaults && <option value="">{t('ci.inherit')} · {options.get(inherited) || t('standards.unavailable')}</option>}
          {selected && !options.has(selected) && <option value={selected} disabled>{t('standards.unavailable')} · {selected}</option>}
          {Array.from(options, ([id, label]) => <option key={id} value={id}>{label}</option>)}
        </select>
      </label>
    })}
  </div>
}

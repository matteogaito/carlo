import { t } from './i18n'

export function profileLabel(name: string): string {
  if (name === 'advisor' || name === 'escalation') return t('role.advisor')
  return ['plan', 'technical-plan', 'implementation', 'coder-expert'].includes(name) ? t(`role.${name}`) : name
}

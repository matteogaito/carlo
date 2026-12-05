import { Fragment, type ReactNode, useSyncExternalStore } from 'react'
import en from './locales/en.json'
import it from './locales/it.json'

export type Locale = 'en' | 'it'
export type LanguagePreference = Locale | 'browser'
const storageKey = 'carlo.language'
const catalogs: Record<Locale, Record<string, string>> = { en, it }
const listeners = new Set<() => void>()

export function detectLocale(languages: readonly string[]): Locale {
  for (const language of languages) {
    const code = language.toLowerCase().split(/[-_]/)[0]
    if (code === 'it' || code === 'en') return code
  }
  return 'en'
}

function savedPreference(): LanguagePreference {
  try {
    const value = window.localStorage.getItem(storageKey)
    if (value === 'it' || value === 'en') return value
  } catch { /* Browser storage can be unavailable; language selection still works. */ }
  return 'browser'
}

let preference = savedPreference()
export const getLanguagePreference = () => preference
export const getLocale = (): Locale => preference === 'browser' ? detectLocale(navigator.languages?.length ? navigator.languages : [navigator.language]) : preference

function announce() {
  document.documentElement.lang = getLocale()
  for (const listener of listeners) listener()
}

export function setLanguagePreference(value: LanguagePreference) {
  preference = value
  try { window.localStorage.setItem(storageKey, value) } catch { /* In-memory selection remains usable. */ }
  announce()
}

window.addEventListener('languagechange', announce)
window.addEventListener('storage', event => {
  if (event.key === storageKey || event.key === null) { preference = savedPreference(); announce() }
})
document.documentElement.lang = getLocale()

export function useLocale() {
  useSyncExternalStore(listener => { listeners.add(listener); return () => { listeners.delete(listener) } }, () => `${preference}:${getLocale()}`)
  return getLocale()
}

export function t(key: string, values: Record<string, unknown> = {}): string {
  const message = catalogs[getLocale()][key] ?? en[key as keyof typeof en] ?? key
  return message.replace(/\{([A-Za-z0-9_]+)\}/g, (placeholder, name: string) => String(values[name] ?? placeholder))
}

export function p(key: string, count: number, values: Record<string, unknown> = {}): string {
  return t(`${key}.${new Intl.PluralRules(getLocale()).select(count)}`, { ...values, count: number(count) })
}

export function stateLabel(value: string): string {
  const key = `state.${value}`
  return key in en ? t(key) : value.replaceAll('_', ' ')
}

const errorKeys = new Map(Object.entries(en).filter(([key]) => key.startsWith('api.error.')).map(([key, value]) => [value as string, key]))
export function errorMessage(value: string): string { return t(errorKeys.get(value) ?? value) }

// Rich placeholders are React nodes, never translated HTML or dangerouslySetInnerHTML.
export function tr(key: string, values: Record<string, ReactNode>): ReactNode {
  return t(key).split(/(\{[A-Za-z0-9_]+\})/g).map((part, index) =>
    <Fragment key={index}>{part.startsWith('{') && part.endsWith('}') ? values[part.slice(1, -1)] ?? part : part}</Fragment>)
}

export const number = (value: number, options?: Intl.NumberFormatOptions) => new Intl.NumberFormat(getLocale(), options).format(value)
export const date = (value: string | number | Date, options?: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat(getLocale(), options ?? { dateStyle: 'short', timeStyle: 'medium' }).format(new Date(value))
export const time = (value: string | number | Date) => date(value, { timeStyle: 'medium' })

export function LanguageSelector() {
  useLocale()
  return <label className="language-selector">{t('language.label')}
    <select aria-label={t('language.label')} value={preference} onChange={event => setLanguagePreference(event.target.value as LanguagePreference)}>
      <option value="browser">{t('language.browser')}</option>
      <option value="en">{t('language.english')}</option>
      <option value="it">{t('language.italian')}</option>
    </select>
  </label>
}

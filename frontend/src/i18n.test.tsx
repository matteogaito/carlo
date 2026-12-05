import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { App } from './App'
import { AuthenticationRequired, type Api } from './api'
import { detectLocale, getLocale, getLanguagePreference, setLanguagePreference, t, tr, p, number, LanguageSelector } from './i18n'
import en from './locales/en.json'
import itCatalog from './locales/it.json'

beforeEach(() => {
  const data = new Map<string, string>()
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => { data.set(key, value) },
    removeItem: (key: string) => { data.delete(key) }, clear: () => data.clear(),
  })
})
afterEach(() => { cleanup(); vi.restoreAllMocks(); setLanguagePreference('browser'); vi.unstubAllGlobals() })

it('detects supported browser languages and falls back to English', () => {
  expect(detectLocale(['it-IT', 'en-US'])).toBe('it')
  expect(detectLocale(['de-DE', 'en-GB'])).toBe('en')
  expect(detectLocale(['fr-FR'])).toBe('en')
  expect(detectLocale([])).toBe('en')
  vi.spyOn(window.navigator, 'languages', 'get').mockReturnValue(['it-IT'])
  setLanguagePreference('browser')
  expect(getLocale()).toBe('it')
  expect(document.documentElement.lang).toBe('it')
  setLanguagePreference('en')
  expect(getLocale()).toBe('en')
  expect(window.localStorage.getItem('carlo.language')).toBe('en')
  expect(getLanguagePreference()).toBe('en')
})

it('keeps placeholders, plural forms and localized numbers consistent', () => {
  expect(Object.keys(en).sort()).toEqual(Object.keys(itCatalog).sort())
  setLanguagePreference('it')
  expect(p('actions.steps_count', 1, { runner: 'Mac' })).toBe('Mac · 1 passaggio')
  expect(p('actions.steps_count', 2, { runner: 'Mac' })).toBe('Mac · 2 passaggi')
  expect(number(12345.5)).toBe('12.345,5')
  expect(t('subscription.pi_not_found', { executable: '/opt/pi' })).toContain('/opt/pi')
  setLanguagePreference('en')
  expect(p('actions.steps_count', 2, { runner: 'Mac' })).toBe('Mac · 2 steps')
  expect(number(12345.5)).toBe('12,345.5')
})

it('renders rich messages safely without interpreting HTML from data', () => {
  setLanguagePreference('en')
  render(<p>{tr('app.username', { value: <input aria-label="sample" defaultValue="<script>" /> })}</p>)
  expect(screen.getByLabelText('sample')).toBeTruthy()
  expect(document.querySelector('script')).toBeNull()
})

it('switches the login screen immediately without modifying request values', async () => {
  setLanguagePreference('en')
  const login = vi.fn(async () => ({ username: 'admin', role: 'admin' as const }))
  const api = { me: async () => { throw new AuthenticationRequired() }, login } as unknown as Api
  render(<App api={api} />)
  expect(await screen.findByRole('heading', { name: 'Sign in to CARLO' })).toBeTruthy()
  await userEvent.selectOptions(screen.getByLabelText('Language'), 'it')
  expect(screen.getByRole('heading', { name: 'Accedi a CARLO' })).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Accedi' })).toBeTruthy()
  expect(document.documentElement.lang).toBe('it')
  await userEvent.type(screen.getByLabelText('Nome utente'), 'unchanged-user')
  expect((screen.getByLabelText('Nome utente') as HTMLInputElement).name).toBe('username')
  expect(login).not.toHaveBeenCalled()
})

it('keeps language selection usable when storage is denied', async () => {
  vi.spyOn(window.localStorage, 'setItem').mockImplementation(() => { throw new Error('blocked') })
  render(<LanguageSelector />)
  await userEvent.selectOptions(screen.getByRole('combobox'), 'it')
  expect(getLocale()).toBe('it')
  expect(document.documentElement.lang).toBe('it')
})

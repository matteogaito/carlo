import { afterEach, expect, it, vi } from 'vitest'
import { AuthenticationRequired, httpApi } from './api'
import { setLanguagePreference } from './i18n'

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers() })

it('starts at the live cursor and resumes from the last received event', () => {
  vi.useFakeTimers()
  const sockets: Socket[] = []
  class Socket {
    onopen?: () => void
    onmessage?: (message: { data: string }) => void
    onclose?: (event: { code: number }) => void
    constructor(public url: string) { sockets.push(this) }
    close() { this.onclose?.({ code: 1000 }) }
  }
  vi.stubGlobal('WebSocket', Socket)
  const receive = vi.fn()
  const close = httpApi.events(receive)
  expect(sockets[0].url).toMatch(/\/api\/ws$/)
  sockets[0].onmessage?.({ data: JSON.stringify({ type: 'connection.ready', sequence: 100000 }) })
  expect(receive).not.toHaveBeenCalled()
  const event = { type: 'discovery.turn.completed', sequence: 100001, discovery_id: 8, task_id: null, payload: {}, created_at: '' }
  sockets[0].onmessage?.({ data: JSON.stringify(event) })
  expect(receive).toHaveBeenCalledWith(event)
  sockets[0].onclose?.({ code: 1006 })
  vi.advanceTimersByTime(1500)
  expect(sockets[1].url).toMatch(/\/api\/ws\?after=100001$/)
  close()
  vi.advanceTimersByTime(5000)
  expect(sockets).toHaveLength(2)
})

it('reports connection failures without retrying a message submission', async () => {
  const fetch = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'))
  vi.stubGlobal('fetch', fetch)
  await expect(httpApi.sendDiscoveryMessage(8, 'Message')).rejects.toThrow('Could not connect to CARLO')
  expect(fetch).toHaveBeenCalledTimes(1)
})

it('localizes structured server errors while preserving diagnostic parameters', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ detail: {
    code: 'subscription.pi_not_found', params: { executable: '/opt/pi' },
  } }), { status: 409 })))
  try {
    setLanguagePreference('it')
    await expect(httpApi.startChatGPTLogin()).rejects.toThrow('Eseguibile Pi non trovato dal servizio CARLO: /opt/pi')
    setLanguagePreference('en')
    await expect(httpApi.startChatGPTLogin()).rejects.toThrow('Pi executable not found by the CARLO service: /opt/pi')
  } finally { setLanguagePreference('browser') }
})

it('preserves authentication failures and browser-generated multipart headers', async () => {
  const fetch = vi.fn().mockResolvedValueOnce(new Response('{}', { status: 401 })).mockResolvedValueOnce(new Response('{}'))
  vi.stubGlobal('fetch', fetch)
  await expect(httpApi.listDiscoveries()).rejects.toBeInstanceOf(AuthenticationRequired)
  await httpApi.sendDiscoveryMessage(8, 'Inspect', [new File(['{}'], 'data.json')])
  const init = fetch.mock.calls[1][1] as RequestInit
  expect(init.body).toBeInstanceOf(FormData)
  expect(new Headers(init.headers).has('Content-Type')).toBe(false)
})

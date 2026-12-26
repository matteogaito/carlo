import { cleanup, render, screen, within, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import { SettingsView } from './SettingsView'
import { PipelineDialog } from './PipelineDialog'
import type { Api } from './api'

afterEach(cleanup)

it('selects a packaged standard globally and can override just deployment for one project', async () => {
  const updatePiSettings = vi.fn()
  const savePipeline = vi.fn()
  const api = {
    ...connectionApi(), updatePiSettings, savePipeline, resources: async () => [],
    listPackages: async () => [
      { id: 8, name: 'git:example', enabled: true, resources: { skills: ['example-deploy'] } },
      { id: 9, name: 'git:inactive', enabled: false, resources: { skills: ['inactive'] } },
    ],
    getPiSettings: async () => ({ default_packages: [], default_skills: [], standards: {} }),
    pipeline: async () => ({ config: { inputs: [], build_namespace: 'build' }, release: 'sample',
      defaults: { development: 'carlo-development', deployment: '8:example-deploy' } }),
  } as unknown as Api
  const settings = render(<SettingsView api={api} event={null} setError={vi.fn()} />)
  await userEvent.click(screen.getByRole('button', { name: 'Standards' }))
  const deployment = await screen.findByLabelText('Deployment standard')
  expect(screen.queryByText(/inactive/)).toBeNull()
  await userEvent.selectOptions(deployment, '8:example-deploy')
  await userEvent.click(screen.getByRole('button', { name: 'Save' }))
  expect(updatePiSettings).toHaveBeenCalledWith({ standards: { development: 'carlo-development', deployment: '8:example-deploy' } })
  settings.unmount()
  const project = { id: 1, name: 'Example', key: 'EX', validation_commands: [],
    repository_path: '/tmp/example', default_branch: 'main', integration_branch: 'carlo-Dev' }
  render(<PipelineDialog api={api} project={project} close={vi.fn()} />)
  const override = await screen.findByLabelText('Deployment standard') as HTMLSelectElement
  expect(override.selectedOptions[0].textContent).toContain('example-deploy')
  await userEvent.selectOptions(override, 'carlo-deploy')
  await userEvent.click(screen.getByRole('button', { name: 'Save' }))
  expect(savePipeline).toHaveBeenCalledWith(1, expect.objectContaining({
    standards: { development: null, deployment: 'carlo-deploy' },
  }))
})

function connectionApi() {
  return {
    listModelProviders: vi.fn(async () => []), listModels: async () => [],
    getPiSettings: async () => null, listAgentProfiles: async () => [],
    listSkills: async () => [], listPackages: async () => [],
    startChatGPTLogin: vi.fn(async () => ({ id: 'login-1', status: 'waiting', user_code: 'ABCD-EFGH', verification_uri: 'https://auth.openai.com/codex/device', expires_in: 900, message: null })),
    getChatGPTLogin: vi.fn(async () => ({ id: 'login-1', status: 'connected', user_code: null, verification_uri: null, expires_in: 900, message: null })),
    cancelChatGPTLogin: vi.fn(async () => {}), disconnectChatGPT: vi.fn(async () => {}),
    updateAgentProfile: vi.fn(), createModelProvider: vi.fn(),
  }
}

it('shows Pi device authorization in the remote browser and loads the provider after consent', async () => {
  const api = connectionApi()
  api.getChatGPTLogin.mockImplementation(async () => {
    api.listModelProviders.mockResolvedValue([{ id: 1, kind: 'pi-subscription', active: true, name: 'ChatGPT subscription', slug: 'openai-codex', last_refresh_status: 'SUCCESS' }] as never)
    return { id: 'login-1', status: 'connected', user_code: null, verification_uri: null, expires_in: 900, message: null }
  })
  render(<SettingsView api={api as unknown as Api} event={null} setError={vi.fn()} />)
  await userEvent.click(screen.getByRole('button', { name: 'Connect ChatGPT' }))
  expect(await screen.findByText('ABCD-EFGH')).toBeTruthy()
  expect(screen.getByRole('link', { name: 'Authorize on OpenAI ↗' }).getAttribute('href')).toBe('https://auth.openai.com/codex/device')
  expect(screen.getByRole('button', { name: 'Connect ChatGPT' }).hasAttribute('disabled')).toBe(true)
  await waitFor(() => expect(screen.getByRole('button', { name: 'Disconnect ChatGPT' })).toBeTruthy(), { timeout: 3000 })
  expect(api.getChatGPTLogin).toHaveBeenCalledWith('login-1')
  expect(api.updateAgentProfile).not.toHaveBeenCalled()
  expect(api.createModelProvider).not.toHaveBeenCalled()
  await userEvent.click(screen.getByRole('button', { name: 'Disconnect ChatGPT' }))
  expect(api.disconnectChatGPT).toHaveBeenCalledTimes(1)
})

it('cancels the pending Pi login and reports errors without creating an API connection', async () => {
  const api = connectionApi()
  render(<SettingsView api={api as unknown as Api} event={null} setError={vi.fn()} />)
  await userEvent.click(screen.getByRole('button', { name: 'Connect ChatGPT' }))
  await userEvent.click(await screen.findByRole('button', { name: 'Cancel connection' }))
  expect(api.cancelChatGPTLogin).toHaveBeenCalledWith('login-1')
  expect(screen.queryByText('ABCD-EFGH')).toBeNull()
  api.startChatGPTLogin.mockRejectedValueOnce(new Error('Pi unavailable'))
  await userEvent.click(screen.getByRole('button', { name: 'Connect ChatGPT' }))
  expect((await screen.findByRole('alert')).textContent).toContain('Pi unavailable')
  expect(api.createModelProvider).not.toHaveBeenCalled()
})

it('shows Advisor with expanded limits and preserves its catalog identity on save', async () => {
  const profile = {
    name: 'advisor', provider: 'pi', available_model_id: 2, effort: 'low',
    permissions: {}, default_packages: [], default_skills: [], required_skills: [],
    context_policy: {}, active: true,
    execution_policy: { max_attempts: 1, max_escalations: 0, max_tool_calls: 200 },
  }
  const updateAgentProfile = vi.fn(async () => profile)
  const api = {
    listModelProviders: async () => [{ id: 1, name: 'Models', slug: 'any', active: true, last_refresh_status: 'SUCCESS', base_url: 'http://models.test/v1' }],
    listModels: async () => [{ id: 2, model_provider_id: 1, external_id: 'chosen-model', selectable: true, effective_context_window: 65536, effective_max_tokens: 16384 }],
    getPiSettings: async () => ({ compaction_enabled: true, reserve_percent: 10, keep_recent_percent: 20, default_packages: [], default_skills: [] }),
    listAgentProfiles: async () => [profile], listSkills: async () => [], listPackages: async () => [],
    updateAgentProfile,
  } as unknown as Api
  render(<SettingsView api={api} event={null} setError={vi.fn()} />)
  await userEvent.click(await screen.findByRole('button', { name: 'Coding agents' }))
  expect(await screen.findByRole('heading', { name: 'Advisor' })).toBeTruthy()
  const limits = screen.getByRole('group', { name: 'Execution limits' })
  expect(limits.closest('details')).toBeNull()
  expect((within(limits).getByLabelText('Maximum attempts for Advisor') as HTMLInputElement).value).toBe('1')
  expect((within(limits).getByLabelText('Maximum escalations for Advisor') as HTMLInputElement).value).toBe('0')
  expect((within(limits).getByLabelText('Maximum tool calls for Advisor') as HTMLInputElement).value).toBe('200')
  expect(screen.getByText('No monetary cap')).toBeTruthy()
  await userEvent.click(screen.getByRole('button', { name: 'Save Advisor' }))
  await waitFor(() => expect(updateAgentProfile).toHaveBeenCalledWith('advisor', expect.objectContaining({ available_model_id: 2 })))
})

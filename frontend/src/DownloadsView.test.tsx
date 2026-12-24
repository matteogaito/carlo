import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { DownloadsView } from './DownloadsView'
import { discoveryPlatform } from './CarloDownloads'
import { httpApi, type DownloadArtifact, type Task } from './api'

afterEach(() => { cleanup(); vi.restoreAllMocks(); window.history.replaceState({}, '', '/') })

const item: DownloadArtifact = {
  id: 'file', delivery_id: 50, project_id: 1, project_key: 'PHOTO', project_name: 'PhotoDigger',
  task_id: 'PHOTO-1', task_title: 'Package application', commit_sha: 'abc123456789',
  name: 'PhotoDigger.dmg', label: 'macOS application', size_bytes: 25000000,
  sha256: 'abc', instructions: 'Open the DMG and copy the app.', created_at: '2026-12-06T09:00:00Z',
  verified: true,
  url: '/api/downloads/50/file',
}
const projects = [{id: 1, name: 'PhotoDigger', key: 'PHOTO', repository_path: '/repo', default_branch: 'main', integration_branch: 'dev', validation_commands: []}]

it('recommends the host binary under Carlo / Discovery and keeps the other builds available', async () => {
  vi.spyOn(navigator, 'platform', 'get').mockReturnValue('Win32')
  vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue('Windows NT 10.0; Win64; x64')
  const listDiscoveryBinaries = async () => [
    { platform: 'darwin-arm64', name: 'mac-bin', url: '/mac' },
    { platform: 'linux-amd64', name: 'linux-bin', url: '/linux' },
    { platform: 'windows-amd64', name: 'win-bin.exe', url: '/win' },
  ] as const
  render(<DownloadsView api={{ ...httpApi,
    listDownloads: async () => ({ items: [], next_before: null }),
    listDiscoveryBinaries: async () => [...await listDiscoveryBinaries()],
  }} projects={projects} event={null} />)

  const carlo = await screen.findByRole('region', { name: 'CARLO' })
  expect(within(carlo).getByText('Discovery')).toBeTruthy()
  expect((await within(carlo).findByRole('link', { name: 'Download for Windows · x86-64' })).getAttribute('href')).toBe('/win')
  fireEvent.click(within(carlo).getByText('Other platforms'))
  expect(within(carlo).getByRole('link', { name: 'macOS · Apple Silicon' }).getAttribute('download')).toBe('mac-bin')
  expect(within(carlo).getByRole('link', { name: 'Linux · x86-64' }).getAttribute('href')).toBe('/linux')
})

it('recognizes Linux and macOS and skips unsupported mobile or CPU variants', async () => {
  const host = { platform: 'MacIntel', userAgent: 'Macintosh', maxTouchPoints: 0 }
  expect(await discoveryPlatform(host)).toBe('darwin-arm64')
  expect(await discoveryPlatform({ ...host, maxTouchPoints: 5 })).toBe(null)
  expect(await discoveryPlatform({ ...host, platform: 'Linux x86_64', userAgent: '' })).toBe('linux-amd64')
  expect(await discoveryPlatform({ ...host, platform: 'Linux aarch64', userAgent: '' })).toBe(null)
  expect(await discoveryPlatform({ ...host, userAgentData: {
    platform: 'macOS', getHighEntropyValues: async () => ({ architecture: 'x86', bitness: '64' }),
  } })).toBe(null)
})

it('shows archived files, instructions and authenticated download and task links', async () => {
  const listDownloads = vi.fn(async () => ({items: [item], next_before: null}))
  render(<DownloadsView api={{...httpApi, listDownloads}} projects={projects} event={null} />)
  const link = await screen.findByRole('link', {name: 'Download'})
  expect(link.getAttribute('href')).toBe(item.url)
  expect(link.getAttribute('download')).toBe(item.name)
  expect(screen.getByRole('link', {name:'PHOTO-1'}).getAttribute('href')).toBe('/?task=PHOTO-1')
  expect(screen.getByText('abc12345')).toBeTruthy()
  fireEvent.click(screen.getByText('Instructions and checksum'))
  expect(screen.getByText(item.instructions)).toBeTruthy()
  expect(screen.getByText('SHA-256: abc')).toBeTruthy()
})

it('filters by task/project, ignores stale replies and appends cursor pages', async () => {
  window.history.replaceState({}, '', '/?view=downloads&task=PHOTO-1')
  let resolveFirst!: (value: {items: DownloadArtifact[]; next_before: null}) => void
  const listDownloads = vi.fn()
    .mockImplementationOnce(() => new Promise(resolve => {resolveFirst = resolve}))
    .mockResolvedValueOnce({items: [item], next_before: 50})
    .mockResolvedValueOnce({items: [{...item, id:'older', delivery_id: 40, name:'Old.dmg',label:'Earlier version'}], next_before: null})
  render(<DownloadsView api={{...httpApi, listDownloads}} projects={projects} event={null} />)
  expect(listDownloads).toHaveBeenCalledWith(undefined, 'PHOTO-1', undefined)
  fireEvent.change(screen.getByRole('combobox', {name:'Filter by project'}), {target:{value:'1'}})
  await screen.findByText(item.name)
  resolveFirst({items: [], next_before:null})
  await waitFor(() => expect(screen.getByText(item.name)).toBeTruthy())
  fireEvent.click(screen.getByRole('button', {name:'Load earlier deliveries'}))
  await screen.findByText('Old.dmg')
  expect(screen.getByText(item.name)).toBeTruthy()
  expect(listDownloads).toHaveBeenLastCalledWith(1, 'PHOTO-1', 50)
})

it('explains empty deliveries and allows retry after a load error', async () => {
  const listDownloads = vi.fn().mockRejectedValueOnce(new Error('Offline')).mockResolvedValue({items:[], next_before:null})
  render(<DownloadsView api={{...httpApi, listDownloads}} projects={projects} event={null} />)
  expect((await screen.findByRole('alert')).textContent).toBe('Offline')
  fireEvent.click(screen.getByRole('button', {name:'Refresh'}))
  await screen.findByText('No archived deliveries yet')
  expect(screen.queryByRole('alert')).toBeNull()
})

it('archives an explicitly selected existing file without claiming it was validated', async () => {
  const imported = {...item, verified:false, commit_sha:''}
  const importDownload = vi.fn().mockResolvedValue([imported])
  const listDownloads = vi.fn().mockResolvedValueOnce({items:[], next_before:null}).mockResolvedValue({items:[imported], next_before:null})
  render(<DownloadsView api={{...httpApi,listDownloads,importDownload}} projects={projects}
    tasks={[{id:'PHOTO-1',project_id:1,title:'Package application'} as Task]} event={null} />)
  await screen.findByText('No archived deliveries yet')
  fireEvent.click(screen.getByText('Archive an existing file'))
  const form = within(screen.getByRole('form', {name:'Archive an existing file'}))
  fireEvent.change(form.getByRole('combobox', {name:'Project'}), {target:{value:'1'}})
  fireEvent.change(form.getByRole('combobox', {name:'Task'}), {target:{value:'PHOTO-1'}})
  fireEvent.change(form.getByRole('textbox', {name:'File path relative to the project'}), {target:{value:'dist/PhotoDigger.dmg'}})
  fireEvent.click(form.getByRole('button', {name:'Archive file'}))
  await screen.findByText('Imported file · validation not recorded')
  expect(importDownload).toHaveBeenCalledWith(1, {task_id:'PHOTO-1',path:'dist/PhotoDigger.dmg',label:'',instructions:''})
  expect(screen.queryByText('Validated delivery')).toBeNull()
  expect(screen.queryByText('abc12345')).toBeNull()
})

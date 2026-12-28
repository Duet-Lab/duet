/*
 * The Deploy button runs `duet backend deploy` with the source Host has chosen. After a
 * deploy that succeeded, Host sets up what is its own — the Claude wrapper and the AI
 * clients, with the DuetData path and port — and never when the deploy failed.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { AppState } from '../../../src/core/app-state'
import type { DeployStatus } from '../../../src/shared/types'

const handlers = vi.hoisted(() => new Map<string, (...args: unknown[]) => unknown>())
const cli = vi.hoisted(() => ({
  DUET_CLI_INSTALL_URL: 'https://example.test/install',
  findDuetCli: vi.fn((): string | null => '/bin/duet'),
  runBackendCommand: vi.fn()
}))
const wrapper = vi.hoisted(() => ({
  installClaudeWrapper: vi.fn(async () => ({ state: 'installed' })),
  claudeWrapperLogLine: vi.fn(() => 'wrapper installed')
}))

vi.mock('electron', () => ({
  ipcMain: {
    on: vi.fn(),
    handle: (name: string, fn: (...args: unknown[]) => unknown) => handlers.set(name, fn)
  },
  app: { getVersion: () => '0.1.30', isPackaged: true },
  dialog: {},
  shell: {},
  BrowserWindow: { getAllWindows: () => [] }
}))
vi.mock('../../../src/core/duet-cli', () => cli)
vi.mock('../../../src/core/claudeWrapper', () => wrapper)
vi.mock('../../../src/core/deploy', () => ({ copyDuetDataReadme: vi.fn() }))
vi.mock('../../../src/core/config', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../src/core/config')>()),
  readPort: () => 19680,
  readMachineConfig: () => ({ deployChannel: 'dev', devBackendPath: '/repo/packages/backend' })
}))

Object.defineProperty(process, 'resourcesPath', { value: '/app/resources', configurable: true })
process.env.DUET_CONFIG_FILE = '/cfg/pointer.json'
const { setupIpcHandlers } = await import('../../../src/main/ipc-handlers')

const installed = {
  state: 'running',
  installed: '0.1.0+abc',
  running: { version: '0.1.0+abc', uptime_seconds: 1, pid: 42 },
  port: 19680,
  duet_data: '/data'
}

describe('deploy:start', () => {
  let configureAgents: ReturnType<typeof vi.fn>
  let statuses: DeployStatus[]
  let order: string[]

  beforeEach(() => {
    handlers.clear()
    vi.clearAllMocks()
    cli.findDuetCli.mockReturnValue('/bin/duet')
    order = []
    statuses = []
    configureAgents = vi.fn(() => {
      order.push('configure')
      return []
    })
    setupIpcHandlers({
      getAppState: () => ({ status: 'ready', duetDataPath: '/data' }) as AppState,
      updateAppState: vi.fn(() => order.push('update')),
      setDeployStatus: (status: DeployStatus) => statuses.push(status),
      runMigrations: vi.fn(),
      getMigrationStatus: () => ({ critical: null, workspaceErrors: [], migratedCount: 0 }),
      agents: { getAgents: vi.fn(), refreshAgents: vi.fn(), configureAgents }
    })
  })

  it('deploys the chosen source, then sets up the wrapper and the clients', async () => {
    cli.runBackendCommand.mockImplementation(async () => {
      order.push('deploy')
      return installed
    })
    await handlers.get('deploy:start')!(null)
    expect(cli.runBackendCommand).toHaveBeenCalledWith('/bin/duet', 'deploy', {
      source: '/repo/packages/backend',
      onProgress: expect.any(Function),
      pointer: '/cfg/pointer.json'
    })
    expect(wrapper.installClaudeWrapper).toHaveBeenCalled()
    expect(configureAgents).toHaveBeenCalledWith('/data', 19680)
    expect(order).toEqual(['deploy', 'configure', 'update'])
    expect(statuses.at(-1)).toEqual({ state: 'deployed', version: '0.1.0+abc' })
  })

  it('reports the command’s error and sets nothing up when the deploy fails', async () => {
    cli.runBackendCommand.mockImplementation(async (_cli: string, action: string) => {
      if (action === 'deploy')
        throw new Error('Version 0.1.0+abc is installed, but it did not start.')
      return { ...installed, state: 'stopped', running: null }
    })
    await handlers.get('deploy:start')!(null)
    expect(wrapper.installClaudeWrapper).not.toHaveBeenCalled()
    expect(configureAgents).not.toHaveBeenCalled()
    expect(statuses.at(-1)).toEqual({
      state: 'error',
      error: 'Version 0.1.0+abc is installed, but it did not start.'
    })
  })

  it('without the duet command says how to install it', async () => {
    cli.findDuetCli.mockReturnValue(null)
    await handlers.get('deploy:start')!(null)
    expect(cli.runBackendCommand).not.toHaveBeenCalled()
    const last = statuses.at(-1)
    expect(last?.state).toBe('error')
    expect(last?.state === 'error' && last.error).toContain('https://example.test/install')
  })

  it('keeps a failed deploy as the status only until the backend changes', async () => {
    const stopped = { ...installed, state: 'stopped', running: null }
    cli.runBackendCommand.mockImplementation(async (_cli: string, action: string) => {
      if (action === 'deploy') throw new Error('it did not start')
      return stopped
    })
    await handlers.get('deploy:start')!(null)
    expect(await handlers.get('deploy:get-status')!(null)).toEqual({
      state: 'error',
      error: 'it did not start'
    })
    // An agent fixed it and deployed again from a terminal.
    const fixed = {
      ...installed,
      installed: '0.1.1+def',
      running: { ...installed.running, version: '0.1.1+def' }
    }
    cli.runBackendCommand.mockResolvedValue(fixed)
    expect(await handlers.get('deploy:get-status')!(null)).toEqual({
      state: 'deployed',
      version: '0.1.1+def'
    })
  })
})

describe('backend:restart', () => {
  it('is one `duet backend restart`, not a stop and a start', async () => {
    handlers.clear()
    vi.clearAllMocks()
    cli.findDuetCli.mockReturnValue('/bin/duet')
    cli.runBackendCommand.mockResolvedValue(installed)
    setupIpcHandlers({
      getAppState: () => ({ status: 'ready', duetDataPath: '/data' }) as AppState,
      updateAppState: vi.fn(),
      setDeployStatus: vi.fn(),
      runMigrations: vi.fn(),
      getMigrationStatus: () => ({ critical: null, workspaceErrors: [], migratedCount: 0 }),
      agents: { getAgents: vi.fn(), refreshAgents: vi.fn(), configureAgents: vi.fn() }
    })
    await handlers.get('backend:restart')!(null)
    expect(cli.runBackendCommand.mock.calls.map((call) => call[1])).toEqual(['restart'])
  })
})

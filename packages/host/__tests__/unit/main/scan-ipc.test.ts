/*
 * The "Сканировать" button must not hide real warnings behind a skipped call (DUE067):
 * Backend answers `skipped` when a scan finished moments ago or ran while the call waited.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { AppState } from '../../../src/core/app-state'
import type { ScanResult } from '../../../src/shared/types'

const handlers = vi.hoisted(() => new Map<string, (...args: unknown[]) => unknown>())
const roots = vi.hoisted(() => ({
  triggerScan: vi.fn(),
  readCachedScan: vi.fn()
}))

vi.mock('electron', () => ({
  ipcMain: {
    on: vi.fn(),
    handle: (name: string, fn: (...args: unknown[]) => unknown) => handlers.set(name, fn)
  },
  app: {},
  dialog: {},
  shell: {},
  BrowserWindow: { getAllWindows: () => [] }
}))
vi.mock('../../../src/core/root-workspaces', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../src/core/root-workspaces')>()),
  ...roots
}))
vi.mock('../../../src/core/config', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../src/core/config')>()),
  readPort: () => 19680
}))

const { setupIpcHandlers } = await import('../../../src/main/ipc-handlers')

const skipped: ScanResult = { status: 'skipped', entities_count: 0, errors: [] }
const lastCompleted: ScanResult = {
  status: 'completed',
  entities_count: 3,
  errors: [{ path: '/x/INDEX.md', reason_code: 'missing_workspace_name', description: 'x' }]
}

describe('root-workspaces:scan', () => {
  beforeEach(() => {
    handlers.clear()
    vi.clearAllMocks()
    setupIpcHandlers({
      getAppState: () => ({ status: 'ready', duetDataPath: '/data' }) as AppState,
      updateAppState: vi.fn(),
      setDeployStatus: vi.fn(),
      runMigrations: vi.fn(),
      getMigrationStatus: () => ({ critical: null, workspaceErrors: [], migratedCount: 0 }),
      agents: { getAgents: vi.fn(), refreshAgents: vi.fn(), configureAgents: vi.fn() }
    } as unknown as Parameters<typeof setupIpcHandlers>[0])
  })

  const scan = (): Promise<ScanResult> =>
    handlers.get('root-workspaces:scan')!() as Promise<ScanResult>

  it('returns a completed scan as is', async () => {
    roots.triggerScan.mockResolvedValue(lastCompleted)
    expect(await scan()).toEqual(lastCompleted)
    expect(roots.readCachedScan).not.toHaveBeenCalled()
  })

  it('shows the last completed scan, warnings included, for a skipped call', async () => {
    roots.triggerScan.mockResolvedValue(skipped)
    roots.readCachedScan.mockReturnValue(lastCompleted)
    expect(await scan()).toEqual(lastCompleted)
    expect(roots.readCachedScan).toHaveBeenCalledWith('/data')
  })

  it('keeps the skipped answer when no scan has completed yet', async () => {
    roots.triggerScan.mockResolvedValue(skipped)
    roots.readCachedScan.mockReturnValue(null)
    expect(await scan()).toEqual(skipped)
  })
})

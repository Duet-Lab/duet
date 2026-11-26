import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest'
import { readFileSync, writeFileSync } from 'fs'
import { join } from 'path'
import { createTestContext, writeTestConfig, type TestContext } from '../../helpers'
import {
  ensureConfigDefaults,
  readDoNotDeployGlobalPrompts,
  readSettingsConfig
} from '../../../src/core/config'
import { checkAppState, type AppState } from '../../../src/core/app-state'
import { setupIpcHandlers, type IpcHandlersContext } from '../../../src/main/ipc-handlers'

const handlers = vi.hoisted(() => new Map<string, (...args: unknown[]) => unknown>())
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

const CHANNEL = 'config:set-do-not-deploy-global-prompts'

describe('Do Not Deploy Global Prompts', () => {
  let ctx: TestContext
  let context: IpcHandlersContext
  let settingsPath: string

  beforeEach(() => {
    ctx = createTestContext()
    writeTestConfig(ctx.configFile, {
      duetDataPath: ctx.duetDataDir,
      duetConfigPath: ctx.duetConfigDir,
      machine: 'test'
    })
    ensureConfigDefaults(ctx.duetConfigDir, 'test')
    settingsPath = join(ctx.duetConfigDir, 'settings.json')
    context = {
      getAppState: checkAppState,
      updateAppState: vi.fn(),
      setDeployStatus: vi.fn(),
      runMigrations: vi.fn(),
      getMigrationStatus: () => ({ critical: null, workspaceErrors: [], migratedCount: 0 }),
      agents: {
        getAgents: () => null,
        refreshAgents: () => null,
        configureAgents: vi.fn()
      }
    }
    handlers.clear()
    setupIpcHandlers(context)
  })
  afterEach(() => ctx.cleanup())

  it('is on by default, without writing the key', () => {
    expect(readSettingsConfig()).not.toHaveProperty('do_not_deploy_global_prompts')
    expect(readDoNotDeployGlobalPrompts()).toBe(true)
    expect(checkAppState().doNotDeployGlobalPrompts).toBe(true)
  })

  it.each([null, 'false', 0, {}])('reads a non-boolean value %j as on', (value) => {
    const settings = JSON.parse(readFileSync(settingsPath, 'utf-8'))
    writeFileSync(
      settingsPath,
      JSON.stringify({ ...settings, do_not_deploy_global_prompts: value })
    )
    expect(readDoNotDeployGlobalPrompts()).toBe(true)
  })

  it('saves the option in shared settings, keeps other fields, and configures nothing', () => {
    const before = readSettingsConfig()
    const state = handlers.get(CHANNEL)!(null, false) as AppState
    expect(state.doNotDeployGlobalPrompts).toBe(false)
    expect(readSettingsConfig()).toEqual({ ...before, do_not_deploy_global_prompts: false })
    expect(context.updateAppState).toHaveBeenCalledOnce()
    expect(context.agents.configureAgents).not.toHaveBeenCalled()

    handlers.get(CHANNEL)!(null, true)
    expect(readDoNotDeployGlobalPrompts()).toBe(true)
  })

  it('refuses a non-boolean value without publishing state', () => {
    expect(() => handlers.get(CHANNEL)!(null, 'yes')).toThrow(/must be a boolean/)
    expect(readSettingsConfig()).not.toHaveProperty('do_not_deploy_global_prompts')
    expect(context.updateAppState).not.toHaveBeenCalled()
  })

  it('does not write when schema migration is critically blocked', () => {
    context.getMigrationStatus = () => ({
      critical: {
        file: 'settings',
        path: settingsPath,
        reason_code: 'invalid_json',
        description: 'settings.json is broken'
      },
      workspaceErrors: [],
      migratedCount: 0
    })
    expect(() => handlers.get(CHANNEL)!(null, false)).toThrow(/settings.json is broken/)
    expect(readDoNotDeployGlobalPrompts()).toBe(true)
  })
})

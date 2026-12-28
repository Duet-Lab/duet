/*
 * ЧТО: IPC handlers для связи main ↔ renderer.
 * ЗАЧЕМ: Регистрирует все обработчики IPC в одном месте.
 * КТО ИСПОЛЬЗУЕТ: main process при инициализации.
 */
import { app, ipcMain, dialog, shell, BrowserWindow } from 'electron'
import { existsSync } from 'fs'
import { join } from 'path'
import {
  getConfigFile,
  readConfig,
  writeConfig,
  readPort,
  readMachineConfig,
  setMachineConfigKey,
  ensureConfigDefaults,
  isValidMachineName,
  saveUserName
} from '../core/config'
import { copyDuetDataReadme } from '../core/deploy'
import { installClaudeWrapper, claudeWrapperLogLine } from '../core/claudeWrapper'
import {
  DUET_CLI_INSTALL_URL,
  findDuetCli,
  runBackendCommand,
  type CliBackendStatus
} from '../core/duet-cli'
import { fixAgentIssue } from '../core/ai-clients'
import { listBackendSources } from '../core/backend-sources'
import type { HostSync } from '../core/host-sync'
import {
  addRootWorkspaceFolder,
  getResolvedRootWorkspaceFolders,
  saveRootWorkspaceFolders,
  triggerScan,
  readCachedScan,
  readCachedWorkspaces
} from '../core/root-workspaces'
import type {
  AgentInfo,
  AppState,
  RootWorkspaceEntry,
  DeployStatus,
  BackendStatus,
  ScanResult,
  WorkspacesCache,
  MigrationResult
} from '../shared/types'

// =============================================================================
// ТИПЫ
// =============================================================================

export interface IpcHandlersContext {
  getAppState: () => AppState
  updateAppState: () => void
  setDeployStatus: (status: DeployStatus) => void
  /** Запустить полный startup-sweep миграции. Обновляет module-state main/index.ts. */
  runMigrations: () => Promise<MigrationResult>
  /** Прочитать кешированный результат последней миграции. */
  getMigrationStatus: () => MigrationResult
  /** Owner of the agent status (see core/host-sync.ts). */
  agents: Pick<HostSync, 'getAgents' | 'refreshAgents' | 'configureAgents'>
}

let deployStatus: DeployStatus = { state: 'idle' }

function setDeployStatus(status: DeployStatus, context?: IpcHandlersContext): void {
  deployStatus = status
  context?.setDeployStatus(status)
  for (const win of BrowserWindow.getAllWindows()) {
    win.webContents.send('deploy:status-changed', status)
  }
}

function sendDeployLog(message: string): void {
  for (const win of BrowserWindow.getAllWindows()) {
    win.webContents.send('deploy:log', message)
  }
}

function broadcastBackendStatus(status: BackendStatus): void {
  for (const win of BrowserWindow.getAllWindows()) {
    win.webContents.send('backend:status-changed', status)
  }
}

// =============================================================================
// BACKEND, THROUGH THE `duet` COMMAND
// =============================================================================

/** Shown wherever Host would run `duet` and can't find it. */
export const DUET_CLI_MISSING = `Duet CLI не установлен. Передайте агенту инструкцию по установке: ${DUET_CLI_INSTALL_URL}`

// The last status the command reported, and whether the command was found at all. Host
// reads both synchronously (tray, wizard) and refreshes them after every backend action.
let cliStatus: CliBackendStatus | null = null
let cliMissing = false
let isStarting = false
// The status a failed deploy left. The failure stays the deploy status until the
// backend's status changes, for example after an agent fixed and redeployed it.
let statusAtFailure: string | null = null

const statusKey = (status: CliBackendStatus | null): string =>
  JSON.stringify([status?.installed ?? null, status?.running?.version ?? null])

/** Run `duet backend <action>` for the installation this Host manages: its own pointer file. */
const backendCommand = (
  action: Parameters<typeof runBackendCommand>[1],
  options: Omit<Parameters<typeof runBackendCommand>[2] & object, 'pointer'> = {}
): Promise<CliBackendStatus> =>
  runBackendCommand(duetCli(), action, { ...options, pointer: getConfigFile() })

/** The `duet` executable; records and throws when there is none. */
function duetCli(): string {
  const cli = findDuetCli()
  cliMissing = cli === null
  if (!cli) throw new Error(DUET_CLI_MISSING)
  return cli
}

function toBackendStatus(status: CliBackendStatus): BackendStatus {
  return status.running
    ? { state: 'running', version: status.running.version, uptime: status.running.uptime_seconds }
    : { state: 'stopped' }
}

/** Ask the command for the backend's status and remember it. */
export async function refreshBackendStatus(): Promise<BackendStatus> {
  try {
    cliStatus = await backendCommand('status')
    return toBackendStatus(cliStatus)
  } catch (e) {
    cliStatus = null
    return { state: 'error', error: e instanceof Error ? e.message : String(e) }
  }
}

/** Why the tray and the wizard should warn about the backend, from the last status; or null. */
export function backendWarning(): string | null {
  if (cliMissing) return DUET_CLI_MISSING
  if (cliStatus?.state === 'not_installed') return 'Backend не установлен'
  if (cliStatus?.state === 'restart_needed') {
    return `Установлена ${cliStatus.installed}, работает ${cliStatus.running?.version}: нужен перезапуск`
  }
  return null
}

/** The deploy status the window shows: a deploy under way or failed, else what is installed. */
export function resolveDeployStatus(active: DeployStatus): DeployStatus {
  if (active.state === 'deploying') return active
  if (active.state === 'error' && statusKey(cliStatus) === statusAtFailure) return active
  if (cliMissing) return { state: 'error', error: DUET_CLI_MISSING }
  if (!cliStatus?.installed) return { state: 'idle' }
  const warningReason = backendWarning()
  return {
    state: 'deployed',
    version: cliStatus.installed,
    ...(warningReason ? { warningReason } : {})
  }
}

/**
 * Start the backend unless it runs (auto-start and the Start button). The server belongs to
 * no caller: closing Host doesn't stop it.
 *
 * A critical migration status (settings or machine config invalid or of a future version)
 * keeps the backend from starting; the error points to DuetPathsPage.
 */
export async function ensureBackendRunning(migrationStatus: MigrationResult): Promise<boolean> {
  if (migrationStatus.critical) {
    broadcastBackendStatus({ state: 'error', error: migrationStatus.critical.description })
    return false
  }
  if (isStarting) return false
  isStarting = true
  broadcastBackendStatus({ state: 'starting', message: 'Запуск backend...' })
  try {
    cliStatus = await backendCommand('start')
    broadcastBackendStatus(toBackendStatus(cliStatus))
    return cliStatus.running !== null
  } catch (e) {
    broadcastBackendStatus({ state: 'error', error: e instanceof Error ? e.message : String(e) })
    return false
  } finally {
    isStarting = false
  }
}

/** Stop or restart the backend (the Stop and Restart buttons): one command each. */
export async function changeBackend(action: 'stop' | 'restart'): Promise<void> {
  broadcastBackendStatus(
    action === 'stop'
      ? { state: 'stopping' }
      : { state: 'starting', message: 'Перезапуск backend...' }
  )
  try {
    cliStatus = await backendCommand(action)
    broadcastBackendStatus(toBackendStatus(cliStatus))
  } catch (e) {
    broadcastBackendStatus({ state: 'error', error: e instanceof Error ? e.message : String(e) })
  }
}

// =============================================================================
// SETUP
// =============================================================================

/**
 * Регистрирует все IPC handlers.
 */
export const setupIpcHandlers = (context: IpcHandlersContext): void => {
  ipcMain.on('ping', () => console.log('pong'))

  // Получить текущий AppState
  ipcMain.handle('app:get-state', () => {
    return context.getAppState()
  })

  // Диалог выбора папки
  ipcMain.handle('dialog:select-folder', async (_event, defaultPath?: string) => {
    const result = await dialog.showOpenDialog({
      properties: ['openDirectory'],
      title: 'Выберите папку',
      ...(defaultPath ? { defaultPath } : {})
    })
    if (result.canceled || result.filePaths.length === 0) {
      return null
    }
    return result.filePaths[0]
  })

  // Сохранить pointer файл (~/.org.ve68.duet) + создать дефолтные конфиги
  // Supports partial saves: missing fields are preserved from current config.
  //
  // После любых изменений в pointer'е, влияющих на конфиги (`duetConfigPath`, `machine`),
  // прогоняем startup-sweep миграции — settings.json и {machine}.json могут оказаться
  // legacy/future, и backend нельзя запускать без этой проверки.
  ipcMain.handle(
    'config:save-pointer',
    async (
      _event,
      config: { duetDataPath?: string; duetConfigPath?: string; machine?: string }
    ) => {
      // Validate machine name before writing anything
      const machine = config.machine?.trim()
      if (machine !== undefined && !isValidMachineName(machine)) {
        throw new Error(
          `Invalid machine name: "${machine}". Use alphanumeric characters, hyphens, underscores, dots.`
        )
      }

      const existing = readConfig()
      const merged = {
        duetDataPath: config.duetDataPath ?? existing.duetDataPath,
        duetConfigPath: config.duetConfigPath ?? existing.duetConfigPath,
        machine: machine ?? existing.machine
      }
      writeConfig(merged)
      if (merged.duetConfigPath && merged.machine) {
        ensureConfigDefaults(merged.duetConfigPath, merged.machine)
      }
      // Re-run migration sweep if config-relevant fields changed (or first set).
      const configChanged =
        merged.duetConfigPath !== existing.duetConfigPath || merged.machine !== existing.machine
      if (configChanged) {
        await context.runMigrations()
      }
      context.updateAppState()
      return context.getAppState()
    }
  )

  ipcMain.handle('config:set-user-name', (_event, name: unknown) => {
    const critical = context.getMigrationStatus().critical
    if (critical) throw new Error(`Cannot save user name: ${critical.description}`)
    saveUserName(name)
    context.updateAppState()
    return context.getAppState()
  })

  // Открыть путь в Finder/Explorer
  ipcMain.handle('shell:open-path', async (_event, path: string) => {
    const error = await shell.openPath(path)
    if (error) console.error(`shell.openPath failed: ${error}`)
  })

  // Переключить deploy channel (dev / prod)
  ipcMain.handle('config:set-deploy-channel', (_event, channel: 'dev' | 'prod') => {
    setMachineConfigKey('deployChannel', channel)
    context.updateAppState()
    return context.getAppState()
  })

  // DEV backend sources: the main clone and the worktrees of ticket branches beside it
  ipcMain.handle('config:get-backend-sources', () => {
    const current = readMachineConfig()?.devBackendPath
    const path = typeof current === 'string' ? current : undefined
    return { current: path ?? null, sources: listBackendSources(path) }
  })

  // Choose the DEV backend source; only a listed one is accepted
  ipcMain.handle('config:set-dev-backend-path', (_event, path: string) => {
    const current = readMachineConfig()?.devBackendPath
    const sources = listBackendSources(typeof current === 'string' ? current : undefined)
    if (!sources.some((s) => s.path === path)) {
      throw new Error('Этот источник бэкенда не найден рядом с текущим')
    }
    setMachineConfigKey('devBackendPath', path)
    context.updateAppState()
    return context.getAppState()
  })

  // === Deploy ===

  ipcMain.handle('deploy:get-status', async () => {
    await refreshBackendStatus()
    return resolveDeployStatus(deployStatus)
  })

  ipcMain.handle('deploy:start', async () => {
    if (deployStatus.state === 'deploying') {
      throw new Error('Deploy already in progress')
    }
    const state = context.getAppState()
    if (state.status !== 'ready' || !state.duetDataPath) {
      throw new Error('App not ready for deploy')
    }
    const duetDataPath = state.duetDataPath

    // DEV deploys the chosen source; PROD, the backend that ships inside the app.
    const machineConfig = readMachineConfig()
    const isDev = machineConfig?.deployChannel === 'dev'
    const source = isDev
      ? typeof machineConfig?.devBackendPath === 'string'
        ? machineConfig.devBackendPath
        : undefined
      : join(getResourcesPath(), 'backend')
    if (!isDev && !existsSync(source as string)) {
      throw new Error(
        'PROD-деплой недоступен в dev-режиме. Соберите приложение или переключитесь на DEV.'
      )
    }

    setDeployStatus({ state: 'deploying', message: 'Начинаю деплой...' }, context)
    const log = (message: string): void => {
      sendDeployLog(message)
      setDeployStatus({ state: 'deploying', message }, context)
    }
    try {
      cliStatus = await backendCommand('deploy', { source, onProgress: log })
      broadcastBackendStatus(toBackendStatus(cliStatus))
      // What belongs to Host: its README in DuetData, the Claude wrapper for VS Code (its
      // outcome is only logged), and the AI clients connected to the backend's MCP server.
      copyDuetDataReadme(hostResource('duetdata-readme.md'), duetDataPath)
      const wrapper = await installClaudeWrapper({
        duetDataPath,
        hostVersion: app.getVersion(),
        launcherSourcePath: hostResource('claude-wrapper', 'launcher.cs')
      })
      log(claudeWrapperLogLine(wrapper))
      try {
        context.agents.configureAgents(duetDataPath, readPort())
      } catch (e) {
        log(
          `Конфигурация агентов после деплоя не удалась: ${e instanceof Error ? e.message : String(e)}`
        )
      }
      setDeployStatus(resolveDeployStatus({ state: 'idle' }), context)
    } catch (e) {
      const error = e instanceof Error ? e.message : String(e)
      sendDeployLog(`ОШИБКА: ${error}`)
      await refreshBackendStatus()
      statusAtFailure = statusKey(cliStatus)
      setDeployStatus({ state: 'error', error }, context)
    }
    context.updateAppState() // Tray: the warning follows the new status
  })

  // === Backend ===

  // A read: it refreshes the remembered status but publishes nothing (Idle contract).
  ipcMain.handle('backend:get-status', (): Promise<BackendStatus> => refreshBackendStatus())

  ipcMain.handle('backend:start', async () => {
    const migration = context.getMigrationStatus()
    if (migration.critical) {
      throw new Error(`Не могу запустить backend: ${migration.critical.description}`)
    }
    await ensureBackendRunning(migration)
    context.updateAppState()
  })

  ipcMain.handle('backend:stop', async () => {
    await changeBackend('stop')
    context.updateAppState()
  })

  ipcMain.handle('backend:restart', async () => {
    await changeBackend('restart')
    context.updateAppState()
  })

  // === AI Agents ===

  // A read: no detection, no state refresh, no publishing (Idle contract, COMPONENT.md).
  ipcMain.handle('agents:get', (): AgentInfo[] | null => context.agents.getAgents())

  // The explicit "Check" button: the only way to see client edits made outside Host.
  ipcMain.handle('agents:refresh', (): AgentInfo[] | null => {
    context.agents.refreshAgents()
    context.updateAppState()
    return context.agents.getAgents()
  })

  ipcMain.handle('agents:configure', (): AgentInfo[] => {
    const state = context.getAppState()
    if (!state.duetDataPath) return []
    const port = readPort()
    const result = context.agents.configureAgents(state.duetDataPath, port)
    context.updateAppState()
    return result
  })

  ipcMain.handle('agents:fix-issue', (_event, agentId: string, reasonCode: string): boolean => {
    const fixed = fixAgentIssue(agentId, reasonCode)
    if (fixed) {
      context.agents.refreshAgents()
      context.updateAppState()
    }
    return fixed
  })

  // === Root Workspaces ===

  ipcMain.handle('root-workspaces:get', (): RootWorkspaceEntry[] => {
    return getResolvedRootWorkspaceFolders()
  })

  ipcMain.handle('root-workspaces:save', async (_event, folders: string[]): Promise<void> => {
    saveRootWorkspaceFolders(folders)
    // Removing/reordering may clear unresolved-alias warnings; re-sweep so the renderer
    // and tray see the fresh state. Idempotent on already-current files (settings v3,
    // machine v2, context.json v4) — review issue 6.
    await context.runMigrations()
    context.updateAppState()
  })

  ipcMain.handle(
    'root-workspaces:add',
    async (_event, absolutePath: string): Promise<RootWorkspaceEntry[]> => {
      // Throws (root not added) when the new workspace's INDEX.md / context.json can't be
      // written; the renderer shows the error.
      const result = addRootWorkspaceFolder(absolutePath)
      // Sweep picks up legacy/future manifests inside the new folder. Cheap on existing
      // v4 context.json roots. updateAppState pushes the new
      // tray severity (review issue 6: previously skipped, leaving stale warning state).
      await context.runMigrations()
      context.updateAppState()
      return result
    }
  )

  ipcMain.handle('root-workspaces:scan', async (): Promise<ScanResult> => {
    const port = readPort()
    const result = await triggerScan(port)
    // A skipped call (a scan finished moments ago, or ran while this call waited for it)
    // carries no errors of its own: show the last completed scan, which does.
    if (result.status !== 'skipped') return result
    const state = context.getAppState()
    return (state.duetDataPath ? readCachedScan(state.duetDataPath) : null) ?? result
  })

  ipcMain.handle('root-workspaces:get-cached-scan', (): ScanResult | null => {
    const state = context.getAppState()
    if (!state.duetDataPath) return null
    return readCachedScan(state.duetDataPath)
  })

  ipcMain.handle('root-workspaces:get-cached-workspaces', (): WorkspacesCache | null => {
    const state = context.getAppState()
    if (!state.duetDataPath) return null
    return readCachedWorkspaces(state.duetDataPath)
  })

  // === Schema migrations ===

  ipcMain.handle('migrations:get-status', (): MigrationResult => {
    return context.getMigrationStatus()
  })
}

// =============================================================================
// HELPERS
// =============================================================================

function getResourcesPath(): string {
  if (app.isPackaged) {
    return process.resourcesPath
  }
  // Dev mode: extraResources aren't bundled.
  // Symlink or copy resources to resources-dev/ for testing.
  return join(__dirname, '../../resources-dev')
}

/**
 * A file Host ships in its `resources/`: packaged, `<resourcesPath>/resources/`, where
 * extraResources puts it; in dev, the source tree next to out/main/ (as platform/tray.ts
 * resolves tray icons).
 */
function hostResource(...parts: string[]): string {
  return app.isPackaged
    ? join(process.resourcesPath, 'resources', ...parts)
    : join(__dirname, '../../resources', ...parts)
}

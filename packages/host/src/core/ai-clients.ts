/** Connect AI clients to the Duet MCP server.
 * Host writes only a client's Duet MCP entry. Prompts are outside its scope: a workspace
 * prompt is deployed into the workspace folder by Backend.
 * This module has no Electron imports; tests use isolated home directories.
 */
import { existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from 'fs'
import { join } from 'path'
import { isDeepStrictEqual } from 'util'
import { homedir } from 'os'
import { parse as parseToml, stringify as stringifyToml } from 'smol-toml'
import { readDeployedVersion } from './deploy'
import { venvPythonPath } from './backend'
import { atomicWriteJson, readJsonStrict } from './json-io'
import type { AgentInfo, AgentCheckedFile, AgentIssue } from '../shared/types'

// Re-export IPC types (source of truth: shared/types.ts)
export type { AgentStatus, AgentCheckedFile, AgentIssue, AgentInfo } from '../shared/types'

const MCP_CONFIGURED_DETAILS = 'Duet MCP is configured.'

// =============================================================================
// CLAUDE CODE
// =============================================================================

/** Detect + configure Claude Code: the HTTP MCP server in ~/.claude.json. */
export const configureClaudeCode = (port: number): AgentInfo => {
  const claudeDir = join(homedir(), '.claude')
  const claudeJson = join(homedir(), '.claude.json')

  // Detect
  if (!existsSync(claudeDir)) {
    return {
      id: 'claude-code',
      name: 'Claude Code',
      status: 'not_found',
      details:
        'Папка ~/.claude не найдена. Установите Claude Code: npm install -g @anthropic-ai/claude-code'
    }
  }

  try {
    configureClaudeJsonMcp(claudeJson, port)
    return {
      id: 'claude-code',
      name: 'Claude Code',
      status: 'configured',
      details: MCP_CONFIGURED_DETAILS
    }
  } catch (e) {
    return {
      id: 'claude-code',
      name: 'Claude Code',
      status: 'needs_setup',
      details: `Ошибка конфигурации: ${e instanceof Error ? e.message : String(e)}`
    }
  }
}

/**
 * Добавляет/обновляет MCP сервер duet в ~/.claude.json.
 * Формат: { "mcpServers": { "duet": { "type": "http", "url": "http://..." } } }
 */
function configureClaudeJsonMcp(claudeJsonPath: string, port: number): void {
  let config: Record<string, unknown> = {}

  if (existsSync(claudeJsonPath)) {
    try {
      config = JSON.parse(readFileSync(claudeJsonPath, 'utf-8'))
    } catch {
      // Invalid JSON — overwrite
    }
  }

  if (!config.mcpServers || typeof config.mcpServers !== 'object') {
    config.mcpServers = {}
  }

  const mcpServers = config.mcpServers as Record<string, unknown>

  // HTTP MCP pointing to Duet backend
  mcpServers['duet'] = {
    type: 'http',
    url: `http://127.0.0.1:${port}/mcp`
  }

  writeFileSync(claudeJsonPath, JSON.stringify(config, null, 2) + '\n', 'utf-8')
}

// =============================================================================
// CODEX
// =============================================================================

/**
 * Detect + configure Codex.
 *
 * Контракт: ~/.codex/config.toml → [mcp_servers.duet] url (HTTP MCP)
 */
export const configureCodex = (port: number): AgentInfo => {
  const codexDir = getCodexDir()

  // Detect
  if (!existsSync(codexDir)) {
    return {
      id: 'codex',
      name: 'Codex',
      status: 'not_found',
      details: 'Папка ~/.codex не найдена. Codex не установлен.'
    }
  }

  try {
    const configPath = join(codexDir, 'config.toml')

    // Parse existing config or start fresh
    const raw = existsSync(configPath) ? readFileSync(configPath, 'utf-8') : ''
    const config = raw ? parseToml(raw) : ({} as Record<string, unknown>)

    // MCP server: [mcp_servers.duet] — HTTP MCP pointing to backend
    if (!config.mcp_servers || typeof config.mcp_servers !== 'object') {
      config.mcp_servers = {}
    }
    ;(config.mcp_servers as Record<string, unknown>).duet = {
      url: `http://127.0.0.1:${port}/mcp`
    }

    // Remove legacy [mcp.duet] (was incorrectly used before)
    if (config.mcp && typeof config.mcp === 'object') {
      delete (config.mcp as Record<string, unknown>).duet
      if (Object.keys(config.mcp as object).length === 0) delete config.mcp
    }

    writeFileSync(configPath, stringifyToml(config) + '\n', 'utf-8')

    return {
      id: 'codex',
      name: 'Codex',
      status: 'configured',
      details: MCP_CONFIGURED_DETAILS
    }
  } catch (e) {
    return {
      id: 'codex',
      name: 'Codex',
      status: 'needs_setup',
      details: `Ошибка конфигурации: ${e instanceof Error ? e.message : String(e)}`
    }
  }
}

// =============================================================================
// ANTIGRAVITY
// =============================================================================

/**
 * Detect + configure Antigravity (Gemini).
 *
 * Контракт: ~/.gemini/antigravity/mcp_config.json → mcpServers.duet (HTTP MCP)
 */
export const configureAntigravity = (port: number): AgentInfo => {
  const geminiDir = getGeminiDir()

  // Detect
  if (!existsSync(geminiDir)) {
    return {
      id: 'antigravity',
      name: 'Antigravity',
      status: 'not_found',
      details: 'Папка ~/.gemini не найдена. Antigravity не установлен.'
    }
  }

  try {
    const mcpDir = join(geminiDir, 'antigravity')
    const mcpConfigPath = join(mcpDir, 'mcp_config.json')

    mkdirSync(mcpDir, { recursive: true })
    let mcpConfig: Record<string, unknown> = {}
    if (existsSync(mcpConfigPath)) {
      try {
        mcpConfig = JSON.parse(readFileSync(mcpConfigPath, 'utf-8'))
      } catch {
        // Invalid JSON — overwrite
      }
    }
    if (!mcpConfig.mcpServers || typeof mcpConfig.mcpServers !== 'object') {
      mcpConfig.mcpServers = {}
    }
    ;(mcpConfig.mcpServers as Record<string, unknown>).duet = {
      type: 'http',
      serverURL: `http://127.0.0.1:${port}/mcp`
    }
    writeFileSync(mcpConfigPath, JSON.stringify(mcpConfig, null, 2) + '\n', 'utf-8')

    return {
      id: 'antigravity',
      name: 'Antigravity',
      status: 'configured',
      details: MCP_CONFIGURED_DETAILS
    }
  } catch (e) {
    return {
      id: 'antigravity',
      name: 'Antigravity',
      status: 'needs_setup',
      details: `Ошибка конфигурации: ${e instanceof Error ? e.message : String(e)}`
    }
  }
}

// =============================================================================
// CLAUDE DESKTOP
// =============================================================================

/**
 * Detect + configure Claude Desktop.
 *
 * Контракт: `claude_desktop_config.json` → `mcpServers.duet` — stdio-сервер
 *   `command` = Python из `DuetData/.venv`,
 *   `args`    = [`DuetData/backend/mcp_stdio_bridge.py`, `http://127.0.0.1:<port>/mcp/`].
 *
 * Claude Desktop запускает из этого файла только stdio-процессы (`type: "http"` он не
 * читает), поэтому до HTTP MCP backend'а он доходит через мост. Python и мост ставит
 * деплой (venv + DuetData/backend), так что запись одинакова на macOS и Windows и не
 * зависит от Node/npx.
 * Keep the original bridge URL; the backend accepts either spelling without a redirect.
 *
 * Файл принадлежит Claude Desktop (в нём его preferences): меняется только ключ `duet`,
 * атомарно и только если запись отличается; битый JSON не перезаписывается. Desktop
 * читает файл на старте — после настройки его нужно перезапустить.
 */

const CLAUDE_DESKTOP_CONFIG_FILE = 'claude_desktop_config.json'
const MCP_STDIO_BRIDGE_FILE = 'mcp_stdio_bridge.py'

interface StdioServer {
  command: string
  args: string[]
}

/**
 * Папка конфигурации Claude Desktop (документирована на modelcontextprotocol.io,
 * «Connect to local MCP servers»). Linux-сборки официально нет; путь — по XDG.
 * Windows MSIX-установка (Microsoft Store) читает другой путь — не поддержана.
 */
export function claudeDesktopConfigDir(
  platform: NodeJS.Platform = process.platform,
  env: NodeJS.ProcessEnv = process.env,
  home: string = homedir()
): string {
  if (platform === 'darwin') return join(home, 'Library', 'Application Support', 'Claude')
  if (platform === 'win32') return join(env.APPDATA || join(home, 'AppData', 'Roaming'), 'Claude')
  return join(env.XDG_CONFIG_HOME || join(home, '.config'), 'Claude')
}

/** Ожидаемая запись `mcpServers.duet` для Claude Desktop. */
export function claudeDesktopDuetServer(
  duetDataPath: string,
  port: number,
  platform: NodeJS.Platform = process.platform
): StdioServer {
  return {
    command: venvPythonPath(join(duetDataPath, '.venv'), platform),
    args: [join(duetDataPath, 'backend', MCP_STDIO_BRIDGE_FILE), `http://127.0.0.1:${port}/mcp/`]
  }
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}

function sameStdioServer(entry: unknown, expected: StdioServer): boolean {
  if (!isPlainObject(entry)) return false
  return (
    entry.command === expected.command &&
    Array.isArray(entry.args) &&
    JSON.stringify(entry.args) === JSON.stringify(expected.args)
  )
}

export const configureClaudeDesktop = (duetDataPath: string, port: number): AgentInfo => {
  const desktopDir = claudeDesktopConfigDir()
  if (!existsSync(desktopDir)) return detectClaudeDesktop(duetDataPath, port)

  const configPath = join(desktopDir, CLAUDE_DESKTOP_CONFIG_FILE)
  const read = readJsonStrict(configPath)
  let config: Record<string, unknown> = {}
  if (read.kind === 'ok' && isPlainObject(read.data)) {
    config = read.data
  } else if (read.kind !== 'missing') {
    const reason = read.kind === 'ok' ? 'не JSON-объект' : read.error
    return {
      id: 'claude-desktop',
      name: 'Claude Desktop',
      status: 'needs_setup',
      details: `${CLAUDE_DESKTOP_CONFIG_FILE} не читается (${reason}) — Duet его не трогает`,
      checkedFiles: [{ path: configPath, ok: false }]
    }
  }

  try {
    if (!isPlainObject(config.mcpServers)) {
      config.mcpServers = {}
    }
    const mcpServers = config.mcpServers as Record<string, unknown>
    const expected = claudeDesktopDuetServer(duetDataPath, port)
    if (!sameStdioServer(mcpServers.duet, expected)) {
      mcpServers.duet = expected
      atomicWriteJson(configPath, config)
      const info = detectClaudeDesktop(duetDataPath, port)
      return info.status === 'configured'
        ? { ...info, details: `${info.details}. Перезапустите Claude Desktop` }
        : info
    }
  } catch (e) {
    return {
      id: 'claude-desktop',
      name: 'Claude Desktop',
      status: 'needs_setup',
      details: `Ошибка конфигурации: ${e instanceof Error ? e.message : String(e)}`
    }
  }
  return detectClaudeDesktop(duetDataPath, port)
}

/** Inspect or apply the Duet MCP entry in settings.json; detection never writes. */
function positAssistantStatus(port: number, action: 'check' | 'configure'): AgentInfo {
  const client = { id: 'posit-assistant', name: 'Posit Assistant (Positron)' }
  const dir = join(homedir(), '.posit', 'assistant')
  const settings = join(dir, 'settings.json')
  const checkedFile: AgentCheckedFile = { path: settings, ok: false }
  const checkedFiles = [checkedFile]
  try {
    if (!statSync(dir, { throwIfNoEntry: false })?.isDirectory()) {
      return {
        ...client,
        status: 'not_found',
        details: 'Posit Assistant configuration directory not found.'
      }
    }
  } catch (error) {
    return { ...client, status: 'needs_setup', checkedFiles, details: String(error) }
  }

  try {
    const read = readJsonStrict(settings)
    if (read.kind === 'invalid_json' || read.kind === 'read_failed') {
      throw new Error('Cannot read settings.json as strict JSON; file left unchanged.')
    }
    const config = read.kind === 'ok' ? read.data : {}
    if (
      !isPlainObject(config) ||
      (config.mcpServers !== undefined && !isPlainObject(config.mcpServers))
    ) {
      throw new Error('Expected JSON objects for settings and mcpServers; file left unchanged.')
    }
    const servers = config.mcpServers ?? {}
    const expected = { type: 'remote', url: `http://127.0.0.1:${port}/mcp` }
    if (!isDeepStrictEqual(servers.duet, expected)) {
      if (action === 'check') {
        return {
          ...client,
          status: 'needs_setup',
          checkedFiles,
          details: 'Duet MCP settings are missing or outdated.'
        }
      }
      atomicWriteJson(settings, { ...config, mcpServers: { ...servers, duet: expected } })
    }
    checkedFile.ok = true
    return { ...client, status: 'configured', checkedFiles, details: MCP_CONFIGURED_DETAILS }
  } catch (error) {
    return {
      ...client,
      status: 'needs_setup',
      checkedFiles,
      details: `settings.json: ${error instanceof Error ? error.message : String(error)}`
    }
  }
}

// =============================================================================
// DETECT ALL
// =============================================================================

/** Detect all AI clients without configuring them. */
export const detectAgents = (duetDataPath: string, port: number): AgentInfo[] => [
  detectClaudeCode(duetDataPath, port),
  detectCodex(duetDataPath, port),
  detectAntigravity(duetDataPath, port),
  detectClaudeDesktop(duetDataPath, port),
  positAssistantStatus(port, 'check')
]

/**
 * Status of a client whose Duet MCP entry is in `configPath`: configured when the entry
 * is in place (`hasMcp`) and the client has no `issues`.
 */
function mcpEntryStatus(
  client: { id: string; name: string },
  duetDataPath: string,
  configPath: string,
  hasMcp: boolean,
  issues?: AgentIssue[]
): AgentInfo {
  const checkedFiles: AgentCheckedFile[] = [{ path: configPath, ok: hasMcp }]
  if (!hasMcp) {
    return {
      ...client,
      status: 'needs_setup',
      details: 'Duet MCP is not configured.',
      checkedFiles,
      issues
    }
  }
  const version = readDeployedVersion(duetDataPath)
  return {
    ...client,
    status: issues ? 'needs_setup' : 'configured',
    details: issues ? 'Конфигурация настроена, но есть проблемы' : MCP_CONFIGURED_DETAILS,
    version: version ?? undefined,
    checkedFiles,
    issues
  }
}

function detectClaudeCode(duetDataPath: string, port: number): AgentInfo {
  const claudeDir = join(homedir(), '.claude')
  if (!existsSync(claudeDir)) {
    return { id: 'claude-code', name: 'Claude Code', status: 'not_found', details: 'Не установлен' }
  }

  const claudeJsonPath = join(homedir(), '.claude.json')
  const hasMcp = claudeJsonHasDuetMcp(claudeJsonPath, port)
  const issues = checkClaudeCodeIssues(join(claudeDir, 'settings.json'))
  return mcpEntryStatus(
    { id: 'claude-code', name: 'Claude Code' },
    duetDataPath,
    claudeJsonPath,
    hasMcp,
    issues.length > 0 ? issues : undefined
  )
}

/**
 * Проверяет проблемы конфигурации Claude Code.
 * additionalDirectories в settings.json добавляет лишние папки в multi-root
 * workspace VS Code.
 */
function checkClaudeCodeIssues(settingsPath: string): AgentIssue[] {
  const issues: AgentIssue[] = []

  if (!existsSync(settingsPath)) return issues

  try {
    const config = JSON.parse(readFileSync(settingsPath, 'utf-8'))
    const additionalDirs =
      config?.permissions?.additionalDirectories ?? config?.additionalDirectories
    if (Array.isArray(additionalDirs)) {
      if (additionalDirs.length > 0) {
        issues.push({
          reason_code: 'additional_directories',
          description:
            'settings.json содержит additionalDirectories — этот параметр добавляет лишние папки в workspace VS Code. Удалите его.',
          fixable: true
        })
      }
    }
  } catch {
    // Invalid JSON — not our problem here
  }

  return issues
}

function detectCodex(duetDataPath: string, port: number): AgentInfo {
  const codexDir = getCodexDir()
  if (!existsSync(codexDir)) {
    return { id: 'codex', name: 'Codex', status: 'not_found', details: 'Не установлен' }
  }

  const configPath = join(codexDir, 'config.toml')

  if (!existsSync(configPath)) {
    return {
      id: 'codex',
      name: 'Codex',
      status: 'needs_setup',
      details: '~/.codex найдена',
      checkedFiles: [{ path: configPath, ok: false }]
    }
  }

  try {
    const config = parseToml(readFileSync(configPath, 'utf-8'))
    const mcpServers = config.mcp_servers as Record<string, unknown> | undefined
    const duetMcp = mcpServers?.duet as Record<string, unknown> | undefined
    const hasMcp = !!(duetMcp && duetMcp.url === `http://127.0.0.1:${port}/mcp`)
    return mcpEntryStatus({ id: 'codex', name: 'Codex' }, duetDataPath, configPath, hasMcp)
  } catch {
    return {
      id: 'codex',
      name: 'Codex',
      status: 'needs_setup',
      details: '~/.codex найдена',
      checkedFiles: [{ path: configPath, ok: false }]
    }
  }
}

function detectAntigravity(duetDataPath: string, port: number): AgentInfo {
  const geminiDir = getGeminiDir()
  if (!existsSync(geminiDir)) {
    return {
      id: 'antigravity',
      name: 'Antigravity',
      status: 'not_found',
      details: 'Не установлен'
    }
  }

  const mcpConfigPath = join(geminiDir, 'antigravity', 'mcp_config.json')
  return mcpEntryStatus(
    { id: 'antigravity', name: 'Antigravity' },
    duetDataPath,
    mcpConfigPath,
    geminiHasDuetMcp(mcpConfigPath, port)
  )
}

function detectClaudeDesktop(duetDataPath: string, port: number): AgentInfo {
  const desktopDir = claudeDesktopConfigDir()
  if (!existsSync(desktopDir)) {
    return {
      id: 'claude-desktop',
      name: 'Claude Desktop',
      status: 'not_found',
      details: 'Не установлен'
    }
  }

  const configPath = join(desktopDir, CLAUDE_DESKTOP_CONFIG_FILE)
  const expected = claudeDesktopDuetServer(duetDataPath, port)
  const read = readJsonStrict(configPath)
  const mcpServers =
    read.kind === 'ok' && isPlainObject(read.data) ? read.data.mcpServers : undefined
  const hasMcp = isPlainObject(mcpServers) && sameStdioServer(mcpServers.duet, expected)
  const hasPython = existsSync(expected.command)
  const hasBridge = existsSync(expected.args[0])

  const checkedFiles: AgentCheckedFile[] = [
    { path: configPath, ok: hasMcp },
    { path: expected.command, ok: hasPython },
    { path: expected.args[0], ok: hasBridge }
  ]

  if (hasMcp && hasPython && hasBridge) {
    const version = readDeployedVersion(duetDataPath)
    return {
      id: 'claude-desktop',
      name: 'Claude Desktop',
      status: 'configured',
      details: 'MCP настроен (stdio-мост)',
      version: version ?? undefined,
      checkedFiles
    }
  }

  const parts: string[] = []
  if (hasMcp) parts.push('MCP прописан')
  if (!hasPython || !hasBridge) parts.push('мост не развёрнут — запустите деплой backend')
  const detail = parts.length > 0 ? parts.join(', ') : 'Claude Desktop найден'

  return {
    id: 'claude-desktop',
    name: 'Claude Desktop',
    status: 'needs_setup',
    details: detail,
    checkedFiles
  }
}

/** Проверяет наличие mcpServers.duet (HTTP MCP) в ~/.claude.json */
function claudeJsonHasDuetMcp(claudeJsonPath: string, port: number): boolean {
  if (!existsSync(claudeJsonPath)) return false
  try {
    const config = JSON.parse(readFileSync(claudeJsonPath, 'utf-8'))
    const mcp = config?.mcpServers?.duet
    if (!mcp) return false
    return mcp.type === 'http' && mcp.url === `http://127.0.0.1:${port}/mcp`
  } catch {
    return false
  }
}

/** Проверяет наличие mcpServers.duet (HTTP MCP) в Antigravity mcp_config.json */
function geminiHasDuetMcp(mcpConfigPath: string, port: number): boolean {
  if (!existsSync(mcpConfigPath)) return false
  try {
    const config = JSON.parse(readFileSync(mcpConfigPath, 'utf-8'))
    const mcp = config?.mcpServers?.duet
    if (!mcp) return false
    return mcp.type === 'http' && mcp.serverURL === `http://127.0.0.1:${port}/mcp`
  } catch {
    return false
  }
}

/** Connect every installed AI client to the Duet MCP server; return the resulting status. */
export const configureAllAgents = (duetDataPath: string, port: number): AgentInfo[] => {
  const configured = [
    configureClaudeCode(port),
    configureCodex(port),
    configureAntigravity(port),
    configureClaudeDesktop(duetDataPath, port),
    positAssistantStatus(port, 'configure')
  ]
  // Keep write failures visible even when detection passes.
  return detectAgents(duetDataPath, port).map((detected, index) => {
    const result = configured[index]
    return result.status === 'needs_setup'
      ? { ...detected, status: result.status, details: result.details }
      : detected
  })
}

/**
 * Исправляет конкретную проблему агента.
 * Возвращает true если проблема исправлена.
 */
export function fixAgentIssue(agentId: string, reasonCode: string): boolean {
  if (agentId === 'claude-code' && reasonCode === 'additional_directories') {
    return fixClaudeAdditionalDirectories()
  }
  return false
}

/** Удаляет additionalDirectories из ~/.claude/settings.json */
function fixClaudeAdditionalDirectories(): boolean {
  const settingsPath = join(homedir(), '.claude', 'settings.json')
  if (!existsSync(settingsPath)) return false

  try {
    const config = JSON.parse(readFileSync(settingsPath, 'utf-8'))
    let changed = false
    if (config.additionalDirectories) {
      delete config.additionalDirectories
      changed = true
    }
    if (config.permissions?.additionalDirectories) {
      delete config.permissions.additionalDirectories
      changed = true
    }
    if (!changed) return true // Already fixed
    writeFileSync(settingsPath, JSON.stringify(config, null, 2) + '\n', 'utf-8')
    return true
  } catch {
    return false
  }
}

// =============================================================================
// UTILITIES
// =============================================================================

function getCodexDir(): string {
  return process.env.CODEX_HOME || join(homedir(), '.codex')
}

function getGeminiDir(): string {
  return process.env.GEMINI_HOME || join(homedir(), '.gemini')
}

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import {
  chmodSync,
  existsSync,
  mkdirSync,
  readdirSync,
  writeFileSync,
  readFileSync,
  statSync,
  utimesSync
} from 'fs'
import { dirname, join } from 'path'
import { parse as parseToml, stringify as stringifyToml } from 'smol-toml'
import { createTestContext, type TestContext } from '../../helpers'
import { venvPythonPath } from '../../../src/core/backend'

// Mock os.homedir to use test tmp dir
vi.mock('os', async (importOriginal) => {
  const actual = await importOriginal<typeof import('os')>()
  return {
    ...actual,
    homedir: vi.fn()
  }
})

import { homedir } from 'os'
const mockedHomedir = vi.mocked(homedir)

import {
  type AgentInfo,
  configureClaudeCode,
  configureCodex,
  configureAntigravity,
  configureClaudeDesktop,
  claudeDesktopConfigDir,
  claudeDesktopDuetServer,
  detectAgents,
  configureAllAgents,
  fixAgentIssue
} from '../../../src/core/ai-clients'

// Test port for MCP URL
const TEST_PORT = 19680
const MCP_URL = `http://127.0.0.1:${TEST_PORT}/mcp`

/** Lays out what a backend deploy leaves for the stdio bridge: venv Python + bridge script. */
function deployBridge(duetDataDir: string): void {
  const python = venvPythonPath(join(duetDataDir, '.venv'))
  mkdirSync(join(python, '..'), { recursive: true })
  writeFileSync(python, '')
  mkdirSync(join(duetDataDir, 'backend'), { recursive: true })
  writeFileSync(join(duetDataDir, 'backend', 'mcp_stdio_bridge.py'), '')
}

// =============================================================================
// TESTS
// =============================================================================

const savedAppData = process.env.APPDATA
const savedXdgConfigHome = process.env.XDG_CONFIG_HOME

function restoreEnv(key: string, value: string | undefined): void {
  if (value === undefined) delete process.env[key]
  else process.env[key] = value
}

describe('core/ai-clients', () => {
  let ctx: TestContext
  let homeDir: string

  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn())
    ctx = createTestContext()
    homeDir = join(ctx.tmpDir, 'home')
    mkdirSync(homeDir, { recursive: true })
    mockedHomedir.mockReturnValue(homeDir)
    delete process.env.CODEX_HOME
    delete process.env.GEMINI_HOME
    // Claude Desktop's config dir hangs off these on Windows / Linux — keep it inside the test home
    process.env.APPDATA = join(homeDir, 'AppData', 'Roaming')
    process.env.XDG_CONFIG_HOME = join(homeDir, '.config')
  })

  afterEach(() => {
    delete process.env.CODEX_HOME
    delete process.env.GEMINI_HOME
    restoreEnv('APPDATA', savedAppData)
    restoreEnv('XDG_CONFIG_HOME', savedXdgConfigHome)
    vi.unstubAllGlobals()
    ctx.cleanup()
  })

  // ===========================================================================
  // detectAgents
  // ===========================================================================

  describe('detectAgents', () => {
    it('returns not_found when no agents installed', () => {
      const agents = detectAgents(ctx.duetDataDir, TEST_PORT)

      expect(agents).toHaveLength(5)
      expect(agents[0]).toMatchObject({ id: 'claude-code', status: 'not_found' })
      expect(agents[1]).toMatchObject({ id: 'codex', status: 'not_found' })
      expect(agents[2]).toMatchObject({ id: 'antigravity', status: 'not_found' })
      expect(agents[3]).toMatchObject({ id: 'claude-desktop', status: 'not_found' })
      expect(agents[4]).toMatchObject({ id: 'posit-assistant', status: 'not_found' })
    })

    it('returns needs_setup when ~/.claude exists but not configured', () => {
      mkdirSync(join(homeDir, '.claude'), { recursive: true })
      const agents = detectAgents(ctx.duetDataDir, TEST_PORT)
      expect(agents[0]).toMatchObject({ id: 'claude-code', status: 'needs_setup' })
    })

    it('returns needs_setup when ~/.codex exists but not configured', () => {
      mkdirSync(join(homeDir, '.codex'), { recursive: true })
      const agents = detectAgents(ctx.duetDataDir, TEST_PORT)
      expect(agents[1]).toMatchObject({ id: 'codex', status: 'needs_setup' })
    })

    it('returns needs_setup when ~/.gemini exists but not configured', () => {
      mkdirSync(join(homeDir, '.gemini'), { recursive: true })
      const agents = detectAgents(ctx.duetDataDir, TEST_PORT)
      expect(agents[2]).toMatchObject({ id: 'antigravity', status: 'needs_setup' })
    })

    it('respects CODEX_HOME env variable', () => {
      const customCodexDir = join(ctx.tmpDir, 'custom-codex')
      mkdirSync(customCodexDir, { recursive: true })
      process.env.CODEX_HOME = customCodexDir

      const agents = detectAgents(ctx.duetDataDir, TEST_PORT)
      expect(agents[1]).toMatchObject({ id: 'codex', status: 'needs_setup' })
    })

    it('respects GEMINI_HOME env variable', () => {
      const customGeminiDir = join(ctx.tmpDir, 'custom-gemini')
      mkdirSync(customGeminiDir, { recursive: true })
      process.env.GEMINI_HOME = customGeminiDir

      const agents = detectAgents(ctx.duetDataDir, TEST_PORT)
      expect(agents[2]).toMatchObject({ id: 'antigravity', status: 'needs_setup' })
    })

    it('returns configured for Claude Code when the MCP entry matches', () => {
      mkdirSync(join(homeDir, '.claude'), { recursive: true })
      const claudeJson = join(homeDir, '.claude.json')
      writeFileSync(
        claudeJson,
        JSON.stringify({ mcpServers: { duet: { type: 'http', url: MCP_URL } } })
      )

      const agents = detectAgents(ctx.duetDataDir, TEST_PORT)

      expect(agents[0]).toMatchObject({ id: 'claude-code', status: 'configured' })
      expect(agents[0].checkedFiles).toEqual([{ path: claudeJson, ok: true }])
    })

    it('names a missing Duet MCP entry and the file it belongs to', () => {
      mkdirSync(join(homeDir, '.claude'), { recursive: true })
      const [claude] = detectAgents(ctx.duetDataDir, TEST_PORT)
      expect(claude.status).toBe('needs_setup')
      expect(claude.details).toBe('Duet MCP is not configured.')
      expect(claude.checkedFiles).toEqual([{ path: join(homeDir, '.claude.json'), ok: false }])
    })

    it('returns needs_setup when the MCP entries point at another port', () => {
      for (const dir of ['.claude', '.codex', '.gemini', join('.posit', 'assistant')]) {
        mkdirSync(join(homeDir, dir), { recursive: true })
      }
      configureAllAgents(ctx.duetDataDir, TEST_PORT + 1)

      const found = detectAgents(ctx.duetDataDir, TEST_PORT).filter((a) => a.status !== 'not_found')

      expect(found.map((a) => [a.id, a.status])).toEqual([
        ['claude-code', 'needs_setup'],
        ['codex', 'needs_setup'],
        ['antigravity', 'needs_setup'],
        ['posit-assistant', 'needs_setup']
      ])
    })

    it('returns configured for Codex when config.toml has the MCP entry', () => {
      const configPath = join(homeDir, '.codex', 'config.toml')
      mkdirSync(dirname(configPath), { recursive: true })
      writeFileSync(
        configPath,
        stringifyToml({ model: 'o3', mcp_servers: { duet: { url: MCP_URL } } }) + '\n'
      )

      const agents = detectAgents(ctx.duetDataDir, TEST_PORT)
      expect(agents[1]).toMatchObject({ id: 'codex', status: 'configured' })
      expect(agents[1].checkedFiles).toEqual([{ path: configPath, ok: true }])
    })

    it('returns needs_setup for Codex when config.toml has no MCP entry', () => {
      const configPath = join(homeDir, '.codex', 'config.toml')
      mkdirSync(dirname(configPath), { recursive: true })
      writeFileSync(configPath, 'model = "o3"\n')

      const agents = detectAgents(ctx.duetDataDir, TEST_PORT)
      expect(agents[1]).toMatchObject({ id: 'codex', status: 'needs_setup' })
      expect(agents[1].details).toBe('Duet MCP is not configured.')
    })

    it('returns configured for Antigravity when the MCP entry matches', () => {
      const mcpConfig = join(homeDir, '.gemini', 'antigravity', 'mcp_config.json')
      mkdirSync(dirname(mcpConfig), { recursive: true })
      writeFileSync(
        mcpConfig,
        JSON.stringify({ mcpServers: { duet: { type: 'http', serverURL: MCP_URL } } })
      )

      const agents = detectAgents(ctx.duetDataDir, TEST_PORT)
      expect(agents[2]).toMatchObject({ id: 'antigravity', status: 'configured' })
      expect(agents[2].checkedFiles).toEqual([{ path: mcpConfig, ok: true }])
    })

    // --- H1 / H7: round-trip detect after configure ---
    it('detect after configure returns configured (round-trip, idempotent)', () => {
      for (const dir of ['.claude', '.codex', '.gemini']) {
        mkdirSync(join(homeDir, dir), { recursive: true })
      }
      const configured = ['configured', 'configured', 'configured', 'not_found', 'not_found']
      const statuses = (agents: AgentInfo[]): string[] => agents.map((a) => a.status)

      expect(statuses(configureAllAgents(ctx.duetDataDir, TEST_PORT))).toEqual(configured)
      expect(statuses(configureAllAgents(ctx.duetDataDir, TEST_PORT))).toEqual(configured)
      expect(statuses(detectAgents(ctx.duetDataDir, TEST_PORT))).toEqual(configured)
    })
  })

  // ===========================================================================
  // configureClaudeCode
  // ===========================================================================

  describe('configureClaudeCode', () => {
    it('returns not_found when ~/.claude does not exist', () => {
      const result = configureClaudeCode(TEST_PORT)

      expect(result.status).toBe('not_found')
      expect(result.id).toBe('claude-code')
    })

    it('writes HTTP MCP config to ~/.claude.json', () => {
      mkdirSync(join(homeDir, '.claude'), { recursive: true })

      configureClaudeCode(TEST_PORT)

      const claudeJsonPath = join(homeDir, '.claude.json')
      expect(existsSync(claudeJsonPath)).toBe(true)

      const config = JSON.parse(readFileSync(claudeJsonPath, 'utf-8'))
      expect(config.mcpServers).toBeDefined()
      expect(config.mcpServers.duet).toBeDefined()
      expect(config.mcpServers.duet.type).toBe('http')
      expect(config.mcpServers.duet.url).toBe(MCP_URL)
    })

    it('preserves existing MCP entries when adding duet', () => {
      mkdirSync(join(homeDir, '.claude'), { recursive: true })
      const claudeJsonPath = join(homeDir, '.claude.json')
      writeFileSync(
        claudeJsonPath,
        JSON.stringify({
          mcpServers: { 'ai-kit': { command: 'python', args: ['server.py'] } }
        })
      )

      configureClaudeCode(TEST_PORT)

      const config = JSON.parse(readFileSync(claudeJsonPath, 'utf-8'))
      expect(config.mcpServers['ai-kit']).toBeDefined()
      expect(config.mcpServers.duet).toBeDefined()
    })

    it('preserves existing keys in ~/.claude.json', () => {
      mkdirSync(join(homeDir, '.claude'), { recursive: true })
      const claudeJsonPath = join(homeDir, '.claude.json')
      writeFileSync(
        claudeJsonPath,
        JSON.stringify({
          existingKey: 'keep-me',
          mcpServers: { other: { command: 'other-cmd' } }
        })
      )

      configureClaudeCode(TEST_PORT)

      const config = JSON.parse(readFileSync(claudeJsonPath, 'utf-8'))
      expect(config.existingKey).toBe('keep-me')
      expect(config.mcpServers.other).toBeDefined()
      expect(config.mcpServers.duet).toBeDefined()
    })

    it('handles invalid JSON in ~/.claude.json gracefully', () => {
      mkdirSync(join(homeDir, '.claude'), { recursive: true })
      writeFileSync(join(homeDir, '.claude.json'), 'not json {{{')

      const result = configureClaudeCode(TEST_PORT)

      expect(result.status).toBe('configured')
      const config = JSON.parse(readFileSync(join(homeDir, '.claude.json'), 'utf-8'))
      expect(config.mcpServers.duet).toBeDefined()
    })
  })

  // ===========================================================================
  // configureCodex
  // ===========================================================================

  describe('configureCodex', () => {
    it('returns not_found when ~/.codex does not exist', () => {
      const result = configureCodex(TEST_PORT)

      expect(result.status).toBe('not_found')
      expect(result.id).toBe('codex')
    })

    it('adds HTTP MCP section to config.toml', () => {
      mkdirSync(join(homeDir, '.codex'), { recursive: true })

      expect(configureCodex(TEST_PORT).status).toBe('configured')

      const content = readFileSync(join(homeDir, '.codex', 'config.toml'), 'utf-8')
      expect(content).toContain('[mcp_servers.duet]')
      expect(content).toContain(`url = "${MCP_URL}"`)
    })

    it('preserves existing config.toml content', () => {
      const codexDir = join(homeDir, '.codex')
      mkdirSync(codexDir, { recursive: true })
      writeFileSync(join(codexDir, 'config.toml'), 'model = "o3"\n')

      configureCodex(TEST_PORT)

      const content = readFileSync(join(codexDir, 'config.toml'), 'utf-8')
      expect(content).toContain('model = "o3"')
      expect(content).toContain('[mcp_servers.duet]')
    })

    it('leaves an existing model_instructions_file alone', () => {
      const codexDir = join(homeDir, '.codex')
      mkdirSync(codexDir, { recursive: true })
      writeFileSync(join(codexDir, 'config.toml'), 'model_instructions_file = "/old/path"\n')

      configureCodex(TEST_PORT)

      const content = readFileSync(join(codexDir, 'config.toml'), 'utf-8')
      expect(content).toContain('model_instructions_file = "/old/path"')
      expect(content).toContain('[mcp_servers.duet]')
    })

    it('updates existing [mcp_servers.duet] section', () => {
      const codexDir = join(homeDir, '.codex')
      mkdirSync(codexDir, { recursive: true })
      writeFileSync(
        join(codexDir, 'config.toml'),
        '[mcp_servers.duet]\ncommand = "old-command"\nargs = ["old"]\n'
      )

      configureCodex(TEST_PORT)

      const content = readFileSync(join(codexDir, 'config.toml'), 'utf-8')
      expect(content).not.toContain('old-command')
      expect(content).toContain(`url = "${MCP_URL}"`)
    })

    it('migrates legacy [mcp.duet] to [mcp_servers.duet]', () => {
      const codexDir = join(homeDir, '.codex')
      mkdirSync(codexDir, { recursive: true })
      writeFileSync(
        join(codexDir, 'config.toml'),
        'model = "o3"\n\n[mcp.duet]\ncommand = "old-command"\nargs = ["old"]\n'
      )

      configureCodex(TEST_PORT)

      const content = readFileSync(join(codexDir, 'config.toml'), 'utf-8')
      expect(content).not.toContain('[mcp.duet]')
      expect(content).toContain('[mcp_servers.duet]')
      expect(content).toContain(`url = "${MCP_URL}"`)
      expect(content).toContain('model = "o3"')
    })

    it('handles config starting with a section (no root keys)', () => {
      const codexDir = join(homeDir, '.codex')
      mkdirSync(codexDir, { recursive: true })
      writeFileSync(join(codexDir, 'config.toml'), '[mcp_servers.other]\ncommand = "other-cmd"\n')

      configureCodex(TEST_PORT)

      const content = readFileSync(join(codexDir, 'config.toml'), 'utf-8')
      expect(content).toContain('[mcp_servers.duet]')
      expect(content).toContain('[mcp_servers.other]')
      expect(content).toContain('command = "other-cmd"')
    })

    it('handles args with square brackets correctly', () => {
      const codexDir = join(homeDir, '.codex')
      mkdirSync(codexDir, { recursive: true })
      writeFileSync(
        join(codexDir, 'config.toml'),
        '[mcp_servers.duet]\ncommand = "old"\nargs = ["old-server.js", "--data-dir", "/old/path"]\n\n[mcp_servers.other]\ncommand = "keep-me"\n'
      )

      configureCodex(TEST_PORT)

      const content = readFileSync(join(codexDir, 'config.toml'), 'utf-8')
      expect(content).not.toContain('old-server.js')
      expect(content).toContain(`url = "${MCP_URL}"`)
      expect(content).toContain('[mcp_servers.other]')
      expect(content).toContain('command = "keep-me"')
    })

    it('produces valid TOML parseable by smol-toml', async () => {
      const codexDir = join(homeDir, '.codex')
      mkdirSync(codexDir, { recursive: true })

      configureCodex(TEST_PORT)

      const content = readFileSync(join(codexDir, 'config.toml'), 'utf-8')
      const { parse } = await import('smol-toml')
      const parsed = parse(content)
      expect(parsed.mcp_servers).toBeDefined()
      expect((parsed.mcp_servers as Record<string, Record<string, string>>).duet.url).toBe(MCP_URL)
    })

    it('respects CODEX_HOME env variable', () => {
      const customCodexDir = join(ctx.tmpDir, 'custom-codex')
      mkdirSync(customCodexDir, { recursive: true })
      process.env.CODEX_HOME = customCodexDir

      const result = configureCodex(TEST_PORT)

      expect(result.status).toBe('configured')
      expect(existsSync(join(customCodexDir, 'config.toml'))).toBe(true)
    })

    // --- H8: no codex/agents/ directory created ---
    it('does NOT write any custom agent files in ~/.codex/agents/', () => {
      mkdirSync(join(homeDir, '.codex'), { recursive: true })

      configureCodex(TEST_PORT)

      const codexAgentsDir = join(homeDir, '.codex', 'agents')
      expect(existsSync(codexAgentsDir)).toBe(false)
    })
  })

  // ===========================================================================
  // configureAntigravity
  // ===========================================================================

  describe('configureAntigravity', () => {
    it('returns not_found when ~/.gemini does not exist', () => {
      const result = configureAntigravity(TEST_PORT)

      expect(result.status).toBe('not_found')
      expect(result.id).toBe('antigravity')
    })

    it('configures MCP when ~/.gemini exists', () => {
      mkdirSync(join(homeDir, '.gemini'), { recursive: true })

      expect(configureAntigravity(TEST_PORT).status).toBe('configured')

      const mcpPath = join(homeDir, '.gemini', 'antigravity', 'mcp_config.json')
      expect(JSON.parse(readFileSync(mcpPath, 'utf-8')).mcpServers.duet).toEqual({
        type: 'http',
        serverURL: MCP_URL
      })
    })

    it('preserves existing keys in mcp_config.json', () => {
      const geminiDir = join(homeDir, '.gemini')
      mkdirSync(join(geminiDir, 'antigravity'), { recursive: true })
      writeFileSync(
        join(geminiDir, 'antigravity', 'mcp_config.json'),
        JSON.stringify({
          existingKey: 'keep',
          mcpServers: { other: { command: 'other' } }
        })
      )

      configureAntigravity(TEST_PORT)

      const config = JSON.parse(
        readFileSync(join(geminiDir, 'antigravity', 'mcp_config.json'), 'utf-8')
      )
      expect(config.existingKey).toBe('keep')
      expect(config.mcpServers.other).toBeDefined()
      expect(config.mcpServers.duet).toBeDefined()
    })

    it('respects GEMINI_HOME env variable', () => {
      const customGeminiDir = join(ctx.tmpDir, 'custom-gemini')
      mkdirSync(customGeminiDir, { recursive: true })
      process.env.GEMINI_HOME = customGeminiDir

      const result = configureAntigravity(TEST_PORT)

      expect(result.status).toBe('configured')
      expect(existsSync(join(customGeminiDir, 'antigravity', 'mcp_config.json'))).toBe(true)
    })

    // --- H9: no gemini/agents/ directory created ---
    it('does NOT write any custom agent files in ~/.gemini/', () => {
      mkdirSync(join(homeDir, '.gemini'), { recursive: true })

      configureAntigravity(TEST_PORT)

      const geminiAgentsDir = join(homeDir, '.gemini', 'agents')
      expect(existsSync(geminiAgentsDir)).toBe(false)
    })
  })

  // ===========================================================================
  // configureClaudeDesktop
  // ===========================================================================

  describe('claudeDesktopConfigDir', () => {
    it('uses Application Support on macOS', () => {
      expect(claudeDesktopConfigDir('darwin', {}, '/Users/u')).toBe(
        join('/Users/u', 'Library', 'Application Support', 'Claude')
      )
    })

    it('uses %APPDATA% on Windows, falling back to AppData/Roaming', () => {
      expect(
        claudeDesktopConfigDir('win32', { APPDATA: 'C:/Users/u/AppData/Roaming' }, 'C:/Users/u')
      ).toBe(join('C:/Users/u/AppData/Roaming', 'Claude'))
      expect(claudeDesktopConfigDir('win32', {}, 'C:/Users/u')).toBe(
        join('C:/Users/u', 'AppData', 'Roaming', 'Claude')
      )
    })

    it('uses XDG_CONFIG_HOME on Linux, falling back to ~/.config', () => {
      expect(claudeDesktopConfigDir('linux', { XDG_CONFIG_HOME: '/x' }, '/home/u')).toBe(
        join('/x', 'Claude')
      )
      expect(claudeDesktopConfigDir('linux', {}, '/home/u')).toBe(
        join('/home/u', '.config', 'Claude')
      )
    })
  })

  describe('claudeDesktopDuetServer', () => {
    it('runs the bridge with the venv Python and the slash-terminated MCP URL', () => {
      expect(claudeDesktopDuetServer('/data', TEST_PORT, 'darwin')).toEqual({
        command: join('/data', '.venv', 'bin', 'python3'),
        args: [join('/data', 'backend', 'mcp_stdio_bridge.py'), `${MCP_URL}/`]
      })
    })

    it('uses Scripts/python.exe on Windows', () => {
      expect(claudeDesktopDuetServer('/data', TEST_PORT, 'win32').command).toBe(
        join('/data', '.venv', 'Scripts', 'python.exe')
      )
    })
  })

  describe('configureClaudeDesktop', () => {
    const configPath = (): string => join(claudeDesktopConfigDir(), 'claude_desktop_config.json')
    interface DesktopConfig {
      preferences?: unknown
      mcpServers: Record<string, unknown>
    }
    const readConfig = (): DesktopConfig => JSON.parse(readFileSync(configPath(), 'utf-8'))
    const expectedServer = (): ReturnType<typeof claudeDesktopDuetServer> =>
      claudeDesktopDuetServer(ctx.duetDataDir, TEST_PORT)

    it('returns not_found and writes nothing when Claude Desktop is not installed', () => {
      const result = configureClaudeDesktop(ctx.duetDataDir, TEST_PORT)

      expect(result).toMatchObject({ id: 'claude-desktop', status: 'not_found' })
      expect(existsSync(claudeDesktopConfigDir())).toBe(false)
    })

    it('creates the config with the duet stdio server and asks for a restart', () => {
      mkdirSync(claudeDesktopConfigDir(), { recursive: true })
      deployBridge(ctx.duetDataDir)

      const result = configureClaudeDesktop(ctx.duetDataDir, TEST_PORT)

      expect(result.status).toBe('configured')
      expect(result.details).toContain('Перезапустите Claude Desktop')
      expect(readConfig().mcpServers.duet).toEqual(expectedServer())
    })

    it('keeps Desktop preferences and other MCP servers', () => {
      mkdirSync(claudeDesktopConfigDir(), { recursive: true })
      writeFileSync(
        configPath(),
        JSON.stringify({
          preferences: { sidebarMode: 'chat', trusted: ['/Users/u/Мой Диск'] },
          mcpServers: { other: { command: 'other', args: ['x'] } }
        })
      )

      configureClaudeDesktop(ctx.duetDataDir, TEST_PORT)

      const config = readConfig()
      expect(config.preferences).toEqual({ sidebarMode: 'chat', trusted: ['/Users/u/Мой Диск'] })
      expect(config.mcpServers.other).toEqual({ command: 'other', args: ['x'] })
      expect(config.mcpServers.duet).toEqual(expectedServer())
    })

    it('replaces a hand-written npx entry', () => {
      mkdirSync(claudeDesktopConfigDir(), { recursive: true })
      writeFileSync(
        configPath(),
        JSON.stringify({
          mcpServers: { duet: { command: 'npx', args: ['-y', 'mcp-remote', `${MCP_URL}/`] } }
        })
      )

      configureClaudeDesktop(ctx.duetDataDir, TEST_PORT)

      expect(readConfig().mcpServers.duet).toEqual(expectedServer())
    })

    it('does not rewrite the file when the entry already matches', () => {
      mkdirSync(claudeDesktopConfigDir(), { recursive: true })
      deployBridge(ctx.duetDataDir)
      const compact = JSON.stringify({ a: 1, mcpServers: { duet: expectedServer() } })
      writeFileSync(configPath(), compact)

      const result = configureClaudeDesktop(ctx.duetDataDir, TEST_PORT)

      expect(result.status).toBe('configured')
      expect(readFileSync(configPath(), 'utf-8')).toBe(compact)
    })

    it('leaves an unreadable config untouched', () => {
      mkdirSync(claudeDesktopConfigDir(), { recursive: true })
      writeFileSync(configPath(), 'not json {{{')

      const result = configureClaudeDesktop(ctx.duetDataDir, TEST_PORT)

      expect(result.status).toBe('needs_setup')
      expect(result.details).toContain('не читается')
      expect(readFileSync(configPath(), 'utf-8')).toBe('not json {{{')
    })

    it('reports needs_setup while the backend (venv + bridge) is not deployed', () => {
      mkdirSync(claudeDesktopConfigDir(), { recursive: true })

      const result = configureClaudeDesktop(ctx.duetDataDir, TEST_PORT)

      expect(result.status).toBe('needs_setup')
      expect(result.details).toContain('деплой')
      expect(readConfig().mcpServers.duet).toEqual(expectedServer())
      expect(result.checkedFiles?.map((f) => f.ok)).toEqual([true, false, false])
    })

    it('detect agrees with configure (round-trip)', () => {
      mkdirSync(claudeDesktopConfigDir(), { recursive: true })
      deployBridge(ctx.duetDataDir)

      const configured = configureClaudeDesktop(ctx.duetDataDir, TEST_PORT)
      const detected = detectAgents(ctx.duetDataDir, TEST_PORT)[3]

      expect(detected.status).toBe(configured.status)
      expect(detected.checkedFiles).toEqual(configured.checkedFiles)
    })

    it('detect flags a duet entry that points at another port', () => {
      mkdirSync(claudeDesktopConfigDir(), { recursive: true })
      deployBridge(ctx.duetDataDir)
      configureClaudeDesktop(ctx.duetDataDir, TEST_PORT + 1)

      const detected = detectAgents(ctx.duetDataDir, TEST_PORT)[3]

      expect(detected.status).toBe('needs_setup')
      expect(detected.checkedFiles?.[0].ok).toBe(false)
    })
  })

  // ===========================================================================
  // additionalDirectories check
  // ===========================================================================

  describe('additionalDirectories detection', () => {
    it('detects additionalDirectories in Claude Code settings', () => {
      mkdirSync(join(homeDir, '.claude'), { recursive: true })
      writeFileSync(
        join(homeDir, '.claude', 'settings.json'),
        JSON.stringify({
          theme: 'dark',
          additionalDirectories: ['/tmp', '/some/path']
        })
      )

      const agents = detectAgents(ctx.duetDataDir, TEST_PORT)

      expect(agents[0].issues).toBeDefined()
      expect(agents[0].issues).toHaveLength(1)
      expect(agents[0].issues![0].reason_code).toBe('additional_directories')
      expect(agents[0].issues![0].fixable).toBe(true)
      expect(agents[0].status).toBe('needs_setup')
    })

    it('keeps Claude Code in needs_setup for the issue alone, with MCP in place', () => {
      mkdirSync(join(homeDir, '.claude'), { recursive: true })
      writeFileSync(
        join(homeDir, '.claude', 'settings.json'),
        JSON.stringify({ permissions: { additionalDirectories: ['/tmp'] } })
      )

      const [claude] = configureAllAgents(ctx.duetDataDir, TEST_PORT)

      expect(claude.status).toBe('needs_setup')
      expect(claude.issues).toHaveLength(1)
      expect(claude.checkedFiles!.every((f) => f.ok)).toBe(true)
    })

    it('no issue when additionalDirectories is absent', () => {
      mkdirSync(join(homeDir, '.claude'), { recursive: true })
      writeFileSync(join(homeDir, '.claude', 'settings.json'), JSON.stringify({ theme: 'dark' }))
      writeFileSync(
        join(homeDir, '.claude.json'),
        JSON.stringify({ mcpServers: { duet: { type: 'http', url: MCP_URL } } })
      )

      const agents = detectAgents(ctx.duetDataDir, TEST_PORT)

      expect(agents[0].status).toBe('configured')
      expect(agents[0].issues).toBeUndefined()
    })

    it('no issue when additionalDirectories is empty array', () => {
      mkdirSync(join(homeDir, '.claude'), { recursive: true })
      writeFileSync(
        join(homeDir, '.claude', 'settings.json'),
        JSON.stringify({ theme: 'dark', additionalDirectories: [] })
      )

      const agents = detectAgents(ctx.duetDataDir, TEST_PORT)
      expect(agents[0].issues).toBeUndefined()
    })
  })

  // ===========================================================================
  // fixAgentIssue
  // ===========================================================================

  describe('fixAgentIssue', () => {
    it('removes additionalDirectories from Claude Code settings', () => {
      mkdirSync(join(homeDir, '.claude'), { recursive: true })
      const settingsPath = join(homeDir, '.claude', 'settings.json')
      writeFileSync(
        settingsPath,
        JSON.stringify({
          theme: 'dark',
          additionalDirectories: ['/tmp'],
          permissions: { allow: ['Edit'] }
        })
      )

      const result = fixAgentIssue('claude-code', 'additional_directories')

      expect(result).toBe(true)

      const config = JSON.parse(readFileSync(settingsPath, 'utf-8'))
      expect(config.additionalDirectories).toBeUndefined()
      expect(config.theme).toBe('dark')
      expect(config.permissions).toEqual({ allow: ['Edit'] })
    })

    it('returns true when additionalDirectories already absent', () => {
      mkdirSync(join(homeDir, '.claude'), { recursive: true })
      writeFileSync(join(homeDir, '.claude', 'settings.json'), JSON.stringify({ theme: 'dark' }))

      const result = fixAgentIssue('claude-code', 'additional_directories')
      expect(result).toBe(true)
    })

    it('returns false for unknown agent/reason combination', () => {
      const result = fixAgentIssue('unknown', 'unknown_code')
      expect(result).toBe(false)
    })
  })

  // ===========================================================================
  // configureAllAgents
  // ===========================================================================

  describe('Posit Assistant', () => {
    let dir: string
    let settings: string
    const expected = { type: 'remote', url: MCP_URL }
    const posit = (agents: AgentInfo[]): AgentInfo =>
      agents.find((a) => a.id === 'posit-assistant')!
    const check = (): AgentInfo => posit(detectAgents(ctx.duetDataDir, TEST_PORT))
    const configure = (): AgentInfo => posit(configureAllAgents(ctx.duetDataDir, TEST_PORT))

    beforeEach(() => {
      dir = join(homeDir, '.posit', 'assistant')
      mkdirSync(dir, { recursive: true })
      settings = join(dir, 'settings.json')
    })

    it('creates only the settings file, and detection never writes', () => {
      expect(check()).toMatchObject({
        status: 'needs_setup',
        details: 'Duet MCP settings are missing or outdated.',
        checkedFiles: [{ path: settings, ok: false }]
      })
      expect(readdirSync(dir)).toEqual([])

      expect(configure()).toMatchObject({
        status: 'configured',
        checkedFiles: [{ path: settings, ok: true }]
      })
      expect(readdirSync(dir)).toEqual(['settings.json'])
      expect(JSON.parse(readFileSync(settings, 'utf8'))).toEqual({ mcpServers: { duet: expected } })
    })

    it('replaces only the Duet server entry, and skips a matching one', () => {
      const other = { type: 'local', command: ['example'] }
      writeFileSync(
        settings,
        JSON.stringify({
          theme: 'blue',
          mcpServers: {
            other,
            duet: { ...expected, enabled: false }
          }
        })
      )
      expect(configure().status).toBe('configured')
      expect(JSON.parse(readFileSync(settings, 'utf8'))).toEqual({
        theme: 'blue',
        mcpServers: { other, duet: expected }
      })
      utimesSync(settings, 1000, 1000)
      const before = statSync(settings).mtimeMs
      expect(configure().status).toBe('configured')
      expect(statSync(settings).mtimeMs).toBe(before)
    })

    it.each(['{ // comment\n}', '[]', '{"mcpServers":[]}', '{"mcpServers":null}'])(
      'leaves unsupported settings untouched: %s',
      (original) => {
        writeFileSync(settings, original)
        const clients = configureAllAgents(ctx.duetDataDir, TEST_PORT)
        expect(clients.filter((a) => a.status === 'needs_setup').map((a) => a.id)).toEqual([
          'posit-assistant'
        ])
        expect(posit(clients).details).toContain('settings.json')
        expect(check().checkedFiles).toEqual([{ path: settings, ok: false }])
        expect(readFileSync(settings, 'utf8')).toBe(original)
      }
    )

    it('reports a write failure on the right card even after rechecking', () => {
      mkdirSync(settings + '.tmp')
      const clients = configureAllAgents(ctx.duetDataDir, TEST_PORT)
      expect(clients[4]).toMatchObject({ id: 'posit-assistant', status: 'needs_setup' })
      expect(clients[4].details).toContain('settings.json.tmp')
      expect(clients.slice(0, 4).every((a) => a.status === 'not_found')).toBe(true)
    })
  })

  describe('configureAllAgents', () => {
    /** Every file under `dir`, by its path relative to `dir`. */
    const filesUnder = (dir: string): string[] =>
      readdirSync(dir, { recursive: true, withFileTypes: true })
        .filter((entry) => entry.isFile())
        .map((entry) => join(entry.parentPath, entry.name).slice(dir.length + 1))
        .sort()

    /** The config directory of every client, and what the Claude Desktop entry points at. */
    const installClients = (): void => {
      for (const dir of ['.claude', '.codex', '.gemini', join('.posit', 'assistant')]) {
        mkdirSync(join(homeDir, dir), { recursive: true })
      }
      mkdirSync(claudeDesktopConfigDir(), { recursive: true })
      deployBridge(ctx.duetDataDir)
    }

    const allConfigured = [
      ['claude-code', 'configured'],
      ['codex', 'configured'],
      ['antigravity', 'configured'],
      ['claude-desktop', 'configured'],
      ['posit-assistant', 'configured']
    ]
    const statuses = (agents: AgentInfo[]): string[][] => agents.map((a) => [a.id, a.status])

    it('returns results for all agents and creates nothing when none is installed', () => {
      const results = configureAllAgents(ctx.duetDataDir, TEST_PORT)

      expect(statuses(results)).toEqual(allConfigured.map(([id]) => [id, 'not_found']))
      expect(readdirSync(homeDir)).toEqual([])
    })

    it('writes only the MCP config of each found client', () => {
      installClients()
      const dataBefore = filesUnder(ctx.duetDataDir)

      expect(statuses(configureAllAgents(ctx.duetDataDir, TEST_PORT))).toEqual(allConfigured)

      const desktopConfig = join(claudeDesktopConfigDir(), 'claude_desktop_config.json')
      expect(filesUnder(homeDir)).toEqual(
        [
          '.claude.json',
          join('.codex', 'config.toml'),
          join('.gemini', 'antigravity', 'mcp_config.json'),
          desktopConfig.slice(homeDir.length + 1),
          join('.posit', 'assistant', 'settings.json')
        ].sort()
      )
      expect(readdirSync(join(homeDir, '.claude'))).toEqual([])
      expect(filesUnder(ctx.duetDataDir)).toEqual(dataBefore)
    })

    it('sends no request to the backend', () => {
      installClients()
      configureAllAgents(ctx.duetDataDir, TEST_PORT)
      expect(fetch).not.toHaveBeenCalled()
    })

    // The banner that opens the prompt files Duet generates: no marker in a file may make
    // Host treat the file as its own.
    it.each([
      [
        'generated by Duet',
        '<!-- AUTO-GENERATED by Duet from @Duet.git/packages/instructions/duet-core.md — edit the source, not this file -->\n\n# Duet Core'
      ],
      ['written by the user', '# My own prompt']
    ])('leaves prompt files %s and the settings that select them alone', (_name, content) => {
      installClients()
      const codexInstructions = join(homeDir, '.codex', 'duet_instructions.md')
      const files = [
        join(homeDir, '.claude', 'output-styles', 'duet-core.md'),
        join(homeDir, '.claude', 'output-styles', 'duet-executor.md'),
        join(homeDir, '.claude', 'agents', 'duet-vizir.md'),
        codexInstructions,
        join(homeDir, '.gemini', 'GEMINI.md'),
        join(homeDir, '.posit', 'assistant', 'AGENTS.md'),
        join(homeDir, '.kimi-code', 'SYSTEM.md'),
        join(ctx.duetDataDir, 'duet-vizir.md'),
        join(ctx.duetDataDir, 'duet.md')
      ]
      for (const file of files) {
        mkdirSync(dirname(file), { recursive: true })
        writeFileSync(file, content)
      }
      const claudeSettings = join(homeDir, '.claude', 'settings.json')
      const claudeSettingsText = '{"outputStyle":"duet-core","theme":"dark"}'
      writeFileSync(claudeSettings, claudeSettingsText)
      // Not a client Host configures: its MCP file stays as it is, too.
      const kimiMcp = join(homeDir, '.kimi-code', 'mcp.json')
      const kimiMcpText = '{"mcpServers":{"duet":{"url":"http://127.0.0.1:1/mcp"}}}'
      writeFileSync(kimiMcp, kimiMcpText)
      const codexConfig = join(homeDir, '.codex', 'config.toml')
      writeFileSync(codexConfig, stringifyToml({ model_instructions_file: codexInstructions }))

      expect(statuses(configureAllAgents(ctx.duetDataDir, TEST_PORT))).toEqual(allConfigured)
      expect(statuses(detectAgents(ctx.duetDataDir, TEST_PORT))).toEqual(allConfigured)

      for (const file of files) expect(readFileSync(file, 'utf-8'), file).toBe(content)
      expect(readFileSync(claudeSettings, 'utf-8')).toBe(claudeSettingsText)
      expect(readFileSync(kimiMcp, 'utf-8')).toBe(kimiMcpText)
      expect(parseToml(readFileSync(codexConfig, 'utf-8'))).toEqual({
        model_instructions_file: codexInstructions,
        mcp_servers: { duet: { url: MCP_URL } }
      })
    })

    it('keeps a write failure visible when detection passes', () => {
      installClients()
      configureAllAgents(ctx.duetDataDir, TEST_PORT)
      const claudeJson = join(homeDir, '.claude.json')
      chmodSync(claudeJson, 0o444)

      const [claude] = configureAllAgents(ctx.duetDataDir, TEST_PORT)

      expect(claude.status).toBe('needs_setup')
      expect(claude.details).toContain('.claude.json')
      expect(claude.checkedFiles).toEqual([{ path: claudeJson, ok: true }])
    })
  })
})

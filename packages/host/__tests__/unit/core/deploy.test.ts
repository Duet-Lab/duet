/*
 * Unit тесты для src/core/deploy.ts
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { existsSync, mkdirSync, writeFileSync, readFileSync } from 'fs'
import { join } from 'path'
import { createTestContext, type TestContext } from '../../helpers'

// Mock child_process for findPython/setupVenv
vi.mock('child_process', () => ({
  execFile: vi.fn()
}))

import {
  readDeployedVersion,
  isDeployNeeded,
  resolveDeployStatus,
  isDeployWarning,
  compareSemver,
  deployBackend,
  writeVersion,
  findPython,
  validatePython,
  pythonInstallHint,
  runDeploy,
  parseVersionMeta,
  readBuildSha,
  formatDeployTimestamp,
  parseDeployTimestamp,
  isSourceNewer,
  type DeployPaths
} from '../../../src/core/deploy'
import { stopBackend, venvPythonPath, type StopOptions } from '../../../src/core/backend'

/** Instant sleep for tests — no real delay. */
const noSleep: StopOptions = { sleep: async () => {} }

import type { AppState, DeployStatus } from '../../../src/shared/types'

import { execFile } from 'child_process'

const mockedExecFile = vi.mocked(execFile)

// =============================================================================
// HELPERS
// =============================================================================

function createDeployContext(ctx: TestContext): { paths: DeployPaths; resourcesPath: string } {
  const resourcesPath = join(ctx.tmpDir, 'resources')
  const duetDataPath = ctx.duetDataDir

  // Create bundled resources structure
  const aiSrc = join(resourcesPath, 'ai-instructions')
  mkdirSync(aiSrc, { recursive: true })
  writeFileSync(join(aiSrc, 'core_instructions.md'), '# AI Kit Instructions')
  writeFileSync(join(aiSrc, 'extra.md'), '# Extra')

  const backendSrc = join(resourcesPath, 'backend')
  mkdirSync(backendSrc, { recursive: true })
  writeFileSync(join(backendSrc, 'main.py'), 'print("hello")')
  writeFileSync(join(backendSrc, 'requirements.txt'), 'fastapi\nuvicorn')

  const paths: DeployPaths = {
    resourcesPath,
    duetDataPath,
    appVersion: '1.2.3'
  }

  return { paths, resourcesPath }
}

function mockPythonFound(version = 'Python 3.12.0'): void {
  mockedExecFile.mockImplementation((_cmd, _args, _opts, callback) => {
    ;(callback as (err: Error | null, stdout: string, stderr: string) => void)(null, version, '')
    return undefined as ReturnType<typeof execFile>
  })
}

function mockPythonNotFound(): void {
  mockedExecFile.mockImplementation((_cmd, _args, _opts, callback) => {
    ;(callback as (err: Error | null, stdout: string, stderr: string) => void)(
      new Error('not found'),
      '',
      'command not found'
    )
    return undefined as ReturnType<typeof execFile>
  })
}

// =============================================================================
// TESTS
// =============================================================================

describe('core/deploy', () => {
  let ctx: TestContext

  beforeEach(() => {
    ctx = createTestContext()
    vi.clearAllMocks()
  })

  afterEach(() => {
    ctx.cleanup()
  })

  // ===========================================================================
  // parseVersionMeta
  // ===========================================================================

  describe('parseVersionMeta', () => {
    it('parses plain semver', () => {
      expect(parseVersionMeta('1.2.3')).toEqual({
        semver: '1.2.3',
        channel: null,
        identifier: null
      })
    })

    it('parses prod metadata', () => {
      expect(parseVersionMeta('0.1.8+prod_abc1234')).toEqual({
        semver: '0.1.8',
        channel: 'prod',
        identifier: 'abc1234'
      })
    })

    it('parses dev metadata', () => {
      expect(parseVersionMeta('0.1.8+dev_2604041330')).toEqual({
        semver: '0.1.8',
        channel: 'dev',
        identifier: '2604041330'
      })
    })

    it('returns null channel for unknown channel', () => {
      expect(parseVersionMeta('1.0.0+test_foo')).toEqual({
        semver: '1.0.0',
        channel: null,
        identifier: 'foo'
      })
    })

    it('returns null for metadata without underscore', () => {
      expect(parseVersionMeta('1.0.0+nounderscore')).toEqual({
        semver: '1.0.0',
        channel: null,
        identifier: null
      })
    })
  })

  // ===========================================================================
  // readBuildSha
  // ===========================================================================

  describe('readBuildSha', () => {
    it('returns null when BUILD_SHA does not exist', () => {
      expect(readBuildSha(ctx.tmpDir)).toBeNull()
    })

    it('returns SHA when BUILD_SHA exists', () => {
      writeFileSync(join(ctx.tmpDir, 'BUILD_SHA'), 'abc1234\n', 'utf-8')
      expect(readBuildSha(ctx.tmpDir)).toBe('abc1234')
    })
  })

  // ===========================================================================
  // formatDeployTimestamp / parseDeployTimestamp
  // ===========================================================================

  describe('deploy timestamps', () => {
    it('formats date as YYMMDDHHMM', () => {
      const date = new Date(2026, 3, 4, 13, 30) // April 4, 2026 13:30
      expect(formatDeployTimestamp(date)).toBe('2604041330')
    })

    it('parses YYMMDDHHMM back to Date', () => {
      const parsed = parseDeployTimestamp('2604041330')
      expect(parsed).not.toBeNull()
      expect(parsed!.getFullYear()).toBe(2026)
      expect(parsed!.getMonth()).toBe(3) // April (0-indexed)
      expect(parsed!.getDate()).toBe(4)
      expect(parsed!.getHours()).toBe(13)
      expect(parsed!.getMinutes()).toBe(30)
    })

    it('roundtrips correctly', () => {
      const date = new Date(2025, 11, 25, 9, 5) // Dec 25, 2025 09:05
      const ts = formatDeployTimestamp(date)
      const parsed = parseDeployTimestamp(ts)
      expect(parsed!.getTime()).toBe(date.getTime())
    })

    it('returns null for invalid timestamp', () => {
      expect(parseDeployTimestamp('short')).toBeNull()
      expect(parseDeployTimestamp('abcdefghij')).toBeNull()
    })
  })

  // ===========================================================================
  // isSourceNewer
  // ===========================================================================

  describe('isSourceNewer', () => {
    it('returns false for nonexistent directory', () => {
      expect(isSourceNewer(join(ctx.tmpDir, 'nonexistent'), new Date())).toBe(false)
    })

    it('returns false when no .py files are newer', () => {
      const dir = join(ctx.tmpDir, 'backend')
      mkdirSync(dir, { recursive: true })
      writeFileSync(join(dir, 'main.py'), 'print("hello")')

      // Use a future date as "since" — file is definitely older
      const future = new Date(Date.now() + 60_000)
      expect(isSourceNewer(dir, future)).toBe(false)
    })

    it('returns true when .py file is newer than since', () => {
      const dir = join(ctx.tmpDir, 'backend')
      mkdirSync(dir, { recursive: true })
      writeFileSync(join(dir, 'main.py'), 'print("hello")')

      // Use a past date as "since" — file is definitely newer
      const past = new Date(Date.now() - 60_000)
      expect(isSourceNewer(dir, past)).toBe(true)
    })

    it('ignores non-.py files', () => {
      const dir = join(ctx.tmpDir, 'backend')
      mkdirSync(dir, { recursive: true })
      writeFileSync(join(dir, 'readme.md'), '# Hello')

      const past = new Date(Date.now() - 60_000)
      expect(isSourceNewer(dir, past)).toBe(false)
    })

    it('skips dev artifact directories', () => {
      const dir = join(ctx.tmpDir, 'backend')
      mkdirSync(join(dir, '__pycache__'), { recursive: true })
      writeFileSync(join(dir, '__pycache__', 'main.cpython-312.pyc'), '')
      mkdirSync(join(dir, '.venv', 'lib'), { recursive: true })
      writeFileSync(join(dir, '.venv', 'lib', 'site.py'), '')

      const past = new Date(Date.now() - 60_000)
      expect(isSourceNewer(dir, past)).toBe(false)
    })

    it('finds .py files in subdirectories', () => {
      const dir = join(ctx.tmpDir, 'backend')
      mkdirSync(join(dir, 'core'), { recursive: true })
      writeFileSync(join(dir, 'core', 'api.py'), 'pass')

      const past = new Date(Date.now() - 60_000)
      expect(isSourceNewer(dir, past)).toBe(true)
    })
  })

  // ===========================================================================
  // compareSemver
  // ===========================================================================

  describe('compareSemver', () => {
    it('returns 0 for equal versions', () => {
      expect(compareSemver('1.2.3', '1.2.3')).toBe(0)
    })

    it('compares major version', () => {
      expect(compareSemver('2.0.0', '1.0.0')).toBe(1)
      expect(compareSemver('1.0.0', '2.0.0')).toBe(-1)
    })

    it('compares minor version', () => {
      expect(compareSemver('1.3.0', '1.2.0')).toBe(1)
      expect(compareSemver('1.2.0', '1.3.0')).toBe(-1)
    })

    it('compares patch version', () => {
      expect(compareSemver('1.2.4', '1.2.3')).toBe(1)
      expect(compareSemver('1.2.3', '1.2.4')).toBe(-1)
    })

    it('handles missing parts as 0', () => {
      expect(compareSemver('1', '1.0.0')).toBe(0)
      expect(compareSemver('1.2', '1.2.0')).toBe(0)
    })

    it('handles invalid input as 0.0.0', () => {
      expect(compareSemver('invalid', '0.0.0')).toBe(0)
      expect(compareSemver('invalid', '0.0.1')).toBe(-1)
    })

    it('strips build metadata before comparing', () => {
      expect(compareSemver('1.2.3+prod_abc', '1.2.3')).toBe(0)
      expect(compareSemver('1.2.3', '1.2.3+dev_123')).toBe(0)
      expect(compareSemver('1.2.3+prod_abc', '1.2.3+dev_xyz')).toBe(0)
      expect(compareSemver('1.2.4+prod_abc', '1.2.3+prod_def')).toBe(1)
    })
  })

  // ===========================================================================
  // readDeployedVersion
  // ===========================================================================

  describe('readDeployedVersion', () => {
    it('returns null when VERSION file does not exist', () => {
      expect(readDeployedVersion(ctx.duetDataDir)).toBeNull()
    })

    it('returns version string when VERSION exists', () => {
      const backendDir = join(ctx.duetDataDir, 'backend')
      mkdirSync(backendDir, { recursive: true })
      writeFileSync(join(backendDir, 'VERSION'), '1.0.0')

      expect(readDeployedVersion(ctx.duetDataDir)).toBe('1.0.0')
    })

    it('trims whitespace from VERSION', () => {
      const backendDir = join(ctx.duetDataDir, 'backend')
      mkdirSync(backendDir, { recursive: true })
      writeFileSync(join(backendDir, 'VERSION'), '  1.0.0\n ')

      expect(readDeployedVersion(ctx.duetDataDir)).toBe('1.0.0')
    })
  })

  // ===========================================================================
  // isDeployNeeded
  // ===========================================================================

  describe('isDeployNeeded', () => {
    it('returns true when no VERSION file', () => {
      const { paths } = createDeployContext(ctx)
      expect(isDeployNeeded(paths)).toBe(true)
    })

    it('returns true when version mismatch', () => {
      const { paths } = createDeployContext(ctx)
      const backendDir = join(ctx.duetDataDir, 'backend')
      mkdirSync(backendDir, { recursive: true })
      writeFileSync(join(backendDir, 'VERSION'), '0.9.0')

      expect(isDeployNeeded(paths)).toBe(true)
    })

    it('returns false when version matches', () => {
      const { paths } = createDeployContext(ctx)
      const backendDir = join(ctx.duetDataDir, 'backend')
      mkdirSync(backendDir, { recursive: true })
      writeFileSync(join(backendDir, 'VERSION'), '1.2.3')

      expect(isDeployNeeded(paths)).toBe(false)
    })

    it('returns false on downgrade (deployed newer than app)', () => {
      const { paths } = createDeployContext(ctx)
      const backendDir = join(ctx.duetDataDir, 'backend')
      mkdirSync(backendDir, { recursive: true })
      writeFileSync(join(backendDir, 'VERSION'), '2.0.0')

      expect(isDeployNeeded(paths)).toBe(false)
    })
  })

  // ===========================================================================
  // resolveDeployStatus
  // ===========================================================================

  describe('resolveDeployStatus', () => {
    const readyState: AppState = {
      status: 'ready',
      duetDataPath: '', // will be set per test
      duetConfigPath: '/config',
      machine: 'test',
      userName: 'Human',
      userNameError: null,
      pathExists: true,
      deployChannel: 'prod',
      pythonPath: null,
      hasDevBackendPath: false
    }

    it('returns idle when app not ready', () => {
      const state: AppState = { ...readyState, status: 'no_config', duetDataPath: null }
      const result = resolveDeployStatus(state, '1.0.0', { state: 'idle' })
      expect(result).toEqual({ state: 'idle' })
    })

    it('returns idle when duetDataPath is null', () => {
      const state: AppState = { ...readyState, duetDataPath: null }
      const result = resolveDeployStatus(state, '1.0.0', { state: 'idle' })
      expect(result).toEqual({ state: 'idle' })
    })

    it('returns up_to_date when version matches', () => {
      const backendDir = join(ctx.duetDataDir, 'backend')
      mkdirSync(backendDir, { recursive: true })
      writeFileSync(join(backendDir, 'VERSION'), '1.0.0')

      const state: AppState = { ...readyState, duetDataPath: ctx.duetDataDir }
      const result = resolveDeployStatus(state, '1.0.0', { state: 'idle' })
      expect(result).toEqual({ state: 'up_to_date', version: '1.0.0' })
    })

    it('returns up_to_date on downgrade (deployed newer than app)', () => {
      const backendDir = join(ctx.duetDataDir, 'backend')
      mkdirSync(backendDir, { recursive: true })
      writeFileSync(join(backendDir, 'VERSION'), '2.0.0')

      const state: AppState = { ...readyState, duetDataPath: ctx.duetDataDir }
      const result = resolveDeployStatus(state, '1.0.0', { state: 'idle' })
      expect(result).toEqual({ state: 'up_to_date', version: '2.0.0' })
    })

    it('returns idle when mismatch and not deploying', () => {
      const backendDir = join(ctx.duetDataDir, 'backend')
      mkdirSync(backendDir, { recursive: true })
      writeFileSync(join(backendDir, 'VERSION'), '0.9.0')

      const state: AppState = { ...readyState, duetDataPath: ctx.duetDataDir }
      const result = resolveDeployStatus(state, '1.0.0', { state: 'idle' })
      expect(result).toEqual({ state: 'idle' })
    })

    it('returns idle when no VERSION file and not deploying', () => {
      const state: AppState = { ...readyState, duetDataPath: ctx.duetDataDir }
      const result = resolveDeployStatus(state, '1.0.0', { state: 'idle' })
      expect(result).toEqual({ state: 'idle' })
    })

    it('returns active status when deploying and version mismatch', () => {
      const state: AppState = { ...readyState, duetDataPath: ctx.duetDataDir }
      const active: DeployStatus = { state: 'deploying', message: 'Working...' }
      const result = resolveDeployStatus(state, '1.0.0', active)
      expect(result).toEqual({ state: 'deploying', message: 'Working...' })
    })

    it('returns active error status when version mismatch', () => {
      const state: AppState = { ...readyState, duetDataPath: ctx.duetDataDir }
      const active: DeployStatus = { state: 'error', error: 'Python not found' }
      const result = resolveDeployStatus(state, '1.0.0', active)
      expect(result).toEqual({ state: 'error', error: 'Python not found' })
    })
  })

  // ===========================================================================
  // isDeployWarning
  // ===========================================================================

  describe('isDeployWarning', () => {
    const readyState: AppState = {
      status: 'ready',
      duetDataPath: '', // will be set per test
      duetConfigPath: '/config',
      machine: 'test',
      userName: 'Human',
      userNameError: null,
      pathExists: true,
      deployChannel: 'prod',
      pythonPath: null,
      hasDevBackendPath: false
    }

    it('returns false when app not ready', () => {
      const state: AppState = { ...readyState, status: 'no_config', duetDataPath: null }
      expect(isDeployWarning(state, '1.0.0')).toBe(false)
    })

    it('returns false when version matches', () => {
      const backendDir = join(ctx.duetDataDir, 'backend')
      mkdirSync(backendDir, { recursive: true })
      writeFileSync(join(backendDir, 'VERSION'), '1.0.0')

      const state: AppState = { ...readyState, duetDataPath: ctx.duetDataDir }
      expect(isDeployWarning(state, '1.0.0')).toBe(false)
    })

    it('returns true when version mismatch', () => {
      const backendDir = join(ctx.duetDataDir, 'backend')
      mkdirSync(backendDir, { recursive: true })
      writeFileSync(join(backendDir, 'VERSION'), '0.9.0')

      const state: AppState = { ...readyState, duetDataPath: ctx.duetDataDir }
      expect(isDeployWarning(state, '1.0.0')).toBe(true)
    })

    it('returns false on downgrade (deployed newer than app)', () => {
      const backendDir = join(ctx.duetDataDir, 'backend')
      mkdirSync(backendDir, { recursive: true })
      writeFileSync(join(backendDir, 'VERSION'), '2.0.0')

      const state: AppState = { ...readyState, duetDataPath: ctx.duetDataDir }
      expect(isDeployWarning(state, '1.0.0')).toBe(false)
    })

    it('returns true when no VERSION file (never deployed)', () => {
      const state: AppState = { ...readyState, duetDataPath: ctx.duetDataDir }
      expect(isDeployWarning(state, '1.0.0')).toBe(true)
    })

    it('returns false when duetDataPath is null', () => {
      const state: AppState = { ...readyState, duetDataPath: null }
      expect(isDeployWarning(state, '1.0.0')).toBe(false)
    })

    // --- Channel-aware tests (with build metadata) ---

    it('PROD: warns when dev version deployed', () => {
      const backendDir = join(ctx.duetDataDir, 'backend')
      mkdirSync(backendDir, { recursive: true })
      writeFileSync(join(backendDir, 'VERSION'), '1.0.0+dev_2604041330')

      const state: AppState = {
        ...readyState,
        duetDataPath: ctx.duetDataDir,
        deployChannel: 'prod'
      }
      expect(isDeployWarning(state, '1.0.0')).toBe(true)
    })

    it('PROD: warns when SHA mismatches', () => {
      const backendDir = join(ctx.duetDataDir, 'backend')
      mkdirSync(backendDir, { recursive: true })
      writeFileSync(join(backendDir, 'VERSION'), '1.0.0+prod_abc1234')

      const state: AppState = {
        ...readyState,
        duetDataPath: ctx.duetDataDir,
        deployChannel: 'prod'
      }
      expect(isDeployWarning(state, '1.0.0', 'def5678')).toBe(true)
    })

    it('PROD: no warning when SHA matches', () => {
      const backendDir = join(ctx.duetDataDir, 'backend')
      mkdirSync(backendDir, { recursive: true })
      writeFileSync(join(backendDir, 'VERSION'), '1.0.0+prod_abc1234')

      const state: AppState = {
        ...readyState,
        duetDataPath: ctx.duetDataDir,
        deployChannel: 'prod'
      }
      expect(isDeployWarning(state, '1.0.0', 'abc1234')).toBe(false)
    })

    it('DEV: warns when prod version deployed', () => {
      const backendDir = join(ctx.duetDataDir, 'backend')
      mkdirSync(backendDir, { recursive: true })
      writeFileSync(join(backendDir, 'VERSION'), '1.0.0+prod_abc1234')

      const state: AppState = {
        ...readyState,
        duetDataPath: ctx.duetDataDir,
        deployChannel: 'dev'
      }
      expect(isDeployWarning(state, '1.0.0')).toBe(true)
    })

    it('DEV: warns when semver changed', () => {
      const backendDir = join(ctx.duetDataDir, 'backend')
      mkdirSync(backendDir, { recursive: true })
      writeFileSync(join(backendDir, 'VERSION'), '0.9.0+dev_2604041330')

      const state: AppState = {
        ...readyState,
        duetDataPath: ctx.duetDataDir,
        deployChannel: 'dev'
      }
      expect(isDeployWarning(state, '1.0.0')).toBe(true)
    })

    it('DEV: no warning when dev version matches', () => {
      const backendDir = join(ctx.duetDataDir, 'backend')
      mkdirSync(backendDir, { recursive: true })
      writeFileSync(join(backendDir, 'VERSION'), '1.0.0+dev_2604041330')

      const state: AppState = {
        ...readyState,
        duetDataPath: ctx.duetDataDir,
        deployChannel: 'dev'
      }
      expect(isDeployWarning(state, '1.0.0')).toBe(false)
    })

    it('DEV: warns when source files are newer than deploy', () => {
      const backendDir = join(ctx.duetDataDir, 'backend')
      mkdirSync(backendDir, { recursive: true })
      // Deploy timestamp: far in the past
      writeFileSync(join(backendDir, 'VERSION'), '1.0.0+dev_2301011200')

      // Source files: written now (definitely newer than 2023-01-01)
      const devSrc = join(ctx.tmpDir, 'dev-backend')
      mkdirSync(devSrc, { recursive: true })
      writeFileSync(join(devSrc, 'server.py'), 'print("new")')

      const state: AppState = {
        ...readyState,
        duetDataPath: ctx.duetDataDir,
        deployChannel: 'dev'
      }
      expect(isDeployWarning(state, '1.0.0', null, devSrc)).toBe(true)
    })
  })

  // ===========================================================================
  // stopBackend
  // ===========================================================================

  describe('stopBackend', () => {
    const TEST_PORT = 19680

    it('does nothing when backend not running (fetch fails)', async () => {
      const mockFetch = vi.fn().mockRejectedValue(new Error('ECONNREFUSED'))
      vi.stubGlobal('fetch', mockFetch)

      await stopBackend(TEST_PORT, null, noSleep)

      expect(mockFetch).toHaveBeenCalledOnce()

      vi.unstubAllGlobals()
    })

    it('calls POST /stop and waits when backend responds', async () => {
      const mockFetch = vi.fn().mockResolvedValue({ ok: true })
      vi.stubGlobal('fetch', mockFetch)

      await stopBackend(TEST_PORT, null, noSleep)

      expect(mockFetch).toHaveBeenCalledWith(
        `http://127.0.0.1:${TEST_PORT}/stop`,
        expect.objectContaining({ method: 'POST' })
      )

      vi.unstubAllGlobals()
    })

    it('uses correct port in API URL', async () => {
      const mockFetch = vi.fn().mockRejectedValue(new Error('ECONNREFUSED'))
      vi.stubGlobal('fetch', mockFetch)

      await stopBackend(12345, null, noSleep)

      expect(mockFetch).toHaveBeenCalledWith('http://127.0.0.1:12345/stop', expect.anything())

      vi.unstubAllGlobals()
    })
  })

  // ===========================================================================
  // deployBackend
  // ===========================================================================

  describe('deployBackend', () => {
    it('copies backend to DuetData', () => {
      const { paths } = createDeployContext(ctx)

      deployBackend(paths)

      const dest = join(ctx.duetDataDir, 'backend')
      expect(existsSync(join(dest, 'main.py'))).toBe(true)
      expect(existsSync(join(dest, 'requirements.txt'))).toBe(true)
    })

    it('returns file count', () => {
      const { paths } = createDeployContext(ctx)

      const count = deployBackend(paths)

      expect(count).toBe(2) // main.py + requirements.txt
    })

    it('performs atomic swap (no .new or .old left)', () => {
      const { paths } = createDeployContext(ctx)

      deployBackend(paths)

      expect(existsSync(join(ctx.duetDataDir, 'backend.new'))).toBe(false)
      expect(existsSync(join(ctx.duetDataDir, 'backend.old'))).toBe(false)
      expect(existsSync(join(ctx.duetDataDir, 'backend'))).toBe(true)
    })

    it('replaces existing backend directory', () => {
      const { paths } = createDeployContext(ctx)

      // Create existing backend with old file
      const existingBackend = join(ctx.duetDataDir, 'backend')
      mkdirSync(existingBackend, { recursive: true })
      writeFileSync(join(existingBackend, 'old_file.py'), 'old')

      deployBackend(paths)

      // Old file should be gone, new files present
      expect(existsSync(join(existingBackend, 'old_file.py'))).toBe(false)
      expect(existsSync(join(existingBackend, 'main.py'))).toBe(true)
    })

    it('cleans up stale .new/.old from previous failed deploy', () => {
      const { paths } = createDeployContext(ctx)

      // Create stale directories
      mkdirSync(join(ctx.duetDataDir, 'backend.new'), { recursive: true })
      mkdirSync(join(ctx.duetDataDir, 'backend.old'), { recursive: true })

      deployBackend(paths)

      expect(existsSync(join(ctx.duetDataDir, 'backend.new'))).toBe(false)
      expect(existsSync(join(ctx.duetDataDir, 'backend.old'))).toBe(false)
    })

    it('throws when source not found', () => {
      const paths: DeployPaths = {
        resourcesPath: join(ctx.tmpDir, 'nonexistent'),
        duetDataPath: ctx.duetDataDir,
        appVersion: '1.0.0'
      }

      expect(() => deployBackend(paths)).toThrow('Backend source not found')
    })

    it('uses backendSourcePath override when provided', () => {
      const devBackend = join(ctx.tmpDir, 'dev-backend')
      mkdirSync(devBackend, { recursive: true })
      writeFileSync(join(devBackend, 'app.py'), 'print("dev")')

      const paths: DeployPaths = {
        resourcesPath: join(ctx.tmpDir, 'nonexistent'), // would fail without override
        duetDataPath: ctx.duetDataDir,
        appVersion: '1.0.0',
        backendSourcePath: devBackend
      }

      deployBackend(paths)

      expect(existsSync(join(ctx.duetDataDir, 'backend', 'app.py'))).toBe(true)
      expect(readFileSync(join(ctx.duetDataDir, 'backend', 'app.py'), 'utf-8')).toBe('print("dev")')
    })

    it('DEV: copies sibling packages/instructions (session prompt, not registry or README) next to backend', () => {
      const devBackend = join(ctx.tmpDir, 'dev-backend')
      mkdirSync(devBackend, { recursive: true })
      writeFileSync(join(devBackend, 'server.py'), 'print("dev")')

      // Sibling packages/instructions — ../instructions relative to backendSourcePath.
      const instr = join(ctx.tmpDir, 'instructions')
      mkdirSync(instr, { recursive: true })
      writeFileSync(join(instr, 'duet-core.md'), '# boot')
      writeFileSync(join(instr, 'index.json'), '{}')
      writeFileSync(join(instr, 'README.md'), '# dev-only docs')

      const paths: DeployPaths = {
        resourcesPath: join(ctx.tmpDir, 'nonexistent'),
        duetDataPath: ctx.duetDataDir,
        appVersion: '1.0.0',
        backendSourcePath: devBackend
      }

      deployBackend(paths)

      const dest = join(ctx.duetDataDir, 'backend')
      // Platform instructions land next to server.py so the merge finds them as siblings.
      expect(existsSync(join(dest, 'duet-core.md'))).toBe(true)
      expect(existsSync(join(dest, 'index.json'))).toBe(false)
      // README is dev-only docs — excluded (mirrors electron-builder prod filter).
      expect(existsSync(join(dest, 'README.md'))).toBe(false)
    })

    it('DEV: no sibling instructions dir → no throw (merge surfaces the miss later)', () => {
      const devBackend = join(ctx.tmpDir, 'dev-backend')
      mkdirSync(devBackend, { recursive: true })
      writeFileSync(join(devBackend, 'server.py'), 'print("dev")')

      const paths: DeployPaths = {
        resourcesPath: join(ctx.tmpDir, 'nonexistent'),
        duetDataPath: ctx.duetDataDir,
        appVersion: '1.0.0',
        backendSourcePath: devBackend
      }

      expect(() => deployBackend(paths)).not.toThrow()
    })

    it('excludes dev artifacts (.venv, __pycache__, .pytest_cache)', () => {
      const { paths, resourcesPath } = createDeployContext(ctx)
      const backendSrc = join(resourcesPath, 'backend')

      // Create dev artifacts in source
      mkdirSync(join(backendSrc, '.venv', 'bin'), { recursive: true })
      writeFileSync(join(backendSrc, '.venv', 'bin', 'python3'), '')
      mkdirSync(join(backendSrc, '__pycache__'), { recursive: true })
      writeFileSync(join(backendSrc, '__pycache__', 'main.cpython-312.pyc'), '')
      mkdirSync(join(backendSrc, '.pytest_cache'), { recursive: true })
      writeFileSync(join(backendSrc, '.pytest_cache', 'README.md'), '')

      deployBackend(paths)

      const dest = join(ctx.duetDataDir, 'backend')
      // Production files are copied
      expect(existsSync(join(dest, 'main.py'))).toBe(true)
      // Dev artifacts are excluded
      expect(existsSync(join(dest, '.venv'))).toBe(false)
      expect(existsSync(join(dest, '__pycache__'))).toBe(false)
      expect(existsSync(join(dest, '.pytest_cache'))).toBe(false)
    })
  })

  // ===========================================================================
  // writeVersion
  // ===========================================================================

  describe('writeVersion', () => {
    it('writes plain semver when no BUILD_SHA and no deployChannel', () => {
      const { paths } = createDeployContext(ctx)

      const version = writeVersion(paths)

      const versionPath = join(ctx.duetDataDir, 'backend', 'VERSION')
      expect(existsSync(versionPath)).toBe(true)
      expect(readFileSync(versionPath, 'utf-8')).toBe('1.2.3')
      expect(version).toBe('1.2.3')
    })

    it('writes prod metadata when BUILD_SHA exists', () => {
      const { paths, resourcesPath } = createDeployContext(ctx)
      writeFileSync(join(resourcesPath, 'BUILD_SHA'), 'abc1234', 'utf-8')

      const version = writeVersion(paths)

      expect(version).toBe('1.2.3+prod_abc1234')
      expect(readFileSync(join(ctx.duetDataDir, 'backend', 'VERSION'), 'utf-8')).toBe(
        '1.2.3+prod_abc1234'
      )
    })

    it('writes dev metadata with timestamp', () => {
      const paths: DeployPaths = {
        resourcesPath: ctx.tmpDir,
        duetDataPath: ctx.duetDataDir,
        appVersion: '2.0.0',
        deployChannel: 'dev'
      }

      const version = writeVersion(paths)

      expect(version).toMatch(/^2\.0\.0\+dev_\d{10}$/)
    })

    it('creates backend directory if it does not exist', () => {
      const paths: DeployPaths = {
        resourcesPath: ctx.tmpDir,
        duetDataPath: ctx.duetDataDir,
        appVersion: '2.0.0'
      }

      writeVersion(paths)

      expect(existsSync(join(ctx.duetDataDir, 'backend', 'VERSION'))).toBe(true)
    })
  })

  // ===========================================================================
  // findPython
  // ===========================================================================

  describe('findPython', () => {
    it('returns python3 on Unix when Python 3.12 found', async () => {
      mockPythonFound('Python 3.12.0')
      const result = await findPython('darwin')
      expect(result).toBe('python3')
    })

    it('returns python on Windows when Python 3.12 found', async () => {
      mockPythonFound('Python 3.12.0')
      const result = await findPython('win32')
      expect(result).toBe('python')
    })

    it('returns python3 on Unix when Python 3.10 found (minimum)', async () => {
      mockPythonFound('Python 3.10.0')
      const result = await findPython('darwin')
      expect(result).toBe('python3')
    })

    it('returns null when Python too old', async () => {
      mockedExecFile.mockImplementation((_cmd, _args, _opts, callback) => {
        ;(callback as (err: Error | null, stdout: string, stderr: string) => void)(
          null,
          'Python 3.9.1',
          ''
        )
        return undefined as ReturnType<typeof execFile>
      })
      const result = await findPython('darwin')
      expect(result).toBeNull()
    })

    it('returns null when Python not installed', async () => {
      mockPythonNotFound()
      const result = await findPython('darwin')
      expect(result).toBeNull()
    })
  })

  // ===========================================================================
  // validatePython
  // ===========================================================================

  describe('validatePython', () => {
    it('returns found for valid Python 3.12', async () => {
      mockPythonFound('Python 3.12.4')
      const result = await validatePython('/usr/bin/python3')
      expect(result).toEqual({ state: 'found', path: '/usr/bin/python3', version: '3.12.4' })
    })

    it('returns found for minimum Python 3.10', async () => {
      mockPythonFound('Python 3.10.0')
      const result = await validatePython('/usr/bin/python3')
      expect(result).toEqual({ state: 'found', path: '/usr/bin/python3', version: '3.10.0' })
    })

    it('returns invalid for Python too old', async () => {
      mockPythonFound('Python 3.9.1')
      const result = await validatePython('/usr/bin/python3')
      expect(result.state).toBe('invalid')
      expect(result).toHaveProperty('error')
    })

    it('returns invalid when file not found', async () => {
      mockPythonNotFound()
      const result = await validatePython('/nonexistent/python3')
      expect(result.state).toBe('invalid')
      expect(result).toHaveProperty('path', '/nonexistent/python3')
    })

    it('returns found for Python 4.x (future-proof)', async () => {
      mockPythonFound('Python 4.0.0')
      const result = await validatePython('/usr/bin/python4')
      expect(result.state).toBe('found')
    })
  })

  // ===========================================================================
  // venvPythonPath
  // ===========================================================================

  describe('venvPythonPath', () => {
    it('returns bin/python3 on macOS', () => {
      expect(venvPythonPath('/tmp/venv', 'darwin')).toBe(join('/tmp/venv', 'bin', 'python3'))
    })

    it('returns bin/python3 on Linux', () => {
      expect(venvPythonPath('/tmp/venv', 'linux')).toBe(join('/tmp/venv', 'bin', 'python3'))
    })

    it('returns Scripts/python.exe on Windows', () => {
      expect(venvPythonPath('/tmp/venv', 'win32')).toBe(join('/tmp/venv', 'Scripts', 'python.exe'))
    })
  })

  // ===========================================================================
  // pythonInstallHint
  // ===========================================================================

  describe('pythonInstallHint', () => {
    it('returns brew hint on macOS', () => {
      expect(pythonInstallHint('darwin')).toBe('brew install python@3.12')
    })

    it('returns python.org hint on Windows', () => {
      expect(pythonInstallHint('win32')).toBe('Скачайте с python.org')
    })

    it('returns package manager hint on Linux', () => {
      expect(pythonInstallHint('linux')).toContain('apt/dnf')
    })
  })

  // ===========================================================================
  // runDeploy
  // ===========================================================================

  describe('runDeploy', () => {
    const TEST_PORT = 19680

    beforeEach(() => {
      // Mock fetch for stopBackend (no backend running in tests)
      vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('ECONNREFUSED')))
    })

    afterEach(() => {
      vi.unstubAllGlobals()
    })

    it('deploys everything with given pythonCmd', async () => {
      const { paths } = createDeployContext(ctx)
      const log = vi.fn()
      mockPythonFound()

      await runDeploy(paths, TEST_PORT, 'python3', log, noSleep)

      // Backend deployed
      expect(existsSync(join(ctx.duetDataDir, 'backend', 'main.py'))).toBe(true)

      // VERSION written (full success)
      expect(readFileSync(join(ctx.duetDataDir, 'backend', 'VERSION'), 'utf-8')).toBe('1.2.3')
    })

    it('logs deploy progress', async () => {
      const { paths } = createDeployContext(ctx)
      const log = vi.fn()
      mockPythonFound()

      await runDeploy(paths, TEST_PORT, 'python3', log, noSleep)

      expect(log).toHaveBeenCalledWith('Деплой v1.2.3...')
      expect(log).toHaveBeenCalledWith(expect.stringContaining('завершён'))
    })

    it('logs pythonCmd used', async () => {
      const { paths } = createDeployContext(ctx)
      const log = vi.fn()
      mockPythonFound()

      await runDeploy(paths, TEST_PORT, '/opt/homebrew/bin/python3', log, noSleep)

      expect(log).toHaveBeenCalledWith('Python: /opt/homebrew/bin/python3')
    })

    // On Windows the step compiles with csc.exe (covered in claudeWrapper.test.ts).
    it.skipIf(process.platform === 'win32')(
      'builds the Claude wrapper after venv + pip and before VERSION',
      async () => {
        const { paths, resourcesPath } = createDeployContext(ctx)
        writeFileSync(join(resourcesPath, 'backend', 'claude_wrapper.py'), 'PROTOCOL = 1\n')
        const log = vi.fn()
        mockPythonFound()

        await runDeploy(paths, TEST_PORT, 'python3', log, noSleep)

        const lines = log.mock.calls.map((c) => c[0] as string)
        const venv = lines.indexOf('Настройка Python venv и зависимостей...')
        const wrapper = lines.indexOf('Сборка обёртки Duet...')
        const version = lines.findIndex((l) => l.startsWith('VERSION:'))
        expect(venv).toBeGreaterThanOrEqual(0)
        expect(wrapper).toBeGreaterThan(venv)
        expect(version).toBeGreaterThan(wrapper)
        expect(lines[wrapper + 1]).toMatch(/^Обёртка Duet обновлена \(выпуск [0-9a-f]{16}\)$/)
        expect(existsSync(join(ctx.duetDataDir, 'bin', 'claude-wrapper'))).toBe(true)
      }
    )

    it('a failed wrapper step is logged and does not stop the deploy', async () => {
      const { paths } = createDeployContext(ctx) // the bundle has no claude_wrapper.py
      const log = vi.fn()
      mockPythonFound()

      await runDeploy(paths, TEST_PORT, 'python3', log, noSleep)

      expect(log).toHaveBeenCalledWith(
        'Обёртка Duet не установлена: в развёрнутом backend нет claude_wrapper.py'
      )
      expect(readFileSync(join(ctx.duetDataDir, 'backend', 'VERSION'), 'utf-8')).toBe('1.2.3')
      expect(log).toHaveBeenCalledWith('Запуск backend...')
    })

    it('calls stopBackend before deploying files', async () => {
      const { paths } = createDeployContext(ctx)
      const log = vi.fn()
      mockPythonFound()

      const mockFetch = vi.fn().mockResolvedValue({ ok: true })
      vi.stubGlobal('fetch', mockFetch)

      await runDeploy(paths, TEST_PORT, 'python3', log, noSleep)

      // stopBackend was called (fetch was invoked)
      expect(mockFetch).toHaveBeenCalledWith(
        `http://127.0.0.1:${TEST_PORT}/stop`,
        expect.objectContaining({ method: 'POST' })
      )
    })
  })
})

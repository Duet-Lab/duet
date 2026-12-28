/*
 * Unit tests for src/core/duet-cli.ts: finding the `duet` command and reading its answer.
 */
import { describe, it, expect, beforeEach, afterEach } from 'vitest'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'fs'
import { delimiter, join } from 'path'
import { tmpdir } from 'os'
import {
  candidateFolders,
  findDuetCli,
  interpretResult,
  DuetCliError
} from '../../../src/core/duet-cli'

describe('findDuetCli', () => {
  let root: string

  beforeEach(() => {
    root = mkdtempSync(join(tmpdir(), 'duet-cli-'))
  })

  afterEach(() => {
    rmSync(root, { recursive: true, force: true })
  })

  const put = (folder: string, name: string): string => {
    mkdirSync(folder, { recursive: true })
    writeFileSync(join(folder, name), '')
    return join(folder, name)
  }

  it('finds duet in PATH', () => {
    const bin = put(join(root, 'bin'), 'duet')
    expect(findDuetCli({ PATH: join(root, 'bin') }, 'darwin', join(root, 'home'))).toBe(bin)
  })

  it('finds duet.exe on Windows, not duet', () => {
    put(join(root, 'bin'), 'duet')
    const exe = put(join(root, 'bin'), 'duet.exe')
    expect(findDuetCli({ Path: join(root, 'bin') }, 'win32', join(root, 'home'))).toBe(exe)
  })

  it('looks where uv puts commands when PATH is short, as for an app started from the Dock', () => {
    const uv = put(join(root, 'home', '.local', 'bin'), 'duet')
    expect(findDuetCli({ PATH: '/usr/bin' }, 'darwin', join(root, 'home'))).toBe(uv)
  })

  it('prefers PATH, then a configured uv folder, then the default one', () => {
    const folders = candidateFolders(
      { PATH: ['/a', '/b'].join(delimiter), UV_TOOL_BIN_DIR: '/uv' },
      '/home'
    )
    expect(folders).toEqual(['/a', '/b', '/uv', join('/home', '.local', 'bin')])
  })

  it('returns null when there is none', () => {
    expect(findDuetCli({ PATH: join(root, 'empty') }, 'linux', join(root, 'home'))).toBeNull()
  })
})

describe('interpretResult', () => {
  const status = {
    state: 'running',
    installed: '0.1.0+abc',
    running: { version: '0.1.0+abc', uptime_seconds: 3, pid: 7 },
    port: 19680,
    duet_data: '/data'
  }

  it('returns the status of a command that succeeded', () => {
    expect(interpretResult('status', 0, JSON.stringify(status))).toEqual(status)
  })

  it("throws the command's own error", () => {
    expect(() =>
      interpretResult('start', 1, JSON.stringify({ error: 'it did not start' }))
    ).toThrow(new DuetCliError('it did not start'))
  })

  it('throws when the command printed no result', () => {
    expect(() => interpretResult('stop', 2, 'usage: duet ...')).toThrow(/exited with code 2/)
  })

  it('does not take a failed command for a status', () => {
    expect(() => interpretResult('status', 1, JSON.stringify(status))).toThrow(DuetCliError)
  })
})

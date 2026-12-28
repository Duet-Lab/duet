/*
 * The `duet` command, as Host calls it.
 *
 * The command owns the backend's lifecycle: deploy, start, stop, status. Host keeps no
 * implementation of its own and only runs `duet backend <action> --json`. The command prints
 * its progress to stderr and one JSON object to stdout; a failure exits non-zero with
 * `{"error": "..."}`.
 *
 * An app started from the Dock, Finder, or the Start menu gets a short PATH, so besides PATH
 * Host looks where `uv tool install` puts commands by default.
 *
 * No Electron imports: testable with plain Node.js.
 */
import { spawn } from 'child_process'
import { existsSync, statSync } from 'fs'
import { delimiter, join } from 'path'
import { homedir } from 'os'

/** Where to send the user who has no `duet` command yet. */
export const DUET_CLI_INSTALL_URL = 'https://github.com/Duet-Lab/duet#installing'

export type CliBackendState = 'not_installed' | 'stopped' | 'running' | 'restart_needed'

export interface CliBackendStatus {
  state: CliBackendState
  installed: string | null
  running: { version: string; uptime_seconds: number; pid: number | null } | null
  port: number
  duet_data: string
}

export class DuetCliError extends Error {}

/** Folders that may hold `duet`: PATH first, then uv's default and configured tool folders. */
export const candidateFolders = (
  env: NodeJS.ProcessEnv = process.env,
  home: string = homedir()
): string[] => {
  const fromPath = (env.PATH ?? env.Path ?? '').split(delimiter).filter(Boolean)
  const uvFolders = [env.UV_TOOL_BIN_DIR, env.XDG_BIN_HOME, join(home, '.local', 'bin')].filter(
    (folder): folder is string => !!folder
  )
  return [...new Set([...fromPath, ...uvFolders])]
}

/** The `duet` executable, or null when none is installed. */
export const findDuetCli = (
  env: NodeJS.ProcessEnv = process.env,
  platform: NodeJS.Platform = process.platform,
  home: string = homedir()
): string | null => {
  const name = platform === 'win32' ? 'duet.exe' : 'duet'
  for (const folder of candidateFolders(env, home)) {
    const candidate = join(folder, name)
    try {
      if (existsSync(candidate) && statSync(candidate).isFile()) return candidate
    } catch {
      // An unreadable folder in PATH is not this one.
    }
  }
  return null
}

/**
 * Run `duet backend <action> --json`. Each progress line goes to `onProgress`.
 * Resolves with the status the command reports; rejects with its error.
 */
export const runBackendCommand = (
  cli: string,
  action: 'status' | 'start' | 'stop' | 'restart' | 'deploy',
  options: { source?: string; pointer?: string; onProgress?: (line: string) => void } = {}
): Promise<CliBackendStatus> =>
  new Promise((resolve, reject) => {
    const args = ['backend', action, '--json']
    if (options.source) args.push('--source', options.source)
    // The pointer names the installation: the one Host manages, not whatever the command finds.
    const env = options.pointer
      ? { ...process.env, DUET_POINTER_FILE: options.pointer }
      : process.env
    const child = spawn(cli, args, { env, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true })
    let stdout = ''
    let pending = ''
    child.stdout.setEncoding('utf-8')
    child.stderr.setEncoding('utf-8')
    child.stdout.on('data', (chunk: string) => (stdout += chunk))
    child.stderr.on('data', (chunk: string) => {
      const lines = (pending + chunk).split(/\r?\n/)
      pending = lines.pop() ?? ''
      for (const line of lines) if (line.trim()) options.onProgress?.(line)
    })
    child.on('error', (error) => reject(new DuetCliError(`Couldn't run ${cli}: ${error.message}`)))
    child.on('close', (code) => {
      if (pending.trim()) options.onProgress?.(pending)
      try {
        resolve(interpretResult(action, code, stdout))
      } catch (error) {
        reject(error)
      }
    })
  })

/** The status a finished command reports, or its error as `DuetCliError`. */
export const interpretResult = (
  action: string,
  code: number | null,
  stdout: string
): CliBackendStatus => {
  let result: unknown
  try {
    result = JSON.parse(stdout)
  } catch {
    throw new DuetCliError(`\`duet backend ${action}\` exited with code ${code} and no result`)
  }
  if (code === 0 && isStatus(result)) return result
  if (isError(result)) throw new DuetCliError(result.error)
  throw new DuetCliError(`\`duet backend ${action}\` exited with code ${code}`)
}

const isError = (value: unknown): value is { error: string } =>
  !!value && typeof value === 'object' && typeof (value as { error?: unknown }).error === 'string'

const isStatus = (value: unknown): value is CliBackendStatus =>
  !!value &&
  typeof value === 'object' &&
  ['not_installed', 'stopped', 'running', 'restart_needed'].includes(
    (value as { state?: unknown }).state as string
  )

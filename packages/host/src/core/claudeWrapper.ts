/*
 * The Duet Claude wrapper install step of the backend deploy (DUE069).
 *
 * The Claude Code extension for VS Code starts every `claude` process through the program
 * named in its `claudeCode.claudeProcessWrapper` setting. Duet's wrapper logic is
 * `backend/claude_wrapper.py`, run by the backend's venv interpreter. Host installs it once
 * per machine, into DuetData/bin/:
 *
 * - `claude-wrapper-releases/<release id>/` — an immutable copy of `claude_wrapper.py` plus
 *   `release.json`; the id is the first 16 hex chars of the script's SHA-256, the protocol
 *   is the script's own `PROTOCOL = <n>` line;
 * - `claude-wrapper` (POSIX shell script) or `claude-wrapper.exe` (compiled from
 *   resources/claude-wrapper/launcher.cs with the .NET Framework csc.exe) — the launcher the
 *   setting points at, with the release path embedded;
 * - `claude-wrapper.json` — `{protocol, hostVersion, release}`, written only after the
 *   launcher is published, so it never names a release the launcher does not run; its
 *   protocol is the released script's, not this Host's.
 *
 * The step never throws: its outcome is reported to the deploy log, and the deploy and the
 * backend start go on whatever it is.
 *
 * No Electron imports: testable with plain Node.js.
 */
import { createHash, randomBytes } from 'crypto'
import {
  chmodSync,
  existsSync,
  mkdirSync,
  readdirSync,
  readFileSync,
  renameSync,
  rmSync,
  statSync,
  writeFileSync
} from 'fs'
import { join, win32 } from 'path'
import { execFile } from 'child_process'

import { venvPythonPath } from './backend'
import { atomicWriteJson, readJsonStrict } from './json-io'

// =============================================================================
// CONTRACT
// =============================================================================

/**
 * Launch protocol number of the claude_wrapper.py this Host version ships, equal to the
 * extension's and the script's (a cross-package test checks the three). The install never
 * writes it: it records the protocol of the script it actually releases, because a DEV
 * deploy or a branch switch can bring a script of another protocol at the same Host version.
 */
export const CLAUDE_WRAPPER_PROTOCOL = 1

/** The wrapper logic in the deployed backend and in every release folder. */
export const CLAUDE_WRAPPER_SCRIPT = 'claude_wrapper.py'

/** Folder of releases inside DuetData/bin/. */
export const CLAUDE_WRAPPER_RELEASES = 'claude-wrapper-releases'

/** Description of the installed set inside DuetData/bin/. */
export const CLAUDE_WRAPPER_DESCRIPTION = 'claude-wrapper.json'

/** Release manifest inside each release folder. */
export const CLAUDE_WRAPPER_RELEASE_MANIFEST = 'release.json'

/** The two path placeholders of launcher.cs, each a complete C# string literal. */
export const LAUNCHER_PYTHON_PLACEHOLDER = '"{{PYTHON_PATH}}"'
export const LAUNCHER_SCRIPT_PLACEHOLDER = '"{{SCRIPT_PATH}}"'

const RELEASE_ID_PATTERN = /^[0-9a-f]{16}$/
/** The script's protocol line; `\r?` keeps a CRLF checkout readable. */
const SCRIPT_PROTOCOL_PATTERN = /^PROTOCOL = (\d+)\r?$/m
const RELEASE_TEMP_PREFIX = '.tmp-'
const LAUNCHER_TEMP_PREFIX = '.claude-wrapper-'
const COMPILE_TIMEOUT_MS = 120_000
/** Windows launcher rename: tries in all, and the pause between them (a scan lock is brief). */
const LAUNCHER_RENAME_ATTEMPTS = 5
const LAUNCHER_RENAME_RETRY_MS = 200

export interface ClaudeWrapperDescription {
  protocol: number
  hostVersion: string
  release: string
}

export interface ClaudeWrapperLayout {
  /** DuetData/bin */
  binDir: string
  /** DuetData/bin/claude-wrapper-releases */
  releasesDir: string
  /** DuetData/bin/claude-wrapper[.exe] — the path the VS Code setting holds */
  launcherPath: string
  /** DuetData/bin/claude-wrapper.json */
  descriptionPath: string
  /** The venv interpreter the launcher runs, as the backend's (`venvPythonPath`) */
  pythonPath: string
  /** DuetData/backend/claude_wrapper.py — the release source */
  backendScriptPath: string
}

/** Where every part of the wrapper lives for a DuetData folder. */
export function claudeWrapperLayout(
  duetDataPath: string,
  platform: NodeJS.Platform = process.platform
): ClaudeWrapperLayout {
  const binDir = join(duetDataPath, 'bin')
  const windows = platform === 'win32'
  return {
    binDir,
    releasesDir: join(binDir, CLAUDE_WRAPPER_RELEASES),
    launcherPath: join(binDir, windows ? 'claude-wrapper.exe' : 'claude-wrapper'),
    descriptionPath: join(binDir, CLAUDE_WRAPPER_DESCRIPTION),
    pythonPath: venvPythonPath(join(duetDataPath, '.venv'), platform),
    backendScriptPath: join(duetDataPath, 'backend', CLAUDE_WRAPPER_SCRIPT)
  }
}

/** Release id: the first 16 lowercase hex chars of the SHA-256 of the script bytes. */
export function releaseIdOf(scriptBytes: Uint8Array): string {
  return createHash('sha256').update(scriptBytes).digest('hex').slice(0, 16)
}

/** The protocol a claude_wrapper.py speaks: its `PROTOCOL = <n>` line; null without one. */
export function wrapperProtocolOf(scriptText: string): number | null {
  const match = SCRIPT_PROTOCOL_PATTERN.exec(scriptText)
  return match ? Number(match[1]) : null
}

// =============================================================================
// LAUNCHER TEXT
// =============================================================================

/** Quotes a value as one POSIX shell word (single quotes; `'` becomes `'\''`). */
export function shellQuote(value: string): string {
  return `'${value.replace(/'/g, `'\\''`)}'`
}

/**
 * The POSIX launcher: runs the release through the venv interpreter, or, when either is
 * missing, runs the original arguments (claude itself) unchanged. The check comes before
 * `exec`, because a shell does not continue after a failed `exec`.
 */
export function posixLauncherText(pythonPath: string, scriptPath: string): string {
  return [
    '#!/bin/sh',
    '# Duet Claude wrapper launcher, written by Duet Host on every backend deploy.',
    '# Do not edit: the next deploy replaces it.',
    `python=${shellQuote(pythonPath)}`,
    `script=${shellQuote(scriptPath)}`,
    'if [ -x "$python" ] && [ -f "$script" ]; then',
    // Python's C locale coercion (PEP 538) may set LC_CTYPE before the script runs; this
    // records the launcher's own LC_CTYPE (empty: unset) so the wrapper can restore it.
    '  DUET_WRAPPER_LC_CTYPE="${LC_CTYPE+set:$LC_CTYPE}"',
    '  export DUET_WRAPPER_LC_CTYPE',
    '  exec "$python" -I -S "$script" "$@"',
    'fi',
    'exec "$@"',
    ''
  ].join('\n')
}

/**
 * A C# regular string literal for any value: `\` and `"` escaped, every UTF-16 code unit
 * outside printable ASCII written as `\uXXXX`, so the compiled path does not depend on the
 * source encoding csc.exe assumes.
 */
export function csharpStringLiteral(value: string): string {
  let out = '"'
  for (let i = 0; i < value.length; i++) {
    const ch = value[i]
    const code = value.charCodeAt(i)
    if (ch === '\\' || ch === '"') out += `\\${ch}`
    else if (code < 0x20 || code > 0x7e) out += `\\u${code.toString(16).padStart(4, '0')}`
    else out += ch
  }
  return out + '"'
}

/** launcher.cs with the interpreter and release script paths embedded. */
export function launcherCSharpSource(
  template: string,
  pythonPath: string,
  scriptPath: string
): string {
  for (const placeholder of [LAUNCHER_PYTHON_PLACEHOLDER, LAUNCHER_SCRIPT_PLACEHOLDER]) {
    if (template.split(placeholder).length !== 2) {
      throw new Error(`launcher.cs: ожидался ровно один ${placeholder}`)
    }
  }
  return template
    .replace(LAUNCHER_PYTHON_PLACEHOLDER, () => csharpStringLiteral(pythonPath))
    .replace(LAUNCHER_SCRIPT_PLACEHOLDER, () => csharpStringLiteral(scriptPath))
}

// =============================================================================
// CSC.EXE
// =============================================================================

/**
 * Finds csc.exe of the .NET Framework 4 that ships with Windows:
 * `%WINDIR%\Microsoft.NET\Framework64\v4.*\csc.exe`, the highest version first.
 * `listDir` and `exists` are injected so the rule is testable off Windows.
 */
export function findCsc(
  windir: string,
  listDir: (dir: string) => string[],
  exists: (path: string) => boolean
): string | null {
  const frameworkDir = win32.join(windir, 'Microsoft.NET', 'Framework64')
  let entries: string[]
  try {
    entries = listDir(frameworkDir)
  } catch {
    return null
  }
  const versions = entries
    .filter((name) => /^v4\.\d+(\.\d+)*$/.test(name))
    .sort((a, b) => compareVersionNames(b, a))
  for (const name of versions) {
    const csc = win32.join(frameworkDir, name, 'csc.exe')
    if (exists(csc)) return csc
  }
  return null
}

function compareVersionNames(a: string, b: string): number {
  const pa = a.slice(1).split('.').map(Number)
  const pb = b.slice(1).split('.').map(Number)
  for (let i = 0; i < Math.max(pa.length, pb.length); i++) {
    const diff = (pa[i] ?? 0) - (pb[i] ?? 0)
    if (diff !== 0) return diff
  }
  return 0
}

/** The Windows folder: %WINDIR%, else %SystemRoot%, else C:\Windows. */
export function windowsDir(env: NodeJS.ProcessEnv): string {
  return env.WINDIR || env.windir || env.SystemRoot || 'C:\\Windows'
}

/** csc.exe arguments that compile one C# file into a console executable. */
export function cscArgs(sourcePath: string, outPath: string): string[] {
  return ['/nologo', '/target:exe', '/optimize+', '/codepage:65001', `/out:${outPath}`, sourcePath]
}

// =============================================================================
// DESCRIPTION + CLEANUP
// =============================================================================

/** Reads claude-wrapper.json; null when missing, unreadable or malformed. */
export function readClaudeWrapperDescription(
  descriptionPath: string
): ClaudeWrapperDescription | null {
  const read = readJsonStrict(descriptionPath)
  if (read.kind !== 'ok') return null
  const data = read.data as Partial<ClaudeWrapperDescription> | null
  if (
    !data ||
    typeof data !== 'object' ||
    typeof data.protocol !== 'number' ||
    typeof data.hostVersion !== 'string' ||
    typeof data.release !== 'string'
  ) {
    return null
  }
  return { protocol: data.protocol, hostVersion: data.hostVersion, release: data.release }
}

export interface ReleaseEntry {
  name: string
  /** mtime of the release's release.json (written once, when the release is created) */
  createdMs: number
}

/**
 * Which entries of claude-wrapper-releases/ to remove after the description switched to
 * `current`. Kept: `current` and one previous release — the one the description named
 * before this deploy, or, when that is `current` itself, gone or there was none, the newest
 * other one.
 * Removed: every other release and leftover temp folders. Unknown names are left alone.
 */
export function releasesToRemove(
  entries: ReleaseEntry[],
  current: string,
  previouslyDescribed: string | null
): string[] {
  const releases = entries.filter((e) => RELEASE_ID_PATTERN.test(e.name))
  const keep = new Set([current])
  const others = releases.filter((e) => e.name !== current)
  const described = others.find((e) => e.name === previouslyDescribed)
  const previous = described ?? [...others].sort((a, b) => b.createdMs - a.createdMs)[0]
  if (previous) keep.add(previous.name)
  return entries
    .filter((e) =>
      RELEASE_ID_PATTERN.test(e.name) ? !keep.has(e.name) : e.name.startsWith(RELEASE_TEMP_PREFIX)
    )
    .map((e) => e.name)
}

// =============================================================================
// OUTCOME
// =============================================================================

/**
 * - `updated` — release, launcher and description now describe the new set;
 * - `kept` — the step failed before touching the installed launcher: the previous launcher,
 *   its release and its description stay as they were and agree;
 * - `not_installed` — no working set: the first install failed, or the description could
 *   not be written after the launcher was published.
 */
export type ClaudeWrapperOutcome = 'updated' | 'kept' | 'not_installed'

export interface ClaudeWrapperResult {
  outcome: ClaudeWrapperOutcome
  /** The release the description names after the step, if any */
  release: string | null
  /** Why the step did not update the wrapper (user-facing, Russian) */
  reason?: string
}

/** The deploy log line for a step result (Russian, like the rest of the deploy log). */
export function claudeWrapperLogLine(result: ClaudeWrapperResult): string {
  switch (result.outcome) {
    case 'updated':
      return `Обёртка Duet обновлена (выпуск ${result.release})`
    case 'kept':
      return (
        `Обёртка Duet: сохранена прежняя рабочая версия — ${result.reason}. ` +
        'Закройте чаты Claude и повторите деплой'
      )
    case 'not_installed':
      return `Обёртка Duet не установлена: ${result.reason}`
  }
}

// =============================================================================
// INSTALL
// =============================================================================

export interface ClaudeWrapperInstall {
  duetDataPath: string
  /** Host version, recorded in release.json and claude-wrapper.json */
  hostVersion: string
  /** resources/claude-wrapper/launcher.cs (read on Windows only) */
  launcherSourcePath?: string
}

/** Injected for tests; every field defaults to the real thing. */
export interface ClaudeWrapperDeps {
  platform?: NodeJS.Platform
  env?: NodeJS.ProcessEnv
  /** Every rename of the step (release folder, launcher) goes through it */
  rename?: (from: string, to: string) => void
  /** The pause between Windows launcher rename attempts */
  sleep?: (ms: number) => Promise<void>
  /** Runs csc.exe; rejects with the compiler output on failure */
  compile?: (csc: string, args: string[]) => Promise<void>
  findCsc?: () => string | null
}

/**
 * The deploy step: publish the release, build and publish the launcher, then write the
 * description and remove old releases. Never throws.
 */
export async function installClaudeWrapper(
  install: ClaudeWrapperInstall,
  deps: ClaudeWrapperDeps = {}
): Promise<ClaudeWrapperResult> {
  const platform = deps.platform ?? process.platform
  const rename = deps.rename ?? renameSync
  const layout = claudeWrapperLayout(install.duetDataPath, platform)
  const before = readClaudeWrapperDescription(layout.descriptionPath)
  const hadLauncher = existsSync(layout.launcherPath)

  let release: string
  let protocol: number
  try {
    const published = publishRelease(layout, install.hostVersion, rename)
    release = published.id
    protocol = published.protocol
    const scriptPath = join(layout.releasesDir, release, CLAUDE_WRAPPER_SCRIPT)
    if (platform === 'win32') {
      await publishWindowsLauncher(layout, scriptPath, install.launcherSourcePath, deps, rename)
    } else {
      publishPosixLauncher(layout, scriptPath, rename)
    }
  } catch (e) {
    return {
      outcome: hadLauncher ? 'kept' : 'not_installed',
      release: hadLauncher ? (before?.release ?? null) : null,
      reason: reasonOf(e)
    }
  }

  try {
    mkdirSync(layout.binDir, { recursive: true })
    atomicWriteJson(layout.descriptionPath, {
      protocol,
      hostVersion: install.hostVersion,
      release
    } satisfies ClaudeWrapperDescription)
  } catch (e) {
    return {
      outcome: 'not_installed',
      release: null,
      reason: `не удалось записать ${CLAUDE_WRAPPER_DESCRIPTION}: ${reasonOf(e)}`
    }
  }

  removeOldReleases(layout, release, before?.release ?? null, rename)
  return { outcome: 'updated', release }
}

/**
 * Creates claude-wrapper-releases/<id>/ from the deployed backend's script unless a complete
 * copy exists: temp folder → script + release.json → one rename. A complete release (its
 * script hashes to the id, its release.json is there) is reused and never rewritten; an
 * incomplete folder under the id (a removal that stopped partway) is first renamed aside to
 * a `.tmp-` name, which cleanup removes, and the release is built again. Returns the id and
 * the protocol read from the script.
 */
function publishRelease(
  layout: ClaudeWrapperLayout,
  hostVersion: string,
  rename: (from: string, to: string) => void
): { id: string; protocol: number } {
  if (!existsSync(layout.backendScriptPath)) {
    throw new Error(`в развёрнутом backend нет ${CLAUDE_WRAPPER_SCRIPT}`)
  }
  // The copy is written from the same bytes the id and the protocol are read from.
  const bytes = readFileSync(layout.backendScriptPath)
  const protocol = wrapperProtocolOf(bytes.toString('utf-8'))
  if (protocol === null) {
    throw new Error(`в ${CLAUDE_WRAPPER_SCRIPT} нет строки «PROTOCOL = <номер>»`)
  }
  const id = releaseIdOf(bytes)
  const releaseDir = join(layout.releasesDir, id)
  if (isCompleteRelease(releaseDir, id)) return { id, protocol }

  mkdirSync(layout.releasesDir, { recursive: true })
  if (existsSync(releaseDir)) {
    rename(releaseDir, join(layout.releasesDir, `${RELEASE_TEMP_PREFIX}${id}-${randomSuffix()}`))
  }
  const tempDir = join(layout.releasesDir, `${RELEASE_TEMP_PREFIX}${id}-${randomSuffix()}`)
  mkdirSync(tempDir)
  try {
    writeFileSync(join(tempDir, CLAUDE_WRAPPER_SCRIPT), bytes)
    writeFileSync(
      join(tempDir, CLAUDE_WRAPPER_RELEASE_MANIFEST),
      JSON.stringify({ protocol, hostVersion }, null, 2) + '\n',
      'utf-8'
    )
    rename(tempDir, releaseDir)
  } catch (e) {
    removeQuietly(tempDir)
    // Another copy of the same bytes got there first: it is the same release.
    if (!isCompleteRelease(releaseDir, id)) throw e
  }
  return { id, protocol }
}

/** A release folder the launcher can run: release.json, and a script that hashes to `id`. */
function isCompleteRelease(releaseDir: string, id: string): boolean {
  try {
    return (
      existsSync(join(releaseDir, CLAUDE_WRAPPER_RELEASE_MANIFEST)) &&
      releaseIdOf(readFileSync(join(releaseDir, CLAUDE_WRAPPER_SCRIPT))) === id
    )
  } catch {
    return false
  }
}

/**
 * Writes the shell launcher to a temp file, makes it executable, renames it into place.
 * Removing the temp file afterwards never throws: past the rename the launcher is published.
 */
function publishPosixLauncher(
  layout: ClaudeWrapperLayout,
  scriptPath: string,
  rename: (from: string, to: string) => void
): void {
  mkdirSync(layout.binDir, { recursive: true })
  const tempPath = join(layout.binDir, `${LAUNCHER_TEMP_PREFIX}${randomSuffix()}.tmp`)
  try {
    writeFileSync(tempPath, posixLauncherText(layout.pythonPath, scriptPath), 'utf-8')
    chmodSync(tempPath, 0o755)
    rename(tempPath, layout.launcherPath)
  } finally {
    removeQuietly(tempPath)
  }
}

/**
 * Compiles launcher.cs with the paths embedded into a temp .exe and renames it into place.
 * Removing the build files afterwards never throws: once the rename succeeded, the launcher
 * is published and the description must follow (a leftover goes with the next cleanup).
 */
async function publishWindowsLauncher(
  layout: ClaudeWrapperLayout,
  scriptPath: string,
  launcherSourcePath: string | undefined,
  deps: ClaudeWrapperDeps,
  rename: (from: string, to: string) => void
): Promise<void> {
  const env = deps.env ?? process.env
  const csc = deps.findCsc
    ? deps.findCsc()
    : findCsc(windowsDir(env), (dir) => readdirSync(dir), existsSync)
  if (!csc) {
    throw new Error(
      'не найден csc.exe (.NET Framework 4 в %WINDIR%\\Microsoft.NET\\Framework64\\v4.*)'
    )
  }
  if (!launcherSourcePath || !existsSync(launcherSourcePath)) {
    throw new Error('не найден исходник запускателя launcher.cs')
  }
  const source = launcherCSharpSource(
    readFileSync(launcherSourcePath, 'utf-8'),
    layout.pythonPath,
    scriptPath
  )

  mkdirSync(layout.binDir, { recursive: true })
  const suffix = randomSuffix()
  const buildDir = join(layout.binDir, `${LAUNCHER_TEMP_PREFIX}build-${suffix}`)
  const tempExe = join(layout.binDir, `${LAUNCHER_TEMP_PREFIX}${suffix}.tmp.exe`)
  try {
    mkdirSync(buildDir)
    const sourceFile = join(buildDir, 'launcher.cs')
    writeFileSync(sourceFile, source, 'utf-8')
    const compile = deps.compile ?? runCompiler
    try {
      await compile(csc, cscArgs(sourceFile, tempExe))
    } catch (e) {
      throw new Error(`сборка запускателя не удалась: ${reasonOf(e)}`, { cause: e })
    }
    if (!existsSync(tempExe)) {
      throw new Error('сборка запускателя не создала claude-wrapper.exe')
    }
    await publishWindowsLauncherFile(tempExe, layout.launcherPath, rename, deps.sleep ?? sleep)
  } finally {
    removeQuietly(buildDir)
    removeQuietly(tempExe)
  }
}

/**
 * The atomic rename of the compiled .exe onto the permanent launcher name. A lock can be
 * brief (an antivirus scan of the new .exe), so EPERM / EBUSY / EACCES are retried a few
 * times. If the lock stays and a launcher is installed, it is named as busy: a running .exe
 * cannot be replaced while a chat is open. Without an installed launcher the OS error stands.
 */
async function publishWindowsLauncherFile(
  tempPath: string,
  launcherPath: string,
  rename: (from: string, to: string) => void,
  pause: (ms: number) => Promise<void>
): Promise<void> {
  for (let attempt = 1; ; attempt++) {
    try {
      rename(tempPath, launcherPath)
      return
    } catch (e) {
      const code = (e as NodeJS.ErrnoException).code
      if (code !== 'EPERM' && code !== 'EBUSY' && code !== 'EACCES') throw e
      if (attempt < LAUNCHER_RENAME_ATTEMPTS) {
        await pause(LAUNCHER_RENAME_RETRY_MS)
        continue
      }
      if (existsSync(launcherPath))
        throw new Error('запускатель занят (открыт чат Claude)', { cause: e })
      throw e
    }
  }
}

/**
 * Removes old releases and leftover temp files; a failure only leaves them for later. A
 * release is first renamed to a `.tmp-` name and only then deleted, so a deletion that stops
 * partway never leaves an incomplete folder under a release id.
 */
function removeOldReleases(
  layout: ClaudeWrapperLayout,
  current: string,
  previouslyDescribed: string | null,
  rename: (from: string, to: string) => void
): void {
  try {
    const entries: ReleaseEntry[] = readdirSync(layout.releasesDir).map((name) => {
      let createdMs = 0
      try {
        createdMs = statSync(
          join(layout.releasesDir, name, CLAUDE_WRAPPER_RELEASE_MANIFEST)
        ).mtimeMs
      } catch {
        // No manifest: oldest.
      }
      return { name, createdMs }
    })
    for (const name of releasesToRemove(entries, current, previouslyDescribed)) {
      try {
        let path = join(layout.releasesDir, name)
        if (RELEASE_ID_PATTERN.test(name)) {
          const aside = join(layout.releasesDir, `${RELEASE_TEMP_PREFIX}${name}-${randomSuffix()}`)
          rename(path, aside)
          path = aside
        }
        rmSync(path, { recursive: true, force: true })
      } catch {
        // In use (Windows) or not ours to remove: the next deploy tries again.
      }
    }
    for (const name of readdirSync(layout.binDir)) {
      if (!name.startsWith(LAUNCHER_TEMP_PREFIX)) continue
      try {
        rmSync(join(layout.binDir, name), { recursive: true, force: true })
      } catch {
        // Same as above.
      }
    }
  } catch {
    // Cleanup never changes the outcome.
  }
}

function runCompiler(csc: string, args: string[]): Promise<void> {
  return new Promise((resolve, reject) => {
    execFile(
      csc,
      args,
      { timeout: COMPILE_TIMEOUT_MS, windowsHide: true },
      (error, stdout, stderr) => {
        if (error) {
          const output = `${stdout}\n${stderr}`.trim()
          reject(new Error(output || error.message))
        } else {
          resolve()
        }
      }
    )
  })
}

/** rmSync that never throws: for temp files whose leftovers the next cleanup removes. */
function removeQuietly(path: string): void {
  try {
    rmSync(path, { recursive: true, force: true })
  } catch {
    // Left for the next deploy's cleanup.
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

function randomSuffix(): string {
  return randomBytes(4).toString('hex')
}

function reasonOf(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}

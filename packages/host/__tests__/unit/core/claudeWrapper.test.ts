/*
 * Unit tests for src/core/claudeWrapper.ts: the Claude wrapper install step of the deploy
 * (DUE069). The POSIX tests publish a real launcher into a temp DuetData whose path holds a
 * space, Cyrillic and a single quote, and run a fake claude through it. The Windows build
 * cannot run here: its csc.exe lookup, command and outcomes run with an injected compiler.
 */
import { describe, it, expect, beforeEach, afterEach } from 'vitest'
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  renameSync,
  rmSync,
  statSync,
  writeFileSync,
  chmodSync,
  cpSync,
  utimesSync
} from 'fs'
import { basename, dirname, join } from 'path'
import { tmpdir } from 'os'
import { createHash } from 'crypto'
import { spawn, spawnSync } from 'child_process'

import {
  CLAUDE_WRAPPER_PROTOCOL,
  claudeWrapperLayout,
  claudeWrapperLogLine,
  cscArgs,
  csharpStringLiteral,
  findCsc,
  installClaudeWrapper,
  launcherCSharpSource,
  posixLauncherText,
  readClaudeWrapperDescription,
  releaseIdOf,
  releasesToRemove,
  shellQuote,
  windowsDir,
  wrapperProtocolOf,
  type ClaudeWrapperDeps,
  type ClaudeWrapperResult
} from '../../../src/core/claudeWrapper'
import { venvPythonPath } from '../../../src/core/backend'

/**
 * Swap DuetData/backend for a fresh copy of `resources/backend`, the way `duet backend deploy`
 * does: copy beside it, then two renames.
 */
function swapBackend(paths: { resourcesPath: string; duetDataPath: string }): void {
  const target = join(paths.duetDataPath, 'backend')
  rmSync(`${target}.new`, { recursive: true, force: true })
  cpSync(join(paths.resourcesPath, 'backend'), `${target}.new`, { recursive: true })
  if (existsSync(target)) renameSync(target, `${target}.old`)
  renameSync(`${target}.new`, target)
  rmSync(`${target}.old`, { recursive: true, force: true })
}

const LAUNCHER_CS = join(import.meta.dirname, '../../../resources/claude-wrapper/launcher.cs')
const PACKAGES = join(import.meta.dirname, '../../../..')
const posixOnly = process.platform === 'win32'

/** Fake venv interpreter: checks the launcher's `-I -S`, then runs the "script" with sh. */
const FAKE_PYTHON = [
  '#!/bin/sh',
  '[ "$1" = "-I" ] && [ "$2" = "-S" ] || { echo "bad interpreter flags: $*" >&2; exit 98; }',
  'shift 2',
  'exec /bin/sh "$@"',
  ''
].join('\n')

/**
 * The `PROTOCOL = <n>` line Host reads from claude_wrapper.py, inside a no-op heredoc so the
 * fake interpreter's sh skips it.
 */
const protocolLine = (protocol = 1): string => `: <<'EOF'\nPROTOCOL = ${protocol}\nEOF\n`

/** Fake claude_wrapper.py (a shell script for the fake interpreter): marks the launch. */
const fakeWrapperScript = (tag = 'v1', protocol = 1): string =>
  `# fake claude_wrapper.py ${tag}\n${protocolLine(protocol)}exec "$@" --via-wrapper\n`

/** Fake claude: prints its arguments one per line, then its stdin, exits 7. */
const FAKE_CLAUDE = [
  '#!/bin/sh',
  'for a in "$@"; do printf "arg:%s\\n" "$a"; done',
  'cat',
  'exit 7',
  ''
].join('\n')

interface Fixture {
  root: string
  duetData: string
  fakeClaude: string
}

function createFixture(): Fixture {
  const root = mkdtempSync(join(tmpdir(), 'duet-wrapper-'))
  const duetData = join(root, "Duet Data's Дуэт")
  mkdirSync(join(duetData, 'backend'), { recursive: true })
  const fakeClaude = join(root, 'fake claude')
  writeFileSync(fakeClaude, FAKE_CLAUDE)
  chmodSync(fakeClaude, 0o755)
  return { root, duetData, fakeClaude }
}

function installFakePython(duetData: string): void {
  const python = join(duetData, '.venv', 'bin', 'python3')
  mkdirSync(join(duetData, '.venv', 'bin'), { recursive: true })
  writeFileSync(python, FAKE_PYTHON)
  chmodSync(python, 0o755)
}

function writeBackendScript(duetData: string, text: string): string {
  writeFileSync(join(duetData, 'backend', 'claude_wrapper.py'), text)
  return createHash('sha256').update(text).digest('hex').slice(0, 16)
}

function runLauncher(
  launcher: string,
  args: string[],
  input = ''
): { status: number | null; lines: string[]; stderr: string } {
  const result = spawnSync(launcher, args, { input, encoding: 'utf-8' })
  return {
    status: result.status,
    lines: result.stdout.split('\n').filter((l) => l !== ''),
    stderr: result.stderr
  }
}

/** A busy launcher: the rename onto the permanent name fails like a running .exe. */
function busyRename(launcherPath: string, code = 'EPERM'): ClaudeWrapperDeps['rename'] {
  return (from, to) => {
    if (to === launcherPath) {
      throw Object.assign(new Error(`${code}: operation not permitted, rename`), { code })
    }
    renameSync(from, to)
  }
}

describe('core/claudeWrapper', () => {
  // ===========================================================================
  // Pure parts of the plan
  // ===========================================================================

  describe('releaseIdOf', () => {
    it('is the first 16 lowercase hex chars of the SHA-256 of the bytes', () => {
      const bytes = Buffer.from('print("hi")\n')
      const id = releaseIdOf(bytes)
      expect(id).toMatch(/^[0-9a-f]{16}$/)
      expect(id).toBe(createHash('sha256').update(bytes).digest('hex').slice(0, 16))
      expect(releaseIdOf(Buffer.from('print("hi") \n'))).not.toBe(id)
    })
  })

  describe('wrapperProtocolOf', () => {
    it('reads the PROTOCOL line of the script, LF or CRLF', () => {
      expect(wrapperProtocolOf('import os\n\nPROTOCOL = 3\n\nX = 1\n')).toBe(3)
      expect(wrapperProtocolOf('import os\r\nPROTOCOL = 12\r\nX = 1\r\n')).toBe(12)
    })

    it('is null without an exact PROTOCOL line', () => {
      expect(wrapperProtocolOf('import os\n')).toBeNull()
      expect(wrapperProtocolOf('PROTOCOL = "1"\n')).toBeNull()
      expect(wrapperProtocolOf('    PROTOCOL = 1\n')).toBeNull()
      expect(wrapperProtocolOf('MY_PROTOCOL = 1\n')).toBeNull()
    })
  })

  describe('one launch protocol across the packages', () => {
    it('the extension, claude_wrapper.py and Host carry the same number', () => {
      const launches = readFileSync(
        join(PACKAGES, 'extension', 'src', 'core', 'agents', 'launches.ts'),
        'utf-8'
      )
      const extension = /^export const LAUNCH_PROTOCOL = (\d+);?\r?$/m.exec(launches)
      expect(extension).not.toBeNull()
      const wrapper = wrapperProtocolOf(
        readFileSync(join(PACKAGES, 'backend', 'claude_wrapper.py'), 'utf-8')
      )
      expect(Number(extension![1])).toBe(CLAUDE_WRAPPER_PROTOCOL)
      expect(wrapper).toBe(CLAUDE_WRAPPER_PROTOCOL)
    })
  })

  describe('claudeWrapperLayout', () => {
    it('names the POSIX launcher and the backend venv interpreter bin/python3', () => {
      const layout = claudeWrapperLayout('/D', 'darwin')
      // Paths are joined with the host's separator, so expectations use join too.
      expect(layout.launcherPath).toBe(join('/D', 'bin', 'claude-wrapper'))
      expect(layout.descriptionPath).toBe(join('/D', 'bin', 'claude-wrapper.json'))
      expect(layout.releasesDir).toBe(join('/D', 'bin', 'claude-wrapper-releases'))
      expect(layout.pythonPath).toBe(join('/D', '.venv', 'bin', 'python3'))
      expect(layout.pythonPath).toBe(venvPythonPath(join('/D', '.venv'), 'darwin'))
      expect(layout.backendScriptPath).toBe(join('/D', 'backend', 'claude_wrapper.py'))
    })

    it('names the Windows .exe launcher and the venv Scripts/python.exe', () => {
      const layout = claudeWrapperLayout('/D', 'win32')
      expect(layout.launcherPath).toBe(join('/D', 'bin', 'claude-wrapper.exe'))
      expect(layout.pythonPath).toBe(join('/D', '.venv', 'Scripts', 'python.exe'))
      expect(layout.pythonPath).toBe(venvPythonPath(join('/D', '.venv'), 'win32'))
    })
  })

  describe('shellQuote', () => {
    it.skipIf(posixOnly).each([
      ['plain', '/a/b'],
      ['space', '/a b/c'],
      ['single quote', "/Duet Data's/x"],
      ['Cyrillic', '/Дуэт/обёртка'],
      ['shell syntax', '/$HOME/`id`/"q"/\\n/*'],
      ['newline', '/a\nb']
    ])('keeps %s as one word', (_label, value) => {
      const result = spawnSync('/bin/sh', ['-c', `printf '%s' ${shellQuote(value)}`], {
        encoding: 'utf-8'
      })
      expect(result.stdout).toBe(value)
    })
  })

  describe('posixLauncherText', () => {
    it('checks the interpreter and the script before exec, and falls back to exec "$@"', () => {
      const text = posixLauncherText("/D's/.venv/bin/python", '/D/r/claude_wrapper.py')
      expect(text.startsWith('#!/bin/sh\n')).toBe(true)
      expect(text).toContain(`python='/D'\\''s/.venv/bin/python'`)
      expect(text).toContain(`script='/D/r/claude_wrapper.py'`)
      const lines = text.split('\n')
      const check = lines.indexOf('if [ -x "$python" ] && [ -f "$script" ]; then')
      expect(check).toBeGreaterThan(0)
      expect(lines[check + 1]).toBe('  DUET_WRAPPER_LC_CTYPE="${LC_CTYPE+set:$LC_CTYPE}"')
      expect(lines[check + 2]).toBe('  export DUET_WRAPPER_LC_CTYPE')
      expect(lines[check + 3]).toBe('  exec "$python" -I -S "$script" "$@"')
      expect(lines[check + 4]).toBe('fi')
      expect(lines[check + 5]).toBe('exec "$@"')
    })
  })

  describe('launcher.cs', () => {
    it('escapes C# string literals so any path survives any source encoding', () => {
      expect(csharpStringLiteral('C:\\Users\\a b\\x.exe')).toBe('"C:\\\\Users\\\\a b\\\\x.exe"')
      expect(csharpStringLiteral('a"b')).toBe('"a\\"b"')
      expect(csharpStringLiteral('Дуэт')).toBe('"\\u0414\\u0443\\u044d\\u0442"')
      expect(csharpStringLiteral('a\nb')).toBe('"a\\u000ab"')
      expect(csharpStringLiteral("it's")).toBe(`"it's"`)
    })

    it('embeds the interpreter and the release script into the shipped launcher.cs', () => {
      const template = readFileSync(LAUNCHER_CS, 'utf-8')
      const source = launcherCSharpSource(
        template,
        'C:\\Users\\Дуэт\\DuetData\\.venv\\Scripts\\python.exe',
        'C:\\Users\\Дуэт\\DuetData\\bin\\claude-wrapper-releases\\0123456789abcdef\\claude_wrapper.py'
      )
      expect(source).not.toContain('{{PYTHON_PATH}}')
      expect(source).not.toContain('{{SCRIPT_PATH}}')
      expect(source).toContain(
        'PythonPath = "C:\\\\Users\\\\\\u0414\\u0443\\u044d\\u0442\\\\DuetData\\\\.venv\\\\Scripts\\\\python.exe";'
      )
      expect(source).toContain('0123456789abcdef\\\\claude_wrapper.py";')
    })

    it('carries the launch mechanics the design requires', () => {
      const template = readFileSync(LAUNCHER_CS, 'utf-8')
      for (const needle of [
        'GetCommandLineW',
        'CREATE_SUSPENDED',
        'JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE',
        'AssignProcessToJobObject',
        'ResumeThread',
        'STARTF_USESTDHANDLES',
        'GetExitCodeProcess',
        '" -I -S "'
      ]) {
        expect(template).toContain(needle)
      }
    })

    it('refuses a template without exactly one of each placeholder', () => {
      expect(() => launcherCSharpSource('class A {}', 'p', 's')).toThrow('launcher.cs')
      expect(() =>
        launcherCSharpSource('"{{PYTHON_PATH}}" "{{PYTHON_PATH}}" "{{SCRIPT_PATH}}"', 'p', 's')
      ).toThrow('launcher.cs')
    })
  })

  describe('csc.exe', () => {
    const fw = 'C:\\Windows\\Microsoft.NET\\Framework64'

    it('takes csc.exe of the highest v4.* under Framework64', () => {
      const present = new Set([`${fw}\\v4.0.30319\\csc.exe`, `${fw}\\v3.5\\csc.exe`])
      const csc = findCsc(
        'C:\\Windows',
        () => ['v2.0.50727', 'v3.5', 'v4.0.30319', 'v4.9.1', 'v4.x', 'Microsoft.NET'],
        (p) => present.has(p)
      )
      // v4.9.1 has no csc.exe, so the next v4 wins; v3.5 is never taken.
      expect(csc).toBe(`${fw}\\v4.0.30319\\csc.exe`)
    })

    it('is null without a v4 compiler or a Framework64 folder', () => {
      expect(
        findCsc(
          'C:\\Windows',
          () => ['v3.5'],
          () => true
        )
      ).toBeNull()
      expect(
        findCsc(
          'C:\\Windows',
          () => {
            throw new Error('ENOENT')
          },
          () => true
        )
      ).toBeNull()
    })

    it('reads the Windows folder from WINDIR, then SystemRoot', () => {
      expect(windowsDir({ WINDIR: 'D:\\Win' })).toBe('D:\\Win')
      expect(windowsDir({ SystemRoot: 'E:\\Win' })).toBe('E:\\Win')
      expect(windowsDir({})).toBe('C:\\Windows')
    })

    it('compiles one source into a console exe, UTF-8 source, explicit output', () => {
      expect(cscArgs('C:\\b\\launcher.cs', 'C:\\Д b\\.claude-wrapper-1.tmp.exe')).toEqual([
        '/nologo',
        '/target:exe',
        '/optimize+',
        '/codepage:65001',
        '/out:C:\\Д b\\.claude-wrapper-1.tmp.exe',
        'C:\\b\\launcher.cs'
      ])
    })
  })

  describe('releasesToRemove', () => {
    const A = 'aaaaaaaaaaaaaaaa'
    const B = 'bbbbbbbbbbbbbbbb'
    const C = 'cccccccccccccccc'
    const D = 'dddddddddddddddd'

    it('keeps the current release and the one the description named before', () => {
      const entries = [
        { name: A, createdMs: 1 },
        { name: B, createdMs: 2 },
        { name: C, createdMs: 3 },
        { name: D, createdMs: 4 }
      ]
      // D was built by a deploy whose launcher was busy; B is what the launcher ran.
      expect(releasesToRemove(entries, C, B).sort()).toEqual([A, D])
    })

    it('keeps the newest other release when the description did not change', () => {
      const entries = [
        { name: A, createdMs: 1 },
        { name: B, createdMs: 3 },
        { name: C, createdMs: 2 }
      ]
      expect(releasesToRemove(entries, C, C)).toEqual([A])
      expect(releasesToRemove(entries, C, null)).toEqual([A])
    })

    it('removes leftover temp folders and leaves unknown names alone', () => {
      const entries = [
        { name: A, createdMs: 1 },
        { name: `.tmp-${B}-1234abcd`, createdMs: 0 },
        { name: 'README.md', createdMs: 0 }
      ]
      expect(releasesToRemove(entries, A, null)).toEqual([`.tmp-${B}-1234abcd`])
    })
  })

  describe('claudeWrapperLogLine', () => {
    it('words the three outcomes for the deploy log', () => {
      expect(claudeWrapperLogLine({ outcome: 'updated', release: 'abc' })).toBe(
        'Обёртка Duet обновлена (выпуск abc)'
      )
      expect(
        claudeWrapperLogLine({ outcome: 'kept', release: 'abc', reason: 'запускатель занят' })
      ).toBe(
        'Обёртка Duet: сохранена прежняя рабочая версия — запускатель занят. ' +
          'Закройте чаты Claude и повторите деплой'
      )
      expect(
        claudeWrapperLogLine({ outcome: 'not_installed', release: null, reason: 'нет csc.exe' })
      ).toBe('Обёртка Duet не установлена: нет csc.exe')
    })
  })

  // ===========================================================================
  // Install on POSIX: real files, real launcher
  // ===========================================================================

  describe.skipIf(posixOnly)('installClaudeWrapper on POSIX', () => {
    let fx: Fixture

    beforeEach(() => {
      fx = createFixture()
      installFakePython(fx.duetData)
    })

    afterEach(() => {
      rmSync(fx.root, { recursive: true, force: true })
    })

    const install = (
      deps?: ClaudeWrapperDeps,
      hostVersion = '0.1.40'
    ): Promise<ClaudeWrapperResult> =>
      installClaudeWrapper({ duetDataPath: fx.duetData, hostVersion }, deps)

    it('first install: release, executable launcher, description', async () => {
      const id = writeBackendScript(fx.duetData, fakeWrapperScript())
      const layout = claudeWrapperLayout(fx.duetData)

      const result = await install()

      expect(result).toEqual({ outcome: 'updated', release: id })
      const releaseDir = join(layout.releasesDir, id)
      expect(readFileSync(join(releaseDir, 'claude_wrapper.py'), 'utf-8')).toBe(fakeWrapperScript())
      expect(JSON.parse(readFileSync(join(releaseDir, 'release.json'), 'utf-8'))).toEqual({
        protocol: 1,
        hostVersion: '0.1.40'
      })
      expect(statSync(layout.launcherPath).mode & 0o111).toBe(0o111)
      expect(readClaudeWrapperDescription(layout.descriptionPath)).toEqual({
        protocol: CLAUDE_WRAPPER_PROTOCOL,
        hostVersion: '0.1.40',
        release: id
      })
      // Nothing but the set is left in bin/.
      expect(readdirSync(layout.binDir).sort()).toEqual([
        'claude-wrapper',
        'claude-wrapper-releases',
        'claude-wrapper.json'
      ])
      expect(readdirSync(layout.releasesDir)).toEqual([id])
    })

    it('runs claude through the release with arguments, stdin and exit code intact', async () => {
      writeBackendScript(fx.duetData, fakeWrapperScript())
      await install()
      const { launcherPath } = claudeWrapperLayout(fx.duetData)

      const run = runLauncher(
        launcherPath,
        [fx.fakeClaude, '--input-format', 'stream-json', 'a b', "it's", '', 'Дуэт'],
        '{"type":"user"}\n'
      )

      expect(run.stderr).toBe('')
      expect(run.status).toBe(7)
      expect(run.lines).toEqual([
        'arg:--input-format',
        'arg:stream-json',
        'arg:a b',
        "arg:it's",
        'arg:',
        'arg:Дуэт',
        'arg:--via-wrapper',
        '{"type":"user"}'
      ])
    })

    it('runs claude unchanged when the interpreter is missing', async () => {
      writeBackendScript(fx.duetData, fakeWrapperScript())
      await install()
      rmSync(join(fx.duetData, '.venv'), { recursive: true })

      const run = runLauncher(claudeWrapperLayout(fx.duetData).launcherPath, [fx.fakeClaude, 'x'])

      expect(run.status).toBe(7)
      expect(run.lines).toEqual(['arg:x'])
    })

    it('runs claude unchanged when the interpreter is not executable', async () => {
      writeBackendScript(fx.duetData, fakeWrapperScript())
      await install()
      chmodSync(join(fx.duetData, '.venv', 'bin', 'python3'), 0o644)

      const run = runLauncher(claudeWrapperLayout(fx.duetData).launcherPath, [fx.fakeClaude, 'x'])

      expect(run.lines).toEqual(['arg:x'])
    })

    it('runs claude unchanged when the release script is missing', async () => {
      const id = writeBackendScript(fx.duetData, fakeWrapperScript())
      await install()
      const layout = claudeWrapperLayout(fx.duetData)
      rmSync(join(layout.releasesDir, id), { recursive: true })

      const run = runLauncher(layout.launcherPath, [fx.fakeClaude, 'x'])

      expect(run.status).toBe(7)
      expect(run.lines).toEqual(['arg:x'])
    })

    it('same Host version, changed claude_wrapper.py: new release, launcher and description', async () => {
      const first = writeBackendScript(fx.duetData, fakeWrapperScript('v1'))
      await install()
      const second = writeBackendScript(fx.duetData, fakeWrapperScript('v2'))

      const result = await install()

      const layout = claudeWrapperLayout(fx.duetData)
      expect(second).not.toBe(first)
      expect(result).toEqual({ outcome: 'updated', release: second })
      expect(readFileSync(layout.launcherPath, 'utf-8')).toContain(`/${second}/claude_wrapper.py`)
      expect(readClaudeWrapperDescription(layout.descriptionPath)?.release).toBe(second)
      // The previous release stays: a running launch may still use it.
      expect(readdirSync(layout.releasesDir).sort()).toEqual([first, second].sort())
    })

    it('same claude_wrapper.py: the release folder is reused untouched, the launcher rebuilt', async () => {
      const id = writeBackendScript(fx.duetData, fakeWrapperScript())
      await install()
      const layout = claudeWrapperLayout(fx.duetData)
      const manifest = join(layout.releasesDir, id, 'release.json')
      const past = new Date('2026-01-01T00:00:00Z')
      utimesSync(manifest, past, past)
      const manifestBefore = statSync(manifest)
      const launcherBefore = statSync(layout.launcherPath)

      const result = await install(undefined, '0.1.41')

      expect(result).toEqual({ outcome: 'updated', release: id })
      const manifestAfter = statSync(manifest)
      expect(manifestAfter.ino).toBe(manifestBefore.ino)
      expect(manifestAfter.mtimeMs).toBe(manifestBefore.mtimeMs)
      // release.json keeps the Host version that created it; the description is current.
      expect(JSON.parse(readFileSync(manifest, 'utf-8')).hostVersion).toBe('0.1.40')
      expect(readClaudeWrapperDescription(layout.descriptionPath)?.hostVersion).toBe('0.1.41')
      expect(statSync(layout.launcherPath).ino).not.toBe(launcherBefore.ino)
    })

    it('makes the launcher executable before the rename and writes the description after it', async () => {
      const first = writeBackendScript(fx.duetData, fakeWrapperScript('v1'))
      await install()
      const second = writeBackendScript(fx.duetData, fakeWrapperScript('v2'))
      const layout = claudeWrapperLayout(fx.duetData)
      const seen: { executable: boolean; describedRelease: string | undefined }[] = []

      await install({
        rename: (from, to) => {
          if (to === layout.launcherPath) {
            seen.push({
              executable: (statSync(from).mode & 0o111) === 0o111,
              describedRelease: readClaudeWrapperDescription(layout.descriptionPath)?.release
            })
          }
          renameSync(from, to)
        }
      })

      expect(seen).toEqual([{ executable: true, describedRelease: first }])
      expect(readClaudeWrapperDescription(layout.descriptionPath)?.release).toBe(second)
    })

    it('busy launcher: keeps the previous launcher, release and description with a warning', async () => {
      const first = writeBackendScript(fx.duetData, fakeWrapperScript('v1'))
      await install()
      const layout = claudeWrapperLayout(fx.duetData)
      const launcherBefore = readFileSync(layout.launcherPath, 'utf-8')
      const descriptionBefore = readFileSync(layout.descriptionPath, 'utf-8')
      const second = writeBackendScript(fx.duetData, fakeWrapperScript('v2'))

      const result = await install({ rename: busyRename(layout.launcherPath) })

      expect(result.outcome).toBe('kept')
      expect(result.release).toBe(first)
      // Only a running .exe is "busy"; on POSIX the error itself is the reason.
      expect(result.reason).toBe('EPERM: operation not permitted, rename')
      expect(readFileSync(layout.launcherPath, 'utf-8')).toBe(launcherBefore)
      expect(readFileSync(layout.descriptionPath, 'utf-8')).toBe(descriptionBefore)
      expect(existsSync(join(layout.releasesDir, first, 'claude_wrapper.py'))).toBe(true)
      // The new release is published (immutable, harmless) but nothing points at it yet.
      expect(existsSync(join(layout.releasesDir, second))).toBe(true)
      expect(readdirSync(layout.binDir).filter((n) => n.startsWith('.'))).toEqual([])
      // The kept set still works.
      expect(runLauncher(layout.launcherPath, [fx.fakeClaude]).lines).toEqual(['arg:--via-wrapper'])
    })

    it('not installed: the first install has no claude_wrapper.py', async () => {
      const result = await install()

      const layout = claudeWrapperLayout(fx.duetData)
      expect(result).toEqual({
        outcome: 'not_installed',
        release: null,
        reason: 'в развёрнутом backend нет claude_wrapper.py'
      })
      expect(existsSync(layout.launcherPath)).toBe(false)
      expect(existsSync(layout.descriptionPath)).toBe(false)
    })

    it('kept: an installed wrapper survives a backend without claude_wrapper.py', async () => {
      const id = writeBackendScript(fx.duetData, fakeWrapperScript())
      await install()
      rmSync(join(fx.duetData, 'backend', 'claude_wrapper.py'))

      const result = await install()

      expect(result.outcome).toBe('kept')
      expect(result.release).toBe(id)
      expect(existsSync(claudeWrapperLayout(fx.duetData).launcherPath)).toBe(true)
    })

    it('not installed: the description cannot be written after the launcher is published', async () => {
      writeBackendScript(fx.duetData, fakeWrapperScript())
      const layout = claudeWrapperLayout(fx.duetData)
      // A non-empty folder in the description's place makes its rename fail.
      mkdirSync(join(layout.descriptionPath, 'blocker'), { recursive: true })

      const result = await install()

      expect(result.outcome).toBe('not_installed')
      expect(result.reason).toMatch(/^не удалось записать claude-wrapper\.json: /)
    })

    it('records the protocol of the released script, not the Host constant', async () => {
      // A branch moved the wrapper to the next protocol; this Host was built with the old one.
      const next = CLAUDE_WRAPPER_PROTOCOL + 1
      const id = writeBackendScript(fx.duetData, fakeWrapperScript('v2', next))
      const layout = claudeWrapperLayout(fx.duetData)

      const result = await install()

      expect(result).toEqual({ outcome: 'updated', release: id })
      const manifest = join(layout.releasesDir, id, 'release.json')
      expect(JSON.parse(readFileSync(manifest, 'utf-8')).protocol).toBe(next)
      expect(readClaudeWrapperDescription(layout.descriptionPath)?.protocol).toBe(next)
    })

    it('a script without a PROTOCOL line is not released', async () => {
      const layout = claudeWrapperLayout(fx.duetData)
      const reason = 'в claude_wrapper.py нет строки «PROTOCOL = <номер>»'
      writeBackendScript(fx.duetData, 'exec "$@" --via-wrapper\n')

      expect(await install()).toEqual({ outcome: 'not_installed', release: null, reason })
      expect(existsSync(layout.releasesDir)).toBe(false)
      expect(existsSync(layout.launcherPath)).toBe(false)
      expect(existsSync(layout.descriptionPath)).toBe(false)

      const id = writeBackendScript(fx.duetData, fakeWrapperScript())
      await install()
      const descriptionBefore = readFileSync(layout.descriptionPath, 'utf-8')
      writeBackendScript(fx.duetData, 'exec "$@" --via-wrapper\n')

      expect(await install()).toEqual({ outcome: 'kept', release: id, reason })
      expect(readFileSync(layout.descriptionPath, 'utf-8')).toBe(descriptionBefore)
      expect(readdirSync(layout.releasesDir)).toEqual([id])
    })

    it.each<[string, (releaseDir: string) => void]>([
      ['only release.json', (dir) => writeFileSync(join(dir, 'release.json'), '{}')],
      [
        'a script of other bytes',
        (dir) => {
          writeFileSync(join(dir, 'release.json'), '{}')
          writeFileSync(join(dir, 'claude_wrapper.py'), fakeWrapperScript('truncated'))
        }
      ],
      [
        'the script without release.json',
        (dir) => writeFileSync(join(dir, 'claude_wrapper.py'), fakeWrapperScript())
      ]
    ])('an incomplete folder under the release id (%s) is built again', async (_label, leave) => {
      // A removal that stopped partway, then the same bytes come back (a branch switch).
      const id = writeBackendScript(fx.duetData, fakeWrapperScript())
      const layout = claudeWrapperLayout(fx.duetData)
      const releaseDir = join(layout.releasesDir, id)
      mkdirSync(releaseDir, { recursive: true })
      leave(releaseDir)

      const result = await install()

      expect(result).toEqual({ outcome: 'updated', release: id })
      expect(readFileSync(join(releaseDir, 'claude_wrapper.py'), 'utf-8')).toBe(fakeWrapperScript())
      expect(JSON.parse(readFileSync(join(releaseDir, 'release.json'), 'utf-8'))).toEqual({
        protocol: 1,
        hostVersion: '0.1.40'
      })
      // The incomplete folder was moved aside to a .tmp- name, which cleanup removed.
      expect(readdirSync(layout.releasesDir)).toEqual([id])
      expect(runLauncher(layout.launcherPath, [fx.fakeClaude]).lines).toEqual(['arg:--via-wrapper'])
    })

    it('cleanup renames a release to a .tmp- name before deleting it', async () => {
      const v1 = writeBackendScript(fx.duetData, fakeWrapperScript('v1'))
      await install()
      const v2 = writeBackendScript(fx.duetData, fakeWrapperScript('v2'))
      await install()
      const v3 = writeBackendScript(fx.duetData, fakeWrapperScript('v3'))
      const layout = claudeWrapperLayout(fx.duetData)
      const renames: [string, string][] = []

      await install({
        rename: (from, to) => {
          renames.push([from, to])
          renameSync(from, to)
        }
      })

      const aside = renames.find(([from]) => from === join(layout.releasesDir, v1))
      expect(aside).toBeDefined()
      expect(dirname(aside![1])).toBe(layout.releasesDir)
      expect(basename(aside![1])).toMatch(new RegExp(`^\\.tmp-${v1}-[0-9a-f]{8}$`))
      expect(readdirSync(layout.releasesDir).sort()).toEqual([v2, v3].sort())
    })

    it('cleanup keeps the described release and one previous, and removes leftovers', async () => {
      const v1 = writeBackendScript(fx.duetData, fakeWrapperScript('v1'))
      await install()
      const v2 = writeBackendScript(fx.duetData, fakeWrapperScript('v2'))
      await install()
      const layout = claudeWrapperLayout(fx.duetData)
      mkdirSync(join(layout.releasesDir, `.tmp-${v1}-deadbeef`))
      writeFileSync(join(layout.binDir, '.claude-wrapper-deadbeef.tmp'), 'stale')
      const v3 = writeBackendScript(fx.duetData, fakeWrapperScript('v3'))

      await install()

      expect(readdirSync(layout.releasesDir).sort()).toEqual([v2, v3].sort())
      expect(readdirSync(layout.binDir).filter((n) => n.startsWith('.'))).toEqual([])
      expect(readClaudeWrapperDescription(layout.descriptionPath)?.release).toBe(v3)
    })

    it('a launch through the release is not interrupted by the backend folder swap', async () => {
      // The deployed backend in the regular deploy layout: resources/backend → DuetData/backend.
      const resources = join(fx.root, 'resources')
      mkdirSync(join(resources, 'backend'), { recursive: true })
      const blockingScript =
        protocolLine() + 'echo started >&2\nread line\nexec "$@" --via-wrapper "$line"\n'
      writeFileSync(join(resources, 'backend', 'claude_wrapper.py'), blockingScript)
      const paths = { resourcesPath: resources, duetDataPath: fx.duetData, appVersion: '0.1.40' }
      swapBackend(paths)
      await install()
      const layout = claudeWrapperLayout(fx.duetData)

      // A chat launch that is still inside the wrapper when the deploy swaps backend/.
      const child = spawn(layout.launcherPath, [fx.fakeClaude, 'running'])
      let stdout = ''
      child.stdout.on('data', (d) => (stdout += d))
      await new Promise<void>((resolve) => child.stderr.once('data', () => resolve()))

      // The gap between the deploy's two renames: there is no backend/ at all.
      renameSync(join(fx.duetData, 'backend'), join(fx.duetData, 'backend.old'))
      const inGap = spawnSync(layout.launcherPath, [fx.fakeClaude, 'gap'], {
        input: 'go\n',
        encoding: 'utf-8'
      })
      expect(inGap.stdout.split('\n').filter(Boolean)).toEqual([
        'arg:gap',
        'arg:--via-wrapper',
        'arg:go'
      ])
      renameSync(join(fx.duetData, 'backend.old'), join(fx.duetData, 'backend'))
      // And a full deploy swap while the first launch is still running.
      swapBackend(paths)

      const exit = new Promise<number | null>((resolve) => child.on('exit', resolve))
      child.stdin.end('go\nafter\n')
      expect(await exit).toBe(7)
      expect(stdout.split('\n').filter(Boolean)).toEqual([
        'arg:running',
        'arg:--via-wrapper',
        'arg:go',
        'after'
      ])
    })
  })

  // ===========================================================================
  // Install on Windows: injected platform and compiler
  // ===========================================================================

  describe('installClaudeWrapper on Windows (injected compiler)', () => {
    let fx: Fixture
    let template: string
    let compiles: { csc: string; args: string[] }[]

    beforeEach(() => {
      fx = createFixture()
      template = join(fx.root, 'launcher.cs')
      writeFileSync(template, readFileSync(LAUNCHER_CS, 'utf-8'))
      compiles = []
    })

    afterEach(() => {
      rmSync(fx.root, { recursive: true, force: true })
    })

    const CSC = 'C:\\Windows\\Microsoft.NET\\Framework64\\v4.0.30319\\csc.exe'

    /** A stand-in csc.exe: the "exe" it writes is the source it was given. */
    const fakeCompile = async (csc: string, args: string[]): Promise<void> => {
      compiles.push({ csc, args })
      const out = args.find((a) => a.startsWith('/out:'))!.slice('/out:'.length)
      writeFileSync(out, readFileSync(args[args.length - 1]))
    }

    const windows = (extra: Partial<ClaudeWrapperDeps> = {}): ClaudeWrapperDeps => ({
      platform: 'win32',
      findCsc: () => CSC,
      compile: fakeCompile,
      sleep: async () => {},
      ...extra
    })

    /** A rename onto the launcher that fails with `code` `times` times, then works. */
    const lockedRename = (
      launcherPath: string,
      code: string,
      times: number,
      attempts: string[]
    ): ClaudeWrapperDeps['rename'] => {
      let failures = 0
      return (from, to) => {
        if (to === launcherPath) {
          attempts.push(from)
          if (failures++ < times) {
            throw Object.assign(new Error(`${code}: operation not permitted, rename`), { code })
          }
        }
        renameSync(from, to)
      }
    }

    const install = (
      deps: ClaudeWrapperDeps,
      launcherSourcePath: string | undefined = template
    ): Promise<ClaudeWrapperResult> =>
      installClaudeWrapper(
        { duetDataPath: fx.duetData, hostVersion: '0.1.40', launcherSourcePath },
        deps
      )

    it('compiles launcher.cs with the release path embedded and publishes the .exe', async () => {
      const id = writeBackendScript(fx.duetData, fakeWrapperScript())
      const layout = claudeWrapperLayout(fx.duetData, 'win32')

      const result = await install(windows())

      expect(result).toEqual({ outcome: 'updated', release: id })
      expect(compiles).toHaveLength(1)
      expect(compiles[0].csc).toBe(CSC)
      const [source] = compiles[0].args.slice(-1)
      const out = compiles[0].args.find((a) => a.startsWith('/out:'))!.slice(5)
      expect(compiles[0].args).toEqual(cscArgs(source, out))
      expect(out.startsWith(join(layout.binDir, '.claude-wrapper-'))).toBe(true)
      const exe = readFileSync(layout.launcherPath, 'utf-8')
      expect(exe).toContain(csharpStringLiteral(layout.pythonPath))
      expect(exe).toContain(csharpStringLiteral(join(layout.releasesDir, id, 'claude_wrapper.py')))
      expect(readClaudeWrapperDescription(layout.descriptionPath)?.release).toBe(id)
      expect(readdirSync(layout.binDir).filter((n) => n.startsWith('.'))).toEqual([])
    })

    it('a changed launcher.cs with the same Python reaches the install', async () => {
      const id = writeBackendScript(fx.duetData, fakeWrapperScript())
      await install(windows())
      const layout = claudeWrapperLayout(fx.duetData, 'win32')
      const manifest = statSync(join(layout.releasesDir, id, 'release.json'))
      writeFileSync(template, readFileSync(template, 'utf-8') + '\n// launcher fix\n')

      const result = await install(windows())

      expect(result).toEqual({ outcome: 'updated', release: id })
      expect(readFileSync(layout.launcherPath, 'utf-8')).toContain('// launcher fix')
      expect(statSync(join(layout.releasesDir, id, 'release.json')).ino).toBe(manifest.ino)
    })

    it('a running .exe keeps the previous set with a warning', async () => {
      const first = writeBackendScript(fx.duetData, fakeWrapperScript('v1'))
      await install(windows())
      const layout = claudeWrapperLayout(fx.duetData, 'win32')
      const exeBefore = readFileSync(layout.launcherPath, 'utf-8')
      writeBackendScript(fx.duetData, fakeWrapperScript('v2'))
      writeFileSync(template, readFileSync(template, 'utf-8') + '\n// launcher fix\n')

      const attempts: string[] = []
      const sleeps: number[] = []
      const result = await install(
        windows({
          rename: lockedRename(layout.launcherPath, 'EBUSY', Infinity, attempts),
          sleep: async (ms) => {
            sleeps.push(ms)
          }
        })
      )

      // Retried in case the lock is brief, then named as busy.
      expect(attempts).toHaveLength(5)
      expect(sleeps).toEqual([200, 200, 200, 200])
      expect(result.outcome).toBe('kept')
      expect(result.release).toBe(first)
      expect(result.reason).toBe('запускатель занят (открыт чат Claude)')
      expect(readFileSync(layout.launcherPath, 'utf-8')).toBe(exeBefore)
      expect(readClaudeWrapperDescription(layout.descriptionPath)?.release).toBe(first)
      expect(readdirSync(layout.binDir).filter((n) => n.startsWith('.'))).toEqual([])
      expect(claudeWrapperLogLine(result)).toContain('повторите деплой')
    })

    it('a brief lock on the rename is retried and the launcher published', async () => {
      const id = writeBackendScript(fx.duetData, fakeWrapperScript())
      const layout = claudeWrapperLayout(fx.duetData, 'win32')
      const attempts: string[] = []

      const result = await install(
        windows({ rename: lockedRename(layout.launcherPath, 'EPERM', 2, attempts) })
      )

      expect(attempts).toHaveLength(3)
      expect(result).toEqual({ outcome: 'updated', release: id })
      expect(readClaudeWrapperDescription(layout.descriptionPath)?.release).toBe(id)
    })

    it('a lasting lock on a first install keeps the OS error: no launcher can be busy', async () => {
      writeBackendScript(fx.duetData, fakeWrapperScript())
      const layout = claudeWrapperLayout(fx.duetData, 'win32')
      const attempts: string[] = []

      const result = await install(
        windows({ rename: lockedRename(layout.launcherPath, 'EPERM', Infinity, attempts) })
      )

      expect(attempts).toHaveLength(5)
      expect(result).toEqual({
        outcome: 'not_installed',
        release: null,
        reason: 'EPERM: operation not permitted, rename'
      })
      expect(existsSync(layout.launcherPath)).toBe(false)
      expect(existsSync(layout.descriptionPath)).toBe(false)
    })

    it('another rename error is not retried', async () => {
      writeBackendScript(fx.duetData, fakeWrapperScript())
      const layout = claudeWrapperLayout(fx.duetData, 'win32')
      const attempts: string[] = []

      const result = await install(
        windows({ rename: lockedRename(layout.launcherPath, 'ENOSPC', Infinity, attempts) })
      )

      expect(attempts).toHaveLength(1)
      expect(result.outcome).toBe('not_installed')
    })

    // A read-only build folder stands in for a build file held by antivirus or the indexer.
    it.skipIf(posixOnly || process.getuid?.() === 0)(
      'a build file that cannot be removed after the rename does not undo the publication',
      async () => {
        const first = writeBackendScript(fx.duetData, fakeWrapperScript('v1'))
        await install(windows())
        const second = writeBackendScript(fx.duetData, fakeWrapperScript('v2'))
        const layout = claudeWrapperLayout(fx.duetData, 'win32')
        let buildDir = ''

        try {
          const result = await install(
            windows({
              compile: async (csc, args) => {
                await fakeCompile(csc, args)
                buildDir = dirname(args[args.length - 1])
                chmodSync(buildDir, 0o555)
              }
            })
          )

          expect(second).not.toBe(first)
          expect(result).toEqual({ outcome: 'updated', release: second })
          expect(readFileSync(layout.launcherPath, 'utf-8')).toContain(
            csharpStringLiteral(join(layout.releasesDir, second, 'claude_wrapper.py'))
          )
          expect(readClaudeWrapperDescription(layout.descriptionPath)?.release).toBe(second)
          // The leftover build folder waits for a later cleanup.
          expect(existsSync(buildDir)).toBe(true)
        } finally {
          if (buildDir) chmodSync(buildDir, 0o755)
        }
      }
    )

    it('a failed build keeps an installed set and reports the compiler output', async () => {
      const first = writeBackendScript(fx.duetData, fakeWrapperScript())
      await install(windows())

      const result = await install(
        windows({
          compile: async () => {
            throw new Error('launcher.cs(12,5): error CS1002: ; expected')
          }
        })
      )

      expect(result.outcome).toBe('kept')
      expect(result.release).toBe(first)
      expect(result.reason).toBe(
        'сборка запускателя не удалась: launcher.cs(12,5): error CS1002: ; expected'
      )
    })

    it('without csc.exe the first install is not installed', async () => {
      writeBackendScript(fx.duetData, fakeWrapperScript())
      const layout = claudeWrapperLayout(fx.duetData, 'win32')

      const result = await install(windows({ findCsc: () => null }))

      expect(result.outcome).toBe('not_installed')
      expect(result.reason).toContain('csc.exe')
      expect(compiles).toEqual([])
      expect(existsSync(layout.launcherPath)).toBe(false)
      expect(existsSync(layout.descriptionPath)).toBe(false)
    })

    it('looks for csc.exe under WINDIR by default', async () => {
      writeBackendScript(fx.duetData, fakeWrapperScript())
      const windir = join(fx.root, 'Windows')

      const result = await install({
        platform: 'win32',
        env: { WINDIR: windir },
        compile: fakeCompile
      })

      // The temp WINDIR has no Microsoft.NET folder.
      expect(result.outcome).toBe('not_installed')
      expect(result.reason).toContain('csc.exe')
    })

    it('without launcher.cs the first install is not installed', async () => {
      writeBackendScript(fx.duetData, fakeWrapperScript())

      const result = await install(windows(), join(fx.root, 'missing.cs'))

      expect(result).toEqual({
        outcome: 'not_installed',
        release: null,
        reason: 'не найден исходник запускателя launcher.cs'
      })
    })
  })
})

/*
 * Unit tests for src/core/backend.ts: the interpreter of DuetData/.venv.
 */
import { describe, it, expect } from 'vitest'
import { join } from 'path'
import { venvPythonPath } from '../../../src/core/backend'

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

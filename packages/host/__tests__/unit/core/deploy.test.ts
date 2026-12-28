/*
 * Unit tests for src/core/deploy.ts: what Host keeps of the backend deploy.
 */
import { describe, it, expect, beforeEach, afterEach } from 'vitest'
import { mkdirSync, readFileSync, writeFileSync, existsSync } from 'fs'
import { join } from 'path'
import { createTestContext, type TestContext } from '../../helpers'
import { readDeployedVersion, copyDuetDataReadme } from '../../../src/core/deploy'

describe('core/deploy', () => {
  let ctx: TestContext

  beforeEach(() => {
    ctx = createTestContext()
  })

  afterEach(() => {
    ctx.cleanup()
  })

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

  describe('copyDuetDataReadme', () => {
    it('copies the README that ships with Host into DuetData', () => {
      const resources = join(ctx.tmpDir, 'resources')
      mkdirSync(resources, { recursive: true })
      writeFileSync(join(resources, 'duetdata-readme.md'), '# DuetData')
      mkdirSync(ctx.duetDataDir, { recursive: true })

      copyDuetDataReadme(join(resources, 'duetdata-readme.md'), ctx.duetDataDir)

      expect(readFileSync(join(ctx.duetDataDir, 'README.md'), 'utf-8')).toBe('# DuetData')
    })

    it('does nothing without a bundled README', () => {
      mkdirSync(ctx.duetDataDir, { recursive: true })
      copyDuetDataReadme(join(ctx.tmpDir, 'missing.md'), ctx.duetDataDir)
      expect(existsSync(join(ctx.duetDataDir, 'README.md'))).toBe(false)
    })
  })
})

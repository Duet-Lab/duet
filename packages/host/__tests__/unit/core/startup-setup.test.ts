import { beforeEach, describe, expect, it, vi } from 'vitest'
import { runPostStartSetup, type PostStartDeps } from '../../../src/core/startup-setup'
import type { AgentInfo, AgentStatus } from '../../../src/shared/types'

const agents = (...statuses: AgentStatus[]): AgentInfo[] =>
  statuses.map((status, i) => ({ id: `client-${i}`, name: `Client ${i}`, status, details: '' }))

describe('post-start setup', () => {
  let calls: string[]
  let deps: PostStartDeps & {
    configureAgents: ReturnType<typeof vi.fn>
    triggerScan: ReturnType<typeof vi.fn>
  }

  beforeEach(() => {
    calls = []
    deps = {
      readPort: () => 19680,
      hasRootWorkspaces: () => true,
      readCachedScan: () => ({ status: 'ok' }),
      triggerScan: vi.fn(async () => calls.push('scan')),
      getAgents: () => agents('needs_setup'),
      configureAgents: vi.fn(() => calls.push('configure')),
      updateAppState: () => calls.push('update')
    }
  })

  it.each([
    ['the status is not determined', null],
    ['no client is installed', agents('not_found', 'not_found')],
    ['every installed client needs setup', agents('needs_setup', 'not_found')]
  ])('configures clients with the launch path and port when %s', async (_name, status) => {
    deps.getAgents = () => status
    await runPostStartSetup('/data', deps)
    expect(deps.configureAgents).toHaveBeenCalledExactlyOnceWith('/data', 19680)
    // The state refresh comes after the configure, so it publishes the configured status.
    expect(calls).toEqual(['configure', 'update'])
  })

  it('configures nothing when at least one client is configured', async () => {
    deps.getAgents = () => agents('needs_setup', 'configured', 'not_found')
    await runPostStartSetup('/data', deps)
    expect(deps.configureAgents).not.toHaveBeenCalled()
    expect(calls).toEqual(['update'])
  })

  it('scans first when root workspaces were never scanned', async () => {
    deps.readCachedScan = () => null
    await runPostStartSetup('/data', deps)
    expect(deps.triggerScan).toHaveBeenCalledWith(19680)
    expect(calls).toEqual(['scan', 'configure', 'update'])
  })

  it('uses the status known after the scan, not the one before it', async () => {
    // A scan can take long; the user may configure the clients meanwhile.
    let status = agents('needs_setup')
    deps.getAgents = () => status
    deps.readCachedScan = () => null
    deps.triggerScan.mockImplementation(async () => {
      status = agents('configured')
    })
    await runPostStartSetup('/data', deps)
    expect(deps.configureAgents).not.toHaveBeenCalled()
  })

  it('still refreshes state when a step fails', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    deps.configureAgents.mockImplementation(() => {
      throw new Error('write failed')
    })
    await runPostStartSetup('/data', deps)
    expect(calls).toEqual(['update'])
  })
})

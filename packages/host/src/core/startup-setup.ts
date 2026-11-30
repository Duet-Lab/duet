/*
 * What Host does once the backend is up after launch: scan root workspaces that were never
 * scanned, configure the AI clients when none of them is configured (after a deploy they
 * are configured whatever their status), then refresh state once.
 *
 * No Electron imports: main/index.ts injects the real operations.
 */
import type { AgentInfo } from '../shared/types'

export interface PostStartDeps {
  readPort: () => number
  hasRootWorkspaces: () => boolean
  readCachedScan: (duetDataPath: string) => unknown
  triggerScan: (port: number) => Promise<unknown>
  /** The status stored by its owner (core/host-sync.ts); null when not determined. */
  getAgents: () => AgentInfo[] | null
  /** The agent status owner's configure (core/host-sync.ts), never configureAllAgents. */
  configureAgents: (duetDataPath: string, port: number) => unknown
  updateAppState: () => void
}

export const runPostStartSetup = async (
  duetDataPath: string,
  deps: PostStartDeps
): Promise<void> => {
  const port = deps.readPort()

  if (deps.hasRootWorkspaces() && deps.readCachedScan(duetDataPath) === null) {
    try {
      await deps.triggerScan(port)
    } catch (e) {
      console.error('Auto-scan root workspaces failed:', e)
    }
  }

  const anyConfigured = deps.getAgents()?.some((agent) => agent.status === 'configured') ?? false
  if (!anyConfigured) {
    try {
      deps.configureAgents(duetDataPath, port)
    } catch (e) {
      console.error('Auto-configure agents failed:', e)
    }
  }

  deps.updateAppState()
}

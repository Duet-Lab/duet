/*
 * What Host keeps of the backend deploy.
 *
 * The deploy itself — copying the backend into DuetData, its Python environment, VERSION,
 * starting it and checking that it runs — is `duet backend deploy` (core/duet-cli.ts). After a
 * deploy started from Host, Host sets up what belongs to it: the DuetData README here, the
 * Claude wrapper (core/claudeWrapper.ts), and the AI clients (core/ai-clients.ts).
 *
 * No Electron imports: testable with plain Node.js.
 */
import { cpSync, existsSync, readFileSync } from 'fs'
import { join } from 'path'

// Re-export IPC type (source of truth: shared/types.ts)
export type { DeployStatus } from '../shared/types'

/** The installed backend's VERSION, or null when none is installed. */
export const readDeployedVersion = (duetDataPath: string): string | null => {
  const versionPath = join(duetDataPath, 'backend', 'VERSION')
  if (!existsSync(versionPath)) return null
  try {
    return readFileSync(versionPath, 'utf-8').trim()
  } catch {
    return null
  }
}

/** Copy the DuetData README that ships with Host (`readme`, resources/duetdata-readme.md) into DuetData. */
export const copyDuetDataReadme = (readme: string, duetDataPath: string): void => {
  if (existsSync(readme)) {
    cpSync(readme, join(duetDataPath, 'README.md'), { force: true })
  }
}
